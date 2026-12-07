"""面板的资源接口：外壳读数、会话、表情素材、日程、记忆——按资源走的那一半（读快照在 readers）。

一页的完整快照走 GET /api/page/<name>；这里只放写操作，加上两条不进聚合的读：
/api/shell 是每秒轮询的在线态，会话详情是点进某个会话才读的那一条。
鉴权由 router 的依赖统一带上，处理函数里不再各写一遍 `_auth(request, x_token)`。
"""

from __future__ import annotations

import asyncio
import logging
import time

from fastapi import HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ggbot.core.runtime_stats import runtime
from ggbot.llm.memory import KIND_LABELS, clamp_importance, normalize_expires
from ggbot.util.media import attachments_view
from ggbot.util.session import (
    GLOBAL_LABEL,
    GLOBAL_SESSION_ID,
    SYSTEM_SESSION_ID,
    SYSTEM_SESSION_LABEL,
    session_label,
)
from ggbot.web.guards import panel_of, protected_router

logger = logging.getLogger("ggbot.web")

# 会话详情一次给最近 100 条、出站回执一次给 10 条；往上看靠 before_id 翻
SESSION_DETAIL_LIMIT = 100
SESSION_DETAIL_MAX = 500
SEND_RECEIPTS = 10


def _int_query(request: Request, key: str, default: int, lo: int, hi: int) -> int:
    try:
        n = int(request.query_params.get(key) or default)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(hi, n))

# /api/shell 每秒轮询：概览计数缓存 3 秒。会话总量、消息总量这类数不会在 3 秒内
# 发生需要实时到秒的变化，但四次 COUNT 每秒都做会白白占着库。
_STATS_TTL_SEC = 3.0
_stats_cache: dict[str, tuple[float, dict]] = {}


def _stats_snapshot(storage) -> dict:
    key = str(getattr(storage, "db_path", ""))
    now = time.monotonic()
    hit = _stats_cache.get(key)
    if hit and now - hit[0] < _STATS_TTL_SEC:
        return dict(hit[1])
    data = storage.stats()
    _stats_cache[key] = (now, dict(data))
    return data


router = protected_router()


class MemoryIn(BaseModel):
    content: str
    kind: str = "profile"
    subject: str | None = None
    importance: int = 1
    session_id: str | None = None
    expires_at: str | None = None


class MemoryEditIn(BaseModel):
    content: str | None = None
    importance: int | None = None
    kind: str | None = None
    subject: str | None = None
    expires_at: str | None = None


class EmojiDescIn(BaseModel):
    desc: str = ""


class ScheduleEditIn(BaseModel):
    due_ts: int | None = None
    content: str | None = None


# ---------- 外壳读数与会话 ----------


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
    out["env"] = p.env()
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
    logger.info("Web 全局时间线转记忆: %d 条消息 / %d 批 → 新增 %d · 改写 %d · 作废 %d，游标 #%d",
                out["messages"], out["batches"], out["written"], out["updated"],
                out["retired"], out["cursor"])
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


# ---------- 表情包 ----------
# 素材目录是唯一真相，工具与面板读写同一份索引/向量/使用统计；这里只是开了第二条入口，
# 写入全部走 EmojiLibrary（去重、上限、向量重算都在它身上，面板不另存一套状态）。
# 一个统一库：不分「内置/收藏」，图在哪个子目录只体现在 file 里。


@router.post("/api/emojis/import")
async def emoji_import(request: Request, name: str = Query(default=""), desc: str = Query(default="")):
    lib = panel_of(request).emoji_lib_or_503()
    data = await request.body()
    out = await lib.import_image(name, data, desc)
    if not out.get("ok"):
        raise HTTPException(400, out.get("error") or "导入失败")
    return out


@router.put("/emoji/{rel:path}")
async def emoji_desc(rel: str, body: EmojiDescIn, request: Request):
    lib = panel_of(request).emoji_lib_or_503()
    out = await lib.set_desc(rel, body.desc or "")
    if out is None:
        raise HTTPException(404, "素材不在库里")
    if not out.get("ok"):
        raise HTTPException(400, out.get("error") or "描述没存下")
    return out


@router.delete("/emoji/{rel:path}")
async def emoji_delete(rel: str, request: Request):
    lib = panel_of(request).emoji_lib_or_503()
    if not await lib.remove(rel):
        raise HTTPException(404, "素材不在库里")
    return {"ok": True, "removed": rel}


