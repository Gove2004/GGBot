"""回归：识图配置/客户端、图片描述替换、启动统计、send_text 的 @ 与引用。"""

import asyncio
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.runtime_stats import runtime
from ggbot.core.outbox import Outbox
from ggbot.core.storage import READ_READ, REPLY_ANSWERED, Storage
from ggbot.llm.vision import VisionClient
from ggbot.qq.bot import QQBot, attach_marker
from ggbot.core.outbound import Outbound
from ggbot.util.text import normalize_reply_spacing


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


class FakeCfg:
    def __init__(self, vision):
        self.vision = vision
        self.llm = {}


def vision_cfg(**over):
    v = {
        "enabled": True, "base_url": "https://v/v1", "api_key": "k", "model": "vision-model",
        "thinking": "disabled", "prompt": "描述图片", "max_chars": 240, "max_tokens": 200,
        "timeout_sec": 30,
    }
    v.update(over)
    return v


class FakeCompletions:
    def __init__(self, reply, usage=None, fail=0):
        self.calls = []
        self.reply = reply
        self.usage = usage
        self.fail = fail

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            self.fail -= 1
            raise RuntimeError("boom")
        msg = SimpleNamespace(content=self.reply)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=self.usage)


class FakeClient:
    def __init__(self, completions):
        self.chat = SimpleNamespace(completions=completions)


# 1. VisionClient：data URL 请求、清洗描述、usage 记账、失败重试
with tempfile.TemporaryDirectory() as td:
    img = Path(td) / "cat.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=100,
                            prompt_tokens_details=SimpleNamespace(cached_tokens=0))
    comp = FakeCompletions(' "一只橘猫趴在窗台上。" ', usage=usage)
    before = runtime.snapshot()
    vc = VisionClient(FakeCfg(vision_cfg()), client=FakeClient(comp))
    desc = vc.describe(img, "群聊TEST0001")
    check("vision_describe", desc == "一只橘猫趴在窗台上。", desc)
    call = comp.calls[0]
    check("vision_model", call["model"] == "vision-model")
    check("vision_max_tokens", call["max_tokens"] == 200)
    check("vision_thinking", call["extra_body"] == {"thinking": {"type": "disabled"}},
          call.get("extra_body"))
    parts = call["messages"][0]["content"]
    check("vision_prompt", parts[0] == {"type": "text", "text": "描述图片"})
    url = parts[1]["image_url"]["url"]
    check("vision_data_url", url.startswith("data:image/png;base64,"))

    # thinking 为空时不发送 extra_body（不支持该扩展的服务商不会被 400）
    plain = FakeCompletions("空配置也能识别。", usage=None)
    VisionClient(FakeCfg(vision_cfg(thinking="")),
                 client=FakeClient(plain)).describe(img)
    check("vision_no_thinking", "extra_body" not in plain.calls[0], plain.calls[0].keys())
    after = runtime.snapshot()
    check("runtime_vision_calls", after["vision_calls"] - before["vision_calls"] == 2)
    check("runtime_tokens", after["tokens"] - before["tokens"] == 1100)
    check("runtime_no_cost", "cost" not in after and "cost_text" not in after, sorted(after))

    fail_comp = FakeCompletions("", fail=2)
    vc2 = VisionClient(FakeCfg(vision_cfg()), client=FakeClient(fail_comp))
    check("vision_failure_none", vc2.describe(img) is None)
    check("vision_retry_once", len(fail_comp.calls) == 2, len(fail_comp.calls))

    vc3 = VisionClient(FakeCfg(vision_cfg(enabled=False)), client=None)
    check("vision_disabled", vc3.describe(img) is None)

    # 2. _describe_images：命中标记替换为 [图片]（描述），失败保持原样
    # 正文里的标记必须与 attach_marker 生成的一致（8 位短标识），否则替换不命中
    bot = object.__new__(QQBot)
    bot.vision = VisionClient(FakeCfg(vision_cfg()), client=FakeClient(
        FakeCompletions("桌上有一杯咖啡。", usage=None)))
    marker = attach_marker("image/png", "cat.png")
    atts = [{"content_type": "image/png", "filename": "cat.png", "local_path": str(img)}]
    content = asyncio.run(bot._describe_images(marker, atts, "group:TEST"))
    check("describe_images_replace", content == "[图片]（桌上有一杯咖啡。）", content)
    check("describe_images_meta", atts[0].get("description") == "桌上有一杯咖啡。")

    atts2 = [{"content_type": "image/png", "filename": "cat.png", "local_path": str(img)}]
    bot.vision = VisionClient(FakeCfg(vision_cfg()), client=FakeClient(
        FakeCompletions("", fail=2)))
    content2 = asyncio.run(bot._describe_images(marker, atts2, "group:TEST"))
    check("describe_images_fallback", content2 == marker and "description" not in atts2[0],
          content2)


