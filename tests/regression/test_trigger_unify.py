"""统一触发回归：

1. 三条旧入口（process_batch / reply_now / run_schedule）都只是 TurnTrigger 的薄封装，
   真正执行只有 TurnDecider.run 一条路；
2. window 模式下任务到点不再绕过窗口抢一轮，而是排进与消息批次共用的队列，
   同一时刻仍只有一个回合在跑（串行），sent 才续期；
3. 停机时还没轮到的任务触发以 blocked 交回调用方（巡检释放租约、重启重试）。
"""

import asyncio
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.presence import decision as decision_mod  # noqa: E402
from ggbot.core.presence.trigger import TurnKind, TurnStatus, TurnTrigger  # noqa: E402
from ggbot.core.presence.window import WindowOrchestrator  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402

ROOT = Path(tempfile.mkdtemp())
SID = "group:g_trig"


def make_window(db_name="w.db"):
    st = Storage(ROOT / db_name)
    st.get_or_create_session(SID, "group")
    cfg = SimpleNamespace(
        presence={"wake_interval_min": 60, "online_window_min": 1,
                  "online_extend_per_turn_min": 1, "online_max_min": 60,
                  "max_unread_per_turn": 30, "reply_gate_enabled": False,
                  "session_turn_gap_min_sec": 0, "session_turn_gap_max_sec": 0},
        reply={}, backlog={"max_scan_messages": 256, "online_max_messages": 50},
        life={"enabled": False},
    )
    return st, cfg


def test_trigger_shape():
    msgs = [{"session_id": SID, "msg_id": "a"}, {"session_id": SID, "content": "b"}]
    t = TurnTrigger.for_messages(msgs)
    assert t.kind is TurnKind.MESSAGES and t.sid == SID and t.reason == "batch"
    assert t.msg_ids == ["a"]
    w = TurnTrigger.for_messages([{"session_id": SID, "msg_id": "w"}], reason="wake")
    assert w.reason == "wake" and w.msg_ids == ["w"]
    s = TurnTrigger.for_schedule("", {"id": 9, "session_id": SID, "content": "看看"})
    assert s.kind is TurnKind.SCHEDULE and s.sid == SID and s.schedule["id"] == 9
    assert s.reason == "task" and s.msg_ids == []
    print("OK: TurnTrigger 三种构造口径")


def test_thin_wrappers_go_through_run():
    """三条入口只决定 trigger 长什么样，执行全交给 run。"""
    seen = []

    class Stub:
        async def run(self, trigger, st=None):
            seen.append(trigger)
            return TurnStatus.SENT

    stub = Stub()
    dec = decision_mod.TurnDecider.__new__(decision_mod.TurnDecider)
    # 直接借用真实方法，只把 run 换成桩
    dec.run = stub.run
    ok_batch = asyncio.run(dec.process_batch([{"session_id": SID, "msg_id": "m1"}]))
    ok_wake = asyncio.run(dec.reply_now({"session_id": SID, "msg_id": "m2"}))
    state = asyncio.run(dec.run_schedule(SID, {"id": 3, "content": "c"}))
    assert ok_batch is True and ok_wake is True and state == "sent"
    kinds = [(t.kind, t.reason, t.sid) for t in seen]
    assert kinds == [(TurnKind.MESSAGES, "batch", SID),
                     (TurnKind.MESSAGES, "wake", SID),
                     (TurnKind.SCHEDULE, "task", SID)], kinds

    class Silent(Stub):
        async def run(self, trigger, st=None):
            return TurnStatus.BLOCKED

    dec.run = Silent().run
    assert asyncio.run(dec.process_batch([{"session_id": SID, "msg_id": "m3"}])) is False
    assert asyncio.run(dec.run_schedule(SID, {"id": 4})) == "blocked"
    print("OK: 三条入口 → 同一个 run(trigger)，返回值映射不变")


def test_window_serializes_task_behind_message_turn():
    async def inner():
        st, cfg = make_window("serial.db")
        st.add_message(SID, "user", "u1", "有人在吗", msg_id="m1", sender_name="甲")
        events: list[str] = []
        state = {"now": 0, "max": 0, "batch_started": asyncio.Event(), "release": asyncio.Event()}

        class Decision:
            async def process_batch(self, batch, st_=None):
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
                events.append("batch:start")
                state["batch_started"].set()
                await state["release"].wait()
                events.append("batch:end")
                state["now"] -= 1
                return True

            async def run(self, trigger, st_=None):
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
                events.append(f"{trigger.kind}:start")
                await asyncio.sleep(0)
                events.append(f"{trigger.kind}:end")
                state["now"] -= 1
                return TurnStatus.SENT

        win = WindowOrchestrator(cfg, st, None, Decision())
        await win.open("wake-on-at", SID)
        serving = asyncio.create_task(win._serve_one())
        await state["batch_started"].wait()
        # 批次回合还没跑完，任务到点：必须排队等它，而不是抢着并发跑
        task = asyncio.create_task(win.run_schedule(SID, {"id": 1, "content": "到点看看"}))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert "schedule:start" not in events, events
        assert win.window_online
        state["release"].set()
        await serving
        assert await task == "sent"
        assert state["max"] == 1, events     # 同一时刻只有一个回合
        assert events == ["batch:start", "batch:end", "schedule:start", "schedule:end"], events
        st.close()
        return win

    win = asyncio.run(inner())
    print("OK: 任务进同一队列，排在在跑的批次后面，串行不并发")


def test_window_task_extend_and_stop_blocked():
    async def inner():
        st, cfg = make_window("extend.db")
        release = asyncio.Event()
        entered = asyncio.Event()

        class Decision:
            async def process_batch(self, batch, st_=None):
                return True

            async def run(self, trigger, st_=None):
                if trigger.schedule.get("id") == 2:
                    entered.set()
                    await release.wait()
                return TurnStatus.SENT

        win = WindowOrchestrator(cfg, st, None, Decision())
        assert not win.window_online
        before = win._deadline
        assert await win.run_schedule(SID, {"id": 1, "content": "a"}) == "sent"
        assert win._deadline > before, "sent 才续期"
        assert win._reason == "task"

        # 第二条任务卡在执行中，第三条排在后面；这时停机 → 第三条立刻拿到 blocked
        running = asyncio.create_task(win.run_schedule(SID, {"id": 2, "content": "b"}))
        await entered.wait()
        queued = asyncio.create_task(win.run_schedule(SID, {"id": 3, "content": "c"}))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert len(win._task_queue) >= 1 and queued.done() is False
        await win.stop()
        release.set()
        assert await running == "sent"
        assert await queued == "blocked"
        st.close()

    asyncio.run(inner())
    print("OK: 任务 sent 才续期；停机时排队任务以 blocked 交回")


def main():
    test_trigger_shape()
    test_thin_wrappers_go_through_run()
    test_window_serializes_task_behind_message_turn()
    test_window_task_extend_and_stop_blocked()
    shutil.rmtree(ROOT, ignore_errors=True)
    print("[PASS] trigger_unify  三类触发统一为 TurnTrigger → TurnDecider.run")


main()