"""一次性迁移系统回归：注册顺序、dry-run、备份、台账、校验和、锁、工具目录搬迁与库版本闸门。"""

import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.core.storage_meta import DB_SCHEMA_VERSION  # noqa: E402
from ggbot.migrations import runner  # noqa: E402
from ggbot.migrations.context import MigrationError  # noqa: E402

FAILURES = []


def check(name, cond, detail=""):
    ok = bool(cond)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        FAILURES.append(name)


def make_old_db(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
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
    conn.execute("INSERT INTO actors(openid,name,level) VALUES('AAAA0001','小明',2)")
    rows = [
        ("m1", "group:A", "profile", "小明喜欢喝美式", 3, "2026-11-29 10:01:00", "小明#AAAA"),
        ("m2", "group:A", "event", "约好周六爬山", 2, "2026-11-29 10:05:00", "小明"),
    ]
    conn.executemany(
        "INSERT INTO memories(id,session_id,type,content,importance,ts,subject)"
        " VALUES(?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()


def test_registry_order():
    ids = [m.id for m in runner.discover()]
    check("registry_order", ids == ["0001_config_limits", "0002_memory_identity",
                                    "0003_tool_dirs", "0004_remove_pricing",
                                    "0005_memory_queue", "0006_memory_session_scope",
                                    "0007_remove_life_plan", "0008_memory_permanent",
                                    "0009_messages_msg_id_unique"], ids)
    check("registry_has_desc", all(m.description for m in runner.discover()))


def test_dry_run_and_full(tmp: Path):
    root = tmp / "project"
    (root / "db").mkdir(parents=True)
    (root / "tool" / "schedule").mkdir(parents=True)
    (root / "tool" / "task").mkdir(parents=True)
    (root / "tool" / "remind").mkdir(parents=True)
    (root / "tool" / "schedule" / "conflict.txt").write_text("keep", encoding="utf-8")
    (root / "tool" / "task" / "a.txt").write_text("moved", encoding="utf-8")
    (root / "tool" / "remind" / "conflict.txt").write_text("old", encoding="utf-8")

    cfg_path = root / "db" / "config.json"
    cfg_path.write_text(json.dumps({
        "behavior": {"presence": {"proactive_per_minute": 6, "proactive_per_day": 1000,
                                  "max_unread_per_turn": 8},
                     "backlog": {"online_max_messages": 16}},
        "life": {"max_writes_per_day": 6},
        "models": {
            "chat": {"context": {"message_format": "pipe"},
                     "pricing": {"currency": "¥", "input_per_mtok": 2}},
            "aux": {"pricing": {}},
        },
        "memory": {"max_memories": 800, "max_per_subject": 12},
        "web": {"token": "本机令牌"},
    }, ensure_ascii=False), encoding="utf-8")
    sched_path = root / "tool" / "schedule" / "config.json"
    sched_path.write_text(json.dumps({
        "max_pending": 20, "min_interval_sec": 300,
        "max_self_per_day": 5, "max_wake_per_day": 50,
        "levels": {"task_add": 4, "web_search": 2, "clear_context": 3},
    }, ensure_ascii=False), encoding="utf-8")
    db = root / "db" / "ggbot.db"
    make_old_db(db)

    # dry-run：列出改动但不写配置、不写台账、不搬目录、不备份
    buf = io.StringIO()
    with redirect_stdout(buf):
        res = runner.run(root, dry_run=True)
    out = buf.getvalue()
    check("dry_run_result", res["dry_run"] and len(res["pending"]) == 9, res)
    check("dry_run_output", "proactive_per_minute 6 -> 20" in out and "[dry-run]" in out)
    check("dry_run_no_write", json.loads(cfg_path.read_text(encoding="utf-8"))
          ["behavior"]["presence"]["proactive_per_minute"] == 6)
    check("dry_run_no_ledger", not (root / "db" / "migrations.json").exists())
    check("dry_run_no_move", (root / "tool" / "task" / "a.txt").is_file())

    # 正式执行：备份 + 三项依次执行 + 台账 + 目录搬迁 + 改库 + 版本号对齐
    buf = io.StringIO()
    with redirect_stdout(buf):
        res = runner.run(root)
    out = buf.getvalue()
    check("full_applied", res["applied"] == ["0001_config_limits", "0002_memory_identity",
                                             "0003_tool_dirs", "0004_remove_pricing",
                                             "0005_memory_queue", "0006_memory_session_scope",
                                             "0007_remove_life_plan", "0008_memory_permanent",
                                    "0009_messages_msg_id_unique"], res)
    check("backup_copied", res["backup"] and (Path(res["backup"]) / "db" / "config.json").is_file()
          and (Path(res["backup"]) / "db" / "ggbot.db").is_file()
          and (Path(res["backup"]) / "tool" / "schedule" / "config.json").is_file(), res["backup"])
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    check("config_aligned", cfg["behavior"]["presence"]["proactive_per_minute"] == 20
          and "message_format" not in cfg["models"]["chat"]["context"]
          and "life" not in cfg
          and "max_per_subject" not in cfg["memory"]
          and "max_memories" not in cfg["memory"]
          and "forget_after_days" not in cfg["memory"]
          and "sweep_every_writes" not in cfg["memory"]
          and "pricing" not in cfg["models"]["chat"]
          and "pricing" not in cfg["models"]["aux"]
          and cfg["web"]["token"] == "本机令牌", cfg)
    sched = json.loads(sched_path.read_text(encoding="utf-8"))
    check("sched_drop_and_levels", sched["min_interval_sec"] == 60 and sched["max_pending"] == 50
          and "max_self_per_day" not in sched and "max_wake_per_day" not in sched
          and sched["levels"] == {"schedule_add": 4, "search": 2}, sched)
    check("dir_moved", (root / "tool" / "schedule" / "a.txt").read_text(encoding="utf-8") == "moved"
          and not (root / "tool" / "task").exists())
    check("dir_conflict_kept", (root / "tool" / "remind" / "conflict.txt").is_file()
          and (root / "tool" / "schedule" / "conflict.txt").read_text(encoding="utf-8") == "keep")

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    user_version = conn.execute("PRAGMA user_version").fetchone()[0]
    cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)")}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    row = dict(conn.execute("SELECT * FROM memories WHERE id='m1'").fetchone())
    conn.close()
    check("db_user_version", user_version == DB_SCHEMA_VERSION, user_version)
    check("memory_columns_added", {"subject_id", "source_session", "scope"} <= cols)
    check("memory_hit_columns_removed", {"hit_count", "last_hit_at"}.isdisjoint(cols), cols)
    check("memory_expires_removed", "expires_at" not in cols, cols)
    check("memory_jobs_created", "memory_jobs" in tables, tables)
    check("memory_resolved", row["subject_id"] == "AAAA0001", row)
    # 0006：带来源会话的存量记忆重归属为 session 作用域
    check("memory_session_rehomed",
          (not row.get("source_session")) or row.get("scope") == "session", row)
    check("report_written", any((root / "db").glob("memory_identity_migration_*.json")))

    ledger = runner.load_ledger(root)
    check("ledger_recorded", sorted(ledger["applied"]) ==
          ["0001_config_limits", "0002_memory_identity", "0003_tool_dirs",
           "0004_remove_pricing", "0005_memory_queue", "0006_memory_session_scope",
           "0007_remove_life_plan", "0008_memory_permanent",
           "0009_messages_msg_id_unique"]
          and all(v.get("checksum") for v in ledger["applied"].values()), ledger)
    buf = io.StringIO()
    with redirect_stdout(buf):
        again = runner.run(root)
    check("second_run_noop", again["applied"] == [] and "没有待执行的迁移" in buf.getvalue())

    # 台账校验和：已执行迁移内容变化必须拒绝，不能悄悄重跑
    saved = json.dumps(ledger, ensure_ascii=False)
    ledger["applied"]["0001_config_limits"]["checksum"] = "deadbeefdeadbeef"
    (root / "db" / "migrations.json").write_text(json.dumps(ledger, ensure_ascii=False),
                                                 encoding="utf-8")
    try:
        runner.run(root)
        check("checksum_tamper_rejected", False, "应抛出 MigrationError")
    except MigrationError as exc:
        check("checksum_tamper_rejected", "内容被改过" in str(exc), str(exc))
    (root / "db" / "migrations.json").write_text(saved, encoding="utf-8")
    return root, db


def test_lock_and_status(tmp: Path):
    root = tmp / "locked"
    (root / "db").mkdir(parents=True)
    (root / "db" / "config.json").write_text(json.dumps({
        "behavior": {"presence": {"proactive_per_minute": 6}}}, ensure_ascii=False),
        encoding="utf-8")
    lock = root / "db" / ".migrate.lock"
    # 陈旧锁（PID 已退出）：自动回收并继续迁移
    lock.write_text("99999", encoding="utf-8")
    buf = io.StringIO()
    with redirect_stdout(buf):
        r_stale = runner.run(root)
    check("stale_lock_reclaimed", "陈旧迁移锁" in buf.getvalue() and len(r_stale["applied"]) == 9,
          buf.getvalue())
    check("stale_lock_removed", not lock.exists())
    check("stale_lock_config_applied",
          json.loads((root / "db" / "config.json").read_text(encoding="utf-8"))
          ["behavior"]["presence"]["proactive_per_minute"] == 20)
    # 活着的进程持锁：有待执行迁移时必须拦住（没有 pending 时 run 直接返回，不碰锁）
    live_root = tmp / "locked_live"
    (live_root / "db").mkdir(parents=True)
    live_lock = live_root / "db" / ".migrate.lock"
    live_lock.write_text(str(os.getpid()), encoding="utf-8")
    try:
        runner.run(live_root)
        check("lock_blocks", False, "应抛出 MigrationError")
    except MigrationError as exc:
        check("lock_blocks", "另一个迁移进程" in str(exc), str(exc))
    check("live_lock_kept", live_lock.exists())
    live_lock.unlink()
    plain = tmp / "status_root"
    (plain / "db").mkdir(parents=True)
    r = subprocess.run([sys.executable, str(ROOT / "deploy" / "migrate.py"), "status",
                        "--root", str(plain)], capture_output=True, text=True, encoding="utf-8")
    check("status_cli", r.returncode == 0 and "[ ] 0001_config_limits" in r.stdout, r.stdout)


def test_storage_version_gate(tmp: Path):
    db = tmp / "gate.db"
    st = Storage(db)
    st.close()
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA user_version = 0")
    conn.commit()
    conn.close()
    try:
        Storage(db)
        check("storage_rejects_old", False, "应拒绝旧版本库")
    except RuntimeError as exc:
        check("storage_rejects_old", "deploy/migrate.py" in str(exc), str(exc))
    conn = sqlite3.connect(db)
    conn.execute(f"PRAGMA user_version = {DB_SCHEMA_VERSION + 1}")
    conn.commit()
    conn.close()
    try:
        Storage(db)
        check("storage_rejects_newer", False, "应拒绝高于代码的库")
    except RuntimeError as exc:
        check("storage_rejects_newer", "高于当前代码" in str(exc), str(exc))
    conn = sqlite3.connect(db)
    conn.execute(f"PRAGMA user_version = {DB_SCHEMA_VERSION}")
    conn.commit()
    conn.close()
    st = Storage(db)
    check("storage_accepts_current", st.get_meta("nope") is None)
    st.close()
    mem = Storage(":memory:")
    check("memory_db_ok", mem.stats()["messages"] == 0)
    mem.close()


with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    test_registry_order()
    test_dry_run_and_full(tmp)
    test_lock_and_status(tmp)
    test_storage_version_gate(tmp)
    shutil.rmtree(tmp / "project", ignore_errors=True)
    print("FAIL" if FAILURES else "ALL PASS", FAILURES or "")
    sys.exit(1 if FAILURES else 0)