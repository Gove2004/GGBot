"""日程表与 DAO 的回归：建表、增查、事务领取、租约回收、失败与取消。

这层只盯 storage_dao/schedules.py，不碰调度器、上下文和面板；
上层行为等阶段 2/3 接上后再单独测。
"""

import atexit
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.storage import Storage
from ggbot.core.storage_dao.schedules import schedule_msg_id

ROOT = Path(__file__).resolve().parent / "_schedules_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)

storage = Storage(ROOT / "ggbot.db")
NOW = 1_800_000_000


def test_schema_and_add():
    with storage._conn() as c:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(schedules)")}
    for name in ("kind", "source", "origin", "lease_token", "lease_until", "wake", "visibility"):
        assert name in cols, name

    rid = storage.add_schedule(
        kind="plan", source="ai", origin="ai_nightly", content="8点-10点, 晨起跑步",
        start_ts=NOW, end_ts=NOW + 7200, due_ts=NOW, scope="global",
        visibility="public",
    )
    row = storage.get_schedule(rid)
    assert row["kind"] == "plan" and row["source"] == "ai", row
    assert row["origin"] == "ai_nightly", row
    assert row["content"] == "8点-10点, 晨起跑步", row
    assert row["wake"] == 0 and row["status"] == "pending", row
    assert row["start_ts"] == NOW and row["end_ts"] == NOW + 7200, row
    assert row["due_ts"] == NOW, row
    assert schedule_msg_id(row) == f"sched:{rid}:{NOW}", row

    # 只给 action 时，正文用 action 兜底，避免面板出现空行
    rid2 = storage.add_schedule(
        kind="task", source="user", content="", action="去群里提醒交稿",
        start_ts=NOW, due_ts=NOW, wake=True,
    )
    row2 = storage.get_schedule(rid2)
    assert row2["content"] == "去群里提醒交稿" and row2["wake"] == 1, row2


def test_claim_is_idempotent():
    rid = storage.add_schedule(
        kind="task", source="user", content="领取一次", start_ts=NOW - 10,
        due_ts=NOW - 10, wake=True,
    )
    first = storage.claim_due(NOW, limit=50, lease_sec=30)
    mine = [r for r in first if r["id"] == rid]
    assert len(mine) == 1, first
    row = storage.get_schedule(rid)
    assert row["status"] == "running" and row["lease_token"], row

    second = storage.claim_due(NOW, limit=50, lease_sec=30)
    assert rid not in [r["id"] for r in second], second

    # 令牌不对不能结算
    assert storage.complete_schedule(rid, lease_token="wrong") == 0
    assert storage.complete_schedule(rid, lease_token=row["lease_token"]) == 1
    done = storage.get_schedule(rid)
    assert done["status"] == "done" and done["fired_count"] == 1, done


def test_reschedule_cycle():
    rid = storage.add_schedule(
        kind="task", source="user", content="周期推进", start_ts=NOW - 5,
        due_ts=NOW - 5, repeat="every:60m", times=0, wake=True,
    )
    claimed = [r for r in storage.claim_due(NOW, limit=50) if r["id"] == rid]
    assert claimed, "未领到"
    token = claimed[0]["lease_token"]
    assert storage.reschedule_schedule(rid, NOW + 60, lease_token=token) == 1
    row = storage.get_schedule(rid)
    assert row["status"] == "pending" and row["due_ts"] == NOW + 60, row
    assert row["fired_count"] == 1 and row["lease_token"] is None, row

    again = [r for r in storage.claim_due(NOW + 61, limit=50) if r["id"] == rid]
    assert again, "下一场未领到"
    assert storage.complete_schedule(rid, lease_token=again[0]["lease_token"]) == 1
    row = storage.get_schedule(rid)
    assert row["status"] == "done" and row["fired_count"] == 2, row


