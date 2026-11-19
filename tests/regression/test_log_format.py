"""日志整洁度回归：一行一信息、会话列跟到底、工具调用统一格式。

覆盖修复口径（不改行为，只锁日志形状）：
- 模型能调的工具只有一行：工具 <name>（admin=<昵称/8位id>(L<n>), k1=v1, k2=v2）
- 正文通道（ggbot/core/outbound.py）不是 Tool，不套工具调用格式：每发出一条消息记一行「发送: <正文>」（INFO）
- 正文只出现一次；拦截/降级/发送未成功才另留痕，成功与否不再补确认行
- 占位符只出现在剔除/拦截行，正文里不会带着 [表情] 发出去
- 图片描述只出现在「图片已识别」一行
- LLM/识图/上下线都带调用方会话标签，空转作息降到 DEBUG
"""

import asyncio
import logging
import re
import sys
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.presence.inbound import InboundOrchestrator
from ggbot.core.presence.state import SessionState
from ggbot.llm.vision import VisionClient
from ggbot.qq.bot import QQBot, attachment_summary, _RichGroupMessage
from ggbot.util.logging_setup import clip
from ggbot.util.media import attach_marker, human_size, media_id
from ggbot.util.session import session_label
from tool import ToolExecutor, agent_loop

SID = "group:8825F8A7"
LABEL = "群聊8825F8A7"
ACTOR = {"name": "小明", "openid": "54019C24" + "x" * 24, "level": 2}

# 用户要求的唯一形态：工具 名（admin=昵称/8位id(L级), 参数=值, …）
TOOL_CALL_RE = re.compile(r"^工具 [a-z_]+（admin=\S+?\(L[0-6]\)(, .+)?）$")


class Cap(logging.Handler):
    """抓取 (等级, 文本, 会话列)，用于断言一行一信息与标签归位。"""

    def __init__(self):
        super().__init__()
        self.rows = []

    def emit(self, record):
        self.rows.append(
            (record.levelname, record.getMessage(), getattr(record, "session", None))
        )

    def texts(self):
        return [t for _, t, _ in self.rows]

    def find(self, needle):
        return [t for _, t, _ in self.rows if needle in t]

    def levels(self, needle):
        return [(lv, t) for lv, t, _ in self.rows if needle in t]

    def sessions(self):
        return [s for _, _, s in self.rows]

    def clear(self):
        self.rows.clear()


NAMES = ("ggbot.tools", "ggbot.outbound", "ggbot.bot", "ggbot.presence", "ggbot.vision", "ggbot.llm")


def attach(cap):
    saved = []
    for name in NAMES:
        lg = logging.getLogger(name)
        saved.append((lg, lg.level, lg.propagate))
        lg.setLevel(logging.DEBUG)
        lg.propagate = False
        lg.addHandler(cap)
    return saved


def detach(cap, saved):
    for name in NAMES:
        logging.getLogger(name).removeHandler(cap)
    for lg, level, prop in saved:
        lg.setLevel(level)
        lg.propagate = prop


# --------------------------------------------------------------------- 部件

class FakeBot:
    """模拟 QQBot.send_text：记录发给平台的 wire 与随附的 display。"""

    def __init__(self):
        self.sent = []
        self.displays = []

    async def send_text(self, target, text, scene, msg_id, seq, event_id=None,
                        display=None, **kwargs):
        self.sent.append(text)
        self.displays.append(display)


class FakeStorage:
    openids = {"耳听怒": "E7642614" + "a" * 24}

    def __init__(self):
        self.rows = []
        self.sends = []  # 出站回执：每条发送（含被拒的）都记一行

    def add_message(self, sid, role, sender, content, **states):
        self.rows.append((sid, role, sender, content, states))

    def add_send(self, sid, *, msg_id, msg_seq, via, kind, ok, detail=""):
        self.sends.append({"sid": sid, "msg_id": msg_id, "msg_seq": msg_seq,
                           "via": via, "kind": kind, "ok": ok, "detail": detail})

    def find_message_id(self, sid, needle):
        return None

    def find_sender_openid(self, name, sid=None, tag=None):
        return self.openids.get(name)


