"""上下文里的固定提示文案：新消息头、日程状态头与尾部衔接说明。

只放文案，消息顺序、历史窗口与标签格式仍由 presence/context.py 决定。
"""

from __future__ import annotations

NEW_MESSAGE_PREFIX = "你收到了一条新消息（只回应这里的内容）\n"

LIFE_STATE_PREFIX = "【当前状态】系统标注，不是群友消息：\n"


def tail_bridge(label: str) -> str:
    """当前会话被别群消息挤到中间时，尾部重复一小段前的衔接说明。"""
    return (f"【便于衔接】下面是当前会话（{label}）最近的对话，和上面的全局时间线是同一条记录，"
            "只是放在这里便于衔接；不要当成新消息。")