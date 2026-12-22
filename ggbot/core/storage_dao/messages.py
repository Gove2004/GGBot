"""消息与积压：两条时间线（read_state / reply_state）的读写。"""

from __future__ import annotations

import json
import re

from ggbot.core.storage_meta import (
    READ_READ, READ_UNREAD, REPLY_ANSWERED, REPLY_BACKLOG, REPLY_FAILED,
    REPLY_NONE, REPLY_SKIPPED, _now, _row_to_dict,
)


class MessageDAO:
    """messages 表：落消息、去重、@ 补标、积压读入与回合消费、引用/发送者反查。"""

    def add_message(
        self,
        session_id: str,
        role: str,
        sender: str,
        content: str,
        attachments: list | None = None,
        msg_id: str | None = None,
        msg_seq: int | None = None,
        event_id: str | None = None,
        is_at: bool = False,
        passive_ok: bool | None = None,
        read_state: str | None = None,
        reply_state: str | None = None,
        sender_name: str | None = None,
        ts: str | None = None,
        *,
        with_status: bool = False,
    ) -> int | tuple[int, bool]:
        """落一条消息；ts 默认取落库时刻，入站带平台事件时间时按事件时间记。

        被动回复窗口卡的是「消息在平台上是什么时候发的」，不是「本进程什么时候收到」：
        重启后重放的旧事件如果按 now 入库，就会拿走一个早就过期的 msg_id 去撞平台。

        msg_id 非空时由部分唯一索引 + INSERT OR IGNORE 兜底：并发投递同一条只留一行；
        with_status=True 时返回 (row_id, created)，供调用方在发现重复后不再重复处理。
        """
        if passive_ok is None:
            passive_ok = is_at
        # 两条线各归各：助手的话是自己说的（已读、不需要回复），用户的话进来就是未读 + 待处理
        if read_state is None:
            read_state = READ_READ if role == "assistant" else READ_UNREAD
        if reply_state is None:
            reply_state = REPLY_NONE if role == "assistant" else REPLY_BACKLOG
        with self._lock, self._conn() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO messages(session_id, role, sender, sender_name, content, "
                "attachments, msg_id, msg_seq, event_id, is_at, passive_ok, read_state, reply_state, ts) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    session_id,
                    role,
                    sender,
                    sender_name,
                    content,
                    json.dumps(attachments or [], ensure_ascii=False),
                    msg_id,
                    msg_seq,
                    event_id,
                    1 if is_at else 0,
                    1 if passive_ok else 0,
                    read_state,
                    reply_state,
                    ts or _now(),
                ),
            )
            created = cur.rowcount > 0
            row_id = cur.lastrowid
            if not created and msg_id:
                hit = c.execute("SELECT id FROM messages WHERE msg_id=?", (msg_id,)).fetchone()
                row_id = int(hit[0]) if hit else 0
        return (row_id, created) if with_status else row_id

    def message_exists(self, msg_id: str) -> bool:
        if not msg_id:
            return False
        with self._lock, self._conn() as c:
            return c.execute("SELECT 1 FROM messages WHERE msg_id=?", (msg_id,)).fetchone() is not None

    def mark_message_at(self, msg_id: str, event_id: str | None = None) -> bool:
        """给已入库的那行补上 @ 标记，返回是否真的改过（没改过 = 本来就是 @ 或行不在）。

        同一条群消息平台会推两次：全量事件先到时未必认出是被@本机器人，随后的 @ 事件才确定。
        只挪标记、不插第二条，正文与状态都不动。
        """
        if not msg_id:
            return False
        with self._lock, self._conn() as c:
            cur = c.execute(
                "UPDATE messages SET is_at=1, passive_ok=1, "
                "event_id=CASE WHEN ?<>'' AND (event_id IS NULL OR event_id='') THEN ? ELSE event_id END "
                "WHERE msg_id=? AND role='user' AND is_at=0",
                (event_id or "", event_id, msg_id),
            )
            return cur.rowcount > 0

    def get_recent_messages(self, session_id: str, limit: int = 50) -> list[dict]:
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT * FROM messages WHERE session_id=? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [_row_to_dict(r) for r in reversed(rows)]

    def get_messages_before(self, session_id: str, before_id: int,
                            limit: int = 100) -> list[dict]:
        """会话详情向上翻：id < before_id 的最近 limit 条（按 id 升序返回）。"""
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT * FROM messages WHERE session_id=? AND id<? "
                "ORDER BY id DESC LIMIT ?",
                (session_id, int(before_id), max(1, int(limit))),
            ).fetchall()
        return [_row_to_dict(r) for r in reversed(rows)]

    def get_recent_messages_after(self, session_id: str, limit: int = 1024,
                                  after_id: int = 0) -> list[dict]:
        """按会话独立的历史窗口：该会话归档游标之后的最近 limit 条（按 id 升序返回）。

        每个会话各看各的历史，A 群的话不进 B 群的上下文；锚在该会话游标上追加式增长
        （游标只在归档消化时前移），保住缓存前缀。待处理（waiting）不进历史——它们在本轮里。
        """
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT * FROM messages WHERE session_id=? AND reply_state<>? AND id>? "
                "ORDER BY id DESC LIMIT ?",
                (session_id, REPLY_BACKLOG, int(after_id), max(1, int(limit))),
            ).fetchall()
        return [_row_to_dict(r) for r in reversed(rows)]

    def count_messages_global(self, after_id: int = 0, session_id: str | None = None,
                              role: str | None = None, q: str | None = None) -> int:
        """面板跨会话消息浏览的条数：给面板算「游标之后还有多少条」/筛选后的总数。"""
        where, params = self._global_where(session_id, role, q)
        clauses = ["m.id>?"] + ([f"({where})"] if where else [])
        sql = f"SELECT COUNT(*) FROM messages m WHERE {' AND '.join(clauses)}"
        with self._lock, self._conn() as c:
            return c.execute(sql, [int(after_id)] + params).fetchone()[0]

    def latest_replyable_message(self, session_id: str, since: str) -> dict | None:
        """本会话窗口内最近一条可被动回复的用户消息（被动回复锚点）。

        ts 是 "YYYY-MM-DD HH:MM:SS"，字典序即时间序，所以过期判断直接拿字符串比。
        """
        if not session_id:
            return None
        with self._lock, self._conn() as c:
            row = c.execute(
                "SELECT msg_id, event_id, ts FROM messages WHERE session_id=? AND role='user' "
                "AND passive_ok=1 AND msg_id IS NOT NULL AND msg_id<>'' AND ts>=? "
                "ORDER BY id DESC LIMIT 1",
                (session_id, since),
            ).fetchone()
        return dict(row) if row else None

    def find_message_id(self, session_id: str, needle: str) -> str | None:
        """按正文关键词找本会话最近一条有 msg_id 的消息（用于引用回复）。"""
        needle = (needle or "").strip()
        if not session_id or not needle:
            return None
        with self._lock, self._conn() as c:
            row = c.execute(
                "SELECT msg_id FROM messages WHERE session_id=? AND instr(content, ?) > 0 "
                "AND msg_id IS NOT NULL AND msg_id<>'' ORDER BY id DESC LIMIT 1",
                (session_id, needle),
            ).fetchone()
        return row["msg_id"] if row else None

    def find_sender_openid(self, name: str, session_id: str | None = None,
                           tag: str | None = None) -> str | None:
        """按昵称反查 openid：先找本会话发言者，再找全库，最后找显式权限成员。

        上下文里的 @ 带 `#4位短 id`（见 util.text 的昵称标注）。同名的人不止一个时，
        带 tag 按前缀取；只给纯昵称且命中多个不同 openid 就返回 None——宁可让模型看到
        原文，也不能把 @小明 指到另一个小明头上。

        弱模型适配：它常把上下文标签「昵称#短id」整段抄进来（`鹿LwL.#A928`），或只甩
        一个短 id（`A928`）。这里先把 `#短id` 拆成 tag（同名多人时它才是准确依据），
        纯短 id 则按 openid 前缀在全库找——接住模型实际会给的形状，而不是让它反复撞墙。
        """
        name = (name or "").strip().lstrip("@").strip()
        if not name:
            return None
        m = re.match(r"^(.*?)#([0-9A-Fa-f]{4,8})$", name)
        if m:
            name = m.group(1).strip()
            tag = tag or m.group(2)
        tag = (tag or "").strip().lower()
        # 只给了短 id（拆完名字为空，或整段就是 4–8 位十六进制）：按 openid 前缀找
        bare_tag = tag if not name else (name.lower() if not tag and re.fullmatch(r"[0-9A-Fa-f]{4,8}", name) else "")
        if bare_tag:
            hit = self._find_by_tag(bare_tag)
            if hit or not name:
                return hit
        if not name:
            return None
        like = f"{tag}%" if tag else None
        with self._lock, self._conn() as c:
            def pick(sql: str, params: tuple) -> tuple[bool, str | None]:
                rows = c.execute(sql, params).fetchall()
                ids = {r[0] for r in rows if r[0]}
                if len(ids) > 1:
                    return (True, None)   # 有歧义：这一层就停下，别往更大范围猜
                return (bool(ids), next(iter(ids), None))

            if session_id:
                sql = ("SELECT DISTINCT sender FROM messages WHERE session_id=? AND role='user' "
                       "AND sender_name=? AND sender IS NOT NULL AND sender<>''")
                params: tuple = (session_id, name)
                if like:
                    sql += " AND sender LIKE ?"
                    params += (like,)
                found, oid = pick(sql, params)
                if found:
                    return oid
            sql = ("SELECT DISTINCT sender FROM messages WHERE role='user' AND sender_name=? "
                   "AND sender IS NOT NULL AND sender<>''")
            params = (name,)
            if like:
                sql += " AND sender LIKE ?"
                params += (like,)
            found, oid = pick(sql, params)
            if found:
                return oid
            sql = "SELECT DISTINCT openid FROM actors WHERE name=?"
            params = (name,)
            if like:
                sql += " AND openid LIKE ?"
                params += (like,)
            found, oid = pick(sql, params)
            return oid if found else None

    def _find_by_tag(self, tag: str) -> str | None:
        """只给短 id 时按 openid 前缀反查：全库发言者优先，其次权限成员；命中多个不猜。"""
        like = f"{tag.lower()}%"
        with self._lock, self._conn() as c:
            ids = {r[0] for r in c.execute(
                "SELECT DISTINCT sender FROM messages WHERE role='user' AND sender LIKE ? "
                "AND sender IS NOT NULL AND sender<>''", (like,)) if r[0]}
            if len(ids) == 1:
                return next(iter(ids))
            if len(ids) > 1:
                return None
            ids = {r[0] for r in c.execute(
                "SELECT DISTINCT openid FROM actors WHERE openid LIKE ?", (like,)) if r[0]}
            return next(iter(ids)) if len(ids) == 1 else None

    def sender_candidates(self, name: str) -> list[dict]:
        """按昵称列出可能的目标（重名消歧用）：每个 openid 带最近一次发言的会话。

        聊天历史不再铺 #代号，同名多人时由 send_to 拿这份候选回给模型，按 openid 精确指定。
        """
        name = (name or "").strip().lstrip("@").strip()
        if not name:
            return []
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT sender AS openid, session_id, MAX(id) AS last_id FROM messages "
                "WHERE role='user' AND sender_name=? AND sender IS NOT NULL AND sender<>'' "
                "GROUP BY sender ORDER BY last_id DESC", (name,)).fetchall()
            out = [{"openid": r["openid"], "session_id": r["session_id"]} for r in rows]
            if not out:
                out = [{"openid": r["openid"], "session_id": None}
                       for r in c.execute("SELECT openid FROM actors WHERE name=?", (name,))]
            return out

    def get_backlog_messages(self, session_id: str, limit: int = 1000) -> list[dict]:
        """待处理积压：reply_state='waiting'，按到达顺序。"""
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT * FROM messages WHERE session_id=? AND reply_state=? "
                "AND role='user' ORDER BY id ASC LIMIT ?",
                (session_id, REPLY_BACKLOG, limit),
            ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def list_backlog_ids(self, session_id: str, exclude_msg_id: str | None = None) -> list[str]:
        """本会话全部待处理消息的 msg_id（用于按上限读入后统一置已读）。"""
        sql = ("SELECT msg_id FROM messages WHERE session_id=? AND reply_state=? "
               "AND role='user' AND msg_id IS NOT NULL")
        params: list[str] = [session_id, REPLY_BACKLOG]
        if exclude_msg_id:
            sql += " AND msg_id<>?"
            params.append(exclude_msg_id)
        with self._lock, self._conn() as c:
            return [r["msg_id"] for r in c.execute(sql, params).fetchall()]

    def mark_backlog_read(self, msg_ids: list[str]) -> int:
        """只读不回：读进上下文 + 结束回复需求（上线读积压、在线窗口超上限时最旧的几条）。

        只动还挂着 waiting 的行——已经回过的消息不能被"读一遍"抹掉结果。
        """
        if not msg_ids:
            return 0
        with self._lock, self._conn() as c:
            # 逐条 UPDATE 累加行数：executemany 之后 SELECT changes() 只报最后一条语句
            return sum(
                c.execute(
                    "UPDATE messages SET read_state=?, reply_state=? "
                    "WHERE msg_id=? AND reply_state=?",
                    (READ_READ, REPLY_NONE, m, REPLY_BACKLOG),
                ).rowcount
                for m in msg_ids
            )

    def finish_backlog(self, msg_ids: list[str], reply_state: str) -> None:
        """回合消费掉这批：读进上下文 + 记下结果（answered / failed / skipped）。"""
        if not msg_ids:
            return
        if reply_state not in (REPLY_ANSWERED, REPLY_FAILED, REPLY_SKIPPED):
            raise ValueError(f"回合结果只能是 answered/failed/skipped，收到 {reply_state!r}")
        with self._lock, self._conn() as c:
            c.executemany(
                "UPDATE messages SET read_state=?, reply_state=? "
                "WHERE msg_id=? AND reply_state=?",
                [(READ_READ, reply_state, m, REPLY_BACKLOG) for m in msg_ids],
            )

    def backlog_sessions(self) -> list[dict]:
        """有未读的会话汇总（上线窗口排队用）：待回数、最早一条 id、最后时间、@ 数。"""
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT session_id, COUNT(*) AS pending, MIN(id) AS first_id, "
                "MAX(ts) AS last_ts, SUM(CASE WHEN is_at=1 THEN 1 ELSE 0 END) AS at_count "
                "FROM messages WHERE reply_state=? AND role='user' "
                "GROUP BY session_id ORDER BY first_id ASC",
                (REPLY_BACKLOG,),
            ).fetchall()
        return [dict(r) for r in rows]

    def count_backlog(self, session_id: str | None = None) -> int:
        with self._lock, self._conn() as c:
            if session_id:
                return c.execute(
                    "SELECT COUNT(*) FROM messages WHERE reply_state=? AND session_id=?",
                    (REPLY_BACKLOG, session_id),
                ).fetchone()[0]
            return c.execute(
                "SELECT COUNT(*) FROM messages WHERE reply_state=?", (REPLY_BACKLOG,)
            ).fetchone()[0]

    @staticmethod
    def _global_where(session_id: str | None = None, role: str | None = None,
                      q: str | None = None) -> tuple[str, list]:
        """面板时间线的筛选条件（别名固定为 m，调用方自己拼进 WHERE）。"""
        where, params = [], []
        if session_id:
            where.append("m.session_id=?")
            params.append(session_id)
        if role:
            where.append("m.role=?")
            params.append(role)
        if q:
            # 面板搜索是「包含」匹配：q 里的 % 和 _ 是 LIKE 通配符，必须按字面量转义，
            # 否则搜一个 % 就命中全表（口径与 kvdb 的 _like_prefix 一致）
            needle = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            like = f"%{needle}%"
            where.append("(m.content LIKE ? ESCAPE '\\' OR m.sender_name LIKE ? ESCAPE '\\')")
            params.extend((like, like))
        return " AND ".join(where), params

    def recent_messages_global(
        self, limit: int = 100, session_id: str | None = None, role: str | None = None,
        q: str | None = None,
    ) -> list[dict]:
        where, params = self._global_where(session_id, role, q)
        sql = (
            "SELECT m.*, s.key AS skey FROM messages m JOIN sessions s ON s.id=m.session_id "
            + (f"WHERE {where} " if where else "")
            + "ORDER BY m.id DESC LIMIT ?"
        )
        params.append(limit)
        with self._lock, self._conn() as c:
            rows = c.execute(sql, params).fetchall()
        return [_row_to_dict(r) for r in reversed(rows)]

    def recent_messages_global_before(self, before_id: int, limit: int = 200,
                                      session_id: str | None = None,
                                      role: str | None = None,
                                      q: str | None = None) -> list[dict]:
        """面板跨会话消息浏览向上翻：id < before_id 的最近 limit 条（按 id 升序返回）。

        筛选条件跟着翻页一起收窄：翻出来的每一页都属于同一个口径。
        """
        where, params = self._global_where(session_id, role, q)
        clauses = ["m.id<?"] + ([f"({where})"] if where else [])
        sql = (
            "SELECT m.*, s.key AS skey FROM messages m JOIN sessions s ON s.id=m.session_id "
            f"WHERE {' AND '.join(clauses)} ORDER BY m.id DESC LIMIT ?"
        )
        args = [int(before_id)] + params + [max(1, int(limit))]
        with self._lock, self._conn() as c:
            rows = c.execute(sql, args).fetchall()
        return [_row_to_dict(r) for r in reversed(rows)]

    def count_messages_before_global(self, before_id: int, session_id: str | None = None,
                                     role: str | None = None, q: str | None = None) -> int:
        """id < before_id 且符合筛选条件的消息条数：判断还能不能继续翻。"""
        where, params = self._global_where(session_id, role, q)
        clauses = ["m.id<?"] + ([f"({where})"] if where else [])
        sql = f"SELECT COUNT(*) FROM messages m WHERE {' AND '.join(clauses)}"
        with self._lock, self._conn() as c:
            return int(c.execute(sql, [int(before_id)] + params).fetchone()[0])