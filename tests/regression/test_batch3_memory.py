"""第三批回归：记忆矩阵复用/合并降频、会话聚合查询与索引、可观测性、收口项。"""

import asyncio
import atexit
import gc
import io
import json
import logging
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.presence.context import ContextBuilder  # noqa: E402
from ggbot.core.runtime_stats import runtime  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore  # noqa: E402
from ggbot.llm.memory import reconcile as reconcile_mod  # noqa: E402
from ggbot.llm.memory.rules import META_MERGE_SCAN  # noqa: E402
from ggbot.util.logging_setup import (  # noqa: E402
    SessionFormatter, bind_turn_id, current_turn_id, reset_turn_id,
)

WORK = Path(tempfile.mkdtemp(prefix="ggbot_b3_"))
atexit.register(shutil.rmtree, WORK, ignore_errors=True)
_OPEN = []
FAIL = []


def check(name, got, want=True):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


def unit(*xs):
    v = np.array(xs, dtype=np.float32)
    return v / np.linalg.norm(v)


def fresh(name, enabled=True):
    while _OPEN:
        _OPEN.pop().close()
    db = WORK / name
    for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        p.unlink(missing_ok=True)
    st = Storage(db)
    _OPEN.append(st)
    m = object.__new__(MemoryStore)
    m.cfg = SimpleNamespace(memory={"reconcile": True, "merge": True})
    m.storage = st
    m.llm = None
    m.enabled = enabled
    m._reconcile_runs = 0
    return m, st


# ---------- 1) 缓存矩阵复用 + 异维守卫不退化 ----------
m, st = fresh("matrix.db")
st.add_memory(None, "old four dim", "profile", unit(1, 0, 0, 0).tobytes(), "A", subject_id="OLDA")
st.add_memory(None, "new one", "profile", unit(1, 0).tobytes(), "B", subject_id="NEWB")
st.add_memory(None, "new two", "profile", unit(0.8, 0.6).tobytes(), "C", subject_id="NEWC")
# 首个向量是 4 维：_memory_snapshot 以 4 维建矩阵
_, mat, pos = m._memory_snapshot()
check("snapshot_first_dim", int(mat.shape[1]), 4)
sims = m._matrix_sims(unit(1, 0, 0, 0))
check("matrix_sims_ok", sims is not None and abs(sims[list(pos)[0]] - 1.0) < 1e-5, True)
check("matrix_sims_dim_mismatch_none", m._matrix_sims(unit(1, 0)), None)

# 写路径候选在查询维度=4 时用矩阵，且只命中同维
cands = m._candidates({"content": "q", "kind": "profile", "subject": "A",
                       "subject_id": "OLDA", "session_id": None}, unit(1, 0, 0, 0), st.get_all_memories())
check("candidates_matrix_ok", any(c["content"] == "old four dim" for c in cands), True)
check("candidates_skips_other_dim", all(c["content"] != "new two" for c in cands), True)

# 查询维度=2 与缓存矩阵维度不符：退回逐行向量打分，仍能命中 2 维新数据并跳过 4 维旧数据
cands2 = m._candidates({"content": "q", "kind": "profile", "subject": None,
                        "subject_id": None, "session_id": None}, unit(0.8, 0.6), st.get_all_memories())
check("candidates_dim_fallback_hits_same_dim",
      any(c["content"] == "new two" for c in cands2) and not any(c["content"] == "old four dim" for c in cands2), True)
# 去重 _nearest 在 2 维查询下也不能抛 ValueError（混维库）
dup = m._nearest(unit(1, 0), "profile", "B", None, 0.95, st.get_all_memories(),
                     subject_id="NEWB")
check("nearest_mixed_dim_no_error", dup is not None and dup[0]["content"] == "new one", True)
# 写入候选缓存不重复回表：同一 revision 下 _matrix_sims 复用 snapshot 矩阵对象
mat_before = m._vec_mat
m._matrix_sims(unit(1, 0))
check("matrix_cache_reused", m._vec_mat is mat_before, True)


