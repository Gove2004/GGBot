"""会话显示标签：场景名 + 4 位 openid（`群聊#1A2B` / `私聊#3C4D`）。"""

from __future__ import annotations

SYSTEM_LABEL = "系统#0000"
# 系统会话记录日程注入等系统消息，只作内部记录。GLOBAL_SESSION_ID 是退役的全局时间线会话 id，
# 早已不再创建/写入，仅留作把旧库里的遗留行挡在面板会话列表外的防御过滤。
GLOBAL_SESSION_ID = "global:timeline"
SYSTEM_SESSION_ID = "system:0000"
SYSTEM_SESSION_LABEL = "系统会话"

SHORT_ID_LEN = 4


def oid4(oid: str | None) -> str:
    """openid 前 4 位（日志/面板展示用的稳定短标识）。"""
    return (oid or "")[:SHORT_ID_LEN]


def session_label(sid: str | None) -> str:
    """session key（group:<gid> / c2c:<openid>）→ 群聊#1A2B / 私聊#3C4D / 系统#0000。"""
    prefix, sep, rest = (sid or "").partition(":")
    if sep and prefix == "group":
        return "群聊#" + (oid4(rest) or "0000")
    if sep and prefix == "c2c":
        return "私聊#" + (oid4(rest) or "0000")
    raw = oid4(rest if sep else sid)
    if not raw or raw.lower().startswith("syst"):
        return SYSTEM_LABEL
    return "系统#" + raw
