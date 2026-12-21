"""@ 事件晚于全量事件送达时，这条 @ 不再被丢掉。

同一条群消息平台会推两次：全量事件先到、代码认不出是被@本机器人（bot_openid 没配/学错），
随后 GROUP_AT_MESSAGE_CREATE 才确定。旧口径是首写者赢——@ 事件被当重复推送直接 return，
库里那行永远 is_at=0，离线时它只躺在积压里，@ 也唤不醒机器人。
现在：@ 事件不插第二条，只把 @ 标记补回库里那行，并用它唤醒、回一轮；
会话已经在线时那条本来就在抖动窗口里，直接放过，绝不回第二遍。
"""
import asyncio
import atexit
import logging
import shutil
import sys
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ggbot.core.presence.decision as decision_mod
from ggbot.core.storage import Storage
from ggbot.qq.bot import QQBot, _RichGroupMessage
from test_startup_online import Cap, make_pm

ROOT = Path(__file__).resolve().parent / "_late_at_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)

GROUP = "8825F8A7" * 4
SENDER = "54019C24" + "x" * 24
LABEL = "群聊8825F8"


def raw(msg_id: str, content: str = "@机器人 在吗") -> dict:
    return {"id": msg_id, "content": content, "group_openid": GROUP,
            "author": {"member_openid": SENDER, "username": "小明"},
            # 必须是当前窗口内的时间：被动锚点按平台事件时间算，写死旧日期就只能走主动
            "timestamp": datetime.now().astimezone().isoformat(timespec="seconds")}


def probe_bot(storage, presence) -> QQBot:
    """绕过登录与网关，只填 _route/_normalize 用到的属性（与 test_dedup 同一套）。"""
    b = object.__new__(QQBot)
    b.vision = None
    b.presence = presence
    # bot_openid 指向另一个 id：全量事件因此认不出这条是@本机器人，正是线上丢@的那条路径
    b.cfg = SimpleNamespace(qq={"bot_openid": "DEADBEEF" * 4}, storage_cfg={}, temp_dir=ROOT / "temp")
    b.storage = storage
    b._seen = OrderedDict()
    b._max_seen = 100
    return b


async def full_event(bot, msg_id):
    """全量事件（GROUP_MESSAGE_CREATE）：认不出被@、不带 event_id。"""
    await QQBot._route(bot, _RichGroupMessage(None, "evt-x", raw(msg_id)), LABEL,
                       is_at=False, passive_ok=False, use_event_id=False)


async def at_event(bot, msg_id):
    """@ 事件（GROUP_AT_MESSAGE_CREATE）：同一条消息，确定是被@，带 event_id。"""
    await QQBot._route(bot, _RichGroupMessage(None, f"evt-{msg_id}", raw(msg_id)), LABEL,
                       is_at=True, passive_ok=True, use_event_id=True)


def rows_of(storage, sid, msg_id):
    return [r for r in storage.get_recent_messages(sid, 100) if r.get("msg_id") == msg_id]


def capture():
    """收 ggbot 全家族的日志行（测试进程没有 logging_setup，等级得自己压到 DEBUG）。"""
    cap = Cap()
    log = logging.getLogger("ggbot")
    log.setLevel(logging.DEBUG)
    log.addHandler(cap)
    return cap


def fake_turn(record):
    """把 decision 的模型循环换成「发一句话」，顺带记下每轮的发送上下文。"""
    orig = decision_mod.agent_loop

    async def loop(llm, executor, messages, ctx, max_rounds=6, base_len=None):
        record.append(dict(ctx))
        await executor.outbound.send(ctx, "来了")

    decision_mod.agent_loop = loop
    return orig


def test_storage_flags_only():
    """mark_message_at 只挪标记：一行不增、助手行不动、本来就是 @ 视为纯重复。"""
    st = Storage(ROOT / "flags.db")
    sid = st.get_or_create_session("group:FLAGS", "group")
    st.add_message(sid, "user", SENDER, "@机器人 在吗", msg_id="m1", is_at=False, passive_ok=False)
    st.add_message(sid, "assistant", "bot", "上次的话", msg_id="m0", is_at=False, passive_ok=False)

    assert st.mark_message_at("") is False, "没有 msg_id 不动库"
    assert st.mark_message_at("nope") is False, "行不在就什么都不做"
    assert st.mark_message_at("m0") is False, "助手自己说的话不参与@判定"
    assert st.mark_message_at("m1", "e1") is True
    row = rows_of(st, sid, "m1")[0]
    assert (row["is_at"], row["passive_ok"], row["event_id"]) == (1, 1, "e1"), row
    assert row["content"] == "@机器人 在吗", row  # 正文一字不动
    assert st.mark_message_at("m1", "e2") is False, "本来就是@ = 纯重复推送"
    assert rows_of(st, sid, "m1")[0]["event_id"] == "e1", "已有的 event_id 不被覆盖"
    assert len(rows_of(st, sid, "m1")) == 1
    st.close()
    print("[PASS] flags_only")


