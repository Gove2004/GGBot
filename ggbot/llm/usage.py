"""模型用量与计费口径：请求/响应日志、识图日志共用。

只处理纯计算与 usage 字段读取，不持有 client，也不负责发请求。
"""

from __future__ import annotations

from datetime import datetime


def session_extra(session: str | None) -> dict:
    """日志「会话」列：调用方传入会话标签时归到该会话，否则沿用默认（系统）。"""
    return {"session": session} if session else {}


def price_factor(pricing: dict) -> float:
    """高峰时段返回 1，空闲时段返回 off_peak_multiplier；未配置则恒为 1。"""
    spans = pricing.get("peak_hours")
    try:
        off_peak = float(pricing.get("off_peak_multiplier"))
    except (TypeError, ValueError):
        return 1.0
    if not spans:
        return 1.0
    now = datetime.now()
    if pricing.get("peak_weekdays_only", True) and now.weekday() >= 5:
        return off_peak
    hhmm = now.strftime("%H:%M")
    for span in spans:
        start, _, end = str(span).partition("-")
        if start and end and start.strip() <= hhmm < end.strip():
            return 1.0
    return off_peak


def cost_value(pricing: dict, prompt: int | None, cached: int | None, done: int) -> float | None:
    """按每百万 tokens 单价计算费用数值；未配置单价时返回 None。"""
    if not isinstance(pricing, dict):
        return None

    def num(key):
        val = pricing.get(key)
        if val in (None, ""):
            return None
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    inp, out = num("input_per_mtok"), num("output_per_mtok")
    cached_price = num("cached_input_per_mtok")
    if cached_price is None:
        cached_price = inp
    if not any((inp, out, cached_price)):
        return None
    inp, out = inp or 0.0, out or 0.0
    cached_price = cached_price or 0.0
    factor = price_factor(pricing)
    inp, out, cached_price = inp * factor, out * factor, cached_price * factor
    prompt = prompt or 0
    cached = min(cached or 0, prompt)
    return ((prompt - cached) * inp + cached * cached_price + done * out) / 1_000_000


def format_cost(pricing: dict, fee: float | None) -> str | None:
    if fee is None:
        return None
    currency = str((pricing or {}).get("currency") or "¥")
    return f"{currency}{fee:.6f}".rstrip("0").rstrip(".")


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