def make_ctx(**over):
    ctx = {"session_id": SID, "target": "u", "scene": "group",
           "msg_id": "m1", "msg_seq": 1, "actor": ACTOR}
    ctx.update(over)
    return ctx


class ScriptLLM:
    """记录 chat 收到的 session kwarg，按脚本返回 tool_calls / 收尾文本。"""

    def __init__(self, script):
        self.script = script
        self.sessions = []
        self.n = 0

    def chat(self, history, tools=None, base_len=None, session=None, **kw):
        self.sessions.append(session)
        out = self.script[min(self.n, len(self.script) - 1)]
        self.n += 1
        return out


def tool_call(name, arguments, content=""):
    tc = SimpleNamespace(id="c1", function=SimpleNamespace(name=name, arguments=arguments))
    return SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=content, tool_calls=[tc]))])


def plain(content):
    return SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=content, tool_calls=None))])


class FakeVision:
    enabled = True

    def __init__(self, desc):
        self.desc = desc
        self.args = []

    def describe(self, local, session=None):
        self.args.append((local, session))
        return self.desc


# --------------------------------------------------------------------- 断言

def check_units():
    assert media_id("6ce72460ab5d4f0c8b1e2a3d4e5f6071.png") == "6ce72460", media_id("x")
    assert media_id("cat.gif") == "cat"
    assert attach_marker("image/png", "6ce72460ab5d4f0c8b1e2a3d4e5f6071.png") == "[图片 6ce72460]"
    assert attach_marker("application/octet-stream", None) == "[文件]"
    assert human_size(172748) == "168.7 KB", human_size(172748)
    assert human_size(500) == "500 B" and human_size(None) == "-"
    assert clip("abcdefgh", 5) == "abcd…" and clip("abc", 5) == "abc"
    summary = attachment_summary([
        SimpleNamespace(content_type="image/png", filename="6ce72460ab5d4f0c8b1e2a3d4e5f6071.png"),
        SimpleNamespace(content_type="audio/ogg", filename="8ebd2219ab5d4f0c8b1e2a3d4e5f6071"),
    ])
    assert summary == "[图片 6ce72460] [语音 8ebd2219]", summary
    assert session_label(SID) == LABEL
    print("[PASS] units")


def sends(cap):
    """内部通道的发送行。cap.find 是子串匹配，会把「已拦截不发送: [表情]」这类行也收进来。"""
    return [t for t in cap.texts() if t.startswith("发送: ")]


