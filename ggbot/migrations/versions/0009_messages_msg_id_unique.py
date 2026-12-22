"""一次性迁移：messages.msg_id 部分唯一索引（并发投递/重启重推的数据库兜底）。

旧库里可能出现同一 msg_id 的多行（内存去重与查库之间存在竞态）。迁移先合并重复行
（保留最早的 id，把其中任一行的 @ 标记与 event_id 继承过去），再删多余行，最后把
`idx_messages_msg_id` 从普通索引换成 `WHERE msg_id IS NOT NULL AND msg_id <> ''` 的部分唯一索引。
重复运行无副作用。
"""

import sqlite3

ID = "0009_messages_msg_id_unique"
DESCRIPTION = "messages.msg_id 部分唯一索引（去重后建唯一索引）"


def apply(ctx):
    if not ctx.db_path.exists():
        ctx.log("--dry-run：无数据库文件，跳过" if ctx.dry_run else "无数据库文件，跳过")
        return
    conn = sqlite3.connect(str(ctx.db_path))
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "messages" not in tables:
            ctx.log("messages 表不存在，跳过")
            return
        cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
        if "msg_id" not in cols:
            ctx.log("messages 表没有 msg_id 列，跳过")
            return
        dup_groups = conn.execute(
            "SELECT msg_id, COUNT(*) FROM messages "
            "WHERE msg_id IS NOT NULL AND msg_id<>'' GROUP BY msg_id HAVING COUNT(*)>1"
        ).fetchall()
        dup_rows = sum(int(n) - 1 for _mid, n in dup_groups)
        if ctx.dry_run:
            ctx.log(f"--dry-run：合并 {len(dup_groups)} 组 / 删除 {dup_rows} 行重复 msg_id，"
                    "并重建 idx_messages_msg_id 为部分唯一索引")
            return
        conn.execute("BEGIN")
        try:
            if dup_groups:
                # 重复组里若有 @ 行，把它合并到保留行（最小 id）
                conn.execute(
                    "UPDATE messages SET is_at=1, passive_ok=1 WHERE id IN ("
                    "  SELECT MIN(id) FROM messages WHERE msg_id IS NOT NULL AND msg_id<>'' "
                    "  GROUP BY msg_id HAVING COUNT(*)>1"
                    ") AND msg_id IN ("
                    "  SELECT msg_id FROM messages WHERE is_at=1 AND msg_id IS NOT NULL AND msg_id<>''"
                    ")"
                )
                conn.execute(
                    "UPDATE messages SET event_id=("
                    "  SELECT m2.event_id FROM messages m2 WHERE m2.msg_id=messages.msg_id "
                    "  AND m2.event_id IS NOT NULL AND m2.event_id<>'' LIMIT 1"
                    ") WHERE event_id IS NULL AND msg_id IN ("
                    "  SELECT msg_id FROM messages WHERE msg_id IS NOT NULL AND msg_id<>'' "
                    "  GROUP BY msg_id HAVING COUNT(*)>1"
                    ")"
                )
                conn.execute(
                    "DELETE FROM messages WHERE id NOT IN ("
                    "  SELECT MIN(id) FROM messages WHERE msg_id IS NOT NULL AND msg_id<>'' "
                    "  GROUP BY msg_id"
                    ") AND msg_id IS NOT NULL AND msg_id<>''"
                )
            conn.execute("DROP INDEX IF EXISTS idx_messages_msg_id")
            conn.execute(
                "CREATE UNIQUE INDEX idx_messages_msg_id ON messages(msg_id) "
                "WHERE msg_id IS NOT NULL AND msg_id <> ''"
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        ctx.log(f"msg_id 唯一索引就绪（合并 {len(dup_groups)} 组，删除 {dup_rows} 行重复）")
    finally:
        conn.close()