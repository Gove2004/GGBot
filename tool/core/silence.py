"""沉默：把「这轮不接话」变成一个可以主动调用的动作。"""

from __future__ import annotations

from ..base import Tool


class Silence(Tool):
    name = "silence"
    description = "不想接话时调用，本轮不发消息。"
    parameters = {
        "type": "object",
        "properties": {"reason": {"type": "string",
                                  "description": "可选：一两个词说明为什么不接，只进日志不发给任何人"}},
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        ctx["silence"] = True
        return {"ok": True}


def get_tools(rt):
    return [Silence(rt)]
