"""验证 level 5 权限管理工具：目标匹配、授予/收回、越级保护、帮助与列表。"""

import atexit
import asyncio
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.auth import LEVEL_MAX, LEVEL_NAMES
from ggbot.core.storage import READ_READ, REPLY_NONE, Storage
from tool.admin.permissions import AdminManage, parse_level
from tool.base import ToolRuntime

ROOT = Path(__file__).resolve().parent / "_admin_test"
shutil.rmtree(ROOT, ignore_errors=True)


def _purge():
    # 循环引用里的 SQLite 连接要等一次回收才释放文件句柄，再重试删除
    import gc

    gc.collect()
    for _ in range(20):
        try:
            shutil.rmtree(ROOT)
            return
        except OSError:
            time.sleep(0.05)


atexit.register(_purge)
ROOT.mkdir(parents=True)

storage = Storage(ROOT / "ggbot.db")
cfg = SimpleNamespace(data={"permissions": {"default_level": 2}}, temp_dir=ROOT / "temp", tool_dir=ROOT / "tool")
tool = AdminManage(ToolRuntime(cfg, storage, None, None))

OWNER = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"  # 32 位
MING = "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
MING2 = "CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC"
AZE = "DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD"
PEER = "EEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEE"
sid = storage.get_or_create_session("group:G1", "group")

storage.set_actor(OWNER, 5, name="主人")
storage.set_actor(PEER, 5, name="另一个归属")
for oid, name in ((MING, "小明"), (MING2, "小明"), (AZE, "阿泽")):
    storage.add_message(
        sid, "user", oid, "hello",
        read_state=READ_READ, reply_state=REPLY_NONE, sender_name=name,
    )

OWNER_CTX = {"actor": {"openid": OWNER, "name": "主人", "level": 5}, "session_id": sid}


def run(args, ctx=None):
    return asyncio.run(tool.run(args, ctx or OWNER_CTX))


def main():
    # 等级名称与数值
    assert parse_level("心腹") == 4 and parse_level("4") == 4 and parse_level(2) == 2
    for bad in ("上帝", "6", -1, 7, ""):
        try:
            parse_level(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"应拒绝等级: {bad}")

    # 重名 → 候选
    res = run({"action": "grant", "target": "小明", "level": "3"})
    assert res["ok"] is False and len(res["candidates"]) == 2, res

    # 按昵称授予 + 中文等级
    res = run({"action": "grant", "target": "阿泽", "level": "心腹"})
    assert res["ok"] and res["level"] == 4, res
    assert storage.get_actor(AZE)["level"] == 4

    # 按 8 位 id 收回
    res = run({"action": "revoke", "target": "DDDDDDDD"})
    assert res["ok"] and res["level"] == 0 and storage.get_actor(AZE)["level"] == 0, res

    # 按完整 openid 调整
    res = run({"action": "grant", "target": MING, "level": 2})
    assert res["ok"] and storage.get_actor(MING)["level"] == 2, res

    # 未登记的完整 openid 可直接授予
    newbie = "FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF"
    res = run({"action": "grant", "target": newbie, "level": "1"})
    assert res["ok"] and storage.get_actor(newbie)["level"] == 1, res

    # 越级 / 越权
    res = run({"action": "grant", "target": AZE, "level": 6})
    assert res["ok"] is False and f"0-{LEVEL_MAX}" in res["error"], res
    res = run({"action": "grant", "target": "阿拉丁", "level": 2})
    assert res["ok"] is False and "没找到" in res["error"], res
    res = run({"action": "revoke", "target": PEER})
    assert res["ok"] is False and "同级或更高" in res["error"], res
    res = run({"action": "grant", "target": "阿泽", "level": 3},
              {"actor": {"openid": MING, "level": 4, "name": "小明"}, "session_id": sid})
    assert res["ok"] is False and f"仅限 L{LEVEL_MAX} {LEVEL_NAMES[LEVEL_MAX]}" in res["error"], res

    # 列表与帮助
    res = run({"action": "list"})
    assert res["ok"] and res["default_level"] == 2 and res["members"], res
    names = {m["name"]: m for m in res["members"]}
    assert names["主人"]["level"] == 5 and names["主人"]["explicit"] is True
    res = run({"action": "help"})
    assert res["ok"] and len(res["levels"]) == LEVEL_MAX + 1, res

    # 自己降级带提示
    res = run({"action": "grant", "target": OWNER, "level": 2})
    assert res["ok"] and res["warning"] and storage.get_actor(OWNER)["level"] == 2, res

    # 注册表：管理工具对所有人下发（门槛只在执行期拦）；门槛 6 即永久锁，不进列表
    from tool.base import ToolRegistry
    cfg2 = SimpleNamespace(data={"permissions": {"default_level": 2}},
                           temp_dir=ROOT / "temp", tool_dir=Path(__file__).resolve().parents[2] / "tool")
    registry = ToolRegistry(ToolRuntime(cfg2, storage, None, None))
    names = {t.name for t in registry.dispatched()}
    assert "admin_manage" in names, "默认 L2 也看得到管理工具，越权调用才失败"

    lock_dir = ROOT / "tool" / "admin"
    lock_dir.mkdir(parents=True, exist_ok=True)
    (lock_dir / "config.json").write_text(
        '{"enabled": true, "levels": {"admin_manage": 6}}', encoding="utf-8"
    )
    cfg3 = SimpleNamespace(data={"permissions": {"default_level": 2}},
                           temp_dir=ROOT / "temp", tool_dir=ROOT / "tool")
    locked = AdminManage(ToolRuntime(cfg3, storage, None, None))
    assert locked.required_level() == 6, locked.required_level()
    print("OK: admin tool grant/revoke/list/help, ambiguity, escalation guard, registry dispatch")


if __name__ == "__main__":
    main()
    storage.close()
    _purge()
