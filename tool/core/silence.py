"""沉默：把「这轮不接话」变成一个可以主动调用的动作。"""

from __future__ import annotations

from ..base import Tool


class Silence(Tool):
    name = "silence"
    description = (
        "本轮什么都不发、安静结束。话不是冲你来、对方只是随口一句、刚说过同样意思、不值得回应时调它。"
        "不想接就调它，别硬凑一句——写进正文的话一定会被发出去"
    )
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
