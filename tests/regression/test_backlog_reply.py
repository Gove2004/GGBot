"""自然上线整批回积压：到点开窗后消费者把待处理积压整批拿起来回一轮。

- 普通消息只入库进积压，窗口保持离线；
- 定时上线（reason=scheduled）开窗，消费者整批读取（不再只挑最后一条）；
- 批次里没有可回锚点（都不是 @）→ 走主动发送。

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
from ggbot.core.storage import REPLY_ANSWERED
from test_startup_online import Cap, inbound, make_pm

_DB = Path(__file__).resolve().parent / "_backlog_reply_test.db"
atexit.register(lambda: [Path(p).unlink(missing_ok=True)
                         for p in (_DB, str(_DB) + "-wal", str(_DB) + "-shm")])


def scenario(msg_ids, *, reply: bool):
    """离线攒积压 → 拨到上线倒计时过期 → tick 开窗；reply=True 时让消费者真回一轮。"""

    async def inner():
        storage, pm = make_pm({}, db=_DB)
        sid = storage.get_or_create_session("group:BACKLOG", "group")
        win = pm.inbound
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
            assert not win.window_online
            win._next_wake = 0.0  # 上线倒计时已到期
            await win.tick()      # 离线到点 → 开「自然上线」窗口
            batch = storage.get_backlog_messages(sid, 30)
            out = {
                "online": win.window_online, "reason": win._reason,
                "queued": [m["msg_id"] for m in batch],
                "waiting": storage.count_backlog(sid),
                "lines": list(cap.lines),
                "row": batch[-1] if batch else {},
            }
            if reply and batch:
                deadline = win._deadline
                decision_mod.agent_loop = fake_agent_loop
                try:
                    await win._serve_one()  # 消费者整批拿起来回一轮
                finally:
                    decision_mod.agent_loop = orig
                rows = storage.get_recent_messages(sid, 10)
                out["turn"] = turn
                out["bot_sent"] = list(pm.bot.sent)
                out["renewed"] = win._deadline > deadline
                out["b3"] = next(r for r in rows if r.get("msg_id") == "b3")
                out["assistant"] = next(r for r in rows if r["role"] == "assistant")
                out["sends"] = storage.recent_sends(sid)
                out["anchor"] = storage.get_reply_anchor(sid, "b3")
                out["waiting_after"] = storage.count_backlog(sid)
            return out
        finally:
            logger.removeHandler(cap)
            logger.setLevel(saved)
            storage.close()
    return asyncio.run(inner())


def main():
    # 1) 三条积压：开窗后整批都在待处理里，等消费者拿
    r = scenario(["b1", "b2", "b3"], reply=False)
    assert r["online"] is True and r["reason"] == "scheduled", r
    assert r["queued"] == ["b1", "b2", "b3"], r["queued"]
    assert r["waiting"] == 3, r["waiting"]
    assert any("自然上线" in t for t in r["lines"]), r["lines"]
    row = r["row"]
    assert row["content"] == "积压b3" and row["sender"] == "u9", row
    assert row["passive_ok"] is False and row["reply_state"] == "waiting", row

    # 2) 真回一轮：没有可回锚点 → 主动发送，成功后记账 + 续期 + 整批置 answered
    p = scenario(["b1", "b2", "b3"], reply=True)
    ctx = p["turn"]
    assert ctx["ctx"]["passive"] is False and ctx["ctx"]["msg_id"] is None, ctx
    assert ctx["ctx"]["target"] == "BACKLOG" and ctx["ctx"]["scene"] == "group", ctx
    assert [s["display"] for s in p["bot_sent"]] == ["积压我回一条"], p["bot_sent"]
    assert p["bot_sent"][0]["msg_id"] is None and p["bot_sent"][0]["seq"] == 1, p["bot_sent"]
    assert p["renewed"], "sent 才续期"
    assert (p["b3"]["read_state"], p["b3"]["reply_state"]) == ("read", REPLY_ANSWERED), p["b3"]
    assert p["assistant"]["content"] == "积压我回一条", p["assistant"]
    assert [(s["via"], s["ok"], s["kind"]) for s in p["sends"]] == [("proactive", 1, "正文")], p["sends"]
    assert p["anchor"] is None, p["anchor"]  # 主动发送没有锚点可记
    assert p["waiting_after"] == 0, p["waiting_after"]  # 整批消费完

    # 3) 空积压：照常开窗，没什么可回
    empty = scenario([], reply=False)
    assert empty["online"] is True and empty["reason"] == "scheduled", empty
    assert empty["queued"] == [] and empty["waiting"] == 0, empty

    gc.collect()
    print("[PASS] backlog_reply  自然上线整批回积压、无锚点批次走主动发送")
    print("ALL PASS")


if __name__ == "__main__":
    main()