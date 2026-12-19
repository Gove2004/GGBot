"""记忆资源：新增/编辑/删除/分组清理与相似合并任务登记。"""

from __future__ import annotations

import asyncio

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel

from ggbot.llm.memory import KIND_LABELS, normalize_expires
from ggbot.web.guards import panel_of, protected_router

router = protected_router()


class MemoryIn(BaseModel):
    content: str
    kind: str = "profile"
    subject: str | None = None
    session_id: str | None = None
    expires_at: str | None = None


class MemoryEditIn(BaseModel):
    content: str | None = None
    kind: str | None = None
    subject: str | None = None
    expires_at: str | None = None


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
        "session_id": body.session_id or None,
        "expires_at": expires,
    }])
    return {"ok": True, "queued": out.get("queued", 0)}


@router.put("/api/memories/{memory_id}")
async def memory_edit(memory_id: str, body: MemoryEditIn, request: Request):
    memory = panel_of(request).memory
    if not any(v is not None for v in (body.content, body.kind, body.subject, body.expires_at)):
        raise HTTPException(status_code=400, detail="没有需要修改的字段")
    if body.kind is not None and body.kind not in KIND_LABELS:
        raise HTTPException(status_code=400, detail=f"kind 只能是 {' 或 '.join(KIND_LABELS)}")
    try:
        ok = await asyncio.to_thread(
            memory.update,
            memory_id,
            body.content,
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
    """自动识别相似分组并登记合并任务：后台每分钟调一次 LLM 综合一条。"""
    return await asyncio.to_thread(
        panel_of(request).memory.merge_similar, threshold)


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