"""日程历史退场的回归：保留天数、总行数上限、批量清理的护栏（全程离线，不碰 QQ）。

清理只碰终态行（done / cancelled / expired / failed），pending 永远不进删除条件——
「还在排的日程」被悄悄删掉，等于吞掉一次约定。
"""

import atexit
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.storage import Storage
from tool.schedule.schedule import DEFAULT_CONFIG, Schedules

ROOT = Path(__file__).resolve().parent / "_schedule_sweep_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)

storage = Storage(ROOT / "ggbot.db")
GROUP = "group:g_sweep"
C2C = "c2c:u_sweep"
storage.get_or_create_session(GROUP, "group")
storage.get_or_create_session(C2C, "c2c")

LONG_AGO = "2020-01-01 00:00:00"  # 落定在这儿的行，怎么看都该被清掉


class FakeRT:
    """只给 Schedules.sweep 用：一份 schedule 配置 + 存储。"""

    def __init__(self, **over):
        self.over = over
        self.storage = storage

    def load_config(self, name, defaults=None):
        assert name == "schedule", name
        return {**(defaults or DEFAULT_CONFIG), **self.over}


def add(sid, content, rule="", times=1, due=None):
    due = due if due is not None else int(time.time()) + 3600
    return storage.add_schedule(
        "task", "user", content, due, due, None, "session", sid,
        "u_alice", "小明", content, rule, times, True, "public", "user")


def settle(rid, status, fired_at):
    assert storage.finish_schedule(rid, status, fired_at) == 1
    return rid


def n_pending():
    return storage.count_schedules(status="pending")


