"""一次性迁移：去掉记忆上限/命中/遗忘系统，启用持久化限速队列。

- db/config.json：删掉 memory.max_memories / forget_after_days / sweep_every_writes
- SQLite：新建 memory_jobs 表；memories 删掉 hit_count / last_hit_at
"""

import sqlite3

ID = "0005_memory_queue"
DESCRIPTION = "记忆去上限/命中列，新增 memory_jobs 队列"

DROP_CONFIG_KEYS = ("max_memories", "forget_after_days", "sweep_every_writes")
JOB_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS memory_jobs("
    "id INTEGER PRIMARY KEY AUTOINCREMENT,"
    "kind TEXT NOT NULL,"
    "key TEXT UNIQUE,"
    "payload TEXT NOT NULL,"
    "status TEXT NOT NULL DEFAULT 'pending',"
    "attempts INTEGER NOT NULL DEFAULT 0,"
    "error TEXT,"
    "created_at TEXT NOT NULL,"
    "updated_at TEXT NOT NULL)"
)
JOB_INDEX = "CREATE INDEX IF NOT EXISTS idx_memory_jobs_status ON memory_jobs(status, id)"


def _apply_config(ctx):
    data = ctx.read_json("db/config.json")
    if not isinstance(data, dict):
        ctx.log("db/config.json 不存在或不是 JSON 对象，跳过")
        return
    mem = data.get("memory")
    if not isinstance(mem, dict):
        ctx.log("配置里没有 memory 段，无改动")
        return
    removed = [k for k in DROP_CONFIG_KEYS if k in mem]
    for k in removed:
        del mem[k]
    if not removed:
        ctx.log("配置里没有已废弃的记忆上限/遗忘键，无改动")
        return
    ctx.save_json("db/config.json", data)
    if ctx.dry_run:
        ctx.log(f"--dry-run：将删 memory 段 {', '.join(removed)}")
    else:
        ctx.log(f"记忆配置清理完成：删掉 {', '.join(removed)}")


def _apply_db(ctx):
    if not ctx.db_path.exists():
        ctx.log("数据库不存在，跳过")
        return
    conn = sqlite3.connect(str(ctx.db_path))
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        cols = set()
        if "memories" in tables:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)")}
        drop_cols = [c for c in ("hit_count", "last_hit_at") if c in cols]
        need_job = "memory_jobs" not in tables
        if ctx.dry_run:
            ctx.log(
                "--dry-run：将" + ("新建 memory_jobs 表；" if need_job else "保留 memory_jobs 表；")
                + ("删列 " + ", ".join(drop_cols) if drop_cols else "无删列")
            )
            return
        conn.execute(JOB_SCHEMA)
        conn.execute(JOB_INDEX)
        for col in drop_cols:
            conn.execute(f"ALTER TABLE memories DROP COLUMN {col}")
        conn.commit()
        ctx.log(
            ("已新建 memory_jobs 表；" if need_job else "memory_jobs 表已存在；")
            + ("已删列 " + ", ".join(drop_cols) if drop_cols else "memories 无需删列")
        )
    finally:
        conn.close()


def apply(ctx):
    _apply_config(ctx)
    _apply_db(ctx)