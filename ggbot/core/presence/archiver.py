"""历史自动归档：全局窗口装满时，把窗口最旧的一段分批提炼成长期记忆。

v4.0 起历史是一条跨会话合并的时间线：一次事件最多消化 archive_overflow_messages 条，
每批 archive_batch_messages 条；一批一次提炼、一次写入记忆、推一次全局游标。
游标之后的那段尾巴逐字节不动，所以缓存前缀只在消化这一次整体失效，等新消息再攒满才消化下一轮。
归档跑在后台任务里，不阻塞本轮回复；全局同时只跑一个。
面板「整理进记忆」走 `archive_all_global`：同一条提炼/写入路径，但不受 overflow 限制，
一次把游标之后的全部历史消化完（消息本身保留，面板仍看得到）。
"""

from __future__ import annotations

import asyncio
import logging

from ggbot.core.config import retention_policy
from ggbot.core.presence.context import fmt_archive
from ggbot.util.session import session_label

logger = logging.getLogger("ggbot.presence")


class HistoryArchiver:
    def __init__(self, cfg, storage, llm, memory=None):
        self.cfg = cfg
        self.storage = storage
        self.llm = llm
        self.memory = memory
        self._tasks: dict[str, asyncio.Task] = {}

    # ---------- 配置现读 ----------

    @property
    def batch(self) -> int:
        """一批归档多少条历史：每批一次提炼、一次写入记忆。"""
        return max(0, min(256, int(self.cfg.context.get("archive_batch_messages", 64))))

    @property
    def overflow(self) -> int:
        """窗口满时一次从窗口最旧的一端消化多少条（按 batch 分批）。
        上限卡在一个批次之外，保证消化后窗口里至少还剩一批历史。"""
        n = max(0, min(4096, int(self.cfg.context.get("archive_overflow_messages", 512))))
        return min(n, max(0, self.history_limit - self.batch))

    @property
    def history_limit(self) -> int:
        return int(self.cfg.context.get("max_history_messages", 1024))

    @property
    def enabled(self) -> bool:
        return (
            bool(self.cfg.context.get("archive_enabled", True))
            and self.memory is not None
            and self.batch > 0
            and self.overflow > 0
        )

    # ---------- 全局时间线归档 ----------

    GLOBAL_KEY = "__global__"

    def schedule_global(self, before_id: int) -> None:
        """全局窗口满时调度一次后台消化；全局已有任务在跑就这轮跳过。"""
        if not self.enabled:
            return
        running = self._tasks.get(self.GLOBAL_KEY)
        if running is not None and not running.done():
            return
        cursor = self.storage.get_global_cursor()
        batch = self.storage.get_archive_batch_global(cursor, before_id, self.batch)
        if not batch:
            return
        task = asyncio.create_task(self._drain_global(before_id))
        self._tasks[self.GLOBAL_KEY] = task

        def _done(t: asyncio.Task) -> None:
            if self._tasks.get(self.GLOBAL_KEY) is t:
                self._tasks.pop(self.GLOBAL_KEY, None)

        task.add_done_callback(_done)

    async def _drain_global(self, before_id: int) -> None:
        left = self.overflow
        while left > 0:
            cursor = self.storage.get_global_cursor()
            batch = self.storage.get_archive_batch_global(
                cursor, before_id, min(self.batch, left))
            if not batch:
                return
            left -= len(batch)
            if await self._to_memory_global(batch) is None:
                return

    @staticmethod
    def _segments(batch: list[dict]) -> list[list[dict]]:
        """按连续会话切段：一段只有一个来源会话，event 的作用域才不会随批次边界漂移。"""
        out: list[list[dict]] = []
        for m in batch:
            if out and out[-1][0].get("session_id") == m.get("session_id"):
                out[-1].append(m)
            else:
                out.append([m])
        return out

    async def _to_memory_global(self, batch: list[dict]) -> dict | None:
        """把一批全局最旧历史提炼进记忆，推进全局游标。

        批次里可能夹着多个会话：按连续会话切段，每段用自己的来源会话提炼与写入。
        于是 event 的作用域是确定的（有来源会话 → 只在该会话可见，无会话 → global），
        不再因为一次恰好跨群就整批变成全局事件。
        """
        tally = {"messages": len(batch), "written": 0, "updated": 0, "retired": 0}
        for seg in self._segments(batch):
            transcript = fmt_archive(seg)
            if not transcript:
                continue
            source_session = seg[0].get("session_id")
            try:
                facts = await asyncio.to_thread(
                    self.llm.extract_memories, transcript,
                    session=session_label(source_session) if source_session else "全局")
            except Exception as e:  # noqa: BLE001
                logger.warning("全局历史归档提炼失败 n=%d: %s", len(seg), e)
                return None
            if not facts:
                continue
            for f in facts:
                f["source_session"] = source_session
                if not f.get("session_id"):
                    f["session_id"] = source_session
            try:
                out = await asyncio.to_thread(self.memory.commit, facts, source_session)
            except Exception as e:  # noqa: BLE001
                logger.warning("全局历史归档写入记忆失败: %s", e)
                return None
            for key in ("written", "updated", "retired"):
                tally[key] += out[key]
        self.storage.set_global_cursor(batch[-1]["id"])
        logger.info("全局历史归档 %d 条消息 → 记忆 新增 %d · 改写 %d · 作废 %d",
                    len(batch), tally["written"], tally["updated"], tally["retired"])
        self._trim_retention()
        return tally

    def _trim_retention(self) -> None:
        """归档推进游标后按保留策略清一次旧消息（默认关闭，失败不影响归档）。"""
        try:
            removed = self.storage.trim_messages(**retention_policy(self.cfg))
        except Exception as e:  # noqa: BLE001
            logger.warning("消息保留策略清理失败: %s", e)
            return
        if removed:
            logger.info("消息保留策略清理 %d 条（已归档、非待处理）", removed)

    async def archive_all_global(self) -> dict:
        """面板「整理进记忆」：把全局游标之后的全部历史分批提炼进记忆。

        与满窗归档同一条提炼/写入路径，只是不受 overflow 上限约束——一直消化到没有
        未归档的消息为止。消息本身保留（面板仍看得到时间线），推进的只有全局游标；
        某一批失败就停在那里，已落地的批次照算，游标停在失败处。
        """
        out = {"ok": True, "error": "", "batches": 0, "messages": 0,
               "written": 0, "updated": 0, "retired": 0,
               "cursor": self.storage.get_global_cursor()}
        if self.memory is None or self.llm is None:
            return {**out, "ok": False, "error": "记忆或模型未就绪"}
        running = self._tasks.get(self.GLOBAL_KEY)
        if running is not None and not running.done():
            return {**out, "ok": False, "error": "全局归档正在运行，稍后再试"}
        # 占住全局归档位：整库归档期间，满窗那条后台路径不该同时推同一个游标
        task = asyncio.current_task()
        self._tasks[self.GLOBAL_KEY] = task
        try:
            size = self.batch or 64
            before = self.storage.last_message_id_global() + 1
            while True:
                cursor = self.storage.get_global_cursor()
                batch = self.storage.get_archive_batch_global(cursor, before, size)
                if not batch:
                    break
                res = await self._to_memory_global(batch)
                if res is None:
                    out["ok"] = False
                    out["error"] = "提炼或写入失败，剩下的历史未动"
                    break
                out["batches"] += 1
                for key in ("messages", "written", "updated", "retired"):
                    out[key] += res[key]
        finally:
            out["cursor"] = self.storage.get_global_cursor()
            if self._tasks.get(self.GLOBAL_KEY) is task:
                self._tasks.pop(self.GLOBAL_KEY, None)
        return out

    async def cancel_all(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._tasks.clear()