def check_tool_lines(cap, ex, bot):
    # 1) 正文通道发正文：一条消息一行「发送: …」，不套工具调用格式（send_text 不暴露给模型）
    cap.clear()
    ctx = make_ctx()
    r = asyncio.run(ex.send_text(ctx, "在忙\n稍后找你"))
    assert r.get("ok"), r
    assert not cap.find("工具 send_text"), cap.texts()
    assert sends(cap) == ["发送: 在忙", "发送: 稍后找你"], cap.texts()
    assert bot.sent == ["在忙", "稍后找你"], bot.sent
    assert sum("在忙" in t for t in cap.texts()) == 1, cap.texts()
    assert all(s == LABEL for s in cap.sessions()), cap.rows
    assert cap.levels("发送: ")[0][0] == "INFO", cap.levels("发送: ")

    # 2) 越权：拒绝行说清门槛与当前等级，且不执行
    cap.clear()
    r = asyncio.run(ex.execute("admin_manage", {"action": "grant"}, make_ctx()))
    assert not r.get("ok"), r
    assert cap.find("工具 admin_manage") == ["工具 admin_manage 拒绝: 需要 L5，当前 小明/54019C24(L2)"], cap.texts()
    assert cap.levels("工具 admin_manage")[0][0] == "WARNING"
    assert all(s == LABEL for s in cap.sessions()), cap.rows

    # 3) 特权工具（L3+）调用行升到 INFO，参数同行展示；失败也要留痕
    cap.clear()
    admin = make_ctx(actor={"name": "Gove", "openid": "54019C24" + "y" * 24, "level": 5})
    asyncio.run(ex.execute("admin_manage", {"action": "grant"}, admin))
    rows = cap.levels("工具 admin_manage")
    assert len(rows) == 2, cap.texts()
    lvl, line = rows[0]
    assert lvl == "INFO" and line.endswith("）") and TOOL_CALL_RE.match(line), line
    assert "admin=Gove/54019C24(L5)" in line and "action=grant" in line, line
    assert rows[1][0] == "WARNING" and rows[1][1].startswith("工具 admin_manage 未成功: "), rows

    # 4) 模型编造工具名 / 占位符正文
    cap.clear()
    asyncio.run(ex.execute("no_such_tool", {}, make_ctx()))
    assert cap.find("工具 no_such_tool 不存在（模型编造的工具名）"), cap.texts()
    cap.clear()
    asyncio.run(ex.send_text(make_ctx(), "[表情]"))
    assert cap.find("正文只有占位符，已拦截不发送: [表情]"), cap.texts()
    assert cap.find("发送未成功: 不要用 [表情]"), cap.texts()
    assert not cap.find("工具 send_text 未成功"), cap.texts()
    assert not sends(cap), cap.texts()             # 拦下了就没有发送行
    assert all(s == LABEL for s in cap.sessions()), cap.rows

    # 5) 夹带占位符只报标记，不复读整句；发送行是剔除后的干净正文
    cap.clear()
    asyncio.run(ex.send_text(make_ctx(), "哈哈[表情]"))
    assert cap.find("正文夹带占位符已剔除") == ["正文夹带占位符已剔除: [表情]（余文照常发送）"], cap.texts()
    assert sends(cap) == ["发送: 哈哈"], cap.texts()
    assert all(s == LABEL for s in cap.sessions()), cap.rows

    # 6) 词表覆盖：语音克隆/表情包这类变体占位词同样不能带括号发出去；
    #    入站标记的整套形状（[图片]（描述） / [语音 6ce72460] / [表情:偷笑] / [图片 cat]）
    #    照抄进正文也要一起吞掉——官方表情在群聊/单聊根本发不出去，留着只会变成脏括号。
    #    带标记的行只允许有一行——剔除行（发送行里存的是剔除后的干净正文）
    for marker in ("[语音克隆]", "【表情包】", "(image)",
                   "[图片]（一只橘猫趴在窗台上）", "[语音 6ce72460]",
                   "[表情:偷笑]", "[图片 cat]"):
        cap.clear()
        bot.sent.clear()
        asyncio.run(ex.send_text(make_ctx(), f"{marker} 一闪一闪亮晶晶"))
        removed = cap.find("正文夹带占位符已剔除")
        assert len(removed) == 1, (marker, cap.texts())
        assert bot.sent == ["一闪一闪亮晶晶"], (marker, bot.sent)
        hits = [t for t in cap.texts() if marker in t]
        assert len(hits) == 1 and "剔除" in hits[0], (marker, hits)

    # 7) 整条都是入站标记：拦下不发送，也别把孤立括号留在库里
    cap.clear()
    bot.sent.clear()
    r = asyncio.run(ex.send_text(make_ctx(), "[图片]（一只橘猫）"))
    assert not r.get("ok"), r
    assert bot.sent == [], bot.sent
    print("[PASS] tool_lines")


def check_agent_loop(cap, ex, bot):
    cap.clear()
    ctx = make_ctx()
    # 工具 + 同轮正文：媒体/查询按工具行落地，那句话走内部通道只留一行「发送: 」
    llm = ScriptLLM([tool_call("time", "{}", content="好"), plain("")])
    asyncio.run(agent_loop(llm, ex, [{"role": "user", "content": "hi"}], ctx))
    assert llm.sessions == [LABEL, LABEL], llm.sessions
    assert cap.find("工具 ") == ["工具 time（admin=小明/54019C24(L2)）"], cap.texts()
    assert sends(cap) == ["发送: 好"], cap.texts()
    assert not cap.find("发送文本"), cap.texts()
    assert not cap.find("agent 工具调用"), cap.texts()
    assert all(s == LABEL for s in cap.sessions()), cap.rows

    # 模型再去调已经不是工具的 send_text：注册表里没有，只留一条「不存在」告警，绝不发送
    cap.clear()
    bot.sent.clear()
    llm2 = ScriptLLM([tool_call("send_text", '{"content":"好"}'), plain("")])
    asyncio.run(agent_loop(llm2, ex, [{"role": "user", "content": "hi"}], make_ctx()))
    assert cap.find("工具 send_text 不存在（模型编造的工具名）"), cap.texts()
    assert not cap.find("工具 send_text（"), cap.texts()
    assert bot.sent == [], bot.sent
    print("[PASS] agent_loop_lines")


