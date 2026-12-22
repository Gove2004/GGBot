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
    description = "把话发到别的群或私聊。"
    parameters = {
        "type": "object",
        "properties": {
            "to": {"type": "string",
                   "description": "目标：成员昵称（如 小明）、openid，或 group:<群openid> / c2c:<openid>；"
                                  "同名多人时按返回的 openid 精确指定"},
            "text": {"type": "string", "description": "要送达的正文，一句话即可"},
        },
        "required": ["to", "text"],
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        to = str(args.get("to") or "").strip()
        text = strip_context_tags(str(args.get("text") or "").strip())
        if not to or not text:
            return {"ok": False, "error": "to 与 text 都不能为空"}

        # 弱模型常把会话 id 整段抄来（c2c:… / group:…），甚至拼成 group:c2c:…：
        # 剥掉场景前缀取 openid，双层前缀以内层为准（那才是它真正想指的会话类型）。
        scene = None
        m = re.match(r"^(group|c2c):(.+)$", to)
        if m:
            scene, rest = m.group(1), m.group(2).strip()
            m2 = re.match(r"^(group|c2c):(.+)$", rest)
            if m2:
                scene, rest = m2.group(1), m2.group(2).strip()
            to = rest
        if scene == "group":
            target = to
        elif scene == "c2c" and _OPENID_RE.match(to):
            target = to
        elif _OPENID_RE.match(to):
            target, scene = to, "c2c"
        else:
            target = self.rt.storage.find_sender_openid(to, None, None)
            scene = "c2c"
            if not target:
                cands = self.rt.storage.sender_candidates(to)
                if len(cands) > 1:
                    listing = "；".join(
                        f"{session_label(c['session_id']) if c['session_id'] else '未知会话'} "
                        f"openid={c['openid']}" for c in cands[:6])
                    return {"ok": False,
                            "error": f"「{to}」有多个同名的人，用 openid 精确指定（c2c:<openid>）：{listing}"}
                return {"ok": False,
                        "error": f"找不到「{to}」：给昵称、openid，或 group:<群openid>；"
                                 f"TA 得在某个群发过言才认识"}
        if not target:
            return {"ok": False, "error": "目标为空"}
        sid = f"{scene}:{target}"

        # 跨会话发送永远是主动消息：和正文/媒体的主动分支同一道闸门，被拦就不碰平台
        blocked = self.rt.outbox.gate.block_reason(sid)
        if blocked:
            logger.warning("跨会话发送被拦 %s: %s", session_label(sid), blocked,
                           extra={"session": session_label(sid)})
            return {"ok": False, "error": f"发给 {to} 被拦：{blocked}（稍后再试）"}

        try:
            await self.rt.bot.send_text(target, text, scene, msg_id=None, msg_seq=1)
        except Exception as e:  # noqa: BLE001
            logger.warning("跨会话发送失败 %s: %s", session_label(sid), e,
                           extra={"session": session_label(sid)})
            return {"ok": False,
                    "error": f"发给 {to} 失败：{e}（对方可能关了主动消息、未互加或触到主动配额）"}
        # 发出一条记一条：频控口径与 outbound/send_media 一致，按条计数不是按轮
        self.rt.outbox.gate.note(sid)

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