def keyname(blob):
    return np.frombuffer(blob, dtype=np.float32)


# _pairwise_sims 与逐对 _pair_sim 同口径（同维余弦 + 异维/缺失关键词回落）
rows = [
    {"id": "1", "content": "小明喜欢喝奶茶", "embedding": unit(1, 0, 0).tobytes()},
    {"id": "2", "content": "小明喜欢喝奶茶，尤其冰的", "embedding": unit(0.9, 0.2, 0.1).tobytes()},
    {"id": "3", "content": "小明爱喝奶茶", "embedding": unit(1, 0).tobytes()},
    {"id": "4", "content": "小红养了一只猫", "embedding": None},
]
mat_sims = m._pairwise_sims(rows)
for i in range(len(rows)):
    for j in range(i + 1, len(rows)):
        a = m._pair_sim(rows[i], rows[j])
        b = mat_sims[i][j]
        if abs(a - b) > 1e-4:
            check(f"pairwise_matches_{i}_{j}", round(b, 4), round(a, 4))
check("pairwise_all_match", True, True)

# ---------- 2) 相似合并扫描降频 ----------
m2, st2 = fresh("scan.db", enabled=False)
calls = {"n": 0}
orig = m2.enqueue_similar_merges


def counting(*a, **kw):
    calls["n"] += 1
    return orig(*a, **kw)


m2.enqueue_similar_merges = counting
out1 = m2._scan_similar_merges(now=1000.0)
check("scan_first_runs", out1 is not None and calls["n"], 1)
check("scan_meta_saved", st2.get_meta(META_MERGE_SCAN) == "1000.0", True)
check("scan_throttled_within_600", (m2._scan_similar_merges(now=1599.0), calls["n"]), (None, 1))
out3 = m2._scan_similar_merges(now=1600.0)
check("scan_runs_after_interval", out3 is not None and calls["n"], 2)
m2._scan_similar_merges(now=1600.5, force=True)
check("scan_force_ignores_interval", calls["n"], 3)

# 写入成功后 worker 走同一套限频
m3, st3 = fresh("scan_due.db", enabled=False)
llm3 = SimpleNamespace(reconcile_memories=lambda items, olds, session=None: [])


class QLLM:
    def __init__(self):
        self.merge_calls = 0

    def reconcile_memories(self, items, olds, session=None):
        return [{"i": it["i"], "action": "new"} for it in items]

    def merge_memories(self, items):
        self.merge_calls += 1
        return items[0]["content"]


m3.llm = QLLM()
m3.cfg = SimpleNamespace(memory={"reconcile": True, "merge": True})
sc = {"n": 0}
orig3 = m3.enqueue_similar_merges


def counting3(*a, **kw):
    sc["n"] += 1
    return orig3(*a, **kw)


m3.enqueue_similar_merges = counting3
m3.commit([{"content": "小红养了一只猫", "kind": "profile", "subject": "小红"}])
r1 = m3.run_due(now=5000.0)
r2 = m3.commit([{"content": "小刚养了一只狗", "kind": "profile", "subject": "小刚"}])
r2 = m3.run_due(now=5060.0)
check("worker_scan_count_throttled", sc["n"], 1)
m3.commit([{"content": "小丽养了一只兔", "kind": "profile", "subject": "小丽"}])
m3.run_due(now=5660.0)
check("worker_scan_runs_after_10min", sc["n"], 2)

# ---------- 3) reconcile 拆分 ----------
write_src = (ROOT / "ggbot/llm/memory/write.py").read_text(encoding="utf-8")
rec_src = (ROOT / "ggbot/llm/memory/reconcile.py").read_text(encoding="utf-8")
check("write_split_mixin", "class WriteMixin(ReconcileMixin)" in write_src)
check("write_no_reconcile_def", "def _reconcile(" not in write_src and "def _nearest(" not in write_src)
check("reconcile_has_methods", all(f"def {n}(" in rec_src for n in
                                  ("_nearest", "_candidates", "_reconcile", "_retire_allowed", "_same_person_target")))
