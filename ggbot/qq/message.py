"""QQ 消息富文本解析与 botpy 消息模型适配（纯数据层，不发网络请求）。"""

from __future__ import annotations

import base64
import json
import re

from botpy.message import C2CMessage, GroupMessage

from ggbot.util.media import attach_marker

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