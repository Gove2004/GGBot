"""Chromium 启动参数：沙箱只在 root 下关。

服务器 systemd 单元没有 User=，默认 root 跑，Chromium 自带沙箱起不来 → 关掉；
普通用户跑时关沙箱等于把浏览器整体降权到无隔离，不该默认带。
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tool.web._browser import _launch_args  # noqa: E402


def check(name: str, got, want) -> None:
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got} (期望 {want})")
    if not ok:
        raise SystemExit(1)


had = hasattr(os, "geteuid")
saved = getattr(os, "geteuid", None)
try:
    os.geteuid = lambda: 1000
    args = _launch_args()
    check("普通用户不带 --no-sandbox", "--no-sandbox" in args, False)
    check("共享内存参数恒带", "--disable-dev-shm-usage" in args, True)

    os.geteuid = lambda: 0
    args = _launch_args()
    check("root 下关沙箱", "--no-sandbox" in args, True)
finally:
    if had:
        os.geteuid = saved
    else:
        del os.geteuid

print("ALL PASS")