# 缩略图不放 /api 下：一屏几十张图会被 API 的 IP 限流（240 次/10s）误伤
@router.get("/emoji/{rel:path}", response_class=FileResponse)
async def emoji_image(rel: str, request: Request):
    lib = panel_of(request).emoji_lib()
    path = lib.image_path(rel) if lib is not None else None
    if path is None:
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(
        path,
        headers={"Cache-Control": "private, max-age=3600", "Content-Disposition": "inline"},
    )


# ---------- 日程 ----------
# 表里的那份是唯一真相（巡检循环也读它），所以面板给「看 + 改 + 删 + 清理」，
# 刻意不给新建：面板排日程要的是另一套时间输入，而 when/repeat 的解析只该有一份实现。


@router.post("/api/schedules/{rid}/cancel")
async def cancel_schedule(rid: int, request: Request):
    storage = panel_of(request).storage
    row = await asyncio.to_thread(storage.get_schedule, rid)
    if not row:
        raise HTTPException(status_code=404, detail="schedule not found")
    if row["status"] != "pending":
        raise HTTPException(status_code=400, detail=f"#{rid} 已经是 {row['status']}，不用再取消")
    # finish_schedule 只动 pending/running 的行，置为 cancelled 后巡检就不会再跑它
    await asyncio.to_thread(storage.finish_schedule, rid, "cancelled")
    return {"ok": True}


@router.put("/api/schedules/{rid}")
async def edit_schedule(rid: int, body: ScheduleEditIn, request: Request):
    """改时间/正文：还在排的行改得了，失败退场的改一次就是重新排上（周期项改的是下一场）。"""
    p = panel_of(request)
    content = None if body.content is None else str(body.content).strip()
    if body.due_ts is None and content is None:
        raise HTTPException(status_code=400, detail="没有需要修改的字段")
    # 上限是日程工具自己的配置（tool/schedule/config.json），不是面板的数
    tool_cfg = p.schedules().config
    now = int(time.time())
    if content is not None:
        cap = max(10, int(tool_cfg.get("max_content_chars", 500) or 500))
        if not content:
            raise HTTPException(status_code=400, detail="内容不能为空")
        if len(content) > cap:
            raise HTTPException(status_code=400, detail=f"内容太长（最多 {cap} 字）")
    if body.due_ts is not None:
        due = int(body.due_ts)
        if due <= now:
            raise HTTPException(status_code=400, detail="新时间得是将来——改到过去等于现在就跑")
        max_days = max(1, int(tool_cfg.get("max_days", 30) or 30))
        if due > now + max_days * 86400:
            raise HTTPException(status_code=400, detail=f"最远只能约 {max_days} 天内的第一次触发")
    row = await asyncio.to_thread(p.storage.get_schedule, rid)
    if not row:
        raise HTTPException(status_code=404, detail="schedule not found")
    if row["status"] not in ("pending", "failed"):
        raise HTTPException(status_code=400, detail=f"#{rid} 已经结束了（{row['status']}），改不了")
    changed = await asyncio.to_thread(p.storage.update_schedule, rid, body.due_ts, content)
    if not changed:
        raise HTTPException(status_code=409, detail=f"#{rid} 刚好被巡检触发了，刷新看看")
    return {"ok": True}


@router.delete("/api/schedules/{rid}")
async def delete_schedule(rid: int, request: Request):
    """物理删一行：取消才是「不再触发」，删除只是把这条记录从表里拿掉。"""
    if not await asyncio.to_thread(panel_of(request).storage.delete_schedule, rid):
        raise HTTPException(status_code=404, detail="schedule not found")
    return {"ok": True}


@router.delete("/api/schedules")
async def purge_schedule_history(request: Request, status: str | None = None,
                                 session_id: str | None = None, before_days: int | None = None):
    """批量清历史：只碰终态行。条件全空时什么都不删（待触发的要退场得走取消）。"""
    if status == "pending":
        raise HTTPException(status_code=400, detail="待触发的行不能批量删，请先取消")
    if not any((status, session_id, before_days)):
        raise HTTPException(status_code=400,
                            detail="需要 status / session_id / before_days 至少一个条件")
    before_ts = None
    if before_days:
        before_ts = int(time.time()) - max(0, int(before_days)) * 86400
    removed = await asyncio.to_thread(
        panel_of(request).storage.purge_schedules, session_id or None, status or None, before_ts)
    return {"ok": True, "removed": removed}


