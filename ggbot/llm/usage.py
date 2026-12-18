"""模型用量口径：请求/响应日志、识图日志共用。

只处理 usage 字段读取与会话标签，不持有 client，也不负责发请求。
"""

from __future__ import annotations


def session_extra(session: str | None) -> dict:
    """日志「会话」列：调用方传入会话标签时归到该会话，否则沿用默认（系统）。"""
    return {"session": session} if session else {}


def _usage_value(obj, *names):
    for name in names:
        val = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
        if val is not None:
            return val
    return None


def read_usage(usage) -> tuple[int | None, int | None, int | None]:
    """OpenAI 兼容 usage → (输入, 输出, 缓存命中)。

    兼容两种口径：`prompt_tokens/completion_tokens` 与
    `input_tokens/output_tokens`，以及缓存字段的两种写法。
    """
    if usage is None:
        return None, None, None
    prompt = _usage_value(usage, "prompt_tokens", "input_tokens")
    done = _usage_value(usage, "completion_tokens", "output_tokens")
    cached = None
    details = _usage_value(usage, "prompt_tokens_details")
    if details is not None:
        cached = _usage_value(details, "cached_tokens")
    if cached is None:
        cached = _usage_value(usage, "prompt_cache_hit_tokens", "cached_tokens")
    return prompt, done, cached