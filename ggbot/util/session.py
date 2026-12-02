"""会话显示标签：场景前缀 + 8 位 openid（不解析真名，避免白名单/网络依赖）。"""

from __future__ import annotations

SYSTEM_LABEL = "系统00000000"
# 面板里的两个固定会话：全局会话是跨会话时间线，系统会话记录日程注入等系统消息。
GLOBAL_SESSION_ID = "global:timeline"
GLOBAL_LABEL = "全局会话"
SYSTEM_SESSION_ID = "system:0000"
SYSTEM_SESSION_LABEL = "系统会话"


def oid8(oid: str | None) -> str:
    """openid 前 8 位（日志/面板展示用）。"""
    return (oid or "")[:8]


def session_label(sid: str | None) -> str:
    """session key（group:<gid> / c2c:<openid>）→ 群聊xxxxxxxx / 私聊xxxxxxxx / 系统00000000。"""
    prefix, sep, rest = (sid or "").partition(":")
    if sep and prefix == "group":
        return "群聊" + oid8(rest)
    if sep and prefix == "c2c":
        return "私聊" + oid8(rest)
    raw = oid8(rest if sep else sid)
    if not raw or raw.lower() == "system":
        return SYSTEM_LABEL
    return "系统" + raw
