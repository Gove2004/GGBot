"""会话与归档游标。"""

from __future__ import annotations

from ggbot.core.storage_meta import REPLY_BACKLOG, _now, _row_to_dict


class SessionDAO:
    """sessions 表：会话取建、目标反查、归档游标、会话列表与单会话上下文清理。"""

    def get_or_create_session(self, key: str, scene: str = "group") -> str:
        """按 key（如 group:{gid} / c2c:{openid}）取或建会话；**session id 直接等于 key**，
        保留场景前缀（group:/c2c:），供展示层区分群聊/私聊，且天然按会话隔离。
        旧库（uuid 哈希 id）数据视为已污染：清空 messages/sessions 后重建（见 reset_chat_data）。"""
        with self._lock, self._conn() as c:
            row = c.execute("SELECT id FROM sessions WHERE key=?", (key,)).fetchone()
            if row:
                c.execute("UPDATE sessions SET updated_at=? WHERE id=?", (_now(), row["id"]))
                return row["id"]
            c.execute(
                "INSERT INTO sessions(id, key, scene, created_at, updated_at) VALUES(?,?,?,?,?)",
                (key, key, scene, _now(), _now()),
            )
            return key

    def session_target(self, session_id: str) -> tuple[str, str] | None:
        """反查会话的发送目标与场景。

        session_id 即 sessions.key（group:<openid> / c2c:<openid>），
        这里统一从库里取，兼容历史数据。
        """
        with self._lock, self._conn() as c:
            row = c.execute("SELECT key FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not row:
            return None
        key = (row["key"] or "").strip()
        if ":" in key:
            prefix, _, rest = key.partition(":")
            return rest, ("group" if prefix == "group" else "c2c")
        return (key or None, "group")

    def get_archive_cursor(self, session_id: str) -> int:
        """已归档到的消息 id（该 id 及更早的历史已进入长期记忆）。"""
        with self._lock, self._conn() as c:
            row = c.execute(
                "SELECT archived_upto FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
            return int(row["archived_upto"] or 0) if row else 0

    def set_archive_cursor(self, session_id: str, message_id: int) -> None:
        with self._lock, self._conn() as c:
            c.execute(
                "UPDATE sessions SET archived_upto=? WHERE id=?", (int(message_id), session_id)
            )

    def get_archive_batch(
        self, session_id: str, after_id: int, before_id: int, limit: int
    ) -> list[dict]:
        """待归档的历史消息：id 在 (after_id, before_id) 之间，按时间正序。
        after_id 是归档游标，before_id 是本轮留在窗口里的第一条（不进这一批）。"""
        if limit <= 0 or before_id <= after_id:
            return []
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT * FROM messages WHERE session_id=? AND id>? AND id<? "
                "ORDER BY id ASC LIMIT ?",
                (session_id, int(after_id), int(before_id), int(limit)),
            ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def list_sessions(self, limit: int = 200) -> list[dict]:
        """会话列表（面板/CLI）：带消息数、待处理数、最后一条消息。"""
        with self._lock, self._conn() as c:
            rows = c.execute(
                f"""
                WITH agg AS (
                    SELECT session_id,
                           COUNT(*) AS message_count,
                           SUM(CASE WHEN reply_state='{REPLY_BACKLOG}' THEN 1 ELSE 0 END)
                               AS waiting_count,
                           MAX(ts) AS last_ts,
                           MAX(id) AS last_id
                    FROM messages
                    GROUP BY session_id
                )
                SELECT s.id, s.key, s.scene, s.created_at, s.updated_at,
                       COALESCE(agg.message_count, 0) AS message_count,
                       COALESCE(agg.waiting_count, 0) AS waiting_count,
                       agg.last_ts AS last_ts,
                       lm.content AS last_message,
                       lm.role AS last_role
                FROM sessions s
                LEFT JOIN agg ON agg.session_id = s.id
                LEFT JOIN messages lm ON lm.id = agg.last_id
                ORDER BY COALESCE(agg.last_ts, s.updated_at) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def count_sessions(self) -> int:
        """面板会话总数（排除内部系统/全局会话），用于截断提示。"""
        with self._lock, self._conn() as c:
            return c.execute(
                "SELECT COUNT(*) FROM sessions WHERE id NOT IN (?, ?)",
                ("global:timeline", "system:0000"),
            ).fetchone()[0]

    def list_session_options(self, limit: int = 500) -> list[dict]:
        """只给面板下拉用的轻量会话清单：id / key / scene，不算消息计数与最后一条。

        日程页每 5 秒轮询一次，下拉只需要 label/id；list_sessions 的每会话多条
        相关子查询在这个场景里纯属白付。
        """
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT id, key, scene FROM sessions "
                "ORDER BY updated_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_session(self, session_id: str) -> dict | None:
        with self._lock, self._conn() as c:
            row = c.execute(
                f"""
                SELECT s.id, s.key, s.scene, s.created_at, s.updated_at,
                       COALESCE(agg.message_count, 0) AS message_count,
                       COALESCE(agg.waiting_count, 0) AS waiting_count,
                       agg.last_ts AS last_ts
                FROM sessions s
                LEFT JOIN (
                    SELECT session_id,
                           COUNT(*) AS message_count,
                           SUM(CASE WHEN reply_state='{REPLY_BACKLOG}' THEN 1 ELSE 0 END)
                               AS waiting_count,
                           MAX(ts) AS last_ts
                    FROM messages WHERE session_id=? GROUP BY session_id
                ) agg ON agg.session_id = s.id
                WHERE s.id=?
                """,
                (session_id, session_id),
            ).fetchone()
        return dict(row) if row else None

    def last_message_id(self, session_id: str) -> int:
        """本会话最新一条消息的 id（没有消息时 0）：整会话归档要拿它当上界。"""
        with self._lock, self._conn() as c:
            row = c.execute(
                "SELECT MAX(id) AS mx FROM messages WHERE session_id=?", (session_id,)
            ).fetchone()
        return int(row["mx"] or 0) if row else 0

    def clear_session_context(self, session_id: str) -> dict:
        """清空单个会话的上下文（消息、归档游标与出站记账），保留会话本身与记忆。"""
        with self._lock, self._conn() as c:
            n = c.execute("SELECT COUNT(*) FROM messages WHERE session_id=?", (session_id,)).fetchone()[0]
            c.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            # 锚点与发送回执是这批消息的账：消息没了还留着，面板会显示「消息已清空、出站记录还在」
            c.execute("DELETE FROM reply_anchors WHERE session_id=?", (session_id,))
            c.execute("DELETE FROM sends WHERE session_id=?", (session_id,))
            c.execute(
                "UPDATE sessions SET archived_upto=0, updated_at=? WHERE id=?",
                (_now(), session_id),
            )
        return {"messages": n}

    def delete_session(self, session_id: str) -> dict:
        """整条会话删掉：会话行 + 消息 + 锚点 + 出站回执 + 该会话的日程。

        日程一起删是因为它们到点会照着 session_id 找目标，会话没了还留着就是一到点
        把话发进一个刚被删掉的会话（下一条消息又会把它建回来）。
        **长期记忆保留**：记忆按会话隔离，删会话不顺手抹掉它的记忆（避免误删），要清走记忆页。
        """
        with self._lock, self._conn() as c:
            n = c.execute("SELECT COUNT(*) FROM messages WHERE session_id=?", (session_id,)).fetchone()[0]
            t = c.execute("SELECT COUNT(*) FROM schedules WHERE session_id=?",
                          (session_id,)).fetchone()[0]
            c.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            c.execute("DELETE FROM reply_anchors WHERE session_id=?", (session_id,))
            c.execute("DELETE FROM sends WHERE session_id=?", (session_id,))
            c.execute("DELETE FROM schedules WHERE session_id=?", (session_id,))
            c.execute("DELETE FROM sessions WHERE id=?", (session_id,))
        return {"messages": n, "schedules": t}