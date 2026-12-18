"""短期上下文分层：时间顺序保留，别的会话只留用户消息；当前会话不在尾部时重复最近一段。"""

import asyncio
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.presence.context import ContextBuilder  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402

WORK = Path(__file__).resolve().parent / "_context_layering_test"
FAILURES = []


class StubLLM:
    @staticmethod
    def estimate_messages_tokens(messages):
        return sum(len(m.get("content") or "") for m in messages)


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAILURES.append(name)


def make_storage(name):
    db = WORK / name
    for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        p.unlink(missing_ok=True)
    return Storage(db)


async def main():
    WORK.mkdir(parents=True, exist_ok=True)

    # ---------- 场景一：最后一条历史就在当前会话 → 不重复 ----------
    st = make_storage("ctx1.db")
    sid_a = st.get_or_create_session("group:LAYA", "group")
    sid_b = st.get_or_create_session("group:LAYB", "group")
    st.add_message(sid_a, "user", "u1", "A-1", read_state="read", reply_state="answered",
                   sender_name="小明", ts="2026-11-30 00:01:00")
    st.add_message(sid_b, "user", "u2", "B-1", read_state="read", reply_state="answered",
                   sender_name="小红", ts="2026-11-30 00:02:00")
    st.add_message(sid_b, "assistant", "bot", "B-答", read_state="read", reply_state="none",
                   ts="2026-11-30 00:03:00")
    st.add_message(sid_a, "assistant", "bot", "A-答", read_state="read", reply_state="none",
                   ts="2026-11-30 00:04:00")
    st.add_message(sid_b, "user", "u2", "B-2", read_state="read", reply_state="answered",
                   sender_name="小红", ts="2026-11-30 00:05:00")
    st.add_message(sid_a, "user", "u1", "A-2", read_state="read", reply_state="answered",
                   sender_name="小明", ts="2026-11-30 00:06:00")

    cfg = SimpleNamespace(context={"max_history_messages": 128}, llm={})
    ctx = ContextBuilder(cfg, st, StubLLM())
    cur = {"session_id": sid_a, "sender": "u1", "sender_name": "小明",
           "content": "新消息", "ts": "2026-11-30 00:14:00", "msg_id": "cur"}
    asm = await ctx.assemble(sid_a, [cur], overflow=0)
    contents = [m["content"] for m in asm.messages]
    check("first_system", asm.messages[0]["role"], "system")
    check("last_is_tail", asm.messages[-1]["content"].startswith("你收到了一条新消息"), True)
    check("other_session_user_kept",
          any(c.startswith("[00:02] [群聊#LAYB] [小红#u2] B-1") for c in contents), True)
    check("other_session_assistant_dropped",
          any("B-答" in c for c in contents), False)
    check("current_session_assistant_kept",
          any("[00:04] [群聊#LAYA] [我] A-答" in c for c in contents), True)
    # 时间顺序不重排：A-1 → B-1 → A-答 → B-2 → A-2
    order = [i for i, c in enumerate(contents)
             if "A-1" in c or "A-答" in c or "A-2" in c or "B-1" in c or "B-2" in c]
    check("timeline_order", order, list(range(order[0], order[0] + 5)))
    check("tail_is_current_session", "A-2" in contents[-2], True)
    check("no_repeat_when_tail_current", sum("A-2" in c for c in contents), 1)
    check("no_repeat_hint", any("【便于衔接】下面是当前会话" in c for c in contents), False)
    st.close()

    # ---------- 场景二：别群消息排在当前会话之后 → 尾部重复当前会话最近一段 ----------
    st2 = make_storage("ctx2.db")
    sid_x = st2.get_or_create_session("group:TAIL", "group")
    sid_y = st2.get_or_create_session("group:TAI2", "group")
    st2.add_message(sid_x, "user", "tx", "X-1", read_state="read", reply_state="answered",
                    sender_name="小甲", ts="2026-11-30 00:01:00")
    st2.add_message(sid_x, "assistant", "bot", "X-答", read_state="read", reply_state="none",
                    ts="2026-11-30 00:02:00")
    st2.add_message(sid_y, "user", "ty", "Y-1", read_state="read", reply_state="answered",
                    sender_name="小乙", ts="2026-11-30 00:03:00")
    st2.add_message(sid_y, "assistant", "bot", "Y-答", read_state="read", reply_state="none",
                    ts="2026-11-30 00:04:00")
    st2.add_message(sid_y, "user", "ty", "Y-2", read_state="read", reply_state="answered",
                    sender_name="小乙", ts="2026-11-30 00:05:00")

    ctx2 = ContextBuilder(cfg, st2, StubLLM())
    cur2 = {"session_id": sid_x, "sender": "tx", "sender_name": "小甲",
            "content": "新消息", "ts": "2026-11-30 00:14:00", "msg_id": "cur2"}
    asm2 = await ctx2.assemble(sid_x, [cur2], overflow=0)
    contents2 = [m["content"] for m in asm2.messages]
    hint_at = next(i for i, c in enumerate(contents2) if "【便于衔接】下面是当前会话" in c)
    check("tail_scene_last_history_is_other", "Y-2" in contents2[hint_at - 1], True)
    check("tail_repeat_has_hint", True, True)
    check("tail_repeat_current_repeated",
          any(c.startswith("[00:02] [群聊#TAIL] [我] X-答") for c in contents2), True)
    check("tail_repeat_count", sum("X-答" in c for c in contents2), 2)
    check("tail_repeat_other_assistant_dropped", any("Y-答" in c for c in contents2), False)
    st2.close()

    shutil.rmtree(WORK, ignore_errors=True)
    print("FAIL" if FAILURES else "ALL PASS", FAILURES or "")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
