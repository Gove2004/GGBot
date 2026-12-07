"""单实例锁回归：活进程要拦住第二个实例，死进程要放行。

以前 `_pid_alive` 只写了 Windows 的 ctypes 分支，Linux 上恒返回 False，
锁文件里明明是一个活着的 pid，也会被当成死进程删掉——双实例连网关、双写 SQLite。
这个用例在 Windows / Linux 上都跑：起一个真实子进程，确认「活着拦住、退出放行」。
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

import main as entry  # noqa: E402

FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAILURES.append(name)


work = Path(tempfile.mkdtemp(prefix="ggbot_lock_"))
lock = work / ".bot.lock"

check("own_pid_alive", entry._pid_alive(os.getpid()), True)
check("zero_pid_dead", entry._pid_alive(0), False)

# 起一个只睡觉的真实子进程当「已运行的实例」
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
try:
    time.sleep(0.3)
    check("child_alive", entry._pid_alive(child.pid), True)

    lock.write_text(str(child.pid), encoding="utf-8")
    exited = None
    try:
        entry._acquire_singleton(lock)
    except SystemExit as e:
        exited = e.code
    check("alive_blocks_start", exited, 2)
    check("lock_kept", lock.read_text(encoding="utf-8"), str(child.pid))

    # 子进程退出后（模拟上次没清锁），同一个 pid 不能再拦启动
    child.terminate()
    child.wait(timeout=15)
    time.sleep(0.2)
    check("child_dead", entry._pid_alive(child.pid), False)

    exited = None
    try:
        entry._acquire_singleton(lock)
    except SystemExit as e:
        exited = e.code
    check("dead_allows_start", exited, None)
    check("lock_taken", lock.read_text(encoding="utf-8"), str(os.getpid()))
finally:
    if child.poll() is None:
        child.kill()
        child.wait(timeout=10)
    shutil.rmtree(work, ignore_errors=True)

print("ALL PASS" if not FAILURES else f"FAILED: {FAILURES}")
sys.exit(1 if FAILURES else 0)
