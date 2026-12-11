"""出站通道回归：一律先试被动回复（本轮锚点 → 窗口内最近一条），回满/过期/关闭才退主动。

被动窗口口径（2026-10 官方文档）：群里一条消息 5 分钟内最多回 5 次，单聊 60 分钟最多 4 次。
锚点这本账现在落在 reply_anchors 表里，所以进程重启也接着上次排，不会又从 1 开始
撞上平台拒绝的重复 msg_id+msg_seq；每条发送的实际路径（被动/主动/降级）都落在 sends 表里。
"""
import asyncio
import atexit
import gc
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8")

import ggbot.core.presence.decision as decision_mod
from ggbot.core.outbox import Outbox
from ggbot.core.outbound import Outbound
from test_startup_online import FakeBot, close_all, fresh_db, inbound, make_cfg, make_pm

_DB = Path(__file__).resolve().parent / "_proactive_test.db"


def _purge():
    """连接是每线程常驻的，所以收尾要显式关掉用例建过的每一只 Storage。"""
    close_all()
    gc.collect()
    for p in (_DB, str(_DB) + "-wal", str(_DB) + "-shm"):
        Path(p).unlink(missing_ok=True)


atexit.register(_purge)

SID = "group:g_test"


def ts(offset_sec: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + offset_sec))


def backdate(msg_id: str, sec_ago: int) -> None:
    """把一条已入库消息的时间戳拨旧：模拟它出了被动回复窗口。"""
    conn = sqlite3.connect(str(_DB))
    conn.execute("UPDATE messages SET ts=? WHERE msg_id=?", (ts(-sec_ago), msg_id))
    conn.commit()
    conn.close()


def user_msg(storage, msg_id, *, passive=True):
    storage.add_message(SID, "user", "u1", f"消息{msg_id}", msg_id=msg_id,
                        is_at=passive, passive_ok=passive, sender_name="小明")


def batch(msg_id, *, passive):
    return {"session_id": SID, "target": "g_test", "scene": "group", "sender": "u1",
            "sender_name": "小明", "content": f"消息{msg_id}", "msg_id": msg_id,
            "msg_seq": 1, "event_id": None, "is_at": passive, "passive_ok": passive}


def outbox(**presence) -> tuple:
    storage = fresh_db(_DB)
    return storage, Outbox(make_cfg(presence), storage)


def test_anchor_source():
    """本轮批次里有可回的消息就用它；批次里没有则回看窗口内最近一条。"""
    storage, ob = outbox()
    ctx, blocked = ob.open_turn(SID, target="g_test", scene="group",
                                msgs=[batch("old", passive=True), batch("new", passive=False)])
    assert (blocked, ctx["passive"], ctx["msg_id"], ctx["msg_seq"]) == (None, True, "old", 1), ctx

    user_msg(storage, "g7")
    ctx, _ = ob.open_turn(SID, target="g_test", scene="group", msgs=[batch("m9", passive=False)])
    assert ctx["passive"] is True and ctx["msg_id"] == "g7", ctx
    # 全量事件不带 event_id，官方拒的是它，被动回复只传 msg_id
    assert ctx["event_id"] is None, ctx
    storage.close()
    print("OK: 本轮锚点 / 窗口内最近锚点")


