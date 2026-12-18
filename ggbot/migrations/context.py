"""迁移运行时：上下文、注册表、台账、备份与命令行入口。

约束（见 docs/development.md「版本迭代与兼容」）：
- 运行期代码只认当前格式；旧数据在部署脚本里由本包的一次性迁移转成当前格式；
- 每个迁移是 `versions/` 下独立模块，声明 ID / DESCRIPTION / apply(ctx)，按 ID 顺序执行；
- 已执行的 ID 写进 db/migrations.json（不进仓库、rsync 不同步），重复运行只跑未执行的；
- 执行前统一备份配置与 SQLite（db/backups/migrate-时间/），失败不写台账；
- 全部迁移执行完后把 db 的 PRAGMA user_version 推到代码要求的 DB_SCHEMA_VERSION，
  Storage 启动时发现版本不符直接拒绝，不猜旧字段。

命令行：
    python deploy/migrate.py                # 执行待执行迁移
    python deploy/migrate.py --dry-run      # 只打印将做什么，不写盘
    python deploy/migrate.py status         # 查看已执行/待执行
"""
from __future__ import annotations

import os
from pathlib import Path

from ggbot.core.storage_meta import DB_SCHEMA_VERSION  # noqa: F401 - re-export 给调用方


class MigrationError(RuntimeError):
    """迁移失败或状态不一致；CLI 以非零退出码收尾。"""


class Context:
    """单个迁移拿到的项目视图：根目录、数据库路径、dry-run 与延迟落盘的 JSON 文件。"""

    def __init__(self, root: Path, db_path: Path, *, dry_run: bool = False):
        self.root = Path(root).resolve()
        self.db_path = Path(db_path)
        self.dry_run = bool(dry_run)
        self._cache: dict[str, object] = {}
        self._dirty: set[str] = set()

    def log(self, message: str) -> None:
        print(f"[migrate] {message}")

    def read_json(self, rel: str):
        """读项目内的 JSON；不存在返回 None，坏 JSON 记一条日志后返回 None（调用方跳过）。"""
        rel = str(rel)
        if rel in self._cache:
            return self._cache[rel]
        path = self.root / rel
        data = None
        if path.is_file():
            import json
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                self.log(f"{rel} 读不动（{exc}），跳过")
        self._cache[rel] = data
        return data

    def save_json(self, rel: str, data) -> None:
        """登记要写回的 JSON；真正落盘在迁移成功后的 flush()，dry-run 只保留在内存里。"""
        rel = str(rel)
        self._cache[rel] = data
        self._dirty.add(rel)

    def flush(self) -> None:
        """把本迁移登记的 JSON 原子写回；dry-run 不写盘。"""
        if not self._dirty:
            return
        dirty, self._dirty = self._dirty, set()
        if self.dry_run:
            return
        import json
        for rel in sorted(dirty):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".migrate-tmp")
            tmp.write_text(json.dumps(self._cache[rel], ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
            os.replace(tmp, path)
            self.log(f"已写回 {rel}")