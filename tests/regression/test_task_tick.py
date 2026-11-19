"""task 工具三件套与巡检循环的回归：排、查、取消、到点跑一轮、周期滚动、错过处置（全离线，不碰 QQ）。

时间语法本身在 temp/test_task_rule.py 里盯，这里盯工具侧的校验与状态流转：
- 载荷是 instruction：到点交给 run_task 跑一个完整回合，不是念台词
- 一场跑完按状态落定：sent / silence 都算跑过；blocked 留着下一轮重试；
  error / denied 记一次失败，连着失败到 max_failures 才置 failed 退场
- 周期：跑完一场把到期推到下一场，状态仍是 pending，排满 times 场才置 fired
- 错过宽限：一次性作废（expired），周期只跳过没赶上的场次，不算跑过
"""

import asyncio
import atexit
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.storage import Storage
from tool.task.task import DEFAULT_CONFIG, Tasks

ROOT = Path(__file__).resolve().parent / "_task_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)

storage = Storage(ROOT / "ggbot.db")
GROUP = "group:g_test"
C2C = "c2c:u_test"


class FakeRT:
    """只给 Tasks 用到的两样东西：存储 + 一份 task 配置。"""

    def __init__(self, **over):
        self.storage = storage
        self.over = over

    def load_config(self, name, defaults=None):
        assert name == "task", name
        return {**(defaults or DEFAULT_CONFIG), **self.over}


def actor(oid="u_alice", name="小明", level=4):
    return {"actor": {"openid": oid, "name": name, "level": level}, "session_id": GROUP}


class Runner:
    """顶替 presence.run_task：记下每次拿到的是哪条任务，并按脚本返回状态。"""

    def __init__(self, *states):
        self.calls = []
        self.states = list(states) or ["sent"]

    async def __call__(self, sid, row):
        self.calls.append((sid, row["id"], row["instruction"]))
        state = self.states[0] if len(self.states) == 1 else self.states.pop(0)
        return state


def midnight_ts() -> int:
    d = datetime.now()
    return int(datetime(d.year, d.month, d.day).timestamp())


