"""日程工具与巡检：plan / task 统一落到 schedules 表，到点先记录、再按 wake 决定是否开回合。

- `schedule_add` 记一条到点要做的事或安排，默认 kind=task、wake=true；
- `schedule_list` / `schedule_del` 看和删；
- 巡检用事务领取（claim_due + lease），多进程也只跑一场；
- 到点先往系统会话写一条 `时间|系统#0000|日程状态|…` / `日程任务`，msg_id 幂等，
  重启或重复 tick 不会重复记录；
- `wake=false` 且没有 action 的 plan 只记录，不开模型回合。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta

from ggbot.core.presence import day_script
from ggbot.core.storage_dao.schedules import schedule_msg_id
from ggbot.core.storage_meta import READ_READ, REPLY_NONE
from ggbot.util.logging_setup import clip
from ggbot.util.session import SYSTEM_SESSION_ID, session_label
from tool.base import Tool
from tool.schedule._rule import (REPEAT_HELP, WHEN_HELP, advance, fmt_due, parse_rule,
                                 parse_when, rule_label, rule_seconds, span_text)

logger = logging.getLogger("ggbot.tools.schedule")

DATA_KEY = "schedule"

DEFAULT_CONFIG = {
    "enabled": True,
    "scan_interval_sec": 15,
    "miss_grace_sec": 300,
    "lease_sec": 120,
    "max_pending": 20,
    "max_days": 30,
    "max_content_chars": 500,
    "min_interval_sec": 300,
    "max_failures": 5,
    "max_concurrent": 2,
    "max_runtime_sec": 900,
    "max_repeat_times": 100,
    "max_self_per_day": 5,
    "max_wake_per_day": 50,
    "keep_history_days": 30,
    "max_rows": 1000,
    "sweep_interval_sec": 21600,
}

_REPEAT_MAX_SCAN = 5000
_TICK_LIMIT = 20
"""一次巡检最多结算这么多场：跑完一批接着领下一批，但不把整库积压一口气吞掉。"""

_QUOTA_WAKE = "wake"
"""每天开模型回合的总数（`max_wake_per_day`）。"""
_QUOTA_SELF = "self"
"""每天 AI 自己临时排的条数（`max_self_per_day`）。"""

_FAIL_REASONS = {
    "error": "模型请求或工具报错（详情见日志）",
    "denied": "创建者权限已降为禁止",
}


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    """额度计数按自然日切：跨零点自然从零开始。"""
    return datetime.now().strftime("%Y-%m-%d")


class Schedules:
    """schedules 表的操作面：工具增删查，后台巡检触发与清理。"""

    def __init__(self, rt, run_schedule=None):
        self.rt = rt
        self.run_schedule = run_schedule
        self._sweep_at = 0.0
        self._migrate_legacy_config()

    def _migrate_legacy_config(self) -> None:
        """把旧 `tool/task/config.json` 一次性搬成 `tool/schedule/config.json`。

        旧目录随代码一起删除，配置是 gitignored 的、不会跟着仓库走；
        线上服务器升级后第一次构造 Schedules 时读走旧值，然后删掉旧文件。
        """
        path_of = getattr(self.rt, "config_path", None)
        saver = getattr(self.rt, "save_config", None)
        if path_of is None or saver is None:
            return
        try:
            new = path_of(DATA_KEY)
            old = path_of("task")
            if new.exists() or not old.exists():
                return
            data = json.loads(old.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            saver(DATA_KEY, data)
        try:
            old.unlink()
        except OSError:
            pass

    @property
    def config(self) -> dict:
        return self.rt.load_config(DATA_KEY, DEFAULT_CONFIG)

    # ---------- 增删查（工具侧） ----------

    async def add(self, args: dict, ctx: dict) -> dict:
        return await self._create(args, ctx, source="user", origin="user", quota=None)

    async def self_add(self, args: dict, ctx: dict) -> dict:
        """AI 给自己排一条稍后要处理的事：同样写 schedules 表，但记 source=ai。

        和数据里 user 排的区分开，既好认「这是我自己想起的事」，也用来卡每天的自排条数。
        """
        return await self._create(args, ctx, source="ai", origin="ai_inline",
                                  quota=_QUOTA_SELF)

    async def _create(self, args: dict, ctx: dict, *, source: str, origin: str,
                      quota: str | None) -> dict:
        cfg = self.config
        sid = str(ctx.get("session_id") or "").strip()
        if not sid:
            return {"ok": False, "error": "缺少会话标识，无法排日程"}
        what = str(args.get("what") or args.get("action") or "").strip()
        if not what:
            return {"ok": False, "error": "what 不能为空：到点要去做的那件事"}
        char_cap = max(10, int(cfg.get("max_content_chars", 500) or 500))
        if len(what) > char_cap:
            return {"ok": False,
                    "error": f"内容太长（最多 {char_cap} 字），说清查什么、跟什么比、什么时候汇报就够"}
        ts, err = parse_when(args.get("when"))
        if err:
            return {"ok": False, "error": err}
        now = int(time.time())
        if ts <= now:
            return {"ok": False, "error": "这个时间已经过去了，重新给一个将来的时间"}
        max_days = max(1, int(cfg.get("max_days", 30) or 30))
        if ts > now + max_days * 86400:
            return {"ok": False, "error": f"最远只能约 {max_days} 天内的第一次触发"}
        rule, err = parse_rule(args.get("repeat"), ts)
        if err:
            return {"ok": False, "error": err}
        gap = rule_seconds(rule)
        floor = max(60, int(cfg.get("min_interval_sec", 300) or 300))
        if gap and gap < floor:
            return {"ok": False,
                    "error": f"间隔太短：每场都要跑一次模型，最快 {span_text(floor)}一次"}

        times = 1
        if rule:
            raw_times = args.get("times")
            try:
                times = 0 if raw_times in (None, "") else int(raw_times)
            except (TypeError, ValueError):
                return {"ok": False, "error": "times 得是个整数（排几场），0 表示一直排到被取消"}
            if times < 0:
                return {"ok": False, "error": "times 不能是负数；不想限次数就填 0"}
            cap = max(1, int(cfg.get("max_repeat_times", 100) or 100))
            if times > cap:
                return {"ok": False, "error": f"一次最多排 {cap} 场；想长期就用 times=0 并记得取消"}

        actor = ctx.get("actor") or {}
        owner = str(actor.get("openid") or "")
        pending = await asyncio.to_thread(
            self.rt.storage.count_schedules, sid, "pending", "task")
        max_pending = max(1, int(cfg.get("max_pending", 20) or 20))
        if pending >= max_pending:
            return {"ok": False, "error": f"这个会话已挂着 {pending} 条日程，先用 schedule_del 取消一些"}

        # 自排额度：先占一个当天名额，占不到就别写了（每天最多 max_self_per_day 条）
        if quota:
            cap = max(0, int(cfg.get("max_self_per_day", 0) or 0))
            ok, used = await asyncio.to_thread(
                self.rt.storage.bump_quota, quota, _today(), cap)
            if not ok:
                return {"ok": False,
                        "error": f"今天已经自排 {used} 条（上限 {cap}），明天再来，"
                                 "或者把这次的事直接记进记忆里"}
        wake = args.get("wake")
        wake = True if wake is None else bool(wake)
        rid = await asyncio.to_thread(
            self.rt.storage.add_schedule,
            "task", source, what[:80], ts, ts, None, "session", sid,
            owner, actor.get("name") or "", what, rule, times, wake, "public", origin,
        )
        out = {
            "ok": True,
            "id": rid,
            "due": fmt_due(ts),
            "in": span_text(ts - now) + "后",
            "what": what,
            "repeat": rule_label(rule),
            "times": times,
        }
        if rule:
            plan = f"排 {times} 场" if times > 0 else "一直排到被取消"
            out["note"] = (f"已排上 #{rid}（{rule_label(rule)}，{plan}）：到点按这条指令跑一轮，"
                           "该查该比都会真去做，跑完自己决定要不要汇报")
        else:
            out["note"] = f"已排上 #{rid}，到点按这条指令跑一轮（该查该比都会真去做）"
        return out

    async def list_rows(self, args: dict, ctx: dict, *, kind: str | None = "task") -> dict:
        sid = str(ctx.get("session_id") or "").strip()
        status = str(args.get("status") or "").strip().lower()
        status = None if status in ("all", "全部", "历史") else "pending"
        limit = max(1, min(50, int(args.get("limit", 20) or 20)))
        rows = await asyncio.to_thread(
            self.rt.storage.list_schedules, sid or None, status, kind, None, None, None, limit)
        now = int(time.time())
        items = []
        for r in rows:
            gap = int(r["due_ts"]) - now
            times = int(r.get("times") or 0)
            fired = int(r.get("fired_count") or 0)
            rule = r.get("repeat") or ""
            item = {
                "id": r["id"],
                "due": fmt_due(r["due_ts"]),
                "when": f"{span_text(abs(gap))}{'后' if gap >= 0 else '前'}",
                "what": r.get("content") or r.get("action") or "",
                "action": r.get("action") or "",
                "by": r.get("owner_name") or "",
                "status": r["status"],
                "kind": r.get("kind"),
                "source": r.get("source"),
                "origin": r.get("origin") or "",
                "repeat": rule_label(rule),
                "runs": f"{fired}/{times}" if rule and times > 0 else (str(fired) if rule else ""),
            }
            fails = int(r.get("fail_count") or 0)
            if fails:
                item["fails"] = fails
                item["last_error"] = r.get("last_error") or ""
            items.append(item)
        return {"ok": True, "total": len(items), "items": items,
                "note": "编号用来 schedule_del（周期项一取消就是整条停下）；只列本会话"}

    async def cancel(self, args: dict, ctx: dict) -> dict:
        ref = str(args.get("id") or "").strip()
        sid = str(ctx.get("session_id") or "").strip()
        if not ref:
            return {"ok": False, "error": "id 不能为空（schedule_list 里的编号，或一句只对上唯一一条的关键词）"}
        rows = await asyncio.to_thread(
            self.rt.storage.list_schedules, sid or None, "pending", "task", None, None, None, 50)
        target = None
        if ref.isdigit():
            target = next((r for r in rows if int(r["id"]) == int(ref)), None)
            if target is None:
                one = await asyncio.to_thread(self.rt.storage.get_schedule, int(ref))
                gone = f"（当前状态 {one['status']}）" if one else ""
                return {"ok": False, "error": f"#{ref} 不是本会话待触发的日程{gone}"}
        else:
            hits = [r for r in rows
                    if ref in str(r.get("content") or "") or ref in str(r.get("action") or "")]
            if not hits:
                return {"ok": False, "error": f"正文里没有「{ref}」的待触发日程，先 schedule_list 看编号"}
            if len(hits) > 1:
                ids = "、".join(f"#{r['id']}（{clip(r.get('content') or '', 20)}）" for r in hits[:5])
                return {"ok": False, "error": f"「{ref}」对上 {len(hits)} 条，说清编号：{ids}"}
            target = hits[0]
        actor = ctx.get("actor") or {}
        oid = str(actor.get("openid") or "")
        if oid != target.get("owner") and int(actor.get("level") or 0) < 5:
            return {"ok": False, "error": "只能取消自己设的那条"}
        await asyncio.to_thread(self.rt.storage.cancel_schedule, target["id"], _now_text())
        what = target.get("content") or target.get("action") or ""
        out = {"ok": True, "cancelled": target["id"], "due": fmt_due(target["due_ts"]),
               "what": what, "note": "已取消，到点不会再跑"}
        if target.get("repeat"):
            out["repeat"] = rule_label(target["repeat"])
            out["note"] = (f"已取消整条{rule_label(target['repeat'])}任务（#{target['id']}），"
                           f"已跑过 {int(target.get('fired_count') or 0)} 场，后面不再跑")
        return out

    # ---------- 触发（巡检循环） ----------

    @staticmethod
    def _catch_up(due_ts: int, rule: str, now: int) -> tuple[int, int, bool]:
        nxt = int(due_ts)
        skipped = 0
        while nxt <= now and skipped < _REPEAT_MAX_SCAN:
            pushed = advance(nxt, rule)
            if not pushed:
                return nxt, skipped, False
            nxt, skipped = pushed, skipped + 1
        return nxt, skipped, nxt > now

    @staticmethod
    def render_record(row: dict) -> tuple[str, str]:
        """一条日程的角色名与正文：plan 用 `8点-10点, 事件`，task 直接用 content。"""
        kind = str(row.get("kind") or "task")
        content = " ".join(str(row.get("content") or row.get("action") or "").split())
        if kind != "plan":
            return "日程任务", content
        start = datetime.fromtimestamp(int(row["start_ts"])).strftime("%H:%M")
        if row.get("end_ts"):
            end = datetime.fromtimestamp(int(row["end_ts"])).strftime("%H:%M")
            end = "24:00" if end == "00:00" else end
        else:
            end = "24:00"
        line = day_script.entry_text({"start": start, "end": end, "event": content})
        return "日程状态", line.split("|", 3)[-1]

    def _record(self, row: dict) -> None:
        """到点先落系统会话记录；同一行同一 due_ts 只记一次。"""
        key = schedule_msg_id(row)
        if self.rt.storage.message_exists(key):
            return
        label, body = self.render_record(row)
        sid = self.rt.storage.get_or_create_session(SYSTEM_SESSION_ID, "system")
        ts = datetime.fromtimestamp(int(row["due_ts"])).strftime("%Y-%m-%d %H:%M:%S")
        self.rt.storage.add_message(
            sid, "user", "", body, msg_id=key, sender_name=label, ts=ts,
            read_state=READ_READ, reply_state=REPLY_NONE)

    async def tick(self) -> int:
        """领取到点日程：先写记录，再按 wake/action 决定是否开回合；返回真正结算的场数。

        每轮只领「并发槽」那么多条：一次领 20 条再排队，排在后面的行会先被租约回收、
        被同一个进程重复领取（同一条日程发两遍）。一批跑完还有到点的就接着领下一批，
        单次 tick 最多结算 _TICK_LIMIT 场，不把整库积压一口气吞掉。
        """
        if self.run_schedule is None:
            return 0
        cfg = self.config
        grace = max(0, int(cfg.get("miss_grace_sec", 300) or 0))
        timeout = max(30, int(cfg.get("max_runtime_sec", 900) or 900))
        concurrency = max(1, int(cfg.get("max_concurrent", 2) or 2))
        # 租约必须盖住一整场允许的最长执行时间：短于它，跑到一半就会被下一拍判成过期。
        lease = max(30, int(cfg.get("lease_sec", 120) or 120), timeout + 60)
        slots = asyncio.Semaphore(concurrency)
        settled = 0
        handled: set[int] = set()
        while settled < _TICK_LIMIT:
            now = int(time.time())
            await asyncio.to_thread(self.rt.storage.release_stale_leases, now)
            rows = await asyncio.to_thread(
                self.rt.storage.claim_due, now, concurrency, lease, sorted(handled))
            # 同一拍里失败/被频控放回 pending 的行不再重领：那是下一拍的事
            if not rows:
                break
            handled.update(int(r["id"]) for r in rows)
            results = await asyncio.gather(
                *(self._process(row, slots, grace, timeout) for row in rows))
            settled += sum(1 for r in results if r)
        return settled

    async def _process(self, row: dict, slots: asyncio.Semaphore, grace: int,
                       timeout: int) -> bool:
        async with slots:
            token = row.get("lease_token")
            # 排到队尾的行可能已经过了租约、被回收后重新领取；旧 token 再跑一遍就是重复发言。
            current = await asyncio.to_thread(self.rt.storage.get_schedule, row["id"])
            if (not current or current.get("status") != "running"
                    or current.get("lease_token") != token):
                logger.warning("日程 #%d 的租约已失效，本次不跑（避免重复执行）", row["id"],
                               extra={"session": session_label(row.get("session_id"))})
                return False
            now = int(time.time())
            late = now - int(row["due_ts"])
            extra = {"session": session_label(row.get("session_id"))}
            rule = row.get("repeat") or ""
            if late > grace:
                if rule:
                    nxt, skipped, ok = self._catch_up(int(row["due_ts"]), rule, now)
                    if not ok:
                        await asyncio.to_thread(
                            self.rt.storage.fail_schedule, row["id"],
                            "重复规则算不出下一场", 1, lease_token=token)
                        logger.warning("日程 #%d 的重复规则算不出下一场，已停: %s",
                                       row["id"], clip(row.get("content") or "", 40), extra=extra)
                        return False
                    await asyncio.to_thread(
                        self.rt.storage.skip_schedule, row["id"], nxt, token)
                    logger.warning("日程跳过 %d 场未跑（错过 %ds，宽限 %ds）#%d: %s",
                                   skipped, late, grace, row["id"],
                                   clip(row.get("content") or "", 40), extra=extra)
                    return False
                await asyncio.to_thread(
                    self.rt.storage.finish_schedule, row["id"], "expired", None, token)
                logger.warning("日程过期未跑（错过 %ds，宽限 %ds）#%d: %s",
                               late, grace, row["id"],
                               clip(row.get("content") or "", 40), extra=extra)
                return False
            try:
                await asyncio.to_thread(self._record, row)
            except Exception as e:  # noqa: BLE001 - 记录失败不挡住后面的唤醒
                logger.warning("日程 #%d 记录失败: %s", row["id"], clip(str(e), 80), extra=extra)
            wake = bool(int(row.get("wake") or 0))
            opens_turn = wake or bool(str(row.get("action") or "").strip())
            if not opens_turn:
                nxt, _ = await self._settle(row)
                logger.info("日程到点只记录 #%d（%s）", row["id"],
                            clip(row.get("content") or "", 40), extra=extra)
                return True
            # 每天开回合的总数上限：一堆日程同时到点时，别把模型调用打爆。
            # 超了这场就不跑：一次性的作废，周期的顺延到下一场（当天剩下的会一路推到明天）。
            cap = max(0, int(self.config.get("max_wake_per_day", 0) or 0))
            ok, used = await asyncio.to_thread(
                self.rt.storage.bump_quota, _QUOTA_WAKE, _today(), cap)
            if not ok:
                await self._spill(row, token, rule, now,
                                  f"当天唤醒额度已满（{used}/{cap}）", extra)
                return False
            try:
                state = await asyncio.wait_for(
                    self.run_schedule(row.get("session_id") or "", row), timeout=timeout)
            except asyncio.TimeoutError:
                logger.warning("日程 #%d 超过 %ds 未跑完，中止: %s",
                               row["id"], timeout, clip(row.get("content") or "", 40), extra=extra)
                await self._fail(row, f"单场超过 {timeout}s 未完成，已中止", extra)
                return False
            if state == "blocked":
                await asyncio.to_thread(self.rt.storage.release_schedule, row["id"], token)
                return False
            if state in _FAIL_REASONS:
                await self._fail(row, _FAIL_REASONS[state], extra)
                return False
            nxt, done_times = await self._settle(row)
            said = "已汇报" if state == "sent" else "没什么可说"
            if nxt:
                logger.info("日程到期跑完 #%d 第 %d 场（%s，下一场 %s，%s）",
                            row["id"], int(row.get("fired_count") or 0) + 1,
                            rule_label(rule), fmt_due(nxt), said, extra=extra)
            else:
                tail = "，已排满" if done_times else ""
                logger.info("日程到期跑完 #%d（%s%s）", row["id"], said, tail, extra=extra)
            return True

    async def _fail(self, row: dict, reason: str, extra: dict) -> None:
        cap = max(1, int(self.config.get("max_failures", 5) or 5))
        res = await asyncio.to_thread(
            self.rt.storage.fail_schedule, row["id"], reason, cap,
            None, row.get("lease_token"))
        if res["terminal"]:
            logger.warning("日程 #%d 连着失败 %d 次，已停（%s）: %s", row["id"], res["count"],
                           reason, clip(row.get("content") or "", 40), extra=extra)
        else:
            logger.warning("日程 #%d 失败 %d/%d 次（%s），下一轮再试", row["id"], res["count"],
                           cap, reason, extra=extra)

    async def _spill(self, row: dict, token: str | None, rule: str, now: int,
                     reason: str, extra: dict) -> None:
        """这一场没跑（额度满了）：一次性的作废并留下原因，周期的推到下一场。

        周期项不记失败：额度满不是这条日程的错，记失败会提前把它耗成 failed。
        """
        if rule:
            nxt, _skipped, ok = self._catch_up(int(row["due_ts"]), rule, now)
            if ok:
                await asyncio.to_thread(
                    self.rt.storage.skip_schedule, row["id"], nxt, token)
            else:
                await asyncio.to_thread(
                    self.rt.storage.finish_schedule, row["id"], "failed", None, token, reason)
            logger.warning("日程 #%d 顺延（%s）: %s", row["id"], reason,
                           clip(row.get("content") or "", 40), extra=extra)
            return
        await asyncio.to_thread(
            self.rt.storage.finish_schedule, row["id"], "expired", None, token, reason)
        logger.warning("日程 #%d 作废（%s）: %s", row["id"], reason,
                       clip(row.get("content") or "", 40), extra=extra)

    async def _settle(self, row: dict) -> tuple[int, bool]:
        """一场跑完：周期项推进到下一场，一次性/排满的置 done。"""
        token = row.get("lease_token")
        rule = row.get("repeat") or ""
        if not rule:
            await asyncio.to_thread(
                self.rt.storage.complete_schedule, row["id"], _now_text(), token)
            return 0, False
        nxt = advance(int(row["due_ts"]), rule)
        times = int(row.get("times") or 0)
        done_times = times > 0 and int(row.get("fired_count") or 0) + 1 >= times
        if not nxt or done_times:
            await asyncio.to_thread(
                self.rt.storage.complete_schedule, row["id"], _now_text(), token)
            return 0, done_times
        await asyncio.to_thread(
            self.rt.storage.reschedule_schedule, row["id"], nxt, _now_text(), token)
        return nxt, False

    # ---------- 清理（历史退场） ----------

    def sweep(self) -> dict:
        cfg = self.config
        keep_days = max(1, int(cfg.get("keep_history_days", 30) or 30))
        max_rows = max(1, int(cfg.get("max_rows", 1000) or 1000))
        cutoff = (datetime.now() - timedelta(days=keep_days)).strftime("%Y-%m-%d %H:%M:%S")
        aged = self.rt.storage.delete_schedule_history_before(cutoff)
        total = self.rt.storage.count_schedules(status=None)
        over = max(0, total - max_rows)
        culled = self.rt.storage.delete_oldest_schedule_history(over) if over else 0
        left = total - culled
        quotas = self.rt.storage.prune_quotas(_today())
        logger.info("日程清理 保留 %d 天 · 到期删 %d · 超限删 %d（共 %d 条，清掉旧额度 %d 个）",
                    keep_days, aged, culled, left, quotas)
        return {"aged": aged, "over": culled, "total": left, "keep_days": keep_days}

    async def run(self) -> None:
        self._sweep_at = time.monotonic()
        while True:
            await asyncio.sleep(max(2.0, float(self.config.get("scan_interval_sec", 15) or 15)))
            try:
                await self.tick()
            except Exception as e:  # noqa: BLE001 - 巡检不能因一次失败就停
                logger.warning("日程巡检失败: %s", clip(str(e), 80))
            interval = max(60, int(self.config.get("sweep_interval_sec", 21600) or 21600))
            if time.monotonic() - self._sweep_at >= interval:
                self._sweep_at = time.monotonic()
                try:
                    await asyncio.to_thread(self.sweep)
                except Exception as e:  # noqa: BLE001
                    logger.warning("日程历史清理失败: %s", clip(str(e), 80))


class _ScheduleTool(Tool):
    data_name = DATA_KEY
    default_config = DEFAULT_CONFIG

    def __init__(self, rt, schedules: Schedules):
        super().__init__(rt)
        self.schedules = schedules


class ScheduleAdd(_ScheduleTool):
    name = "schedule_add"
    min_level = 4
    description = "记一条到点要做的事或安排。"
    parameters = {
        "type": "object",
        "properties": {
            "when": {"type": "string", "description": WHEN_HELP},
            "what": {"type": "string", "description": "记录正文，例如：提醒交稿"},
            "action": {"type": "string", "description": "可选：到点具体要做什么；不填就按正文记录"},
            "repeat": {"type": "string", "description": REPEAT_HELP},
            "times": {"type": "integer", "description": "可选（只有填了 repeat 才生效）：排几场，0=一直排到被取消"},
            "wake": {"type": "boolean", "description": "可选：到点是否开一个模型回合，默认开"},
        },
        "required": ["when", "what"],
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        return await self.schedules.add(args, ctx)


class ScheduleSelf(_ScheduleTool):
    name = "schedule_self"
    min_level = 4
    config_owner = False
    toggleable = False
    description = "给自己排一条稍后再做的事：到点跑一轮，复查后再决定说不说。不替你排提醒。"
    parameters = {
        "type": "object",
        "properties": {
            "when": {"type": "string", "description": WHEN_HELP},
            "what": {"type": "string", "description": "稍后要做的正文，例如：再去看那篇帖子的进展"},
            "repeat": {"type": "string", "description": REPEAT_HELP},
            "times": {"type": "integer", "description": "可选（只有填了 repeat 才生效）：排几场，0=一直排到被取消"},
        },
        "required": ["when", "what"],
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        return await self.schedules.self_add(args, ctx)


class ScheduleList(_ScheduleTool):
    name = "schedule_list"
    min_level = 4
    config_owner = False
    toggleable = False
    description = "看还没到点的日程。"
    parameters = {
        "type": "object",
        "properties": {
            "status": {"type": "string", "description": "可选：all 连已结束/已取消/已过期/失败的历史一起看，默认只看待触发的"},
            "limit": {"type": "integer", "description": "返回条数，默认 20，最多 50"},
        },
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        return await self.schedules.list_rows(args, ctx, kind=None)


class ScheduleDel(_ScheduleTool):
    name = "schedule_del"
    min_level = 4
    config_owner = False
    toggleable = False
    description = "删掉一条日程。"
    parameters = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "日程编号，或一句只对上唯一一条的关键词"},
        },
        "required": ["id"],
    }

    async def run(self, args: dict, ctx: dict) -> dict:
        return await self.schedules.cancel(args, ctx)


def get_tools(rt):
    schedules = Schedules(rt)
    return [ScheduleAdd(rt, schedules), ScheduleSelf(rt, schedules),
            ScheduleList(rt, schedules), ScheduleDel(rt, schedules)]
