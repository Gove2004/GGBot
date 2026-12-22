"""一次性迁移：记忆去过期，写入即永久。

删掉 memories 表的 expires_at 列（写入/检索/合并都不再认到期），并把 config.json 的
memory.merge 打开——近似条目由后台 worker 不断综合、模糊化。代码侧的到期机制已随版本移除，
这里只清存量列与配置，重复运行无副作用。
"""

import sqlite3

ID = "0008_memory_permanent"
DESCRIPTION = "记忆去过期：删 expires_at 列并开启合并模糊化"


def apply(ctx):
    dropped = False
    if ctx.db_path.exists():
        conn = sqlite3.connect(str(ctx.db_path))
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "memories" in tables:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)")}
                if "expires_at" in cols:
                    if not ctx.dry_run:
                        conn.execute("ALTER TABLE memories DROP COLUMN expires_at")
                        conn.commit()
                    dropped = True
        finally:
            conn.close()

    cfg = ctx.read_json("db/config.json")
    merge_changed = False
    if isinstance(cfg, dict):
        mem = cfg.get("memory")
        if isinstance(mem, dict) and mem.get("merge") is not True:
            mem["merge"] = True
            merge_changed = True
            ctx.save_json("db/config.json", cfg)

    col_tail = "删 expires_at 列" if dropped else "（无 expires_at 列）"
    merge_tail = "，开启 memory.merge" if merge_changed else "（merge 已开）"
    if ctx.dry_run:
        ctx.log(f"--dry-run：将{col_tail}{merge_tail}")
    else:
        ctx.log(f"记忆去过期：{col_tail}{merge_tail}")