def test_lease_recovery():
    rid = storage.add_schedule(
        kind="task", source="user", content="租约回收", start_ts=NOW - 10,
        due_ts=NOW - 10, wake=True,
    )
    claimed = [r for r in storage.claim_due(NOW, limit=50, lease_sec=1) if r["id"] == rid]
    assert claimed, "未领到"
    assert storage.release_stale_leases(NOW + 2, max_failures=0) >= 1
    row = storage.get_schedule(rid)
    assert row["status"] == "pending" and row["fail_count"] == 1, row
    assert row["lease_token"] is None and row["lease_until"] is None, row

    again = [r for r in storage.claim_due(NOW + 3, limit=50, lease_sec=1) if r["id"] == rid]
    assert again, "回收后未重新领到"
    storage.release_stale_leases(NOW + 5, max_failures=2)
    row = storage.get_schedule(rid)
    assert row["status"] == "failed" and row["fail_count"] == 2, row


def test_fail_and_cancel():
    rid = storage.add_schedule(
        kind="task", source="user", content="失败重试", start_ts=NOW - 1,
        due_ts=NOW - 1, wake=True,
    )
    claimed = [r for r in storage.claim_due(NOW, limit=50) if r["id"] == rid]
    assert claimed, "未领到"
    out = storage.fail_schedule(rid, "模型超时", max_failures=2,
                                lease_token=claimed[0]["lease_token"])
    assert out["terminal"] is False and out["status"] == "pending", out

    again = [r for r in storage.claim_due(NOW + 1, limit=50) if r["id"] == rid]
    assert again, "重试未领到"
    out = storage.fail_schedule(rid, "再次超时", max_failures=2,
                                lease_token=again[0]["lease_token"])
    assert out["terminal"] is True and out["status"] == "failed", out

    pending = storage.add_schedule(
        kind="task", source="user", content="待取消", start_ts=NOW + 100,
        due_ts=NOW + 100,
    )
    assert storage.cancel_schedule(pending) == 1
    assert storage.get_schedule(pending)["status"] == "cancelled"

    running = storage.add_schedule(
        kind="task", source="user", content="跑着取消", start_ts=NOW - 1,
        due_ts=NOW - 1, wake=True,
    )
    assert [r for r in storage.claim_due(NOW + 2, limit=50) if r["id"] == running]
    assert storage.cancel_schedule(running) == 1
    assert storage.get_schedule(running)["status"] == "cancelled"


def test_list_and_count():
    tag = "筛选专用"
    a = storage.add_schedule(
        kind="plan", source="ai", origin="ai_nightly", content=tag + " 上午",
        start_ts=NOW + 1000, due_ts=NOW + 1000, scope="global",
    )
    b = storage.add_schedule(
        kind="task", source="user", content=tag + " 下午", start_ts=NOW + 2000,
        due_ts=NOW + 2000, session_id="group:filter",
    )
    rows = storage.list_schedules(status="pending", q=tag)
    assert [r["id"] for r in rows] == [a, b], rows
    assert storage.count_schedules(status="pending", q=tag) == 2

    only_task = storage.list_schedules(status="pending", q=tag, kind="task")
    assert [r["id"] for r in only_task] == [b], only_task
    assert storage.count_schedules(status="pending", q=tag, kind="task") == 1

    in_session = storage.list_schedules(status="pending", q=tag, session_id="group:filter")
    assert [r["id"] for r in in_session] == [b], in_session

    window = storage.list_schedules(status="pending", q=tag, from_ts=NOW + 1500,
                                    to_ts=NOW + 2500)
    assert [r["id"] for r in window] == [b], window

    assert storage.count_schedules(status="all", q=tag) == 2


def test_concurrent_claim():
    rid = storage.add_schedule(
        kind="task", source="user", content="并发领取", start_ts=NOW + 9000,
        due_ts=NOW + 9000, wake=True,
    )
    other = Storage(ROOT / "ggbot.db")
    barrier = threading.Barrier(2)

    def worker(s):
        barrier.wait()
        return [r["id"] for r in s.claim_due(NOW + 9001, limit=50)]

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, (storage, other)))
    finally:
        other.close()
    assert sum(rid in ids for ids in results) == 1, results


def main():
    test_schema_and_add()
    test_claim_is_idempotent()
    test_reschedule_cycle()
    test_lease_recovery()
    test_fail_and_cancel()
    test_list_and_count()
    test_concurrent_claim()
    storage.close()
    print("schedules: PASS")


if __name__ == "__main__":
    main()
