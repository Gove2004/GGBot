"""外壳读数与会话资源：在线态轮询、会话详情/清空/删除、全局归档。"""

from __future__ import annotations

import asyncio
import logging

from fastapi import HTTPException, Request

from ggbot.core.runtime_stats import runtime
from ggbot.util.media import attachments_view
from ggbot.util.session import (
    GLOBAL_LABEL, GLOBAL_SESSION_ID, SYSTEM_SESSION_ID, SYSTEM_SESSION_LABEL,
    session_label,
)
from ggbot.web.guards import panel_of, protected_router

from .common import (
    SEND_RECEIPTS, SESSION_DETAIL_LIMIT, SESSION_DETAIL_MAX,
    _int_query, _stats_snapshot,
)

logger = logging.getLogger("ggbot.web")
router = protected_router()


@router.get("/api/shell")
async def shell(request: Request):
    p = panel_of(request)
    # 在线态只算一次：以前 /api/status 与 /api/stats 各自跑一遍 presence.status()，
    # 面板每秒打两次卡，两份读数还可能对不上。两次读库都挪到线程里，不占事件循环。
    live = await asyncio.to_thread(p.presence.status)
    out = await asyncio.to_thread(_stats_snapshot, p.storage)
    out["online_sessions"] = live.get("online_sessions", 0)
    out["state"] = live.get("state", "offline")
    out["runtime"] = runtime.snapshot()
    out["env"] = await asyncio.to_thread(p.env)
    return {"status": live, "stats": out}


def _session_payload(p, sid: str, before: int, limit: int) -> dict | None:
    """会话详情整段读库都放线程里跑，避免大库上卡住收发事件循环。"""
    def with_media(rows):
        for m in rows:
            m["attachments"] = attachments_view(p.cfg, m.get("attachments"))
        return rows

    if sid == GLOBAL_SESSION_ID:
        return {
            "session": {"id": sid, "label": GLOBAL_LABEL, "virtual": True,
                        "message_count": p.storage.count_messages_global(),
                        "waiting_count": 0},
            "messages": with_media(
                p.storage.recent_messages_global_before(before, limit) if before
                else p.storage.recent_messages_global(limit)),
            "total": p.storage.count_messages_global(),
            "sends": [],
        }
    if sid == SYSTEM_SESSION_ID:
        p.storage.get_or_create_session(sid, "system")
    row = p.storage.get_session(sid)
    if not row:
        return None
    row["label"] = SYSTEM_SESSION_LABEL if sid == SYSTEM_SESSION_ID else session_label(sid)
    return {
        "session": row,
        "messages": with_media(
            p.storage.get_messages_before(sid, before, limit) if before
            else p.storage.get_recent_messages(sid, limit)),
        "total": int(row.get("message_count") or 0),
        # 出站回执：被动回复有没有被平台拒、什么时候降成了主动，看这一份就够，不用翻日志
        "sends": p.storage.recent_sends(sid, SEND_RECEIPTS),
    }


@router.get("/api/sessions/{sid}/messages")
async def session_messages(sid: str, request: Request):
    p = panel_of(request)
    limit = _int_query(request, "limit", SESSION_DETAIL_LIMIT, 1, SESSION_DETAIL_MAX)
    before = _int_query(request, "before_id", 0, 0, 2**31 - 1)
    payload = await asyncio.to_thread(_session_payload, p, sid, before, limit)
    if payload is None:
        raise HTTPException(status_code=404, detail="session not found")
    return payload


@router.delete("/api/sessions/{sid}/context")
async def session_clear(sid: str, request: Request):
    p = panel_of(request)
    if sid == GLOBAL_SESSION_ID:
        raise HTTPException(status_code=400, detail="全局会话是聚合视图，不能清空")
    if not await asyncio.to_thread(p.storage.get_session, sid):
        raise HTTPException(status_code=404, detail="session not found")
    if p.presence is not None:
        await p.presence.forget_session(sid)
    removed = await asyncio.to_thread(p.storage.clear_session_context, sid)
    logger.info("Web 清理会话上下文 %s: %d 条消息", session_label(sid), removed["messages"])
    return {"ok": True, **removed}


@router.post("/api/context/archive")
async def context_archive(request: Request):
    """把全局游标之后的全部历史一次性提炼进长期记忆。

    v4.0 的上下文是一条跨会话时间线，整库归档不再按会话切；提炼走满窗归档同一条
    路径，只是不限消化量。消息本身保留（面板仍要展示时间线），推进的只有全局游标。
    """
    p = panel_of(request)
    archiver = getattr(p.presence, "archiver", None)
    if archiver is None:
        raise HTTPException(status_code=503, detail="归档未就绪（Presence 未装配）")
    # 请求被客户端/代理断开时也让批处理跑完：避免记忆已写、游标没推进的重复提炼
    out = await asyncio.shield(archiver.archive_all_global())
    if not out["ok"]:
        raise HTTPException(status_code=409, detail=out["error"])
    logger.info("Web 全局时间线转记忆: %d 条消息 / %d 批 → 入队 %d 条，游标 #%d",
                out["messages"], out["batches"], out["queued"], out["cursor"])
    return out


@router.delete("/api/sessions/{sid}")
async def session_delete(sid: str, request: Request):
    """删掉整条会话：会话行、消息、锚点、出站回执与它的日程；长期记忆保留。"""
    p = panel_of(request)
    if sid == GLOBAL_SESSION_ID:
        raise HTTPException(status_code=400, detail="全局会话是聚合视图，不能删除")
    if not await asyncio.to_thread(p.storage.get_session, sid):
        raise HTTPException(status_code=404, detail="session not found")
    if p.presence is not None:
        await p.presence.forget_session(sid)
    removed = await asyncio.to_thread(p.storage.delete_session, sid)
    logger.info("Web 删除会话 %s: %d 条消息 · %d 条日程（记忆保留）",
                session_label(sid), removed["messages"], removed["schedules"])
    return {"ok": True, **removed}