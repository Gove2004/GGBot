"""一次性配置对齐：把仍停在旧默认的配置值换到新默认，并删掉已无代码读取的废弃键。

只认「值仍等于旧默认」的键：主人后来在面板上调过的数一律不动，重复运行无副作用。
"""
import json

ID = "0001_config_limits"
DESCRIPTION = "配置旧默认对齐与废弃键清理"

# (配置文件, 键路径, 旧默认, 新默认)。键不存在、或值已被改成别的数，都不动。
MIGRATIONS = [
    ("db/config.json", ("behavior", "presence", "proactive_per_minute"), 6, 20),
    ("db/config.json", ("behavior", "presence", "proactive_per_day"), 1000, 0),
    ("db/config.json", ("behavior", "presence", "max_unread_per_turn"), 8, 30),
    ("db/config.json", ("behavior", "backlog", "online_max_messages"), 16, 50),
    ("tool/schedule/config.json", ("min_interval_sec",), 300, 60),
    ("tool/schedule/config.json", ("max_pending",), 20, 50),
    ("tool/emoji/config.json", ("max_per_turn",), 1, 0),
    ("tool/emoji/config.json", ("min_interval_sec",), 10, 0),
    # 记忆整库上限统一到 1024：历史上代码默认值先后是 400 / 800 / 4096
    ("db/config.json", ("memory", "max_memories"), 400, 1024),
    ("db/config.json", ("memory", "max_memories"), 800, 1024),
    ("db/config.json", ("memory", "max_memories"), 4096, 1024),
]

# 代码已经不再读的残留键：留着只会让看配置的人以为它还有用
DROPS = [
    ("db/config.json", ("models", "chat", "context", "message_format")),
    ("db/config.json", ("memory", "max_per_subject")),
    ("db/config.json", ("life", "max_writes_per_day")),
    ("tool/schedule/config.json", ("max_self_per_day",)),
    ("tool/schedule/config.json", ("max_wake_per_day",)),
]


def _parent(data, path):
    cur = data
    for key in path[:-1]:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur if isinstance(cur, dict) else None


def migrate_value(data, path, old, new):
    holder = _parent(data, path)
    if holder is None or path[-1] not in holder:
        return False
    if holder[path[-1]] == new or holder[path[-1]] != old:
        return False
    holder[path[-1]] = new
    return True


def drop_key(data, path):
    holder = _parent(data, path)
    if holder is None or path[-1] not in holder:
        return False
    del holder[path[-1]]
    return True


def apply(ctx):
    cache, dirty, count = {}, set(), 0
    for rel, path, old, new in MIGRATIONS:
        data = cache.get(rel) if rel in cache else ctx.read_json(rel)
        cache[rel] = data
        if data is not None and migrate_value(data, path, old, new):
            ctx.log(f"{rel}: {'.'.join(path)} {old} -> {new}")
            dirty.add(rel)
            count += 1
    for rel, path in DROPS:
        data = cache.get(rel) if rel in cache else ctx.read_json(rel)
        cache[rel] = data
        if data is not None and drop_key(data, path):
            ctx.log(f"{rel}: 删掉已废弃的 {'.'.join(path)}")
            dirty.add(rel)
            count += 1
    if not count:
        ctx.log("配置已是新口径，无改动")
        return
    for rel in sorted(dirty):
        ctx.save_json(rel, cache[rel])
    if ctx.dry_run:
        ctx.log(f"--dry-run：将改 {count} 处，未写盘")
    else:
        ctx.log(f"配置对齐完成，共 {count} 处")