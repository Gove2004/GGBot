"""记忆的类别契约：写入校验、面板、CLI 与聊天提炼共用。

独立成叶子模块，避免聊天客户端为了几个常量反向 import 整个记忆实现。
"""

from __future__ import annotations

KIND_LABELS = {"profile": "人物档案", "event": "事件流水"}


def kind_of(value) -> str:
    """类别只认 KIND_LABELS 里的取值，认不出的按 profile——写入侧唯一的兜底。"""
    return value if value in KIND_LABELS else "profile"