def test_anchor_exhausted_and_expired():
    """同一个锚点回满 5 次或出了窗口，就不再试被动，改走主动。"""
    storage, ob = outbox()
    user_msg(storage, "g7")
    storage.save_reply_anchor(SID, "g7", event_id=None, scene="group",
                              next_seq=6, expires_at=ts(300))
    ctx, blocked = ob.open_turn(SID, target="g_test", scene="group", msgs=[])
    assert (ctx["passive"], ctx["msg_id"], blocked) == (False, None, None), (ctx, blocked)

    # 过期：窗口里最近一条可回消息已经老掉 400s（群窗口 300s）
    storage2, ob2 = outbox()
    user_msg(storage2, "g1")
    backdate("g1", 400)
    ctx2, _ = ob2.open_turn(SID, target="g_test", scene="group", msgs=[])
    assert ctx2["passive"] is False, ctx2
    # 私聊窗口 60 分钟：同样 400s 前的消息照旧能被动回
    storage2.add_message("c2c:u1", "user", "u1", "私聊", msg_id="c1", is_at=True,
                         passive_ok=True, sender_name="小明")
    backdate("c1", 400)
    ctx3, _ = ob2.open_turn("c2c:u1", target="u1", scene="c2c", msgs=[])
    assert (ctx3["passive"], ctx3["msg_id"]) == (True, "c1"), ctx3

    # 锚点账本自己的窗口已经过了：不能再拿同一条 msg_id 从 seq 1 重排（平台会当成重复消息拒掉）
    user_msg(storage2, "g9")
    storage2.save_reply_anchor(SID, "g9", event_id=None, scene="group",
                               next_seq=3, expires_at=ts(-10))
    ctx4, _ = ob2.open_turn(SID, target="g_test", scene="group", msgs=[])
    assert (ctx4["passive"], ctx4["msg_id"]) == (False, None), ctx4
    storage.close()
    storage2.close()
    print("OK: 锚点回满 / 出窗口 / 账本过期 → 退主动（私聊窗口更长）")


def test_seq_survives_restart():
    """一轮发多条把 seq 推到 3，重启后新 Outbox 接着排 3，不重复占号。"""
    storage, ob = outbox()
    user_msg(storage, "g7")
    ctx, _ = ob.open_turn(SID, target="g_test", scene="group", msgs=[batch("g7", passive=True)])
    assert ctx["msg_seq"] == 1, ctx
    ctx["msg_seq"] = 3  # 两条正文发出去之后 outbound 把序号推到下一个空位
    ob.commit_turn(SID, ctx)
    row = storage.get_reply_anchor(SID, "g7")
    assert row["next_seq"] == 3 and row["expires_at"] > ts(0), row

    ob2 = Outbox(make_cfg({}), storage)  # 进程重启：账本换一份，库里的号接着用
    ctx2, _ = ob2.open_turn(SID, target="g_test", scene="group", msgs=[])
    assert (ctx2["passive"], ctx2["msg_id"], ctx2["msg_seq"]) == (True, "g7", 3), ctx2
    # 窗口从第一次被回起算，反复回同一条不会把它越拖越长
    first = row["expires_at"]
    ctx2["msg_seq"] = 4
    ob2.commit_turn(SID, ctx2)
    assert storage.get_reply_anchor(SID, "g7")["expires_at"] == first, "窗口被续期了"
    storage.close()
    print("OK: msg_seq 跨重启接着排，锚点窗口不续期")


def test_proactive_gate():
    """主动消息：开关关掉直接拦；没有锚点的轮次按每分钟上限计数，被拦下的轮次不占额度。"""
    storage, ob = outbox(proactive_enabled=False)
    ctx, blocked = ob.open_turn(SID, target="g_test", scene="group", msgs=[])
    assert (ctx, blocked) == (None, "主动消息已关闭"), (ctx, blocked)

    storage2, ob2 = outbox(proactive_per_minute=1)
    ctx_a, none_a = ob2.open_turn(SID, target="g_test", scene="group", msgs=[])
    assert (ctx_a["passive"], none_a) == (False, None), ctx_a
    # 没真发出去的轮次不落账：连着开turn也不会撞额度
    for _ in range(3):
        assert ob2.open_turn(SID, target="g_test", scene="group", msgs=[])[1] is None
    # 落账口径是「真发出去的条数」：outbound / send_media 每成功一条主动消息调一次 gate.note
    ob2.gate.note(SID)
    ctx_b, blocked_b = ob2.open_turn(SID, target="g_test", scene="group", msgs=[])
    assert (ctx_b, blocked_b) == (None, "主动消息每分钟上限"), (ctx_b, blocked_b)
    # 计数按会话走，别的会话不受牵连
    assert ob2.open_turn("group:g_other", target="g_other", scene="group", msgs=[])[1] is None
    storage.close()
    storage2.close()
    print("OK: 主动开关 + 每分钟上限")