check("write_line_budget", len(write_src.splitlines()) < 330, True)

# ---------- 4) live_snapshot 估算合并为 3 次 ----------


class FakeLLM:
    def __init__(self):
        self.calls = 0

    def estimate_messages_tokens(self, messages):
        self.calls += 1
        return 10 * len(messages)


class FakeCtxStorage:
    def backlog_sessions(self):
        return [{"session_id": "group:G1", "pending": 1}]

    def list_sessions(self, limit=20):
        return [{"id": "group:G1"}]

    def get_backlog_messages(self, sid, limit):
        return [{"role": "user", "content": "在吗", "sender_name": "小明", "ts": ""}]

    def get_archive_cursor(self, sid):
        return 0

    def get_recent_messages_after(self, sid, n, cursor):
        return []


cfg = SimpleNamespace(
    llm={"system_prompt": "人设"},
    context={"max_history_messages": 10, "token_budget": 1000},
    memory={"inject": True},
)
fl = FakeLLM()
ctx = ContextBuilder(cfg, FakeCtxStorage(), fl, memory=None)
snap = ctx.live_snapshot()
check("live_snapshot_estimate_calls", fl.calls, 3)
check("live_snapshot_tokens_sum", snap["tokens"], sum(snap["token_parts"].values()))
check("live_snapshot_tokens_value", snap["tokens"], 20)

# ---------- 5) runtime 可观测性字段 ----------
before = runtime.snapshot()
runtime.llm_failed()
runtime.send_failed()
runtime.set_backlog(memory_queue_pending=3, waiting=2)
after = runtime.snapshot()
check("runtime_llm_failures_delta", after["llm_failures"] - before["llm_failures"], 1)
check("runtime_send_failures_delta", after["send_failures"] - before["send_failures"], 1)
check("runtime_backlog_fields", (after["memory_queue_pending"], after["waiting"]), (3, 2))

# ---------- 6) 日志 turn_id ----------
stream = io.StringIO()
h = logging.StreamHandler(stream)
h.setFormatter(SessionFormatter())
lg = logging.getLogger("ggbot.test.b3turn")
lg.handlers = [h]
lg.propagate = False
lg.setLevel(logging.DEBUG)
check("turn_id_empty_outside", current_turn_id(), "")
tok = bind_turn_id("a1b2c3")
try:
    check("turn_id_current", current_turn_id(), "a1b2c3")
    lg.info("群聊#8825 回合开始")
finally:
    reset_turn_id(tok)
lg.info("群聊#8825 普通日志")
text = stream.getvalue()
check("turn_log_prefixed", "[回合 a1b2c3] 群聊#8825 回合开始" in text, True)
check("turn_log_after_reset_clean", "普通日志" in text and "[回合 a1b2c3] 群聊#8825 普通日志" not in text, True)

# ---------- 7) 保留策略独立周期任务 ----------
main_src = (ROOT / "main.py").read_text(encoding="utf-8")
arch_src = (ROOT / "ggbot/core/presence/archiver.py").read_text(encoding="utf-8")
check("main_retention_loop", "async def _retention_loop" in main_src and "retention_task" in main_src
      and "RETENTION_SWEEP_SEC" in main_src)
check("main_retention_done_in_finally", "await _cancel_and_wait(task)" in main_src
      and "for task in (schedule_scan, cleanup_task, retention_task, web_task)" in main_src)
check("archiver_no_longer_trims", "_trim_retention" not in arch_src and "trim_messages" not in arch_src)

