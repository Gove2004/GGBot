"""发言决策：所有触发都收成一份 TurnTrigger，走同一条回合路径。

触发源（谁来开口）：
- 在线窗口聚合好的一批消息（process_batch）；
- 被@/喊名/私聊唤醒的单条消息（reply_now，legacy 模式用）；
- 日程到点，没有本轮消息也要能跑（run_schedule，window 模式进窗口队列，legacy 直接提交）。

不管哪种，执行都只有 run(trigger) 这一条：
会话锁 → outbox.open_turn（有锚点走被动回复，没锚点先过主动频控闸门）→ 权限主体解析 →
上下文组装 + agent 循环（模型自己决定说还是调 silence）→ 落账（messages.reply_state /
outbox.commit_turn 锚点序号与频控计数）→ 返回 TurnStatus。
作息的记账挂在出站 ctx 上，当场发生：真发出去一条就续一次期（本轮累计封顶），
向模型发一次请求只保命不续期，见 _open_turn。
"""

from __future__ import annotations

import asyncio
import logging

from ggbot.core.outbox import Outbox
from ggbot.core.storage import REPLY_ANSWERED, REPLY_FAILED, REPLY_SKIPPED
from ggbot.util.session import session_label

from ggbot.core.presence.state import SessionState
from ggbot.core.presence.trigger import TurnKind, TurnStatus, TurnTrigger

logger = logging.getLogger("ggbot.presence")

# 可选的循环执行器覆写：默认调用注入的 executor.run_turn；测试可替换本模块属性
agent_loop = None


