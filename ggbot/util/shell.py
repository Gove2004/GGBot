"""找一台机器上能用的 bash。

`tool/core/bash.py` 撤掉之后这段解析还有两个用处：部署脚本要 `bash -n` 校验 shell 脚本，
`tests/regression/test_deploy_scripts.py` 也靠它拿同一条路径——在 Windows 上 PATH 里的
`bash.exe` 常常是 WSL，它看不懂 `D:/...` 这种路径，报错会伪装成"脚本写坏了"。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def find_bash() -> tuple[str | None, str | None]:
    """返回（可用的 bash 路径, 找不到时的原因）。

    Windows 的 `shutil.which("bash")` 会先撞上 `C:\\Windows\\system32\\bash.exe`——那是 WSL，
    命令交给 Linux 发行版执行，传入的 Windows cwd 与编码语义都对不上。这里只认
    Git for Windows 自带的 bash；找不到就直说，别让 WSL 的报错冒充命令结果。
    """
    if os.name == "posix":
        exe = shutil.which("bash")
        return (exe, None) if exe else (None, "这台机器上找不到 bash")
    found = shutil.which("bash")
    if found and "system32" not in found.lower():
        return found, None
    candidates: list[Path] = []
    git = shutil.which("git")
    if git:
        root = Path(git).resolve().parent.parent
        candidates += [root / "bin" / "bash.exe", root / "usr" / "bin" / "bash.exe"]
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            candidates.append(Path(base) / "Git" / "bin" / "bash.exe")
    for c in candidates:
        if c.is_file():
            return str(c), None
    if found:
        return None, ("PATH 里的 bash 是 WSL（system32\\bash.exe），路径与编码语义跟 Windows 不通；"
                      "请安装 Git for Windows，或把它的 bin 目录放进 PATH")
    return None, "这台机器上找不到 Git Bash（Windows 需要 Git for Windows）"
