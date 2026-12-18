"""一次性迁移：旧 memories 表补身份/来源/作用域，歧义不合并，完全重复才删。"""

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

spec = importlib.util.spec_from_file_location(
    "m0002_memory_identity",
    ROOT / "ggbot" / "migrations" / "versions" / "0002_memory_identity.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

WORK = Path(__file__).resolve().parent / "_mem_migration_test"
WORK.mkdir(parents=True, exist_ok=True)
FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAILURES.append(name)


DB = WORK / "old.db"
for p in (DB, Path(str(DB) + "-wal"), Path(str(DB) + "-shm")):
    p.unlink(missing_ok=True)
for p in WORK.glob("old.db.bak-*"):
    p.unlink(missing_ok=True)
for p in WORK.glob("memory_identity_migration_*.json"):
    p.unlink(missing_ok=True)

conn = sqlite3.connect(DB)
conn.executescript("""
CREATE TABLE actors(openid TEXT PRIMARY KEY, name TEXT, level INTEGER DEFAULT 2,
                    note TEXT, updated_at TEXT);
CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
                      sender TEXT, sender_name TEXT, content TEXT, ts TEXT);
CREATE TABLE memories(id TEXT PRIMARY KEY, session_id TEXT, type TEXT, content TEXT,
                      embedding BLOB, importance INTEGER DEFAULT 1, ts TEXT, subject TEXT,
                      hit_count INTEGER DEFAULT 0, last_hit_at TEXT, expires_at TEXT);
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
""")
conn.executemany("INSERT INTO actors(openid,name,level) VALUES(?,?,2)",
                 [("AAAAAAAA0001", "小明"), ("BBBBBBBB0001", "小明"),
                  ("CCCCCCCC0001", "小红")])
conn.execute("INSERT INTO messages(session_id,role,sender,sender_name,content,ts)"
             " VALUES('group:A','user','AAAAAAAA0001','小明','hi','2026-11-29 10:00:00')")
rows = [
    ("m1", "group:A", "profile", "小明喜欢喝美式", 3, "2026-11-29 10:01:00", "小明#AAAAAAAA"),
    ("m2", "group:B", "profile", "小明住在杭州", 2, "2026-11-29 10:02:00", "小明"),
    ("m3", None, "profile", "小红养了一只猫", 3, "2026-11-29 10:03:00", "小红"),
    ("m4", None, "profile", "小红养了一只猫", 2, "2026-11-29 10:04:00", "小红"),
    ("m5", "group:A", "event", "约好周六爬山", 2, "2026-11-29 10:05:00", "小明#AAAAAAAA"),
    ("m6", "group:B", "event", "约好周六爬山", 2, "2026-11-29 10:06:00", "小明#AAAAAAAA"),
    ("m7", None, "profile", "小红养了一只猫咪", 2, "2026-11-29 10:07:00", "小红"),
]
conn.executemany(
    "INSERT INTO memories(id,session_id,type,content,importance,ts,subject)"
    " VALUES(?,?,?,?,?,?,?)", rows)
conn.commit()
conn.close()

out = mod.migrate(DB, backup=False, force=True)
check("columns_added", sorted(out["columns_added"]),
      ["scope", "source_msg_id", "source_session", "subject_id"])
check("ambiguous_count", out["ambiguous"], 1)
check("deduped_count", out["deduped"], 1)
check("report_exists", Path(out["report"]).exists(), True)
report = json.loads(Path(out["report"]).read_text(encoding="utf-8"))
check("ambiguous_listed", report["ambiguous"][0]["id"], "m2")
check("exact_duplicate_kept", len(report["exact_duplicates"]), 1)
check("near_duplicate_listed", len(report["near_duplicates"]) >= 1, True)

conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row
by_id = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM memories")}
check("tagged_subject_id", by_id["m1"]["subject_id"], "AAAAAAAA0001")
check("tagged_display_name", by_id["m1"]["subject"], "小明")
check("ambiguous_no_id", by_id["m2"]["subject_id"], None)
check("unique_name_resolved", by_id["m3"]["subject_id"], "CCCCCCCC0001")
check("exact_duplicate_removed", sorted(by_id), ["m1", "m2", "m3", "m5", "m6", "m7"])
check("event_scope", (by_id["m5"]["source_session"], by_id["m5"]["scope"]),
      ("group:A", "session"))
check("cross_session_event_not_merged", by_id["m6"]["source_session"], "group:B")
conn.close()

again = mod.migrate(DB, backup=False)
check("second_run_skipped", again.get("skipped"), True)
again2 = mod.migrate(DB, backup=False, force=True)
check("force_rerun_idempotent", again2["deduped"], 0)
check("backup_created", Path(mod.migrate(DB, backup=True, force=True)["backup"]).exists(), True)

import shutil  # noqa: E402
shutil.rmtree(WORK, ignore_errors=True)
print("FAIL" if FAILURES else "ALL PASS", FAILURES or "")
sys.exit(1 if FAILURES else 0)
