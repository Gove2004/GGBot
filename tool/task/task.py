"""定时任务工具：旧名兼容层，内部转调统一的日程实现（tool/schedule）。"""

from __future__ import annotations

from tool.schedule.schedule import (  # noqa: F401
    DEFAULT_CONFIG, ScheduleAdd, ScheduleDel, ScheduleList, Schedules,
)

# 旧类名，阶段 5 删
Tasks = Schedules


class _TaskTool(ScheduleAdd):
    data_name = "task"


class TaskAdd(_TaskTool):
    name = "task_add"
    min_level = 4
    description = "记一条到点要做的任务。"
    parameters = {
        "type": "object",
        "properties": {
            "when": {"type": "string", "description": "第一次什么时候跑：+30m / +2h / +1d，或 18:30 / 10-30 18:30 / 2026-10-30 18:30"},
            "instruction": {"type": "string", "description": "到点要去做的事，说清查什么、跟什么比、什么时候汇报"},
            "repeat": {"type": "string", "description": "可选：daily / weekdays / weekly / monthly / every:30m，不填就是一次性"},
            "times": {"type": "integer", "description": "可选（只有填了 repeat 才生效）：排几场，0 或不填=一直排到被取消"},
        },
        "required": ["when", "instruction"],
    }


class TaskList(ScheduleList):
    name = "task_list"
    min_level = 4
    description = "看还没到点的任务。"

    async def run(self, args: dict, ctx: dict) -> dict:
        return await self.schedules.list_rows(args, ctx, kind="task")


class TaskDel(ScheduleDel):
    name = "task_del"
    min_level = 4
    description = "删掉一条任务。"


def get_tools(rt):
    schedules = Schedules(rt)
    return [TaskAdd(rt, schedules), TaskList(rt, schedules), TaskDel(rt, schedules)]
