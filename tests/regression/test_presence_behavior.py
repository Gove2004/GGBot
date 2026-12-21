"""在场行为回归（全局在线窗口模型）：

- 群友普通说话不抬在线倒计时（续期只挂「自己完成一场回复」）；
- 普通消息只入库进积压，开窗后由消费者整批读取，不再只挑最后一条；
- 喊名唤醒保留：离线喊名字（不@）开窗；开关/空列表可关；
- 空闲主动开口已回退：决策层/入站不再有主动回合入口，配置白名单不再含相关键；
- legacy 双模式已移除：mode/start_online/renew_* 等键不在白名单；
- 相关记忆按本轮内容自动注入几条（弱模型不主动调 memory_search）；历史与实时消息为 `会话|用户|消息`，不注入时间前缀。
- 逐会话在场读数诚实：panel_rows 只报本会话活动（积压/优先级/上次轮到多久），不复制全局窗口态；全局窗口态与倒计时只在 status 顶层。
"""
import asyncio
import atexit
import gc
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.config import ALLOWED_SETTINGS
from ggbot.core.presence.context import ContextBuilder
from test_startup_online import (Cap, StubLLM, close_all, fresh_db, inbound, make_cfg,
                                 make_pm)

_DB = Path(__file__).resolve().parent / "_presence_behavior_test.db"


def _purge():
    """连接是每线程常驻的，所以收尾要显式关掉用例建过的每一只 Storage。"""
    close_all()
    gc.collect()
    for p in (_DB, str(_DB) + "-wal", str(_DB) + "-shm"):
        Path(p).unlink(missing_ok=True)


atexit.register(_purge)

log = logging.getLogger("ggbot.presence")
cap = Cap()
log.addHandler(cap)
log.setLevel(logging.DEBUG)


