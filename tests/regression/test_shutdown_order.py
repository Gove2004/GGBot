"""停机顺序回归：_cancel_and_wait 必须等被取消协程的 finally 跑完才返回。"""

import asyncio
import inspect
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

import main as main_mod  # noqa: E402

FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


events = []


async def worker():
    try:
        await asyncio.sleep(30)
    finally:
        events.append("finally-start")
        await asyncio.to_thread(__import__("time").sleep, 0.05)
        events.append("finally-end")


async def done_worker():
    return 1


async def run_checks():
    task = asyncio.create_task(worker())
    await asyncio.sleep(0.01)
    await main_mod._cancel_and_wait(task)
    check("cancel_waits_finally", events, ["finally-start", "finally-end"])
    check("cancel_task_done", task.done(), True)
    check("cancel_task_cancelled", task.cancelled(), True)

    # 已经结束的任务直接 await，不报错
    done = asyncio.create_task(done_worker())
    await done
    await main_mod._cancel_and_wait(done)
    check("done_task_ok", done.result(), 1)

    # None 安全
    await main_mod._cancel_and_wait(None)
    check("none_safe", True, True)


asyncio.run(run_checks())

src = inspect.getsource(main_mod)
check("no_schedule_sweep", "schedule_sweep" in src, False)
check("finally_awaits_stop", "await presence.stop()" in src and
      src.index("await presence.stop()") < src.rindex("storage.close()"), True)
check("finally_awaits_tasks", "_cancel_and_wait(task)" in src, True)
check("finally_stops_worker_before_close",
      src.rindex("memory.stop_worker()") < src.rindex("storage.close()"), True)

print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)