async def test_add_and_list():
    storage.get_or_create_session(GROUP, "group")
    storage.add_message(GROUP, "user", "oid_ming", "早上好", sender_name="小刚")
    tasks = Tasks(FakeRT())

    out = await tasks.add({"when": "+1h", "instruction": "查一下今天的天气，有雨就提醒带伞"}, actor())
    assert out["ok"] and out["repeat"] == "一次性" and out["times"] == 1, out
    assert "跑一轮" in out["note"], out
    row = storage.get_task(out["id"])
    assert row["status"] == "pending" and row["owner"] == "u_alice", row
    assert row["rule"] == "" and row["times"] == 1 and row["fired_count"] == 0, row
    assert row["instruction"].startswith("查一下今天的天气"), row
    assert abs(row["due_ts"] - (time.time() + 3600)) < 5, row

    # 周期：daily + times=3，第一次到期就是 when 算出来的那一格
    out = await tasks.add({"when": "18:00", "instruction": "看看这个网页有没有变化，变了就报",
                           "repeat": "daily", "times": 3}, actor())
    assert out["ok"] and out["repeat"] == "每天" and out["times"] == 3, out
    assert "排 3 场" in out["note"], out
    periodic_id = out["id"]
    row = storage.get_task(periodic_id)
    assert row["rule"] == "daily" and row["times"] == 3, row
    assert datetime.fromtimestamp(row["due_ts"]).strftime("%H:%M") == "18:00", row

    # times=0（或不填）= 一直排到被取消
    out = await tasks.add({"when": "09:00", "instruction": "报一下昨天的数据",
                           "repeat": "weekdays"}, actor())
    assert out["ok"] and out["times"] == 0 and "一直排到被取消" in out["note"], out
    assert storage.get_task(out["id"])["rule"] == "weekdays"
    unlimited_id = out["id"]

    # 间隔轮询：盯变化用的 every:，同样要跑模型，所以有下限
    out = await tasks.add({"when": "+1h", "instruction": "抓一次首页", "repeat": "every:30m"},
                          actor())
    assert out["ok"] and out["repeat"] == "每30分", out
    every_id = out["id"]
    tight = Tasks(FakeRT(min_interval_sec=3600))
    out = await tight.add({"when": "+1h", "instruction": "抓一次首页", "repeat": "every:30m"},
                          actor())
    assert not out["ok"] and "间隔太短" in out["error"], out
    assert "1小时" in out["error"], out

    # 知会谁写在指令里，不再是单独一栏：回执与库行里都没有通知对象
    out = await tasks.add({"when": "+10m", "instruction": "把结果 @小刚 说一下"}, actor())
    assert out["ok"] and "who" not in out, out
    row = storage.get_task(out["id"])
    assert "notify" not in row and "notify_name" not in row, row

    out = await tasks.add({"when": "+10m", "instruction": "   "}, actor())
    assert not out["ok"] and "instruction" in out["error"], out
    out = await tasks.add({"when": "2020-01-01 08:00", "instruction": "开会"}, actor())
    assert not out["ok"] and "已经过去" in out["error"], out
    out = await tasks.add({"when": "+400d", "instruction": "开会"}, actor())
    assert not out["ok"] and "最远" in out["error"], out
    out = await tasks.add({"when": "+5m", "instruction": "很长" * 300}, actor())
    assert not out["ok"] and "太长" in out["error"], out

    # repeat 只认固定说法；times 只在填了 repeat 时生效
    out = await tasks.add({"when": "+1h", "instruction": "开会", "repeat": "瞎写"}, actor())
    assert not out["ok"] and "repeat" in out["error"], out
    out = await tasks.add({"when": "+1h", "instruction": "开会", "times": "五",
                           "repeat": "daily"}, actor())
    assert not out["ok"] and "times" in out["error"], out
    out = await tasks.add({"when": "+1h", "instruction": "开会", "repeat": "daily",
                           "times": -1}, actor())
    assert not out["ok"] and "负数" in out["error"], out
    capped = Tasks(FakeRT(max_repeat_times=5))
    out = await capped.add({"when": "+1h", "instruction": "开会", "repeat": "daily",
                            "times": 60}, actor())
    assert not out["ok"] and "最多排 5 场" in out["error"], out
    # 一次性项填 times 不管用，仍然只跑一场
    out = await tasks.add({"when": "+1h", "instruction": "给绿萝浇水", "times": 9}, actor())
    assert out["ok"] and storage.get_task(out["id"])["times"] == 1, out

    lim = Tasks(FakeRT(max_pending=storage.count_tasks(GROUP)))
    out = await lim.add({"when": "+5m", "instruction": "再多一条"}, actor())
    assert not out["ok"] and "已挂着" in out["error"] and "task_del" in out["error"], out

    listed = await tasks.list_rows({}, actor())
    assert listed["total"] == storage.count_tasks(GROUP), listed
    mine = next(x for x in listed["items"] if x["id"] == periodic_id)
    assert mine["repeat"] == "每天" and mine["runs"] == "0/3", mine
    assert mine["instruction"].startswith("看看这个网页"), mine
    free = next(x for x in listed["items"] if x["id"] == unlimited_id)
    assert free["runs"] == "0", "不限场数的周期项别写成 0/1，看着像只排一场"
    gap = next(x for x in listed["items"] if x["id"] == every_id)
    assert gap["repeat"] == "每30分", gap
    once = next(x for x in listed["items"] if x["instruction"].startswith("查一下今天的天气"))
    assert once["repeat"] == "一次性" and once["runs"] == "", once
    assert listed["items"][0]["due"] <= listed["items"][-1]["due"], "待触发按到期时间从近到远"

    # 历史要看就得明说 all；填别的词仍当 pending
    assert (await tasks.list_rows({"status": "瞎填"}, actor()))["total"] == listed["total"]
    print("OK: 排任务的校验、周期字段与列表口径")


