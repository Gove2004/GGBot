"""一次性迁工具数据目录：旧分类目录搬进现用目录，并改写 config.json 里的旧工具名权限键。

旧脚本 deploy/migrate_tool_dirs.sh 的 Python 版，可在统一迁移系统里 dry-run；
目标已存在的文件只跳过不覆盖，空旧目录才删除，旧名配置目录只提示不代删。
"""
from pathlib import Path
import shutil

ID = "0003_tool_dirs"
DESCRIPTION = "工具数据目录搬迁与旧工具名权限键改名"

# 旧目录 -> 现用目录
PAIRS = [
    ("tool/chat/emoji", "tool/emoji"),
    ("tool/chat/audio", "tool/media/audio"),
    ("tool/chat/gen", "tool/media/generate"),
    ("tool/knowledge/web", "tool/web"),
    ("tool/mail", "tool/email"),
    ("tool/remind", "tool/schedule"),
    ("tool/task", "tool/schedule"),
    ("tool/media/emoji", "tool/emoji"),
    ("tool/memory_fetch", "tool/memory_search"),
    ("tool/memory_write", "tool/memory_add"),
    ("tool/memory_save", "tool/memory_add"),
]

RENAME = {
    "manage_permission": "admin_manage",
    "memory_fetch": "memory_search",
    "memory_write": "memory_add",
    "memory_save": "memory_add",
    "send_sticker": "send_emoji",
    "sticker_list": "list_emoji",
    "emoji_list": "list_emoji",
    "sticker_save": "save_emoji",
    "emoji_save": "save_emoji",
    "send_voice_clone": "send_voice",
    "remind_cancel": "schedule_del",
    "remind_add": "schedule_add",
    "remind_list": "schedule_list",
    "remind_del": "schedule_del",
    "task_add": "schedule_add",
    "task_list": "schedule_list",
    "task_del": "schedule_del",
    "web_search": "search",
    "web_fetch": "fetch",
}
REMOVED = {"clear_context", "send_image", "send_video", "send_text"}


def _move_dirs(ctx) -> bool:
    changed = False
    for old_rel, new_rel in PAIRS:
        old = ctx.root / old_rel
        new = ctx.root / new_rel
        if not old.is_dir():
            continue
        ctx.log(f"{old_rel} -> {new_rel}")
        if ctx.dry_run:
            changed = True
            continue
        new.mkdir(parents=True, exist_ok=True)
        for item in sorted(old.iterdir()):
            target = new / item.name
            if target.exists():
                ctx.log(f"跳过 {new_rel}/{item.name}（目标已存在，源文件留在 {old_rel}/{item.name}）")
                continue
            shutil.move(str(item), str(target))
            ctx.log(f"{old_rel}/{item.name} -> {new_rel}/{item.name}")
            changed = True
        if not any(old.iterdir()):
            old.rmdir()
            ctx.log(f"空目录 {old_rel} 已删除")
        else:
            ctx.log(f"{old_rel} 里还有没搬走的东西，保留不动")
    return changed


def _rename_levels(ctx) -> bool:
    changed = False
    tool_dir = ctx.root / "tool"
    if not tool_dir.is_dir():
        return False
    for path in sorted(tool_dir.rglob("config.json")):
        if not path.is_file():
            continue
        rel = path.relative_to(ctx.root).as_posix()
        data = ctx.read_json(rel)
        if not isinstance(data, dict):
            continue
        levels = data.get("levels")
        if not isinstance(levels, dict):
            continue
        hit = {old: levels.pop(old) for old in list(levels) if old in RENAME}
        dropped = {old: levels.pop(old) for old in list(levels) if old in REMOVED}
        if not hit and not dropped:
            continue
        for old, value in hit.items():
            levels.setdefault(RENAME[old], value)
        ctx.save_json(rel, data)
        notes = [f"{o}->{RENAME[o]}" for o in hit] + [f"{o}(工具已删)" for o in dropped]
        ctx.log(f"{rel} 的 levels 键：{', '.join(notes)}")
        changed = True
    return changed


def apply(ctx):
    changed = _move_dirs(ctx)
    changed = _rename_levels(ctx) or changed
    for old_rel in ("tool/send_text", "tool/manage_permission"):
        if (ctx.root / old_rel).is_dir():
            ctx.log(f"提示：{old_rel}/ 还留着，旧工具名建的配置目录已无人读取，确认无用时可删")
    if (ctx.root / "tool" / "memory" / "config.json").is_file():
        ctx.log("提示：tool/memory/config.json 是旧 clear_context 的配置，该工具已删除，可以删掉")
    if not changed:
        ctx.log("工具目录无需搬迁，无改动")