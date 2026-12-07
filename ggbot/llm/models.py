"""模型角色装配：把配置解析成可用的 provider 集合。

- chat：主聊天模型；
- aux：辅助聊天模型（记忆提炼/合并等后台任务），未配置时为 None，调用方回退到 chat；
- embedding：向量模型（未配置时保持禁用，记忆退回关键词检索）。
"""

from __future__ import annotations

import logging

from ggbot.llm.providers import (
    ChatProvider, EmbeddingProvider, build_chat_provider, build_embedding_provider,
)

logger = logging.getLogger("ggbot.llm")


class ModelSet:
    def __init__(self, chat: ChatProvider, aux: ChatProvider | None,
                 embedding: EmbeddingProvider):
        self.chat = chat
        self.aux = aux
        self.embedding = embedding

    @classmethod
    def from_config(cls, cfg) -> "ModelSet":
        chat = build_chat_provider(cfg.llm, role="chat", timeout=120)
        aux = None
        aux_spec = getattr(cfg, "aux", None)
        if aux_spec:
            try:
                aux = build_chat_provider(aux_spec, role="aux", timeout=120)
            except Exception as e:  # noqa: BLE001 - 辅助模型不可用不能拖垮启动
                logger.warning("辅助模型不可用，回退主模型: %s", e)
                aux = None
        embedding = build_embedding_provider(cfg.embedding)
        return cls(chat=chat, aux=aux, embedding=embedding)