async def test_cancel():
    tasks = Tasks(FakeRT())
    mine = await tasks.add({"when": "+1h", "instruction": "提醒我出门拿快递"}, actor(oid="u_alice", name="小明"))
    other = await tasks.add({"when": "+1h", "instruction": "提醒大伟接孩子"},
                            actor(oid="u_bob", name="大伟"))

    out = await tasks.cancel({"id": "999999"}, actor(oid="u_alice"))
    assert not out["ok"] and "不是本会话待触发" in out["error"], out
    out = await tasks.cancel({"id": str(other["id"])}, actor(oid="u_alice"))
    assert not out["ok"] and "只能取消" in out["error"], out
    out = await tasks.cancel({"id": str(other["id"])}, actor(oid="u_bob", name="大伟"))
    assert out["ok"] and out["cancelled"] == other["id"], out
    assert storage.get_task(other["id"])["status"] == "cancelled"

    # 归属（L5）可以替别人停；心腹（L4）不行
    boss = await tasks.add({"when": "+1h", "instruction": "归属替别人停一条"},
                           actor(oid="u_carol", name="小红"))
    out = await tasks.cancel({"id": str(boss["id"])}, actor(oid="u_alice", level=5))
    assert out["ok"] and out["cancelled"] == boss["id"], out

    # 关键词：唯一命中就取消，对上多条时报编号列表、不猜
    storage.add_task(GROUP, "u_alice", "小明",
                     int(time.time()) + 900, "交周报，写完顺手查一下天气")
    storage.add_task(GROUP, "u_alice", "小明",
                     int(time.time()) + 950, "交材料给财务")
    out = await tasks.cancel({"id": "交"}, actor(oid="u_alice"))
    assert not out["ok"] and "对上" in out["error"] and "周报" in out["error"], out
    out = await tasks.cancel({"id": "查无此事"}, actor(oid="u_alice"))
    assert not out["ok"] and "task_list" in out["error"], out
    out = await tasks.cancel({"id": "拿快递"}, actor(oid="u_alice"))
    assert out["ok"] and out["cancelled"] == mine["id"], out

    # 取消周期项 = 取消整条，并说清已经跑过几场
    rid = storage.add_task(GROUP, "u_alice", "小明",
                           int(time.time()) + 3600, "每天交日报", "daily", 10)
    storage.reschedule_task(rid, int(time.time()) + 7200, "2026-01-01 09:00:00")
    out = await tasks.cancel({"id": str(rid)}, actor(oid="u_alice"))
    assert out["ok"] and out["repeat"] == "每天" and "已跑过 1 场" in out["note"], out
    assert storage.get_task(rid)["status"] == "cancelled"
    print("OK: 取消按编号，周期项一次取消整条")


