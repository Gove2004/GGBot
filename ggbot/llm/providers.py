"""模型传输层：所有 OpenAI 兼容连接的创建都收在这里。

provider 只负责“一次请求”的参数拼装与发送：

- 不重试（主聊天 / 识图 / embedding 的重试策略不同，留在各自客户端层）；
- 不写 usage 日志（由客户端层按自己的口径记账）；
- 返回仍是 OpenAI 原始 response，业务层继续用 ``resp.choices[0].message``。

将来接非 OpenAI 协议时，实现同样的 ``complete()`` / ``embed_batch()``
并返回同形状对象即可，业务层无需感知。
"""

from __future__ import annotations

import logging

import numpy as np

logger = logging.getLogger("ggbot.llm")

# 当前只有一种实现：OpenAI 兼容。空字符串是旧配置的缺省写法。
_KNOWN_PROVIDERS = {"", "openai", "openai-compatible"}


def _provider_name(spec: dict) -> str:
    name = str((spec or {}).get("provider") or "").strip().lower()
    if name not in _KNOWN_PROVIDERS:
        logger.warning("未知模型 provider=%s，按 openai 兼容处理", name)
        return "openai"
    return "openai"


def _openai_client(base_url: str, api_key: str, timeout: float):
    from openai import OpenAI

    return OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=timeout,
        max_retries=0,  # 重试由客户端层控制，便于日志
    )


def _require_endpoint(spec: dict, role: str, model: str) -> tuple[str, str]:
    base_url = str((spec or {}).get("base_url") or "").strip()
    api_key = str((spec or {}).get("api_key") or "").strip()
    if base_url and api_key and model:
        return base_url, api_key
    if role == "chat":
        raise RuntimeError(
            "models.chat 配置不完整：请在 db/config.json 填写 "
            "models.chat.api_key / models.chat.base_url / models.chat.model"
        )
    raise RuntimeError(f"{role} 模型配置不完整：base_url / api_key / model 不能为空")


class ChatProvider:
    """单个 OpenAI 兼容聊天端点。"""

    def __init__(self, spec: dict, *, role: str = "chat", timeout: float = 120,
                 client=None):
        spec = spec or {}
        self.role = role
        self.provider = _provider_name(spec)
        self.model = str(spec.get("model") or "").strip()
        self.base_url = str(spec.get("base_url") or "").strip()
        request = spec.get("request")
        self.request = dict(request) if isinstance(request, dict) else {}
        self.timeout = timeout
        if client is not None:
            self.client = client
            return
        base_url, api_key = _require_endpoint(spec, role, self.model)
        self.client = _openai_client(base_url, api_key, timeout)

    def kwargs(self, messages: list, tools=None, tool_choice=None,
               overrides: dict | None = None) -> dict:
        """拼一次 Chat Completions 请求；overrides 用于识图这类单次覆盖。"""
        req = {**self.request, **(overrides or {})}
        model = str(req.pop("model", None) or self.model)
        kwargs: dict = {"model": model, "messages": messages, "stream": False}
        for key in ("temperature", "top_p", "max_tokens", "stop"):
            val = req.get(key)
            if val is None or (key == "stop" and not val):
                continue
            kwargs[key] = val
        if tools:
            kwargs["tools"] = tools
        if tool_choice:
            kwargs["tool_choice"] = tool_choice
        # thinking：按厂商各自的兼容字段传，配置了才会透传
        # - Agnes：chat_template_kwargs.enable_thinking（true / false）
        # - 其它 OpenAI 兼容网关（DeepSeek 等）：extra_body.thinking = {type}
        thinking = req.get("thinking")
        if thinking:
            is_agnes = "agnes" in f"{model} {self.base_url}".lower()
            if is_agnes:
                kwargs["extra_body"] = {
                    "chat_template_kwargs": {"enable_thinking": thinking == "enabled"}
                }
            else:
                kwargs["extra_body"] = {"thinking": {"type": thinking}}
        return kwargs

    def complete(self, messages: list, *, tools=None, tool_choice=None,
                 overrides: dict | None = None):
        """单次补全调用；异常原样抛给客户端层决定是否重试。"""
        return self.client.chat.completions.create(
            **self.kwargs(messages, tools, tool_choice, overrides)
        )


class EmbeddingProvider:
    """单个 OpenAI 兼容向量端点。"""

    def __init__(self, spec: dict, *, client=None):
        spec = spec or {}
        self.provider = _provider_name(spec)
        self.enabled = bool(spec.get("enabled"))
        self.model = str(spec.get("model") or "").strip()
        self.base_url = str(spec.get("base_url") or "").strip()
        try:
            self.batch_size = max(1, int(spec.get("batch_size", 32)))
        except (TypeError, ValueError):
            self.batch_size = 32
        self.client = None
        if not self.enabled:
            return
        if client is not None:
            self.client = client
            return
        api_key = str(spec.get("api_key") or "").strip()
        if not (self.base_url and api_key and self.model):
            # 配置不完整时由上层降级为关键词检索；这里保持“未启用”而不是抛错
            self.enabled = False
            return
        self.client = _openai_client(self.base_url, api_key, 10)

    def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        """一次向量请求；返回顺序按服务商给的 index 排好。

        必须和输入条数一一对应：部分网关对空文本/超长文本会悄悄漏行，
        直接按位置落库会把下一条的向量错配给当前条。
        """
        resp = self.client.embeddings.create(model=self.model, input=texts)
        rows = sorted(resp.data, key=lambda d: d.index)
        if not rows:
            raise RuntimeError("embedding 返回为空")
        if len(rows) != len(texts):
            raise RuntimeError(f"embedding 返回条数不匹配: 期望 {len(texts)}，实际 {len(rows)}")
        if [int(r.index) for r in rows] != list(range(len(texts))):
            raise RuntimeError("embedding 返回 index 不连续或不完整")
        return [np.array(r.embedding, dtype=np.float32) for r in rows]


def build_chat_provider(spec: dict, *, role: str = "chat", timeout: float = 120,
                        client=None) -> ChatProvider:
    return ChatProvider(spec, role=role, timeout=timeout, client=client)


def build_embedding_provider(spec: dict, *, client=None) -> EmbeddingProvider:
    return EmbeddingProvider(spec, client=client)
