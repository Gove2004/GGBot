"""项目根路径：不依赖任何内部模块，供配置、媒体与启动装配共用。"""

from __future__ import annotations

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent