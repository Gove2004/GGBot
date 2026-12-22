"""SQLite 持久化（WAL 模式）。

按域拆成 mixin（storage_dao/），共享常量与 helpers 在 storage_meta.py；本文件只做三件事：
  1. 连接管理（__init__/_conn/close）——sqlite3 句柄与 fd 探针都打在这一处；
  2. 跨域操作（reset_chat_data / reset_all_data / stats）；
  3. 把各域 mixin 组合成 Storage，并再导出常量/helpers，调用面与拆分前完全一致。

messages 表存每条消息：role=user/assistant，sender=openid，sender_name=昵称，
content=正文，attachments=附件JSON（图片URL等），msg_id/msg_seq/event_id=官方平台消息ID/序号/事件ID。
两条独立时间线：read_state（有没有读进上下文）/ reply_state（这条要不要回、回合结果）。
memories 表存长期记忆：type=profile/event（profile 取代判定、event 追加），写入即永久，embedding=向量字节；memory_jobs 存限速写入/合并队列。
schedules 表统一存日程：plan/task 都先落记录，再由 wake 决定要不要开回合。
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

# 再导出：调用方与测试仍从 ggbot.core.storage 取这些名字，拆分不改调用面
from ggbot.core.storage_meta import (  # noqa: F401
    DB_SCHEMA_VERSION,
    MEMORY_SCOPE_GLOBAL, MEMORY_SCOPE_SESSION, MEMORY_SCOPES,
    SCHEMA, READ_READ, READ_UNREAD, REPLY_ANSWERED, REPLY_BACKLOG, REPLY_FAILED,
    REPLY_NONE, REPLY_SKIPPED, REPLY_STATES, _memory_filter, _now, _row_to_dict,
    split_subject_label, subject_key,
)
from ggbot.core.storage_dao import (
    ActorDAO, MemoryDAO, MessageDAO, ScheduleDAO, SendDAO, SessionDAO,
    schedule_msg_id,
)


class _StorageBase:
    """连接管理与跨域操作。各域 mixin 通过 self._conn()/self._lock 复用这里的连接。"""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # 每个线程一条常驻连接：开连接 + 三条 PRAGMA 在这台机器上要 4.4ms，
        # 一条入站消息要连 4 次，短连接的税比读写本身还贵。
        # 连接建在哪个线程就只在哪个线程用（sqlite3 默认 check_same_thread），
        # 跨线程的写仍由 self._lock 串行；close() 只做归并与关闭，不碰别的线程的连接内容。
        self._local = threading.local()
        self._conns: list[sqlite3.Connection] = []
        self._shared: sqlite3.Connection | None = None  # 只有 :memory: 用
        # 记忆表的写版本：进程内向量矩阵缓存靠它判断要不要重建（见 llm/memory.py）
        self._mem_rev = 0
        try:
            with self._conn() as c:
                existing = c.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'"
                ).fetchone()
                version = int(c.execute("PRAGMA user_version").fetchone()[0])
                if existing is not None and version != DB_SCHEMA_VERSION:
                    if version < DB_SCHEMA_VERSION:
                        raise RuntimeError(
                            f"数据库结构版本 v{version}，当前代码要求 v{DB_SCHEMA_VERSION}；"
                            "请先停服务并运行 `python deploy/migrate.py`"
                        )
                    raise RuntimeError(
                        f"数据库结构版本 v{version} 高于当前代码要求的 v{DB_SCHEMA_VERSION}；"
                        "请更新代码后再启动"
                    )
                try:
                    c.executescript(SCHEMA)
                except sqlite3.OperationalError as e:
                    if "subject_id" in str(e) or "no such column" in str(e):
                        raise RuntimeError(
                            "库结构与当前代码不一致；请先停服务并运行 "
                            "`python deploy/migrate.py`"
                        ) from e
                    raise
                if existing is None:
                    c.execute(f"PRAGMA user_version = {DB_SCHEMA_VERSION}")
        except Exception:
            self.close()
            raise

    def _open(self, *, shared: bool = False) -> sqlite3.Connection:
        """新建一条连接并把 PRAGMA 设好（只在建连接时设一次，之后复用）。

        `synchronous=NORMAL`：WAL 下推荐值，掉电最多丢最近几个事务，换掉每次提交一次 fsync；
        本项目写的是聊天记录，丢最后一两条比卡住一轮回复可接受。
        `check_same_thread=False`：正常路径上每条连接只被建它的线程用（存在 threading.local 里），
        但 close() 要在主线程统一关掉工作线程建的那些，sqlite3 的线程亲和检查会直接拒。
        并发安全靠 self._lock：所有 DAO 方法都是 `with self._lock, self._conn()`。
        shared=True 只给 `:memory:` 用：内存库换个线程就是另一张空库，必须全进程共用一条。
        """
        conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """复用当前线程的连接：每次调用只管事务（成功提交、失败回滚），不再开关连接。

        跨线程的文件锁问题仍在 close() 里一并收掉：所有连接都记在 self._conns，
        进程退出/测试清理前统一关闭并 checkpoint，Windows 上目录才删得掉。
        """
        memory = self.db_path == ":memory:"
        conn = self._shared if memory else getattr(self._local, "conn", None)
        if conn is None:
            conn = self._open(shared=memory)
            if memory:
                self._shared = conn
            else:
                self._local.conn = conn
            with self._lock:
                self._conns.append(conn)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def close(self):
        """收尾（进程退出、测试清理前调用）：关掉所有线程的连接，再把 WAL 归并回主库。

        先关连接再 checkpoint：还有活连接时 `wal_checkpoint(TRUNCATE)` 会直接返回 busy，
        -wal/-shm 留在磁盘上，测试删目录就报文件占用。
        """
        with self._lock:
            conns, self._conns = self._conns, []
            for conn in conns:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            self._local = threading.local()  # 旧连接已关，下一轮重新建
            self._shared = None
        c = sqlite3.connect(self.db_path, timeout=30.0)
        try:
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        finally:
            c.close()

    # ---------- 元数据 ----------

    def get_meta(self, key: str) -> str | None:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return str(row["v"]) if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO meta(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (key, str(value)),
            )

    def memory_revision(self) -> int:
        """记忆表的写版本：检索层的进程内向量矩阵缓存据此判断是否要重建。"""
        return self._mem_rev

    def bump_memory_revision(self) -> None:
        """任何记忆写操作之后递增；只影响缓存是否重建，不落库。"""
        with self._lock:
            self._mem_rev += 1

    # ---------- 跨域清理与统计 ----------

    def reset_chat_data(self) -> dict:
        """清理会话聊天数据：清空 messages + sessions + 出站记账（锚点与发送回执）。
        保留：memory（长期记忆）、config（配置）。
        返回清理统计。"""
        with self._lock, self._conn() as c:
            m = c.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            s = c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            c.execute("DELETE FROM messages")
            c.execute("DELETE FROM sessions")
            c.execute("DELETE FROM reply_anchors")
            c.execute("DELETE FROM sends")
            return {"messages": m, "sessions": s}

    def reset_all_data(self) -> dict:
        """清空全部业务数据：messages + sessions + memories + 记忆队列 + 出站记账。"""
        with self._lock, self._conn() as c:
            counts = {
                "messages": c.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
                "sessions": c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
                "memories": c.execute("SELECT COUNT(*) FROM memories").fetchone()[0],
            }
            for table in ("messages", "sessions", "memories", "memory_jobs", "reply_anchors",
                          "sends", "schedules"):
                c.execute(f"DELETE FROM {table}")
        self.bump_memory_revision()
        return counts

    def trim_messages(self, keep_days: int = 0, max_messages: int = 0) -> int:
        """按保留策略清理旧消息，返回删除条数。

        只动各会话归档游标（`sessions.archived_upto`）之前的消息（已归档进记忆），
        且 `reply_state != waiting`：游标之后未归档的部分、以及待处理积压一律不碰。
        两个阈值都为 0 表示关闭；同时配置时取并集（超天数或超条数都清）。
        """
        days = max(0, int(keep_days or 0))
        cap = max(0, int(max_messages or 0))
        if not days and not cap:
            return 0
        # 可清理 = 非待处理，且 id 不超过所在会话的归档游标（按会话独立判定）
        archived = ("reply_state<>? AND id <= COALESCE("
                    "(SELECT archived_upto FROM sessions s WHERE s.id=messages.session_id), 0)")
        removed = 0
        with self._lock, self._conn() as c:
            if cap > 0:
                # 保留最新 cap 条可清理消息：第 cap 新的那条及更新的都不动
                row = c.execute(
                    f"SELECT id FROM messages WHERE {archived} "
                    "ORDER BY id DESC LIMIT 1 OFFSET ?",
                    (REPLY_BACKLOG, cap - 1),
                ).fetchone()
                if row is not None and int(row["id"]) > 1:
                    removed += c.execute(
                        f"DELETE FROM messages WHERE {archived} AND id<=?",
                        (REPLY_BACKLOG, int(row["id"]) - 1),
                    ).rowcount
            if days > 0:
                cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
                removed += c.execute(
                    f"DELETE FROM messages WHERE {archived} AND ts<?",
                    (REPLY_BACKLOG, cutoff),
                ).rowcount
        return removed

    def stats(self) -> dict:
        """面板概览统计。

        `ts` 是定长文本，今日用 [今天, 明天) 的范围比较（走 idx_messages_ts）；
        原来 `ts LIKE 'YYYY-MM-DD%'` 在 SQLite 里用不上索引，每次都是全表扫。
        """
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
        db_bytes = 0
        if self.db_path != ":memory:":
            for suffix in ("", "-wal", "-shm"):
                try:
                    db_bytes += os.path.getsize(self.db_path + suffix)
                except OSError:
                    pass
        with self._lock, self._conn() as c:
            one = lambda sql, p=(): c.execute(sql, p).fetchone()[0]  # noqa: E731
            return {
                "sessions": one("SELECT COUNT(*) FROM sessions"),
                "messages": one("SELECT COUNT(*) FROM messages"),
                "messages_today": one("SELECT COUNT(*) FROM messages WHERE ts>=? AND ts<?",
                                      (today, tomorrow)),
                "waiting": one("SELECT COUNT(*) FROM messages WHERE reply_state=?", (REPLY_BACKLOG,)),
                "memories": one("SELECT COUNT(*) FROM memories"),
                "schedules_pending": one("SELECT COUNT(*) FROM schedules "
                                         "WHERE kind='task' AND status='pending'"),
                "oldest_ts": one("SELECT MIN(ts) FROM messages"),
                "db_bytes": db_bytes,
            }


class Storage(SessionDAO, MessageDAO, SendDAO, ActorDAO, ScheduleDAO,
              MemoryDAO, _StorageBase):
    """组合各域 DAO 的持久化入口；对外方法与拆分前逐一对应。"""