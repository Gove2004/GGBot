"""SQLite 持久化（WAL 模式）。

按域拆成 mixin（storage_dao/），共享常量与 helpers 在 storage_meta.py；本文件只做三件事：
  1. 连接管理（__init__/_conn/close）——sqlite3 句柄与 fd 探针都打在这一处；
  2. 跨域操作（reset_chat_data / reset_all_data / stats）；
  3. 把各域 mixin 组合成 Storage，并再导出常量/helpers，调用面与拆分前完全一致。

messages 表存每条消息：role=user/assistant，sender=openid，sender_name=昵称，
content=正文，attachments=附件JSON（图片URL等），msg_id/msg_seq/event_id=官方平台消息ID/序号/事件ID。
两条独立时间线：read_state（有没有读进上下文）/ reply_state（这条要不要回、回合结果）。
memories 表存长期记忆：type=profile/event（profile 取代判定、event 到期淡出），embedding=向量字节。
schedules 表统一存日程：plan/task 都先落记录，再由 wake 决定要不要开回合。
旧版 `tasks` / `life_days` 两张表在首次启动时一次性迁进 schedules，随后删表；
代码里不再有任何旧表、旧字段的读写路径。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

# 再导出：调用方与测试仍从 ggbot.core.storage 取这些名字，拆分不改调用面
from ggbot.core.storage_meta import (  # noqa: F401
    MEMORY_SCOPE_GLOBAL, MEMORY_SCOPE_SESSION, MEMORY_SCOPES,
    SCHEMA, READ_READ, READ_UNREAD, REPLY_ANSWERED, REPLY_BACKLOG, REPLY_FAILED,
    REPLY_NONE, REPLY_SKIPPED, REPLY_STATES, _memory_filter, _now, _row_to_dict,
    split_subject_label, subject_key,
)
from ggbot.core.storage_dao import (
    ActorDAO, MemoryDAO, MessageDAO, ScheduleDAO, SendDAO, SessionDAO,
    schedule_msg_id,
)


def _minutes(text) -> int:
    """`HH:MM` → 当天分钟数；迁移 life_days 时用，24:00 记作 1440。"""
    if str(text) == "24:00":
        return 1440
    h, m = str(text).split(":")
    return int(h) * 60 + int(m)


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
        with self._conn() as c:
            try:
                c.executescript(SCHEMA)
            except sqlite3.OperationalError as e:
                if "subject_id" in str(e) or "no such column" in str(e):
                    raise RuntimeError(
                        "旧库缺少记忆身份列；请先停服务并运行 "
                        "`python deploy/migrate_memory_identity.py --db <db路径>`"
                    ) from e
                raise
        # 旧 tasks / life_days 行一次性迁进 schedules，随后删表。
        # :memory: 每次 _conn 都是新库（测试只拿它装工具注册表），没有可迁移的数据。
        if self.db_path != ":memory:":
            self._migrate_legacy_tables()
            self._repair_plan_seconds()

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

    # ---------- 元数据与旧库迁移 ----------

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

    def _migrate_legacy_tables(self) -> None:
        """把旧 tasks / life_days 一次性迁进 schedules，然后删表。

        迁移在同一事务里完成：要么旧表和 schedules 都还在（下次启动重试），
        要么旧行已全部变成日程、旧表已消失。迁完不再读任何旧字段。
        """
        with self._lock, self._conn() as c:
            names = {r["name"] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            legacy = names & {"tasks", "life_days"}
            if not legacy:
                return
            c.execute("BEGIN IMMEDIATE")
            if "tasks" in legacy:
                for r in c.execute("SELECT * FROM tasks ORDER BY id ASC").fetchall():
                    d = dict(r)
                    instruction = str(d.get("instruction") or "")
                    status = "done" if d.get("status") == "fired" else (d.get("status") or "pending")
                    c.execute(
                        "INSERT INTO schedules(kind, source, origin, scope, session_id, owner, "
                        "owner_name, content, action, start_ts, end_ts, due_ts, repeat, times, "
                        "fired_count, wake, visibility, status, last_fired_at, fail_count, "
                        "last_error, created_at, updated_at) "
                        "VALUES('task','user','user','session',?,?,?,?,?,?,NULL,?,?,?,?,1,'public',"
                        "?,?,?,?,?,?)",
                        (d.get("session_id"), d.get("owner"), d.get("owner_name"),
                         instruction[:80], instruction, int(d.get("due_ts") or 0),
                         int(d.get("due_ts") or 0), d.get("rule") or "",
                         max(1, int(d.get("times") or 1)), int(d.get("fired_count") or 0),
                         status, d.get("fired_at"), int(d.get("fail_count") or 0),
                         d.get("last_error"), d.get("created_at") or _now(), _now()),
                    )
            if "life_days" in legacy:
                for r in c.execute("SELECT * FROM life_days").fetchall():
                    d = dict(r)
                    day = str(d.get("day") or "")
                    try:
                        base = int(datetime.strptime(day, "%Y-%m-%d").timestamp())
                        blocks = json.loads(d.get("blocks_json") or "[]")
                    except (ValueError, TypeError, json.JSONDecodeError):
                        continue
                    for b in blocks or []:
                        try:
                            start = base + _minutes(b.get("start")) * 60
                            end = base + _minutes(b.get("end")) * 60
                        except (KeyError, ValueError, TypeError):
                            continue
                        c.execute(
                            "INSERT INTO schedules(kind, source, origin, scope, content, start_ts, "
                            "end_ts, due_ts, repeat, times, fired_count, wake, visibility, status, "
                            "created_at, updated_at) "
                            "VALUES('plan','ai','ai_nightly','global',?,?,?,?,'',1,0,0,'public',"
                            "'done',?,?)",
                            (str(b.get("event") or ""), start, end, start,
                             d.get("created_at") or _now(), d.get("updated_at") or _now()),
                        )
                    if int(d.get("writes") or 0):
                        c.execute(
                            "INSERT INTO meta(k, v) VALUES(?, ?) "
                            "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                            (f"schedule_writes:{day}", str(int(d.get("writes") or 0))),
                        )
            c.execute("DROP TABLE IF EXISTS tasks")
            c.execute("DROP TABLE IF EXISTS life_days")
        self._migrate_legacy_meta_keys()

    def _migrate_legacy_meta_keys(self) -> None:
        """旧 meta 键改名：`life_writes:<day>` → `schedule_writes:<day>`。"""
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT k, v FROM meta WHERE k LIKE 'life_writes:%'").fetchall()
            for r in rows:
                old = str(r["k"])
                new = "schedule_writes:" + old[len("life_writes:"):]
                c.execute(
                    "INSERT INTO meta(k, v) VALUES(?, ?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (new, r["v"]))
                c.execute("DELETE FROM meta WHERE k=?", (old,))

    def _repair_plan_seconds(self) -> None:
        """修复一次性迁移写坏的 plan 时间：旧代码把「分钟数」当「秒」加到了当天 0 点。

        坏行的特征很明确：同一天有 3 条以上 plan 都落在前 24 分钟里。
        已经有正常行的日子直接删掉这些坏行；整天只有坏行的日子把相对秒数 ×60 还原。
        只跑一次（meta 水位），之后新写入的 plan 都是正确时间。
        """
        if self.get_meta("plan_seconds_repaired") == "1":
            return
        with self._lock, self._conn() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT id, start_ts, end_ts FROM schedules "
                "WHERE kind='plan' AND start_ts>0").fetchall()]
            days: dict[str, list[dict]] = {}
            for r in rows:
                day = datetime.fromtimestamp(int(r["start_ts"])).strftime("%Y-%m-%d")
                days.setdefault(day, []).append(r)
            for day, items in days.items():
                try:
                    base = int(datetime.strptime(day, "%Y-%m-%d").timestamp())
                except ValueError:
                    continue
                bad, good = [], []
                for r in items:
                    start = int(r["start_ts"]) - base
                    end = int(r["end_ts"] or 0) - base
                    (bad if 0 <= start < 1440 and 0 < end <= 1440 else good).append(r)
                if len(bad) < 3:
                    continue
                if good:
                    c.executemany("DELETE FROM schedules WHERE id=?",
                                  [(r["id"],) for r in bad])
                else:
                    c.executemany(
                        "UPDATE schedules SET start_ts=?, end_ts=?, due_ts=? WHERE id=?",
                        [(base + (int(r["start_ts"]) - base) * 60,
                          base + (int(r["end_ts"] or 0) - base) * 60,
                          base + (int(r["start_ts"]) - base) * 60,
                          r["id"]) for r in bad])
            c.execute(
                "INSERT INTO meta(k, v) VALUES('plan_seconds_repaired', '1') "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v")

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
        """清空全部业务数据：messages + sessions + memories + 出站记账。"""
        with self._lock, self._conn() as c:
            counts = {
                "messages": c.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
                "sessions": c.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],
                "memories": c.execute("SELECT COUNT(*) FROM memories").fetchone()[0],
            }
            for table in ("messages", "sessions", "memories", "reply_anchors", "sends",
                          "schedules"):
                c.execute(f"DELETE FROM {table}")
        self.bump_memory_revision()
        return counts

    def trim_messages(self, keep_days: int = 0, max_messages: int = 0) -> int:
        """按保留策略清理旧消息，返回删除条数。

        只动全局游标之前的消息（已归档进记忆），且 `reply_state != waiting`：
        游标之后未归档的部分、以及待处理积压一律不碰。两个阈值都为 0 表示关闭；
        同时配置时取并集（超天数或超条数都清）。
        """
        days = max(0, int(keep_days or 0))
        cap = max(0, int(max_messages or 0))
        if not days and not cap:
            return 0
        cursor = self.get_global_cursor()
        if cursor <= 0:
            return 0
        removed = 0
        with self._lock, self._conn() as c:
            if cap > 0:
                # 保留最新 cap 条可清理消息：第 cap 新的那条及更新的都不动
                row = c.execute(
                    "SELECT id FROM messages WHERE id<=? AND reply_state<>? "
                    "ORDER BY id DESC LIMIT 1 OFFSET ?",
                    (cursor, REPLY_BACKLOG, cap - 1),
                ).fetchone()
                if row is not None and int(row["id"]) > 1:
                    removed += c.execute(
                        "DELETE FROM messages WHERE id<=? AND reply_state<>?",
                        (int(row["id"]) - 1, REPLY_BACKLOG),
                    ).rowcount
            if days > 0:
                cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
                removed += c.execute(
                    "DELETE FROM messages WHERE id<=? AND reply_state<>? AND ts<?",
                    (cursor, REPLY_BACKLOG, cutoff),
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