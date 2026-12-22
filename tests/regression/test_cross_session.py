"""跨会话统一回归：记忆按会话隔离、历史按会话隔离、send_to 真跨会话发送。"""

import asyncio
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.outbox import Outbox  # noqa: E402
from ggbot.core.presence import PresenceManager  # noqa: E402
from ggbot.core.storage import READ_READ, REPLY_ANSWERED, REPLY_NONE, Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore  # noqa: E402
from tool import ToolExecutor  # noqa: E402

ROOT = Path(__file__).resolve().parent / "_cross_test"
shutil.rmtree(ROOT, ignore_errors=True)
ROOT.mkdir(parents=True)
FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


def new_store():
    db = ROOT / "mem.db"
    for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        p.unlink(missing_ok=True)
    storage = Storage(db)
    storage.set_actor("AAAAAAAA0001", 2, name="小明")
    m = object.__new__(MemoryStore)
    m.cfg = SimpleNamespace(memory={"reconcile": False})
    m.storage = storage
    m.llm = None
    m.enabled = False
    m._reconcile_runs = 0
    return m


def fact(content, subject="小明#AAAAAAAA"):
    return {"content": content, "kind": "profile", "subject": subject}


_CLOCK = [1000000.0]


def commit_now(m, facts, session_id=None):
    m.commit(facts, session_id)
    _CLOCK[0] += 100
    return m.run_due(now=_CLOCK[0])


class FakeBot:
    def __init__(self):
        self.calls = []

    async def send_text(self, target, content, scene, msg_id=None, msg_seq=1,
                        event_id=None, **kw):
        self.calls.append({"target": target, "content": content, "scene": scene,
                           "msg_id": msg_id})
        return {"id": "fake"}


class StubLLM:
    @staticmethod
    def estimate_tokens(t):
        return len(t or "")

    def estimate_messages_tokens(self, ms):
        return sum(len(m.get("content") or "") for m in ms)


class StubExec:
    def __init__(self, outbox):
        self.outbox = outbox

    def schemas(self):
        return []


class StubMem:
    def search(self, *a, **k):
        return []