@router.post("/api/schedules/sweep")
async def sweep_schedules(request: Request):
    """按保留天数与总行数上限清历史（pending 不动），和巡检循环里的定时清理同一条路。"""
    return await asyncio.to_thread(panel_of(request).schedules().sweep)


# ---------- 记忆 ----------


@router.post("/api/memories")
async def memory_add(body: MemoryIn, request: Request):
    memory = panel_of(request).memory
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="content 不能为空")
    if body.kind not in KIND_LABELS:
        raise HTTPException(status_code=400, detail=f"kind 只能是 {' 或 '.join(KIND_LABELS)}")
    try:
        expires = normalize_expires(body.expires_at)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    out = await asyncio.to_thread(memory.commit, [{
        "content": content,
        "kind": body.kind,
        "subject": body.subject or "",
        "importance": clamp_importance(body.importance),
        "session_id": body.session_id or None,
        "expires_at": expires,
    }])
    return {"ok": True, "written": out["written"], "updated": out["updated"],
            "dropped": out["dropped"], "retired": out["retired"]}


@router.put("/api/memories/{memory_id}")
async def memory_edit(memory_id: str, body: MemoryEditIn, request: Request):
    memory = panel_of(request).memory
    if not any(v is not None for v in (body.content, body.importance,
                                       body.kind, body.subject, body.expires_at)):
        raise HTTPException(status_code=400, detail="没有需要修改的字段")
    if body.kind is not None and body.kind not in KIND_LABELS:
        raise HTTPException(status_code=400, detail=f"kind 只能是 {' 或 '.join(KIND_LABELS)}")
    try:
        ok = await asyncio.to_thread(
            memory.update,
            memory_id,
            body.content,
            None if body.importance is None else clamp_importance(body.importance),
            body.subject,
            body.kind,
            body.expires_at,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not ok:
        raise HTTPException(status_code=404, detail="memory not found")
    return {"ok": True}


@router.post("/api/memories/similar")
async def memory_similar(request: Request,
                         threshold: float | None = Query(default=None, ge=0, le=1)):
    """预览「相似到可以合并」的分组：只识别、不改库。"""
    return await asyncio.to_thread(
        panel_of(request).memory.similar_groups, threshold)


@router.post("/api/memories/merge-similar")
async def memory_merge_similar(request: Request,
                               threshold: float | None = Query(default=None, ge=0, le=1)):
    """自动识别相似分组并合并：每组保留最优的一条，正文去重拼接。"""
    return await asyncio.to_thread(
        panel_of(request).memory.merge_similar, threshold)


@router.post("/api/memories/sweep")
async def memory_sweep(request: Request):
    return await asyncio.to_thread(panel_of(request).memory.sweep)


@router.delete("/api/memories")
async def memory_delete_group(request: Request, subject: str | None = None,
                              kind: str | None = None, session_id: str | None = None,
                              global_only: bool = False):
    """整组清理：按「谁 / 哪类 / 哪个会话」删。

    global_only=True 表示只删没有 session 的全局档案；它和 session_id 互斥。
    三个条件全空时什么都不删（清空整库走 reset）。
    """
    p = panel_of(request)
    if global_only and session_id:
        raise HTTPException(status_code=400, detail="global_only 不能和 session_id 一起用")
    if not any((subject, kind, session_id)):
        raise HTTPException(status_code=400, detail="需要 subject / kind / session_id 至少一个条件")
    if kind is not None and kind not in KIND_LABELS:
        raise HTTPException(status_code=400, detail=f"kind 只能是 {' 或 '.join(KIND_LABELS)}")
    removed = await asyncio.to_thread(
        p.storage.delete_memories_by, session_id or None, subject or None, kind or None,
        global_only=global_only)
    return {"ok": True, "removed": removed}


@router.delete("/api/memories/{memory_id}")
async def memory_delete(memory_id: str, request: Request):
    removed = await asyncio.to_thread(panel_of(request).storage.delete_memory, memory_id)
    if not removed:
        raise HTTPException(status_code=404, detail="memory not found")
    return {"ok": True}
