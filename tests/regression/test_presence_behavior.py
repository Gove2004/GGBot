"""在场感回退后的行为回归：只保留喊名唤醒与记忆注入元信息。

- 活动续期已回退：群友说话不再抬在线倒计时（续期仍只挂「自己发出去」）；
- 积压多话头已回退：自然上线只把最后一条当话头，其余只读；
- 空闲主动开口已回退：决策层/入站不再有主动回合入口，配置白名单不再含相关键；
- 喊名唤醒保留：离线喊名字（不@）上线；
- 记忆注入保留归属/类别/时效元信息与 160 字截断，且只有一条注入路径。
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

from ggbot.core.config import ALLOWED_SETTINGS
from ggbot.core.presence.context import ContextBuilder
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
    # ---------- 活动续期已回退：群友说话不抬在线倒计时 ----------
    storage, pm = make_pm({"start_online": False, "wake_on_at_message": False,
                           "online_duration_sec": 60}, db=_DB)
    sid = storage.get_or_create_session("group:BEH", "group")
    st = pm.inbound.state_of(sid)
    st.state = "online"
    st.online_deadline = time.monotonic() + 5
    before = st.online_deadline
    await pm.handle_message(inbound("a1", content="群里随便聊一句", key="group:BEH"))
    assert abs(st.online_deadline - before) < 0.5, "回退后群友说话不该抬在线倒计时"
    assert not hasattr(st, "on_message"), "state.on_message 应已删除"
    print("OK 活动续期回退：群友说话不续在线")

    # ---------- 喊名唤醒保留 ----------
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
    print("OK 喊名唤醒保留：离线喊名字上线，开关/空列表可关")

    # ---------- 积压多话头已回退：只回最后一条 ----------
    storage, pm = make_pm({"start_online": False, "wake_on_name": False,
                           "wake_on_at_message": False, "self_names": "童心然"}, db=_DB)
    sid = storage.get_or_create_session("group:BACKLOG", "group")
    for mid, text in (("b1", "今天天气不错"), ("b2", "童心然你觉得呢"), ("b3", "晚安")):
        await pm.handle_message(inbound(mid, key="group:BACKLOG", content=text))
    st = pm.inbound.state_of(sid)
    assert not st.is_online
    await pm.inbound.go_online_with_backlog(st)
    queued = [m["msg_id"] for m in pm.inbound.window(sid)]
    assert queued == ["b3"], f"回退后只回最后一条，实际 {queued}"
    ro = [r["msg_id"] for r in storage.get_recent_messages(sid, 10)
          if r["reply_state"] == REPLY_NONE]
    assert ro == ["b1", "b2"], f"其余应只读，实际 {ro}"
    assert any("上线带上最后一条积压" in s for s in cap.lines)
    await pm.inbound.cancel_window(sid)
    print("OK 积压回退：只回最后一条，其余只读")

    # ---------- 记忆注入保留元信息，且只有一条路径 ----------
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

        def get_global_cursor(self):
            return 0

        def get_recent_messages_global(self, limit=1024, after_id=0):
            return []

    hits = [
        {"content": "喜欢喝奶茶" * 30, "subject": "u9", "type": "profile", "ts": "2026-11-01 10:00:00"},
        {"content": "约好周末开黑", "subject": "", "type": "event", "expires_at": "2026-12-01 00:00:00"},
    ]
    ctx = ContextBuilder(make_cfg({}), StoreStub(hits), StubLLM(), MemStub(hits))
    block = await ctx.memory_block("group:C", "奶茶")
    assert "[u9·档案·2026-11-01]" in block, block
    assert "[事件·到期2026-12-01]" in block, block
    assert len(block.splitlines()[1]) <= 200, "正文应截断在放宽后的上限内"
    assert not hasattr(ctx, "initiative_digest"), "主动回合的记忆分支应已删除"
    asm = await ctx.assemble("group:C", [{"sender": "u9", "sender_name": "小星", "content": "在吗"}],
                             overflow=0)
    assert asm.messages[-1]["content"].startswith("你收到了一条新消息")
    print("OK 记忆整合：元信息保留，注入只留 memory_block 一条路径")

    # ---------- 空闲主动开口已回退 ----------
    _, p = make_pm({}, db=_DB)
    assert not hasattr(p.decision, "run_initiative"), "决策层主动回合应已删除"
    assert not hasattr(p.inbound, "_maybe_initiative"), "入站主动巡检应已删除"
    for key in ("behavior.presence.activity_extends_online",
                "behavior.presence.initiative_enabled",
                "behavior.presence.initiative_idle_sec",
                "behavior.presence.initiative_gap_sec"):
        assert key not in ALLOWED_SETTINGS, f"{key} 应已移出白名单"
    assert "behavior.presence.self_names" in ALLOWED_SETTINGS
    assert "behavior.presence.wake_on_name" in ALLOWED_SETTINGS
    print("OK 主动开口回退：入口与配置键均已移除，喊名两键保留")

    print("\n[PASS] test_presence_behavior 全部断言通过")


if __name__ == "__main__":
    asyncio.run(main())