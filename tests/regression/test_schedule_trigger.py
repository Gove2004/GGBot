"""阶段 3：统一触发管线——到点先记录，再按 wake 决定是否开回合。

盯四件事：
- task 到点写一条「日程任务」记录并唤醒；plan 只记录不唤醒；
- 同一行同一 due_ts 的记录幂等，重启/重复 tick 不重复写；
- blocked 放回 pending 不记失败，error 才累计；
- 旧 tasks 行按水位迁进 schedules，可重复执行。
"""

import asyncio
import atexit
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.core.storage_dao.schedules import schedule_msg_id  # noqa: E402
from ggbot.util.session import SYSTEM_SESSION_ID  # noqa: E402
from tool.schedule.schedule import Schedules  # noqa: E402

ROOT = Path(tempfile.mkdtemp())
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
GROUP = "group:trig"


class FakeRT:
    def __init__(self, storage):
        self.storage = storage

    def load_config(self, name, defaults=None):
        return dict(defaults or {})


class Runner:
    def __init__(self, *states):
        self.calls = []
        self.states = list(states) or ["sent"]

    async def __call__(self, sid, row):
        self.calls.append((sid, row["id"], row.get("kind")))
        return self.states[0] if len(self.states) == 1 else self.states.pop(0)


def system_records(st):
    return [m for m in st.get_recent_messages(SYSTEM_SESSION_ID, 50)
            if str(m.get("msg_id") or "").startswith("sched:")]


def test_task_records_and_wakes() -> None:
    st = Storage(ROOT / "task.db")
    st.get_or_create_session(GROUP, "group")
    due = int(time.time()) - 5
    rid = st.add_schedule("task", "user", "提醒交稿", due, due, wake=True,
                          session_id=GROUP, action="去群里提醒大家交稿")
    run = Runner("sent")
    sch = Schedules(FakeRT(st), run_schedule=run)
    assert asyncio.run(sch.tick()) == 1
    assert run.calls == [(GROUP, rid, "task")], run.calls
    row = st.get_schedule(rid)
    assert row["status"] == "done" and row["fired_count"] == 1, row
    recs = system_records(st)
    assert len(recs) == 1 and recs[0]["sender_name"] == "日程任务", recs
    assert recs[0]["msg_id"] == schedule_msg_id(row), recs

    # 记录已在：把同一行放回 pending 再跑一次，记录仍只有一条
    st.add_schedule("plan", "ai", "晨起跑步", due - 3600, due, end_ts=due + 1800,
                    scope="global", origin="ai_nightly")
    with st._conn() as c:
        c.execute("UPDATE schedules SET status='pending', due_ts=? WHERE id=?", (due, rid))
    assert asyncio.run(sch.tick()) == 2
    assert len(system_records(st)) == 2, "task + plan 各一条，重复 tick 不再写"
    st.close()


def test_plan_only_records() -> None:
    st = Storage(ROOT / "plan.db")
    due = int(time.time()) - 5
    rid = st.add_schedule("plan", "ai", "上午有事，回消息慢", due, due,
                          end_ts=due + 3600, scope="global", origin="ai_nightly", wake=False)
    run = Runner("sent")
    sch = Schedules(FakeRT(st), run_schedule=run)
    assert asyncio.run(sch.tick()) == 1
    assert not run.calls, "plan 默认不唤醒"
    recs = system_records(st)
    assert len(recs) == 1 and recs[0]["sender_name"] == "日程状态", recs
    assert "上午有事" in recs[0]["content"], recs
    row = st.get_schedule(rid)
    assert row["status"] == "done" and row["fired_count"] == 1, row
    st.close()


def test_blocked_retry() -> None:
    st = Storage(ROOT / "block.db")
    st.get_or_create_session(GROUP, "group")
    due = int(time.time()) - 5
    rid = st.add_schedule("task", "user", "再试一次", due, due, wake=True, session_id=GROUP)
    run = Runner("blocked", "sent")
    sch = Schedules(FakeRT(st), run_schedule=run)
    assert asyncio.run(sch.tick()) == 0
    row = st.get_schedule(rid)
    assert row["status"] == "pending" and row["fail_count"] == 0, row
    assert asyncio.run(sch.tick()) == 1
    assert st.get_schedule(rid)["status"] == "done"
    st.close()


def test_migrate_tasks_idempotent() -> None:
    st = Storage(ROOT / "migrate.db")
    now = int(time.time())
    with st._conn() as c:
        c.execute(
            "INSERT INTO tasks(session_id, owner, owner_name, due_ts, instruction, status, "
            "created_at, rule, times, fired_count) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (GROUP, "u1", "小明", now + 600, "旧任务也要能跑", "pending",
             "2026-01-01 00:00:00", "daily", 3, 0))
        c.execute(
            "INSERT INTO tasks(session_id, owner, owner_name, due_ts, instruction, status, "
            "created_at, rule, times, fired_count, fired_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (GROUP, "u1", "小明", now - 600, "旧任务已跑过", "fired",
             "2026-01-01 00:00:00", "", 1, 1, "2026-01-01 01:00:00"))
    assert st.migrate_tasks_to_schedules() == 2
    rows = st.list_schedules(status=None, kind="task", limit=50)
    assert len(rows) == 2 and any(r["status"] == "done" for r in rows), rows
    assert any(r["repeat"] == "daily" and r["times"] == 3 for r in rows), rows
    # 可重复执行：水位已到最新，不会重复灌
    assert st.migrate_tasks_to_schedules() == 0
    assert st.count_schedules(status=None, kind="task") == 2
    # 旧方法名仍看得到迁过来的行
    old = st.list_tasks(GROUP, "pending", limit=50)
    assert len(old) == 1 and old[0]["instruction"] == "旧任务也要能跑", old
    st.close()


def main() -> None:
    test_task_records_and_wakes()
    test_plan_only_records()
    test_blocked_retry()
    test_migrate_tasks_idempotent()
    print("ALL PASS test_schedule_trigger")


if __name__ == "__main__":
    main()
