"""日程工具（schema 层）：只负责把四个工具调用转给 _engine.Schedules。

引擎（增删查/巡检/清理）在 _engine.py；本文件保留旧导入面，DEFAULT_CONFIG 与 Schedules 可继续从这里取。
"""

from __future__ import annotations

from tool.base import Tool
from tool.schedule._engine import (  # noqa: F401
    DATA_KEY, DEFAULT_CONFIG, Schedules,
    _now_text,
)
from tool.schedule._rule import REPEAT_HELP, WHEN_HELP


class _ScheduleTool(Tool):
    data_name = DATA_KEY
    default_config = DEFAULT_CONFIG

    def __init__(self, rt, schedules: Schedules):
        super().__init__(rt)
        self.schedules = schedules


class ScheduleAdd(_ScheduleTool):
    name = "schedule_add"
    min_level = 4
    description = "记一条到点要做的事或安排。"
    parameters = {
        "type": "object",
        "properties": {
            "when": {"type": "string", "description": WHEN_HELP},
            "what": {"type": "string", "description": "记录正文，例如：提醒交稿"},
            "action": {"type": "string", "description": "可选：到点具体要做什么；不填就按正文记录"},
            "repeat": {"type": "string", "description": REPEAT_HELP},
            "times": {"type": "integer", "description": "可选（只有填了 repeat 才生效）：排几场，0=一直排到被取消"},
            "wake": {"type": "boolean", "description": "可选：到点是否开一个模型回合，默认开"},
        },
        "required": ["when", "what"],
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        return await self.schedules.add(args, ctx)


class ScheduleSelf(_ScheduleTool):
    name = "schedule_self"
    min_level = 4
    config_owner = False
    toggleable = False
    description = "给自己排一条稍后再做的事：到点跑一轮，复查后再决定说不说。不替你排提醒。"
    parameters = {
        "type": "object",
        "properties": {
            "when": {"type": "string", "description": WHEN_HELP},
            "what": {"type": "string", "description": "稍后要做的正文，例如：再去看那篇帖子的进展"},
            "repeat": {"type": "string", "description": REPEAT_HELP},
            "times": {"type": "integer", "description": "可选（只有填了 repeat 才生效）：排几场，0=一直排到被取消"},
        },
        "required": ["when", "what"],
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        return await self.schedules.self_add(args, ctx)


class ScheduleList(_ScheduleTool):
    name = "schedule_list"
    min_level = 4
    config_owner = False
    toggleable = False
    description = "看还没到点的日程。"
    parameters = {
        "type": "object",
        "properties": {
            "status": {"type": "string", "description": "可选：all 连已结束/已取消/已过期/失败的历史一起看，默认只看待触发的"},
            "limit": {"type": "integer", "description": "返回条数，默认 20，最多 50"},
        },
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        return await self.schedules.list_rows(args, ctx, kind=None)


class ScheduleDel(_ScheduleTool):
    name = "schedule_del"
    min_level = 4
    config_owner = False
    toggleable = False
    description = "删掉一条日程。"
    parameters = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "日程编号，或一句只对上唯一一条的关键词"},
        },
        "required": ["id"],
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        return await self.schedules.cancel(args, ctx)


def get_tools(rt):
    schedules = Schedules(rt)
    return [ScheduleAdd(rt, schedules), ScheduleSelf(rt, schedules),
            ScheduleList(rt, schedules), ScheduleDel(rt, schedules)]