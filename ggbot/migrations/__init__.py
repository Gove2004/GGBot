"""一次性迁移包：版本模块在 versions/，执行器与 CLI 在 runner.py。"""

from ggbot.migrations.runner import MigrationError, discover, main, run, status

__all__ = ["MigrationError", "discover", "main", "run", "status"]