def check_image_lines(cap):
    cap.clear()
    probe = SimpleNamespace(vision=FakeVision("一只橘猫趴在窗台上晒太阳"))
    filename = "6ce72460ab5d4f0c8b1e2a3d4e5f6071.png"
    att = [{"content_type": "image/png", "filename": filename,
            "local_path": str(Path("temp") / f"1700000000_{media_id(filename)}.png")}]
    out = asyncio.run(QQBot._describe_images(probe, "[图片 6ce72460]", att, SID))
    assert out == "[图片]（一只橘猫趴在窗台上晒太阳）", out
    assert probe.vision.args == [(att[0]["local_path"], LABEL)], probe.vision.args
    assert cap.find("图片已识别") == ["图片已识别 6ce72460: 一只橘猫趴在窗台上晒太阳"], cap.texts()
    assert sum("一只橘猫" in t for t in cap.texts()) == 1, cap.texts()
    assert all(s == LABEL for s in cap.sessions()), cap.rows

    # 识图 tokens/费用行：只报数字，不重复描述
    v = object.__new__(VisionClient)
    v.cfg = SimpleNamespace(
        vision={"model": "vision-mini"},
        llm={"pricing": {"currency": "¥", "input_per_mtok": 2, "output_per_mtok": 8}},
    )
    resp = SimpleNamespace(usage=SimpleNamespace(
        prompt_tokens=1000, completion_tokens=20,
        prompt_tokens_details=SimpleNamespace(cached_tokens=800)))
    cap.clear()
    VisionClient._record(v, resp, LABEL)
    got = cap.find("识图 vision-mini")
    assert len(got) == 1, got
    assert got[0].startswith("识图 vision-mini 请求 1000 | 输出 20 | 命中 800/1000 (80%)"), got
    assert "一只橘猫" not in got[0], got
    assert cap.sessions() == [LABEL], cap.rows
    print("[PASS] image_lines")


class ProbePresence:
    def __init__(self):
        self.inbound = []

    async def handle_message(self, msg):
        self.inbound.append(msg)


def probe_bot(vision=None):
    """绕过登录与网关，只填 _route/_normalize 路径用到的 QQBot 属性。"""
    b = object.__new__(QQBot)
    b.vision = vision
    b.presence = ProbePresence()
    b.cfg = SimpleNamespace(qq={}, storage_cfg={})
    b.storage = None
    b._seen = OrderedDict()
    b._max_seen = 100
    return b


def check_inbound_line(cap):
    """收消息行：`收到 [昵称/8位id] @=1|0:`，@ 用 1/0，不再有 被动= 字段。"""
    probe = probe_bot()
    raw = {"id": "m1", "content": "你妈的", "group_openid": "8825F8A7" * 4,
           "author": {"member_openid": "54019C24" + "x" * 24, "username": "小明"},
           "timestamp": "2026-10-29T18:28:08+08:00"}
    cap.clear()
    asyncio.run(QQBot._route(probe, _RichGroupMessage(None, "e1", raw), LABEL,
                             is_at=True, passive_ok=False))
    got = cap.find("收到 [")
    assert got == ["收到 [小明/54019C24] @=1: 你妈的"], got
    assert not any("被动=" in t for t in cap.texts()), cap.texts()
    assert all(s == LABEL for s in cap.sessions()), cap.rows
    inb = probe.presence.inbound[0]
    assert (inb["is_at"], inb["passive_ok"]) == (True, False), inb

    # 非 @ 消息：@=0（不再出现 Y/N 字样）
    probe2 = probe_bot()
    cap.clear()
    asyncio.run(QQBot._route(probe2, _RichGroupMessage(None, "e2", dict(raw, id="m2")),
                             LABEL, is_at=False, passive_ok=True))
    assert cap.find("收到 [") == ["收到 [小明/54019C24] @=0: 你妈的"], cap.texts()
    assert probe2.presence.inbound[0]["is_at"] is False
    print("[PASS] inbound_line")


