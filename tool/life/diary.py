"""日记工具：预写时间线的查询与写入。"""

from __future__ import annotations

from datetime import datetime

from ggbot.core.presence import day_script
from tool.base import Tool


class DiaryAt(Tool):
    name = "diary_at"
    min_level = 1
    description = "查某天某个时间在做什么。"
    parameters = {
        "type": "object",
        "properties": {
            "date": {"type": "string", "description": "日期 YYYY-MM-DD，不填今天"},
            "time": {"type": "string", "description": "时间 HH:MM，不填现在"},
        },
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        now = datetime.now()
        day = str(args.get("date") or day_script.today(now)).strip()
        clock = str(args.get("time") or now.strftime("%H:%M")).strip()
        try:
            # 只给今天补预写稿；过去没记就是没记，不能现编一段昨天。
            if day == day_script.today(now):
                day_script.ensure_day(self.rt.storage, day)
            out = day_script.at(self.rt.storage, day, clock)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, **out} if out else {"ok": False, "error": "这个时间没有记录"}


class DiaryWrite(Tool):
    name = "diary_write"
    min_level = 1
    description = "把刚发生的事写进今天的日记。"
    parameters = {
        "type": "object",
        "properties": {
            "start": {"type": "string", "description": "开始 HH:MM"},
            "end": {"type": "string", "description": "结束 HH:MM"},
            "event": {"type": "string", "description": "发生了什么，一句话"},
        },
        "required": ["start", "end", "event"],
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        life = getattr(self.rt.cfg, "life", {}) or {}
        # 0 = 不限：写几条日记是它自己的事
        cap = max(0, int(life.get("max_writes_per_day", 0) or 0))
        return day_script.write(
            self.rt.storage, day_script.today(),
            str(args.get("start") or ""), str(args.get("end") or ""),
            str(args.get("event") or ""), max_writes=cap,
        )


def get_tools(rt):
    life = getattr(rt.cfg, "life", {}) or {}
    if not life.get("enabled"):
        return []
    return [DiaryAt(rt), DiaryWrite(rt)]
