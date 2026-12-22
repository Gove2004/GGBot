"""kvdb 的存储层：一个自包含的 SQLite 库（tool/kvdb/kv.db），按会话一个命名空间。

单独一个库而不是塞进 db/ggbot.db，是为了守住 toolset 自包含：整目录复制就能把数据一起迁移
（和表情素材同一口径）。`*.db` 已被 .gitignore 与部署同步清单全局排除，不用为它加条目。

键按字典序排：带日期的键（`网站价格:2026-11-06`）天然就是时间序，取前缀即得一条日序列。
每个会话用自己的 ns（会话 id）；v3.7 旧的全局行留在 ns="global" 作遗留，按会话隔离后不再读写。
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

DATA_KEY = "kvdb"
GLOBAL_NS = "global"  # v3.7 旧全局命名空间：按会话隔离后不再读写，仅遗留数据所在

SCHEMA = """CREATE TABLE IF NOT EXISTS kv(
    ns TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(ns, key)
)"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _like_prefix(prefix: str) -> str:
    """前缀里的 % 和 _ 是 LIKE 的通配符，要按字面量匹配就得转义（键名里出现下划线很常见）。"""
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class KVStore:
    """键值库的唯一读写口。一次操作一个连接（用完即关）+ WAL，读写都在锁里串行。"""

    def __init__(self, rt):
        self.rt = rt
        self._lock = threading.RLock()

    @property
    def db_path(self) -> Path:
        return self.rt.data_dir(DATA_KEY) / "kv.db"

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """建表语句每次连接都跑一遍（IF NOT EXISTS，表在就是空操作）：
        库文件被从零部署删掉后，下一次调用自己重建，不需要进程重启。
        连接必须自己 close——sqlite3 的连接当上下文管理器只管提交，不关就每次泄漏一对 fd。
        """
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(SCHEMA)
            yield conn
            conn.commit()
        finally:
            conn.close()

    def get(self, ns: str, key: str) -> dict | None:
        with self._lock, self._conn() as c:
            row = c.execute(
                "SELECT key, value, updated_at FROM kv WHERE ns=? AND key=?", (ns, key)
            ).fetchone()
        return dict(row) if row else None

    def put(self, ns: str, key: str, value: str) -> dict:
        """写入并带回旧值：要算增量的一方一次调用就够，不用再 get 一遍。"""
        now = _now()
        with self._lock, self._conn() as c:
            row = c.execute("SELECT value FROM kv WHERE ns=? AND key=?", (ns, key)).fetchone()
            old = row["value"] if row else None
            c.execute(
                "INSERT INTO kv(ns, key, value, updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(ns, key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (ns, key, value, now),
            )
        return {"old": old, "created": old is None, "updated_at": now}

    def put_within_limit(self, ns: str, key: str, value: str,
                         max_keys: int) -> tuple[dict | None, int]:
        """检查上限 + 写入在同一个锁/事务里完成：并发新建不会一起挤过 max_keys。

        返回 (写入结果, 0)；满额时返回 (None, 当前条数)。
        """
        now = _now()
        with self._lock, self._conn() as c:
            row = c.execute("SELECT value FROM kv WHERE ns=? AND key=?", (ns, key)).fetchone()
            if row is None:
                total = int(c.execute(
                    "SELECT COUNT(*) FROM kv WHERE ns=?", (ns,)).fetchone()[0])
                if total >= max(1, int(max_keys)):
                    return None, total
            old = row["value"] if row else None
            c.execute(
                "INSERT INTO kv(ns, key, value, updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(ns, key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (ns, key, value, now),
            )
        return {"old": old, "created": old is None, "updated_at": now}, 0

    def delete(self, ns: str, key: str) -> bool:
        with self._lock, self._conn() as c:
            cur = c.execute("DELETE FROM kv WHERE ns=? AND key=?", (ns, key))
            return cur.rowcount > 0

    def count(self, ns: str) -> int:
        with self._lock, self._conn() as c:
            return int(c.execute("SELECT COUNT(*) FROM kv WHERE ns=?", (ns,)).fetchone()[0])

    def list(self, ns: str, prefix: str = "", limit: int = 50) -> list[dict]:
        sql = "SELECT key, value, updated_at FROM kv WHERE ns=?"
        params: list = [ns]
        if prefix:
            sql += " AND key LIKE ? ESCAPE '\\'"
            params.append(_like_prefix(prefix))
        sql += " ORDER BY key ASC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._lock, self._conn() as c:
            rows = c.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        """收尾：把 WAL 归并回主库，-wal/-shm 随之清空（连接随每次操作关闭，没有长驻连接）。"""
        with self._lock, self._conn() as c:
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")