def check_voice_lines(cap):
    """语音走平台内置 ASR：正文替换为 [语音]（转写…），单独一行 语音已转写。"""
    atts = [{
        "content_type": "voice", "filename": "8ebd2219ab5d4f0c8b1e2a3d4e5f6071.silk",
        "url": "https://x/1", "size": 9000,
        "local_path": str(Path("temp") / "voice" / "1760000000000_8ebd2219.silk"),
        "asr_text": "帮我加两个表情",
    }]
    cap.clear()
    out = QQBot._transcribe_voices(probe_bot(), "[语音 8ebd2219] 谢谢", atts, SID)
    assert out == "[语音]（帮我加两个表情） 谢谢", out
    assert cap.find("语音已转写") == ["语音已转写 8ebd2219: 帮我加两个表情"], cap.texts()
    assert all(s == LABEL for s in cap.sessions()), cap.rows

    # 平台没给转写：正文只留标记，也不打转写行
    atts2 = [dict(atts[0], asr_text="")]
    cap.clear()
    out2 = QQBot._transcribe_voices(probe_bot(), "[语音 8ebd2219]", atts2, SID)
    assert out2 == "[语音 8ebd2219]" and cap.rows == [], (out2, cap.rows)

    # 原始附件字段：botpy 的模型会丢 asr_refer_text，_Rich*Message 必须保留
    raw = {"id": "m", "author": {"member_openid": "a" * 32, "username": "小明"},
           "content": "", "group_openid": "g",
           "attachments": [{"url": "u", "filename": "f.silk", "content_type": "voice",
                            "size": 1, "asr_refer_text": "转写文本", "voice_wav_url": "w"}]}
    rich = _RichGroupMessage(None, "e1", raw)
    assert rich.attachments_raw[0]["asr_refer_text"] == "转写文本", rich.attachments_raw
    print("[PASS] voice_lines")


class ApiProbe:
    """只记录 QQ 消息接口的入参，可选模拟 markdown 被平台拒绝。"""

    def __init__(self, reject_markdown=False):
        self.calls = []
        self.reject = reject_markdown

    async def post_group_message(self, **kw):
        if self.reject and kw.get("msg_type") == 2:
            raise RuntimeError("err_code=40034028 markdown 消息不支持")
        self.calls.append(kw)
        return {"id": "sent"}

    async def post_c2c_message(self, **kw):
        self.calls.append(kw)
        return {"id": "sent"}


def check_at_send(cap, ex, bot, store):
    """@ 成员：wire 用官方标记走 markdown，入库用可读原文，发送不再打确认行。"""
    oid = FakeStorage.openids["耳听怒"]
    disp = "@耳听怒 加表情得有人投喂啊"
    cap.clear()
    ctx = make_ctx()
    r = asyncio.run(ex.send_text(ctx, disp))
    assert r.get("ok"), r
    assert bot.sent[-1] == f'<qqbot-at-user id="{oid}" /> 加表情得有人投喂啊', bot.sent[-1]
    assert bot.displays[-1] == disp, bot.displays[-1]
    assert store.rows[-1][3] == disp, store.rows[-1]          # 入库的是原文，不是标签
    assert sends(cap) == ["发送: " + disp], cap.texts()   # 一行发送，内容是可读原文

    wire = bot.sent[-1]
    b = object.__new__(QQBot)
    b.api = ApiProbe()
    asyncio.run(QQBot.send_text(b, "g1", wire, "group", msg_id="m1", msg_seq=3, display=disp))
    kw = b.api.calls[-1]
    assert kw["msg_type"] == 2 and kw["markdown"] == {"content": wire}, kw   # 有 at → markdown
    assert "content" not in kw, kw

    b2 = object.__new__(QQBot)
    b2.api = ApiProbe(reject_markdown=True)
    asyncio.run(QQBot.send_text(b2, "g1", wire, "group", msg_id="m1", msg_seq=3, display=disp))
    kw2 = b2.api.calls[-1]
    assert kw2["msg_type"] == 0 and kw2["content"] == disp, kw2             # 被拒 → 纯文本原文
    assert cap.find("群 markdown @ 消息被拒"), cap.texts()

    b3 = object.__new__(QQBot)
    b3.api = ApiProbe()
    asyncio.run(QQBot.send_text(b3, "g1", "普通文本", "group", msg_id="m1", msg_seq=4))
    assert b3.api.calls[-1]["msg_type"] == 0, b3.api.calls
    print("[PASS] at_send")