def test_gate_counts_each_proactive_segment():
    """一轮拆三段 = 三条主动消息：频控按条记，不能按轮只记一次。"""
    storage, ob = outbox(proactive_per_minute=2)
    storage.get_or_create_session(SID, "group")
    bot = FakeBot()
    out = Outbound(ob.cfg, storage, bot, outbox=ob)
    ctx = {"session_id": SID, "target": "g_test", "scene": "group",
           "passive": False, "msg_id": None, "event_id": None, "msg_seq": 1}

    async def inner():
        return await out.send(ctx, "第一句\n第二句\n第三句")

    res = asyncio.run(inner())
    assert res["ok"], res
    assert len(bot.sent) == 3, bot.sent
    assert len(ob.gate._turns.get(SID) or []) == 3, ob.gate._turns
    assert ob.gate.block_reason(SID) == "主动消息每分钟上限", "三条已经超过上限 2"
    storage.close()
    print("OK: 主动消息按条计数，多段回复不再低估")


def test_fallback_respects_gate():
    """被动失败后降级主动也要过闸门：额度用完就不能借“补发”硬发一条。"""
    storage, ob = outbox(proactive_per_minute=1)
    ob.gate.note(SID)  # 本分钟主动额度已用完

    class PassiveFailBot(FakeBot):
        async def send_text(self, target, wire, scene, msg_id, seq, event_id=None,
                            display=None, **kwargs):
            if msg_id:  # 被动那条一定失败
                raise RuntimeError("msg_id expired")
            self.sent.append({"msg_id": msg_id, "seq": seq, "display": display or wire})

    bot = PassiveFailBot()
    out = Outbound(ob.cfg, storage, bot, outbox=ob)
    ctx = {"session_id": SID, "target": "g_test", "scene": "group",
           "passive": True, "msg_id": "g7", "event_id": None, "msg_seq": 1}

    async def inner():
        try:
            await out.send(ctx, "补一条")
        except RuntimeError as e:
            return str(e)
        return ""

    err = asyncio.run(inner())
    assert "降级主动被拦" in err, err
    assert bot.sent == [], bot.sent  # 主动那条根本没发
    receipts = [(s["via"], s["ok"]) for s in storage.recent_sends(SID)]
    assert receipts == [("passive", 0), ("fallback", 0)], receipts
    assert ctx["passive"] is False and ctx["msg_id"] is None, ctx
    assert ctx["event_id"] is None and ctx["msg_seq"] == 1, ctx
    storage.close()
    print("OK: 被动失败降级前先过主动闸门")


def test_schedule_turn_uses_the_same_channel():
    """回合外发言只剩一条路：日程到点跑一轮，有锚点走被动回复，锚点回满且主动关闭就整场不做。"""

    async def fake_agent_loop(llm, executor, messages, ctx, max_rounds=6, base_len=None):
        await executor.outbound.send(ctx, "记得喝水")

    async def inner():
        bot = FakeBot()
        storage, pm = make_pm({}, db=_DB, bot=bot)
        user_msg(storage, "g7")
        schedule = {"id": 1, "owner": "u1", "owner_name": "小明", "content": "提醒他喝水"}
        orig = decision_mod.agent_loop
        decision_mod.agent_loop = fake_agent_loop
        try:
            state_passive = await pm.run_schedule(SID, schedule)
            first = dict(bot.sent[-1])
            anchor = storage.get_reply_anchor(SID, "g7")
            receipts = [(s["via"], s["ok"], s["msg_id"], s["msg_seq"])
                        for s in storage.recent_sends(SID)]

            # 锚点回满 + 主动关掉 → 这一场什么都没做，返回 blocked 让巡检下一轮再试
            storage.save_reply_anchor(SID, "g7", event_id=None, scene="group",
                                      next_seq=9, expires_at=ts(300))
            pm.cfg.presence["proactive_enabled"] = False
            state_blocked = await pm.run_schedule(SID, schedule)
            return first, anchor, receipts, state_passive, state_blocked, len(bot.sent)
        finally:
            decision_mod.agent_loop = orig
            storage.close()

    first, anchor, receipts, state_passive, state_blocked, sent_n = asyncio.run(inner())
    assert state_passive == "sent", state_passive
    assert (first["msg_id"], first["seq"], first["scene"], first["target"]) == \
        ("g7", 1, "group", "g_test"), first
    assert anchor["next_seq"] == 2, anchor  # 发出去一条，号推到下一个空位
    assert receipts == [("passive", 1, "g7", 1)], receipts
    assert state_blocked == "blocked" and sent_n == 1, (state_blocked, sent_n)
    print("OK: 回合外只剩日程这一条出站路径，被闸门拦下时不硬发")


