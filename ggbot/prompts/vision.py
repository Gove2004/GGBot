"""识图提示词默认值：配置缺失时的唯一兜底。"""

from __future__ import annotations

DEFAULT_VISION_PROMPT = (
    "一两句话描述这张图：主体、场景、画面里的关键文字；没有文字就不提。"
    "不客套，不猜图里没有的东西。"
)