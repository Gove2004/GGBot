"""日程域：时间规则、增删查与到点巡检引擎。

领域行为归 core（不是工具插件）：`rules.py` 是全项目唯一一份时间/周期解析，
`engine.py` 是 schedules 表的操作面与后台巡检。tool/schedule 只留 schema 转调这里。
"""

from ggbot.core.schedule.engine import DATA_KEY, DEFAULT_CONFIG, Schedules
from ggbot.core.schedule.rules import (
    REPEAT_HELP, WHEN_HELP, advance, fmt_due, parse_rule, parse_when,
    rule_label, rule_seconds, span_text,
)

__all__ = [
    "Schedules", "DEFAULT_CONFIG", "DATA_KEY",
    "REPEAT_HELP", "WHEN_HELP", "advance", "fmt_due", "parse_rule", "parse_when",
    "rule_label", "rule_seconds", "span_text",
]