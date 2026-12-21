"""记忆队列与 LLM 合并回归。

覆盖：
- commit 只入队；worker 每 60 秒最多处理一条（写入与合并共用限速），超出间隔才会取下一条
- 合并阈值随条数放宽（0.95 起、每 50 条降 0.01、最低 0.80），且对 profile 同样生效，不再夹 0.95
- 相似簇先入队（同簇 key 去重），由 worker 调一次 LLM 综合成一条；模型说 NO_MERGE 就跳过
- 合并任务异常会重试，3 次失败标记 failed，不再无限每分钟打模型
- 合并范围：profile 按稳定 id（可跨会话）、session 事件按来源会话；跨人不合并
- 合并与检索都跳过已到期条目；旧上限/命中/保留分/遗忘扫描接口已移除
- 后台线程 start_worker/stop_worker 能自动处理队首任务
"""

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import (  # noqa: E402
    TIDY_BASE, TIDY_MIN, WORK_INTERVAL_SEC, MemoryStore, _tidy_threshold,
)

WORK = Path(__file__).resolve().parent / "_memory_queue_test.db"
FAILURES = []
_OPEN: list = []


def check(name, got, want):
    ok = abs(got - want) < 1e-9 if isinstance(want, float) else got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAILURES.append(name)


def fresh_store(llm=None, enabled=False):
    while _OPEN:
        _OPEN.pop().close()
    for p in (WORK, Path(str(WORK) + "-wal"), Path(str(WORK) + "-shm")):
        p.unlink(missing_ok=True)
    storage = Storage(WORK)
    _OPEN.append(storage)
    m = object.__new__(MemoryStore)
    m.cfg = SimpleNamespace(memory={"reconcile": False, "merge": True})
    m.storage = storage
    m.llm = llm
    m.enabled = enabled
    m._reconcile_runs = 0
    return m, storage


class FakeMergeLLM:
    def __init__(self, reply="合并后的一条记忆", boom=False):
        self.reply = reply
        self.boom = boom
        self.calls = []

    def merge_memories(self, items):
        self.calls.append(items)
        if self.boom:
            raise RuntimeError("模型超时")
        return self.reply


def unit(cos, dim=4):
    v = np.zeros(dim, dtype=np.float32)
    v[0] = cos
    v[1] = np.sqrt(max(0.0, 1.0 - cos * cos))
    return v


def mk(mid, content="", kind="profile", subject="", subject_id=None,
       session_id=None, scope="global", ts="2026-12-01 00:00:00", vec=None,
       expires=None):
    return {
        "id": mid, "content": content or mid, "type": kind, "subject": subject,
        "subject_id": subject_id, "session_id": session_id, "scope": scope,
        "source_session": session_id, "ts": ts, "expires_at": expires,
        "embedding": vec.astype(np.float32).tobytes() if vec is not None else None,
    }


# ---------- 1) 动态阈值表 ----------
check("threshold_0", _tidy_threshold(0), TIDY_BASE)
check("threshold_49", _tidy_threshold(49), 0.95)
check("threshold_50", _tidy_threshold(50), 0.94)
check("threshold_450", _tidy_threshold(450), 0.86)
check("threshold_750_min", _tidy_threshold(750), TIDY_MIN)
check("threshold_1000_min", _tidy_threshold(1000), TIDY_MIN)

# ---------- 2) profile 也吃动态阈值：50 条时 0.94 就能入簇（旧实现被 0.95 夹住） ----------
probe = object.__new__(MemoryStore)
probe.enabled = True
probe.cfg = SimpleNamespace(memory={"reconcile": False, "merge": True})
probe.storage = SimpleNamespace()
pair = [
    mk("A", "小明喜欢喝奶茶", subject="小明", subject_id="MING", vec=unit(1.0)),
    mk("B", "小明爱喝奶茶", subject="小明", subject_id="MING", vec=unit(0.945)),
]
filler = [mk(f"F{i}", f"路人{i}的档案", subject=f"路人{i}", subject_id=f"P{i}", vec=unit(1.0))
          for i in range(48)]
_, clusters = probe._similar_clusters(pair + filler, None)
check("profile_dynamic_threshold_050", len(clusters), 1)
_, clusters_high = probe._similar_clusters(pair + filler, 0.95)
check("explicit_threshold_overrides", len(clusters_high), 0)
# 750 条时阈值降到 0.80，余弦 0.82 的 profile 也能合并
pair82 = [
    mk("A", "小明喜欢喝奶茶", subject="小明", subject_id="MING", vec=unit(1.0)),
    mk("B", "小明爱喝奶茶", subject="小明", subject_id="MING", vec=unit(0.82)),
]
filler_big = [mk(f"G{i}", f"路人{i}的档案", subject=f"路人{i}", subject_id=f"Q{i}", vec=unit(1.0))
              for i in range(748)]
