"""长期记忆：profile / event 两类条目的读写、按作用域清理，以及记忆队列（写入/合并）。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta

from ggbot.core.storage_meta import (
    MEMORY_SCOPE_GLOBAL, MEMORY_SCOPES, _memory_filter, _now, subject_key,
)


class MemoryDAO:
    """memories 表：增删改查、批量清理；memory_jobs 表：持久化限速队列。"""

    def add_memory(
        self,
        session_id: str | None,
        content: str,
        type_: str = "profile",
        embedding: bytes | None = None,
        subject: str | None = None,
        subject_id: str | None = None,
        source_session: str | None = None,
        source_msg_id: str | None = None,
        scope: str = MEMORY_SCOPE_GLOBAL,
    ) -> str:
        mid = uuid.uuid4().hex[:16]
        if scope not in MEMORY_SCOPES:
            scope = MEMORY_SCOPE_GLOBAL
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO memories(id, session_id, type, content, embedding, ts,"
                " subject, subject_id, source_session, source_msg_id, scope)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (mid, session_id, type_, content, embedding, _now(),
                 subject_key(subject), subject_id, source_session, source_msg_id, scope),
            )
        self.bump_memory_revision()
        return mid

    def get_memory(self, memory_id: str) -> dict | None:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
            return dict(row) if row else None

    def list_memories(self, session_id: str | None = None, limit: int = 200, offset: int = 0,
                      subject: str | None = None, kind: str | None = None) -> list[dict]:
        where, params = _memory_filter(session_id, subject, kind)
        sql = f"SELECT * FROM memories{where} ORDER BY ts DESC LIMIT ? OFFSET ?"
        with self._lock, self._conn() as c:
            rows = c.execute(sql, (*params, limit, offset)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d.pop("embedding", None)
            out.append(d)
        return out

    def count_memories(self, session_id: str | None = None, subject: str | None = None,
                       kind: str | None = None) -> int:
        where, params = _memory_filter(session_id, subject, kind)
        with self._lock, self._conn() as c:
            return c.execute(f"SELECT COUNT(*) FROM memories{where}", params).fetchone()[0]

    def get_all_memories(self) -> list[dict]:
        """全部记忆（含 embedding 字节），供向量检索与相似合并扫描。"""
        with self._lock, self._conn() as c:
            rows = c.execute("SELECT * FROM memories").fetchall()
        return [dict(r) for r in rows]

    def update_memory(
        self,
        memory_id: str,
        content: str | None = None,
        embedding: bytes | None = None,
        subject: str | None = None,
        type_: str | None = None,
        subject_id: str | None = None,
        subject_id_set: bool = False,
        scope: str | None = None,
        source_session: str | None = None,
        source_msg_id: str | None = None,
    ) -> None:
        """按字段更新；subject 允许写成空值（清空归属），其余字段 None 表示不动。

        subject_id 用单独的 subject_id_set 开关：空串/None 本身也可能是「清空身份」，
        不能用 None 同时表示「不动」。
        """
        with self._lock, self._conn() as c:
            if content is not None:
                c.execute("UPDATE memories SET content=? WHERE id=?", (content, memory_id))
            if embedding is not None:
                c.execute("UPDATE memories SET embedding=? WHERE id=?", (embedding, memory_id))
            if type_ is not None:
                c.execute("UPDATE memories SET type=? WHERE id=?", (type_, memory_id))
            if subject is not None:
                c.execute("UPDATE memories SET subject=? WHERE id=?", (subject_key(subject), memory_id))
            if subject_id_set:
                c.execute("UPDATE memories SET subject_id=? WHERE id=?",
                          (subject_id or None, memory_id))
            if scope is not None:
                c.execute("UPDATE memories SET scope=? WHERE id=?", (scope, memory_id))
            if source_session is not None:
                c.execute("UPDATE memories SET source_session=? WHERE id=?",
                          (source_session or None, memory_id))
            if source_msg_id is not None:
                c.execute("UPDATE memories SET source_msg_id=? WHERE id=?",
                          (source_msg_id or None, memory_id))
        self.bump_memory_revision()

    def delete_memory(self, memory_id: str) -> bool:
        """删一条；返回是否真的删到了（面板据此区分 404 与成功）。"""
        with self._lock, self._conn() as c:
            n = c.execute("DELETE FROM memories WHERE id=?", (memory_id,)).rowcount
        if n:
            self.bump_memory_revision()
        return bool(n)

    def delete_memories_by(self, session_id: str | None = None, subject: str | None = None,
                           kind: str | None = None, global_only: bool = False) -> int:
        """按作用域整组删除（面板「清掉这一组」）。

        global_only=True 只删 session_id IS NULL 的全局条目；三个条件全空时删 0 条——
        清空整库只走 reset。"""
        where, params = _memory_filter(session_id, subject, kind, global_only=global_only)
        if not where:
            return 0
        with self._lock, self._conn() as c:
            n = c.execute(f"SELECT COUNT(*) FROM memories{where}", params).fetchone()[0]
            c.execute(f"DELETE FROM memories{where}", params)
        if n:
            self.bump_memory_revision()
        return n

    def delete_memories(self, memory_ids: list[str]) -> None:
        if not memory_ids:
            return
        with self._lock, self._conn() as c:
            c.executemany("DELETE FROM memories WHERE id=?", [(m,) for m in memory_ids])
        self.bump_memory_revision()

    # ---------- memory_jobs：写入/合并队列 ----------

    def enqueue_memory_job(self, kind: str, payload: dict, key: str | None = None) -> int | None:
        """入队一条任务；带 key 时按 key 去重（已存在则不插入，返回 None）。"""
        now = _now()
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with self._lock, self._conn() as c:
            if key:
                cur = c.execute(
                    "INSERT OR IGNORE INTO memory_jobs(kind, key, payload, status, attempts,"
                    " created_at, updated_at) VALUES(?,?,?,'pending',0,?,?)",
                    (kind, key, body, now, now),
                )
                if cur.rowcount == 0:
                    return None
                return cur.lastrowid
            cur = c.execute(
                "INSERT INTO memory_jobs(kind, payload, status, attempts, created_at, updated_at)"
                " VALUES(?,?,'pending',0,?,?)",
                (kind, body, now, now),
            )
            return cur.lastrowid

    def next_memory_job(self) -> dict | None:
        """取最早的待处理任务；不在这里改状态，失败重试要排到队尾。"""
        with self._lock, self._conn() as c:
            row = c.execute(
                "SELECT * FROM memory_jobs WHERE status='pending' ORDER BY id LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def update_memory_job(self, job_id: int, status: str, attempts: int | None = None,
                          error: str | None = None) -> None:
        with self._lock, self._conn() as c:
            if attempts is None:
                c.execute(
                    "UPDATE memory_jobs SET status=?, error=?, updated_at=? WHERE id=?",
                    (status, error, _now(), job_id),
                )
            else:
                c.execute(
                    "UPDATE memory_jobs SET status=?, attempts=?, error=?, updated_at=? WHERE id=?",
                    (status, attempts, error, _now(), job_id),
                )
            if status != "pending":
                self._prune_terminal_locked(c)

    TERMINAL_JOB_STATUSES = ("done", "skipped", "failed")

    def _prune_terminal_locked(self, c, keep: int = 200, days: int = 7) -> int:
        """终态任务只留最近 keep 条、最近 days 天：队列是流水，不是要长期攒的账。"""
        cutoff = (datetime.now() - timedelta(days=max(1, int(days)))).strftime(
            "%Y-%m-%d %H:%M:%S")
        marks = ",".join("?" for _ in self.TERMINAL_JOB_STATUSES)
        cur = c.execute(
            f"DELETE FROM memory_jobs WHERE status IN ({marks}) AND ("
            f"  updated_at < ? OR id NOT IN ("
            f"    SELECT id FROM memory_jobs WHERE status IN ({marks}) "
            f"    ORDER BY updated_at DESC, id DESC LIMIT ?))",
            (*self.TERMINAL_JOB_STATUSES, cutoff, *self.TERMINAL_JOB_STATUSES, max(1, int(keep))),
        )
        return int(cur.rowcount or 0)

    def prune_terminal_memory_jobs(self, keep: int = 200, days: int = 7) -> int:
        with self._lock, self._conn() as c:
            return self._prune_terminal_locked(c, keep, days)

    def list_memory_jobs(self, status: str | None = None, limit: int = 50) -> list[dict]:
        limit = max(1, min(int(limit), 500))
        with self._lock, self._conn() as c:
            if status:
                rows = c.execute(
                    "SELECT * FROM memory_jobs WHERE status=? ORDER BY id DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM memory_jobs ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(r) for r in rows]

    def retry_failed_memory_jobs(self) -> int:
        """把失败到终态的任务重置为待处理（attempts 清零），返回重放条数。"""
        with self._lock, self._conn() as c:
            cur = c.execute(
                "UPDATE memory_jobs SET status='pending', attempts=0, error=NULL, updated_at=? "
                "WHERE status='failed'",
                (_now(),),
            )
            return int(cur.rowcount or 0)

    def memory_job_stats(self) -> dict:
        counts = {"pending": 0, "done": 0, "skipped": 0, "failed": 0}
        with self._lock, self._conn() as c:
            rows = c.execute("SELECT status, COUNT(*) FROM memory_jobs GROUP BY status").fetchall()
        for status, n in rows:
            counts[str(status)] = int(n)
        return counts

    def memory_job_pending_count(self) -> int:
        with self._lock, self._conn() as c:
            return c.execute(
                "SELECT COUNT(*) FROM memory_jobs WHERE status='pending'"
            ).fetchone()[0]

    def clear_memory_jobs(self) -> None:
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM memory_jobs")