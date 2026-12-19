"""会话列表、下拉与会话时间线读数。"""

from __future__ import annotations

import asyncio

from ggbot.util.media import attachments_view
from ggbot.util.session import (
    GLOBAL_SESSION_ID, SYSTEM_SESSION_ID, session_label,
)

from .query import _Q

SESSIONS_LIMIT = 500
TIMELINE_LIMIT = 200
TIMELINE_LIMIT_MAX = 1000


async def _ds_sessions(p, q: _Q) -> dict:
    return {"sessions": await asyncio.to_thread(_live_sessions, p, SESSIONS_LIMIT)}


async def _ds_session_options(p, q: _Q) -> dict:
    """日程页只要下拉：不付 list_sessions 的会话计数与最后一条。"""
    return {"sessions": await asyncio.to_thread(_live_session_options, p, SESSIONS_LIMIT)}


def _live_sessions(p, limit: int) -> list[dict]:
    rows = [r for r in p.storage.list_sessions(limit)
            if r.get("id") not in (GLOBAL_SESSION_ID, SYSTEM_SESSION_ID)]
    live = {s["sid"]: s for s in (p.presence.status().get("sessions") or [])}

    def fill(row: dict) -> dict:
        sid = row.get("id")
        row["label"] = session_label(sid)
        row["live"] = live.get(sid) or {
            "state": "offline", "reason": "idle", "remaining_sec": 0, "idle_sec": None}
        return row

    return [fill(row) for row in rows]


def _live_session_options(p, limit: int) -> list[dict]:
    """下拉只需要 label/id；系统与全局不是可筛选的会话，直接不进载荷。"""
    out = []
    for row in p.storage.list_session_options(limit):
        sid = row.get("id")
        if sid in (GLOBAL_SESSION_ID, SYSTEM_SESSION_ID):
            continue
        row["label"] = session_label(sid)
        out.append(row)
    return out


def _timeline_snapshot(p, limit: int, before_id: int = 0, session_id: str | None = None,
                       role: str | None = None, q: str | None = None) -> dict:
    """全局时间线快照：跨会话最新 limit 条 + 全局游标读数。

    历史上下文是一条跨会话合并的时间线，面板「上下文」页画的就是它；
    会话页只列真实会话，点进去看该会话的原始记录。
    带 before_id 时往上翻：取 id 更小的那一段，has_more 告诉面板还能不能继续翻。
    session_id / role / q 是面板的筛选条件，翻页与计数沿用同一口径。
    """
    cursor = p.storage.get_global_cursor()
    items = (p.storage.recent_messages_global_before(
                before_id, limit, session_id, role, q) if before_id
             else p.storage.recent_messages_global(limit, session_id, role, q))
    for m in items:
        m["attachments"] = attachments_view(p.cfg, m.get("attachments"))
    oldest = int(items[0]["id"]) if items else 0
    return {
        "items": items,
        "cursor": cursor,
        "unarchived": p.storage.count_messages_global(cursor),
        "total": p.storage.count_messages_global(0, session_id, role, q),
        "window": int((getattr(p.cfg, "context", None) or {}).get("max_history_messages", 1024)),
        "oldest": oldest,
        "has_more": bool(oldest) and p.storage.count_messages_before_global(
            oldest, session_id, role, q) > 0,
    }


async def _ds_timeline(p, q: _Q) -> dict:
    role = q.text("role")
    return {"timeline": await asyncio.to_thread(
        _timeline_snapshot, p,
        q.num("limit", TIMELINE_LIMIT, 1, TIMELINE_LIMIT_MAX),
        q.num("before_id", 0, 0),
        q.text("session_id") or None,
        role if role in ("user", "assistant") else None,
        q.text("q") or None)}