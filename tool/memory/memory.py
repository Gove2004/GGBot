"""长期记忆的读写。"""

from __future__ import annotations

import asyncio

from ..base import Tool
from ggbot.llm.memory import (IMPORTANCE_MAX, IMPORTANCE_MIN, KIND_LABELS,
                              clamp_importance, kind_of)
from ggbot.util.session import session_label
from ggbot.util.text import to_str


class MemorySearch(Tool):
    name = "memory_search"
    description = "查长期记忆，问过去的事、某人的偏好或你自己的旧事时用。"
    parameters = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "想检索的内容，用自然语言描述"},
            "k": {"type": "integer", "description": "返回条数，默认 3"},
        },
        "required": ["query"],
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        query = str(args.get("query") or "").strip()
        k = int(args.get("k", 3) or 3)
        # touch=True：查过一次算"想起来过"，这条记忆的淡出时钟从这里往后走
        results = await asyncio.to_thread(self.rt.memory.search, query, k, 0.35, True)
        if not results:
            return {"ok": True, "results": [], "note": "没有找到相关记忆"}
        for h in results:
            if h.get("source_session"):
                h["source"] = session_label(h["source_session"])
        return {"ok": True, "results": results}


class MemoryAdd(Tool):
    name = "memory_add"
    min_level = 2
    description = "把新事、或关于你自己的新发现记进长期记忆。"
    parameters = {
        "type": "object",
        "properties": {
            "content": {"type": "string", "description": "要记住的内容，一句话完整表述（带上是谁）"},
            "kind": {"type": "string", "enum": list(KIND_LABELS),
                     "description": "profile=某人的当前状态（默认），event=发生过的一件事，self=关于你自己的记忆"},
            "subject": {"type": "string",
                        "description": "这条是关于谁的，抄上下文里的 `昵称#id` 标签；说不清就留空，self 不用填"},
            "importance": {"type": "integer",
                           "description": f"重要度 {IMPORTANCE_MIN}-{IMPORTANCE_MAX}，默认 {IMPORTANCE_MIN}"},
            "expires_in_days": {"type": "integer",
                                "description": "多少天后过期，只给自带截止日期的事填（如约定、备考）"},
        },
        "required": ["content"],
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        content = to_str(args.get("content", "")).strip()
        if not content:
            return {"ok": False, "error": "content 为空"}
        kind = kind_of(str(args.get("kind") or "").strip().lower())
        try:
            days = int(args.get("expires_in_days") or 0)
        except (TypeError, ValueError):
            days = 0
        fact = {
            "content": content,
            "kind": kind,
            "subject": to_str(args.get("subject", "")).strip(),
            "importance": clamp_importance(args.get("importance", IMPORTANCE_MIN)),
            "expires_in_days": days if 0 < days <= 3650 else None,
            "session_id": ctx.get("session_id"),
            "source_msg_id": ctx.get("source_msg_id"),
        }
        # 走 commit 而不是直写：先找库里相关旧条目，判该新增、改写还是把旧的作废
        out = await asyncio.to_thread(self.rt.memory.commit, [fact])
        if not out["written"] and not out["updated"]:
            return {"ok": True, "note": "这条和库里已有的记忆重复，没有再写一条"}
        return {"ok": True, "note": "已写入长期记忆" if out["written"] else "已更新已有的记忆",
                "retired": out["retired"]}


def get_tools(rt):
    return [MemorySearch(rt), MemoryAdd(rt)]
