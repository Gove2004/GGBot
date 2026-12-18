#!/usr/bin/env python3
"""把线上配置里「还停在旧默认」的次数上限换到新默认。

为什么需要这一步：db/config.json 与 tool/*/config.json 被 deploy/rsync-filter.txt 排除在
同步之外（它们装着密钥、库路径与主人自己调过的数），线上一直是文件本身说了算；
ggbot/core/config.py 的 _ensure_defaults 只补缺失的键、不改已有值。所以光改代码里的默认值，
对已经跑着的线上机器一个数都改不到——这个脚本补的就是这一段。

只认「值仍等于旧默认」的键：主人后来在面板上调过的数（哪怕调成别的收敛值）一律不动。
于是本脚本重复执行没有副作用，也不需要标记文件。

    python deploy/apply_config_limits.py            # 就地把旧默认换掉
    python deploy/apply_config_limits.py --dry-run  # 只打印会改什么
    python deploy/apply_config_limits.py /opt/GGBot # 指定项目目录（默认脚本所在目录的上一级）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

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
    # 记忆整库上限统一到 1024：历史上代码默认值先后是 400 / 800 / 4096，
    # 线上配置只要还停在这些旧默认上，就一次对齐到 1024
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
    """值恰好还是旧默认才换；返回是否改了。"""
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


def load(rel, root, cache):
    """同一个文件只读一次；坏 JSON / 不存在都记进 cache 并返回 None。"""
    if rel in cache:
        return cache[rel]
    path = root / rel
    data = None
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"[deploy] {rel} 读不动（{exc}），跳过")
    cache[rel] = data
    return data


def main(argv):
    dry = "--dry-run" in argv
    given = [a for a in argv if not a.startswith("-")]
    root = Path(given[0]) if given else Path(__file__).resolve().parents[1]

    cache, dirty, count = {}, set(), 0
    for rel, path, old, new in MIGRATIONS:
        data = load(rel, root, cache)
        if data is not None and migrate_value(data, path, old, new):
            print(f"[deploy] {rel}: {'.'.join(path)} {old} -> {new}")
            dirty.add(rel)
            count += 1
    for rel, path in DROPS:
        data = load(rel, root, cache)
        if data is not None and drop_key(data, path):
            print(f"[deploy] {rel}: 删掉已废弃的 {'.'.join(path)}")
            dirty.add(rel)
            count += 1

    if not count:
        print("[deploy] 配置上限已是新口径，无改动")
        return 0
    if dry:
        print(f"[deploy] --dry-run：将改 {count} 处，未写盘")
        return 0
    for rel in sorted(dirty):
        target = root / rel
        target.write_text(json.dumps(cache[rel], ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
        print(f"[deploy] 已写回 {rel}")
    print(f"[deploy] 配置上限迁移完成，共 {count} 处")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
