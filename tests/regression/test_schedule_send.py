"""端到端一条线：日程到点 → presence.run_schedule → 上下文组装 → 模型那一轮（这里换成脚本）
→ 工具真被执行 → 出站走被动优先，回满才主动发。

用真 Storage / Outbox / Outbound / ToolExecutor / PresenceManager，只把 QQ 网关换成记调用参数的假 bot、
把 agent 循环换成脚本（离线可跑）。这条线要盯的是 v3.4 的卖点：**到点跑的是完整的一轮，
要查要比会真的调用工具**，不是把存好的台词原样发出去。
"""
import asyncio
import atexit
import shutil
import sys
import time
from datetime import datetime
from itertools import count
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8")

import ggbot.core.presence.decision as decision_mod
from ggbot.core.presence import PresenceManager
from ggbot.core.storage import Storage
from test_startup_online import FakeBot, StubLLM, make_cfg
from tool import ToolExecutor
from tool.schedule.schedule import Schedules

ROOT = Path(__file__).resolve().parent / "_schedule_send_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)
SID = "group:g_send"
_seq = count()


def ts(offset_sec: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + offset_sec))


class Env:
    """一套真链路：临时工具目录（不碰本地 dev 配置）+ 假 bot + 真执行器与 presence。

    每个实例一份库：巡检扫的是整表的到期日程，共用一份库会串到别人排的那一场。
    """

    def __init__(self, **presence):
        self.bot = FakeBot()
        self.storage = Storage(ROOT / f"db{next(_seq)}.db")
        cfg = make_cfg({"online_duration_sec": 60, "offline_interval_sec": 600, **presence},
                       reply={"segment_gap_sec": 0})
        cfg.tool_dir = ROOT / "tool"
        self.executor = ToolExecutor(cfg, self.storage, None, self.bot)
        self.pm = PresenceManager(cfg, self.storage, StubLLM(), self.executor,
                                  bot=self.bot, memory=None)
        self.schedules = Schedules(self.executor.rt, run_schedule=self.pm.run_schedule)
        self.storage.get_or_create_session(SID, "group")
        # 这条链路测的是「日程到点能真跑 L2 工具、但排日程仍被 L4 挡住」；
        # 陌生人默认已收到 1，这里的固定成员显式给到 2，别让它被默认值变化带跑。
        self.storage.set_actor("u_alice", 2, name="小明", note="test fixture")

    def close(self):
        self.storage.close()

    def add(self, content, *, ago=1, rule="", times=0, owner="u_alice"):
        due = int(time.time()) - ago
        return self.storage.add_schedule(
            "task", "user", content, due, due, None, "session", SID,
            owner, "小明", content, rule, times, True, "public", "user")

    def in_window(self, msg_id, *, oid="oid_ming", name="小刚"):
        """群里刚有人说过一句话：它的 msg_id 在窗口内可以用来被动回复。"""
        self.storage.add_message(SID, "user", oid, "帮我盯一下价格", msg_id=msg_id,
                                 event_id="e_" + msg_id, passive_ok=True, sender_name=name)


class Scripted:
    """顶替 agent_loop：按脚本调工具、发正文、或干脆什么都不做（沉默）。"""

    def __init__(self, steps):
        self.steps = steps
        self.tails = []
        self.actors = []
        self.results = []

    def __call__(self, llm, executor, messages, ctx, max_rounds=6, base_len=None):
        self.tails.append(messages[-1]["content"])
        self.actors.append(dict(ctx.get("actor") or {}))

        async def run():
            for kind, *rest in self.steps:
                if kind == "tool":
                    name, args = rest
                    self.results.append(await executor.execute(name, args, ctx))
                elif kind == "send":
                    await executor.outbound.send(ctx, rest[0])
                elif kind == "boom":
                    raise RuntimeError("模型那一轮炸了")
            return None

        return run()


def patched(script):
    """这一场的模型那一轮由脚本代跑，出了 with 换回真的。"""
    orig = decision_mod.agent_loop
    decision_mod.agent_loop = script

    class Restore:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            decision_mod.agent_loop = orig
            return False

    return Restore()


async def test_tools_really_run():
    env = Env()
    env.in_window("m1")
    key = f"网站价格:{datetime.now():%Y-%m-%d}"
    rid = env.add("查 https://example.com 的价格，存下来再告诉小刚")
    script = Scripted([
        ("tool", "kv_set", {"key": key, "value": "12"}),
        ("tool", "kv_get", {"key": key}),
        ("tool", "schedule_add", {"when": "+1h", "what": "再看一眼"}),
        ("send", "今天的价是 12，@小刚 跟昨天比涨了 1"),
    ])
    with patched(script):
        assert await env.schedules.tick() == 1
    # 尾注是日程，不是群友消息：带编号与正文，没有「通知对象」那一栏
    tail = script.tails[0]
    assert "【日程到点】" in tail and "查 https://example.com 的价格" in tail, tail
    assert f"日程 #{rid}" in tail and "通知对象" not in tail, tail
    assert script.results[0]["ok"] is True, script.results[0]
    assert script.results[1]["found"] is True and script.results[1]["value"] == "12", \
        script.results[1]
    # 排日程本身要 L4：这一轮的身份是当初排日程的 u_alice（默认 2 级），所以挡得住
    assert script.results[2]["ok"] is False and "权限不足" in script.results[2]["error"], \
        script.results[2]
    assert script.actors[0]["openid"] == "u_alice", script.actors[0]
    # @昵称 由出站换成官方标记，入库与发出去的是同一句话
    assert env.bot.sent[0]["msg_id"] == "m1" and env.bot.sent[0]["seq"] == 1, env.bot.sent
    assert env.bot.sent[0]["wire"] == \
        '今天的价是 12，<qqbot-at-user id="oid_ming" /> 跟昨天比涨了 1', env.bot.sent
    assert env.bot.sent[0]["display"] == "今天的价是 12，@小刚 跟昨天比涨了 1", env.bot.sent
    assert env.storage.get_schedule(rid)["status"] == "done"
    roles = [m["role"] for m in env.storage.get_recent_messages(SID, 10)]
    assert "assistant" in roles, roles
    assert [(s["via"], s["msg_id"], s["msg_seq"]) for s in env.storage.recent_sends(SID)] == \
        [("passive", "m1", 1)], env.storage.recent_sends(SID)
    # 数据真的留下来了：换一次调用（相当于下一场，甚至重启进程之后）还读得到
    back = await env.executor.execute(
        "kv_get", {"key": key},
        {"session_id": SID, "actor": {"openid": "u_alice", "name": "小明", "level": 2}})
    assert back["found"] is True and back["value"] == "12", back
    env.close()
    print("OK: 到点跑完整的一轮，工具真执行，正文走被动锚点并带上 @")


