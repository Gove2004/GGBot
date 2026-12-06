"""记忆身份锚定、整本台账检索、profile 收敛与混合检索回归。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore  # noqa: E402

WORK = Path(__file__).resolve().parent / "_mem_identity_test"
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


def make_mem(storage: Storage, enabled: bool = False) -> MemoryStore:
    m = MemoryStore.__new__(MemoryStore)
    m.cfg = SimpleNamespace(memory={"max_memories": 800, "forget_after_days": 90,
                                    "sweep_every_writes": 50, "reconcile": False})
    m.storage = storage
    m.llm = None
    m.enabled = enabled
    m._writes = 0
    m._reconcile_runs = 0
    return m


# ---------- 1) 同名不同 id 不并档，解析歧义不猜 ----------
st = fresh_db("identity.db")
st.set_actor("AAAAAAAA0001", 2, name="小明")
st.set_actor("BBBBBBBB0001", 2, name="小明")
st.set_actor("CCCCCCCC0001", 2, name="小红")
check("resolve_tagged", st.resolve_subject("小明#AAAAAAAA"), ("小明", "AAAAAAAA0001"))
check("resolve_ambiguous_name", st.resolve_subject("小明"), ("小明", None))
check("resolve_unique_name", st.resolve_subject("小红"), ("小红", "CCCCCCCC0001"))

mem = make_mem(st)
sid_a = st.get_or_create_session("group:IDA", "group")
sid_b = st.get_or_create_session("group:IDB", "group")
mem.add("小明喜欢喝美式", "profile", 3, sid_a, subject="小明#AAAAAAAA")
mem.add("小明喜欢喝美式", "profile", 3, sid_b, subject="小明#BBBBBBBB")
check("same_name_two_rows", len(st.get_all_memories()), 2)
mem.add("小明喜欢喝美式", "profile", 3, sid_b, subject="小明#AAAAAAAA")
rows = {r["subject_id"]: r["content"] for r in st.get_all_memories()}
check("dedupe_by_id_only", sorted(rows), ["AAAAAAAA0001", "BBBBBBBB0001"])
check("no_cross_id_rewrite", rows["BBBBBBBB0001"], "小明喜欢喝美式")
st.close()

# ---------- 2) 记忆是一本台账：event/profile 都不按来源会话隔离 ----------
st2 = fresh_db("scope.db")
st2.set_actor("AAAAAAAA0001", 2, name="小明")
st2.set_actor("CCCCCCCC0001", 2, name="小红")
mem2 = make_mem(st2)
sid_a = st2.get_or_create_session("group:SCOPEA", "group")
sid_b = st2.get_or_create_session("group:SCOPEB", "group")
mem2.add("约好周六去爬山", "event", 3, sid_a, subject="小明#AAAAAAAA")
mem2.add("小红住在杭州", "profile", 3, sid_a, subject="小红#CCCCCCCC")
check("event_visible_from_any_session",
      [h["content"] for h in mem2.search("爬山")], ["约好周六去爬山"])
check("profile_visible_from_any_session",
      [h["content"] for h in mem2.search("小红")], ["小红住在杭州"])
row = mem2.search("爬山")[0]
check("source_fields", (row["source_session"], row["subject_id"]),
      (sid_a, "AAAAAAAA0001"))
st2.close()

# ---------- 3) profile 读时收敛：同一 subject 只回最新一条 ----------
st3 = fresh_db("collapse.db")
st3.set_actor("AAAAAAAA0001", 2, name="小明")
mem3 = make_mem(st3)
sid = st3.get_or_create_session("group:COLLAPSE", "group")
mem3.add("小明住在杭州", "profile", 3, sid, subject="小明#AAAAAAAA")
mem3.add("小明搬到上海了", "profile", 3, sid, subject="小明#AAAAAAAA")
check("collapse_newest",
      [h["content"] for h in mem3.search("小明")], ["小明搬到上海了"])
st3.close()

# ---------- 4) 向量开启时，没有 embedding 的旧条目仍参与关键词召回 ----------
st4 = fresh_db("hybrid.db")
st4.set_actor("AAAAAAAA0001", 2, name="小明")
mem4 = make_mem(st4, enabled=True)
mem4.embed = lambda text: np.array([1.0, 0.0], dtype=np.float32)
sid = st4.get_or_create_session("group:HYBRID", "group")
st4.add_memory(sid, "小明喜欢喝拿铁", "profile", 3, None, "小明", None,
               subject_id="AAAAAAAA0001", source_session=sid, scope="global")
st4.add_memory(sid, "小明喜欢喝美式", "profile", 3,
               np.array([0.0, 1.0], dtype=np.float32).tobytes(), "小明", None,
               subject_id="AAAAAAAA0001", source_session=sid, scope="global")
hits = mem4.search("拿铁", k=3, min_score=0.35)
check("hybrid_keeps_keyword_only_row", [h["content"] for h in hits], ["小明喜欢喝拿铁"])
st4.close()

# ---------- 4b) 向量矩阵缓存：没写入复用同一张矩阵，写入/删除后重建 ----------
st4b = fresh_db("vec_cache.db")
mem4b = make_mem(st4b, enabled=True)
mem4b.embed = lambda text: np.array([1.0, 0.0], dtype=np.float32)
sid = st4b.get_or_create_session("group:CACHE", "group")
for text, vec in (("喜欢拿铁", [1.0, 0.0]), ("喜欢美式", [0.9, 0.1]), ("无关", [0.0, 1.0])):
    st4b.add_memory(sid, text, "profile", 3,
                    np.array(vec, dtype=np.float32).tobytes(), "", None,
                    source_session=sid, scope="session")
first = mem4b.search("拿铁", k=2)
mat1 = mem4b._vec_mat
rev1 = mem4b._vec_rev
second = mem4b.search("拿铁", k=2)
check("vec_cache_reused", (mem4b._vec_mat is mat1, mem4b._vec_rev == rev1), (True, True))
check("vec_cache_results_same", [h["id"] for h in second], [h["id"] for h in first])
st4b.add_memory(sid, "又一条", "profile", 3,
                np.array([1.0, 0.0], dtype=np.float32).tobytes(), "", None,
                source_session=sid, scope="session")
mem4b.search("拿铁", k=2)
check("vec_cache_rebuild_after_add", mem4b._vec_mat is not mat1, True)
mat2 = mem4b._vec_mat
st4b.delete_memory(st4b.get_all_memories()[0]["id"])  # 面板直接删库也要让缓存失效
mem4b.search("拿铁", k=2)
check("vec_cache_rebuild_after_delete", mem4b._vec_mat is not mat2, True)
st4b.close()

# ---------- 5) min_score=None 时零相关行不进结果，不拿 0 分条目占名额 ----------
st5 = fresh_db("zero.db")
mem5 = make_mem(st5, enabled=True)
mem5.embed = lambda text: np.array([1.0, 0.0], dtype=np.float32)
sid = st5.get_or_create_session("group:ZERO", "group")
st5.add_memory(sid, "无关旧事", "event", 2,
               np.array([0.0, 1.0], dtype=np.float32).tobytes(), "", None,
               source_session=sid, scope="session")
check("zero_score_not_returned",
      mem5.search("今天天气怎么样", k=5, min_score=None), [])
st5.close()


# ---------- 6) 两边都没有稳定 id：同名跨会话不自动改写、不作废 ----------
def commit_with(mem, verdict, sid):
    class _LLM:
        @staticmethod
        def reconcile_memories(items, olds):
            return [verdict]

    mem.llm = _LLM()
    mem.cfg = SimpleNamespace(memory={"max_memories": 800, "forget_after_days": 90,
                                      "sweep_every_writes": 50, "reconcile": True})
    return mem.commit([{"content": "小明喜欢喝美式", "kind": "profile",
                        "subject": "小明"}], sid)


st6 = fresh_db("noid.db")
sid_a = st6.get_or_create_session("group:NOIDA", "group")
sid_b = st6.get_or_create_session("group:NOIDB", "group")
st6.add_memory(sid_b, "小明喜欢喝美式", "profile", 3, None, "小明", None,
               source_session=sid_b)
mem6 = make_mem(st6)
out = commit_with(mem6, {"i": 1, "action": "update", "target": 1,
                         "content": "小明喜欢喝美式"}, sid_a)
check("noid_cross_session_no_update", (out["written"], out["updated"]), (1, 0))
check("noid_cross_session_old_kept",
      [(r["content"], r["source_session"] or r["session_id"])
       for r in st6.get_all_memories()
       if (r["source_session"] or r["session_id"]) == sid_b],
      [("小明喜欢喝美式", sid_b)])
out = commit_with(mem6, {"i": 1, "action": "new", "retire": [1]}, sid_a)
check("noid_cross_session_no_retire", out["retired"], 0)
check("noid_cross_session_old_survives",
      any((r["source_session"] or r["session_id"]) == sid_b
          for r in st6.get_all_memories()), True)
st6.close()

import shutil  # noqa: E402
shutil.rmtree(WORK, ignore_errors=True)
print("FAIL" if FAILURES else "ALL PASS", FAILURES or "")
sys.exit(1 if FAILURES else 0)
