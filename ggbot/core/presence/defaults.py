"""兼容层：内置人设与日程提示已迁到 `ggbot.prompts`。

保留这个模块是为了不打断旧的 import 路径（`ggbot.core.presence.defaults`、
`ggbot.core.presence.SYSTEM_TEMPLATE` 以及测试里的引用）。
"""

from __future__ import annotations

from ggbot.prompts.identity import SYSTEM_TEMPLATE  # noqa: F401
from ggbot.prompts.schedule import SCHEDULE_BLOCK  # noqa: F401

__all__ = ["SYSTEM_TEMPLATE", "SCHEDULE_BLOCK"]
