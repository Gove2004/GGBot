"""日程租约回归：一条日程只能被跑一次。

线上真实故障的形状：巡检一次领 20 条、并发只跑 2 条、租约 120 秒，而单场允许跑 900 秒。
排在后面的行还没开始租约就过期，被回收后又被同一个进程重新领取，于是同一条日程发两遍。
这个用例盯四件事：
- 到点积压按并发槽分批跑完，每条只跑一次
- 租约至少盖住 max_runtime_sec（跑到一半不会过期）
- 租约回收记一次失败，但跑成一场就清零（不长期挂着「失败」）
- 拿着旧 lease_token 的执行直接放弃，不重复发言
"""

import asyncio
import atexit
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from tool.schedule.schedule import DEFAULT_CONFIG, Schedules  # noqa: E402

ROOT = Path(__file__).resolve().parent / "_schedule_lease_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)

storage = Storage(ROOT / "ggbot.db")
GROUP = "group:g_lease"
FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAILURES.append(name)


class FakeRT:
    def __init__(self, **over):
        self.storage = storage
        self.over = over

    def load_config(self, name, defaults=None):
        assert name == "schedule", name
        return {**(defaults or DEFAULT_CONFIG), **self.over}


def add(content, due=None, sid=GROUP, rule="", times=1):
    due = int(time.time()) - 5 if due is None else int(due)
    return storage.add_schedule(
        "task", "user", content, due, due, None, "session", sid,
        "u_alice", "小明", content, rule, times, True, "public", "user")


def get(rid):
    return storage.get_schedule(rid)


def clear_pending():
    """结算掉前面用例遗留的到点行：claim_due 是全局的，残留会抢走「最旧一条」。"""
    for r in storage.list_schedules(status="pending", limit=500):
        storage.complete_schedule(r["id"])


class Recorder:
    """记下每次真的跑了哪条；delay 用来模拟慢回合。"""

    def __init__(self, state="sent", delay=0.0):
        self.calls = []
        self.state = state
        self.delay = delay
        self.lease_seen = []

    async def __call__(self, sid, row):
        self.calls.append(row["id"])
        self.lease_seen.append(int(row.get("lease_until") or 0))
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.state


async def test_backlog_runs_each_once():
    """5 条同时到点、并发 2：一批批跑完，不多跑也不少跑。"""
    ids = [add(f"积压 {i}", due=int(time.time()) - 5 - i) for i in range(5)]
    rec = Recorder()
    schedules = Schedules(FakeRT(max_concurrent=2), run_schedule=rec)
    settled = await schedules.tick()
    check("backlog_settled", settled, 5)
    check("backlog_each_once", sorted(rec.calls), sorted(ids))
    check("backlog_all_done", [get(i)["status"] for i in ids], ["done"] * 5)
    check("backlog_no_fail_count", [get(i)["fail_count"] for i in ids], [0] * 5)


async def test_lease_covers_runtime():
    """租约不能短于单场上限，否则跑到一半就被判过期。"""
    rid = add("慢任务", due=int(time.time()) - 5)
    rec = Recorder()
    schedules = Schedules(FakeRT(max_runtime_sec=900, lease_sec=120), run_schedule=rec)
    await schedules.tick()
    lease_left = rec.lease_seen[0] - int(time.time())
    check("lease_covers_timeout", lease_left >= 900, True)
    check("lease_row_done", get(rid)["status"], "done")


async def test_release_counts_failure_until_success():
    """租约回收记一次失败（说明这一场没在租约内跑完）；跑成一场后计数清零。"""
    clear_pending()
    rid = add("被别人领走又过期", due=int(time.time()) - 5)
    rows = storage.claim_due(int(time.time()), 1, 60)
    check("claimed_running", get(rid)["status"], "running")
    released = storage.release_stale_leases(int(time.time()) + 61)
    row = get(rid)
    check("released_one", released, 1)
    check("released_pending", (row["status"], row["fail_count"], row["last_error"]),
          ("pending", 1, "租约过期"))
    check("claimed_row_is_ours", rows[0]["id"], rid)

    # 下一拍真跑成：fail_count / last_error 一起清零，不会长期显示失败
    rec = Recorder()
    schedules = Schedules(FakeRT(), run_schedule=rec)
    check("recovered_settled", await schedules.tick(), 1)
    row = get(rid)
    check("recovered_clean", (row["status"], row["fail_count"], row["last_error"]),
          ("done", 0, None))


async def test_stale_token_does_not_run():
    """被回收后重新领取的行，旧执行再拿到槽位也不能跑第二遍。"""
    clear_pending()
    rid = add("只该跑一次", due=int(time.time()) - 5)
    old = storage.claim_due(int(time.time()), 1, 60)[0]
    storage.release_stale_leases(int(time.time()) + 61)
    new = storage.claim_due(int(time.time()) + 61, 1, 60)[0]
    check("new_token_differs", new["lease_token"] != old["lease_token"], True)

    rec = Recorder()
    schedules = Schedules(FakeRT(), run_schedule=rec)
    ran_old = await schedules._process(old, asyncio.Semaphore(1), 300, 900)
    check("stale_token_skipped", (ran_old, rec.calls), (False, []))

    ran_new = await schedules._process(new, asyncio.Semaphore(1), 300, 900)
    check("current_token_runs", (ran_new, rec.calls), (True, [rid]))
    check("stale_row_done", get(rid)["status"], "done")


async def test_blocked_not_retried_in_same_tick():
    """频控拦住的行放回 pending，但同一拍不再领第二次（留给下一拍）。"""
    clear_pending()
    ids = [add(f"被拦 {i}", due=int(time.time()) - 5 - i) for i in range(3)]
    rec = Recorder(state="blocked")
    schedules = Schedules(FakeRT(max_concurrent=2), run_schedule=rec)
    settled = await schedules.tick()
    check("blocked_settled", settled, 0)
    check("blocked_each_once", sorted(rec.calls), sorted(ids))
    check("blocked_still_pending", [get(i)["status"] for i in ids], ["pending"] * 3)


async def main():
    for fn in (test_backlog_runs_each_once, test_lease_covers_runtime,
               test_release_counts_failure_until_success, test_stale_token_does_not_run,
               test_blocked_not_retried_in_same_tick):
        await fn()


asyncio.run(main())
storage.close()
print("ALL PASS" if not FAILURES else f"FAILED: {FAILURES}")
sys.exit(1 if FAILURES else 0)
