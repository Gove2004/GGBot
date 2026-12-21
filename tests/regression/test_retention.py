"""消息保留策略：默认关闭；只清各会话归档游标之前、已归档且非待处理的旧消息。

两条底线必须在测试里钉住：游标之后（还没进记忆）不删，待处理积压不删。
统计里的数据规模读数（最老消息 / DB 体积）也在这里一并验。
"""

import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.config import retention_policy  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402

SID = "group:TESTRETENTION"


def ids_of(st: Storage) -> set[int]:
    return {int(m["id"]) for m in st.get_recent_messages(SID, 1000)}


with tempfile.TemporaryDirectory() as td:
    st = Storage(Path(td) / "ret.db")
    st.get_or_create_session(SID, "group")

    # ---- 1) 默认关闭：两个阈值都是 0 时一条都不动 ----
    first = [st.add_message(SID, "user", "u1", f"m{i}", reply_state="answered")
             for i in range(5)]
    assert st.trim_messages() == 0
    assert len(ids_of(st)) == 5
    print("[PASS] retention off by default")

    # ---- 2) 条数上限：最新 cap 条、游标之后、待处理都不动 ----
    m6 = st.add_message(SID, "user", "u1", "waiting", reply_state="waiting")
    tail = [st.add_message(SID, "user", "u1", f"t{i}", reply_state="answered")
            for i in range(3)]  # 7,8,9
    cursor = tail[1]                    # 游标停在 8：7/8 已归档，9 未归档
    st.set_archive_cursor(SID, cursor)
    removed = st.trim_messages(max_messages=5)
    left = ids_of(st)
    assert removed == 2, f"应只清掉最旧两条，实际 {removed}"
    assert first[0] not in left and first[1] not in left
    assert m6 in left, "待处理消息被删了"
    assert tail[2] in left, "游标之后的消息被删了"
    assert first[2] in left and first[3] in left and first[4] in left, "最新 5 条应保留"
    print("[PASS] max_messages 只清已归档非待处理")

    # ---- 3) 保留天数：老消息清掉，老的待处理与游标之后仍不碰 ----
    old_ts = (datetime.now() - timedelta(days=90)).strftime("%Y-%m-%d %H:%M:%S")
    old = st.add_message(SID, "user", "u1", "old", reply_state="answered", ts=old_ts)
    old_waiting = st.add_message(SID, "user", "u1", "old-waiting",
                                 reply_state="waiting", ts=old_ts)
    st.set_archive_cursor(SID, old_waiting)
    removed = st.trim_messages(keep_days=30)
    left = ids_of(st)
    assert removed == 1 and old not in left, f"老消息没清掉: {removed}"
    assert old_waiting in left, "老的待处理消息被清了"
    assert tail[2] in left, "未归档的旧消息被清了"
    print("[PASS] keep_days 不碰待处理与未归档")

    # ---- 4) 游标为 0：整库都还没归档，什么都不能删 ----
    st.set_archive_cursor(SID, 0)
    assert st.trim_messages(keep_days=1, max_messages=1) == 0
    print("[PASS] cursor=0 不清理")

    # ---- 5) 统计读数：最老消息时间与 DB 体积 ----
    stats = st.stats()
    assert stats["oldest_ts"] == old_ts, stats["oldest_ts"]
    assert stats["messages"] == len(ids_of(st)), stats
    assert stats["db_bytes"] > 0, "DB 体积读数为 0"
    print("[PASS] stats 带 oldest_ts / db_bytes")

    # ---- 6) 配置口径：缺键/非法值都按关闭处理 ----
    assert retention_policy(SimpleNamespace(storage_cfg={})) == {"keep_days": 0, "max_messages": 0}
    assert retention_policy(SimpleNamespace(storage_cfg={"message_retention_days": "bad"}))[
        "keep_days"] == 0
    policy = retention_policy(SimpleNamespace(
        storage_cfg={"message_retention_days": 30, "max_messages": 1000}))
    assert policy == {"keep_days": 30, "max_messages": 1000}, policy
    print("[PASS] retention_policy 容错")

    st.close()

print("\nretention: all checks passed")
