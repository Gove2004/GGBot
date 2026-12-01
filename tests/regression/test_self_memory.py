"""自我记忆：归属固定、全局可见、不写死性格，并能自动进入上下文。"""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore, SELF_SUBJECT_ID  # noqa: E402
from ggbot.core.presence.context import ContextBuilder  # noqa: E402
from ggbot.core.presence.defaults import SYSTEM_TEMPLATE  # noqa: E402

WORK = Path(__file__).resolve().parent / "_self_memory_test"
WORK.mkdir(parents=True, exist_ok=True)
FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAILURES.append(name)


def fresh_db(name: str) -> Storage:
    db = WORK / name
    for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        p.unlink(missing_ok=True)
    return Storage(db)


def make_mem(storage: Storage) -> MemoryStore:
    m = MemoryStore.__new__(MemoryStore)
    m.cfg = SimpleNamespace(memory={"max_memories": 800, "forget_after_days": 90,
                                    "sweep_every_writes": 50, "reconcile": False})
    m.storage = storage
    m.llm = None
    m.enabled = False
    m._writes = 0
    m._reconcile_runs = 0
    return m


st = fresh_db("self.db")
mem = make_mem(st)
sid = st.get_or_create_session("group:SELF", "group")
mem.add("我喜欢下雨天，雨天话会多一点", "self", 3, sid)
mem.add("我想起小时候养过一只叫团子的猫", "self", 4)

rows = st.list_memories(kind="self")
check("self_kind_rows", len(rows), 2)
check("self_subject_id", {r.get("subject_id") for r in rows}, {SELF_SUBJECT_ID})
check("self_subject_name", {r.get("subject") for r in rows}, {"童心然"})
check("self_scope_global", {r.get("scope") for r in rows}, {"global"})

# 模型/调用方乱填 subject 也不能把"我"的记忆写到别人名下
mem.commit([{"content": "我其实怕打雷", "kind": "self",
             "subject": "小明#AAAAAAAA", "importance": 3}])
mine = st.list_memories(kind="self")
check("commit_self_forced", {r.get("subject_id") for r in mine}, {SELF_SUBJECT_ID})

cfg = SimpleNamespace(
    llm={"system_prompt": ""},
    context={"max_history_messages": 20},
    life={"enabled": False},
)
block = ContextBuilder(cfg, st, llm=None).self_block
check("block_header", block.splitlines()[0] if block else "", "【你记得的自己】")
check("block_has_memory", "下雨天" in block, True)
check("block_limited", len(block.splitlines()) <= 9, True)

# 初始设定只保留"童心然 + 性格待定"，不写死性格，也不带病痛/失忆前史
check("prompt_name", "童心然" in SYSTEM_TEMPLATE, True)
check("prompt_no_amnesia", "大病" not in SYSTEM_TEMPLATE and "失忆" not in SYSTEM_TEMPLATE, True)
check("prompt_no_fixed_personality", "安静慢热" not in SYSTEM_TEMPLATE, True)
check("prompt_shorter", len(SYSTEM_TEMPLATE) < 1500, True)

st.close()
if FAILURES:
    print("FAILED:", FAILURES)
    raise SystemExit(1)
print("ALL PASS")
