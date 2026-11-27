"""在场感与记忆可用性回归（行为批 A/B/C/D）。

A 活动续期 + 喊名唤醒：群友说话给在线续期；离线时喊名字（不@）也上线。
B 积压回应：上线回读时，@她的 / 提到她名字的和最后一条一起当话头，其余只读。
C 记忆注入：条目带归属/类别/时间或到期，正文放宽截断；主动回合取最近事件。
D 空闲主动回合：默认关；开启后安静够久+有新鲜事件才开一轮，间隔内不重复。
"""
import asyncio
import atexit
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.presence.context import ContextBuilder
from ggbot.core.presence.defaults import INITIATIVE_BLOCK
from ggbot.core.storage import REPLY_NONE
from test_startup_online import Cap, StubLLM, fresh_db, inbound, make_cfg, make_pm

_DB = Path(__file__).resolve().parent / "_presence_behavior_test.db"
atexit.register(lambda: [Path(p).unlink(missing_ok=True)
                         for p in (_DB, str(_DB) + "-wal", str(_DB) + "-shm")])

log = logging.getLogger("ggbot.presence")
cap = Cap()
log.addHandler(cap)
log.setLevel(logging.DEBUG)


async def main():
    # ---------- A1 群友说话给在线续期 ----------
    storage, pm = make_pm({"start_online": False, "wake_on_at_message": False,
                           "activity_extends_online": True, "online_duration_sec": 60}, db=_DB)
    sid = storage.get_or_create_session("group:BEH", "group")
    st = pm.inbound.state_of(sid)
    st.state = "online"
    st.online_deadline = time.monotonic() + 5
    before = st.online_deadline
    await pm.handle_message(inbound("a1", content="群里随便聊一句", key="group:BEH"))
    assert st.online_deadline >= time.monotonic() + 59, "活动应把在线续到一个完整在线时长"
    assert st.online_deadline > before
    storage2, pm2 = make_pm({"start_online": False, "wake_on_at_message": False,
                             "activity_extends_online": False, "online_duration_sec": 60}, db=_DB)
    sid2 = storage2.get_or_create_session("group:BEH2", "group")
    st2 = pm2.inbound.state_of(sid2)
    st2.state = "online"
    st2.online_deadline = time.monotonic() + 5
    b2 = st2.online_deadline
    await pm2.handle_message(inbound("a2", content="群里随便聊一句", key="group:BEH2"))
    assert abs(st2.online_deadline - b2) < 0.5, "关掉活动续期后倒计时不该被抬"
    print("OK 活动续期：群友说话续在线，开关可关")

    # ---------- A2 喊名唤醒 ----------
    storage, pm = make_pm({"start_online": False, "wake_on_name": True,
                           "self_names": "童心然,然然"}, db=_DB)
    sid = storage.get_or_create_session("group:STARTUPT", "group")
    st = pm.inbound.state_of(sid)
    await pm.handle_message(inbound("n1", content="然然在吗"))
    assert st.is_online and st.reason == "wake-on-name"
    assert any("喊名上线" in s for s in cap.lines)
    _, pm_off = make_pm({"start_online": False, "wake_on_name": False}, db=_DB)
    sid_o = pm_off.storage.get_or_create_session("group:STARTUPT", "group")
    st_off = pm_off.inbound.state_of(sid_o)
    await pm_off.handle_message(inbound("n2", content="童心然在吗"))
    assert not st_off.is_online
    _, pm_empty = make_pm({"start_online": False, "self_names": ""}, db=_DB)
    sid_e = pm_empty.storage.get_or_create_session("group:STARTUPT", "group")
    st_e = pm_empty.inbound.state_of(sid_e)
    await pm_empty.handle_message(inbound("n3", content="童心然在吗"))
    assert not st_e.is_online, "名字列表为空应关掉名字行为"
    print("OK 喊名唤醒：离线喊名字上线，开关/空列表可关")

    # ---------- B 积压里冲她来的话也回 ----------
    storage, pm = make_pm({"start_online": False, "wake_on_name": False,
                           "wake_on_at_message": False, "self_names": "童心然"}, db=_DB)
    sid = storage.get_or_create_session("group:BACKLOG", "group")
    for mid, text in (("b1", "今天天气不错"), ("b2", "童心然你觉得呢"), ("b3", "晚安")):
        m = inbound(mid, key="group:BACKLOG", content=text)
        await pm.handle_message(m)
    st = pm.inbound.state_of(sid)
    assert not st.is_online
    await pm.inbound.go_online_with_backlog(st)
    queued = [m["msg_id"] for m in pm.inbound.window(sid)]
    assert queued == ["b2", "b3"], f"冲她来的+最后一条应进窗口，实际 {queued}"
    ro = [r["msg_id"] for r in storage.get_recent_messages(sid, 10)
          if r["reply_state"] == REPLY_NONE]
    assert ro == ["b1"], f"无关那条应只读，实际 {ro}"
    assert any("条积压话头" in s for s in cap.lines)
    await pm.inbound.cancel_window(sid)
    print("OK 积压回应：@/喊名的和最后一条当话头，其余只读")

    # ---------- C 记忆注入带归属与时效 ----------
    class MemStub:
        def __init__(self, hits):
            self.hits = hits

        def search(self, query, limit, sid, min_score, touch):
            return self.hits

    class StoreStub:
        def __init__(self, rows):
            self.rows = rows

        def list_memories(self, session_id=None, limit=10, offset=0, subject=None, kind=None):
            return self.rows

        def get_recent_messages(self, sid, n):
            return []

        def get_archive_cursor(self, sid):
            return 0

    hits = [
        {"content": "喜欢喝奶茶" * 30, "subject": "u9", "type": "profile", "ts": "2026-11-01 10:00:00"},
        {"content": "约好周末开黑", "subject": "", "type": "event", "expires_at": "2026-12-01 00:00:00"},
    ]
    ctx = ContextBuilder(make_cfg({}), StoreStub(hits), StubLLM(), MemStub(hits))
    block = await ctx.memory_block("group:C", "奶茶")
    assert "[u9·档案·2026-11-01]" in block, block
    assert "[事件·到期2026-12-01]" in block, block
    assert len(block.splitlines()[1]) <= 200, "正文应截断在放宽后的上限内"
    digest = ctx.initiative_digest("group:C")
    assert "约好周末开黑" in digest and "[事件·到期2026-12-01]" in digest
    print("OK 记忆注入：归属/类别/时效进方括号，正文放宽截断")

    # ---------- C2 主动回合尾巴 ----------
    asm = await ctx.assemble("group:C", [], overflow=0, initiative=True)
    assert asm.messages[-1]["content"] == INITIATIVE_BLOCK
    print("OK 主动回合：尾巴是主动开口段而非本轮消息")

    # ---------- D 空闲主动回合闸门 ----------
    fresh = [{"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "type": "event", "content": "刚听说的事"}]
    stale = [{"ts": "2020-01-01 00:00:00", "type": "event", "content": "很久的事"}]

    def gate_pm(rows, enabled=True, idle=0.0, gap=0.0):
        _, p = make_pm({"start_online": False, "initiative_enabled": enabled,
                        "initiative_idle_sec": idle, "initiative_gap_sec": gap}, db=_DB)
        p.inbound.storage.list_memories = lambda **kw: rows
        calls = []

        async def fake_init(sid, st=None):
            calls.append(sid)
            return "sent"
        p.inbound.decision.run_initiative = fake_init
        return p, calls

    p, calls = gate_pm(fresh, gap=3600)
    sid = p.storage.get_or_create_session("group:D", "group")
    st = p.inbound.state_of(sid)
    st.state = "offline"
    st.last_active = time.monotonic() - 10
    await p.inbound.tick()
    assert calls == [sid], "开启+安静+新鲜事件应开一轮"
    await p.inbound.tick()
    assert len(calls) == 1, "间隔内不该重复开口"
    p_off, c_off = gate_pm(fresh, enabled=False)
    s_off = p_off.inbound.state_of(p_off.storage.get_or_create_session("group:D", "group"))
    s_off.state = "offline"
    s_off.last_active = time.monotonic() - 10
    await p_off.inbound.tick()
    assert not c_off, "默认关时不该主动开口"
    p_stale, c_stale = gate_pm(stale)
    s_st = p_stale.inbound.state_of(p_stale.storage.get_or_create_session("group:D", "group"))
    s_st.state = "offline"
    s_st.last_active = time.monotonic() - 10
    await p_stale.inbound.tick()
    assert not c_stale, "没有新鲜事件不该没话找话"
    p_on, c_on = gate_pm(fresh)
    s_on = p_on.inbound.state_of(p_on.storage.get_or_create_session("group:D", "group"))
    s_on.state = "online"
    s_on.online_deadline = time.monotonic() + 999
    s_on.last_active = time.monotonic() - 10
    await p_on.inbound.tick()
    assert not c_on, "在线时不走主动回合"
    print("OK 主动回合闸门：默认关/间隔/新鲜事件/在线 四道闸")

    # ---------- D2 run_initiative 结果口径 ----------
    import ggbot.core.presence.decision as dec_mod
    _, p = make_pm({"proactive_enabled": False}, db=_DB)
    sid = p.storage.get_or_create_session("group:D2", "group")
    assert await p.decision.run_initiative(sid) == "blocked", "主动闸门关应 blocked"
    _, p2 = make_pm({"proactive_enabled": True}, db=_DB)
    sid2 = p2.storage.get_or_create_session("group:D2", "group")

    async def fake_loop(llm, ex, messages, ctx, base_len=0, **kw):
        ctx["sent_any"] = True
    orig = dec_mod.agent_loop
    dec_mod.agent_loop = fake_loop
    try:
        assert await p2.decision.run_initiative(sid2) == "sent"
    finally:
        dec_mod.agent_loop = orig
    print("OK 主动回合结果：blocked / sent 口径与任务回合一致")

    print("\n[PASS] test_presence_behavior 全部断言通过")


if __name__ == "__main__":
    asyncio.run(main())