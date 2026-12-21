"""一次性迁移：记忆退回按会话隔离，把带来源会话的存量记忆重归属为 session 作用域。

v3.7 曾把记忆统一成全局台账（profile 恒 global、检索不按会话过滤）。现退回按会话独立：
有来源会话的记忆只在该会话里可见。存量里 source_session 非空却仍标 global 的行（主要是
当时的 profile）改成 session；没有来源会话的行保持 global（无法归属到某个会话，不强行拆）。
"""

import sqlite3

ID = "0006_memory_session_scope"
DESCRIPTION = "记忆按会话隔离：带来源会话的存量记忆重归属为 session 作用域"

REHOME_SQL = (
    "UPDATE memories SET scope='session' "
    "WHERE scope='global' AND source_session IS NOT NULL AND source_session != ''"
)
COUNT_SQL = (
    "SELECT COUNT(*) FROM memories "
    "WHERE scope='global' AND source_session IS NOT NULL AND source_session != ''"
)


def apply(ctx):
    if not ctx.db_path.exists():
        ctx.log("数据库不存在，跳过")
        return
    conn = sqlite3.connect(str(ctx.db_path))
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "memories" not in tables:
            ctx.log("memories 表不存在，跳过")
            return
        cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)")}
        if "scope" not in cols or "source_session" not in cols:
            ctx.log("memories 缺 scope/source_session 列，跳过")
            return
        n = conn.execute(COUNT_SQL).fetchone()[0]
        if ctx.dry_run:
            ctx.log(f"--dry-run：将把 {n} 条带来源会话的 global 记忆改为 session 作用域")
            return
        conn.execute(REHOME_SQL)
        conn.commit()
        ctx.log(f"记忆按会话隔离：{n} 条带来源会话的记忆已重归属为 session 作用域")
    finally:
        conn.close()