async def main():
    # ---------- 1) 记忆按会话隔离：A 群记的只有 A 群搜得到，B 群搜不到 ----------
    m = new_store()
    commit_now(m, [fact("小明喜欢喝美式，不加糖")], session_id="group:a")
    check("memory_session_read",
          len(m.search("小明喜欢喝什么", k=3, session_id="group:a")) >= 1, True)
    check("memory_cross_isolated",
          m.search("小明喜欢喝什么", k=3, session_id="group:b"), [])
    # ---------- 2) 同 subject 跨群写入不合并（按会话各留一条） ----------
    commit_now(m, [fact("小明喜欢喝美式，不加糖")], session_id="group:b")
    check("memory_no_cross_merge", len(m.storage.get_all_memories()), 2)
    m.storage.close()

    # ---------- 3) send_to 真跨会话发送 ----------
    db = ROOT / "bot.db"
    storage = Storage(db)
    cfg = SimpleNamespace(db_path=db, temp_dir=ROOT / "temp", tool_dir=ROOT / "tool",
                          reply={}, data={"permissions": {"default_level": 1}})
    G = storage.get_or_create_session("group:61AA", "group")
    storage.add_message(G, "user", "oid-yi", "在吗", msg_id="m1",
                        read_state=READ_READ, reply_state=REPLY_NONE, sender_name="乙")
    bot = FakeBot()
    ex = ToolExecutor(cfg, storage, None, bot)
    check("send_to_registered", "send_to" in ex.registry.tools, True)
    check("send_to_level", ex.registry.tools["send_to"].required_level(), 3)

    ctx = {"session_id": G, "target": "G1", "scene": "group",
           "actor": {"openid": "oid-jia", "level": 3, "name": "甲"}}
    res = await ex.execute("send_to", {"to": "乙", "text": "甲让我提醒你开会"}, ctx)
    check("send_to_ok", res.get("ok"), True)
    check("send_to_target", bot.calls[0]["target"], "oid-yi")
    check("send_to_scene", bot.calls[0]["scene"], "c2c")
    check("send_to_proactive", bot.calls[0]["msg_id"], None)
    tgt = storage.get_or_create_session("c2c:oid-yi", "c2c")
    msgs = storage.get_recent_messages(tgt, 10)
    check("send_to_lands_in_target", any(x["role"] == "assistant" for x in msgs), True)

    low = dict(ctx, actor={"openid": "x", "level": 1, "name": "路人"})
    res2 = await ex.execute("send_to", {"to": "乙", "text": "hi"}, low)
    check("send_to_denied", res2.get("ok"), False)
    res3 = await ex.execute("send_to", {"to": "查无此人", "text": "hi"}, ctx)
    check("send_to_unknown", res3.get("ok"), False)
    # 主动闸门：成功一条计一条，满了就拦下且不碰平台
    check("send_to_gate_noted", len(ex.outbox.gate._turns.get("c2c:oid-yi") or []), 1)
    cfg_gate = SimpleNamespace(db_path=db, temp_dir=ROOT / "temp", tool_dir=ROOT / "tool",
                               reply={}, data={"permissions": {"default_level": 1}},
                               presence={"proactive_enabled": True, "proactive_per_minute": 1})
    bot_gate = FakeBot()
    ex_gate = ToolExecutor(cfg_gate, storage, None, bot_gate)
    g1 = await ex_gate.execute("send_to", {"to": "乙", "text": "第一条"}, ctx)
    g2 = await ex_gate.execute("send_to", {"to": "乙", "text": "第二条"}, ctx)
    check("send_to_gate_first_ok", g1.get("ok"), True)
    check("send_to_gate_blocks_second", g2.get("ok"), False)
    check("send_to_gate_blocked_not_sent", len(bot_gate.calls), 1)
    check("send_to_gate_reason", "每分钟上限" in (g2.get("error") or ""), True)

    # 弱模型适配：抄上下文标签「昵称#短id」、只甩短 id、或整段会话 id 都要发得出去
    OID_BING = "A" * 32
    storage.add_message(G, "user", OID_BING, "丙说话", msg_id="m_bing",
                        read_state=READ_READ, reply_state=REPLY_NONE, sender_name="丙")
    for label, to, want_target, want_scene in [
        ("weak_label_tag", "丙#AAAA", OID_BING, "c2c"),
        ("weak_bare_tag", "AAAA", OID_BING, "c2c"),
        ("weak_c2c_prefix", "c2c:" + OID_BING, OID_BING, "c2c"),
        ("weak_group_prefix", "group:" + "G" * 32, "G" * 32, "group"),
        ("weak_double_prefix", "group:c2c:" + OID_BING, OID_BING, "c2c"),
    ]:
        bot.calls.clear()
        r = await ex.execute("send_to", {"to": to, "text": "带个话"}, ctx)
        check(label + "_ok", r.get("ok"), True)
        check(label + "_target", bot.calls[-1]["target"], want_target)
        check(label + "_scene", bot.calls[-1]["scene"], want_scene)

    # ---------- 4) 按会话隔离：别群消息不进本会话上下文 ----------
    storage.add_message(G, "user", "oid-jia", "群裡最近聊装修", msg_id="m2",
                        read_state=READ_READ, reply_state=REPLY_ANSWERED, sender_name="甲")
    C = storage.get_or_create_session("c2c:oid-jia", "c2c")
    storage.add_message(C, "user", "oid-jia", "私聊问进度", msg_id="m3",
                        read_state=READ_READ, reply_state=REPLY_ANSWERED, sender_name="甲")
    pm = PresenceManager(SimpleNamespace(presence={}, reply={},
                                         backlog={"max_scan_messages": 256, "online_max_messages": 16},
                                         context={}, llm={}),
                         storage, StubLLM(), StubExec(Outbox(SimpleNamespace(
                             presence={}, reply={}, backlog={}, context={}, llm={}), storage)),
                         bot=None, memory=StubMem())
    captured = {}
    import ggbot.core.presence.decision as dmod

    async def fake_loop(_l, _e, messages, ctx_, max_rounds=6, base_len=None):
        captured["messages"] = messages
        return ""

    dmod.agent_loop = fake_loop
    await pm.decision._agent_loop(C, [{"session_id": C, "content": "现在几点", "msg_id": "c1",
                                       "sender": "oid-jia", "sender_name": "甲",
                                       "is_at": True, "passive_ok": True}],
                                  {"session_id": C})
    aware = [x for x in captured["messages"]
             if x["role"] != "system" and "群裡最近聊装修" in x["content"]]
    check("session_history_isolated", len(aware), 0)
    own = [x for x in captured["messages"] if "私聊问进度" in x["content"]]
    check("own_session_history_kept", len(own) >= 1, True)
    check("no_digest_block", any(x["content"].startswith("其它会话最近动态")
                                 for x in captured["messages"]), False)
    # ---------- 5) 模型照抄上下文标签进回话：出站剥掉 ----------
    from ggbot.core.outbound import Outbound
    ob = Outbound(cfg, storage, bot, ex.outbox)
    bot.calls.clear()
    r = await ob.send({"session_id": G, "target": "G1", "scene": "group",
                       "actor": ctx["actor"]},
                      "[群聊#61AA] [我] 你好呀\n[群聊#61AA] [我] 第二句")
    check("tag_strip_ok", r.get("ok"), True)
    check("tag_strip_wire", [c["content"] for c in bot.calls], ["你好呀", "第二句"])
    # 全角括号 + 标签后跟冒号：同样剥干净，不把冒号留给正文
    bot.calls.clear()
    await ob.send({"session_id": G, "target": "G1", "scene": "group",
                   "actor": ctx["actor"]},
                  "【群聊#61AA】【我】：你好呀")
    check("tag_strip_fullwidth", bot.calls[0]["content"], "你好呀")
    # 引用标记不被误剥
    bot.calls.clear()
    await ob.send({"session_id": G, "target": "G1", "scene": "group",
                   "actor": ctx["actor"], "msg_id": "m1"},
                  "[群聊#61AA] [我] [引用 在吗] 在的")
    check("tag_strip_keeps_quote", bot.calls[0]["content"], "在的")
    # 句中照抄也剔除（剥离后多余空格收成一个，不再代码改写成逗号）
    bot.calls.clear()
    await ob.send({"session_id": G, "target": "G1", "scene": "group",
                   "actor": ctx["actor"]},
                  "嗯 [群聊#61AA] [我] 我来了")
    check("tag_strip_inline", bot.calls[0]["content"], "嗯 我来了")
    # 发送者标签照抄也剥
    bot.calls.clear()
    await ob.send({"session_id": G, "target": "G1", "scene": "group",
                   "actor": ctx["actor"]},
                  "[群聊#61AA] [小明#5401] 你好")
    check("tag_strip_sender", bot.calls[0]["content"], "你好")
    # 时间标签照抄也剥
    bot.calls.clear()
    await ob.send({"session_id": G, "target": "G1", "scene": "group",
                   "actor": ctx["actor"]},
                  "[00:14] [群聊#61AA] [小明#5401] 你好")
    check("tag_strip_time", bot.calls[0]["content"], "你好")
    bot.calls.clear()
    await ob.send({"session_id": G, "target": "G1", "scene": "group",
                   "actor": ctx["actor"]}, "我[00:14]才睡")
    check("tag_strip_inline_time_kept", bot.calls[0]["content"], "我[00:14]才睡")
    # 纯数字 id 的方括号正文不误剥（id 需含字母才认作发送者标签）
    bot.calls.clear()
    await ob.send({"session_id": G, "target": "G1", "scene": "group",
                   "actor": ctx["actor"]},
                  "[版本#20241129] 更新了")
    check("tag_strip_no_false_positive", bot.calls[0]["content"], "[版本#20241129] 更新了")
    # ---------- 6) send_voice 的 text 同样出站清洗 ----------
    from unittest import mock
    voice = ex.registry.tools["send_voice"]
    seen = {}

    def fake_synth(text):
        seen["text"] = text
        p = ROOT / "probe.wav"
        p.write_bytes(b"")
        return p

    async def fake_send_media(_ctx, _ft, _src, _label):
        return {"ok": True}

    with mock.patch.object(voice, "_synth", fake_synth), \
            mock.patch("tool.media.voice_clone._to_silk", lambda p: p), \
            mock.patch.object(voice.rt, "send_media", fake_send_media):
        r = await voice.run({"text": "[群聊#61AA] [我] 晚安啦"}, ctx)
    check("voice_strip_tags", seen.get("text"), "晚安啦")
    check("voice_send_ok", r.get("ok"), True)
    storage.close()
    shutil.rmtree(ROOT, ignore_errors=True)
    if FAIL:
        print("FAILURES:", FAIL)
        sys.exit(1)
    print("ALL PASS")


if __name__ == "__main__":
    asyncio.run(main())