async def test_tick_once_and_states():
    """五种结果状态各走各的路：跑了的落定，拦住的留着，失败的记账。"""
    ran = Runner("sent")
    tasks = Tasks(FakeRT(), run_task=ran)
    rid = storage.add_task(GROUP, "u_alice", "小明",
                           int(time.time()) - 60, "查一下开奖号码，@小刚 告诉他")
    assert await tasks.tick() == 1
    assert ran.calls == [(GROUP, rid, "查一下开奖号码，@小刚 告诉他")], ran.calls
    row = storage.get_task(rid)
    assert row["status"] == "fired" and row["fired_count"] == 0, row
    assert row["fired_at"], row

    # 模型判断没什么可说：这一场照样算跑过，只是没发东西
    quiet = Runner("silence")
    sid = storage.add_task(C2C, "u_alice", "小明",
                           int(time.time()) - 10, "查一下有没有新回复")
    assert await Tasks(FakeRT(), run_task=quiet).tick() == 1
    assert storage.get_task(sid)["status"] == "fired", "沉默也算跑完这一场"

    # 超宽限的一次性：置 expired，根本不跑这一场
    late = Runner("sent")
    grace = Tasks(FakeRT(miss_grace_sec=300), run_task=late)
    xid = storage.add_task(GROUP, "u_alice", "小明",
                           int(time.time()) - 3600, "迟到的任务")
    assert await grace.tick() == 0 and not late.calls, "超过宽限不补跑"
    assert storage.get_task(xid)["status"] == "expired"

    # 频控拦住（blocked）：留在 pending，不记失败，下一轮再试
    stuck = Runner("blocked", "sent")
    blocked = Tasks(FakeRT(), run_task=stuck)
    fid = storage.add_task(GROUP, "u_alice", "小明",
                           int(time.time()) - 5, "再试一次")
    assert await blocked.tick() == 0
    row = storage.get_task(fid)
    assert row["status"] == "pending" and row["fail_count"] == 0, row
    assert await blocked.tick() == 1
    assert storage.get_task(fid)["status"] == "fired", "拦不住的那场留给下一轮"

    # 报错（error）与创建者被降为禁止（denied）：各记一次失败，到上限才置 failed
    broken = Runner("error", "denied", "error")
    failing = Tasks(FakeRT(max_failures=3), run_task=broken)
    bid = storage.add_task(GROUP, "u_alice", "小明",
                           int(time.time()) - 5, "总是跑不成")
    for i in (1, 2):
        assert await failing.tick() == 0, "失败不算跑完一场"
        row = storage.get_task(bid)
        assert row["status"] == "pending" and row["fail_count"] == i, row
        assert row["last_error"], row
    assert await failing.tick() == 0
    row = storage.get_task(bid)
    assert row["status"] == "failed" and row["fail_count"] == 3, row
    assert "模型请求" in row["last_error"] or "权限" in row["last_error"], row
    assert await failing.tick() == 0, "已退场的行不再被巡检捞起来"

    # 工具侧的实例（没挂 run_task）不触发
    assert await Tasks(FakeRT()).tick() == 0
    print("OK: sent/silence 算跑完，blocked 重试，error/denied 记失败到退场")


async def test_tick_periodic():
    ran = Runner("sent")
    tasks = Tasks(FakeRT(miss_grace_sec=3600), run_task=ran)
    due = int(time.time()) - 30
    rid = storage.add_task(GROUP, "u_alice", "小明", due,
                           "打卡", "daily", 3)
    assert await tasks.tick() == 1
    row = storage.get_task(rid)
    assert row["status"] == "pending", "周期项跑完一场还在排"
    assert row["fired_count"] == 1 and row["last_fired_at"], row
    assert row["due_ts"] == due + 86400, (row["due_ts"], due)  # 下一场从原来那一格推，不跟当前钟点
    assert row["times"] == 3

    # 排满 3 场才置 fired：把到期一次次拉回过去，让巡检连着兑现
    for i in (2, 3):
        storage.skip_task(rid, int(time.time()) - 30)
        assert await tasks.tick() == 1
        assert storage.get_task(rid)["fired_count"] == i, storage.get_task(rid)
    assert storage.get_task(rid)["status"] == "fired", "排满场次后置 fired 退场"
    assert len(ran.calls) == 3, ran.calls

    # 不填 times（0）就一直排着，只有取消才停
    rid2 = storage.add_task(GROUP, "u_alice", "小明",
                            int(time.time()) - 20, "喝水", "daily", 0)
    await tasks.tick()
    assert storage.get_task(rid2)["status"] == "pending", storage.get_task(rid2)
    assert await tasks.tick() == 0, "下一场还没到，不该连着跑"

    # every: 按间隔推进，不是一天一格
    due3 = int(time.time()) - 60
    rid3 = storage.add_task(GROUP, "u_alice", "小明", due3,
                            "盯一下有没有更新", "every:30m", 0)
    assert await tasks.tick() == 1
    assert storage.get_task(rid3)["due_ts"] == due3 + 1800, storage.get_task(rid3)

    # 跑成一场就把失败计数清零：之前失败过两次不算连着失败
    rid4 = storage.add_task(GROUP, "u_alice", "小明",
                            int(time.time()) - 30, "先失败后成功", "every:1h", 0)
    storage.fail_task(rid4, "模型请求或工具报错（详情见日志）", 5)
    storage.fail_task(rid4, "模型请求或工具报错（详情见日志）", 5)
    assert storage.get_task(rid4)["fail_count"] == 2
    storage.update_task(rid4, int(time.time()) - 30, "先失败后成功")  # 重排，计数清零
    storage.fail_task(rid4, "模型请求或工具报错（详情见日志）", 5)
    assert storage.get_task(rid4)["fail_count"] == 1
    good = Runner("sent")
    assert await Tasks(FakeRT(), run_task=good).tick() == 1
    row = storage.get_task(rid4)
    assert row["fail_count"] == 0 and row["last_error"] is None, row
    print("OK: 周期项逐场滚动、排满才退场、跑成一场就清零失败")


