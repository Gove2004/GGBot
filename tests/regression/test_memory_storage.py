"""记忆存储层与命中强化回归：分组筛选、批量删的护栏、检索计分。

覆盖：
- subject_key：折叠空白、掐长度、空串归 None
- list_memories / count_memories 按 subject / kind 组合筛
- delete_memories_by：三个条件全空时一条不删（清空整库走 reset，不靠这个接口）
- update_memory 的 expires_at 传空串 = 取消到期
- MemoryStore.search(touch=True) 才写 hit_count/last_hit_at，面板那种看一眼不算「想起来过」
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage, subject_key  # noqa: E402
from ggbot.llm.memory import MemoryStore  # noqa: E402
from types import SimpleNamespace  # noqa: E402

WORK = Path(__file__).resolve().parent / "_mem_storage_test"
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


# ---------- 1) subject_key ----------
check("subject_trim", subject_key("  小明  "), "小明")
check("subject_collapse", subject_key("小明\n 同学"), "小明 同学")
check("subject_empty", subject_key("   "), None)
check("subject_none", subject_key(None), None)
check("subject_clip", len(subject_key("小" * 80)), 40)

# ---------- 2) 分组筛选与批量删 ----------
st = fresh_db("filter.db")
sid = st.get_or_create_session("group:FILTER01", "group")
a = st.add_memory(sid, "小明喜欢喝美式", "profile", 3, subject="小明")
b = st.add_memory(sid, "小明周末常去爬山", "profile", 2, subject="小明")
c = st.add_memory(None, "阿泽担心集合时间", "profile", 3, subject="阿泽")
d = st.add_memory(sid, "上周一起爬了南山", "event", 2, subject="小明")
def contents(rows):
    return sorted(r["content"] for r in rows)


check("list_all", len(st.list_memories()), 4)
check("list_subject", contents(st.list_memories(subject="小明")),
      ["上周一起爬了南山", "小明周末常去爬山", "小明喜欢喝美式"])
check("list_kind", contents(st.list_memories(kind="event")), ["上周一起爬了南山"])
check("list_subject_kind", contents(st.list_memories(subject="小明", kind="profile")),
      ["小明周末常去爬山", "小明喜欢喝美式"])
check("count_subject_kind", st.count_memories(subject="小明", kind="profile"), 2)
check("count_session", st.count_memories(sid), 3)
e = st.add_memory(None, "群规：不许刷屏", "profile", 3, subject="   ")
check("blank_subject_is_none", st.get_memory(e)["subject"], None)
st.update_memory(a, expires_at="2026-12-31 23:59:59")
check("expiry_set", st.get_memory(a)["expires_at"], "2026-12-31 23:59:59")
st.update_memory(a, expires_at="")
check("expiry_cleared", st.get_memory(a)["expires_at"], None)

# 批量删的护栏：条件全空 = 什么都不删
check("purge_guard", st.delete_memories_by(), 0)
check("purge_kept", st.count_memories(), 5)
check("purge_group", st.delete_memories_by(session_id=sid, subject="小明", kind="profile"), 2)
check("purge_left", sorted(r["content"] for r in st.get_all_memories()),
      ["上周一起爬了南山", "群规：不许刷屏", "阿泽担心集合时间"])
st.close()

# ---------- 3) 命中强化 ----------
st2 = fresh_db("touch.db")
mem = MemoryStore.__new__(MemoryStore)
mem.cfg = SimpleNamespace(memory={"max_memories": 800, "max_per_subject": 12,
                                  "forget_after_days": 90, "sweep_every_writes": 50,
                                  "reconcile": False})
mem.storage = st2
mem.llm = None
mem.enabled = False
mem._writes = 0
sid2 = st2.get_or_create_session("c2c:TOUCH001", "c2c")
mid = mem.add("小明喜欢喝美式，不加糖", "profile", 3, sid2, subject="小明")

hits = mem.search("小明喜欢喝什么")
check("keyword_hit", [h["id"] for h in hits], [mid])
check("browse_no_touch", st2.get_memory(mid)["hit_count"], 0)
mem.search("小明喜欢喝什么", touch=True)
row = st2.get_memory(mid)
check("search_touches", (row["hit_count"], bool(row["last_hit_at"])), (1, True))
mem.search("小明喜欢喝什么", touch=True)
check("touch_accumulates", st2.get_memory(mid)["hit_count"], 2)
check("touch_not_expired", len(mem.search("小明")), 1)
st2.close()

print("FAIL" if FAILURES else "ALL PASS", FAILURES or "")
sys.exit(1 if FAILURES else 0)
