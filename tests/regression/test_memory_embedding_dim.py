"""记忆向量维度守卫与 reindex 回归。

换过嵌入模型后库里混放旧维（4 维）与新维（8 维）向量：
- 检索快照跳过异维向量、关键词仍可召回旧行
- 写入去重/候选、相似合并不因维度不一致抛错（合并按关键词退回）
- reindex_embeddings 用当前模型把全库统一成新维度；空库安全；未启用报错
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore  # noqa: E402

WORK = Path(__file__).resolve().parent / "_memory_dim_test.db"
OPEN = []
FAIL = []


def check(name, got, want):
    ok = abs(got - want) < 1e-9 if isinstance(want, float) else got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


def vec(dim, first=1.0, second=0.0):
    v = np.zeros(dim, dtype=np.float32)
    v[0] = first
    if dim > 1:
        v[1] = second
    return v


class FakeEmbedding:
    def __init__(self, dim=8):
        self.dim = dim
        self.calls = 0

    def embed_batch(self, texts):
        self.calls += 1
        return [vec(self.dim, 1.0, 0.2) for _ in texts]


class StubLLM:
    def reconcile_memories(self, items, old_items, session=None):
        return []


def fresh(enabled=True, dim=8):
    while OPEN:
        OPEN.pop().close()
    for p in (WORK, Path(str(WORK) + "-wal"), Path(str(WORK) + "-shm")):
        p.unlink(missing_ok=True)
    storage = Storage(WORK)
    OPEN.append(storage)
    m = object.__new__(MemoryStore)
    m.cfg = SimpleNamespace(
        memory={"reconcile": False, "merge": True},
        embedding={"provider": "test", "model": "fake"},
    )
    m.storage = storage
    m.llm = StubLLM()
    m._embedding = FakeEmbedding(dim)
    m.model = "fake"
    m.base_url = ""
    m.batch_size = 32
    m.client = None
    m.enabled = enabled
    m._reconcile_runs = 0
    return m, storage


# ---------- 1) 混放维度：检索 / 合并 / 写入都不抛错 ----------
m, st = fresh()
# 新维行先落库：快照以 8 维建矩阵，旧 4 维行被跳过
new8 = st.add_memory(None, "小明喜欢喝奶茶，尤其冰的", "profile", vec(8).tobytes(), "小明",
                     subject_id="MING")
old4 = st.add_memory(None, "小明喜欢喝奶茶", "profile", vec(4).tobytes(), "小明",
                     subject_id="MING")
old4b = st.add_memory(None, "小红喜欢爬山", "profile", vec(4).tobytes(), "小红",
                      subject_id="HONG")

hits = m.search("爬山", k=5)
check("search_mixed_no_throw", isinstance(hits, list), True)
check("search_keyword_hits_old", any(h["id"] == old4b for h in hits), True)
snap_rows, mat, pos = m._memory_snapshot()
check("snapshot_rows_all", len(snap_rows), 3)
check("snapshot_skips_old_dim", new8 in pos and old4 not in pos, True)
check("snapshot_mat_new_dim", mat.shape, (1, 8))

groups = m.similar_groups()["groups"]
check("similar_groups_mixed_no_throw", len(groups), 1)
check("similar_groups_pair_keyword_fallback", sorted(groups[0]["ids"]),
      sorted([old4, new8]))

# 写入（add）：新 8 维查询遇到旧 4 维行不抛错；同正文去重只跟同维向量比
mid_new = m.add("小刚喜欢打篮球", "profile", None, "小刚")
check("add_after_mixed_rows", st.get_memory(mid_new) is not None, True)
check("add_new_row_dim", len(st.get_memory(mid_new)["embedding"]), 8 * 4)

# run_due 写入路径（_candidates 会跳过异维；_nearest 会跳过异维）
m.cfg = SimpleNamespace(
    memory={"reconcile": True, "merge": False},
    embedding={"provider": "test", "model": "fake"},
)
q = m.commit([{"content": "小明改喝美式了", "kind": "profile", "subject": "小明"}])
check("commit_queued", q["queued"], 1)
res = m.run_due(now=1000.0)
check("run_due_write_ok", (res["kind"], res["written"]), ("write", 1))
check("rows_after_write", st.count_memories(), 5)

# ---------- 2) reindex：全库统一成当前维度 ----------
m2, st2 = fresh(enabled=True, dim=8)
st2.add_memory(None, "旧向量一", "profile", vec(4).tobytes(), "甲")
st2.add_memory(None, "旧向量二", "event", vec(4).tobytes(), "")
before = [len(r["embedding"]) for r in st2.get_all_memories()]
check("reindex_before_dim", before, [16, 16])
out = m2.reindex_embeddings()
check("reindex_result", out, {"total": 2, "updated": 2, "dim": 8})
after = [len(r["embedding"]) for r in st2.get_all_memories()]
check("reindex_after_dim", after, [32, 32])
check("reindex_cache_rev", m2._memory_snapshot()[1].shape, (2, 8))

# 空库：不调嵌入，安全返回零
m3, _ = fresh(enabled=True, dim=8)
out_empty = m3.reindex_embeddings()
check("reindex_empty", out_empty, {"total": 0, "updated": 0, "dim": 0})
check("reindex_empty_no_embed_call", m3._embedding.calls, 0)

# 未启用 embedding：明确报错
m4, _ = fresh(enabled=False, dim=8)
err = None
try:
    m4.reindex_embeddings()
except ValueError as e:
    err = str(e)
check("reindex_disabled_raises", "未启用" in (err or ""), True)

while OPEN:
    OPEN.pop().close()
for p in (WORK, Path(str(WORK) + "-wal"), Path(str(WORK) + "-shm")):
    p.unlink(missing_ok=True)
print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)