async def main():
    # ---------- 群友普通说话不抬在线倒计时 ----------
    storage, pm = make_pm({"wake_on_at_message": False, "wake_on_name": False}, db=_DB)
    storage.get_or_create_session("group:BEH", "group")
    win = pm.inbound
    await win.open("scheduled")
    win._deadline = time.monotonic() + 5
    before = win._deadline
    await pm.handle_message(inbound("a1", content="群里随便聊一句", key="group:BEH"))
    assert abs(win._deadline - before) < 0.5, "群友说话不该抬在线倒计时"
    assert win.window_online
    print("OK 群友说话不续在线：续期只挂自己完成一场回复")

    # ---------- 喊名唤醒保留 ----------
    storage, pm = make_pm({"wake_on_name": True, "self_names": "童心然,然然"}, db=_DB)
    storage.get_or_create_session("group:STARTUPT", "group")
    await pm.handle_message(inbound("n1", content="然然在吗"))
    assert pm.inbound.window_online and pm.inbound._reason == "wake-on-name"
    assert any("喊名唤醒" in s for s in cap.lines)
    _, pm_off = make_pm({"wake_on_name": False}, db=_DB)
    pm_off.storage.get_or_create_session("group:STARTUPT", "group")
    await pm_off.handle_message(inbound("n2", content="童心然在吗"))
    assert not pm_off.inbound.window_online
    _, pm_empty = make_pm({"self_names": ""}, db=_DB)
    pm_empty.storage.get_or_create_session("group:STARTUPT", "group")
    await pm_empty.handle_message(inbound("n3", content="童心然在吗"))
    assert not pm_empty.inbound.window_online, "名字列表为空应关掉名字行为"
    print("OK 喊名唤醒保留：离线喊名字开窗，开关/空列表可关")

    # ---------- 普通消息只入库进积压，开窗后整批读取 ----------
    storage, pm = make_pm({"wake_on_name": False, "wake_on_at_message": False}, db=_DB)
    sid = storage.get_or_create_session("group:BACKLOG", "group")
    for mid, text in (("b1", "今天天气不错"), ("b2", "你觉得呢"), ("b3", "晚安")):
        await pm.handle_message(inbound(mid, key="group:BACKLOG", content=text))
    assert not pm.inbound.window_online
    assert storage.count_backlog(sid) == 3
    await pm.inbound.open("scheduled")
    batch = storage.get_backlog_messages(sid, 30)
    assert [m["msg_id"] for m in batch] == ["b1", "b2", "b3"], batch
    print("OK 积压整批读取：普通消息只入库，开窗后消费者整批拿")

    # ---------- 相关记忆自动注入恢复；新消息不注入时间前缀 ----------
    class StoreStub:
        def get_archive_cursor(self, sid):
            return 0

        def get_recent_messages_after(self, sid, limit=1024, after_id=0):
            return [{"id": 1, "session_id": "group:C", "role": "user", "sender": "u9",
                     "sender_name": "小星", "content": "旧消息", "ts": "2026-11-30 00:10:00"}]

    class MemStub:
        def search(self, query, k=5, min_score=None, session_id=None):
            return [{"content": "小星喜欢喝美式", "kind": "profile", "subject": "小星#u9",
                     "expires_at": "", "ts": "2026-11-29 00:00:00"}]

    cur = [{"sender": "u9", "sender_name": "小星", "content": "在吗",
            "session_id": "group:C", "ts": "2026-11-30 00:14:00"}]
    ctx = ContextBuilder(make_cfg({}), StoreStub(), StubLLM(), memory=MemStub())
    assert hasattr(ctx, "memory_block"), "相关记忆自动注入入口应已恢复"
    asm = await ctx.assemble("group:C", cur, overflow=0)
    tail = asm.messages[-1]["content"]
    assert "【相关记忆】" in tail, tail
    assert tail.index("【相关记忆】") < tail.index("你收到了一条新消息"), tail
    assert "小星喜欢喝美式" in tail and "群聊#C|小星#u9|在吗" in tail, tail
    assert asm.messages[1]["content"] == "群聊#C|小星#u9|旧消息", asm.messages[1]
    assert "00:14|" not in tail and "11-30" not in asm.messages[1]["content"]
    # 没有 memory 门面时不注入，上下文只有历史与本轮消息
    ctx_none = ContextBuilder(make_cfg({}), StoreStub(), StubLLM())
    asm_none = await ctx_none.assemble("group:C", cur, overflow=0)
    assert "【相关记忆】" not in asm_none.messages[-1]["content"]
    assert asm_none.messages[-1]["content"].startswith("你收到了一条新消息")
    print("OK 相关记忆自动注入恢复：有命中拼进尾巴、无门面不注入，且不注入时间前缀")

    # ---------- 空闲主动开口已回退 + legacy 双模式已移除 ----------
    _, p = make_pm({}, db=_DB)
    assert not hasattr(p.decision, "run_initiative"), "决策层主动回合应已删除"
    assert not hasattr(p.inbound, "_maybe_initiative"), "入站主动巡检应已删除"
    assert not hasattr(p.decision, "reply_now"), "legacy 唤醒即时回复应已删除"
    for key in ("behavior.presence.activity_extends_online",
                "behavior.presence.initiative_enabled",
                "behavior.presence.initiative_idle_sec",
                "behavior.presence.initiative_gap_sec",
                "behavior.presence.mode",
                "behavior.presence.start_online",
                "behavior.presence.online_duration_sec",
                "behavior.presence.offline_interval_sec",
                "behavior.presence.wake_on_c2c",
                "behavior.presence.renew_on_reply",
                "behavior.presence.renew_per_reply_sec",
                "behavior.presence.renew_max_sec"):
        assert key not in ALLOWED_SETTINGS, f"{key} 应已移出白名单"
    assert "behavior.presence.self_names" in ALLOWED_SETTINGS
    assert "behavior.presence.wake_on_name" in ALLOWED_SETTINGS
    print("OK 主动开口回退 + legacy 移除：入口与配置键均已清理，喊名两键保留")

    # ---------- 逐会话在场读数诚实：panel_rows 只报本会话活动，不复制全局窗口态 ----------
    storage2, p2 = make_pm({"wake_on_at_message": False, "wake_on_name": False}, db=_DB)
    sid_a = storage2.get_or_create_session("group:PANELA", "group")
    storage2.get_or_create_session("group:PANELB", "group")
    await p2.handle_message(inbound("pa1", key="group:PANELA", content="在吗"))
    w2 = p2.inbound
    await w2.open("wake-on-at", sid_a)
    rows = w2.panel_rows()
    assert rows and all({"sid", "label", "pending", "priority", "last_served_ago_sec"} <= set(r)
                        for r in rows), rows
    assert all(not ({"state", "reason", "remaining_sec", "debounce_count"} & set(r))
               for r in rows), "逐会话行不该再带全局窗口态"
    ra = next(r for r in rows if r["sid"] == sid_a)
    assert ra["pending"] >= 1 and ra["priority"] == "P0", ra
    st = p2.status()
    assert st["state"] == "online" and st["reason"] == "wake-on-at", st
    assert st["next_event"] == "离线倒计时" and st["remaining_sec"] > 0, st
    assert st["debounce_count"] >= 1, st
    print("OK 逐会话在场读数诚实：panel_rows 报本会话积压/优先级，全局窗口态只在 status 顶层")

    print("\n[PASS] test_presence_behavior 全部断言通过")


if __name__ == "__main__":
    asyncio.run(main())