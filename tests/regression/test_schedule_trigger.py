"""阶段 3：统一触发管线——到点先记录，再按 wake 决定是否开回合。

盯四件事：
- task 到点写一条「日程任务」记录并唤醒；plan 只记录不唤醒；
- 同一行同一 due_ts 的记录幂等，重启/重复 tick 不重复写；
- blocked 放回 pending 不记失败，error 才累计；
- 旧 tasks / life_days 一次性迁进 schedules，随后删表，代码不再读旧字段。
"""

import asyncio
import atexit
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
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


class ConfigRT(FakeRT):
    """带真实配置目录的最小 runtime，用来验证旧 tool/task/config.json 的搬迁。"""

    def __init__(self, storage, root: Path):
        super().__init__(storage)
        self.root = root

    def config_path(self, name: str) -> Path:
        return self.root / name / "config.json"

    def save_config(self, name: str, data: dict) -> Path:
        path = self.config_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def load_config(self, name: str, defaults: dict | None = None) -> dict:
        path = self.config_path(name)
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return {**(defaults or {}), **data}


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


def test_legacy_tables_migrated_and_dropped() -> None:
    """先造一个旧库（tasks + life_days），再交给 Storage：迁完就该只剩 schedules。"""
    path = ROOT / "migrate.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE tasks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL, owner TEXT, owner_name TEXT,
            due_ts INTEGER NOT NULL, instruction TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', created_at TEXT, fired_at TEXT,
            rule TEXT NOT NULL DEFAULT '', times INTEGER NOT NULL DEFAULT 1,
            fired_count INTEGER NOT NULL DEFAULT 0, last_fired_at TEXT,
            fail_count INTEGER NOT NULL DEFAULT 0, last_error TEXT
        );
        CREATE TABLE life_days(
            day TEXT PRIMARY KEY, blocks_json TEXT NOT NULL,
            writes INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
    """)
    now = int(time.time())
    conn.execute(
        "INSERT INTO tasks(session_id, owner, owner_name, due_ts, instruction, status, "
        "created_at, rule, times, fired_count) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (GROUP, "u1", "小明", now + 600, "旧任务也要能跑", "pending",
         "2026-01-01 00:00:00", "daily", 3, 0))
    conn.execute(
        "INSERT INTO tasks(session_id, owner, owner_name, due_ts, instruction, status, "
        "created_at, rule, times, fired_count, fired_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (GROUP, "u1", "小明", now - 600, "旧任务已跑过", "fired",
         "2026-01-01 00:00:00", "", 1, 1, "2026-01-01 01:00:00"))
    day = "2026-12-02"
    conn.execute(
        "INSERT INTO life_days(day, blocks_json, writes, created_at, updated_at) "
        "VALUES(?,?,?,?,?)",
        (day, json.dumps([{"start": "08:00", "end": "09:00", "event": "旧的一天"}], ensure_ascii=False),
         3, "2026-12-02 00:00:00", "2026-12-02 08:30:00"))
    conn.commit()
    conn.close()

    st = Storage(path)
    rows = st.list_schedules(status=None, kind="task", limit=50)
    assert len(rows) == 2 and any(r["status"] == "done" for r in rows), rows
    assert any(r["repeat"] == "daily" and r["times"] == 3 for r in rows), rows
    plans = st.list_schedules(status=None, kind="plan", limit=50)
    assert len(plans) == 1 and plans[0]["content"] == "旧的一天", plans
    assert st.get_meta(f"schedule_writes:{day}") == "3"
    with st._conn() as c:
        names = {r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "tasks" not in names and "life_days" not in names, names
    # 再开一次也不会重复迁（旧表已经没了）
    st.close()
    st2 = Storage(path)
    assert st2.count_schedules(status=None, kind="task") == 2
    assert st2.count_schedules(status=None, kind="plan") == 1
    st2.close()


def test_legacy_config_migrated() -> None:
    """旧 tool/task/config.json 搬成 tool/schedule/config.json，随后删旧文件。"""
    root = ROOT / "cfg"
    old = root / "task" / "config.json"
    old.parent.mkdir(parents=True)
    old.write_text(json.dumps({"scan_interval_sec": 99, "enabled": False}), encoding="utf-8")
    rt = ConfigRT(Storage(ROOT / "cfg.db"), root)
    Schedules(rt)
    new = root / "schedule" / "config.json"
    assert new.exists() and not old.exists(), (new.exists(), old.exists())
    data = json.loads(new.read_text(encoding="utf-8"))
    assert data["scan_interval_sec"] == 99 and data["enabled"] is False, data
    # 新配置已经存在时不再覆盖，旧文件也不代删（留给人核对）
    old.write_text(json.dumps({"scan_interval_sec": 7}), encoding="utf-8")
    Schedules(rt)
    assert json.loads(new.read_text(encoding="utf-8"))["scan_interval_sec"] == 99
    assert old.exists()
    rt.storage.close()


def test_plan_seconds_repaired() -> None:
    """旧迁移把分钟当秒写进 plan：重开库时自动 ×60 还原。"""
    path = ROOT / "plansec.db"
    st = Storage(path)
    day = "2026-12-03"
    base = int(datetime.strptime(day, "%Y-%m-%d").timestamp())
    for start, end in ((0, 470), (470, 510), (510, 720), (720, 1440)):
        st.add_schedule("plan", "ai", f"块{start}", base + start, due_ts=base + start,
                        end_ts=base + end, scope="global", origin="ai_nightly", status="done")
    # 另一天已经有正常时间线：坏行应当被删掉，而不是把正常行也乘 60
    good_day = "2026-12-04"
    good_base = int(datetime.strptime(good_day, "%Y-%m-%d").timestamp())
    st.add_schedule("plan", "ai", "正常", good_base, due_ts=good_base,
                    end_ts=good_base + 28200, scope="global", origin="ai_nightly", status="done")
    for start, end in ((0, 470), (470, 510), (510, 720)):
        st.add_schedule("plan", "ai", f"坏行{start}", good_base + start, due_ts=good_base + start,
                        end_ts=good_base + end, scope="global", origin="ai_nightly", status="done")
    st.set_meta("plan_seconds_repaired", "0")
    st.close()

    st = Storage(path)
    rows = st.list_day_plans(base, base + 86400)
    assert [(r["start_ts"] - base, r["end_ts"] - base) for r in rows] == [
        (0, 28200), (28200, 30600), (30600, 43200), (43200, 86400)], rows
    left = st.list_day_plans(good_base, good_base + 86400)
    assert [(r["start_ts"] - good_base, r["end_ts"] - good_base) for r in left] == [(0, 28200)], left
    assert st.get_meta("plan_seconds_repaired") == "1"
    st.close()


def main() -> None:
    test_task_records_and_wakes()
    test_plan_only_records()
    test_blocked_retry()
    test_legacy_tables_migrated_and_dropped()
    test_legacy_config_migrated()
    test_plan_seconds_repaired()
    print("ALL PASS test_schedule_trigger")


if __name__ == "__main__":
    main()
