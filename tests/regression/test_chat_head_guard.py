"""正文里的「昵称 23:38：」聊天记录头：出站拦截 + 历史过滤。

线上 2026-12-19~23 弱模型在群聊里反复把「昵称 时分：」这种串台聊天记录头当一条消息发
（`耳听怒 23:38：` / `Gove 23:41:` / `鹿LwL. 18:47:` …）：发出去是一条空壳垃圾，
落库后又被历史喂回模型，越学越像。这里钉三件事：
1. 识别形状只认整行只剩「名字 + 时分 + 冒号」，行内还有正文的不误伤；
2. 出站整条/整段剔除，不发也不入库；
3. 拼给模型的历史里，库里已有的同类空壳行不再回灌。
"""

import asyncio
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.outbound import Outbound  # noqa: E402
from ggbot.core.outbox import Outbox  # noqa: E402
from ggbot.core.presence.context import ContextBuilder  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402
from ggbot.util.text import CHAT_HEAD_RE, is_chat_head_line  # noqa: E402

WORK = Path(__file__).resolve().parent / "_chat_head_guard_test"


class FakeBot:
    def __init__(self):
        self.texts = []

    async def send_text(self, target, content, scene, msg_id=None, msg_seq=1,
                        event_id=None, display=None):
        self.texts.append((content, msg_id, msg_seq))


class FakeStorage:
    def __init__(self):
        self.sends = []
        self.added = []

    def add_message(self, *a, **k):
        self.added.append(a)
        return 1

    def add_send(self, sid, *, msg_id, msg_seq, via, kind, ok, detail=""):
        self.sends.append((via, msg_seq, ok))


class StubLLM:
    @staticmethod
    def estimate_messages_tokens(messages):
        return sum(len(m.get("content") or "") for m in messages)


def make_outbound():
    bot = FakeBot()
    st = FakeStorage()
    cfg = SimpleNamespace(reply={"segment_gap_sec": 0}, presence={}, temp_dir=Path("temp"))
    ob = Outbound(cfg, st, bot, Outbox(cfg, st))
    ctx = {"target": "g", "scene": "group", "session_id": "group:g", "msg_id": "m1", "msg_seq": 1}
    return ob, bot, st, ctx


def test_shape():
    # 线上真实出现过的 9 条
    for s in ("耳听怒 23:38：", "Gove 23:41:", "鹿LwL. 18:47:", "鹿LwL. 19:12:",
              "鹿LwL. 19:13：", "耳听怒 16:32:", "小鹿 18:06：", "耳听怒 22:51:",
              "小x 23:59:", "童建国 23:45:"):
        assert is_chat_head_line(s), s
    assert is_chat_head_line("  小x23:59:  "), "无空格也认"
    # 行内还有正文、或只是提到时间的正常句子都不碰
    for s in ("开会 14:30：三楼", "我 23:38 才睡", "小x|23:59: 在吗", "在呢",
              "耳听怒 24:00：", "鹿LwL. 18:47: 好"):
        assert not CHAT_HEAD_RE.match(s), s
    print("[PASS] shape")


def test_outbound():
    # 1) 整条只有记录头：不发、不入库
    ob, bot, st, ctx = make_outbound()
    r = asyncio.run(ob.send(ctx, "耳听怒 23:38："))
    assert not r.get("ok"), r
    assert bot.texts == [] and st.added == [] and st.sends == [], (bot.texts, st.added, st.sends)

    # 2) 夹在多行正文里：只剔掉记录头，其余照常发
    ob, bot, st, ctx = make_outbound()
    r = asyncio.run(ob.send(ctx, "在呢\nGove 23:41:\n早点睡"))
    assert r.get("ok"), r
    assert [t[0] for t in bot.texts] == ["在呢", "早点睡"], bot.texts
    assert [a[3] for a in st.added] == ["在呢", "早点睡"], st.added

    # 3) 记录头后面跟着占位符（先剥占位符再拦）
    ob, bot, st, ctx = make_outbound()
    r = asyncio.run(ob.send(ctx, "鹿LwL. 18:47: [图片]"))
    assert not r.get("ok"), r
    assert bot.texts == [] and st.added == [], (bot.texts, st.added)

    # 4) 带正文的时间句不算记录头，正常发出
    ob, bot, st, ctx = make_outbound()
    r = asyncio.run(ob.send(ctx, "开会 14:30：三楼"))
    assert r.get("ok") and [t[0] for t in bot.texts] == ["开会 14:30：三楼"], (r, bot.texts)
    print("[PASS] outbound")


async def test_history_filter():
    WORK.mkdir(parents=True, exist_ok=True)
    db = WORK / "ctx.db"
    for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        p.unlink(missing_ok=True)
    st = Storage(db)
    sid = st.get_or_create_session("group:HEAD", "group")
    st.add_message(sid, "user", "u1", "在吗", read_state="read", reply_state="answered",
                   sender_name="耳听怒", ts="2026-12-23 00:56:00")
    st.add_message(sid, "assistant", "bot", "耳听怒 23:38：", read_state="read", reply_state="none",
                   ts="2026-12-23 00:56:15")
    st.add_message(sid, "assistant", "bot", "Gove 23:41:", read_state="read", reply_state="none",
                   ts="2026-12-23 00:56:36")
    st.add_message(sid, "user", "u2", "Gove 23:41:", read_state="read", reply_state="answered",
                   sender_name="Gove", ts="2026-12-23 00:57:00")
    st.add_message(sid, "user", "u1", "[引用 耳听怒 23:38：] 为啥是这个时间点",
                   read_state="read", reply_state="answered",
                   sender_name="耳听怒", ts="2026-12-23 00:56:35")
    st.add_message(sid, "assistant", "bot", "哈哈哈哈是我瞎编的", read_state="read",
                   reply_state="none", ts="2026-12-23 00:57:02")
    cfg = SimpleNamespace(context={"max_history_messages": 128}, llm={})
    cb = ContextBuilder(cfg, st, StubLLM())
    cur = {"session_id": sid, "sender": "u1", "sender_name": "耳听怒",
           "content": "现在还会吗", "ts": "2026-12-23 10:40:00", "msg_id": "cur"}
    asm = await cb.assemble(sid, [cur], overflow=0)
    history = [m["content"] for m in asm.messages[1:-1]]
    assert not any(c.strip() in ("耳听怒 23:38：", "Gove 23:41:") for c in history), history
    assert any("为啥是这个时间点" in c for c in history), history
    assert any("哈哈哈哈是我瞎编的" in c for c in history), history
    assert any(c.startswith("耳听怒|在吗") for c in history), history
    st.close()
    shutil.rmtree(WORK, ignore_errors=True)
    print("[PASS] history_filter")


if __name__ == "__main__":
    test_shape()
    test_outbound()
    asyncio.run(test_history_filter())
    print("ALL PASS test_chat_head_guard")