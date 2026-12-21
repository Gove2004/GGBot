"""回合语义回归：正文是唯一说话通道（send_text 不暴露），silence 收轮。

- 无工具调用 + 有正文 → 由运行时代发（哪怕本轮已发过东西）；
- 无工具调用 + 无正文 → 静默结束；
- 正文夹带/等于占位符 → 拦截或剔除，同回合纠正一次；
- 正文整条只是沉默标志（[SILENCE] 这类）→ 按 silence 同等处理，一个字符都不发；
- 工具与正文同轮 → 先执行工具，再把正文发出去；
- 模型编造工具名（例如又去调 send_text）→ 执行器按未知工具回错，绝不重复发送；
- silence → 立刻收轮，不再发起下一次请求。
"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tool import agent_loop

# 下发给模型的工具列表：正文通道不在这里（它是 ggbot.core.outbound，不是 Tool）
VISIBLE = ("send_emoji", "memory_add", "silence")


def fake_llm(content, calls=None):
    tool_calls = [
        SimpleNamespace(id=f"c{i}", function=SimpleNamespace(name=n, arguments=a))
        for i, (n, a) in enumerate(calls or [])
    ] or None
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class FakeExecutor:
    def __init__(self):
        self.calls = []

    def schemas(self):
        return [{"type": "function", "function": {"name": n}} for n in VISIBLE]

    async def send_text(self, ctx, content):
        self.calls.append(("send_text", {"content": content}))
        ctx["sent_any"] = True
        return {"ok": True, "sent": content}

    async def execute(self, name, args, ctx):
        if name not in VISIBLE:  # 与真执行器同口径：注册表里没有就是未知工具
            return {"ok": False, "error": f"未知工具 {name}"}
        self.calls.append((name, args))
        if name == "silence":
            ctx["silence"] = True
            return {"ok": True}
        ctx["sent_any"] = True
        return {"ok": True}


class FakeLLM:
    """按脚本回放响应，并把每轮收到的 history 存下来（断言回传给模型的内容）。"""

    def __init__(self, script):
        self.script = script
        self.histories = []

    def chat(self, history, tools=None, **kwargs):
        self.histories.append(list(history))
        out = self.script[min(len(self.histories) - 1, len(self.script) - 1)]
        return out


async def main():
    # 1) 未调用工具 + 有正文 → 代发
    ex = FakeExecutor()
    await agent_loop(FakeLLM([fake_llm("诶，在呢，咋啦")]), ex, [], {})
    assert ex.calls == [("send_text", {"content": "诶，在呢，咋啦"})], ex.calls

    # 2) 本轮已发过 + 收尾正文 → 同样照发（不看 sent_any）
    ex = FakeExecutor()
    await agent_loop(FakeLLM([fake_llm("已经发好了")]), ex, [], {"sent_any": True})
    assert ex.calls == [("send_text", {"content": "已经发好了"})], ex.calls

    # 3) 没正文没工具 → 静默结束
    ex = FakeExecutor()
    await agent_loop(FakeLLM([fake_llm("")]), ex, [], {})
    assert ex.calls == [], ex.calls

    # 3.5) 纯占位符不发送；同回合纠正一次
    ex = FakeExecutor()
    llm = FakeLLM([fake_llm("[表情]"), fake_llm("哈哈")])
    await agent_loop(llm, ex, [], {})
    assert ex.calls == [("send_text", {"content": "哈哈"})], ex.calls
    assert len(llm.histories) == 2, len(llm.histories)

    ex = FakeExecutor()
    await agent_loop(FakeLLM([fake_llm("[语音]")]), ex, [], {})
    assert ex.calls == [], ex.calls

    # 3.55) 模型把「不接话」写成正文里的沉默标志 → 同等按 silence 收轮：不发、不追问
    from ggbot.util.text import SILENCE_RE

    for w in ("[沉默]", "[不说话]", "[不接话]", "[无话可说]", "[silence]", "[Silent]",
              "【SILENCE】", "(不说话)", "[SILENCE] [沉默]",
              "[调用 silence 工具]", "[调用silence工具]", "【执行 silence 工具】",
              "[调用工具：silence]", "调用 silence 工具", "call silence tool",
              "[调用 silence 工具：没话接]", "[调用silence工具:没话接]",
              "【使用 silence 工具：群里在聊别的】", "调用 silence 工具：没话接"):
        assert SILENCE_RE.match(w), w
    assert not SILENCE_RE.match("这句还是要说的"), "带真话就不算沉默标志"
    assert not SILENCE_RE.match("我想调用 silence 工具"), "夹在句子里的话不是整条沉默"
    for body in ("[SILENCE]", "【沉默】", "(silence)", "[SILENCE]。", "[沉默 6ce72460]",
                 "[SILENCE][沉默]", "[调用 silence 工具]", "[调用 silence 工具]。",
                 "调用 silence 工具", "[调用 silence 工具：没话接]"):
        ex = FakeExecutor()
        ctx = {}
        llm = FakeLLM([fake_llm(body)])
        out = await agent_loop(llm, ex, [], ctx)
        assert out == "__NO_REPLY__", (body, out)
        assert ex.calls == [], (body, ex.calls)
        assert ctx.get("silence") and not ctx.get("sent_any"), (body, ctx)
        assert len(llm.histories) == 1, (body, "沉默标志不该再问一次模型")

    # 3.56) 工具与沉默标志同轮 → 只发工具产物，标志不发出去
    ex = FakeExecutor()
    await agent_loop(FakeLLM([fake_llm("[SILENCE]", calls=[("send_emoji", "{}")]), fake_llm("")]),
                     ex, [], {})
    assert ex.calls == [("send_emoji", {})], ex.calls

    # 3.57) 夹在真话里的沉默字样不算"整条都是标志"：那句人话照发（字样由 outbound 剔掉）
    ex = FakeExecutor()
    await agent_loop(FakeLLM([fake_llm("行吧[SILENCE]")]), ex, [], {})
    assert ex.calls == [("send_text", {"content": "行吧[SILENCE]"})], ex.calls

    # 3.6) 占位符混在正文里 → 剔除后照发；纯占位符 → 拒绝
    from ggbot.core.outbox import Outbox
    from ggbot.core.outbound import Outbound

    class RtCfg:
        temp_dir = Path("temp")
        reply = {}
        presence = {}

    class RtBot:
        def __init__(self):
            self.sent = []

        async def send_text(self, target, text, scene, msg_id, seq, event_id=None, display=None):
            self.sent.append(text)

    class RtStorage:
        """只用来接发送回执：这一段测的是发送通道的文本处理，不入库。"""

        def __init__(self):
            self.sends = []

        def add_send(self, sid, *, msg_id, msg_seq, via, kind, ok, detail=""):
            self.sends.append((via, msg_seq, ok))

    bot = RtBot()
    st = RtStorage()
    ob = Outbound(RtCfg(), st, bot, Outbox(RtCfg(), st))
    ctx = {"target": "u", "scene": "c2c", "msg_seq": 1}
    r = await ob.send(ctx, "哈哈[表情]")
    assert r.get("ok") and bot.sent == ["哈哈"], (r, bot.sent)
    assert st.sends == [("proactive", 1, True)], st.sends
    bot.sent.clear()
    r = await ob.send(ctx, "[语音]")
    assert not r.get("ok") and bot.sent == [], (r, bot.sent)
    assert st.sends == [("proactive", 1, True)], "被拦截的正文没碰平台，不该多落一行账"
    # 沉默标志也在同一份词表里：走到发送通道同样发不出去（提醒等回合外发言的兜底）
    bot.sent.clear()
    r = await ob.send(ctx, "[SILENCE]")
    assert not r.get("ok") and bot.sent == [], (r, bot.sent)
    bot.sent.clear()
    r = await ob.send(ctx, "[调用 silence 工具]")
    assert not r.get("ok") and bot.sent == [], (r, bot.sent)
    bot.sent.clear()
    r = await ob.send(ctx, "行吧[SILENCE]")
    assert r.get("ok") and bot.sent == ["行吧"], (r, bot.sent)
    assert st.sends[-1] == ("proactive", 2, True), st.sends
    # 夹在正文里的“调用 silence 工具”文字也剔除，绝不发给用户
    bot.sent.clear()
    r = await ob.send(ctx, "算了 [调用 silence 工具] 不说了")
    assert r.get("ok") and bot.sent == ["算了，不说了"], (r, bot.sent)
    # 弱模型在括号里补一句理由（[调用 silence 工具：没话接]）：整条拦截、夹带也连理由一起剥
    bot.sent.clear()
    r = await ob.send(ctx, "[调用 silence 工具：没话接]")
    assert not r.get("ok") and bot.sent == [], (r, bot.sent)
    bot.sent.clear()
    r = await ob.send(ctx, "嗯 [调用 silence 工具：没话接] 好吧")
    assert r.get("ok") and bot.sent == ["嗯，好吧"], (r, bot.sent)
    # 中文短句之间用空格硬隔 → 改成中文标点；英文/数字两侧空格、@昵称后的空格、换行分段保持
    bot.sent.clear()
    spaced = "行吧 那我认了 你说我哪句惹到你了 我道歉 但你别憋着 我下午还要忙 晚上精神好点再陪你翻"
    r = await ob.send(ctx, spaced)
    assert r.get("ok") and bot.sent == [
        "行吧，那我认了，你说我哪句惹到你了，我道歉，但你别憋着，我下午还要忙，晚上精神好点再陪你翻"
    ], (r, bot.sent)
    bot.sent.clear()
    r = await ob.send(ctx, "用 Python 写代码 hello world")
    assert r.get("ok") and bot.sent == ["用 Python 写代码 hello world"], (r, bot.sent)
    bot.sent.clear()
    r = await ob.send(ctx, "@小明 你好 世界")
    assert r.get("ok") and bot.sent == ["@小明 你好，世界"], (r, bot.sent)
    bot.sent.clear()
    r = await ob.send(ctx, "第一句\n第二句 还是第二句")
    assert r.get("ok") and bot.sent == ["第一句", "第二句，还是第二句"], (r, bot.sent)

    # 3.7) 工具名写成正文也要硬拦：名字来自注册表真值（这里手动注入一份），不手写第二份名单
    ob.tool_names = ("memory_add", "send_emoji", "schedule_add", "kv_set")
    bot.sent.clear()
    r = await ob.send(ctx, "[memory_add]")
    assert not r.get("ok") and bot.sent == [], (r, bot.sent)
    bot.sent.clear()
    r = await ob.send(ctx, "[memory_add 小明喜欢猫]")
    assert not r.get("ok") and bot.sent == [], (r, bot.sent)
    bot.sent.clear()
    r = await ob.send(ctx, "记一下[kv_set]")
    assert r.get("ok") and bot.sent == ["记一下"], (r, bot.sent)
    # 不是工具名的方括号照常发，别误伤
    bot.sent.clear()
    r = await ob.send(ctx, "看这个[备注]")
    assert r.get("ok") and bot.sent == ["看这个[备注]"], (r, bot.sent)

    # 3.8) 正文按行拆段有上限：不封顶时 20 行就是 20 条消息 + 几十秒，撞平台每分钟条数
    class RtCfg3(RtCfg):
        reply = {"segment_gap_sec": 0, "max_segments": 3}

    bot.sent.clear()
    ob3 = Outbound(RtCfg3(), st, bot, Outbox(RtCfg3(), st))
    six_lines = "\n".join(f"第{i}行" for i in range(1, 7))
    r = await ob3.send({"target": "u", "scene": "c2c", "msg_seq": 1}, six_lines)
    assert r.get("ok"), r
    assert bot.sent == ["第1行", "第2行", "第3行\n第4行\n第5行\n第6行"], bot.sent

    bot.sent.clear()
    r = await ob3.send({"target": "u", "scene": "c2c", "msg_seq": 1}, "第一句\n第二句")
    assert r.get("ok") and bot.sent == ["第一句", "第二句"], (r, bot.sent)

    # 没配 max_segments 的旧配置走默认 4 段
    class RtCfg4(RtCfg):
        reply = {"segment_gap_sec": 0}

    bot.sent.clear()
    ob4 = Outbound(RtCfg4(), st, bot, Outbox(RtCfg4(), st))
    r = await ob4.send({"target": "u", "scene": "c2c", "msg_seq": 1}, six_lines)
    assert r.get("ok") and len(bot.sent) == 4, bot.sent
    assert bot.sent[-1] == "第4行\n第5行\n第6行", bot.sent[-1]

    # 4) 工具与正文同轮 → 先工具后正文，各发一次
    ex = FakeExecutor()
    await agent_loop(FakeLLM([fake_llm("看这个", calls=[("send_emoji", "{}")]), fake_llm("")]),
                    ex, [], {})
    assert ex.calls == [("send_emoji", {}), ("send_text", {"content": "看这个"})], ex.calls

    # 4.5) 模型仍然去调 send_text（注册表里没有这个工具）→ 不执行、不发送，回一条未知工具
    ex = FakeExecutor()
    llm = FakeLLM([fake_llm("", calls=[("send_text", '{"content":"hi"}')]), fake_llm("")])
    out = await agent_loop(llm, ex, [], {})
    assert out == "__NO_REPLY__", out
    assert ex.calls == [], ex.calls
    fed = llm.histories[-1][-1]
    assert fed["role"] == "tool" and "未知工具 send_text" in fed["content"], fed

    # 4.6) 同轮既编造 send_text 又写正文 → 只有正文那一条发出去（重复发送的现场）
    ex = FakeExecutor()
    await agent_loop(FakeLLM([fake_llm("好", calls=[("send_text", '{"content":"好"}')]),
                              fake_llm("")]), ex, [], {})
    assert ex.calls == [("send_text", {"content": "好"})], ex.calls

    # 5) silence：调完立刻收轮，不再发起下一次请求
    ex = FakeExecutor()
    ctx = {}
    llm = FakeLLM([fake_llm("", calls=[("silence", '{"reason":"不是冲我来"}')])])
    out = await agent_loop(llm, ex, [], ctx)
    assert out == "__NO_REPLY__", out
    assert ex.calls == [("silence", {"reason": "不是冲我来"})], ex.calls
    assert ctx.get("silence") and not ctx.get("sent_any"), ctx
    assert len(llm.histories) == 1, len(llm.histories)

    # 6) 工具往返上限另有用例（test_tool_rounds.py）：这里只钉发送侧的分段

    print("OK: 正文是唯一说话通道，编造的工具名按未知工具回错，silence 收轮，正文分段有上限")


asyncio.run(main())
