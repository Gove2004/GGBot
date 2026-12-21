"""上下文页读数：按当前库里的历史与待处理消息现算一份实时上下文，不保存请求历史。"""

from __future__ import annotations

import asyncio

from .query import _Q

EMPTY_CONTEXT = {
    "ts": "", "session_id": "", "session": "", "system_prompt": "", "messages": [],
    "tools": [], "life": "", "base_len": 0, "tokens": 0, "history_limit": 0,
    "history_count": 0, "pending_count": 0, "waiting_total": 0, "budget_tokens": 0,
    "token_parts": {"prompt": 0, "history": 0, "tail": 0}, "memory_hits": 0,
}


async def _ds_context(p, q: _Q) -> dict:
    builder = getattr(p.presence, "context", None)
    if builder is None:
        return {"context": dict(EMPTY_CONTEXT)}
    schemas = getattr(getattr(p.presence, "executor", None), "schemas", None)
    try:
        tools = schemas() if callable(schemas) else []
    except Exception:  # noqa: BLE001 - 读数失败不该影响运行
        tools = []
    try:
        snapshot = await asyncio.to_thread(builder.live_snapshot, tools, q.text("session_id"))
    except Exception:  # noqa: BLE001 - 面板读数失败不该影响运行
        snapshot = dict(EMPTY_CONTEXT)
    return {"context": snapshot}