async def test_kv_persists_across_turns():
    """两场之间靠 kv 接力：第一场存的，第二场读得到——汇报增量就靠这条。"""
    env = Env()
    env.in_window("m0")
    key = f"网站价格:{datetime.now():%Y-%m-%d}"
    rid1 = env.add("查一次价格并存进 kv")
    with patched(Scripted([("tool", "kv_set", {"key": key, "value": "10"}),
                           ("send", "今天 10 块")])):
        await env.schedules.tick()
    rid2 = env.add("跟 kv 里上次比一比")
    s2 = Scripted([("tool", "kv_get", {"key": key}), ("send", "比上次涨了 2 块")])
    with patched(s2):
        await env.schedules.tick()
    assert s2.results[0]["found"] is True and s2.results[0]["value"] == "10", s2.results[0]
    assert env.storage.get_schedule(rid1)["status"] == "done"
    assert env.storage.get_schedule(rid2)["status"] == "done"
    env.close()
    print("OK: 上一场存的值下一场读得到")


async def test_silence_blocked_error_denied():
    """四种不发消息的收尾各走各的路：silence 算跑过，blocked/error/denied 不占场次。"""
    # silence：模型跑完了但判断没什么可说
    env = Env()
    env.in_window("s1")
    rid = env.add("价格没变就别吵")
    with patched(Scripted([("tool", "kv_get", {"key": "网站价格"})])):
        assert await env.schedules.tick() == 1
    assert not env.bot.sent, env.bot.sent
    assert env.storage.get_schedule(rid)["status"] == "done", "沉默也算跑完这一场"

    # blocked：锚点回满 + 主动关掉 → 这一场什么都没做，留在 pending
    env2 = Env(proactive_enabled=False)
    env2.in_window("b1")
    env2.storage.save_reply_anchor(SID, "b1", event_id="e_b1", scene="group",
                                   next_seq=9, expires_at=ts(300))
    brid = env2.add("涨了就报")
    boom = Scripted([("send", "不该发出去")])
    with patched(boom):
        assert await env2.schedules.tick() == 0
    assert boom.tails == [] and not env2.bot.sent, (boom.tails, env2.bot.sent)
    row = env2.storage.get_schedule(brid)
    assert row["status"] == "pending" and row["fail_count"] == 0, row

    # error：那一轮直接炸 → 记一次失败，仍是 pending
    env3 = Env()
    env3.in_window("x1")
    xrid = env3.add("查一下")
    with patched(Scripted([("boom",)])):
        assert await env3.schedules.tick() == 0
    row = env3.storage.get_schedule(xrid)
    assert row["status"] == "pending" and row["fail_count"] == 1, row
    assert "模型请求" in row["last_error"], row

    # denied：创建者被降为禁止 → 记失败，且不进模型那一轮
    env4 = Env()
    env4.storage.set_actor("u_banned", 0, name="已被禁止的人")
    env4.in_window("d1")
    drid = env4.add("查一下", owner="u_banned")
    never = Scripted([("send", "不该跑")])
    with patched(never):
        assert await env4.schedules.tick() == 0
    assert never.tails == [] and not env4.bot.sent, (never.tails, env4.bot.sent)
    row = env4.storage.get_schedule(drid)
    assert row["fail_count"] == 1 and "权限" in row["last_error"], row
    for e in (env, env2, env3, env4):
        e.close()
    print("OK: silence 算跑完，blocked/error/denied 各按失败口径落账")


async def test_periodic_uses_real_loop():
    """周期项在真链路上滚动：跑完一场推下一场，状态仍是 pending。"""
    env = Env()
    env.in_window("p1")
    due = int(time.time()) - 30
    rid = env.storage.add_schedule(
        "task", "user", "每天 18 点查一次价格", due, due, None, "session", SID,
        "u_alice", "小明", "每天 18 点查一次价格", "daily", 0, True, "public", "user")
    with patched(Scripted([("tool", "kv_set", {"key": "网站价格:last", "value": "9"}),
                           ("send", "今天 9 块")])):
        assert await env.schedules.tick() == 1
    row = env.storage.get_schedule(rid)
    assert row["status"] == "pending" and row["fired_count"] == 1, row
    assert row["due_ts"] == due + 86400, (row["due_ts"], due)
    assert env.bot.sent[-1]["display"] == "今天 9 块", env.bot.sent
    env.close()
    print("OK: 周期项在真链路上跑完一场并推下一场")


async def main():
    await test_tools_really_run()
    await test_kv_persists_across_turns()
    await test_silence_blocked_error_denied()
    await test_periodic_uses_real_loop()
    print("[PASS] schedule_send  日程端到端跑完整回合：工具真执行、结果按状态落账")


asyncio.run(main())
print("ALL PASS")
