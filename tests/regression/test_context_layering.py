"""上下文按会话隔离：assemble 只装本会话的历史，别群消息一条都不进；时间顺序保留。"""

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

    # ---------- 场景一：两个群交错发消息，assemble A 群只看到 A 群 ----------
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
    check("other_session_absent",
          any("B-1" in c or "B-2" in c or "B-答" in c for c in contents), False)
    check("current_session_assistant_kept", any(c == "A-答" for c in contents), True)
    check("current_session_user_kept",
          any("A-1" in c for c in contents) and any("A-2" in c for c in contents), True)
    # 本会话时间顺序不重排：A-1 → A-答 → A-2
    order = [i for i, c in enumerate(contents) if "A-1" in c or "A-答" in c or "A-2" in c]
    check("timeline_order", order, list(range(order[0], order[0] + 3)))
    check("tail_is_current_session", "A-2" in contents[-2], True)
    check("no_repeat_hint", any("【便于衔接】下面是当前会话" in c for c in contents), False)
    st.close()

    # ---------- 场景二：别群消息排在后面也不进上下文，不需要尾部衔接 ----------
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
    check("other_session_absent_2",
          any("Y-1" in c or "Y-2" in c or "Y-答" in c for c in contents2), False)
    check("current_assistant_kept_2", any(c == "X-答" for c in contents2), True)
    check("current_assistant_once", sum("X-答" in c for c in contents2), 1)
    check("no_bridge_hint", any("【便于衔接】下面是当前会话" in c for c in contents2), False)
    st2.close()

    shutil.rmtree(WORK, ignore_errors=True)
    print("FAIL" if FAILURES else "ALL PASS", FAILURES or "")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))