thr_big, clusters_big = probe._similar_clusters(pair82 + filler_big, None)
check("threshold_at_750", (round(thr_big, 2), len(clusters_big)), (0.80, 1))

# ---------- 3) 合并范围：跨人不合并，同 id 跨群合并，匿名事件按来源会话 ----------
s, st = fresh_store()
st.set_actor("MINGAAAA0001", 2, name="小明")
st.set_actor("HONGBBBB0001", 2, name="小红")
st.add_memory("group:a", "小明喜欢喝奶茶", "profile", None, "小明", subject_id="MINGAAAA0001", scope="global")
st.add_memory("group:b", "小明喜欢喝奶茶，尤其冰的", "profile", None, "小明", subject_id="MINGAAAA0001", scope="global")
st.add_memory("group:a", "小红喜欢喝奶茶", "profile", None, "小红", subject_id="HONGBBBB0001", scope="global")
# 同名不同 id：正文/关键词再像也不合并
st.add_memory("group:a", "小明喜欢喝奶茶", "profile", None, "小明", subject_id="MING2", scope="global")
groups = s.similar_groups()["groups"]
check("merge_same_id_cross_session", len(groups), 1)
check("merge_same_id_members", sorted(len(g["ids"]) for g in groups), [2])
st.add_memory("group:a", "昨天一起爬山了", "event", None, "", scope="session")
st.add_memory("group:b", "昨天一起爬山了", "event", None, "", scope="session")
check("merge_cross_session_event_skipped", len(s.similar_groups()["groups"]), 1)

# ---------- 4) 入队、同簇去重、worker 调 LLM 合并成一条 ----------
llm = FakeMergeLLM("小明喜欢喝奶茶，尤其冰的")
s, st = fresh_store(llm=llm)
a = st.add_memory(None, "小明喜欢喝奶茶", "profile", None, "小明", subject_id="MING")
b = st.add_memory(None, "小明喜欢喝奶茶，尤其冰的", "profile", None, "小明", subject_id="MING")
out = s.merge_similar()
check("merge_registers_queue", (out["groups"], out["queued"], out["merged"], out["pending"]), (1, 1, 0, 1))
check("merge_does_not_touch_rows_yet", st.count_memories(), 2)
out2 = s.merge_similar()
check("merge_same_cluster_dedup", (out2["groups"], out2["queued"]), (1, 0))
res = s.run_due(now=1000.0)
check("merge_job_kind", (res["kind"], res["status"], res["merged"], res["reduced"]), ("merge", "done", 1, 1))
check("merge_llm_called_once", len(llm.calls), 1)
check("merge_llm_saw_both", len(llm.calls[0]), 2)
rows = st.get_all_memories()
check("merge_rows_left", len(rows), 1)
check("merge_content_from_llm", rows[0]["content"], "小明喜欢喝奶茶，尤其冰的")
check("merge_kept_subject", (rows[0]["subject"], rows[0]["subject_id"]), ("小明", "MING"))
check("merge_queue_clear", s.queue_stats()["pending"], 0)

# ---------- 5) 模型判定不合并：任务跳过，不删条目、不算 failed；同簇不再重复入队 ----------
llm2 = FakeMergeLLM(reply=None)
s, st = fresh_store(llm=llm2)
st.add_memory(None, "阿泽喜欢打篮球", "profile", None, "阿泽", subject_id="AZE")
st.add_memory(None, "阿泽喜欢打篮球，每周三次", "profile", None, "阿泽", subject_id="AZE")
s.merge_similar()
res = s.run_due(now=2000.0)
check("merge_no_merge_skipped", (res["status"], res["merged"], res["reduced"]), ("skipped", 0, 0))
check("merge_no_merge_rows_keep", st.count_memories(), 2)
stats = s.queue_stats()
check("merge_no_merge_not_failed", (stats["pending"], stats["failed"]), (0, 0))
again = s.merge_similar()
check("merge_skipped_cluster_not_requeued", again["queued"], 0)

