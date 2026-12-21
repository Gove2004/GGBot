"""提示词层：只放文案与文案构造函数，不 import 业务实现。"""

from __future__ import annotations

from ggbot.prompts.context import LIFE_STATE_PREFIX, MEMORY_BLOCK, NEW_MESSAGE_PREFIX, tail_bridge
from ggbot.prompts.identity import SYSTEM_TEMPLATE
from ggbot.prompts.memory import (
    EXTRACT_SYSTEM, MERGE_SYSTEM, RECONCILE_SYSTEM, extract_prompt, merge_prompt,
    reconcile_prompt,
)
from ggbot.prompts.schedule import SCHEDULE_BLOCK
from ggbot.prompts.tools import PLACEHOLDER_HINT
from ggbot.prompts.vision import DEFAULT_VISION_PROMPT

__all__ = [
    "SYSTEM_TEMPLATE", "SCHEDULE_BLOCK", "NEW_MESSAGE_PREFIX", "LIFE_STATE_PREFIX",
    "MEMORY_BLOCK", "tail_bridge",
    "EXTRACT_SYSTEM", "MERGE_SYSTEM", "RECONCILE_SYSTEM",
    "extract_prompt", "merge_prompt", "reconcile_prompt",
    "DEFAULT_VISION_PROMPT", "PLACEHOLDER_HINT",
]
