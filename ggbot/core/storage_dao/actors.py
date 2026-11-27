"""权限成员与最近发言者。"""

from __future__ import annotations

from ggbot.core.storage_meta import _now


class ActorDAO:
    """actors 表：成员等级读写；list_senders 从 messages 聚合最近发言者供权限页分配。"""

    def get_actor(self, openid: str) -> dict | None:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM actors WHERE openid=?", (openid,)).fetchone()
        return dict(row) if row else None

    def set_actor(
        self, openid: str, level: int, name: str | None = None, note: str | None = None
    ) -> dict:
        """写入/更新成员等级；未提供的字段保持原值。"""
        with self._lock, self._conn() as c:
            old = c.execute("SELECT name, note FROM actors WHERE openid=?", (openid,)).fetchone()
            c.execute(
                "INSERT INTO actors(openid, name, level, note, updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(openid) DO UPDATE SET level=excluded.level, name=excluded.name, "
                "note=excluded.note, updated_at=excluded.updated_at",
                (
                    openid,
                    name if name is not None else (old["name"] if old else None),
                    int(level),
                    note if note is not None else (old["note"] if old else None),
                    _now(),
                ),
            )
            row = c.execute("SELECT * FROM actors WHERE openid=?", (openid,)).fetchone()
        return dict(row)

    def list_actors(self) -> list[dict]:
        with self._lock, self._conn() as c:
            rows = c.execute("SELECT * FROM actors ORDER BY level DESC, updated_at DESC").fetchall()
        return [dict(r) for r in rows]

    def list_senders(self, limit: int = 200) -> list[dict]:
        """最近发言过的成员（含昵称与消息数），用于权限页展示与分配。"""
        with self._lock, self._conn() as c:
            rows = c.execute(
                """
                SELECT m.sender, m.sender_name, g.n AS messages, m.ts AS last_ts
                FROM messages m
                JOIN (
                    SELECT sender, MAX(id) AS mid, COUNT(*) AS n
                    FROM messages
                    WHERE role='user' AND sender IS NOT NULL AND sender <> ''
                    GROUP BY sender
                ) g ON m.id = g.mid
                ORDER BY m.id DESC LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]