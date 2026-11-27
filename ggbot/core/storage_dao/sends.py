"""出站记账：被动回复锚点与发送回执。"""

from __future__ import annotations

from ggbot.core.storage_meta import _now


class SendDAO:
    """reply_anchors / sends 表：锚点序号、过期清理、发送回执流水。"""

    def get_reply_anchor(self, session_id: str, msg_id: str) -> dict | None:
        """某条消息作为被动回复锚点用到哪了（next_seq = 下一次要占的序号）。"""
        if not session_id or not msg_id:
            return None
        with self._lock, self._conn() as c:
            row = c.execute(
                "SELECT * FROM reply_anchors WHERE session_id=? AND msg_id=?",
                (session_id, msg_id),
            ).fetchone()
        return dict(row) if row else None

    def save_reply_anchor(self, session_id: str, msg_id: str, *, event_id: str | None,
                          scene: str, next_seq: int, expires_at: str) -> None:
        """记下这一轮真正用到的锚点与下一个序号；同一个锚点只留一行。

        expires_at 只在第一次写这条锚点时落地（ON CONFLICT 不覆盖它）：被动窗口从这条消息
        第一次被回起算，反复回同一条不会把窗口越拖越长。
        """
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO reply_anchors(session_id, msg_id, event_id, scene, next_seq, "
                "expires_at, updated_at) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(session_id, msg_id) DO UPDATE SET "
                "event_id=excluded.event_id, scene=excluded.scene, "
                "next_seq=excluded.next_seq, updated_at=excluded.updated_at",
                (session_id, msg_id, event_id, scene, int(next_seq), expires_at, _now()),
            )

    def prune_reply_anchors(self) -> int:
        """删掉已经过期的锚点（过了被动窗口，next_seq 再排下去也没用）。"""
        with self._lock, self._conn() as c:
            c.execute("DELETE FROM reply_anchors WHERE expires_at<?", (_now(),))
            return c.execute("SELECT changes()").fetchone()[0]

    def add_send(self, session_id: str | None, *, msg_id: str | None, msg_seq: int | None,
                 via: str, kind: str, ok: bool, detail: str = "") -> None:
        """一条发送回执：msg_id 是这次挂着的被动锚点（主动发送为空），via 记走的路。"""
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO sends(session_id, msg_id, msg_seq, via, kind, ok, detail, ts) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (session_id, msg_id, msg_seq, via, kind, 1 if ok else 0, detail[:200], _now()),
            )

    def recent_sends(self, session_id: str | None = None, limit: int = 50) -> list[dict]:
        sql = "SELECT * FROM sends"
        params: list = []
        if session_id:
            sql += " WHERE session_id=?"
            params.append(session_id)
        params.append(limit)
        with self._lock, self._conn() as c:
            rows = c.execute(sql + " ORDER BY id DESC LIMIT ?", params).fetchall()
        return [dict(r) for r in reversed(rows)]

    def prune_sends(self, keep: int = 2000) -> int:
        """回执只留最近 keep 条：它是排查用的流水，不是要长期攒的账。"""
        with self._lock, self._conn() as c:
            c.execute(
                "DELETE FROM sends WHERE id < (SELECT COALESCE(MAX(id), 0) - ? FROM sends)",
                (int(keep),),
            )
            return c.execute("SELECT changes()").fetchone()[0]