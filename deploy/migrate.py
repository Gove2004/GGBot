#!/usr/bin/env python3
"""迁移入口：线上由 deploy_server.sh 在重启前调用，本地手工运行同一份。

    python deploy/migrate.py                # 执行待执行迁移
    python deploy/migrate.py --dry-run      # 只打印将做什么，不写盘
    python deploy/migrate.py status         # 查看已执行 / 待执行
    python deploy/migrate.py --root D:/Data/Projects/GGBot
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ggbot.migrations.runner import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())