def test_offline_wake():
    """离线：全量先入库不回，晚到的 @ 补标记 + 开窗，消费者只回一轮、库里仍只有一行。"""

    async def inner():
        storage, pm = make_pm({"wake_on_at_message": True}, db=ROOT / "wake.db")
        bot = probe_bot(storage, pm)
        sid = storage.get_or_create_session(f"group:{GROUP}", "group")
        cap, turns = capture(), []
        orig = fake_turn(turns)
        try:
            await full_event(bot, "w1")
            assert len(rows_of(storage, sid, "w1")) == 1
            assert rows_of(storage, sid, "w1")[0]["is_at"] == 0
            assert storage.count_backlog(sid) == 1 and pm.bot.sent == [], "全量事件只入库，不回复"
            assert not pm.inbound.window_online

            await at_event(bot, "w1")
            row = rows_of(storage, sid, "w1")[0]
            assert len(rows_of(storage, sid, "w1")) == 1, "晚到的 @ 不再插第二条"
            assert (row["is_at"], row["passive_ok"], row["event_id"]) == (1, 1, "evt-w1"), row
            assert pm.inbound.window_online and pm.inbound._reason == "wake-on-at"
            assert pm.bot.sent == [], "开窗本身不回，等消费者挑会话"

            await pm.inbound._serve_one()  # 消费者回一轮
            assert [s["display"] for s in pm.bot.sent] == ["来了"], pm.bot.sent
            assert pm.bot.sent[0]["msg_id"] == "w1" and pm.bot.sent[0]["event_id"] == "evt-w1"
            assert turns[0]["passive"] is True and turns[0]["msg_id"] == "w1", turns
            assert turns[0]["event_id"] == "evt-w1", turns
            return list(cap.lines), pm.inbound.window_online
        finally:
            decision_mod.agent_loop = orig
            logging.getLogger("ggbot").removeHandler(cap)
            storage.close()

    lines, online = asyncio.run(inner())
    assert [t for t in lines if t.startswith("收到 [")] == [f"收到 [小明/5401] @=0: @机器人 在吗"], lines
    assert any("补 @ 标记 id=w1" in t for t in lines), lines
    assert any("被@唤醒" in t for t in lines), lines
    assert online is True, online
    print("[PASS] offline_wake")


def test_online_no_double_reply():
    """在线：那条已在积压里，晚到的 @ 只补标记 + 抬优先级，不重复入库、不回第二遍。"""

    async def inner():
        storage, pm = make_pm({"wake_on_at_message": True}, db=ROOT / "online.db")
        bot = probe_bot(storage, pm)
        sid = storage.get_or_create_session(f"group:{GROUP}", "group")
        cap, turns = capture(), []
        orig = fake_turn(turns)
        try:
            # 第一条 @ 把窗口开起来，第二条全量落在积压里
            await pm.handle_message({"key": f"group:{GROUP}", "scene": "group", "target": GROUP,
                                     "sender": SENDER, "sender_name": "小明", "content": "先说一句",
                                     "msg_id": "o0", "msg_seq": 1, "event_id": None,
                                     "is_at": True, "passive_ok": True})
            assert pm.inbound.window_online
            await full_event(bot, "o1")
            queued = [m["msg_id"] for m in storage.get_backlog_messages(sid, 30)]
            assert queued == ["o0", "o1"], queued
            await at_event(bot, "o1")
            queued2 = [m["msg_id"] for m in storage.get_backlog_messages(sid, 30)]
            row = rows_of(storage, sid, "o1")[0]
            await pm.inbound._serve_one()  # 整批只回一轮
            return (queued2, len(rows_of(storage, sid, "o1")), row["is_at"],
                    list(turns), list(cap.lines))
        finally:
            decision_mod.agent_loop = orig
            logging.getLogger("ggbot").removeHandler(cap)
            storage.close()

    queued2, n_rows, is_at, turns, lines = asyncio.run(inner())
    assert queued2 == ["o0", "o1"], "晚到的 @ 不再插一条"
    assert n_rows == 1 and is_at == 1, (n_rows, is_at)
    assert len(turns) == 1, turns  # o1 只在那一批里回一次，没被单独再回一轮
    assert turns[0]["msg_id"] == "o1" and turns[0]["event_id"] == "evt-o1", turns
    assert [t for t in lines if t.startswith("收到 [")] == [f"收到 [小明/5401] @=0: @机器人 在吗"], lines
    print("[PASS] online_no_double_reply")


def main():
    test_storage_flags_only()
    test_offline_wake()
    test_online_no_double_reply()
    print("OK: @ 事件晚到")


if __name__ == "__main__":
    main()
