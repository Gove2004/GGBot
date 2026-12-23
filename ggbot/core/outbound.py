"""正文发送通道：模型唯一的说话方式就是把话写进回复正文，由这里逐行拆成消息发出去。

它不是 Tool（模型看不到、也不该看到），所以住在 ggbot 里：
「发送: <正文>」这行日志、@昵称 与 [引用 关键词] 的还原、被动失败降级主动，都在这一处。
"""

from __future__ import annotations

import asyncio
import logging
import re

from ggbot.core.outbox import note_sent
from ggbot.util.logging_setup import clip
from ggbot.util.session import session_label
from ggbot.util.text import (
    AT_NAME_RE,
    CHAT_HEAD_RE,
    PLACEHOLDER_INLINE_RE,
    PLACEHOLDER_RE,
    QUOTE_RE,
    SILENCE_CALL_INLINE_RE,
    SILENCE_RE,
    strip_context_tags,
    to_str,
    tool_placeholder_res,
)

logger = logging.getLogger("ggbot.outbound")


class Outbound:
    """把一段正文发到当前会话：拆行、@ 与引用还原、入库、降级主动发送。"""

    def __init__(self, cfg, storage, bot, outbox):
        self.cfg = cfg
        self.storage = storage
        self.bot = bot
        self.outbox = outbox  # 出站账本：每一条发送都记一行 sends，排查不用翻日志
        # 工具名真值由 ToolExecutor 在注册表建好后注入：正文里写 [memory_add] 这类占位要硬拦，
        # 名单不手写，新增工具自动覆盖（见 text.tool_placeholder_res）
        self.tool_names: tuple[str, ...] = ()

    async def send(self, ctx: dict, content) -> dict:
        content = strip_context_tags(to_str(content).strip())
        sid = ctx.get("session_id")
        extra = {"session": session_label(sid)}
        # 带引用才查库（不命中要扫完整个会话，实测 1 万条约 50ms）：放线程里，别卡收发
        if QUOTE_RE.match(content):
            content, reference = await asyncio.to_thread(self._parse_quote, content, ctx)
        else:
            reference = None
        if not content:
            return {"ok": False, "error": "content 为空"}
        if SILENCE_RE.match(content):
            logger.warning("正文只有沉默标志，已拦截不发送: %s", clip(content, 40), extra=extra)
            return {"ok": False, "error": "这一轮不接话请直接调用 silence 工具"}
        if PLACEHOLDER_RE.match(content):
            logger.warning("正文只有占位符，已拦截不发送: %s", clip(content, 40), extra=extra)
            return {
                "ok": False,
                "error": "不要用 [表情]/[语音]/[图片] 占位符；发表情调 send_emoji，"
                         "发语音调 send_voice",
            }
        tool_full, tool_inline = tool_placeholder_res(self.tool_names)
        if tool_full.match(content):
            logger.warning("正文只有工具名占位，已拦截不发送: %s", clip(content, 40), extra=extra)
            return {
                "ok": False,
                "error": "工具名不要写进正文（如 [memory_add]）；要用就直接调用那个工具",
            }
        cleaned = PLACEHOLDER_INLINE_RE.sub("", content).strip()
        if cleaned != content:
            # 只报被剔除的占位符，不复读整段正文（发送行里记的就是剔除后的干净正文）
            removed = " ".join(dict.fromkeys(PLACEHOLDER_INLINE_RE.findall(content)))
            logger.warning("正文夹带占位符已剔除: %s（余文照常发送）", removed, extra=extra)
            content = cleaned
            if not content:
                return {"ok": False, "error": "content 只剩占位符，请改用媒体工具发送"}
        cleaned = SILENCE_CALL_INLINE_RE.sub("", content).strip()
        if cleaned != content:
            removed = " ".join(dict.fromkeys(SILENCE_CALL_INLINE_RE.findall(content)))
            logger.warning("正文夹带沉默调用文字已剔除: %s（余文照常发送）", removed, extra=extra)
            content = cleaned
            if not content:
                return {"ok": False, "error": "这一轮不接话请直接调用 silence 工具"}
        cleaned = tool_inline.sub("", content).strip()
        if cleaned != content:
            removed = " ".join(dict.fromkeys(tool_inline.findall(content)))
            logger.warning("正文夹带工具名占位已剔除: %s（余文照常发送）", removed, extra=extra)
            content = cleaned
            if not content:
                return {"ok": False, "error": "content 只剩工具名占位，请直接调用工具"}
        # 剥掉占位/沉默调用/工具名/上下文标签后，原 token 两侧的空格会并成多余空格，收成一个
        content = re.sub(r"[ \t　]{2,}", " ", content).strip()
        # 入库与回传给模型的都用这份"人看的"文本；发给 QQ 的 wire 只在群聊里把
        # @昵称 换成官方 at 标记（标记只在 markdown 消息生效，见 QQBot.send_text）
        display = content
        is_group = ctx.get("scene") == "group"
        # 模型偶尔用换行/空行把多句拼进一条，这里拆成多条依次发送，
        # 避免出现"A 空行 B"式的整段回复
        segments = [strip_context_tags(s.strip()) for s in re.split(r"\n+", display) if s.strip()]
        segments = [s for s in segments if s] or [display]
        # 模型偶尔把「昵称 23:38：」这种聊天记录头当一条消息发（弱模型发过多次，还会入库
        # 喂回历史越学越像）：整段只剩记录头的行不发，也不入库；和正文混在一起时只剔掉那几行。
        heads = [s for s in segments if CHAT_HEAD_RE.match(s)]
        if heads:
            segments = [s for s in segments if not CHAT_HEAD_RE.match(s)]
            if not segments:
                logger.warning("正文只有聊天记录头，已拦截不发送: %s", clip(heads[0], 40), extra=extra)
                return {"ok": False,
                        "error": "正文只有「昵称 时间：」这种聊天记录头；别写它，直接说要说的话"}
            logger.warning("正文夹带聊天记录头已剔除: %s（余文照常发送）",
                           " ".join(dict.fromkeys(heads)), extra=extra)
        reply_cfg = getattr(self.cfg, "reply", {}) or {}
        gap = max(0.0, float(reply_cfg.get("segment_gap_sec", 2) or 0))
        # 段数封顶：每段之间要睡 gap 秒、每段各记一次主动条数。模型写二十行就是二十条消息
        # 加四十秒，撞群聊每分钟 20 条的平台上限；超出的部分并进最后一条，意思不丢、节奏不炸。
        max_segments = int(reply_cfg.get("max_segments", 4) or 0)
        if max_segments > 0 and len(segments) > max_segments:
            tail_from = max_segments - 1
            merged = segments[tail_from:]
            logger.info("正文 %d 段超过上限 %d，后 %d 段并为一条",
                        len(segments), max_segments, len(merged), extra=extra)
            segments = segments[:tail_from] + ["\n".join(merged)]
        for i, seg in enumerate(segments):
            # @昵称 解析要查库：整段丢到线程里一次性算完，别在事件循环上按人查
            wire = await asyncio.to_thread(self._apply_mentions, seg, ctx) if is_group else seg
            via = await self._send_one(ctx, seg, wire, reference, extra)
            ctx["msg_seq"] = int(ctx.get("msg_seq") or 1) + 1
            if via == "passive":
                # 这一条确实走被动发出去了：把锚点进度同步到 ctx，失败分支也能落账
                ctx["anchor_sent"] = True
                ctx["anchor_next_seq"] = ctx["msg_seq"]
            elif sid:
                # 主动消息按「条」记账：一轮拆成几段就是几条，按轮记会低估、
                # 连发几轮就撞平台每分钟上限
                self.outbox.gate.note(sid)
            logger.info("发送: %s", clip(seg, 200), extra=extra)
            if sid:
                await asyncio.to_thread(self.storage.add_message, sid, "assistant", "bot", seg)
            # 入库成功后才记「这一轮说过话」：add_message / on_sent 失败时这轮按失败落账，不冒充已答
            note_sent(ctx)
            if gap and i < len(segments) - 1:
                await asyncio.sleep(gap)
        # 送达与否只看有没有异常/降级行（同一信息只打一行），成功不再补确认行
        return {"ok": True, "sent": display}

    async def _send_one(self, ctx: dict, seg: str, wire: str,
                        reference: dict | None, extra: dict) -> str:
        """发一条正文：先按这一轮的身份发，被动被平台拒了就降级主动重发一次。

        每次尝试都在 sends 里落一行（含被拒的原因），「被动回复是不是过期了」查表即可，
        不用翻日志；重发仍失败就把异常交给上层，由回合记账为失败。
        """
        seq = int(ctx.get("msg_seq") or 1)
        passive = bool(ctx.get("msg_id"))
        kwargs = {"message_reference": reference} if reference else {}
        try:
            await self.bot.send_text(ctx["target"], wire, ctx["scene"], ctx.get("msg_id"), seq,
                                     ctx.get("event_id"), display=seg, **kwargs)
            via = "passive" if passive else "proactive"
            await asyncio.to_thread(self.outbox.record, ctx, kind="正文", ok=True, via=via)
            return via
        except Exception as e:  # noqa: BLE001
            if not passive:
                await asyncio.to_thread(self.outbox.record, ctx, kind="正文", ok=False,
                                        via="proactive", detail=str(e))
                raise
            await asyncio.to_thread(self.outbox.record, ctx, kind="正文", ok=False,
                                    via="passive", detail=str(e))
            # 被动回复失败（msg_id 过期等）→ 降级主动发送，确保送达；
            # 主动通道不带引用，避免已失效的消息 ID 再触发一次失败。
            # 降级也是主动消息：先问闸门，被拦下就记失败、把这一轮交回上层，不能硬发。
            blocked = self.outbox.gate.block_reason(ctx["session_id"])
            ctx["passive"] = False
            ctx["msg_id"] = None
            # event_id 是被动回复的一次性凭据：msg_id 已被平台拒掉后继续带着它，
            # 后续富媒体/文本路径可能再撞一次同样的 40034027。msg_seq 回到主动
            # 通道的默认序号，避免 sends 账本里留下一个没有 msg_id 的被动序号。
            ctx["event_id"] = None
            ctx["msg_seq"] = 1
            if blocked:
                await asyncio.to_thread(self.outbox.record, ctx, kind="正文", ok=False,
                                        via="fallback", detail=blocked)
                logger.warning("被动失败且主动被拦（%s），本条放弃", blocked, extra=extra)
                raise RuntimeError(f"被动回复失败，降级主动被拦：{blocked}") from e
            logger.warning("被动回复失败，降级主动发送: %s", e, extra=extra)
            try:
                # 降级是全新一条主动消息，(msg_id=None) 必须配主动序号 1，不能沿用
                # 进入 _send_one 时拿到的被动局部 seq（可能是 2、3）。
                await self.bot.send_text(ctx["target"], wire, ctx["scene"], None, 1, display=seg)
            except Exception as e2:  # noqa: BLE001
                await asyncio.to_thread(self.outbox.record, ctx, kind="正文", ok=False,
                                        via="fallback", detail=str(e2))
                raise
            await asyncio.to_thread(self.outbox.record, ctx, kind="正文", ok=True, via="fallback")
            return "fallback"

    def _parse_quote(self, content: str, ctx: dict) -> tuple[str, dict | None]:
        """解析开头的 [引用 关键词]：回查本会话消息并生成 QQ message_reference。"""
        m = QUOTE_RE.match(content)
        if not m:
            return content, None
        head = (m.group("head") or "").strip()
        # 剥掉关键词领头的分隔标点（逗号/顿号/冒号）：弱模型写 [引用，耳听是谁] 时
        # 别让领逗号跟着进回查，否则 instr 匹配不到、引用落到错误消息上。
        needle = (m.group(2) or "").strip().lstrip("，,、：:").strip()
        sid = ctx.get("session_id")
        target = None
        if needle and self.storage is not None and sid:
            target = self.storage.find_message_id(sid, needle)
        if not target:
            target = ctx.get("msg_id")
        body = content[m.end():].strip()
        ref = {"message_id": target, "ignore_get_message_error": True} if target else None
        return " ".join(p for p in (head, body) if p), ref

    def _apply_mentions(self, content: str, ctx: dict) -> str:
        """把 @昵称 换成 QQ 的 <qqbot-at-user id="member_openid" />；查不到的人保持原样。

        官方只在 markdown 消息里解析该标记，QQBot.send_text 负责切换通道，
        被拒时退回显示文本；入库与日志用的始终是 @昵称 的可读原文。
        """
        if self.storage is None:
            return content
        sid = ctx.get("session_id")
        # 同一段里重复 @同一个人只查一次库；整段替换仍在一次 to_thread 里完成
        cache: dict[tuple[str, str], str] = {}
        for m in AT_NAME_RE.finditer(content):
            key = (m.group("name"), m.group("tag") or "")
            if key not in cache:
                cache[key] = self.storage.find_sender_openid(key[0], sid, m.group("tag")) or ""

        def repl(m: re.Match) -> str:
            openid = cache.get((m.group("name"), m.group("tag") or ""), "")
            # 查不到（退群、短 id 对不上、同名歧义）时只回退昵称，不能把
            # #4位id 原样漏进正文——那是内部身份，不是用户可见的文本。
            return f'<qqbot-at-user id="{openid}" />' if openid else f"@{m.group('name')}"

        return AT_NAME_RE.sub(repl, content)
