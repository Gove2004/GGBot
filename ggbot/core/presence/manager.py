"""Presence 管理器：把四段职责接成一条链，并对外给出面板看得懂的那份状态。

装配关系（各段只依赖自己那一份知识，单独可测）：
    网关 ──handle_message──▶ InboundOrchestrator（入站分流 + 在线窗口聚合）
                                  │  ── 用 ──▶ SessionState（作息：什么时候上线、在线多久）
                                  ▼
                              TurnDecider（说不说、怎么说、说完记什么账）
                                  │  ── 拼上下文 ──▶ ContextBuilder
                                  │  ── 满窗归档 ──▶ HistoryArchiver
                                  ▼
                                  Outbox（被动锚点 / 主动频控 / 发送回执）

这里只留生命周期与聚合展示：2 秒一次的 tick 翻作息，start/stop 收线程，
status() 是 Web 面板要的那份快照（每秒一次的 GET /api/shell）。
"""

from __future__ import annotations

import asyncio
import logging
import time

from ggbot.core.auth import Permissions
from ggbot.core.outbox import Outbox

from ggbot.core.presence.archiver import HistoryArchiver
from ggbot.core.presence.context import ContextBuilder
from ggbot.core.presence.decision import TurnDecider
from ggbot.core.presence.inbound import InboundOrchestrator
from ggbot.core.presence.window import WindowOrchestrator

TICK_SEC = 2.0
"""作息扫描间隔：上下线倒计时最粗的粒度，也让面板改完配置很快生效。"""
MAX_TICK_BACKOFF_SEC = 30.0
"""连续失败时的最大退避：存储短暂不可用时别把日志刷爆，也别永远不重试。"""

logger = logging.getLogger("ggbot.presence")


class PresenceManager:
    """在线/离线调度 + 消息处理主循环。"""

    def __init__(self, cfg, storage, llm, executor, bot, memory=None):
        self.cfg = cfg
        self.storage = storage
        self.llm = llm
        self.executor = executor
        self.bot = bot
        self.memory = memory

        self.perms = Permissions(cfg, storage)
        self.outbox: Outbox = executor.outbox
        self.context = ContextBuilder(cfg, storage, llm)
        self.archiver = HistoryArchiver(cfg, storage, llm, memory)
        self.decision = TurnDecider(storage, llm, self.perms, self.context,
                                    self.archiver, executor, self.outbox)
        mode = str((cfg.presence or {}).get("mode") or "legacy").lower()
        if mode == "window":
            self.inbound = WindowOrchestrator(cfg, storage, self.perms, self.decision)
        else:
            self.inbound = InboundOrchestrator(cfg, storage, self.perms, self.decision)

        self._loop_task: asyncio.Task | None = None
        # 面板每秒都会读一次 status，待回数每次全表 COUNT 没必要：缓存 2 秒，
        # 用户看到的只是最多 2 秒前的数，换来的是每秒少一次查询
        self._waiting_cache = (0.0, 0)

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        self._loop_task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._loop_task:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except (asyncio.CancelledError, Exception):
                pass
            self._loop_task = None
        await self.inbound.stop()
        await self.archiver.cancel_all()

    async def _loop(self) -> None:
        """作息主循环：任何一次 tick 失败都不能让后台任务退出。

        存储偶发 sqlite3.OperationalError / 锁超时只影响这一拍，记日志后继续；
        连续失败按 2s→4s→8s… 退避，最多 30s，恢复后立刻回到正常节奏。
        """
        failures = 0
        while True:
            try:
                await self.inbound.tick()
                failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - 后台循环必须自愈
                failures += 1
                logger.exception("作息扫描失败（连续 %d 次）: %s", failures, e)
            delay = TICK_SEC if not failures else min(
                MAX_TICK_BACKOFF_SEC, TICK_SEC * (2 ** min(failures - 1, 4)))
            await asyncio.sleep(delay)

    # ---------- 对外入口 ----------

    async def handle_message(self, inbound: dict) -> bool:
        """处理一条入站消息。返回 True 表示消息已被机器人消费。"""
        return await self.inbound.handle_message(inbound)

    async def run_schedule(self, sid: str, schedule: dict) -> str:
        """日程到点：跑一个完整回合，返回 sent / silence / recorded / blocked / error / denied。"""
        return await self.inbound.run_schedule(sid, schedule)

    async def forget_session(self, sid: str) -> None:
        """丢弃会话运行态（清空上下文/重置后调用），不影响其他会话。"""
        await self.inbound.forget_session(sid)

    # ---------- 面板状态 ----------

    def _waiting_count(self) -> int:
        """待回数（2 秒缓存）：面板每秒轮询，不代表要每秒查一次库。"""
        now = time.monotonic()
        stamp, count = self._waiting_cache
        if now - stamp >= 2.0:
            count = self.storage.count_backlog()
            self._waiting_cache = (now, count)
        return count

    def status(self) -> dict:
        """聚合各会话作息与现读配置，供 Web 面板展示。"""
        rows = self.inbound.panel_rows()
        window_online = bool(getattr(self.inbound, "window_online", False))
        online = 1 if window_online else sum(1 for s in rows if s["state"] == "online")
        # 顶层聚合字段：优先第一个在线会话的倒计时，否则第一个会话
        head = next((s for s in rows if s["state"] == "online"), rows[0] if rows else None)
        p = self.cfg.presence
        r = self.cfg.reply
        mode = str(p.get("mode") or "legacy").lower()
        if mode == "window":
            # 窗口模式的窗口长度/唤醒间隔是分钟键；旧版的秒键留在配置里只给 legacy 用，
            # 别让 online_duration_sec=60 把面板的「本轮在线窗口」画成 1 分钟。
            online_base = float(p.get("online_window_min", 1) or 1) * 60
            offline_base = float(p.get("wake_interval_min", 60) or 60) * 60
        else:
            online_base = p.get("online_duration_sec", 60)
            offline_base = p.get("offline_interval_sec", 600)
        return {
            "state": "online" if online else "offline",  # 任一在线即 online
            "online_sessions": online,
            "sessions": rows,
            "next_event": head["next_event"] if head else "—",
            "remaining_sec": head["remaining_sec"] if head else 0,
            "debounce_count": sum(s["debounce_count"] for s in rows),
            "waiting_count": self._waiting_count(),
            "online_duration_sec": online_base,
            "offline_interval_sec": offline_base,
            "mode": p.get("mode", "legacy"),
            "renew_on_reply": p.get("renew_on_reply"),
            "renew_per_reply_sec": p.get("renew_per_reply_sec", 30),
            "renew_max_sec": p.get("renew_max_sec", 600),
            "debounce_sec": r.get("debounce_sec"),
            "backlog_max_scan": self.inbound.backlog_limit,
            "online_backlog_max": self.inbound.online_limit,
            "history_limit": self.context.history_limit,
            "archive_batch": self.archiver.batch,
            "archive_overflow": self.archiver.overflow,
            "archive_enabled": self.archiver.enabled,
            "default_level": self.perms.default_level,
            "token_budget": self.context.budget_tokens,
        }
