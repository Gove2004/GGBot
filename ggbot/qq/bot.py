"""QQ 消息收发网关：qq-botpy 事件接收、归一化、去重、富媒体落地、发送能力。

- 事件：群@（on_group_at_message_create）、单聊（on_c2c_message_create）、群全量（on_group_message_create）
- 富媒体附件（图片/语音/视频/文件）下载到 temp/ 并记录公网 URL（可转发）
- 发送：文本被动回复（msg_id + 递增 msg_seq）、富媒体上传（base64 file_data → file_info → msg_type=7）
- 日志：发送者显示 QQ 昵称 + openid 前 4 位（事件未带昵称时只显示 4 位 id），引用消息显示为
  [引用 被引内容] 正文；不调用名称解析接口，无白名单/网络依赖
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

import aiohttp
import botpy
from botpy.http import Route
from botpy.message import C2CMessage, GroupMessage

from ggbot.core.outbox import resolve_media_source
from ggbot.core.runtime_stats import runtime
from ggbot.llm.vision import VisionClient
from ggbot.util.logging_setup import clip
from ggbot.util.media import attach_marker, human_size, media_id, media_kind_label
from ggbot.util.session import oid4, session_label

MAX_ATTACHMENT_BYTES = 64 * 1024 * 1024
"""单个附件下载硬上限：异常大文件或恶意 URL 不能把内存/磁盘拖垮。"""

logger = logging.getLogger("ggbot.bot")

# QQ 群消息 @ 人/机器人：content 内嵌 <@openid>（openid 为 32 位十六进制）
AT_RE = re.compile(r"<@([0-9A-Fa-f]{32})>")
# 发送侧的 @成员 标记：markdown 被拒退回普通文本时剔除，避免用户看到标签原文
AT_TAG_RE = re.compile(r'<qqbot-at-user\s+id="[^"]*"\s*/>')
# QQ 表情：<faceType=1,faceId="427",ext="<base64>">，ext 内含表情文字
FACE_RE = re.compile(r'<faceType=\d+,faceId="[^"]*"(?:,ext="([^"]*)")?\s*/?>')


def _face_text(match: re.Match) -> str:
    text = ""
    try:
        data = json.loads(base64.b64decode(match.group(1) or "").decode("utf-8"))
        if isinstance(data, dict):
            text = str(data.get("text") or "").strip()
    except (ValueError, UnicodeDecodeError):
        pass
    return f"[表情:{text}]" if text else "[表情]"


def clean_content(content: str, mentions=None, bot_openid: str = "") -> str:
    """剥离 QQ 富文本标记：表情还原为文字，@ 还原为 @昵称（自己则去掉）。

    mentions 携带 id/username；没有昵称时用 4 位 id 兜底。
    """
    text = FACE_RE.sub(_face_text, content or "")
    names: dict[str, str] = {}
    for m in mentions or []:
        mid = str(getattr(m, "id", None) or (m.get("id") if isinstance(m, dict) else "") or "").strip()
        name = str(
            getattr(m, "username", None) or (m.get("username") if isinstance(m, dict) else "") or ""
        ).strip()
        if mid:
            names[mid.lower()] = name
    own = (bot_openid or "").strip().lower()

    def _at(match: re.Match) -> str:
        raw = match.group(1)
        mid = raw.lower()
        if own and mid == own:
            return ""
        name = names.get(mid)
        return f"@{name}" if name else f"@{raw[:4]}"

    text = AT_RE.sub(_at, text)
    return re.sub(r"\s+", " ", text).strip()


def attachment_summary(attachments) -> str:
    """附件概要：[图片 6ce72460] [语音 8ebd2219]，用于无文本消息的日志/展示。

    短标识取文件名词干前 8 位，与 temp 落地文件名、识图日志行互相对应。
    """
    parts = []
    for a in attachments or []:
        parts.append(attach_marker(getattr(a, "content_type", ""), getattr(a, "filename", "")))
    return " ".join(parts)


def extract_quote(elements) -> str:
    """从 msg_elements 取被引用消息的文本（message_type=103，可嵌套）。"""
    for el in elements or []:
        if not isinstance(el, dict):
            continue
        try:
            kind = int(el.get("message_type") or 0)
        except (TypeError, ValueError):
            kind = 0
        if kind == 103:
            text = clean_content(el.get("content") or "")
            if text:
                return text[:200] + ("…" if len(text) > 200 else "")
        nested = extract_quote(el.get("msg_elements"))
        if nested:
            return nested
    return ""


class _RichGroupMessage(GroupMessage):
    """保留 botpy 丢弃的 author.username / message_type / msg_elements / 附件原始字段。"""

    __slots__ = ("username", "msg_elements", "message_type", "message_scene", "quote_text",
                 "attachments_raw")

    def __init__(self, api, event_id, data: dict):
        super().__init__(api, event_id, data)
        self.username = ((data.get("author") or {}).get("username") or "").strip()
        self.msg_elements = data.get("msg_elements") or []
        self.message_type = data.get("message_type")
        self.message_scene = data.get("message_scene") or {}
        self.quote_text = extract_quote(self.msg_elements)
        # botpy 的 _Attachments 只留 url/filename/size/content_type，语音的
        # asr_refer_text（平台内置转写）与 voice_wav_url 需要从原始 dict 取
        self.attachments_raw = data.get("attachments") or []


class _RichC2CMessage(C2CMessage):
    __slots__ = ("username", "msg_elements", "message_type", "message_scene", "quote_text",
                 "attachments_raw")

    def __init__(self, api, event_id, data: dict):
        super().__init__(api, event_id, data)
        self.username = ((data.get("author") or {}).get("username") or "").strip()
        self.msg_elements = data.get("msg_elements") or []
        self.message_type = data.get("message_type")
        self.message_scene = data.get("message_scene") or {}
        self.quote_text = extract_quote(self.msg_elements)
        self.attachments_raw = data.get("attachments") or []


class QQBot(botpy.Client):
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

    def _register_message_parsers(self) -> None:
        """注入群聊/私聊事件解析器，保留 botpy 丢弃的昵称与引用消息字段。

        botpy 1.2.1 未内置 GROUP_MESSAGE_CREATE parser（收到即 unknown event），
        且三个群/私聊消息模型都只取 openid，丢掉 author.username / msg_elements。
        这里统一换成 _Rich*Message 子类，原始字段在 _normalize 中落库与入上下文。
        """
        try:
            state = self._connection.state
            import types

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

    async def on_group_message_create(self, message: GroupMessage) -> None:
        """群全量消息（私域权限，所有普通消息；含@别人的消息，不含对本机器人的@）。

        is_at 判定：全量消息的 mentions / content <@openid> 与 config.qq.bot_openid 精确比对；
        认不出来也不要紧——随后送达的 GROUP_AT_MESSAGE_CREATE 会把这行的 @ 标记补上。"""
        me = self._mentioned_self(message)
        sid = session_label(f"group:{message.group_openid}")
        # 全量事件（GROUP_MESSAGE_CREATE）：消息 id 官方文档写明可被动回复，跟着一起传的 event_id
        # 反而被平台拒（40034027），所以这条路径按可回处理，但不带 event_id
        await self._route(message, sid, is_at=me, passive_ok=True, use_event_id=False)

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
            # 描述只在这一行出现（识图行只报 tokens/费用），截断显式加省略号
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

    async def _download_attachments(self, attachments, key: str | None = None,
                                    raw: list | None = None) -> list[dict]:
        """富媒体落地：按类型下载到 temp/<子目录>（emoji/voice/video/other），不平铺。

        - storage.download_video=false 时，视频附件不下载不处理，仅保留 url/元信息供上下文引用
        - temp 文件由 cleanup_temp() 按 storage.temp_ttl_hours 定期清理
        - raw 是事件的原始附件 dict 列表：botpy 的附件模型会丢掉 asr_refer_text，
          平台的语音转写只能从这里取（按 url 对齐）
        """
        sid = session_label(key)
        download_video = bool((self.cfg.storage_cfg or {}).get("download_video", False))
        asr_by_url = {(r.get("url") or ""): str(r.get("asr_refer_text") or "").strip()
                      for r in (raw or []) if isinstance(r, dict)}
        out = []
        for a in attachments:
            ctype = a.content_type or ""
            rec = {
                "content_type": ctype,
                "filename": a.filename,
                "url": a.url,
                "size": a.size,
                "local_path": None,
                "asr_text": asr_by_url.get(a.url or "", ""),
            }
            is_video = "video" in ctype.lower()
            if a.url and not (is_video and not download_video):
                try:
                    sub = self._media_kind(ctype)
                    # 落地名 = 毫秒 + 附件短标识：与正文占位符 [图片 xxxx] 同一段，肉眼可对齐
                    stem = media_id(a.filename) or Path(a.filename or "file").stem or "file"
                    fname = f"{int(time.time() * 1000)}_{stem}{Path(a.filename or 'file').suffix}"
                    p = self.cfg.media_dir(sub) / fname
                    # 流式落盘：不再先 r.read() 整包进内存，写盘也不阻塞事件循环
                    total = await self._download_to(a.url, p, MAX_ATTACHMENT_BYTES)
                    rec["local_path"] = str(p)
                    note = ""
                    if sub == "voice" and not rec["asr_text"]:
                        note = "（平台未给转写，正文只保留标记）"
                    logger.info("富媒体落地 %s/%s %s%s", sub, p.name, human_size(total), note,
                                extra={"session": sid})
                except Exception as e:  # noqa: BLE001
                    logger.warning("富媒体下载失败 %s: %s", a.filename, e, extra={"session": sid})
            elif is_video and not download_video:
                logger.debug("视频不下载（storage.download_video=false），保留 URL: %s",
                             media_id(a.filename) or a.filename, extra={"session": sid})
            out.append(rec)
        return out

    @staticmethod
    def _media_kind(ctype: str) -> str:
        """按 content_type 归类：表情包/图片→emoji，语音→voice，视频→video，其余→other。"""
        c = (ctype or "").lower()
        if any(k in c for k in ("voice", "audio", "silk")):
            return "voice"
        if any(k in c for k in ("video",)):
            return "video"
        if any(k in c for k in ("image", "emoji", "face", "gif", "png", "jpeg", "jpg", "webp")):
            return "emoji"
        return "other"

    def cleanup_temp(self) -> int:
        """清理 temp/ 下超过 storage.temp_ttl_hours 小时的文件（递归，保留 logs/），返回移除数。"""
        ttl_hours = float((self.cfg.storage_cfg or {}).get("temp_ttl_hours", 24))
        cutoff = time.time() - ttl_hours * 3600
        removed = 0
        if not self.temp_dir.exists():
            return 0
        for p in self.temp_dir.rglob("*"):
            if not p.is_file():
                continue
            if "logs" in p.parts:
                continue  # 日志不属于媒体 TTL 清理
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except OSError:
                continue
        if removed:
            logger.info("Temp清理: 移除 %d 个过期文件（>%.0fh）", removed, ttl_hours)
        return removed

    @staticmethod
    async def _download_to(url: str, path: Path, max_bytes: int) -> int:
        """流式下载到 path，超过 max_bytes 直接中止并清理半截文件。"""
        total = 0
        async with aiohttp.ClientSession() as s:
            async with s.get(url, timeout=aiohttp.ClientTimeout(total=60)) as r:
                r.raise_for_status()
                try:
                    declared = int(r.headers.get("Content-Length") or 0)
                except ValueError:
                    declared = 0
                if declared and declared > max_bytes:
                    raise RuntimeError(
                        f"附件超过 {max_bytes // 1048576}MB 上限（{declared} bytes）")
                f = await asyncio.to_thread(path.open, "wb")
                try:
                    async for chunk in r.content.iter_chunked(64 * 1024):
                        total += len(chunk)
                        if total > max_bytes:
                            raise RuntimeError(f"附件超过 {max_bytes // 1048576}MB 上限")
                        await asyncio.to_thread(f.write, chunk)
                except Exception:
                    await asyncio.to_thread(f.close)
                    await asyncio.to_thread(path.unlink, True)
                    raise
                await asyncio.to_thread(f.close)
        return total

    # ---------- 发送 ----------

    async def send_text(self, target: str, content: str, scene: str, msg_id: str | None = None,
                        msg_seq: int = 1, event_id: str | None = None,
                        message_reference: dict | None = None, display: str | None = None):
        """发送文本。携带 msg_id 为被动回复（msg_seq 递增支持同一消息多次回复，event_id 为前置事件 ID）。

        群聊里的 @成员 标记（<qqbot-at-user id="member_openid" />）官方只在 markdown 消息生效，
        塞进普通文本消息会被原样显示成标签文字，所以含 at 标记时改发 msg_type=2；
        markdown 被平台拒绝（审核/权限）就退回普通文本，用 display 的 @昵称 纯文字，
        保证消息一定发得出去、也只是少个高亮。
        """
        has_at = "qqbot-at-user" in content
        if scene == "group" and has_at:
            try:
                resp = await self.api.post_group_message(
                    group_openid=target, msg_type=2,
                    markdown={"content": content},
                    msg_id=msg_id, msg_seq=msg_seq, event_id=event_id,
                    message_reference=message_reference,
                )
                runtime.outbound()
                return resp
            except Exception as e:  # noqa: BLE001
                logger.warning("群 markdown @ 消息被拒，退回普通文本: %s", e,
                               extra={"session": session_label(f"group:{target}")})
                content = display or AT_TAG_RE.sub("", content).strip()
        if scene == "group":
            resp = await self.api.post_group_message(
                group_openid=target, msg_type=0, content=content,
                msg_id=msg_id, msg_seq=msg_seq, event_id=event_id,
                message_reference=message_reference,
            )
        else:
            resp = await self.api.post_c2c_message(
                openid=target, msg_type=0, content=content,
                msg_id=msg_id, msg_seq=msg_seq, event_id=event_id,
                message_reference=message_reference,
            )
        runtime.outbound()
        return resp

    async def upload_and_send_media(
        self, target: str, scene: str, file_type: int, source: str,
        msg_id: str | None = None, msg_seq: int = 1,
    ) -> tuple[bool, str]:
        """富媒体上传并发送。file_type: 1 图片 / 2 视频 / 3 语音(silk) / 4 文件。

        「这条 source 到底是什么、允不允许发、走直传还是签名链接」的判定在 ggbot.core.outbox，
        这里只管按它给的结论去调 QQ 的上传与发送接口。
        返回 (ok, detail)，detail 只含安全的展示名，不含签名 URL。
        """
        local, url, display, error = resolve_media_source(self.cfg, source)
        if error:
            return False, error
        try:
            media = await self._upload_media(target, scene, file_type, url=url,
                                             local=local, name=display)
            if not media.get("file_info"):
                return False, f"上传未返回 file_info: {media}"
            if scene == "group":
                await self.api.post_group_message(
                    group_openid=target, msg_type=7, media=media, msg_id=msg_id, msg_seq=msg_seq
                )
            else:
                await self.api.post_c2c_message(
                    openid=target, msg_type=7, media=media, msg_id=msg_id, msg_seq=msg_seq
                )
            logger.debug("富媒体发送成功 file_type=%d %s", file_type, display,
                         extra={"session": session_label(f"{scene}:{target}")})
            runtime.outbound()
            return True, display
        except Exception as e:  # noqa: BLE001
            logger.exception("富媒体发送失败", extra={"session": session_label(f"{scene}:{target}")})
            return False, f"富媒体发送失败: {e}"

    async def _upload_media(self, target: str, scene: str, file_type: int, *,
                            url: str | None, local: Path | None, name: str) -> dict:
        """上传富媒体到 QQ，返回 media 对象（file_uuid/file_info/ttl）。"""
        payload: dict = {"file_type": file_type, "srv_send_msg": False}
        if local is not None:
            payload["file_data"] = base64.b64encode(local.read_bytes()).decode()
            payload["file_name"] = name
        else:
            payload["url"] = url
        if scene == "group":
            payload["group_openid"] = target
            route = Route("POST", "/v2/groups/{group_openid}/files", group_openid=target)
        else:
            payload["openid"] = target
            route = Route("POST", "/v2/users/{openid}/files", openid=target)
        result = await self.api._http.request(route, json=payload)
        if not isinstance(result, dict):
            raise RuntimeError(f"上传接口返回异常: {result}")
        return {
            "file_uuid": result.get("file_uuid", ""),
            "file_info": result.get("file_info"),
            "ttl": result.get("ttl", 0),
        }
