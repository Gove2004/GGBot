"""自然上线带上积压：到点上线时回最后一条积压，其余只读进上下文。

- 有积压：除最后一条全部置「已读 + 不需要回复」，最后一条仍挂在待处理并投进在线窗口；
- 空积压：正常上线，窗口里什么都不放；
- 窗口批次拿到的就是那条库行（字段够出站用）；它不是 @、窗口里也没有可回的消息 → 这一轮走主动发送。

回复那一段跑真链路：决策层 → 上下文组装 → Outbox/Outbound → 假网关，
所以续期、reply_state=answered、助手消息入库、sends 回执一次验齐。
"""
import asyncio
import atexit
import gc
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8")

import ggbot.core.presence.decision as decision_mod
from ggbot.core.storage import REPLY_ANSWERED, REPLY_NONE
from test_startup_online import Cap, inbound, make_pm

_DB = Path(__file__).resolve().parent / "_backlog_reply_test.db"
atexit.register(lambda: [Path(p).unlink(missing_ok=True)
                         for p in (_DB, str(_DB) + "-wal", str(_DB) + "-shm")])


def scenario(msg_ids, *, reply: bool):
    """离线攒积压 → 倒计时拨到过期 → tick 上线；reply=True 时再把窗口批次真回一轮。"""

    async def inner():
        storage, pm = make_pm({"start_online": False}, db=_DB)
        sid = storage.get_or_create_session("group:BACKLOG", "group")
        cap = Cap()
        logger = logging.getLogger("ggbot.presence")
        saved = logger.level
        logger.setLevel(logging.DEBUG)
        logger.addHandler(cap)
        turn = {}
        orig = decision_mod.agent_loop

        async def fake_agent_loop(llm, executor, messages, ctx, max_rounds=6, base_len=None):
            turn["ctx"] = dict(ctx)
            turn["messages"] = messages
            await executor.outbound.send(ctx, "积压我回一条")

        try:
            for i, mid in enumerate(msg_ids):
                m = inbound(mid, key="group:BACKLOG", content=f"积压{mid}")
                m["msg_seq"] = i + 1
                await pm.handle_message(m)
            st = pm.inbound.state_of(sid)
            assert st.state == "offline", st.state
            st.next_online = 0.0  # 上线倒计时已到期
            await pm.inbound.tick()
            batch = list(pm.inbound.window(sid))
            await pm.inbound.cancel_window(sid)
            out = {
                "state": st.state, "reason": st.reason,
                "queued": [m["msg_id"] for m in batch],
                "waiting": storage.count_backlog(sid),
                "read_only": [r["content"] for r in storage.get_recent_messages(sid, 10)
                              if r["reply_state"] == REPLY_NONE],
                "lines": list(cap.lines),
                "row": batch[-1] if batch else {},
            }
            if reply and batch:
                deadline = st.online_deadline
                decision_mod.agent_loop = fake_agent_loop
                try:
                    out["ok"] = await pm.decision.process_batch(batch, st)
                finally:
                    decision_mod.agent_loop = orig
                rows = storage.get_recent_messages(sid, 10)
                out["turn"] = turn
                out["bot_sent"] = list(pm.bot.sent)
                out["renewed"] = st.online_deadline > deadline
                out["reason_after"] = st.reason
                out["b3"] = next(r for r in rows if r.get("msg_id") == "b3")
                out["assistant"] = next(r for r in rows if r["role"] == "assistant")
                out["sends"] = storage.recent_sends(sid)
                out["anchor"] = storage.get_reply_anchor(sid, "b3")
            return out
        finally:
            logger.removeHandler(cap)
            logger.setLevel(saved)
            storage.close()
    return asyncio.run(inner())


def main():
    # 1) 三条积压：前两条只读，最后一条留在待处理并进窗口
    r = scenario(["b1", "b2", "b3"], reply=False)
    assert (r["state"], r["reason"]) == ("online", "scheduled"), r
    assert r["queued"] == ["b3"], r["queued"]
    assert r["waiting"] == 1, r["waiting"]
    assert r["read_only"] == ["积压b1", "积压b2"], r["read_only"]
    assert any("离线积压已读 2 条（只读不回）" in t for t in r["lines"]), r["lines"]
    assert any("上线带上最后一条积压" in t for t in r["lines"]), r["lines"]
    assert any("自然上线" in t for t in r["lines"]), r["lines"]
    # 窗口拿到的就是那条库行：字段够出站与上下文用
    row = r["row"]
    assert row["content"] == "积压b3" and row["sender"] == "u9", row
    assert row["passive_ok"] is False and row["reply_state"] == "waiting", row

    # 2) 这一批真回一轮：没有可回锚点 → 主动发送，成功后记账 + 续期 + 置 answered
    p = scenario(["b1", "b2", "b3"], reply=True)
    ctx = p["turn"]
    assert ctx["ctx"]["passive"] is False and ctx["ctx"]["msg_id"] is None, ctx
    assert ctx["ctx"]["target"] == "BACKLOG" and ctx["ctx"]["scene"] == "group", ctx
    assert p["ok"] is True, p
    assert [s["display"] for s in p["bot_sent"]] == ["积压我回一条"], p["bot_sent"]
    assert p["bot_sent"][0]["msg_id"] is None and p["bot_sent"][0]["seq"] == 1, p["bot_sent"]
    assert p["renewed"] and p["reason_after"] == "reply-renew", p
    assert (p["b3"]["read_state"], p["b3"]["reply_state"]) == ("read", REPLY_ANSWERED), p["b3"]
    assert p["assistant"]["content"] == "积压我回一条", p["assistant"]
    assert p["assistant"]["reply_state"] == REPLY_NONE, p["assistant"]
    assert [(s["via"], s["ok"], s["kind"]) for s in p["sends"]] == [("proactive", 1, "正文")], p["sends"]
    assert p["anchor"] is None, p["anchor"]  # 主动发送没有锚点可记

    # 3) 空积压：照常上线，不往窗口里塞东西
    empty = scenario([], reply=False)
    assert (empty["state"], empty["reason"]) == ("online", "scheduled"), empty
    assert empty["queued"] == [] and empty["waiting"] == 0, empty
    assert not any("上线带上最后一条积压" in t for t in empty["lines"]), empty["lines"]

    gc.collect()
    print("[PASS] backlog_reply  自然上线回最后一条、其余只读、无锚点批次走主动发送")
    print("ALL PASS")


if __name__ == "__main__":
    main()
