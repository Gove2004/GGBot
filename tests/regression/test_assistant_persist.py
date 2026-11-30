"""验证两件事：发出去的话进得了历史，下一轮上下文分得清历史与本轮。

- Outbound 每发一条就落一行 assistant 消息（读过的、不需要回复）+ 一行 sends 回执；
- 回合结果写回用户消息的 reply_state，历史窗口只收非待处理的行，本轮那条只出现在「本轮消息」里。
"""
import asyncio
import atexit
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "_persist_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))  # 运行后不留临时目录
ROOT.mkdir(parents=True)

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8")

import ggbot.core.presence.decision as decision_mod
from ggbot.core.storage import REPLY_ANSWERED, REPLY_NONE
from test_startup_online import FakeBot, StubExecutor, fresh_db, make_cfg, make_pm


async def test_assistant_persist():
    storage = fresh_db(ROOT / "ggbot.db")
    cfg = make_cfg({})
    bot = FakeBot()
    executor = StubExecutor(cfg, storage, bot=bot)

    sid = storage.get_or_create_session("c2c:TESTUSER0001", "c2c")
    # 私聊消息天生可被动回复（passive_ok 由入站时按平台口径写好）
    storage.add_message(sid, "user", "TESTUSER0001", "我叫Gove", msg_id="msg1", passive_ok=True)
    ctx, blocked = executor.outbox.open_turn(
        sid, target="TESTUSER0001", scene="c2c", msgs=storage.get_backlog_messages(sid, 10))
    assert (blocked, ctx["passive"], ctx["msg_id"], ctx["msg_seq"]) == (None, True, "msg1", 1), ctx
    r = await executor.outbound.send(ctx, "记住啦，Gove")
    assert r["ok"], r
    # 不带锚点的第二条走主动通道，同样入库、同样记回执
    ctx2 = dict(ctx, msg_id=None, msg_seq=ctx["msg_seq"])
    await executor.outbound.send(ctx2, "怎么啦")

    rows = storage.get_recent_messages(sid, 50)
    got = [(x["role"], x["content"], x["read_state"], x["reply_state"]) for x in rows]
    assert got[0] == ("user", "我叫Gove", "unread", "waiting"), got
    assert got[1] == ("assistant", "记住啦，Gove", "read", REPLY_NONE), got
    assert got[2] == ("assistant", "怎么啦", "read", REPLY_NONE), got
    assert [s["seq"] for s in bot.sent] == [1, 2], bot.sent
    receipts = [(s["via"], s["ok"], s["msg_id"]) for s in storage.recent_sends(sid)]
    assert receipts == [("passive", 1, "msg1"), ("proactive", 1, None)], receipts

    # 回合结束：待处理那条记成已回，之后它作为历史出现，不再算待办
    storage.finish_backlog(["msg1"], REPLY_ANSWERED)
    assert storage.count_backlog(sid) == 0, storage.count_backlog(sid)
    hist = storage.get_recent_messages(sid, 50)
    assert [m["role"] for m in hist if m["reply_state"] != "waiting"] == \
        ["user", "assistant", "assistant"], hist
    print("[PASS] assistant_persist  发送即入库，回执分被动/主动，回合结果写回 reply_state")
    storage.close()


async def test_context_split():
    captured = {}

    async def fake_agent_loop(llm, executor, messages, ctx, max_rounds=6, base_len=None):
        captured["messages"] = messages
        return "__NO_REPLY__"

    storage, pm = make_pm({}, db=ROOT / "ctx.db")
    sid = storage.get_or_create_session("c2c:CTXUSER0001", "c2c")
    storage.add_message(sid, "user", "CTXUSER0001", "旧问题A", msg_id="m1",
                        reply_state=REPLY_ANSWERED, read_state="read",
                        ts="2026-11-30 00:10:00")
    storage.add_message(sid, "assistant", "bot", "旧回答A", ts="2026-11-30 00:11:00")
    # 离线期间读进上下文、没单独回复的一条：已读 + 不需要回复
    storage.add_message(sid, "user", "CTXUSER0001", "旧问题B", msg_id="m2",
                        read_state="read", reply_state=REPLY_NONE,
                        ts="2026-11-30 00:12:00")
    cur = {"session_id": sid, "sender": "CTXUSER0001", "content": "新问题C", "msg_id": "m3",
           "msg_seq": 1, "is_at": True, "passive_ok": True, "attachments": [],
           "ts": "2026-11-30 00:14:00"}
    storage.add_message(sid, "user", "CTXUSER0001", "新问题C", msg_id="m3")

    orig = decision_mod.agent_loop
    decision_mod.agent_loop = fake_agent_loop
    try:
        await pm.decision._agent_loop(sid, [cur], {"session_id": sid})
    finally:
        decision_mod.agent_loop = orig

    msgs = captured["messages"]
    assert msgs[1] == {"role": "user",
                       "content": "[00:10] [私聊CTXUSER0] [CTXUSER0] 旧问题A"}, msgs[1]
    assert msgs[2] == {"role": "assistant",
                       "content": "[00:11] [私聊CTXUSER0] [我] 旧回答A"}, msgs[2]
    assert msgs[3] == {"role": "user",
                       "content": "[00:12] [私聊CTXUSER0] [CTXUSER0] 旧问题B"}, msgs[3]
    assert msgs[-1]["content"].startswith("你收到了一条新消息"), msgs[-1]
    assert "[00:14] [私聊CTXUSER0] [CTXUSER0] (艾特了你) 新问题C" in msgs[-1]["content"], msgs[-1]
    assert "新问题C" in msgs[-1]["content"] and "旧问题A" not in msgs[-1]["content"], msgs[-1]
    print("[PASS] context_split  历史与本轮分开，待处理的那条只出现在本轮")
    storage.close()


asyncio.run(test_assistant_persist())
asyncio.run(test_context_split())
print("ALL PASS")