class TurnDecider:
    def __init__(self, storage, llm, perms, context, archiver, executor, outbox: Outbox):
        self.storage = storage
        self.llm = llm
        self.perms = perms
        self.context = context  # 上下文组装
        self.archiver = archiver  # 满窗时交给它的归档
        self.executor = executor  # 工具执行器：agent 循环与正文通道都在这里
        self.outbox = outbox
        # 同一会话同时只允许一个回合：窗口批次、@唤醒、日程三路可能并发，
        # 交错会让锚点 msg_seq 被抢、回复乱序。锁只按会话隔离，不阻塞别的群。
        self._session_locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, sid: str) -> asyncio.Lock:
        lock = self._session_locks.get(sid)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[sid] = lock
        return lock

    # ---------- 统一回合 ----------

    async def run(self, trigger: TurnTrigger, st: SessionState | None = None) -> TurnStatus:
        """执行一场回合。三条触发入口最终都落到这里，记账口径只此一份。"""
        sid = trigger.sid
        label = session_label(sid)
        rid = 0
        if trigger.kind is TurnKind.SCHEDULE:
            # 日程到点没有触发者，权限主体是当初排下它的人，不是模型
            rid = int((trigger.schedule or {}).get("id") or 0)
            actor = await asyncio.to_thread(
                self.perms.resolve, (trigger.schedule or {}).get("owner"),
                (trigger.schedule or {}).get("owner_name"))
            if actor["level"] <= 0:
                logger.warning("日程 #%d 跑不了：创建者权限为禁止", rid, extra={"session": label})
                return TurnStatus.DENIED
        elif not trigger.msgs:
            return TurnStatus.SILENCE
        async with self._lock_for(sid):
            ctx, blocked = self._open_turn(sid, trigger.msgs, st)
            if ctx is None:
                if trigger.kind is TurnKind.SCHEDULE:
                    logger.debug("日程 #%d 被拦（%s），下一轮再试", rid, blocked, extra={"session": label})
                else:
                    logger.debug("在线普通消息批次跳过回复（%s）%d 条", blocked, len(trigger.msgs),
                                 extra={"session": label})
                return TurnStatus.BLOCKED
            return await self._execute(trigger, ctx)

    async def _execute(self, trigger: TurnTrigger, ctx: dict) -> TurnStatus:
        """跑完 agent 循环并按结果落账。任何失败只落状态，不向上抛。

        结果只看两件事：回合里有没有真的发出去（ctx.sent_any，正文或媒体都算），
        以及有没有工具报错。没发出去也没报错 = 模型选择沉默/没话可说。
        续期不在这里补记——发出去那一下由 ctx 上的钩子当场记。
        """
        sid = trigger.sid
        label = session_label(sid)
        ids = trigger.msg_ids
        n = len(trigger.msgs)
        is_sched = trigger.kind is TurnKind.SCHEDULE
        rid = int((trigger.schedule or {}).get("id") or 0) if is_sched else 0
        try:
            await self._agent_loop(sid, trigger.msgs, ctx, schedule=trigger.schedule)
        except Exception as e:  # noqa: BLE001
            if is_sched:
                logger.warning("日程 #%d 执行失败: %s", rid, e, extra={"session": label})
            else:
                logger.warning("回复生成失败 n=%d: %s", n, e, extra={"session": label})
            # 失败前已成功发出的段落要落锚点进度，避免下一轮复用同一个 msg_seq
            await asyncio.to_thread(self.outbox.commit_anchor, sid, ctx)
            if ids:
                await asyncio.to_thread(self.storage.finish_backlog, ids, REPLY_FAILED)
            return TurnStatus.ERROR
        if ctx.get("sent_any"):
            if ids:
                await asyncio.to_thread(self.storage.finish_backlog, ids, REPLY_ANSWERED)
            await asyncio.to_thread(self.outbox.commit_turn, sid, ctx)
            return TurnStatus.SENT
        if ctx.get("tool_error"):
            if is_sched:
                logger.warning("日程 #%d 工具执行失败: %s", rid, ctx["tool_error"],
                               extra={"session": label})
            elif ctx.get("passive"):
                logger.warning("工具执行失败 n=%d: %s", n, ctx["tool_error"], extra={"session": label})
            else:
                logger.warning("主动回复失败 n=%d（群主需开启「机器人主动在群聊内发言」）: %s",
                               n, ctx["tool_error"], extra={"session": label})
            if ids:
                await asyncio.to_thread(self.storage.finish_backlog, ids, REPLY_FAILED)
            return TurnStatus.ERROR
        if ids:
            await asyncio.to_thread(self.storage.finish_backlog, ids, REPLY_SKIPPED)
        return TurnStatus.SILENCE

    # ---------- 三条触发入口（薄封装，保留原签名） ----------

    async def process_batch(self, msgs: list[dict], st: SessionState | None = None) -> bool:
        """在线批次：聚合成一轮决策，先试被动回复，回不去才看主动闸门。

        普通群消息（全量事件）的 msg_id 同样能被动回复，这样不占主动消息额度；
        主动发送受平台 20 条/分钟、1000 条/天（群主需开启「机器人主动在群聊内发言」）
        与本地 proactive_per_minute/proactive_per_day 约束，被闸门拦下则本轮不回复。
        """
        return await self.run(TurnTrigger.for_messages(msgs), st) == TurnStatus.SENT

    async def reply_now(self, inbound: dict, st: SessionState | None = None) -> bool:
        """唤醒即时回复：单条消息直接走一个回合。"""
        return await self.run(TurnTrigger.for_messages([inbound], reason="wake"), st) == TurnStatus.SENT

    async def run_schedule(self, sid: str, schedule: dict,
                           st: SessionState | None = None) -> str:
        """日程到点：跑一个完整回合，返回 sent / silence / blocked / error / denied。

        - sent：真发出去了（正文或媒体都算）；
        - silence：模型跑完了但判断没什么可说（数据没变就不吵人），同样算跑过一场；
        - blocked：锚点用尽且主动被闸门拦下，这一场什么都没做，下一轮再试；
        - error：生成失败或工具报错，由调用方记失败次数；
        - denied：创建者权限已降为禁止，这条日程再也跑不了。
        """
        return str(await self.run(TurnTrigger.for_schedule(sid, schedule), st))

    # ---------- 出站与回合 ----------
    def _open_turn(self, sid: str, msgs: list[dict],
                   st: SessionState | None = None) -> tuple[dict | None, str | None]:
        target, scene = self._target_scene(sid, msgs)
        ctx, blocked = self.outbox.open_turn(sid, target=target, scene=scene, msgs=msgs)
        if ctx is not None and st is not None:
            # 作息的两个记账点挂在 ctx 上，发送与请求那两侧各自只叫一声：
            # on_sent = 真发出去一条（正式续期，本轮累计封顶），
            # on_request = 又要问一次模型（只保命，免得一轮跑到一半被判离线）
            st.begin_round()
            ctx["on_sent"] = st.renew
            ctx["on_request"] = st.keep_alive
        return ctx, blocked

    def _target_scene(self, sid: str, msgs: list[dict]) -> tuple[str, str]:
        """这一轮往哪儿发：本轮消息自带就用它，只有会话（回合外发言）就从库里反查。"""
        m = msgs[-1] if msgs else {}
        target, scene = self.outbox.target_for(sid)
        return m.get("target") or target, m.get("scene") or scene

    async def _agent_loop(self, sid: str, msgs: list[dict], ctx: dict,
                          schedule: dict | None = None) -> str:
        """组装上下文并交给 agent 循环：模型写正文、调工具，实际发送由运行时完成。"""
        if schedule is not None:
            # 日程到点没有触发者，权限主体是当初排下它的人（run 已先校验过等级）
            actor = await asyncio.to_thread(
                self.perms.resolve, schedule.get("owner"), schedule.get("owner_name"))
        else:
            # 权限主体 = 本轮触发者（批次最后一条），由服务端解析，不接受模型参数
            ctx_msg = msgs[-1] if msgs else {}
            actor = await asyncio.to_thread(
                self.perms.resolve, ctx_msg.get("sender"), ctx_msg.get("sender_name"))
            ctx["source_msg_id"] = ctx_msg.get("msg_id")
        ctx["actor"] = actor
        if actor["level"] <= 0:
            return ""
        assembled = await self.context.assemble(sid, msgs, overflow=self.archiver.overflow,
                                                schedule=schedule)
        if assembled.overflow_before_id is not None:
            # 全局窗口已满：把最旧一段交给后台分批写入记忆，不阻塞本轮回复
            self.archiver.schedule_global(assembled.overflow_before_id)
        # 记下这次真实请求的完整上下文（系统提示词 / 工具 / 日程与状态 / messages）供面板查看
        record = getattr(self.context, "record_request", None)
        if callable(record):
            schemas = getattr(self.executor, "schemas", None)
            try:
                tools = schemas() if callable(schemas) else []
            except Exception:  # noqa: BLE001 - 记快照失败不能拖垮本轮
                tools = []
            try:
                record(sid, assembled.messages, tools=tools, schedule=schedule,
                       base_len=assembled.base_len, tokens=assembled.tokens, life=assembled.life)
            except Exception:  # noqa: BLE001
                logger.debug("记录请求上下文快照失败", exc_info=True, extra={"session": label})
        override = globals().get("agent_loop")
        if override is not None:
            # 测试注入的循环仍按完整 agent_loop 签名接收 executor
            return await override(self.llm, self.executor, assembled.messages, ctx,
                                  base_len=assembled.base_len)
        # 默认走注入的 executor.run_turn：它是绑定方法，签名里不再重复传 executor
        return await self.executor.run_turn(self.llm, assembled.messages, ctx,
                                            base_len=assembled.base_len)