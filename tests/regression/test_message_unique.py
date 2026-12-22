"""msg_id 数据库去重回归：部分唯一索引 + INSERT OR IGNORE + 0009 迁移。"""

import atexit
import importlib.util
import shutil
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.migrations.context import Context  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="ggbot_msg_unique_"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


def index_info(db: Path, name: str):
    conn = sqlite3.connect(db)
    try:
        for row in conn.execute("PRAGMA index_list(messages)"):
            if row[1] == name:
                return {"unique": int(row[2]), "partial": int(row[4])}
        return None
    finally:
        conn.close()


# ---------- 1) 新库：索引是唯一且 partial，重复 msg_id 被数据库拒；NULL/空串可多行 ----------
db = TMP / "fresh.db"
st = Storage(db)
check("fresh_index_unique_partial", index_info(db, "idx_messages_msg_id"),
      {"unique": 1, "partial": 1})
sid = st.get_or_create_session("unique-session", "group")
st.add_message(sid, "user", "u1", "第一条", msg_id="dup-1")
st.add_message(sid, "user", "u1", "重复", msg_id="dup-1")
st.add_message(sid, "user", "u1", "空一", msg_id=None)
st.add_message(sid, "user", "u1", "空二", msg_id=None)
st.add_message(sid, "user", "u1", "空串一", msg_id="")
st.add_message(sid, "user", "u1", "空串二", msg_id="")
rows = st.get_recent_messages(sid, 50)
check("dup_insert_ignored", sum(1 for r in rows if r["msg_id"] == "dup-1"), 1)
check("first_row_kept", [r["content"] for r in rows if r["msg_id"] == "dup-1"], ["第一条"])
check("null_msg_id_allowed", sum(1 for r in rows if r["msg_id"] is None), 2)
check("empty_msg_id_allowed", sum(1 for r in rows if r["msg_id"] == ""), 2)
check("add_message_returns_existing_id",
      st.add_message(sid, "user", "u1", "再重复", msg_id="dup-1"),
      [r["id"] for r in rows if r["msg_id"] == "dup-1"][0])

# DB 层直插重复也要被唯一索引挡住
conn = sqlite3.connect(db)
try:
    try:
        conn.execute("INSERT INTO messages(session_id, role, sender, content, msg_id) "
                     "VALUES(?,?,?,?,?)", (sid, "user", "u1", "硬塞", "dup-1"))
        conn.commit()
        raised = False
    except sqlite3.IntegrityError:
        raised = True
    check("direct_duplicate_rejected", raised, True)
finally:
    conn.close()

# 并发写同一条：只落一行，一路 created=True
results = []
lock = threading.Lock()


def worker(i):
    out = st.add_message(sid, "user", f"u{i}", f"并发{i}", msg_id="race-1", with_status=True)
    with lock:
        results.append(out)


threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("race_single_row", sum(1 for r in st.get_recent_messages(sid, 100)
                            if r["msg_id"] == "race-1"), 1)
check("race_single_created", sum(1 for _id, created in results if created), 1)
check("race_same_row_id", len({rid for rid, _c in results}), 1)

# 给已存在但先到的是非 @ 行补 @：mark_message_at 仍只改不插
st.add_message(sid, "user", "u2", "先到全量", msg_id="late-at-1", is_at=False)
st.mark_message_at("late-at-1", "ev-1")
row = next(r for r in st.get_recent_messages(sid, 100) if r["msg_id"] == "late-at-1")
check("late_at_marked_single", (row["is_at"], row["passive_ok"], row["event_id"]), (1, 1, "ev-1"))
st.close()

# ---------- 2) 0009 迁移：旧库重复行合并 + 唯一索引 ----------
mig_path = ROOT / "ggbot" / "migrations" / "versions" / "0009_messages_msg_id_unique.py"
spec = importlib.util.spec_from_file_location("mig0009", mig_path)
mig = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mig)

old_root = TMP / "old_project"
(old_root / "db").mkdir(parents=True)
old_db = old_root / "db" / "ggbot.db"
conn = sqlite3.connect(old_db)
conn.executescript("""
CREATE TABLE messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT, role TEXT, sender TEXT, content TEXT, msg_id TEXT,
  event_id TEXT, is_at INTEGER DEFAULT 0, passive_ok INTEGER DEFAULT 0, ts TEXT
);
INSERT INTO messages(session_id, role, sender, content, msg_id, is_at, passive_ok)
  VALUES('s','user','u','m1早','m1',0,0);
INSERT INTO messages(session_id, role, sender, content, msg_id, event_id, is_at, passive_ok)
  VALUES('s','user','u','m1重复@','m1','ev2',1,1);
INSERT INTO messages(session_id, role, sender, content, msg_id)
  VALUES('s','user','u','m2','m2');
INSERT INTO messages(session_id, role, sender, content, msg_id)
  VALUES('s','user','u','无id1',NULL);
INSERT INTO messages(session_id, role, sender, content, msg_id)
  VALUES('s','user','u','无id2',NULL);
INSERT INTO messages(session_id, role, sender, content, msg_id)
  VALUES('s','user','u','空1','');
INSERT INTO messages(session_id, role, sender, content, msg_id)
  VALUES('s','user','u','空2','');
""")
conn.commit()
conn.close()

ctx = Context(old_root, old_db, dry_run=False)
mig.apply(ctx)
ctx.flush()
conn = sqlite3.connect(old_db)
conn.row_factory = sqlite3.Row
rows = [dict(r) for r in conn.execute("SELECT * FROM messages ORDER BY id")]
conn.close()
check("migration_deduped_m1", sum(1 for r in rows if r["msg_id"] == "m1"), 1)
m1 = next(r for r in rows if r["msg_id"] == "m1")
check("migration_m1_first_kept", m1["content"], "m1早")
check("migration_m1_at_merged", (m1["is_at"], m1["passive_ok"], m1["event_id"]), (1, 1, "ev2"))
check("migration_kept_m2", sum(1 for r in rows if r["msg_id"] == "m2"), 1)
check("migration_kept_null", sum(1 for r in rows if r["msg_id"] is None), 2)
check("migration_kept_empty", sum(1 for r in rows if r["msg_id"] == ""), 2)
check("migration_index_unique_partial", index_info(old_db, "idx_messages_msg_id"),
      {"unique": 1, "partial": 1})
mig.apply(Context(old_root, old_db, dry_run=False))  # 幂等重跑
check("migration_idempotent", len(rows), 6)

# dry-run 不动库
dry_db = TMP / "dry.db"
conn = sqlite3.connect(dry_db)
conn.executescript("""
CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
  sender TEXT, content TEXT, msg_id TEXT, event_id TEXT, is_at INTEGER DEFAULT 0,
  passive_ok INTEGER DEFAULT 0, ts TEXT);
INSERT INTO messages(session_id, role, sender, content, msg_id) VALUES('s','user','u','a','x');
INSERT INTO messages(session_id, role, sender, content, msg_id) VALUES('s','user','u','b','x');
""")
conn.commit()
conn.close()
mig.apply(Context(TMP, dry_db, dry_run=True))
conn = sqlite3.connect(dry_db)
n_dry = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
conn.close()
check("migration_dry_run_no_write", n_dry, 2)

print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)