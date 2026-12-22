"""一次性迁移系统：按版本号顺序执行、台账去重、执行前备份、dry-run 与状态查询。"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ggbot.core.storage_meta import DB_SCHEMA_VERSION
from ggbot.migrations.context import Context, MigrationError

VERSIONS_DIR = Path(__file__).resolve().parent / "versions"
LEDGER_REL = "db/migrations.json"
LOCK_REL = "db/.migrate.lock"
BACKUP_DIR_REL = "db/backups"
DEFAULT_DB_REL = "db/ggbot.db"
KEEP_BACKUPS = 5
REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Migration:
    id: str
    description: str
    path: Path
    checksum: str
    apply: object


def discover(versions_dir: Path | None = None) -> list[Migration]:
    """加载 versions/*.py，按 ID 排序；ID 必须唯一且模块要有 apply(ctx)。"""
    directory = versions_dir or VERSIONS_DIR
    found: list[Migration] = []
    if not directory.is_dir():
        raise MigrationError(f"迁移目录不存在: {directory}")
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"_ggbot_migration_{path.stem}", path)
        if spec is None or spec.loader is None:
            raise MigrationError(f"无法加载迁移模块: {path.name}")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mid = str(getattr(mod, "ID", "") or "").strip()
        desc = str(getattr(mod, "DESCRIPTION", "") or "").strip()
        apply = getattr(mod, "apply", None)
        if not mid or not callable(apply):
            raise MigrationError(f"迁移模块 {path.name} 缺少 ID 或 apply(ctx)")
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        found.append(Migration(mid, desc, path, checksum, apply))
    ids = [m.id for m in found]
    if len(ids) != len(set(ids)):
        dup = sorted({i for i in ids if ids.count(i) > 1})
        raise MigrationError(f"迁移 ID 重复: {', '.join(dup)}")
    return sorted(found, key=lambda m: m.id)


def load_ledger(root: Path) -> dict:
    path = Path(root) / LEDGER_REL
    if not path.is_file():
        return {"schema": 1, "applied": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MigrationError(f"迁移台账 {LEDGER_REL} 读不动: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("applied"), dict):
        raise MigrationError(f"迁移台账 {LEDGER_REL} 格式不对")
    return data


def save_ledger(root: Path, ledger: dict) -> None:
    path = Path(root) / LEDGER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def _pid_alive(pid: int) -> bool:
    """判断进程是否还活着：迁移锁的持有者已崩时，后来者要能自动回收锁。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                # 拒绝访问 = 进程存在但属于别的权限；其他失败按不存在处理
                return ctypes.get_last_error() == 5
            code = wintypes.DWORD()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            kernel32.CloseHandle(handle)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class _Lock:
    """互斥锁：防止部署脚本和手工迁移同时改库；持有者已退出的陈旧锁自动回收。"""

    def __init__(self, root: Path):
        self.path = Path(root) / LOCK_REL
        self.acquired = False

    def _read_pid(self) -> int | None:
        try:
            raw = self.path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    def _acquire_once(self) -> bool:
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
        self.acquired = True
        return True

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(2):
            if self._acquire_once():
                return self
            pid = self._read_pid()
            if pid is None:
                # 另一下可能刚建完文件还没写完 PID：稍等再读一次，仍读不到按陈旧锁处理
                import time
                time.sleep(0.15)
                pid = self._read_pid()
            if pid is not None and _pid_alive(pid):
                raise MigrationError(
                    f"另一个迁移进程（PID {pid}）正在运行（锁文件 {LOCK_REL}）；"
                    "确认没有进程后可删除该文件再试"
                )
            print(f"[migrate] 发现陈旧迁移锁（PID {pid if pid is not None else '?'} 已退出），自动回收")
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
        raise MigrationError(f"抢不到迁移锁 {LOCK_REL}，稍后再试")

    def __exit__(self, exc_type, exc, tb):
        if self.acquired:
            try:
                self.path.unlink()
            except OSError:
                pass
        return False


def _copy_db(src: Path, dst: Path) -> None:
    """SQLite 在线安全备份（backup API，不直接复制正在写的 -wal）。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(str(src))
    dst_conn = sqlite3.connect(str(dst))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()


def backup_all(root: Path, db_path: Path) -> Path:
    """备份会被迁移改动的配置与数据库到 db/backups/migrate-时间/，只保留最近 KEEP_BACKUPS 份。"""
    root = Path(root)
    base = root / BACKUP_DIR_REL
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = base / f"migrate-{stamp}"
    n = 1
    while dest.exists():
        dest = base / f"migrate-{stamp}-{n}"
        n += 1
    dest.mkdir(parents=True)

    candidates = [root / "db" / "config.json"]
    tool_dir = root / "tool"
    if tool_dir.is_dir():
        candidates.extend(sorted(p for p in tool_dir.rglob("config.json") if p.is_file()))
    for src in candidates:
        if not src.is_file():
            continue
        rel = src.relative_to(root)
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
    ledger = root / LEDGER_REL
    if ledger.is_file():
        shutil.copy2(ledger, dest / "migrations.json")
    if db_path.is_file():
        _copy_db(db_path, dest / "db" / db_path.name)

    backups = sorted(p for p in base.glob("migrate-*") if p.is_dir())
    for old in backups[:-KEEP_BACKUPS]:
        shutil.rmtree(old, ignore_errors=True)
    return dest


def _set_user_version(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(f"PRAGMA user_version = {int(DB_SCHEMA_VERSION)}")
        conn.commit()
    finally:
        conn.close()


def _check_applied_unchanged(migrations: list[Migration], applied: dict) -> None:
    for m in migrations:
        rec = applied.get(m.id)
        if not isinstance(rec, dict):
            continue
        recorded = str(rec.get("checksum") or "")
        if recorded and recorded != m.checksum:
            raise MigrationError(
                f"已执行的迁移 {m.id} 内容被改过（台账 {recorded}，当前 {m.checksum}）；"
                "不要修改已发布的迁移，请新增一个版本"
            )


def status(root: Path, *, db_path: Path | None = None) -> int:
    root = Path(root).resolve()
    migrations = discover()
    ledger = load_ledger(root)
    applied = ledger.get("applied", {})
    _check_applied_unchanged(migrations, applied)
    known = {m.id for m in migrations}
    pending = 0
    print(f"[migrate] 项目目录: {root}")
    for m in migrations:
        rec = applied.get(m.id)
        if rec:
            when = rec.get("applied_at") if isinstance(rec, dict) else ""
            print(f"[migrate] [x] {m.id}  {m.description}  ({when})")
        else:
            pending += 1
            print(f"[migrate] [ ] {m.id}  {m.description}")
    for mid in sorted(set(applied) - known):
        print(f"[migrate] [历史] {mid}（代码中已移除，仅保留台账记录）")
    db = Path(db_path) if db_path else root / DEFAULT_DB_REL
    if db.is_file():
        conn = sqlite3.connect(str(db))
        try:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
        print(f"[migrate] 数据库结构版本: v{version}（代码要求 v{DB_SCHEMA_VERSION}）")
    print(f"[migrate] 待执行 {pending} 项")
    return 0


def run(root: Path, *, db_path: Path | None = None, dry_run: bool = False,
        backup: bool = True, until: str | None = None) -> dict:
    """执行未执行的迁移；返回 {applied, pending, dry_run, backup}。"""
    root = Path(root).resolve()
    db = Path(db_path) if db_path else root / DEFAULT_DB_REL
    if not db.is_absolute():
        db = root / db
    migrations = discover()
    ledger = load_ledger(root)
    applied = ledger["applied"]
    _check_applied_unchanged(migrations, applied)

    pending = [m for m in migrations if m.id not in applied]
    if until:
        ids = [m.id for m in migrations]
        if until not in ids:
            raise MigrationError(f"未知迁移 ID: {until}")
        pending = [m for m in pending if m.id <= until]

    result = {"applied": [], "pending": [m.id for m in pending],
              "dry_run": bool(dry_run), "backup": ""}
    if not pending:
        print("[migrate] 没有待执行的迁移，已是最新")
        if not dry_run and db.is_file() and all(m.id in applied for m in migrations):
            _set_user_version(db)
        return result

    if dry_run:
        print(f"[migrate] --dry-run：将执行 {len(pending)} 项，不写盘")
        for m in pending:
            print(f"[migrate] [dry-run] {m.id}  {m.description}")
            ctx = Context(root, db, dry_run=True)
            m.apply(ctx)
            ctx.flush()
        result["pending"] = [m.id for m in pending]
        return result

    with _Lock(root):
        # 进锁后重新读台账，避免等锁期间别的进程已经跑完
        ledger = load_ledger(root)
        applied = ledger["applied"]
        _check_applied_unchanged(migrations, applied)
        pending = [m for m in migrations if m.id not in applied]
        if until:
            pending = [m for m in pending if m.id <= until]
        if not pending:
            print("[migrate] 没有待执行的迁移，已是最新")
            if all(m.id in applied for m in migrations) and db.is_file():
                _set_user_version(db)
            return result
        result["pending"] = [m.id for m in pending]

        if backup:
            dest = backup_all(root, db)
            result["backup"] = str(dest)
            try:
                print(f"[migrate] 已备份配置与数据库 -> {dest.relative_to(root)}")
            except ValueError:
                print(f"[migrate] 已备份配置与数据库 -> {dest}")

        new_records: dict[str, dict] = {}
        try:
            for m in pending:
                print(f"[migrate] 执行 {m.id}：{m.description}")
                ctx = Context(root, db, dry_run=False)
                m.apply(ctx)
                ctx.flush()
                new_records[m.id] = {
                    "applied_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "checksum": m.checksum,
                }
                result["applied"].append(m.id)
        except Exception:
            # 台账是整批事务口径：中途失败不落任何一项，下次重跑（迁移均幂等）
            raise
        # 全部成功后一次性写台账：不会留下「前几项已记账、后一项失败」的半截状态
        applied.update(new_records)
        ledger["applied"] = applied
        save_ledger(root, ledger)

        if all(m.id in applied for m in migrations) and db.is_file():
            _set_user_version(db)
        print(f"[migrate] 完成，本次执行 {len(result['applied'])} 项")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GGBot 一次性迁移入口")
    parser.add_argument("command", nargs="?", choices=("up", "status"), default="up")
    parser.add_argument("--root", default=str(REPO_ROOT), help="项目根目录（默认仓库根）")
    parser.add_argument("--db", default=None, help=f"SQLite 库路径（默认 <root>/{DEFAULT_DB_REL}）")
    parser.add_argument("--dry-run", action="store_true", help="只打印将做什么，不写盘")
    parser.add_argument("--no-backup", action="store_true", help="跳过执行前备份（不推荐）")
    parser.add_argument("--until", default=None, help="只执行到指定迁移 ID（含）")
    args = parser.parse_args(argv)
    root = Path(args.root)
    db = Path(args.db) if args.db else None
    try:
        if args.command == "status":
            return status(root, db_path=db)
        run(root, db_path=db, dry_run=args.dry_run, backup=not args.no_backup,
            until=args.until)
        return 0
    except MigrationError as exc:
        print(f"[migrate] 失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())