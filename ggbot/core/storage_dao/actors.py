"""权限成员与最近发言者。"""

from __future__ import annotations

from ggbot.core.storage_meta import _now, split_subject_label, subject_key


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

    def resolve_subject(self, subject: str | None,
                        session_id: str | None = None) -> tuple[str | None, str | None]:
        """把记忆里的归属名解析成 (展示名, 稳定 openid)。

        决议顺序：`昵称#id` 的 id 前缀 → 恰好一个 actor / 本会话发言者 → 全局唯一同名。
        任何一步出现多个候选都**不猜**，只回展示名、subject_id 留空；同名不同人才不会并档。
        """
        display, tag = split_subject_label(subject)
        if not display:
            return None, None
        with self._lock, self._conn() as c:
            if tag:
                rows = c.execute(
                    "SELECT openid, name FROM actors"
                    " WHERE upper(substr(openid,1,?))=?", (len(tag), tag)).fetchall()
                if not rows:
                    rows = c.execute(
                        "SELECT DISTINCT sender AS openid, sender_name AS name FROM messages"
                        " WHERE upper(substr(sender,1,?))=?", (len(tag), tag)).fetchall()
                ids = self._unique_ids(rows, display)
                if ids:
                    oid = ids[0]
                    name = next((str(r["name"]).strip() for r in rows
                                 if r["openid"] == oid and r["name"]), display)
                    return subject_key(name) or display, oid
                return display, None
            # 可能是完整 openid（面板/CLI 直接传 id）
            row = c.execute("SELECT openid, name FROM actors WHERE openid=?",
                            (display,)).fetchone()
            if row:
                return subject_key(row["name"]) or display, row["openid"]
            # 本会话里恰好只有一个同名发言者：优先按会话消歧
            rows = []
            if session_id:
                rows = c.execute(
                    "SELECT DISTINCT sender AS openid, sender_name AS name FROM messages"
                    " WHERE sender_name=? AND session_id=?", (display, session_id)).fetchall()
                ids = self._unique_ids(rows, display)
                if ids:
                    oid = ids[0]
                    name = next((str(r["name"]).strip() for r in rows
                                 if r["openid"] == oid and r["name"]), display)
                    return subject_key(name) or display, oid
            # actors 里唯一同名
            rows = c.execute("SELECT openid, name FROM actors WHERE name=?",
                             (display,)).fetchall()
            ids = self._unique_ids(rows, display)
            if ids:
                return subject_key(rows[0]["name"]) or display, ids[0]
            # 历史消息里全局唯一同名
            rows = c.execute(
                "SELECT DISTINCT sender AS openid, sender_name AS name FROM messages"
                " WHERE sender_name=?", (display,)).fetchall()
            ids = self._unique_ids(rows, display)
            if ids:
                oid = ids[0]
                name = next((str(r["name"]).strip() for r in rows
                             if r["openid"] == oid and r["name"]), display)
                return subject_key(name) or display, oid
        return display, None

    @staticmethod
    def _unique_ids(rows, display: str) -> list[str]:
        """候选 openid 恰好一个才返回单元素；0 个或多个都算「没法唯一锚定」。"""
        ids = {str(r["openid"]) for r in rows if r["openid"]}
        return list(ids) if len(ids) == 1 else []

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