def check_presence_levels(cap):
    """上下线只由入站编排记一行：空转（无积压的定时上线、没收到过消息的下线）降 DEBUG。"""
    cfg = SimpleNamespace(presence={}, reply={},
                          backlog={"max_scan_messages": 16, "online_max_messages": 8})
    orch = InboundOrchestrator(cfg, FakeStorage(), None, None)

    def fresh():
        return SessionState(SID, LABEL, lambda: cfg.presence)

    cap.clear()
    idle = fresh()
    asyncio.run(orch.go_online(idle, "scheduled", seen=0))
    assert cap.levels("上线")[-1][0] == "DEBUG", cap.levels("上线")
    asyncio.run(orch.go_offline(idle, "timeout"))
    assert cap.levels("下线")[-1][0] == "DEBUG", cap.levels("下线")

    cap.clear()
    busy = fresh()
    asyncio.run(orch.go_online(busy, "wake-on-at", seen=0))
    assert cap.levels("上线")[-1][0] == "INFO", cap.levels("上线")
    busy2 = fresh()
    asyncio.run(orch.go_online(busy2, "scheduled", seen=5))
    assert cap.levels("上线")[-1][0] == "INFO", cap.levels("上线")
    busy.activity = 3
    asyncio.run(orch.go_offline(busy, "timeout"))
    lvl, line = cap.levels("下线")[-1]
    assert lvl == "INFO" and line.endswith("（本周期收 3 条）"), (lvl, line)
    assert all(s in (LABEL, None) for s in cap.sessions()), cap.rows
    print("[PASS] presence_levels")


def check_log_file_lifecycle():
    """日志文件跨重启是追加：RotatingFileHandler 在 maxBytes>0 时把 mode="w" 换成 "a"。

    以前代码写着 "w"、文档跟着写"每次启动清空"，其实一直没生效——锁住真实行为，
    别再让代码和文档各说一套。
    """
    import tempfile
    from ggbot.util.logging_setup import setup_logging

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "logs" / "ggbot.log"
        p.parent.mkdir(parents=True)
        p.write_text("上一次进程的一行\n", encoding="utf-8")

        setup_logging(p, level="DEBUG", console=False)
        handler = logging.getLogger().handlers[0]
        assert handler.mode == "a", handler.mode
        logging.getLogger("tool").info("本次进程的一行")
        for h in list(logging.getLogger().handlers):
            logging.getLogger().removeHandler(h)
            h.close()

        lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln]
        assert lines[0] == "上一次进程的一行", lines
        assert len(lines) == 2 and lines[1].endswith("本次进程的一行"), lines
    print("[PASS] log_file_lifecycle")


def main():
    cap = Cap()
    saved = attach(cap)
    try:
        check_units()
        bot, store = FakeBot(), FakeStorage()
        cfg = SimpleNamespace(temp_dir=Path("temp"), reply={"segment_gap_sec": 0})
        ex = ToolExecutor(cfg, store, None, bot)
        check_tool_lines(cap, ex, bot)
        check_agent_loop(cap, ex, bot)
        check_at_send(cap, ex, bot, store)
        check_image_lines(cap)
        check_inbound_line(cap)
        check_voice_lines(cap)
        check_presence_levels(cap)
    finally:
        detach(cap, saved)
    check_log_file_lifecycle()
    print("ALL PASS")


if __name__ == "__main__":
    main()
