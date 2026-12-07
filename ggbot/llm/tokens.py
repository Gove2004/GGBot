"""Token 估算口径：上下文预算与请求日志共用同一份实现。

这层不依赖任何模型客户端，`ContextBuilder` 与 `LLMClient` 都从这里取数，
避免“拼上下文的层”反向依赖具体聊天客户端。
"""

from __future__ import annotations


def estimate_tokens(text: str) -> int:
    """粗略 token 估算：中文约 1 字 ≈ 1 token，英文约 4 字符 ≈ 1 token。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return int(cjk * 1.0 + other / 4.0) + 8


def estimate_messages_tokens(messages: list) -> int:
    """按消息正文估算请求 tokens；上下文预算与请求日志共用同一口径。"""
    return sum(estimate_tokens(m.get("content") or "") for m in messages)
