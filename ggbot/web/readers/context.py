"""上下文页读数：面板看的是「发给模型的这次请求」，不是所有历史消息。"""

from __future__ import annotations

import asyncio

from .query import _Q


async def _ds_context(p, q: _Q) -> dict:
    builder = getattr(p.presence, "context", None)
    rid = q.num("rid", 0, 0) or None
    if builder is None:
        return {"context": {"requests": [], "selected": None, "total": 0}}
    try:
        snapshot = await asyncio.to_thread(builder.requests_snapshot, rid)
    except Exception:  # noqa: BLE001 - 面板读数失败不该影响运行
        snapshot = {"requests": [], "selected": None, "total": 0}
    return {"context": snapshot}