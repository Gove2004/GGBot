"""一次性移除费用估计系统：删掉配置里已无代码读取的 pricing 段。

token 用量仍按服务商 usage 统计；费用单价、分时倍率与货币符号整套下线，
残留键留着只会让看配置的人以为面板还会估算费用。
"""
ID = "0004_remove_pricing"
DESCRIPTION = "移除费用估计配置（models.chat.pricing / models.aux.pricing）"

DROPS = [
    ("db/config.json", ("models", "chat", "pricing")),
    ("db/config.json", ("models", "aux", "pricing")),
]


def _parent(data, path):
    cur = data
    for key in path[:-1]:
        if not isinstance(cur, dict) or key not in cur:
            return None
        cur = cur[key]
    return cur if isinstance(cur, dict) else None


def apply(ctx):
    data = ctx.read_json("db/config.json")
    if not isinstance(data, dict):
        ctx.log("db/config.json 不存在或不是 JSON 对象，跳过")
        return
    count = 0
    for rel, path in DROPS:
        holder = _parent(data, path)
        if holder is None or path[-1] not in holder:
            continue
        del holder[path[-1]]
        ctx.log(f"{rel}: 删掉已废弃的 {'.'.join(path)}")
        count += 1
    if not count:
        ctx.log("配置里没有 pricing 段，无改动")
        return
    ctx.save_json("db/config.json", data)
    if ctx.dry_run:
        ctx.log(f"--dry-run：将删 {count} 处，未写盘")
    else:
        ctx.log(f"费用估计配置移除完成，共 {count} 处")