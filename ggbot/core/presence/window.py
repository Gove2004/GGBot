"""上线驱动：全局在线窗口 + 会话队列。

消息只入库；@ / 私聊 / 任务到点 / 每 60 分钟才开窗。窗口默认 1 分钟，
每完成一次会话回复 +1 分钟，最长 60 分钟；窗口内每 5-10 秒挑一个会话处理。
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from datetime import datetime

from ggbot.core.runtime_stats import runtime
from ggbot.core.storage import REPLY_SKIPPED
from ggbot.util.session import session_label

from ggbot.core.presence import day_script

logger = logging.getLogger("ggbot.presence")

ONLINE_LABEL = {
    "scheduled": "自然上线",
    "wake-on-at": "被@唤醒",
    "wake-on-name": "喊名唤醒",
    "wake-on-private": "私聊唤醒",
    "task": "任务唤醒",
}
_STOP = {"嗯", "嗯嗯", "哈哈", "哈哈哈", "好", "好的", "行", "可以", "收到", "哦", "噢"}


class WindowOrchestrator:
    """一个进程只有一个在线窗口；会话只排队，不再各自倒计时。"""

    def __init__(self, cfg, storage, perms, decision, *, max_states: int = 200):
        self.cfg = cfg
        self.storage = storage
        self.perms = perms
        self.decision = decision
        self._max_states = max_states
        self._state = "offline"
        self._reason = "initial"
        self._started = 0.0
        self._deadline = 0.0
        self._next_wake = time.monotonic() + self._wake_interval * 60
        self._next_action = 0.0
        self._last_served: dict[str, float] = {}
        self._priority: dict[str, str] = {}
        self._last_sid = ""
        # 当天预写日记只 ensure 一次：每拍（2 秒）都查一遍 list_day_plans + meta 是白跑，
        # 而且计划行万一缺失，那一拍会顺手写一次库。失败不记账，下一拍照样重试。
        self._day_ensured = ""

    # ---------- 配置 ----------

    @property
    def p(self) -> dict:
        return self.cfg.presence

    @property
    def r(self) -> dict:
        """兼容旧面板/热更新读取回复节奏。"""
        return self.cfg.reply

    @property
    def backlog_limit(self) -> int:
        n = int(self.cfg.backlog.get("max_scan_messages", 256))
        return n if n > 0 else 1_000_000  # 0 = 不限，交给 SQLite 一次扫完

    @property
    def online_limit(self) -> int:
        n = int(self.cfg.backlog.get("online_max_messages", 50))
        return n if n > 0 else self.backlog_limit

    @property
    def _wake_interval(self) -> float:
        return max(0.0, float(self.p.get("wake_interval_min", 60) or 0))

    @property
    def _window_sec(self) -> float:
        return max(5.0, float(self.p.get("online_window_min", 1) or 1) * 60)

    @property
    def _extend_sec(self) -> float:
        return max(0.0, float(self.p.get("online_extend_per_turn_min", 1) or 0) * 60)

    @property
    def _max_sec(self) -> float:
        return max(self._window_sec, float(self.p.get("online_max_min", 60) or 60) * 60)

    @property
    def window_online(self) -> bool:
        return self._state == "online"

    # ---------- 名字提及 ----------

    def _self_names(self) -> list[str]:
        raw = str(self.p.get("self_names", "童心然") or "")
        return [x for x in re.split(r"[,，、;\s]+", raw) if x]

    def _mentions_self(self, content: str | None) -> bool:
        text = (content or "").strip().lower()
        return bool(text) and any(n.lower() in text for n in self._self_names())

    # ---------- 窗口 ----------

    def _sleeping(self) -> bool:
        life = getattr(self.cfg, "life", {}) or {}
        if not life.get("enabled"):
            return False
        try:
            return day_script.is_sleeping(self.storage)
        except Exception:  # noqa: BLE001
            return False

    def _has_urgent(self) -> bool:
        try:
            rows = self.storage.backlog_sessions()
        except Exception:  # noqa: BLE001
            return False
        for r in rows:
            sid = str(r.get("session_id") or "")
            if int(r.get("at_count") or 0) > 0 or sid.startswith("c2c:"):
                return True
        return False

    async def open(self, reason: str, sid: str | None = None) -> bool:
        if sid:
            self._priority[sid] = "P0"
        if self._state == "online":
            return False
        now = time.monotonic()
        self._state = "online"
        self._reason = reason
        self._started = now
        self._deadline = now + self._window_sec
        self._next_action = now
        logger.info("%s 预计在线 %.0fs", ONLINE_LABEL.get(reason, "上线"),
                    self._window_sec, extra={"session": session_label(sid) if sid else ""})
        return True

    async def close(self, reason: str = "timeout") -> None:
        if self._state != "online":
            return
        self._state = "offline"
        self._reason = reason
        # 还有 @/私聊 没轮到：5 秒后再开，不要等下一个整点
        wait = 5.0 if self._has_urgent() else self._wake_interval * 60
        self._next_wake = time.monotonic() + wait
        logger.info("下线 预计离线 %.0fs", wait)

    def _extend(self) -> None:
        now = time.monotonic()
        self._deadline = min(max(self._deadline, now) + self._extend_sec,
                             self._started + self._max_sec)

    # ---------- 消息入口 ----------

    async def handle_message(self, inbound: dict) -> bool:
        sid = await asyncio.to_thread(
            self.storage.get_or_create_session, inbound["key"], inbound.get("scene", "group"))
        inbound["session_id"] = sid
        late_at = bool(inbound.get("already_stored"))
        if not late_at:
            runtime.inbound(sid)
        actor = await asyncio.to_thread(
            self.perms.resolve, inbound.get("sender"), inbound.get("sender_name"))
        if actor["level"] <= 0:
            return True
        if not late_at:
            await asyncio.to_thread(
                self.storage.add_message,
                sid, "user", inbound["sender"], inbound["content"],
                inbound.get("attachments"), inbound["msg_id"], inbound.get("msg_seq"),
                inbound.get("event_id"), inbound.get("is_at", False),
                inbound.get("passive_ok", False),
                sender_name=actor.get("name") or inbound.get("sender_name"),
                ts=inbound.get("ts"),
            )
        scene = str(inbound.get("scene") or "")
        at_wake = bool(inbound.get("is_at")) and self.p.get("wake_on_at_message", True)
        name_wake = self.p.get("wake_on_name", True) and self._mentions_self(inbound.get("content"))
        private_wake = (scene == "c2c" or sid.startswith("c2c:")) and self.p.get("wake_on_private", True)
        if late_at and self.window_online:
            if inbound.get("is_at"):
                self._priority[sid] = "P0"
            return True
        if at_wake or private_wake or name_wake:
            reason = ("wake-on-at" if at_wake else
                      "wake-on-private" if private_wake else "wake-on-name")
            await self.open(reason, sid)
        return True

    async def tick(self) -> None:
        now = time.monotonic()
        life = getattr(self.cfg, "life", {}) or {}
        day = day_script.today()
        if life.get("enabled") and day != self._day_ensured:
            try:
                await asyncio.to_thread(day_script.ensure_day, self.storage, day)
                self._day_ensured = day
            except Exception:  # noqa: BLE001
                logger.warning("生成今天的预写日记失败", exc_info=True)
        if self._state == "offline":
            if now < self._next_wake:
                return
            if self._sleeping():
                self._next_wake = now + self._wake_interval * 60
                return
            await self.open("scheduled")
            return
        if now >= self._deadline:
            await self.close("timeout")
            return
        if now < self._next_action:
            return
        await self._serve_one()

    async def _serve_one(self) -> None:
        rows = await asyncio.to_thread(self.storage.backlog_sessions)
        if not rows:
            self._next_action = time.monotonic() + 5
            return
        sid = self._pick(rows)
        # 0 = 不限：一次能读多少条交给上下文预算，不在这里硬切掉
        unread = int(self.p.get("max_unread_per_turn", 30) or 0)
        batch = await asyncio.to_thread(
            self.storage.get_backlog_messages, sid,
            unread if unread > 0 else self.backlog_limit)
        if not batch:
            self._next_action = time.monotonic() + 1
            return
        if self._gate(sid, batch):
            ids = [m["msg_id"] for m in batch if m.get("msg_id")]
            await asyncio.to_thread(self.storage.finish_backlog, ids, REPLY_SKIPPED)
            self._last_served[sid] = time.monotonic()
            self._next_action = time.monotonic() + 1
            return
        self._last_sid = sid
        self._last_served[sid] = time.monotonic()
        sent = await self.decision.process_batch(batch, None)
        if sent:
            self._extend()
        if not await asyncio.to_thread(self.storage.count_backlog, sid):
            self._priority.pop(sid, None)
        lo = float(self.p.get("session_turn_gap_min_sec", 5) or 5)
        hi = float(self.p.get("session_turn_gap_max_sec", 10) or 10)
        self._next_action = time.monotonic() + random.uniform(min(lo, hi), max(lo, hi))

    def _pick(self, rows: list[dict]) -> str:
        recent_cut = time.time() - 24 * 3600

        def rank(r: dict) -> tuple:
            sid = str(r.get("session_id") or "")
            p0 = self._priority.get(sid) == "P0" or int(r.get("at_count") or 0) > 0 \
                or sid.startswith("c2c:")
            if p0:
                pri = 0
            else:
                try:
                    ts = datetime.fromisoformat(str(r.get("last_ts") or "")).timestamp()
                except ValueError:
                    ts = 0
                pri = 1 if ts >= recent_cut else 2
            return pri, self._last_served.get(sid, 0.0), int(r.get("first_id") or 0)

        return str(sorted(rows, key=rank)[0].get("session_id") or "")

    def _gate(self, sid: str, batch: list[dict]) -> bool:
        """True = 这轮不调模型，直接跳过。"""
        if not self.p.get("reply_gate_enabled", True):
            return False
        if sid.startswith("c2c:") or any(m.get("is_at") for m in batch):
            return False
        texts = [str(m.get("content") or "").strip() for m in batch]
        if not any(texts):
            return True
        if all(t in _STOP for t in texts if t):
            return True
        stale = max(0.0, float(self.p.get("stale_min", 120) or 0) * 60)
        if stale:
            try:
                newest = max(datetime.fromisoformat(str(m.get("ts") or "")).timestamp()
                             for m in batch)
                if time.time() - newest > stale:
                    return True
            except ValueError:
                pass
        return False

    # ---------- 兼容旧调用 ----------

    def window(self, sid: str) -> list[dict]:
        return []

    async def cancel_window(self, sid: str) -> None:
        return None

    async def forget_session(self, sid: str) -> None:
        self._priority.pop(sid, None)
        self._last_served.pop(sid, None)

    async def stop(self) -> None:
        self._priority.clear()

    async def go_online_with_backlog(self, st=None) -> None:
        await self.open("scheduled")

    def read_backlog(self, sid: str, exclude_msg_id: str | None = None) -> int:
        ids = self.storage.list_backlog_ids(sid, exclude_msg_id)
        return self.storage.mark_backlog_read(ids)

    async def run_schedule(self, sid: str, schedule: dict) -> str:
        await self.open("schedule", sid)
        state = await self.decision.run_schedule(sid, schedule, None)
        if state == "sent":
            self._extend()
        return state

    # ---------- 面板 ----------

    def panel_rows(self) -> list[dict]:
        now = time.monotonic()
        rows = self.storage.list_sessions(60)
        backlog = {r["session_id"]: r for r in self.storage.backlog_sessions()}
        out = []
        for r in rows:
            sid = str(r.get("id") or "")
            b = backlog.get(sid) or {}
            out.append({
                "sid": sid,
                "label": session_label(sid),
                "state": self._state,
                "reason": self._reason,
                "next_event": "离线倒计时" if self.window_online else "上线倒计时",
                "remaining_sec": round(max(0.0, (self._deadline if self.window_online
                                                 else self._next_wake) - now), 1),
                "idle_sec": 0,
                "debounce_count": int(b.get("pending") or 0),
            })
        out.sort(key=lambda s: (s["state"] != "online", -s["debounce_count"], s["sid"]))
        return out
