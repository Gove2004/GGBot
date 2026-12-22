"""记忆队列终态清理与失败重放回归。"""

import atexit
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory.rules import WORK_MAX_ATTEMPTS  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="ggbot_mem_jobs_"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


st = Storage(TMP / "jobs.db")

# 终态行上限：插 230 条 done，留最新 200 条
for i in range(230):
    jid = st.enqueue_memory_job("write", {"content": f"d{i}", "kind": "profile"})
    st.update_memory_job(jid, "done", 0, None)
done = st.list_memory_jobs("done", 500)
check("done_trimmed_to_200", len(done), 200)
check("done_kept_latest", done[0]["payload"].find("d229") >= 0, True)
check("done_stats_trimmed", st.memory_job_stats().get("done"), 200)

# 7 天前的终态行删除，即使不足 200 条
old_id = st.enqueue_memory_job("write", {"content": "old", "kind": "profile"})
st.update_memory_job(old_id, "done", 0, None)
old_ts = (datetime.now() - timedelta(days=8)).strftime("%Y-%m-%d %H:%M:%S")
with st._lock, st._conn() as c:
    c.execute("UPDATE memory_jobs SET updated_at=? WHERE id=?", (old_ts, old_id))
st.prune_terminal_memory_jobs()
check("old_terminal_deleted", any(j["id"] == old_id for j in st.list_memory_jobs("done", 500)),
      False)

# pending 不受清理影响：即使改了时间戳也留着
p_id = st.enqueue_memory_job("write", {"content": "pending", "kind": "profile"})
with st._lock, st._conn() as c:
    c.execute("UPDATE memory_jobs SET updated_at=? WHERE id=?", (old_ts, p_id))
st.prune_terminal_memory_jobs()
check("pending_kept", any(j["id"] == p_id for j in st.list_memory_jobs("pending", 500)), True)

# 失败任务：状态 failed、错误文案保留；重放清零 attempts/error 回 pending
f_id = st.enqueue_memory_job("write", {"content": "fail", "kind": "profile"})
st.update_memory_job(f_id, "failed", WORK_MAX_ATTEMPTS, "boom-runtime")
failed = st.list_memory_jobs("failed", 10)
check("failed_listed", [(j["id"], j["attempts"], j["error"]) for j in failed],
      [(f_id, WORK_MAX_ATTEMPTS, "boom-runtime")])
check("failed_stats", st.memory_job_stats().get("failed"), 1)
check("retry_count", st.retry_failed_memory_jobs(), 1)
check("retry_status_pending", [j["id"] for j in st.list_memory_jobs("pending", 10)
                               if j["id"] == f_id], [f_id])
row = next(j for j in st.list_memory_jobs("pending", 10) if j["id"] == f_id)
check("retry_reset_attempts_error", (row["attempts"], row["error"]), (0, None))
check("failed_cleared", st.memory_job_stats().get("failed"), 0)
check("retry_noop_second", st.retry_failed_memory_jobs(), 0)

# 终态计数跨 done/skipped/failed 共享 200 名额
for i in range(120):
    jid = st.enqueue_memory_job("write", {"content": f"s{i}", "kind": "profile"})
    st.update_memory_job(jid, "skipped", 0, "已停用")
terminal_total = sum(st.memory_job_stats().get(k, 0) for k in ("done", "skipped", "failed"))
check("terminal_total_capped", terminal_total, 200)
st.close()

print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)