async def test_tick_periodic_catch_up():
    """长期停机后错过的周期项：跳过没赶上的场次，不算跑过，也不整条作废。"""
    ran = Runner("sent")
    tasks = Tasks(FakeRT(miss_grace_sec=300), run_task=ran)
    missed = int(time.time()) - 5 * 86400  # 五天没开机，daily 错过了五场
    rid = storage.add_task(GROUP, "u_alice", "小明", missed,
                           "晨读", "daily", 0)
    assert await tasks.tick() == 0 and not ran.calls, "错过宽限的那场不补跑"
    row = storage.get_task(rid)
    assert row["status"] == "pending" and row["fired_count"] == 0, row
    assert row["due_ts"] > time.time(), row["due_ts"]
    # 跳过之后下一场落在将来；等它到点（这里手工拉回宽限内）照常跑，且这才算第一场
    storage.skip_task(rid, int(time.time()) - 10)
    assert await tasks.tick() == 1
    assert storage.get_task(rid)["fired_count"] == 1, storage.get_task(rid)

    # 一次性错过宽限就是 expired，和周期项走的是两条路
    xid = storage.add_task(GROUP, "u_alice", "小明",
                           int(time.time()) - 5 * 86400, "早就过了")
    assert await tasks.tick() == 0
    assert storage.get_task(xid)["status"] == "expired"
    print("OK: 错过的周期项跳过场次继续排，一次性直接过期")


async def test_stats_and_filters():
    now = int(time.time())
    a = storage.add_task(GROUP, "u_alice", "小明", now + 7200, "写周报")
    b = storage.add_task(C2C, "u_alice", "小明", now - 120, "该交稿了")

    st = storage.task_stats(now, midnight_ts())
    assert st["total"] == (st["pending"] + st["fired"] + st["cancelled"]
                           + st["expired"] + st["failed"]), st
    assert st["pending"] == storage.count_tasks(status="pending"), st
    assert st["overdue"] >= 1, st
    # periodic 只数还在排的那几条——历史里的周期项已经不用再排下一场了
    assert st["periodic"] == len([r for r in storage.list_tasks(status="pending", limit=500)
                                  if r["rule"]]), st

    # 关键词搜指令也搜人名，% 与 _ 当字面量
    assert [r["id"] for r in storage.list_tasks(q="写周报")] == [a]
    assert storage.list_tasks(q="小明"), "人名也搜得到"
    assert storage.list_tasks(q="查无此句") == []
    assert storage.list_tasks(q="%") == [] and storage.list_tasks(q="_") == []

    # 分页：limit/offset 与 count 用同一份条件
    p1 = storage.list_tasks(status=None, limit=1, offset=0)
    p2 = storage.list_tasks(status=None, limit=1, offset=1)
    assert len(p1) == len(p2) == 1 and p1[0]["id"] != p2[0]["id"], (p1, p2)
    assert storage.count_tasks(GROUP) + storage.count_tasks(C2C) == \
        storage.count_tasks(status="pending")
    assert storage.get_task(b)["session_id"] == C2C
    print("OK: 统计口径与筛选分页")


asyncio.run(test_add_and_list())
asyncio.run(test_cancel())
asyncio.run(test_tick_once_and_states())
asyncio.run(test_tick_periodic())
asyncio.run(test_tick_periodic_catch_up())
asyncio.run(test_stats_and_filters())
storage.close()
print("ALL PASS")
