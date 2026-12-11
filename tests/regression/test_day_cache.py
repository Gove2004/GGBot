"""巡检不该每拍都查一次「今天日程初始化没」。

原来每 2 秒查 list_day_plans + meta，缺计划行时那一拍还会顺手写库。
现在按日期只 ensure 一次：成功才记账，失败下一拍重试。
"""

import asyncio
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.presence import day_script  # noqa: E402
from ggbot.core.presence import window as window_mod  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402


def make_window(storage, *, fail_times: int = 0):
    cfg = SimpleNamespace(presence={}, reply={}, backlog={}, context={}, llm={},
                          life={"enabled": True})
    win = window_mod.WindowOrchestrator(cfg, storage, None, SimpleNamespace())
    calls = {"n": 0}
    real_ensure = day_script.ensure_day
    real_today = day_script.today

    def spy_ensure(sid, day=None):
        calls["n"] += 1
        if calls["n"] <= fail_times:
            raise RuntimeError("模拟写库失败")
        return real_ensure(sid, day)

    day_script.ensure_day = spy_ensure
    return win, calls, real_ensure, real_today


def restore(real_ensure, real_today):
    day_script.ensure_day = real_ensure
    day_script.today = real_today


root = Path(tempfile.mkdtemp())
st = Storage(root / "p.db")
win, calls, real_ensure, real_today = make_window(st)
try:
    asyncio.run(win.tick())
    asyncio.run(win.tick())
    asyncio.run(win.tick())
    ok = calls["n"] == 1
    print(f"[{'PASS' if ok else 'FAIL'}] 三拍只初始化一次: {calls['n']}")
    assert ok

    # 换一天 → 重新初始化一次
    day_script.today = lambda: "2099-01-01"
    asyncio.run(win.tick())
    ok = calls["n"] == 2
    print(f"[{'PASS' if ok else 'FAIL'}] 跨天重新初始化: {calls['n']}")
    assert ok
finally:
    restore(real_ensure, real_today)
    st.close()

# 失败不记账 → 下一拍重试
st2 = Storage(root / "p2.db")
win2, calls2, re2, rt2 = make_window(st2, fail_times=2)
try:
    asyncio.run(win2.tick())   # 失败
    asyncio.run(win2.tick())   # 失败
    asyncio.run(win2.tick())   # 成功
    asyncio.run(win2.tick())   # 不再查
    ok = calls2["n"] == 3 and win2._day_ensured == day_script.today()
    print(f"[{'PASS' if ok else 'FAIL'}] 失败重试、成功后停手: 调用 {calls2['n']} 次")
    assert ok
finally:
    restore(re2, rt2)
    st2.close()

shutil.rmtree(root, ignore_errors=True)
print("ALL PASS")