# ---------- 8) 会话列表聚合查询与新索引 ----------
m4, st4 = fresh("sessions.db", enabled=False)
sids = []
expect = {}
for i in range(50):
    sid = st4.get_or_create_session(f"group:S{i:02d}", "group")
    sids.append(sid)
    st4.add_message(sid, "user", f"u{i}", f"hi {i}", ts=f"2024-01-{(i % 28) + 1:02d} 10:00:{i:02d}",
                    reply_state="answered")
    st4.add_message(sid, "assistant", "bot", f"yo {i}", ts=f"2024-01-{(i % 28) + 1:02d} 10:01:{i:02d}")
    if i % 5 == 0:
        st4.add_message(sid, "user", f"w{i}", f"wait {i}",
                        ts=f"2024-02-{(i % 28) + 1:02d} 12:00:{i:02d}",
                        reply_state="waiting")
        expect[sid] = (3, 1, "user")
    else:
        expect[sid] = (2, 0, "assistant")
rows = st4.list_sessions(60)
by_id = {r["id"]: r for r in rows}
check("sessions_count", len(rows), 50)
check("sessions_fields_consistent",
      all((by_id[sid]["message_count"], by_id[sid]["waiting_count"], by_id[sid]["last_role"]) == exp
          for sid, exp in expect.items()), True)
check("sessions_waiting_count", sum(int(r["waiting_count"]) for r in rows), 10)
check("sessions_last_message",
      all(r["last_message"] and r["last_message"].startswith(("wait", "yo")) for r in rows), True)
one = st4.get_session(sids[0])
check("get_session_aggregates", (one["message_count"], one["waiting_count"], one["last_ts"] is not None),
      (3, 1, True))
list_src = (ROOT / "ggbot/core/storage_dao/sessions.py").read_text(encoding="utf-8")
check("list_sessions_no_correlated_subqueries",
      "WITH agg AS" in list_src and "(SELECT COUNT(*) FROM messages m WHERE m.session_id=s.id)" not in list_src)
idx_names = set()
with sqlite3.connect(st4.db_path) as c:
    for tbl in ("memories", "messages"):
        idx_names |= {r[1] for r in c.execute(f"PRAGMA index_list({tbl})")}
for need in ("idx_memories_session_id", "idx_memories_type", "idx_memories_subject",
             "idx_messages_msg_id", "idx_messages_session"):
    check(f"index_{need}", need in idx_names, True)
win_src = (ROOT / "ggbot/core/presence/window.py").read_text(encoding="utf-8")
check("panel_rows_light_query", "list_session_options(60)" in win_src and "list_sessions(60)" not in win_src)

# ---------- 9) 小项：qq_onboard 502 不回原始异常 ----------
onb = (ROOT / "ggbot/web/qq_onboard.py").read_text(encoding="utf-8")
check("onboard_502_no_raw_exc", "detail=\"创建扫码任务失败，请稍后重试\"" in onb
      and 'f"创建扫码任务失败：{exc}"' not in onb and "logger.exception" in onb)

# ---------- 10) 日志行 key 用偏移，同内容行不重键 ----------
lg_src = (ROOT / "ggbot/web/static/js/logs.js").read_text(encoding="utf-8")
check("logs_key_uses_offset", "l.offset != null" in lg_src and "${l.offset}|${base}" in lg_src)
node = shutil.which("node")
if node:
    sm = re.search(r"function logKey\(l\) \{[\s\S]*?\n\}", lg_src)
    script = (sm.group(0) if sm else "") + """
const a = {ts: "2026-01-01 00:00:00,000", level: "INFO", session: "系统", content: "same", offset: 10};
const b = {ts: "2026-01-01 00:00:00,000", level: "INFO", session: "系统", content: "same", offset: 20};
if (logKey(a) === logKey(b)) { console.error("duplicate keys"); process.exit(1); }
if (logKey({ts: "x", level: "INFO", session: "", content: "c"}) !== "x|INFO||c") process.exit(1);
"""
    r = subprocess.run([node, "-e", script], capture_output=True, text=True)
    check("logs_duplicate_keys_distinct", r.returncode, 0)

print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)