# ---------- 6) 合并失败重试 3 次后失败；限速间隔内不重复处理 ----------
bad = FakeMergeLLM(boom=True)
s, st = fresh_store(llm=bad)
st.add_memory(None, "阿泽喜欢打篮球", "profile", None, "阿泽", subject_id="AZE")
st.add_memory(None, "阿泽喜欢打篮球，每周三次", "profile", None, "阿泽", subject_id="AZE")
s.merge_similar()
r1 = s.run_due(now=3000.0)
check("merge_fail_attempt1_pending", (r1["status"], r1["attempts"]), ("pending", 1))
check("merge_fail_rate_limited", s.run_due(now=3059.0), None)
r2 = s.run_due(now=3060.0)
check("merge_fail_attempt2_pending", (r2["status"], r2["attempts"]), ("pending", 2))
r3 = s.run_due(now=3120.0)
check("merge_fail_attempt3_failed", (r3["status"], r3["attempts"]), ("failed", 3))
check("merge_fail_rows_keep", st.count_memories(), 2)
check("merge_fail_stats", (s.queue_stats()["pending"], s.queue_stats()["failed"]), (0, 1))
check("merge_fail_no_more_runs", s.run_due(now=9999.0), None)

# ---------- 7) 写入与合并共用限速：每分钟只处理一条 ----------
s, st = fresh_store(llm=FakeMergeLLM("合并正文"))
st.add_memory(None, "小明喜欢喝奶茶", "profile", None, "小明", subject_id="MING")
st.add_memory(None, "小明喜欢喝奶茶，尤其冰的", "profile", None, "小明", subject_id="MING")
s.merge_similar()  # 合并任务先入队
q = s.commit([{"content": "小红养了一只猫", "kind": "profile", "subject": "小红"}])
check("queue_commit_queued", (q["queued"], s.queue_stats()["pending"]), (1, 2))
r_first = s.run_due(now=4000.0)
check("queue_fifo_merge_first", r_first["kind"], "merge")
check("queue_interval_blocks_write", s.run_due(now=4059.0), None)
r_second = s.run_due(now=4000.0 + WORK_INTERVAL_SEC)
check("queue_write_after_minute", (r_second["kind"], r_second["written"]), ("write", 1))
check("queue_write_row_added", st.count_memories(), 2)  # 合并后 1 条 + 新写 1 条

# ---------- 8) 已到期条目不参与合并；检索也跳过 ----------
s, st = fresh_store(llm=FakeMergeLLM("不该合并"))
st.add_memory(None, "过期约定", "event", None, "", expires_at="2020-01-01 00:00:00")
st.add_memory(None, "过期约定", "event", None, "", expires_at="2020-01-01 00:00:00")
check("expired_not_merged", s.merge_similar()["groups"], 0)
check("expired_not_in_queue", s.queue_stats()["pending"], 0)

# ---------- 9) 旧系统接口已彻底移除 ----------
check("no_sweep_api", hasattr(MemoryStore, "sweep"), False)
check("no_usage_api", hasattr(MemoryStore, "usage"), False)
row = st.add_memory(None, "字段检查", "profile")
check("memory_row_no_hit_columns", ("hit_count" in st.get_memory(row) or "last_hit_at" in st.get_memory(row)), False)

# ---------- 9b) merge 默认关：不登记合并任务，只追加+去重（弱模型口径） ----------
s_off, st_off = fresh_store(llm=FakeMergeLLM("合并正文"))
s_off.cfg = SimpleNamespace(memory={"reconcile": False, "merge": False})
st_off.add_memory(None, "小明喜欢喝奶茶", "profile", None, "小明", subject_id="MING")
st_off.add_memory(None, "小明喜欢喝奶茶，尤其冰的", "profile", None, "小明", subject_id="MING")
out_off = s_off.merge_similar()
check("merge_disabled_no_queue", (out_off["queued"], out_off["disabled"], s_off.queue_stats()["pending"]), (0, True, 0))
check("merge_disabled_rows_keep", st_off.count_memories(), 2)
# 预览仍可读（只识别不改库），但自动登记被门控挡住
check("merge_disabled_preview_readable", len(s_off.similar_groups()["groups"]), 1)

# ---------- 10) 后台 worker 线程：启动后自动处理队首任务，stop 能收尾 ----------
s, st = fresh_store(llm=None)
s.commit([{"content": "后台线程写入的一条", "kind": "profile", "subject": "小明"}])
s.start_worker(scan_on_start=False)
try:
    deadline = time.time() + 5
    while time.time() < deadline and st.count_memories() == 0:
        time.sleep(0.05)
    check("worker_thread_processes", st.count_memories(), 1)
finally:
    s.stop_worker()
check("worker_thread_stopped", getattr(s, "_worker_thread", None), None)

while _OPEN:
    _OPEN.pop().close()
for p in (WORK, Path(str(WORK) + "-wal"), Path(str(WORK) + "-shm")):
    p.unlink(missing_ok=True)
print("FAIL" if FAILURES else "ALL PASS", FAILURES or "")
sys.exit(1 if FAILURES else 0)