"""日程资源：取消、改期、删除与历史清理（新建只走日程工具）。"""

from __future__ import annotations

import asyncio
import time

from fastapi import HTTPException, Request
from pydantic import BaseModel

from ggbot.web.guards import panel_of, protected_router

router = protected_router()


class ScheduleEditIn(BaseModel):
    due_ts: int | None = None
    content: str | None = None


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