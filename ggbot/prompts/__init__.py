"""提示词层：只放文案与文案构造函数，不 import 业务实现。

旧的 ggbot.core.presence.defaults 仍作为兼容入口再导出。
"""

from __future__ import annotations

from ggbot.prompts.context import NEW_MESSAGE_PREFIX, tail_bridge
from ggbot.prompts.identity import SYSTEM_TEMPLATE
from ggbot.prompts.memory import (
    EXTRACT_SYSTEM, RECONCILE_SYSTEM, extract_prompt, reconcile_prompt,
)
from ggbot.prompts.schedule import SCHEDULE_BLOCK
from ggbot.prompts.tools import PLACEHOLDER_HINT
from ggbot.prompts.vision import DEFAULT_VISION_PROMPT

__all__ = [
    "SYSTEM_TEMPLATE", "SCHEDULE_BLOCK", "NEW_MESSAGE_PREFIX", "tail_bridge",
    "EXTRACT_SYSTEM", "RECONCILE_SYSTEM", "extract_prompt", "reconcile_prompt",
    "DEFAULT_VISION_PROMPT", "PLACEHOLDER_HINT",
]
