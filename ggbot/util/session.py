"""会话显示标签：场景名 + 4 位 openid（`群聊#1A2B` / `私聊#3C4D`）。"""

from __future__ import annotations

SYSTEM_LABEL = "系统#0000"
# 面板里的两个固定会话：全局会话是跨会话时间线，系统会话记录日程注入等系统消息。
GLOBAL_SESSION_ID = "global:timeline"
GLOBAL_LABEL = "全局会话"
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
