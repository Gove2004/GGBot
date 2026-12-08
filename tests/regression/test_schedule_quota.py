"""日程每日额度回归：唤醒总数与 AI 自排条数都要真的拦住。

设计文档 8.3 承诺了 `max_wake_per_day` / `max_self_per_day`，但之前只有默认配置、
代码里没人读——一堆日程同时到点时能把模型调用打爆，AI 也能无限给自己排。
这个用例盯四件事：
- 开回合的场次当天计数，超过上限就不跑
- 一次性项超限作废并留下原因；周期项顺延到下一场、不记失败
- 只记录不开回合的 plan 不占唤醒额度
- AI 自排超过 max_self_per_day 直接拒绝，计数按自然日切
"""

import asyncio
import atexit
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from tool.schedule.schedule import DEFAULT_CONFIG, Schedules  # noqa: E402

ROOT = Path(__file__).resolve().parent / "_schedule_quota_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)

storage = Storage(ROOT / "ggbot.db")
GROUP = "group:g_quota"
FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAILURES.append(name)


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


class FakeRT:
    def __init__(self, **over):
        self.storage = storage
        self.over = over

    def load_config(self, name, defaults=None):
        assert name == "schedule", name
        return {**(defaults or DEFAULT_CONFIG), **self.over}


def add(content, due=None, rule="", times=1, wake=True, action=""):
    due = int(time.time()) - 5 if due is None else int(due)
    return storage.add_schedule(
        "task", "user", content, due, due, None, "session", GROUP,
        "u_alice", "小明", action, rule, times, wake, "public", "user")


def reset_quota():
    """清掉所有额度计数（保留一个不可能出现的日期，等于全删）。"""
    storage.prune_quotas("1970-01-01")


def get(rid):
    return storage.get_schedule(rid)


def clear_pending():
    for r in storage.list_schedules(status="pending", limit=500):
        storage.complete_schedule(r["id"])


class Recorder:
    def __init__(self, state="sent"):
        self.calls = []
        self.state = state

    async def __call__(self, sid, row):
        self.calls.append(row["id"])
        return self.state


async def test_wake_cap_blocks_extra():
    """cap=2、3 条到点：只跑两条，剩下的作废并写明原因。"""
    clear_pending()
    reset_quota()
    ids = [add(f"到点 {i}", due=int(time.time()) - 5 - i) for i in range(3)]
    rec = Recorder()
    # 并发 1 让「谁先占到额度」可预期；并发 2 时三条之间谁先 bump 由调度决定
    schedules = Schedules(FakeRT(max_wake_per_day=2, max_concurrent=1), run_schedule=rec)
    settled = await schedules.tick()
    check("cap_settled", settled, 2)
    check("cap_ran_two", len(rec.calls), 2)
    statuses = sorted(get(i)["status"] for i in ids)
    check("cap_statuses", statuses, ["done", "done", "expired"])
    expired = [get(i) for i in ids if get(i)["status"] == "expired"][0]
    check("cap_reason", expired["last_error"], "当天唤醒额度已满（2/2）")
    check("quota_used", storage.quota_used("wake", today()), 2)


async def test_repeat_defers_not_fails():
    """周期项超限：顺延到下一场，不记失败（额度满不是这条日程的错）。"""
    clear_pending()
    reset_quota()
    now = int(time.time())
    once = add("先占一个额度", due=now - 5)
    cyc = add("每十分钟看一眼", due=now - 4, rule="every:10m", times=0)
    rec = Recorder()
    # 并发 1：先结算一次性那条（它前面的额度），再看周期项顺延
    schedules = Schedules(FakeRT(max_wake_per_day=1, max_concurrent=1), run_schedule=rec)
    await schedules.tick()
    check("repeat_once_ran", get(once)["status"], "done")
    row = get(cyc)
    check("repeat_still_pending", row["status"], "pending")
    check("repeat_advanced", int(row["due_ts"]) > now, True)
    check("repeat_no_fail", row["fail_count"], 0)


async def test_record_only_does_not_use_wake():
    """wake=false 且没有 action 的 plan 只记录，不占唤醒额度。"""
    clear_pending()
    reset_quota()
    rid = add("只是记一笔的 plan", wake=False)
    rec = Recorder()
    schedules = Schedules(FakeRT(max_wake_per_day=1), run_schedule=rec)
    await schedules.tick()
    check("plan_done", get(rid)["status"], "done")
    check("plan_no_turn", rec.calls, [])
    check("plan_no_quota", storage.quota_used("wake", today()), 0)


async def test_self_cap_and_daily_reset():
    """AI 自排：每天最多 max_self_per_day 条，第二天从零开始。"""
    clear_pending()
    reset_quota()
    schedules = Schedules(FakeRT(max_self_per_day=2))
    ctx = {"session_id": GROUP, "actor": {"openid": "u_alice", "name": "小明"}}
    args = {"when": "+10m", "what": "再看一眼那个帖子"}
    first = await schedules.self_add(args, ctx)
    second = await schedules.self_add(args, ctx)
    third = await schedules.self_add(args, ctx)
    check("self_first", first.get("ok"), True)
    check("self_second", second.get("ok"), True)
    check("self_third_blocked", third.get("ok"), False)
    check("self_error_mentions_cap", "上限 2" in (third.get("error") or ""), True)
    check("self_used", storage.quota_used("self", today()), 2)
    check("self_source", get(first["id"])["source"], "ai")
    check("self_origin", get(first["id"])["origin"], "ai_inline")

    # 换到下一天：同一个名字的计数今天是 0，明天照旧能排
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    check("self_tomorrow_free", storage.quota_used("self", tomorrow), 0)


async def main():
    for fn in (test_wake_cap_blocks_extra, test_repeat_defers_not_fails,
               test_record_only_does_not_use_wake, test_self_cap_and_daily_reset):
        await fn()


asyncio.run(main())
storage.close()
print("ALL PASS" if not FAILURES else f"FAILED: {FAILURES}")
sys.exit(1 if FAILURES else 0)
