"""出站落账可靠性 + 主聊天 LLM 异常回合 + 锚点并发/重启续排回归。"""

import asyncio
import atexit
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.presence.trigger import TurnTrigger, TurnStatus  # noqa: E402
from ggbot.core.storage import REPLY_ANSWERED, REPLY_FAILED  # noqa: E402
from test_startup_online import close_all, fresh_db, make_cfg, FakeBot, StubExecutor  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="ggbot_outbound_rel_"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
atexit.register(close_all)
FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


async def main():
    # ---------- 1) add_message 失败：本轮不记 sent_any / 不记 ANSWERED ----------
    storage = fresh_db(TMP / "accounting.db")
    cfg = make_cfg({"proactive_enabled": True})
    bot = FakeBot()
    executor = StubExecutor(cfg, storage, bot=bot)
    from ggbot.core.presence.decision import TurnDecider

    sid = storage.get_or_create_session("c2c:USER0001", "c2c")
    storage.add_message(sid, "user", "USER0001", "在吗", msg_id="a-1",
                        sender_name="小明", passive_ok=True)
    msgs = storage.get_backlog_messages(sid, 10)
    trigger = TurnTrigger.for_messages(msgs)
    ctx, blocked = executor.outbox.open_turn(sid, target="USER0001", scene="c2c", msgs=msgs)
    check("open_turn_ok", blocked, None)
    orig_add = storage.add_message

    def boom_add(*a, **kw):
        raise RuntimeError("disk full")

    async def agent_send_only(sid_, msgs_, ctx_, schedule=None):
        await executor.send_text(ctx_, "收到")
        return "__NO_REPLY__"

    decider = TurnDecider(storage, None, None, None, None, executor, executor.outbox)
    orig_loop = decider._agent_loop
    decider._agent_loop = agent_send_only
    storage.add_message = boom_add
    try:
        status = await decider._execute(trigger, ctx)
    finally:
        storage.add_message = orig_add
    check("add_message_fail_status", str(status), str(TurnStatus.ERROR))
    check("add_message_fail_not_sent_any", bool(ctx.get("sent_any")), False)
    check("add_message_fail_not_answered",
          storage.get_recent_messages(sid, 20)[0]["reply_state"], REPLY_FAILED)
    check("add_message_fail_no_assistant_row",
          sum(1 for m in storage.get_recent_messages(sid, 20) if m.get("role") == "assistant"), 0)

    # ---------- 2) note_sent hook 抛错：sent_any 不能被提前置上 ----------
    from ggbot.core.outbox import note_sent
    c = {"on_sent": lambda: (_ for _ in ()).throw(RuntimeError("hook boom"))}
    err = None
    try:
        note_sent(c)
    except RuntimeError as e:
        err = e
    check("note_sent_hook_raises", isinstance(err, RuntimeError), True)
    check("note_sent_hook_no_sent_any", "sent_any" not in c, True)
    ok_ctx = {}
    note_sent(ok_ctx)
    check("note_sent_sets_after_hook", ok_ctx.get("sent_any"), True)

    # ---------- 3) sent_any 但带 tool_error：decision 不记 ANSWERED ----------
    sid2 = storage.get_or_create_session("c2c:USER0002", "c2c")
    storage.add_message(sid2, "user", "USER0002", "第二问", msg_id="a-2",
                        sender_name="小刚", passive_ok=True)
    msgs2 = storage.get_backlog_messages(sid2, 10)
    ctx2, _ = executor.outbox.open_turn(sid2, target="USER0002", scene="c2c", msgs=msgs2)
    ctx2["sent_any"] = True
    ctx2["tool_error"] = "send_text: hook boom"

    async def noop_loop(*a, **kw):
        return "__NO_REPLY__"

    decider._agent_loop = noop_loop
    status2 = await decider._execute(TurnTrigger.for_messages(msgs2), ctx2)
    check("sent_with_error_status", str(status2), str(TurnStatus.ERROR))
    check("sent_with_error_not_answered",
          storage.get_recent_messages(sid2, 20)[0]["reply_state"], REPLY_FAILED)

    # ---------- 4) 主聊天 LLM 异常：异常回合落账 failed，不抛给窗口 ----------
    sid3 = storage.get_or_create_session("c2c:USER0003", "c2c")
    storage.add_message(sid3, "user", "USER0003", "第三问", msg_id="a-3",
                        sender_name="小红", passive_ok=True)
    msgs3 = storage.get_backlog_messages(sid3, 10)

    async def llm_boom(*a, **kw):
        raise RuntimeError("LLM 调用重试耗尽: 503")

    decider._agent_loop = llm_boom
    status3 = await decider.run(TurnTrigger.for_messages(msgs3))
    check("llm_exception_status", str(status3), str(TurnStatus.ERROR))
    row3 = storage.get_recent_messages(sid3, 20)[0]
    check("llm_exception_reply_failed", row3["reply_state"], REPLY_FAILED)
    check("llm_exception_not_answered", row3["reply_state"] == REPLY_ANSWERED, False)
    check("llm_exception_no_send", len(bot.sent), 1)  # 只有第 1 场真发了一条（add_message 失败前平台已收）

    # ---------- 5) 锚点并发：同一会话两场并发串行，msg_seq 1/2 不抢号；重启从 3 续 ----------
    sid4 = storage.get_or_create_session("c2c:USER0004", "c2c")
    storage.add_message(sid4, "user", "USER0004", "并发问题", msg_id="anchor-1",
                        sender_name="小美", passive_ok=True)
    msgs4 = storage.get_backlog_messages(sid4, 10)

    async def agent_sleep_send(sid_, msgs_, ctx_, schedule=None):
        await asyncio.sleep(0.03)
        r = await executor.outbound.send(ctx_, "收到了")
        if not r.get("ok"):
            raise RuntimeError(str(r))
        return "__NO_REPLY__"

    decider._agent_loop = agent_sleep_send
    s1, s2 = await asyncio.gather(
        decider.run(TurnTrigger.for_messages(msgs4)),
        decider.run(TurnTrigger.for_messages(msgs4)),
    )
    check("concurrent_both_sent", (str(s1), str(s2)), (str(TurnStatus.SENT), str(TurnStatus.SENT)))
    sent4 = [x for x in bot.sent if x["target"] == "USER0004"]
    check("concurrent_no_dup_seq", [x["seq"] for x in sent4], [1, 2])
    check("anchor_next_seq_after_two", storage.get_reply_anchor(sid4, "anchor-1")["next_seq"], 3)

    # 重启（新 Outbox 实例，同一个库）继续从 3 排，不回到 1
    from ggbot.core.outbox import Outbox
    fresh_outbox = Outbox(cfg, storage)
    ctx_new, blocked_new = fresh_outbox.open_turn(
        sid4, target="USER0004", scene="c2c", msgs=msgs4)
    check("restart_open_turn_ok", blocked_new, None)
    check("restart_anchor_seq_continues", ctx_new["msg_seq"], 3)
    check("restart_anchor_msg_id", ctx_new["msg_id"], "anchor-1")

    # 旧回合记录仍在：messages 未重复、reply_state 已答
    rows4 = [m for m in storage.get_recent_messages(sid4, 100) if m["role"] == "user"]
    check("concurrent_user_rows_once", len(rows4), 1)
    check("concurrent_user_answered", rows4[0]["reply_state"], REPLY_ANSWERED)
    storage.close()


asyncio.run(main())
print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)