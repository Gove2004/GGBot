"""会话列表与下拉读数。"""

from __future__ import annotations

import asyncio

from ggbot.util.session import (
    GLOBAL_SESSION_ID, SYSTEM_SESSION_ID, session_label,
)

from .query import _Q

SESSIONS_LIMIT = 500


async def _ds_sessions(p, q: _Q) -> dict:
    rows = await asyncio.to_thread(_live_sessions, p, SESSIONS_LIMIT)
    total = await asyncio.to_thread(p.storage.count_sessions)
    return {"sessions": rows, "total": total}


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
            "pending": 0, "priority": "", "last_served_ago_sec": None}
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