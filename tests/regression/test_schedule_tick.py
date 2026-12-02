"""日程工具三件套与巡检循环的回归：排、查、取消、到点跑一轮、周期滚动、错过处置（全离线，不碰 QQ）。

时间语法本身在 test_schedule_rule.py 里盯，这里盯工具侧的校验与状态流转：
- 载荷是 content/action：到点交给 run_schedule 跑一个完整回合，不是念台词
- 一场跑完按状态落定：sent / silence 都算跑过；blocked 留着下一轮重试；
  error / denied 记一次失败，连着失败到 max_failures 才置 failed 退场
- 周期：跑完一场把到期推到下一场，状态仍是 pending，排满 times 场才置 done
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
from tool.schedule.schedule import DEFAULT_CONFIG, Schedules

ROOT = Path(__file__).resolve().parent / "_schedule_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)

storage = Storage(ROOT / "ggbot.db")
GROUP = "group:g_test"
C2C = "c2c:u_test"


def add(sid, content, *, rule="", times=1, due=None, wake=True, action=None,
        owner="u_alice", owner_name="小明"):
    due = int(time.time()) + 3600 if due is None else int(due)
    return storage.add_schedule(
        "task", "user", content, due, due, None, "session", sid,
        owner, owner_name, action or content, rule, times, wake, "public", "user")


def get(rid):
    return storage.get_schedule(rid)


def count(sid=None, status="pending"):
    return storage.count_schedules(sid, status, "task")


class FakeRT:
    """只给 Schedules 用到的两样东西：存储 + 一份 schedule 配置。"""

    def __init__(self, **over):
        self.storage = storage
        self.over = over

    def load_config(self, name, defaults=None):
        assert name == "schedule", name
        return {**(defaults or DEFAULT_CONFIG), **self.over}


def actor(oid="u_alice", name="小明", level=4):
    return {"actor": {"openid": oid, "name": name, "level": level}, "session_id": GROUP}


class Runner:
    """顶替 presence.run_schedule：记下每次拿到的是哪条日程，并按脚本返回状态。"""

    def __init__(self, *states):
        self.calls = []
        self.states = list(states) or ["sent"]

    async def __call__(self, sid, row):
        self.calls.append((sid, row["id"], row["content"]))
        state = self.states[0] if len(self.states) == 1 else self.states.pop(0)
        return state


def midnight_ts() -> int:
    d = datetime.now()
    return int(datetime(d.year, d.month, d.day).timestamp())


async def test_add_and_list():
    storage.get_or_create_session(GROUP, "group")
    storage.add_message(GROUP, "user", "oid_ming", "早上好", sender_name="小刚")
    schedules = Schedules(FakeRT())

    out = await schedules.add({"when": "+1h", "what": "查一下今天的天气，有雨就提醒带伞"}, actor())
    assert out["ok"] and out["repeat"] == "一次性" and out["times"] == 1, out
    assert "跑一轮" in out["note"], out
    row = get(out["id"])
    assert row["status"] == "pending" and row["owner"] == "u_alice", row
    assert row["repeat"] == "" and row["times"] == 1 and row["fired_count"] == 0, row
    assert row["content"].startswith("查一下今天的天气"), row
    assert abs(row["due_ts"] - (time.time() + 3600)) < 5, row

    # 周期：daily + times=3，第一次到期就是 when 算出来的那一格
    out = await schedules.add({"when": "18:00", "what": "看看这个网页有没有变化，变了就报",
                               "repeat": "daily", "times": 3}, actor())
    assert out["ok"] and out["repeat"] == "每天" and out["times"] == 3, out
    assert "排 3 场" in out["note"], out
    periodic_id = out["id"]
    row = get(periodic_id)
    assert row["repeat"] == "daily" and row["times"] == 3, row
    assert datetime.fromtimestamp(row["due_ts"]).strftime("%H:%M") == "18:00", row

    # times=0（或不填）= 一直排到被取消
    out = await schedules.add({"when": "09:00", "what": "报一下昨天的数据",
                               "repeat": "weekdays"}, actor())
    assert out["ok"] and out["times"] == 0 and "一直排到被取消" in out["note"], out
    assert get(out["id"])["repeat"] == "weekdays"
    unlimited_id = out["id"]

    # 间隔轮询：盯变化用的 every:，同样要跑模型，所以有下限
    out = await schedules.add({"when": "+1h", "what": "抓一次首页", "repeat": "every:30m"},
                              actor())
    assert out["ok"] and out["repeat"] == "每30分", out
    every_id = out["id"]
    tight = Schedules(FakeRT(min_interval_sec=3600))
    out = await tight.add({"when": "+1h", "what": "抓一次首页", "repeat": "every:30m"},
                          actor())
    assert not out["ok"] and "间隔太短" in out["error"], out
    assert "1小时" in out["error"], out

    # 知会谁写在正文里，不再是单独一栏：回执与库行里都没有通知对象
    out = await schedules.add({"when": "+10m", "what": "把结果 @小刚 说一下"}, actor())
    assert out["ok"] and "who" not in out, out
    row = get(out["id"])
    assert "notify" not in row and "notify_name" not in row, row

    out = await schedules.add({"when": "+10m", "what": "   "}, actor())
    assert not out["ok"] and "what" in out["error"], out
    out = await schedules.add({"when": "2020-01-01 08:00", "what": "开会"}, actor())
    assert not out["ok"] and "已经过去" in out["error"], out
    out = await schedules.add({"when": "+400d", "what": "开会"}, actor())
    assert not out["ok"] and "最远" in out["error"], out
    out = await schedules.add({"when": "+5m", "what": "很长" * 300}, actor())
    assert not out["ok"] and "太长" in out["error"], out

    # repeat 只认固定说法；times 只在填了 repeat 时生效
    out = await schedules.add({"when": "+1h", "what": "开会", "repeat": "瞎写"}, actor())
    assert not out["ok"] and "repeat" in out["error"], out
    out = await schedules.add({"when": "+1h", "what": "开会", "times": "五",
                               "repeat": "daily"}, actor())
    assert not out["ok"] and "times" in out["error"], out
    out = await schedules.add({"when": "+1h", "what": "开会", "repeat": "daily",
                               "times": -1}, actor())
    assert not out["ok"] and "负数" in out["error"], out
    capped = Schedules(FakeRT(max_repeat_times=5))
    out = await capped.add({"when": "+1h", "what": "开会", "repeat": "daily",
                            "times": 60}, actor())
    assert not out["ok"] and "最多排 5 场" in out["error"], out
    # 一次性项填 times 不管用，仍然只跑一场
    out = await schedules.add({"when": "+1h", "what": "给绿萝浇水", "times": 9}, actor())
    assert out["ok"] and get(out["id"])["times"] == 1, out

    lim = Schedules(FakeRT(max_pending=count(GROUP)))
    out = await lim.add({"when": "+5m", "what": "再多一条"}, actor())
    assert not out["ok"] and "已挂着" in out["error"] and "schedule_del" in out["error"], out

    listed = await schedules.list_rows({}, actor())
    assert listed["total"] == count(GROUP), listed
    mine = next(x for x in listed["items"] if x["id"] == periodic_id)
    assert mine["repeat"] == "每天" and mine["runs"] == "0/3", mine
    assert mine["what"].startswith("看看这个网页"), mine
    free = next(x for x in listed["items"] if x["id"] == unlimited_id)
    assert free["runs"] == "0", "不限场数的周期项别写成 0/1，看着像只排一场"
    gap = next(x for x in listed["items"] if x["id"] == every_id)
    assert gap["repeat"] == "每30分", gap
    once = next(x for x in listed["items"] if x["what"].startswith("查一下今天的天气"))
    assert once["repeat"] == "一次性" and once["runs"] == "", once
    assert listed["items"][0]["due"] <= listed["items"][-1]["due"], "待触发按到期时间从近到远"

    # 历史要看就得明说 all；填别的词仍当 pending
    assert (await schedules.list_rows({"status": "瞎填"}, actor()))["total"] == listed["total"]
    print("OK: 排日程的校验、周期字段与列表口径")


async def test_cancel():
    schedules = Schedules(FakeRT())
    mine = await schedules.add({"when": "+1h", "what": "提醒我出门拿快递"}, actor(oid="u_alice", name="小明"))
    other = await schedules.add({"when": "+1h", "what": "提醒大伟接孩子"},
                                actor(oid="u_bob", name="大伟"))

    out = await schedules.cancel({"id": "999999"}, actor(oid="u_alice"))
    assert not out["ok"] and "不是本会话待触发" in out["error"], out
    out = await schedules.cancel({"id": str(other["id"])}, actor(oid="u_alice"))
    assert not out["ok"] and "只能取消" in out["error"], out
    out = await schedules.cancel({"id": str(other["id"])}, actor(oid="u_bob", name="大伟"))
    assert out["ok"] and out["cancelled"] == other["id"], out
    assert get(other["id"])["status"] == "cancelled"

    # 归属（L5）可以替别人停；心腹（L4）不行
    boss = await schedules.add({"when": "+1h", "what": "归属替别人停一条"},
                               actor(oid="u_carol", name="小红"))
    out = await schedules.cancel({"id": str(boss["id"])}, actor(oid="u_alice", level=5))
    assert out["ok"] and out["cancelled"] == boss["id"], out

    # 关键词：唯一命中就取消，对上多条时报编号列表、不猜
    add(GROUP, "交周报，写完顺手查一下天气", due=int(time.time()) + 900)
    add(GROUP, "交材料给财务", due=int(time.time()) + 950)
    out = await schedules.cancel({"id": "交"}, actor(oid="u_alice"))
    assert not out["ok"] and "对上" in out["error"] and "周报" in out["error"], out
    out = await schedules.cancel({"id": "查无此事"}, actor(oid="u_alice"))
    assert not out["ok"] and "schedule_list" in out["error"], out
    out = await schedules.cancel({"id": "拿快递"}, actor(oid="u_alice"))
    assert out["ok"] and out["cancelled"] == mine["id"], out

    # 取消周期项 = 取消整条，并说清已经跑过几场
    rid = add(GROUP, "每天交日报", rule="daily", times=10, due=int(time.time()) + 3600)
    storage.reschedule_schedule(rid, int(time.time()) + 7200, "2026-01-01 09:00:00")
    out = await schedules.cancel({"id": str(rid)}, actor(oid="u_alice"))
    assert out["ok"] and out["repeat"] == "每天" and "已跑过 1 场" in out["note"], out
    assert get(rid)["status"] == "cancelled"
    print("OK: 取消按编号，周期项一次取消整条")


async def test_tick_once_and_states():
    """五种结果状态各走各的路：跑了的落定，拦住的留着，失败的记账。"""
    ran = Runner("sent")
    schedules = Schedules(FakeRT(), run_schedule=ran)
    rid = add(GROUP, "查一下开奖号码，@小刚 告诉他", due=int(time.time()) - 60)
    assert await schedules.tick() == 1
    assert ran.calls == [(GROUP, rid, "查一下开奖号码，@小刚 告诉他")], ran.calls
    row = get(rid)
    assert row["status"] == "done" and row["fired_count"] == 1, row
    assert row["last_fired_at"], row

    # 模型判断没什么可说：这一场照样算跑过，只是没发东西
    quiet = Runner("silence")
    sid = add(C2C, "查一下有没有新回复", due=int(time.time()) - 10)
    assert await Schedules(FakeRT(), run_schedule=quiet).tick() == 1
    assert get(sid)["status"] == "done", "沉默也算跑完这一场"

    # 超宽限的一次性：置 expired，根本不跑这一场
    late = Runner("sent")
    grace = Schedules(FakeRT(miss_grace_sec=300), run_schedule=late)
    xid = add(GROUP, "迟到的日程", due=int(time.time()) - 3600)
    assert await grace.tick() == 0 and not late.calls, "超过宽限不补跑"
    assert get(xid)["status"] == "expired"

    # 频控拦住（blocked）：留在 pending，不记失败，下一轮再试
    stuck = Runner("blocked", "sent")
    blocked = Schedules(FakeRT(), run_schedule=stuck)
    fid = add(GROUP, "再试一次", due=int(time.time()) - 5)
    assert await blocked.tick() == 0
    row = get(fid)
    assert row["status"] == "pending" and row["fail_count"] == 0, row
    assert await blocked.tick() == 1
    assert get(fid)["status"] == "done", "拦不住的那场留给下一轮"

    # 报错（error）与创建者被降为禁止（denied）：各记一次失败，到上限才置 failed
    broken = Runner("error", "denied", "error")
    failing = Schedules(FakeRT(max_failures=3), run_schedule=broken)
    bid = add(GROUP, "总是跑不成", due=int(time.time()) - 5)
    for i in (1, 2):
        assert await failing.tick() == 0, "失败不算跑完一场"
        row = get(bid)
        assert row["status"] == "pending" and row["fail_count"] == i, row
        assert row["last_error"], row
    assert await failing.tick() == 0
    row = get(bid)
    assert row["status"] == "failed" and row["fail_count"] == 3, row
    assert "模型请求" in row["last_error"] or "权限" in row["last_error"], row
    assert await failing.tick() == 0, "已退场的行不再被巡检捞起来"

    # 工具侧的实例（没挂 run_schedule）不触发
    assert await Schedules(FakeRT()).tick() == 0
    print("OK: sent/silence 算跑完，blocked 重试，error/denied 记失败到退场")


async def test_tick_periodic():
    ran = Runner("sent")
    schedules = Schedules(FakeRT(miss_grace_sec=3600), run_schedule=ran)
    due = int(time.time()) - 30
    rid = add(GROUP, "打卡", rule="daily", times=3, due=due)
    assert await schedules.tick() == 1
    row = get(rid)
    assert row["status"] == "pending", "周期项跑完一场还在排"
    assert row["fired_count"] == 1 and row["last_fired_at"], row
    assert row["due_ts"] == due + 86400, (row["due_ts"], due)  # 下一场从原来那一格推，不跟当前钟点
    assert row["times"] == 3

    # 排满 3 场才置 done：把到期一次次拉回过去，让巡检连着兑现
    for i in (2, 3):
        storage.skip_schedule(rid, int(time.time()) - 30)
        assert await schedules.tick() == 1
        assert get(rid)["fired_count"] == i, get(rid)
    assert get(rid)["status"] == "done", "排满场次后置 done 退场"
    assert len(ran.calls) == 3, ran.calls

    # 不填 times（0）就一直排着，只有取消才停
    rid2 = add(GROUP, "喝水", rule="daily", times=0, due=int(time.time()) - 20)
    await schedules.tick()
    assert get(rid2)["status"] == "pending", get(rid2)
    assert await schedules.tick() == 0, "下一场还没到，不该连着跑"

    # every: 按间隔推进，不是一天一格
    due3 = int(time.time()) - 60
    rid3 = add(GROUP, "盯一下有没有更新", rule="every:30m", times=0, due=due3)
    assert await schedules.tick() == 1
    assert get(rid3)["due_ts"] == due3 + 1800, get(rid3)

    # 跑成一场就把失败计数清零：之前失败过两次不算连着失败
    rid4 = add(GROUP, "先失败后成功", rule="every:1h", times=0, due=int(time.time()) - 30)
    storage.fail_schedule(rid4, "模型请求或工具报错（详情见日志）", 5)
    storage.fail_schedule(rid4, "模型请求或工具报错（详情见日志）", 5)
    assert get(rid4)["fail_count"] == 2
    storage.update_schedule(rid4, int(time.time()) - 30, "先失败后成功")  # 重排，计数清零
    storage.fail_schedule(rid4, "模型请求或工具报错（详情见日志）", 5)
    assert get(rid4)["fail_count"] == 1
    good = Runner("sent")
    assert await Schedules(FakeRT(), run_schedule=good).tick() == 1
    row = get(rid4)
    assert row["fail_count"] == 0 and row["last_error"] is None, row
    print("OK: 周期项逐场滚动、排满才退场、跑成一场就清零失败")


async def test_tick_periodic_catch_up():
    """长期停机后错过的周期项：跳过没赶上的场次，不算跑过，也不整条作废。"""
    ran = Runner("sent")
    schedules = Schedules(FakeRT(miss_grace_sec=300), run_schedule=ran)
    missed = int(time.time()) - 5 * 86400  # 五天没开机，daily 错过了五场
    rid = add(GROUP, "晨读", rule="daily", times=0, due=missed)
    assert await schedules.tick() == 0 and not ran.calls, "错过宽限的那场不补跑"
    row = get(rid)
    assert row["status"] == "pending" and row["fired_count"] == 0, row
    assert row["due_ts"] > time.time(), row["due_ts"]
    # 跳过之后下一场落在将来；等它到点（这里手工拉回宽限内）照常跑，且这才算第一场
    storage.skip_schedule(rid, int(time.time()) - 10)
    assert await schedules.tick() == 1
    assert get(rid)["fired_count"] == 1, get(rid)

    # 一次性错过宽限就是 expired，和周期项走的是两条路
    xid = add(GROUP, "早就过了", due=int(time.time()) - 5 * 86400)
    assert await schedules.tick() == 0
    assert get(xid)["status"] == "expired"
    print("OK: 错过的周期项跳过场次继续排，一次性直接过期")


async def test_stats_and_filters():
    now = int(time.time())
    a = add(GROUP, "写周报", due=now + 7200)
    b = add(C2C, "该交稿了", due=now - 120)

    st = storage.schedule_stats(now, midnight_ts())
    assert st["total"] == (st["pending"] + st["done"] + st["cancelled"]
                           + st["expired"] + st["failed"]), st
    assert st["pending"] == count(status="pending"), st
    assert st["overdue"] >= 1, st
    # periodic 只数还在排的那几条——历史里的周期项已经不用再排下一场了
    assert st["periodic"] == len([r for r in storage.list_schedules(status="pending", limit=500)
                                  if r["repeat"]]), st

    # 关键词搜正文也搜人名，% 与 _ 当字面量
    assert [r["id"] for r in storage.list_schedules(q="写周报")] == [a]
    assert storage.list_schedules(q="小明"), "人名也搜得到"
    assert storage.list_schedules(q="查无此句") == []
    assert storage.list_schedules(q="%") == [] and storage.list_schedules(q="_") == []

    # 分页：limit/offset 与 count 用同一份条件
    p1 = storage.list_schedules(status=None, limit=1, offset=0)
    p2 = storage.list_schedules(status=None, limit=1, offset=1)
    assert len(p1) == len(p2) == 1 and p1[0]["id"] != p2[0]["id"], (p1, p2)
    assert storage.count_schedules(GROUP) + storage.count_schedules(C2C) == \
        storage.count_schedules(status="pending")
    assert get(b)["session_id"] == C2C
    print("OK: 统计口径与筛选分页")


asyncio.run(test_add_and_list())
asyncio.run(test_cancel())
asyncio.run(test_tick_once_and_states())
asyncio.run(test_tick_periodic())
asyncio.run(test_tick_periodic_catch_up())
asyncio.run(test_stats_and_filters())
storage.close()
print("ALL PASS")
