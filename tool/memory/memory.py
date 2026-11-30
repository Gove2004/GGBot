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
    description = (
        "检索长期记忆（语义检索，未配向量服务时按关键词匹配）。记忆不会自动出现在上下文里，"
        "对方问“你还记得吗”“上次说的那个”、提到以前的约定或某人的偏好/近况、"
        "或你想不起某人某事某话题的细节时先查它，别凭空猜。"
        "记忆只有一本台账，不分当前会话还是别处，查到的就是全部。"
        "返回带 kind：profile=某人当前状态（同一 subject 以最新一条为准），event=发生过的事；"
        "source_session/source_msg_id 标来源，ts 是写入日期"
    )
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
    description = (
        "写入长期记忆：kind=profile 记某人当前状态（叫法、喜好、脾气、住处、在忙什么），"
        "kind=event 记发生过的一件事（约定、决定、已发生的时刻）。"
        "content 自带主语、能独立看懂；subject 抄上下文里的完整标签（如 `小明#54019C24`），"
        "同名不同人靠 #id 区分；自带截止日期的事填 expires_in_days。"
        "同一件事的新说法会自动改写旧条，不用先删。对方提到自己的新信息或让你记住时主动写，别记琐碎寒暄"
    )
    parameters = {
        "type": "object",
        "properties": {
            "content": {"type": "string", "description": "要记住的内容，一句话完整表述（带上是谁）"},
            "kind": {"type": "string", "enum": list(KIND_LABELS),
                     "description": "profile=某人的当前状态（默认），event=发生过的一件事"},
            "subject": {"type": "string",
                        "description": "这条是关于谁的，抄上下文里的 `昵称#id` 标签；说不清就留空"},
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
