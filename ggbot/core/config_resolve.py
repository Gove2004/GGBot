"""配置派生：把原始 data 解析成各子系统的运行期参数（继承、降级与默认值）。"""

from __future__ import annotations

import logging

from ggbot.prompts.vision import DEFAULT_VISION_PROMPT

logger = logging.getLogger("ggbot.config")


def _chat(data: dict) -> dict:
    return (data.get("models") or {}).get("chat") or {}


def resolve_embedding(data: dict) -> dict:
    """向量化配置：api_key / base_url / model 任一缺失或 enabled=false 时视为未启用。"""
    emb = (data.get("models") or {}).get("embedding") or {}
    base_url = str(emb.get("base_url", "") or "").strip()
    model = str(emb.get("model", "") or "").strip()
    api_key = str(emb.get("api_key", "") or "").strip()
    try:
        batch_size = max(1, int(emb.get("batch_size", 32)))
    except (TypeError, ValueError):
        # 手改配置写成 "32条" / null 不该让启动直接崩，回默认批次
        batch_size = 32
    return {
        "provider": str(emb.get("provider", "") or "").strip(),
        "base_url": base_url,
        "model": model,
        "api_key": api_key,
        "batch_size": batch_size,
        "enabled": bool(emb.get("enabled", True)) and bool(base_url and model and api_key),
    }


def resolve_aux(data: dict) -> dict | None:
    """辅助聊天模型：记忆提炼/合并等后台任务使用；缺失时返回 None（回退主模型）。"""
    a = (data.get("models") or {}).get("aux") or {}
    if not isinstance(a, dict) or a.get("enabled") is False:
        return None
    chat = _chat(data)
    explicit = any(str(a.get(k) or "").strip()
                   for k in ("base_url", "api_key", "model"))
    explicit = explicit or bool(a.get("request"))
    if not explicit:
        return None

    merged = {
        "provider": str(a.get("provider") or chat.get("provider") or "openai").strip(),
        "base_url": str(a.get("base_url") or chat.get("base_url") or "").strip(),
        "api_key": str(a.get("api_key") or chat.get("api_key") or "").strip(),
        "model": str(a.get("model") or chat.get("model") or "").strip(),
    }
    if not all(merged[k] for k in ("base_url", "api_key", "model")):
        logger.warning("辅助模型继承主模型后仍不完整，回退主模型")
        return None
    base = chat.get("request") if isinstance(chat.get("request"), dict) else {}
    extra = a.get("request") if isinstance(a.get("request"), dict) else {}
    merged["request"] = {**base, **extra}
    return merged


def resolve_vision(data: dict) -> dict:
    """识图配置：连接字段留空沿用 chat；同端点且未显式配置 thinking 时固定 disabled。"""
    v = (data.get("models") or {}).get("vision") or {}
    llm = _chat(data)

    def pick(key: str) -> str:
        return str(v.get(key) or llm.get(key) or "").strip()

    def integer(key: str, default: int) -> int:
        try:
            value = int(v.get(key, default))
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    base_url, api_key, model = pick("base_url"), pick("api_key"), pick("model")
    thinking = str(v.get("thinking") or "").strip()
    same_endpoint = base_url.rstrip("/") == str(llm.get("base_url") or "").rstrip("/")
    if not thinking and same_endpoint:
        # 识图只要一句话，思考是纯亏：flash 这类推理模型会把 max_tokens 全花在思考上、
        # 正文返空（线上实测）。所以同厂商时固定禁用，不跟随对话的 thinking——
        # 对话开思考是对话的事，不该顺手把识图弄坏。显式写了 enabled 仍照办。
        thinking = "disabled"
    return {
        "enabled": bool(v.get("enabled", True)) and bool(base_url and api_key and model),
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "thinking": thinking,
        "provider": str(v.get("provider") or llm.get("provider") or "openai").strip(),
        "prompt": str(v.get("prompt") or DEFAULT_VISION_PROMPT),
        "max_chars": integer("max_chars", 240),
        "max_tokens": integer("max_tokens", 200),
        "timeout_sec": integer("timeout_sec", 30),
    }


def resolve_memory(data: dict) -> dict:
    """记忆层参数：写入取代判定（reconcile）、相似合并（merge）、相关记忆自动注入（inject）。

    弱模型默认只追加+去重：reconcile / merge 默认关，inject 默认开。没有容量上限/命中/遗忘。
    """
    m = data.get("memory", {}) or {}
    return {
        "reconcile": bool(m.get("reconcile", False)),
        "merge": bool(m.get("merge", False)),
        "inject": bool(m.get("inject", True)),
    }