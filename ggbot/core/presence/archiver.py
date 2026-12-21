"""历史自动归档：全局窗口装满时，把窗口最旧的一段分批提炼成长期记忆。

v4.0 起历史是一条跨会话合并的时间线：一次事件最多消化 archive_overflow_messages 条，
每批 archive_batch_messages 条；一批一次提炼、一次写入记忆、推一次全局游标。
游标之后的那段尾巴逐字节不动，所以缓存前缀只在消化这一次整体失效，等新消息再攒满才消化下一轮。
归档跑在后台任务里，不阻塞本轮回复；全局同时只跑一个。批与批之间按 archive_interval_sec
限速（默认 60s，与记忆写入队列同节奏），免得启动追平积压时提炼调用连发把辅助模型打到 429。
面板「并入记忆」走 `archive_all_global`：同一条提炼/写入路径，但不受 overflow 限制，
一次把游标之后的全部历史消化完（消息本身保留，面板仍看得到）。
"""

from __future__ import annotations

import asyncio
import logging
import time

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
        self._last_error = ""
        self._archive_progress = {
            "running": False, "ok": True, "error": "", "batches": 0, "messages": 0,
            "queued": 0, "cursor": 0, "started_at": 0.0, "finished_at": 0.0,
        }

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

    @property
    def pace_sec(self) -> int:
        """归档批间隔（秒）：提炼要调辅助模型，启动追平积压时若一批批紧贴连发，
        会把免费档模型打到 429。批与批之间歇这么久，与记忆写入队列同节奏
        （生产默认 60s，由配置填充；代码兜底 0 = 不限速，供测试与手工 cfg）。"""
        return max(0, min(3600, int(self.cfg.context.get("archive_interval_sec", 0))))

    async def _pace(self) -> None:
        """批间限速：提炼是辅助模型调用，不能比记忆队列写得还快。"""
        if self.pace_sec > 0:
            await asyncio.sleep(self.pace_sec)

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
            await self._pace()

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
        tally = {"messages": len(batch), "queued": 0}
        self._last_error = ""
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
                self._last_error = f"提炼失败：{e}"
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
                self._last_error = f"写入记忆失败：{e}"
                logger.warning("全局历史归档写入记忆失败: %s", e)
                return None
            tally["queued"] += out.get("queued", 0)
        self.storage.set_global_cursor(batch[-1]["id"])
        logger.info("全局历史归档 %d 条消息 → 记忆队列 入队 %d 条（由后台每分钟处理）",
                    len(batch), tally["queued"])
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

    def _blank_progress(self) -> dict:
        return {"ok": True, "error": "", "batches": 0, "messages": 0,
                "queued": 0, "cursor": self.storage.get_global_cursor(),
                "started_at": time.time(), "finished_at": 0.0}

    async def _archive_loop(self, out: dict, progress: dict | None = None) -> dict:
        """把游标后的全部历史分批消化；out 用同一份 dict 原地更新，
        前端轮询与同步接口看到的是同一套计数。"""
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
                out["error"] = self._last_error or "提炼或写入失败，剩下的历史未动"
                break
            out["batches"] += 1
            for key in ("messages", "queued"):
                out[key] += res[key]
            if progress is not None:
                progress.update(out)
            await self._pace()
        return out

    async def archive_all_global(self) -> dict:
        """同步版全局归档（接口/CLI 用）：把全局游标之后的全部历史分批提炼进记忆。"""
        out = {"running": False, **self._blank_progress()}
        if self.memory is None or self.llm is None:
            return {**out, "ok": False, "error": "记忆或模型未就绪"}
        running = self._tasks.get(self.GLOBAL_KEY)
        if running is not None and not running.done():
            return {**out, "ok": False, "error": "全局归档正在运行，稍后再试"}
        task = asyncio.current_task()
        self._tasks[self.GLOBAL_KEY] = task
        try:
            return await self._archive_loop(out)
        finally:
            out["cursor"] = self.storage.get_global_cursor()
            out["finished_at"] = time.time()
            if self._tasks.get(self.GLOBAL_KEY) is task:
                self._tasks.pop(self.GLOBAL_KEY, None)

    def start_archive_all_global(self) -> dict:
        """面板「并入记忆」：后台起一个全局归档任务并立即返回，由状态接口轮询进度。

        同一时间只允许一个全局归档；已有一个在跑时直接把当前进度返回，让页面接着看。
        """
        if self.memory is None or self.llm is None:
            return {**self._archive_progress, "ok": False, "error": "记忆或模型未就绪"}
        running = self._tasks.get(self.GLOBAL_KEY)
        if running is not None and not running.done():
            if self._archive_progress.get("running"):
                return {**self._archive_progress, "ok": True, "already_running": True}
            return {**self._archive_progress, "ok": False,
                    "error": "全局归档正在运行，稍后再试"}
        progress = {"running": True, **self._blank_progress()}
        self._archive_progress = progress
        task = asyncio.create_task(self._archive_job(progress))
        self._tasks[self.GLOBAL_KEY] = task

        def _done(t: asyncio.Task) -> None:
            if self._tasks.get(self.GLOBAL_KEY) is t:
                self._tasks.pop(self.GLOBAL_KEY, None)

        task.add_done_callback(_done)
        return {**progress}

    async def _archive_job(self, progress: dict) -> None:
        try:
            await self._archive_loop(progress, progress)
        except asyncio.CancelledError:
            progress["ok"] = False
            progress["error"] = "归档已取消"
            raise
        except Exception as e:  # noqa: BLE001 - 后台任务不能悄悄死掉
            progress["ok"] = False
            progress["error"] = f"归档异常：{e}"
            logger.exception("全局历史归档后台任务异常: %s", e)
        finally:
            progress["cursor"] = self.storage.get_global_cursor()
            progress["running"] = False
            progress["finished_at"] = time.time()

    def archive_status(self) -> dict:
        st = dict(self._archive_progress)
        task = self._tasks.get(self.GLOBAL_KEY)
        if st.get("running") and (task is None or task.done()):
            st["running"] = False
        st["cursor"] = self.storage.get_global_cursor()
        return st

    async def cancel_all(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._tasks.clear()
