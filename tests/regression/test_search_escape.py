"""面板时间线搜索的 LIKE 转义（本地临时）。

q 里的 `%` 和 `_` 是 LIKE 的通配符。不转义时搜一个 `%` 就是全表命中，
搜 `a_b` 会把 `axb` 也捞出来——与 kvdb 的 `_like_prefix` 口径不一致。
"""

import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.storage import Storage  # noqa: E402

root = Path(tempfile.mkdtemp())
st = Storage(root / "s.db")
sid = st.get_or_create_session("group:SEARCH", "group")
st.add_message(sid, "user", "u1", "进度 100% 完成", msg_id="m1", sender_name="甲")
st.add_message(sid, "user", "u2", "a_b 是命名规范", msg_id="m2", sender_name="乙")
st.add_message(sid, "user", "u3", "普通一句话", msg_id="m3", sender_name="丙")


def find(q: str) -> list[str]:
    rows = st.recent_messages_global(limit=20, q=q)
    return sorted(r["msg_id"] for r in rows)


def check(name: str, got, want) -> None:
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got} (期望 {want})")
    if not ok:
        raise SystemExit(1)


check("百分号按字面", find("%"), ["m1"])
check("下划线按字面", find("_"), ["m2"])
check("含 % 的完整词", find("100%"), ["m1"])
check("普通词照旧", find("普通"), ["m3"])
check("下划线词", find("a_b"), ["m2"])
check("通配符组合不命中", find("%_%"), [])

st.close()
shutil.rmtree(root, ignore_errors=True)
print("ALL PASS")
