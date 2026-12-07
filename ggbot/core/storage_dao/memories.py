"""长期记忆：profile / event 两类条目的读写、命中强化与按作用域清理。"""

from __future__ import annotations

import uuid

from ggbot.core.storage_meta import (
    MEMORY_SCOPE_GLOBAL, MEMORY_SCOPES, _memory_filter, _now, subject_key,
)


class MemoryDAO:
    """memories 表：增删改查、容量轻量行、命中强化。"""

    def add_memory(
        self,
        session_id: str | None,
        content: str,
        type_: str = "profile",
        importance: int = 1,
        embedding: bytes | None = None,
        subject: str | None = None,
        expires_at: str | None = None,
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
                "INSERT INTO memories(id, session_id, type, content, embedding, importance, ts,"
                " subject, subject_id, source_session, source_msg_id, scope, expires_at, hit_count)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (mid, session_id, type_, content, embedding, importance, _now(),
                 subject_key(subject), subject_id, source_session, source_msg_id, scope,
                 expires_at),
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
        """全部记忆（含 embedding 字节），供向量检索与遗忘扫描。"""
        with self._lock, self._conn() as c:
            rows = c.execute("SELECT * FROM memories").fetchall()
        return [dict(r) for r in rows]

    def capacity_rows(self) -> list[dict]:
        """算容量用的轻量行：只取「该删谁」需要的几列，不搬 embedding。

        面板每次进记忆页都要读一次，全表带向量动辄几 MB，没必要。"""
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT id, type, subject, importance, ts, hit_count, last_hit_at, expires_at"
                " FROM memories").fetchall()
        return [dict(r) for r in rows]

    def update_memory(
        self,
        memory_id: str,
        content: str | None = None,
        importance: int | None = None,
        embedding: bytes | None = None,
        subject: str | None = None,
        expires_at: str | None = None,
        type_: str | None = None,
        subject_id: str | None = None,
        subject_id_set: bool = False,
        scope: str | None = None,
        source_session: str | None = None,
        source_msg_id: str | None = None,
    ) -> None:
        """按字段更新；subject / expires_at 允许写成空值（清空归属或到期时间），其余字段 None 表示不动。

        subject_id 用单独的 subject_id_set 开关：空串/None 本身也可能是「清空身份」，
        不能用 None 同时表示「不动」。
        """
        with self._lock, self._conn() as c:
            if content is not None:
                c.execute("UPDATE memories SET content=? WHERE id=?", (content, memory_id))
            if importance is not None:
                c.execute("UPDATE memories SET importance=? WHERE id=?", (importance, memory_id))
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
            if expires_at is not None:
                c.execute("UPDATE memories SET expires_at=? WHERE id=?",
                          (expires_at or None, memory_id))
        self.bump_memory_revision()

    def touch_memories(self, memory_ids: list[str]) -> None:
        """命中强化：被检索并采用过的记忆刷新时间与次数（遗忘扫描按这个时间算冷却）。"""
        if not memory_ids:
            return
        with self._lock, self._conn() as c:
            c.executemany(
                "UPDATE memories SET hit_count=hit_count+1, last_hit_at=? WHERE id=?",
                [(_now(), m) for m in memory_ids],
            )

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