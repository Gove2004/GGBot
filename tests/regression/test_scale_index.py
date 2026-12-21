"""十万行规模下的索引与分页：统计、时间线翻页、清理候选都必须走索引。

不是基准测试，只在 10 万行的真实体量上确认查询计划没有退化成全表排序/全表扫，
并给一个宽松的耗时上限（本机 CI 上通常只有几毫秒，超过 2.5s 说明走错了路）。
"""

import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402

ROWS = 100_000
COLUMNS = ("session_id, role, sender, content, attachments, is_at, passive_ok, "
           "read_state, reply_state, ts")


def timed(fn, limit=2.5):
    start = time.perf_counter()
    out = fn()
    cost = time.perf_counter() - start
    assert cost < limit, f"{fn} 耗时 {cost:.3f}s，超过 {limit}s"
    return out, cost


with tempfile.TemporaryDirectory() as td:
    db = Path(td) / "scale.db"
    st = Storage(db)
    sid = st.get_or_create_session("group:SCALE", "group")

    conn = sqlite3.connect(db)
    try:
        idx = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_messages_sender_name'"
        ).fetchone()
        assert idx, "缺少 messages(sender_name) 索引"
        batch = []
        for i in range(ROWS):
            batch.append((sid, "user", "u1", f"m{i}", "[]", 0, 0,
                          "read", "answered", "2026-01-01 00:00:00"))
            if len(batch) >= 5000:
                conn.executemany(
                    f"INSERT INTO messages({COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?,?)", batch)
                batch.clear()
        if batch:
            conn.executemany(
                f"INSERT INTO messages({COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?,?)", batch)
        conn.commit()
    finally:
        conn.close()

    total, cost = timed(st.count_messages_global)
    assert total == ROWS, total
    print(f"[PASS] count_messages_global {total} 条 · {cost * 1000:.1f}ms")

    page, cost = timed(lambda: st.recent_messages_global_before(ROWS // 2, 200))
    assert len(page) == 200 and int(page[0]["id"]) == ROWS // 2 - 200, len(page)
    print(f"[PASS] timeline before_id 200 条 · {cost * 1000:.1f}ms")

    more, cost = timed(lambda: st.count_messages_before_global(ROWS // 2))
    assert more == ROWS // 2 - 1, more
    print(f"[PASS] count before_id · {cost * 1000:.1f}ms")

    filtered, cost = timed(lambda: st.count_messages_global(0, session_id=sid))
    assert filtered == ROWS, filtered
    print(f"[PASS] session 过滤计数 · {cost * 1000:.1f}ms")

    stats, cost = timed(st.stats)
    assert stats["messages"] == ROWS and stats["oldest_ts"] == "2026-01-01 00:00:00", stats
    print(f"[PASS] stats 十万行 · {cost * 1000:.1f}ms · {stats['db_bytes'] // 1024}KB")

    # 清理候选查询也要走主键，不能因为 OFFSET 变成全表扫
    st.set_archive_cursor(sid, ROWS)
    trim = st.trim_messages(max_messages=1000)
    assert trim == ROWS - 1000, trim
    print(f"[PASS] trim max_messages 删除 {trim} 条")

    def plan(sql, params=()):
        conn = sqlite3.connect(db)
        try:
            return " | ".join(str(r[3]) for r in conn.execute("EXPLAIN QUERY PLAN " + sql,
                                                              params))
        finally:
            conn.close()

    p = plan("SELECT m.*, s.key FROM messages m JOIN sessions s ON s.id=m.session_id "
             "WHERE m.id<? ORDER BY m.id DESC LIMIT ?", (ROWS, 200))
    assert "SEARCH m USING INTEGER PRIMARY KEY" in p, p
    print("[PASS] 时间线翻页走主键")

    p = plan("SELECT COUNT(*) FROM messages WHERE ts>=? AND ts<?",
             ("2026-01-01", "2026-01-02"))
    assert "idx_messages_ts" in p, p
    print("[PASS] 今日计数走 idx_messages_ts")

    p = plan("SELECT COUNT(*) FROM messages m WHERE m.id>? AND m.session_id=?",
             (0, sid))
    assert "idx_messages_session" in p or "INTEGER PRIMARY KEY" in p, p
    print("[PASS] 会话过滤计数走索引")

    p = plan("SELECT MIN(ts) FROM messages")
    assert "idx_messages_ts" in p, p
    print("[PASS] 最老消息走 idx_messages_ts")

    st.close()

print("\nscale_index: all checks passed")
