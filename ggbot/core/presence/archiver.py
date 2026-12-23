"""历史自动归档：每个会话各自一条时间线，窗口装满时把该会话最旧的一段分批提炼成长期记忆。

历史按会话独立（`sessions.archived_upto` 是该会话的归档游标）：一次事件最多消化
archive_overflow_messages 条，每批 archive_batch_messages 条；一批一次提炼、一次写入记忆、
推一次该会话游标。游标之后的那段尾巴逐字节不动，所以缓存前缀只在消化这一次整体失效，
等新消息再攒满才消化下一轮。归档跑在后台任务里，不阻塞本轮回复；同一会话同时只跑一个。
批与批之间按 archive_interval_sec 限速（默认 60s，与记忆写入队列同节奏），免得启动追平
积压时提炼调用连发把辅助模型打到 429。
`archive_all_global`（接口/CLI 触发）：遍历各会话，同一条提炼/写入路径，但不受 overflow
限制，一次把每个会话游标之后的全部历史消化完（消息本身保留，会话页仍看得到）。
`start_archive_session`（面板会话详情「归入记忆」）：同一个按会话路径，只消化给定会话游标
之后的全部历史，后台跑、按会话记进度；与全局归档 / 该会话的自动归档互斥。
提炼返回非法 JSON 视为失败（游标不推进、下轮重试），只有合法空数组才按「没有值得记的事」推进。
长期记忆也按会话隔离：各会话提炼的事实带上来源会话，只在该会话里检索得到。
"""

from __future__ import annotations

import asyncio
import logging
import time

from ggbot.core.presence.context import fmt_archive
from ggbot.util.session import SYSTEM_SESSION_ID, session_label

logger = logging.getLogger("ggbot.presence")


