"""QQ 入站消息：事件解析器注入、去重、归一化、识图/语音转写与 @ 学习。"""

from __future__ import annotations

import asyncio
import logging
import time
import types
from datetime import datetime
from pathlib import Path

from botpy.message import GroupMessage

from ggbot.util.logging_setup import clip
from ggbot.util.media import attach_marker, media_id, media_kind_label
from ggbot.util.session import oid4, session_label

from .message import (
    AT_RE, _RichC2CMessage, _RichGroupMessage,
    attachment_summary, clean_content,
)

logger = logging.getLogger("ggbot.bot")


class InboundMixin:
    def _register_message_parsers(self) -> None:
        """注入群聊/私聊事件解析器，保留 botpy 丢弃的昵称与引用消息字段。

        botpy 1.2.1 未内置 GROUP_MESSAGE_CREATE parser（收到即 unknown event），
        且三个群/私聊消息模型都只取 openid，丢掉 author.username / msg_elements。
        这里统一换成 _Rich*Message 子类，原始字段在 _normalize 中落库与入上下文。
        """
        try:
            state = self._connection.state

            def make_parser(event: str, cls):
                def parse(_state, payload):
                    data = payload.get("d", {}) or {}
                    _state._dispatch(event, cls(_state.api, payload.get("id"), data))
                return parse

            for event, cls in (
                ("group_at_message_create", _RichGroupMessage),
                ("group_message_create", _RichGroupMessage),
                ("c2c_message_create", _RichC2CMessage),
            ):
                state.parsers[event] = types.MethodType(make_parser(event, cls), state)
        except Exception as e:  # noqa: BLE001
            logger.warning("注册消息解析器失败: %s", e)

    async def _route(self, message, sid: str, is_at: bool = False,
                     passive_ok: bool = False, use_event_id: bool = True) -> None:
        """入站唯一入口：去重 → 记录一条「收到 […]」日志 → 归一化 → 交给 presence。

        日志只在去重后打，因此 @事件与全量事件重复推送同一条消息时不会刷两行。
        内存的 _seen 扛不过重启（每次发版都会重启一次），所以未命中时再查一次库：
        重启窗口里平台重推同一条，库里已有记录就当作没看见，不再回第二遍。
        唯一的例外是 @ 事件比全量事件晚到：那一条没认出是被@本机器人，@ 标记要补回库里那行，
        否则离线时它只躺在积压里，@ 也唤不醒机器人。
        """
        msg_id = getattr(message, "id", None)
        if not msg_id:
            logger.debug("重复/空消息忽略 id=%s", msg_id)
            return
        in_memory = msg_id in self._seen
        if in_memory:
            self._seen.move_to_end(msg_id)  # 最近重推的留在队尾，淘汰时先丢真正旧的
        first = not in_memory and not await asyncio.to_thread(self._in_db, msg_id)
        if first:
            self._seen[msg_id] = None
            while len(self._seen) > self._max_seen:
                self._seen.popitem(last=False)
            logger.info("收到 [%s] @=%d: %s", self._who(message), 1 if is_at else 0,
                        clip(self._message_text(message), 80), extra={"session": sid})
        elif is_at and await asyncio.to_thread(self._upgrade_at, message):
            logger.debug("@ 事件晚到，补 @ 标记 id=%s", msg_id)
        else:
            logger.debug("重复/空消息忽略 id=%s%s", msg_id,
                         "" if in_memory else "（库中已有，重启后重推）")
            return
        inbound = await self._normalize(message, is_at=is_at, passive_ok=passive_ok,
                                       use_event_id=use_event_id)
        if inbound is None:
            logger.warning("消息归一化失败，跳过 id=%s", msg_id)
            return
        if not first:
            inbound["already_stored"] = True  # 正文那行已在库里，presence 只补标记、不再插一条
        if self.presence:
            await self.presence.handle_message(inbound)
        else:
            logger.warning("presence 未注入，消息跳过 id=%s", msg_id)

    def _in_db(self, msg_id: str) -> bool:
        return self.storage is not None and self.storage.message_exists(msg_id)

    def _upgrade_at(self, message) -> bool:
        """把已入库那行的 @ 标记补上；真的改过才返回 True（本来就是 @ = 纯重复推送）。"""
        if self.storage is None:
            return False
        return self.storage.mark_message_at(getattr(message, "id", ""),
                                            getattr(message, "event_id", None))

    # ---------- 归一化 ----------

    async def _normalize(self, message, is_at: bool = False, passive_ok: bool | None = None,
                         use_event_id: bool = True) -> dict | None:
        is_group = isinstance(message, GroupMessage)
        if is_group:
            key = f"group:{message.group_openid}"
            target = message.group_openid
            sender = getattr(message.author, "member_openid", None) or "unknown"
            scene = "group"
        else:
            openid = getattr(message.author, "user_openid", None)
            if not openid:
                return None
            key = f"c2c:{openid}"
            target = openid
            sender = openid
            scene = "c2c"
        content = self._message_text(message)
        attachments = await self._download_attachments(
            message.attachments or [], key=key, raw=getattr(message, "attachments_raw", None)
        )
        content = await self._describe_images(content, attachments, key)
        content = self._transcribe_voices(content, attachments, key)
        # is_at：事件来源（group_at/c2c=True）优先；全量消息用 mentions / content <@> 兜底匹配 bot_openid
        # passive_ok：@事件/C2C 事件带 msg_id+event_id 被动回复；全量事件（GROUP_MESSAGE_CREATE）
        #   只用 msg_id（use_event_id=False），带 event_id 会被平台拒（40034027）
        is_at = bool(is_at or self._mentioned_self(message))
        if passive_ok is None:
            passive_ok = is_at
        stamp = getattr(message, "timestamp", None)
        try:
            # 平台可能给 unix 秒，也可能给 ISO8601（带时区）；两种都落成本地时间
            if isinstance(stamp, (int, float)) or str(stamp or "").strip().isdigit():
                ts = datetime.fromtimestamp(float(stamp)).strftime("%Y-%m-%d %H:%M:%S")
            else:
                dt = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
                if dt.tzinfo is not None:
                    dt = dt.astimezone()
                ts = dt.strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, OSError, OverflowError):
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
        return {
            "msg_id": message.id,
            "msg_seq": getattr(message, "msg_seq", None),
            "event_id": getattr(message, "event_id", None) if use_event_id else None,
            "key": key,
            "scene": scene,
            "target": target,
            "sender": sender,
            "sender_name": (getattr(message, "username", "") or "").strip() or None,
            "content": content,
            "attachments": attachments,
            "is_at": is_at,
            "passive_ok": bool(passive_ok),
            "timestamp": message.timestamp,
            # 锚点选择要看这条是不是还在被动回复窗口里；实时消息的到达时间就是事件时间
            "ts": ts,
        }

    # ---------- 辅助 ----------

    @staticmethod
    def _who(message) -> str:
        """日志里的发送者：昵称/4 位 openid（没有昵称时只显示 openid）。"""
        uid = oid4(getattr(message.author, "member_openid", None)
                   or getattr(message.author, "user_openid", None))
        name = (getattr(message, "username", "") or "").strip()
        return f"{name}/{uid}" if name and uid else (name or uid or "unknown")

    def _message_text(self, message) -> str:
        """清洗正文并附富媒体标记；引用消息前置 [引用 被引用内容]。"""
        own = str((self.cfg.qq or {}).get("bot_openid") or "")
        text = clean_content(message.content, getattr(message, "mentions", None), own)
        media = attachment_summary(getattr(message, "attachments", None))
        if media:
            text = f"{text} {media}".strip()
        quote = (getattr(message, "quote_text", "") or "").strip()
        return f"[引用 {quote}] {text}" if quote else text

    async def _describe_images(self, content: str, attachments: list[dict], key: str) -> str:
        """把图片附件转成 [图片]（描述）；失败或未启用时保留原有文件名标记。"""
        vision = getattr(self, "vision", None)
        if vision is None or not vision.enabled:
            return content
        label = session_label(key)
        for a in attachments:
            if not (a.get("content_type") or "").lower().startswith("image/"):
                continue
            local = a.get("local_path")
            if not local:
                continue
            marker = attach_marker(a.get("content_type"), a.get("filename"))
            desc = await asyncio.to_thread(vision.describe, local, label)
            if not desc:
                continue
            a["description"] = desc
            content = content.replace(marker, f"[图片]（{desc}）", 1)
            # 描述只在这一行出现（识图行只报 tokens），截断显式加省略号
            mid = media_id(a.get("filename")) or Path(local).stem[:8]
            logger.debug("图片已识别 %s: %s", mid, clip(desc, 120), extra={"session": label})
        return content

    def _transcribe_voices(self, content: str, attachments: list[dict], key: str) -> str:
        """语音附件用平台自带的 ASR 结果（asr_refer_text）替换正文标记。

        QQ 在语音消息的 attachment 里直接给转写文本，botpy 1.2.1 的附件模型会丢弃它，
        原始 dict 由 _Rich*Message 保留。平台没给转写时只留 [语音] 标记，模型不能"听"。
        """
        label = session_label(key)
        for a in attachments:
            if media_kind_label(a.get("content_type")) != "语音":
                continue
            text = str(a.get("asr_text") or "").strip()
            if not text:
                continue
            marker = attach_marker(a.get("content_type"), a.get("filename"))
            content = content.replace(marker, f"[语音]（{text}）", 1)
            local = a.get("local_path")
            mid = media_id(a.get("filename")) or (Path(local).stem[:8] if local else "")
            logger.debug("语音已转写 %s: %s", mid, clip(text, 120), extra={"session": label})
        return content

    def _mentioned_self(self, message) -> bool:
        """全量消息识别"被@本机器人"：只跟 config.qq.bot_openid 精确比。

        QQ 群消息 @ 人/机器人时 content 内嵌 <@openid>（32 位 hex），mentions 亦可能携带被@对象。
        这里不从全量消息"猜"本机器人是谁：一条 @ 别人的消息里带的也是 openid，
        猜错一次就把别人的 id 当成自己，之后真的@反而永远认不出来。
        bot_openid 只由 GROUP_AT_MESSAGE_CREATE 学（见 _learn_bot_openid），或手工写在 config。
        """
        own = str((self.cfg.qq or {}).get("bot_openid") or "").strip().lower()
        if not own:
            return False
        ids = set()
        for m in getattr(message, "mentions", None) or []:
            mid = str(getattr(m, "id", "") or "").strip().lower()
            if mid:
                ids.add(mid)
        for match in AT_RE.findall(message.content or ""):
            ids.add(match.lower())
        return own in ids

    def _learn_bot_openid(self, message) -> None:
        """从 GROUP_AT_MESSAGE_CREATE 学习本机器人 openid，写入 config.json。

        只认「正文 <@id> 与 mentions 同时出现、且只有一个」的那个 id：@ 了多个人的消息里
        候选不止一个，认不准就不学——把别人当成自己，之后真正的 @ 反而永远认不出来。
        学到后立刻用 `_mentioned_self` 回验，验不过就撤销，别把错 id 落进配置。
        """
        if (self.cfg.qq or {}).get("bot_openid"):
            return
        try:
            mention_ids = {
                str(getattr(m, "id", "") or "").strip().lower()
                for m in (getattr(message, "mentions", None) or [])
                if str(getattr(m, "id", "") or "").strip()
            }
            content_ids = {m.lower() for m in AT_RE.findall(message.content or "")}
            both = mention_ids & content_ids
            if len(both) != 1:
                if len(both) > 1:
                    logger.debug("本条 @ 了多个对象，无法确定哪一个是本机器人，跳过学习")
                return
            mid = next(iter(both))
            self.cfg.set_by_path("bot_openid", mid)
            self.cfg.save()
            if not self._mentioned_self(message):
                logger.warning("学习到的 bot_openid 未通过回验，已撤销: %s", oid4(mid))
                self.cfg.set_by_path("bot_openid", "")
                self.cfg.save()
                return
            logger.info("已学习本机器人 openid=%s（写入 config bot_openid）", oid4(mid))
        except Exception as e:  # noqa: BLE001
            logger.warning("学习 bot_openid 失败: %s", e)