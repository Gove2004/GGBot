"""QQ 消息收发网关：qq-botpy 事件接收、去重、归一化、富媒体落地、发送能力。

按职责拆成四块，本文件只保留生命周期与事件入口：
- message.py  纯解析：富文本清洗、引用提取、botpy 消息模型适配
- inbound.py  入站：解析器注入、去重、归一化、识图/语音转写、bot_openid 学习
- media.py    附件流式下载到 temp/ 与过期清理
- send.py     文本被动回复与富媒体上传发送
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from pathlib import Path

import botpy
from botpy.message import C2CMessage, GroupMessage

from ggbot.llm.vision import VisionClient
from ggbot.util.media import attach_marker, media_id, media_kind_label  # noqa: F401
from ggbot.util.session import session_label

from .inbound import InboundMixin
from .media import MAX_ATTACHMENT_BYTES, MediaMixin  # noqa: F401
from .message import (  # noqa: F401
    AT_RE, AT_TAG_RE, FACE_RE, _RichC2CMessage, _RichGroupMessage,
    attachment_summary, clean_content, extract_quote,
)
from .send import SendMixin

logger = logging.getLogger("ggbot.bot")


class QQBot(InboundMixin, MediaMixin, SendMixin, botpy.Client):
    def __init__(self, config, presence=None, intents=None, storage=None):
        # bot_log=None 保留 botpy 日志向根 logger 传播；ext_handlers=False 关闭
        # botpy 默认文件 handler（否则会在 cwd 生成 botpy.log）。
        super().__init__(intents=intents, timeout=30, bot_log=None, ext_handlers=False)
        self.cfg = config
        self.presence = presence
        self.storage = storage
        self.temp_dir: Path = config.temp_dir
        self.vision = VisionClient(config)
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._max_seen = 5000
        self._media_session = None

    async def close(self):
        """收尾：先关复用的附件下载连接池，再交给 botpy 关闭网关连接。"""
        session = getattr(self, "_media_session", None)
        if session is not None and not session.closed:
            try:
                await session.close()
            except Exception:  # noqa: BLE001
                pass
        self._media_session = None
        try:
            await super().close()
        except Exception:  # noqa: BLE001
            pass

    # ---------- 事件 ----------

    async def on_ready(self) -> None:
        self._register_message_parsers()
        logger.info("Bot 就绪: WebSocket gateway 已连接")

    async def on_group_at_message_create(self, message: GroupMessage) -> None:
        # GROUP_AT_MESSAGE_CREATE：只有真正被@本机器人时触发（事件通道，可被动回复）
        self._learn_bot_openid(message)
        await self._route(message, session_label(f"group:{message.group_openid}"),
                          is_at=True, passive_ok=True)

    async def on_c2c_message_create(self, message: C2CMessage) -> None:
        # 私聊 = 直接找机器人对话，等价于 @；C2C 事件可被动回复
        openid = getattr(message, "author", None) and getattr(message.author, "user_openid", None)
        await self._route(message, session_label(f"c2c:{openid}"), is_at=True, passive_ok=True)

    async def on_group_add_robot(self, message) -> None:
        gid = getattr(message, "group_openid", None)
        logger.info("机器人入群", extra={"session": session_label(f"group:{gid}")})

    # ---------- 消息审核事件（消息被平台审核拦截时推送，用于排查"受理但未展示"） ----------

    async def on_message_audit_pass(self, audit) -> None:
        logger.info("消息审核通过 message_id=%s audit_id=%s",
                    getattr(audit, "message_id", None), getattr(audit, "audit_id", None))

    async def on_message_audit_reject(self, audit) -> None:
        # 审核不通过：消息不会展示；对比我们发送返回的 resp_id 即可确认是哪条
        logger.error("消息审核不通过，未展示 message_id=%s audit_id=%s guild=%s channel=%s",
                     getattr(audit, "message_id", None), getattr(audit, "audit_id", None),
                     getattr(audit, "guild_id", None), getattr(audit, "channel_id", None))

    async def on_group_message_create(self, message: GroupMessage) -> None:
        """群全量消息（私域权限，所有普通消息；含@别人的消息，不含对本机器人的@）。

        is_at 判定：全量消息的 mentions / content <@openid> 与 config.qq.bot_openid 精确比对；
        认不出来也不要紧——随后送达的 GROUP_AT_MESSAGE_CREATE 会把这行的 @ 标记补上。"""
        me = self._mentioned_self(message)
        sid = session_label(f"group:{message.group_openid}")
        # 全量事件（GROUP_MESSAGE_CREATE）：消息 id 官方文档写明可被动回复，跟着一起传的 event_id
        # 反而被平台拒（40034027），所以这条路径按可回处理，但不带 event_id
        await self._route(message, sid, is_at=me, passive_ok=True, use_event_id=False)