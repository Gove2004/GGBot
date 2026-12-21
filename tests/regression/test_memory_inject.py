"""相关记忆自动注入回归：每轮按本轮内容检索几条拼进上下文尾巴（弱模型不主动调 memory_search）。

覆盖：
- 有记忆命中时，最后一条 user 里出现【相关记忆】段，且排在新消息头之前
- 注入行带归属/类别/到期元信息，正文按上限截断
- 检索用的就是本轮消息正文（日程到点用指令）
- memory.inject 关掉 / 没有 memory 门面 → 不注入
- 面板实时上下文（live_snapshot）走同一份注入
"""

import asyncio
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.presence.context import ContextBuilder, MEMORY_LINE_CHARS  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402

WORK = Path(__file__).resolve().parent / "_memory_inject_test"
FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAILURES.append(name)


class StubLLM:
    @staticmethod
    def estimate_messages_tokens(messages):
        return sum(len(m.get("content") or "") for m in messages)


class StubMemory:
    """按预置命中返回，记录每次检索的 query 与参数。"""

    def __init__(self, hits):
        self.hits = hits
        self.queries = []

    def search(self, query, k=5, min_score=None, session_id=None):
        self.queries.append((query, k, min_score, session_id))
        return self.hits


def make_storage(name):
    db = WORK / name
    for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        p.unlink(missing_ok=True)
    return Storage(db)


def make_cfg(inject=True):
    return SimpleNamespace(context={"max_history_messages": 128}, llm={},
                           memory={"inject": inject}, life={})


HITS = [
    {"content": "小明喜欢喝美式", "kind": "profile", "subject": "小明#5401",
     "expires_at": "", "ts": "2026-12-01 09:00:00"},
    {"content": "小明周五前要交稿", "kind": "event", "subject": "小明#5401",
     "expires_at": "2026-12-25 23:59:59", "ts": "2026-12-10 09:00:00"},
]


async def main():
    WORK.mkdir(parents=True, exist_ok=True)

    # ---------- 1) 命中即注入，排在新消息头之前 ----------
    st = make_storage("inj1.db")
    sid = st.get_or_create_session("group:INJ1", "group")
    mem = StubMemory(HITS)
    ctx = ContextBuilder(make_cfg(), st, StubLLM(), memory=mem)
    cur = {"session_id": sid, "sender": "u1", "sender_name": "小明",
           "content": "周末去哪玩", "ts": "2026-12-20 10:00:00", "msg_id": "cur"}
    asm = await ctx.assemble(sid, [cur], overflow=0)
    tail = asm.messages[-1]["content"]
    check("tail_has_memory_block", "【相关记忆】" in tail, True)
    check("memory_before_new_message",
          tail.index("【相关记忆】") < tail.index("你收到了一条新消息"), True)
    check("memory_hit_content", "小明喜欢喝美式" in tail, True)
    check("memory_meta_subject", "[小明#5401·档案·2026-12-01]" in tail, True)
    check("memory_meta_expiry", "到期2026-12-25" in tail, True)
    check("search_query_is_turn", mem.queries[-1][0], "周末去哪玩")
    check("search_hits_param", mem.queries[-1][1], 3)
    check("search_session_scoped", mem.queries[-1][3], sid)
    st.close()

    # ---------- 2) 正文按上限截断 ----------
    long_hit = [{"content": "长" * (MEMORY_LINE_CHARS + 50), "kind": "profile",
                 "subject": "", "expires_at": "", "ts": "2026-12-01 00:00:00"}]
    st = make_storage("inj2.db")
    sid = st.get_or_create_session("group:INJ2", "group")
    ctx = ContextBuilder(make_cfg(), st, StubLLM(), memory=StubMemory(long_hit))
    cur = {"session_id": sid, "sender": "u", "content": "在吗", "msg_id": "c2"}
    asm = await ctx.assemble(sid, [cur], overflow=0)
    line = next(l for l in asm.messages[-1]["content"].splitlines() if l.startswith("- "))
    check("memory_line_truncated", line.count("长"), MEMORY_LINE_CHARS)
    st.close()

    # ---------- 3) inject 关掉 → 不注入，也不检索 ----------
    st = make_storage("inj3.db")
    sid = st.get_or_create_session("group:INJ3", "group")
    mem_off = StubMemory(HITS)
    ctx = ContextBuilder(make_cfg(inject=False), st, StubLLM(), memory=mem_off)
    cur = {"session_id": sid, "sender": "u", "content": "在吗", "msg_id": "c3"}
    asm = await ctx.assemble(sid, [cur], overflow=0)
    check("inject_off_no_block", "【相关记忆】" in asm.messages[-1]["content"], False)
    check("inject_off_no_search", mem_off.queries, [])
    st.close()

    # ---------- 4) 没有 memory 门面 → 不注入 ----------
    st = make_storage("inj4.db")
    sid = st.get_or_create_session("group:INJ4", "group")
    ctx = ContextBuilder(make_cfg(), st, StubLLM())  # memory=None
    cur = {"session_id": sid, "sender": "u", "content": "在吗", "msg_id": "c4"}
    asm = await ctx.assemble(sid, [cur], overflow=0)
    check("no_memory_no_block", "【相关记忆】" in asm.messages[-1]["content"], False)
    st.close()

    # ---------- 5) 日程到点：用指令检索 ----------
    st = make_storage("inj5.db")
    sid = st.get_or_create_session("group:INJ5", "group")
    mem = StubMemory(HITS)
    ctx = ContextBuilder(make_cfg(), st, StubLLM(), memory=mem)
    sched = {"id": 7, "due_ts": 1766000000, "content": "提醒交稿", "action": "催小明交稿"}
    asm = await ctx.assemble(sid, [], overflow=0, schedule=sched)
    tail = asm.messages[-1]["content"]
    check("schedule_memory_block", "【相关记忆】" in tail, True)
    check("schedule_query_is_action", mem.queries[-1][0], "催小明交稿")
    st.close()

    # ---------- 6) 面板实时上下文同一份注入 ----------
    st = make_storage("inj6.db")
    sid = st.get_or_create_session("group:INJ6", "group")
    st.add_message(sid, "user", "u1", "记得交稿吗", sender_name="小明",
                   read_state="unread", reply_state="waiting", msg_id="live1")
    ctx = ContextBuilder(make_cfg(), st, StubLLM(), memory=StubMemory(HITS))
    snap = ctx.live_snapshot()
    check("live_has_memory", any("【相关记忆】" in m["content"] for m in snap["messages"]), True)
    check("live_memory_hits", snap["memory_hits"], len(HITS))
    check("live_token_parts_sum", sum(snap["token_parts"].values()), snap["tokens"])
    st.close()

    shutil.rmtree(WORK, ignore_errors=True)
    print("FAIL" if FAILURES else "ALL PASS", FAILURES or "")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))