# 3. send_text：群 @ 昵称 → qqbot-at-user，[引用 关键词] → message_reference
class RtCfg:
    temp_dir = Path("temp")
    reply = {"segment_gap_sec": 0}
    presence = {}


class RtBot:
    def __init__(self):
        self.sent = []

    async def send_text(self, target, text, scene, msg_id, seq, event_id=None,
                        message_reference=None, display=None):
        self.sent.append({"text": text, "msg_id": msg_id, "seq": seq,
                          "ref": message_reference})


with tempfile.TemporaryDirectory() as td:
    st = Storage(Path(td) / "t.db")
    sid = st.get_or_create_session("group:G1", "group")
    st.add_message(sid, "user", "A" * 32, "今天天气不错", msg_id="m-weather",
                   read_state=READ_READ, reply_state=REPLY_ANSWERED, sender_name="小明")
    st.add_message(sid, "user", "B" * 32, "确实", msg_id="m-other",
                   read_state=READ_READ, reply_state=REPLY_ANSWERED, sender_name="小红")

    bot = RtBot()
    ob = Outbound(RtCfg(), st, bot, Outbox(RtCfg(), st))
    ctx = {"target": "G1", "scene": "group", "session_id": sid, "msg_id": "m-current",
           "msg_seq": 1}
    r = asyncio.run(ob.send(ctx, "@小明 [引用 天气] 你看"))
    check("send_mention_and_quote", r.get("ok"), r)
    out = bot.sent[0]
    check("send_mention", out["text"] == '<qqbot-at-user id="%s" /> 你看' % ("A" * 32), out["text"])
    check("send_quote_ref", out["ref"] == {"message_id": "m-weather",
                                           "ignore_get_message_error": True}, out["ref"])

    bot.sent.clear()
    ctx2 = {"target": "G1", "scene": "group", "session_id": sid, "msg_id": "m-current",
            "msg_seq": 3}
    asyncio.run(ob.send(ctx2, "[引用 不存在的词] 收到"))
    out = bot.sent[0]
    check("send_quote_fallback", out["ref"]["message_id"] == "m-current", out["ref"])
    check("send_quote_body", out["text"] == "收到", out["text"])

    bot.sent.clear()
    ctx3 = {"target": "u1", "scene": "c2c", "session_id": sid, "msg_id": "m-current",
            "msg_seq": 5}
    asyncio.run(ob.send(ctx3, "@小明 私聊不解析"))
    check("send_c2c_no_mention", bot.sent[0]["text"] == "@小明 私聊不解析", bot.sent[0]["text"])
    check("send_assistant_persist", st.get_recent_messages(sid, 3)[-1]["role"] == "assistant")
    receipts = [(r["via"], r["msg_seq"], r["ok"]) for r in st.recent_sends(sid)]
    check("send_receipts_ledger",
          receipts == [("passive", 1, True), ("passive", 3, True), ("passive", 5, True)],
          receipts)

    # 逗号引用标签（弱模型受「不用空格隔句」影响把空格写成逗号）：照样解析到正确消息，
    # 且正文空格规整不再把 [引用 关键词] 改成回查不到的逗号标签
    bot.sent.clear()
    ctx_q = {"target": "G1", "scene": "group", "session_id": sid, "msg_id": "m-current",
             "msg_seq": 7}
    asyncio.run(ob.send(ctx_q, "[引用，天气] 耳听怒啊 群里的 你问啥"))
    out = bot.sent[0]
    check("send_comma_quote_ref", out["ref"]["message_id"] == "m-weather", out["ref"])
    check("send_comma_quote_body", out["text"] == "耳听怒啊，群里的，你问啥", out["text"])
    check("normalize_keeps_quote_tag",
          normalize_reply_spacing("[引用 天气] 你看 这个") == "[引用 天气] 你看，这个",
          normalize_reply_spacing("[引用 天气] 你看 这个"))
    st.close()

# 4. 启动统计：inbound/outbound/tool 累加，snapshot 结构完整
before = runtime.snapshot()
runtime.inbound("s1")
runtime.inbound("s1")
runtime.inbound(None)
runtime.outbound()
runtime.tool()
after = runtime.snapshot()
check("runtime_sessions", after["sessions"] - before["sessions"] == 1)
check("runtime_received", after["received"] - before["received"] == 3)
check("runtime_sent", after["sent"] - before["sent"] == 1)
check("runtime_tool_calls", after["tool_calls"] - before["tool_calls"] == 1)
check("runtime_snapshot_fields",
      {"started_at", "last_activity_ts", "uptime_sec", "sessions", "received", "sent",
       "tool_calls", "llm_calls", "vision_calls", "tokens", "prompt_tokens",
       "completion_tokens", "cached_tokens", "llm_avg_ms", "llm_last_ms", "llm_max_ms"}
      <= set(after))

print("ALL PASS")
