"""一次性迁移：移除 AI 每日日程自我编排（预写生活）。

删掉 schedules 表里 kind='plan' 的预写生活块（用户任务 kind='task' 原样保留），
并清掉 config.json 里已无代码读取的 life 配置段。day_script 模块与 diary 工具已随代码移除，
这里只清存量数据，重复运行无副作用。
"""

import sqlite3

ID = "0007_remove_life_plan"
DESCRIPTION = "移除预写生活：删 plan 日程行与 life 配置段"


def apply(ctx):
    removed_rows = 0
    if ctx.db_path.exists():
        conn = sqlite3.connect(str(ctx.db_path))
        try:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "schedules" in tables:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(schedules)")}
                if "kind" in cols:
                    removed_rows = conn.execute(
                        "SELECT COUNT(*) FROM schedules WHERE kind='plan'").fetchone()[0]
                    if not ctx.dry_run:
                        conn.execute("DELETE FROM schedules WHERE kind='plan'")
                        conn.commit()
        finally:
            conn.close()

    cfg = ctx.read_json("db/config.json")
    life_removed = isinstance(cfg, dict) and "life" in cfg
    if life_removed:
        del cfg["life"]
        ctx.save_json("db/config.json", cfg)

    tail = "，清掉 life 配置段" if life_removed else "（无 life 配置段）"
    if ctx.dry_run:
        ctx.log(f"--dry-run：将删 {removed_rows} 条 plan 日程" + tail)
    else:
        ctx.log(f"移除预写生活：删 {removed_rows} 条 plan 日程" + tail)