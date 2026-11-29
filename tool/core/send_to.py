"""跨会话主动发送：甲在本群让机器人给乙（另一个群/私聊）带话，就真的发过去。

v3.7「不再区分会话」的落地动作：回复正文只发当前会话（outbound），而本工具是一个
显式动作，可把一句话送到任意已知成员的单聊或任意群。门槛 L3（指挥者），目标必须是
库里认识的人（在某个群发过言）或显式群 id，不认识就失败返回，绝不瞎猜 openid。

QQ 官方约束（失败时如实回给模型，不假装成功）：主动单聊要求对方没关「允许机器人主动
发消息」；主动条数有日/月配额；走被动回复则要求对方与机器人互加。这些由平台裁决，
本工具只负责把失败原因带回来。
"""

from __future__ import annotations

import asyncio
import logging
import re

from ggbot.util.session import session_label
from ggbot.util.text import strip_context_tags

from ..base import Tool

logger = logging.getLogger("ggbot.tools")

_OPENID_RE = re.compile(r"^[0-9A-Fa-f]{16,}$")


class SendTo(Tool):
    name = "send_to"
    min_level = 3
    description = (
        "把一句话主动发给另一个会话：给某个人发单聊（to 填 TA 的昵称或 openid），"
        "或往某个群发（to 填 group:<群openid>）。用于「甲让你给乙带话/提醒乙」这类跨会话委托。"
        "只发真正要送达的那句话；当前会话的回复仍走正文。目标不认识或平台拒发会返回失败原因。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "to": {"type": "string",
                   "description": "目标：成员昵称/openid（单聊），或 group:<群openid>（群发）"},
            "text": {"type": "string", "description": "要送达的正文，一句话即可"},
        },
        "required": ["to", "text"],
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        to = str(args.get("to") or "").strip()
        text = strip_context_tags(str(args.get("text") or "").strip())
        if not to or not text:
            return {"ok": False, "error": "to 与 text 都不能为空"}

        if to.startswith("group:"):
            target, scene = to[len("group:"):].strip(), "group"
        elif _OPENID_RE.match(to):
            target, scene = to, "c2c"
        else:
            target = self.rt.storage.find_sender_openid(to, None, None)
            scene = "c2c"
            if not target:
                return {"ok": False,
                        "error": f"找不到叫「{to}」的人：TA 得在某个群发过言才认识；同名多人时请给 openid"}
        if not target:
            return {"ok": False, "error": "目标为空"}
        sid = f"{scene}:{target}"

        try:
            await self.rt.bot.send_text(target, text, scene, msg_id=None, msg_seq=1)
        except Exception as e:  # noqa: BLE001
            logger.warning("跨会话发送失败 %s: %s", session_label(sid), e,
                           extra={"session": session_label(sid)})
            return {"ok": False,
                    "error": f"发给 {to} 失败：{e}（对方可能关了主动消息、未互加或触到主动配额）"}

        tctx = {"session_id": sid, "target": target, "scene": scene,
                "actor": ctx.get("actor") or {}}
        try:
            await asyncio.to_thread(self.rt.outbox.record, tctx, kind="send_to", ok=True, detail="")
            await asyncio.to_thread(self.rt.storage.add_message, sid, "assistant", "bot", text)
        except Exception as e:  # noqa: BLE001
            logger.warning("跨会话发送落账失败 %s: %s", session_label(sid), e)
        logger.info("跨会话发送: %s -> %s", session_label(ctx.get("session_id")),
                    session_label(sid), extra={"session": session_label(sid)})
        return {"ok": True, "sent": f"已发给 {to}（{session_label(sid)}）: {text}"}


def get_tools(rt):
    return [SendTo(rt)]