class HistoryArchiver:
    def __init__(self, cfg, storage, llm, memory=None):
        self.cfg = cfg
        self.storage = storage
        self.llm = llm
        self.memory = memory
        self._tasks: dict[str, asyncio.Task] = {}
        self._last_error = ""
        self._empty_streak = 0
        self._archive_progress = {
            "running": False, "ok": True, "error": "", "batches": 0, "messages": 0,
            "queued": 0, "cursor": 0, "started_at": 0.0, "finished_at": 0.0,
        }
        self._single_progress: dict[str, dict] = {}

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

    # ---------- 按会话归档 ----------

    ALL_KEY = "__all__"   # 面板「并入记忆」遍历各会话的总任务键

    def _running(self, key: str) -> bool:
        t = self._tasks.get(key)
        return t is not None and not t.done()

    def _busy(self, sid: str | None = None) -> bool:
        """sid 给了看该会话或总任务是否在跑；不给看有没有任何归档任务在跑。"""
        if sid is not None:
            return self._running(sid) or self._running(self.ALL_KEY)
        return any(not t.done() for t in self._tasks.values())

    def _spawn(self, key: str, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks[key] = task

        def _done(t: asyncio.Task) -> None:
            if self._tasks.get(key) is t:
                self._tasks.pop(key, None)

        task.add_done_callback(_done)

    def schedule_session(self, sid: str, before_id: int) -> None:
        """某会话窗口满时调度一次后台消化；该会话或总任务已在跑就这轮跳过。"""
        if not self.enabled or not sid or self._busy(sid):
            return
        cursor = self.storage.get_archive_cursor(sid)
        batch = self.storage.get_archive_batch(sid, cursor, before_id, self.batch)
        if not batch:
            return
        self._spawn(sid, self._drain_session(sid, before_id))

    async def _drain_session(self, sid: str, before_id: int) -> None:
        out = self._blank_progress()
        await self._archive_session(sid, before_id, self.overflow, out)

    async def _archive_session(self, sid: str, before_id: int,
                               limit: int | None, out: dict) -> bool:
        """把一个会话游标之后的历史分批消化：limit 给了最多消化这么多条（自动归档），
        None 表示一直消化到该会话最新一条（面板并入记忆）。失败停在当前批、游标不推进。"""
        size = self.batch or 64
        left = limit
        while True:
            if left is not None and left <= 0:
                return True
            cursor = await asyncio.to_thread(self.storage.get_archive_cursor, sid)
            n = size if left is None else min(size, left)
            batch = await asyncio.to_thread(
                self.storage.get_archive_batch, sid, cursor, before_id, n)
            if not batch:
                return True
            if left is not None:
                left -= len(batch)
            res = await self._to_memory_session(sid, batch)
            if res is None:
                out["ok"] = False
                out["error"] = self._last_error or "提炼或写入失败，剩下的历史未动"
                self._empty_streak = 0
                return False
            out["batches"] += 1
            out["messages"] += res["messages"]
            out["queued"] += res["queued"]
            await self._pace()

    async def _to_memory_session(self, sid: str, batch: list[dict]) -> dict | None:
        """把一批会话历史提炼进记忆，推进该会话游标。

        单会话批次来源确定：提炼与写入都锚在这个会话，event 的作用域只在该会话可见，
        profile 与 event 都按来源会话隔离，只在该会话里检索得到。
        """
        tally = {"messages": len(batch), "queued": 0}
        self._last_error = ""
        transcript = fmt_archive(batch)
        if transcript:
            try:
                facts = await asyncio.to_thread(
                    self.llm.extract_memories, transcript, session=session_label(sid))
            except Exception as e:  # noqa: BLE001
                self._last_error = f"提炼失败：{e}"
                logger.warning("会话历史归档提炼失败 %s n=%d: %s", session_label(sid), len(batch), e)
                return None
            if facts:
                self._empty_streak = 0
                for f in facts:
                    f["source_session"] = sid
                    if not f.get("session_id"):
                        f["session_id"] = sid
                try:
                    out = await asyncio.to_thread(self.memory.commit, facts, sid)
                except Exception as e:  # noqa: BLE001
                    self._last_error = f"写入记忆失败：{e}"
                    logger.warning("会话历史归档写入记忆失败 %s: %s", session_label(sid), e)
                    return None
                tally["queued"] += out.get("queued", 0)
            else:
                # 合法空数组按「这批没有值得记的事实」推进游标，但连续多批为空要留痕
                self._empty_streak += 1
                if self._empty_streak >= 3:
                    logger.warning("会话历史归档连续 %d 批提炼为空 %s（模型可能没按格式返回）",
                                   self._empty_streak, session_label(sid))
        await asyncio.to_thread(self.storage.set_archive_cursor, sid, batch[-1]["id"])
        logger.info("会话历史归档 %s %d 条消息 → 记忆队列 入队 %d 条（由后台每分钟处理）",
                    session_label(sid), len(batch), tally["queued"])
        return tally

    # ---------- 面板「并入记忆」：遍历各会话 ----------

    def _blank_progress(self) -> dict:
        return {"ok": True, "error": "", "batches": 0, "messages": 0,
                "queued": 0, "cursor": 0, "started_at": time.time(), "finished_at": 0.0}

    async def _archive_all_loop(self, out: dict, progress: dict | None = None) -> dict:
        """遍历各真实会话，把每个会话游标之后的全部历史分批消化；out 原地更新，
        前端轮询与同步接口看到的是同一套计数。某会话某批失败就停在那里。"""
        for s in await asyncio.to_thread(self.storage.list_sessions, 1000):
            sid = str(s.get("id") or "")
            if not sid or sid == SYSTEM_SESSION_ID:
                continue
            before = await asyncio.to_thread(self.storage.last_message_id, sid) + 1
            ok = await self._archive_session(sid, before, None, out)
            out["cursor"] = out["messages"]
            if progress is not None:
                progress.update(out)
            if not ok:
                break
        return out

    async def archive_all_global(self) -> dict:
        """同步版并入记忆（接口/CLI 用）：遍历各会话，把游标之后的全部历史分批提炼进记忆。"""
        out = {"running": False, **self._blank_progress()}
        if self.memory is None or self.llm is None:
            return {**out, "ok": False, "error": "记忆或模型未就绪"}
        if self._busy():
            return {**out, "ok": False, "error": "归档正在运行，稍后再试"}
        task = asyncio.current_task()
        self._tasks[self.ALL_KEY] = task
        try:
            return await self._archive_all_loop(out)
        finally:
            out["cursor"] = out["messages"]
            out["finished_at"] = time.time()
            if self._tasks.get(self.ALL_KEY) is task:
                self._tasks.pop(self.ALL_KEY, None)

    def start_archive_all_global(self) -> dict:
        """面板「并入记忆」：后台起一个遍历各会话的归档任务并立即返回，由状态接口轮询进度。

        同一时间只允许一个归档；已有任务在跑时直接把当前进度返回，让页面接着看。
        """
        if self.memory is None or self.llm is None:
            return {**self._archive_progress, "ok": False, "error": "记忆或模型未就绪"}
        if self._busy():
            if self._archive_progress.get("running"):
                return {**self._archive_progress, "ok": True, "already_running": True}
            return {**self._archive_progress, "ok": False, "error": "归档正在运行，稍后再试"}
        progress = {"running": True, **self._blank_progress()}
        self._archive_progress = progress
        self._spawn(self.ALL_KEY, self._archive_job(progress))
        return {**progress}

    async def _archive_job(self, progress: dict) -> None:
        try:
            await self._archive_all_loop(progress, progress)
        except asyncio.CancelledError:
            progress["ok"] = False
            progress["error"] = "归档已取消"
            raise
        except Exception as e:  # noqa: BLE001 - 后台任务不能悄悄死掉
            progress["ok"] = False
            progress["error"] = f"归档异常：{e}"
            logger.exception("会话历史归档后台任务异常: %s", e)
        finally:
            progress["cursor"] = progress["messages"]
            progress["running"] = False
            progress["finished_at"] = time.time()

    def archive_status(self) -> dict:
        st = dict(self._archive_progress)
        if st.get("running") and not self._running(self.ALL_KEY):
            st["running"] = False
        return st

    # ---------- 面板会话详情「归入记忆」：只消化给定会话 ----------

    def start_archive_session(self, sid: str) -> dict:
        """后台起一个只消化该会话历史的后台任务并立即返回，由状态接口轮询进度。

        走与全局归档同一条按会话消化路径（不受 overflow 限制，一直消化到最新一条）；
        该会话的自动归档或全局归档在跑时拒绝（不并跑），自己已在跑就返回当前进度。
        """
        blank = {"running": False, "sid": sid, **self._blank_progress()}
        if self.memory is None or self.llm is None:
            return {**blank, "ok": False, "error": "记忆或模型未就绪"}
        if not sid:
            return {**blank, "ok": False, "error": "缺少会话 id"}
        if self._busy(sid):
            cur = self._single_progress.get(sid)
            if cur and cur.get("running"):
                return {**cur, "ok": True, "already_running": True}
            return {**blank, "ok": False, "error": "归档正在运行，稍后再试"}
        progress = {"running": True, "sid": sid, **self._blank_progress()}
        self._single_progress[sid] = progress
        self._spawn(sid, self._archive_session_job(sid, progress))
        return {**progress}

    async def _archive_session_job(self, sid: str, progress: dict) -> None:
        try:
            before = await asyncio.to_thread(self.storage.last_message_id, sid) + 1
            await self._archive_session(sid, before, None, progress)
        except asyncio.CancelledError:
            progress["ok"] = False
            progress["error"] = "归档已取消"
            raise
        except Exception as e:  # noqa: BLE001 - 后台任务不能悄悄死掉
            progress["ok"] = False
            progress["error"] = f"归档异常：{e}"
            logger.exception("会话归入记忆后台任务异常: %s", e)
        finally:
            progress["cursor"] = progress["messages"]
            progress["running"] = False
            progress["finished_at"] = time.time()

    def session_archive_status(self, sid: str) -> dict:
        """会话详情「归入记忆」的进度读数；没点过时给空读数（自动归档在跑也算 running）。"""
        cur = self._single_progress.get(sid)
        if cur is None:
            st = {"running": self._busy(sid), "sid": sid, **self._blank_progress()}
            st["started_at"] = 0.0
            return st
        st = dict(cur)
        if st.get("running") and not self._running(sid):
            st["running"] = False
        return st

    async def cancel_all(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._tasks.clear()