# ---- 1) 统计口径 ----
live1 = add(GROUP, "每天查一次价格", "daily", 0)
live2 = add(C2C, "也还在排")
now = int(time.time())
midnight = int(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
soon = now + 3600
# 「今天触发」按面板同一口径算：现在之后、今天零点 +24h 之前
in_today = sum(1 for t in (soon, soon) if max(now, midnight) <= t < midnight + 86400)
st = storage.schedule_stats(now, midnight)
assert st == {"total": 2, "pending": 2, "overdue": 0, "today": in_today, "periodic": 1,
              "done": 0, "cancelled": 0, "expired": 0, "failed": 0}, st
late = add(GROUP, "过点的", due=now - 120)
st = storage.schedule_stats(now, midnight)
assert st["overdue"] == 1 and st["today"] == in_today, st  # 过点的不重复算成「今天触发」
storage.finish_schedule(late, "expired", LONG_AGO)
print("OK: 各状态与逾期/今天/周期的统计")

# ---- 2) 保留天数：只删落定够旧的终态行，pending 一动不动 ----
old_done = settle(add(GROUP, "很久以前就跑完了"), "done", LONG_AGO)
new_done = settle(add(GROUP, "刚刚跑完"), "done", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
old_cancel = settle(add(GROUP, "很久以前就取消"), "cancelled", LONG_AGO)
before_pending = n_pending()
cutoff = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
assert storage.delete_schedule_history_before(cutoff) == 3, "三条落定在 2020 的退场"
assert not storage.get_schedule(old_done) and not storage.get_schedule(old_cancel)
assert storage.get_schedule(new_done)["status"] == "done", "刚跑完的还在"
assert n_pending() == before_pending, "保留期不碰在排的"
r = Schedules(FakeRT(keep_history_days=30, max_rows=1000)).sweep()
assert r["aged"] == 0 and r["over"] == 0, r
assert r["total"] == storage.count_schedules(status=None) and r["keep_days"] == 30, r
print("OK: 过了保留天数的终态行退场")

# ---- 3) 总行数上限：从最旧的历史行腾地方；历史不够删就留着 pending ----
for i in range(6):
    settle(add(GROUP, f"历史 {i}"), "done", LONG_AGO)
total = storage.count_schedules(status=None)
r = Schedules(FakeRT(keep_history_days=36500, max_rows=5)).sweep()
assert r["aged"] == 0, r  # 保留期长到没人过期
assert r["over"] == total - 5 and r["total"] == 5, (r, total)
assert n_pending() == before_pending, "腾地方只腾历史，在排的一条没少"
assert storage.count_schedules(status=None) == 5
for i in range(4):  # 把在排的堆到比上限还多
    add(GROUP, f"在排 {i}")
r = Schedules(FakeRT(keep_history_days=36500, max_rows=2)).sweep()
assert r["over"] == 3 and r["total"] == n_pending() == 6, r
assert storage.count_schedules(status=None) == 6, "删完历史仍然超上限，也不动 pending"
for row in storage.list_schedules(GROUP, "pending", limit=50):
    if row["content"].startswith("在排 "):
        storage.delete_schedule(row["id"])
print("OK: 整表上限从最旧的历史行删起，不够删也不碰待触发")

# ---- 4) 失败项也算历史：置 failed 后一样按保留期退场 ----
failed = add(GROUP, "总是跑不成", due=now - 60)
for i in (1, 2):  # 没到上限就还是 pending，由巡检下一轮重试
    r = storage.fail_schedule(failed, "模型请求或工具报错（详情见日志）", 3)
    assert r == {"count": i, "terminal": False, "status": "pending"}, r
    assert storage.get_schedule(failed)["status"] == "pending", "失败不满上限不提前退场"
r = storage.fail_schedule(failed, "模型请求或工具报错（详情见日志）", 3)
row = storage.get_schedule(failed)
assert r["terminal"] and row["status"] == "failed" and row["fail_count"] == 3, (r, row)
assert row["last_error"].startswith("模型请求"), row
st = storage.schedule_stats(now, midnight)
assert st["failed"] == 1 and st["pending"] == n_pending(), st
assert storage.finish_schedule(failed, "cancelled", LONG_AGO) == 0
assert storage.get_schedule(failed)["status"] == "failed", "已退场的行不再被别的收尾改状态"
assert storage.update_schedule(failed, now + 3600, "重排回在排") == 1
row = storage.get_schedule(failed)
assert row["status"] == "pending" and row["fail_count"] == 0 and row["last_error"] is None, row
assert n_pending() == before_pending + 1
assert storage.finish_schedule(failed, "cancelled", LONG_AGO) == 1
assert storage.get_schedule(failed)["status"] == "cancelled", "重排之后照样能取消"
r = Schedules(FakeRT(keep_history_days=30, max_rows=1000)).sweep()
assert not storage.get_schedule(failed), "落定在 2020 的取消行被保留期清掉"
assert r["aged"] == 1, r
print("OK: 失败项的落定、重排与退场")

# ---- 5) 单条删除与批量清理的护栏 ----
tmp = settle(add(GROUP, "单独删一条"), "cancelled", LONG_AGO)
assert storage.delete_schedule(tmp) == 1 and storage.delete_schedule(tmp) == 0
assert storage.purge_schedules() == 0, "条件全空时什么都不删"
assert storage.purge_schedules(status="pending") == 0, "批量清理不替人删还没跑过的"
assert storage.purge_schedules(session_id=GROUP, status="pending") == 0
assert n_pending() == before_pending
gone = settle(add(C2C, "马上被批量删"), "done", LONG_AGO)
assert storage.purge_schedules(session_id=C2C) == 1 and not storage.get_schedule(gone)
for i in (1, 2):  # 按状态清：别的状态与在排的都不动
    settle(add(GROUP, f"按状态清 {i}"), "done", LONG_AGO)
assert storage.purge_schedules(status="cancelled") == 0
assert storage.purge_schedules(status="done") == 2
assert storage.count_schedules(status="done") == 0
assert n_pending() == before_pending, "清完历史，在排的一条没少"
print("OK: 删除/批量清理只碰终态，条件全空不删")

# ---- 6) 关键词、状态与到期时间的过滤口径 ----
keep = add(GROUP, "交材料给你", due=now - 60)
assert [x["id"] for x in storage.list_schedules(q="材料")] == [keep]
assert storage.count_schedules(q="小明") == storage.count_schedules(status=None), "每条都挂着小明，人名该全搜得到"
assert storage.list_schedules(q="查无此句") == [] and storage.list_schedules(q="%") == []
assert storage.list_schedules(C2C, "pending", q="材料") == [], "会话与关键词是并且关系"
settle(keep, "expired", LONG_AGO)
assert [x["id"] for x in storage.list_schedules(GROUP, "expired")] == [keep]
assert keep not in [x["id"] for x in storage.list_schedules(GROUP, "pending")]
assert storage.list_schedules(status=None, q="交材料")[0]["status"] == "expired"
# 按到期时间清：due 在过去的那些终态行退场，在排的一律不动
assert storage.purge_schedules(before_ts=now + 7200) == 1
assert n_pending() == before_pending and storage.get_schedule(keep) is None
print("OK: 列表/计数共用一份过滤条件")

# ---- 7) 面板概览与 CLI 靠的那个待触发数 ----
assert storage.stats()["schedules_pending"] == n_pending() == before_pending, storage.stats()
assert storage.count_schedules() == storage.count_schedules(status="pending")
print("OK: 面板与 CLI 用的待触发数同一口径")
storage.close()