def test_turn_sends_multiple_segments():
    """回合内两条正文逐条加序号，落账后锚点号推到 3；发送回执两条都记被动。"""

    async def fake_agent_loop(llm, executor, messages, ctx, max_rounds=6, base_len=None):
        await executor.outbound.send(ctx, "第一句\n第二句")

    async def inner():
        bot = FakeBot()
        storage, pm = make_pm({}, db=_DB, bot=bot)
        # 真实链路里入库由入站编排做，这里直接入一条可被动回复的消息再交给决策层
        user_msg(storage, "g5")
        msgs = storage.get_backlog_messages(SID, 10)
        orig = decision_mod.agent_loop
        decision_mod.agent_loop = fake_agent_loop
        try:
            ok = await pm.decision.process_batch(msgs)
        finally:
            decision_mod.agent_loop = orig
        seqs = [(s["msg_id"], s["seq"]) for s in bot.sent]
        anchor = storage.get_reply_anchor(SID, "g5")
        receipts = [(s["via"], s["ok"]) for s in storage.recent_sends(SID)]
        states = {m["msg_id"]: m["reply_state"] for m in storage.get_recent_messages(SID, 10)}
        return ok, seqs, anchor, receipts, states, storage

    ok, seqs, anchor, receipts, states, storage = asyncio.run(inner())
    assert ok is True, ok
    assert seqs == [("g5", 1), ("g5", 2)], seqs
    assert anchor["next_seq"] == 3, anchor
    assert receipts == [("passive", 1), ("passive", 1)], receipts
    assert states["g5"] == "answered", states
    storage.close()
    print("OK: 一轮多条正文逐条续号，回执与锚点一起落账")


def test_failure_commits_anchor_progress():
    """第一条被动成功、第二条失败：降级清掉 msg_id 后，失败分支仍要推进锚点序号。"""
    storage, ob = outbox()
    user_msg(storage, "g7")
    ctx, _ = ob.open_turn(SID, target="g_test", scene="group", msgs=[batch("g7", passive=True)])
    # 模拟 outbound 成功发出一条被动后写下的进度，随后降级把发送参数清空
    ctx["msg_seq"] = 2
    ctx["anchor_sent"] = True
    ctx["anchor_next_seq"] = 2
    ctx["passive"] = False
    ctx["msg_id"] = None
    ctx["event_id"] = None
    ctx["msg_seq"] = 1
    ob.commit_anchor(SID, ctx)
    row = storage.get_reply_anchor(SID, "g7")
    assert row["next_seq"] == 2, row
    storage.close()
    print("OK: 失败分支推进已用到的锚点序号")


def main():
    test_anchor_source()
    test_anchor_exhausted_and_expired()
    test_seq_survives_restart()
    test_proactive_gate()
    test_gate_counts_each_proactive_segment()
    test_fallback_respects_gate()
    test_failure_commits_anchor_progress()
    test_schedule_turn_uses_the_same_channel()
    test_turn_sends_multiple_segments()
    print("[PASS] proactive  锚点选择 / 回满与过期 / 跨重启续号 / 频控闸门 / 回合内外同一条出站")
    print("ALL PASS")


if __name__ == "__main__":
    main()
