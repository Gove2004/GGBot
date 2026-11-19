"""验证：发送者等级、工具门槛、schema 裁剪与执行期授权。"""

import atexit
import asyncio
import json
import logging
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.auth import DEFAULT_LEVEL, Permissions
from ggbot.core.storage import READ_READ, REPLY_NONE, Storage
from tool import ToolExecutor

assert DEFAULT_LEVEL == 1, "APP 代码兜底也必须是 1"

ROOT = Path(__file__).resolve().parent / "_perm_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))  # 运行后不留临时目录
ROOT.mkdir(parents=True)

db = ROOT / "ggbot.db"
storage = Storage(db)
cfg = SimpleNamespace(
    db_path=db,
    temp_dir=ROOT / "temp",
    tool_dir=ROOT / "tool",
    reply={},
    data={"permissions": {"default_level": 1, "owners": ["owner-openid"]}},
)

# ---------- 等级解析 ----------
perms = Permissions(cfg, storage)
assert perms.default_level == 1, "陌生人默认只到 L1，L2 工具要显式提级"
assert storage.get_actor("owner-openid")["level"] == 5, "config owner 应被补成 5 级"
assert perms.resolve("stranger")["level"] == 1 and not perms.resolve("stranger")["known"]
assert perms.resolve("")["level"] == 0, "空 openid 视为禁止"
assert perms.set_level("vip", 4, name="阿泽")["level"] == 4
assert perms.resolve("vip") == {"openid": "vip", "name": "阿泽", "level": 4, "known": True}
assert perms.set_level("vip", 9)["level"] == 5, "超上限要夹到 5"
assert perms.set_level("bad", -3)["level"] == 0, "低于 0 要夹到 0"
assert storage.get_actor("vip")["name"] == "阿泽", "更新等级不应丢昵称"

storage.add_message(
    storage.get_or_create_session("group:G1", "group"), "user", "sender-1", "hi",
    None, "m1", 1, None, False, False, read_state=READ_READ, reply_state=REPLY_NONE,
    sender_name="小明",
)
members = perms.members()
owner = next(m for m in members if m["openid"] == "owner-openid")
assert owner["explicit"] and owner["level"] == 5, owner
assert any(m["openid"] == "sender-1" and m["level"] == 1 and not m["explicit"] for m in members)

# ---------- owners 为空：WARN，但不阻断 ----------
records = []


class Capture(logging.Handler):
    def emit(self, record):
        records.append(record)


auth_log = logging.getLogger("ggbot.core.auth")
handler = Capture()
old_level = auth_log.level
auth_log.setLevel(logging.WARNING)
auth_log.addHandler(handler)
try:
    empty = Permissions(SimpleNamespace(data={"permissions": {"default_level": 1, "owners": []}}),
                        storage)
finally:
    auth_log.removeHandler(handler)
    auth_log.setLevel(old_level)
assert empty.default_level == 1
assert any(r.levelno == logging.WARNING and "permissions.owners" in r.getMessage()
           and "不会自动引导" in r.getMessage() for r in records), records

# ---------- 全量下发 ----------
ex = ToolExecutor(cfg, storage, None, None)


def names():
    return [s["function"]["name"] for s in ex.schemas()]


l = names()
assert "send_text" not in l, "正文由 outbound 通道发，不进工具列表"
assert "send_text" not in ex.registry.tools, "正文通道不是 Tool（住在 ggbot/core/outbound.py）"
assert not hasattr(ex, "hints"), "工具提示词注入已去掉，全靠 schema 里的 description"
assert "memory_add" in l and "admin_manage" in l, "低等级成员也看得到全部工具，门槛只在执行期校验"
assert ex.registry.tools["send_email"].required_level() == 3
assert ex.registry.tools["send_voice"].required_level() == 2
assert ex.registry.tools["generate_image"].required_level() == 4
assert ex.registry.tools["admin_manage"].required_level() == 5

# ---------- 配置覆盖 ----------
# 用 memory_add：它不需要任何密钥，空配置目录下也是启用状态，才会真的进下发列表
ex.set_level("memory_add", 1)
assert "memory_add" in names()
ex.set_level("memory_add", 6)
assert "memory_add" not in names(), "6 = 永久锁，不进任何人的列表"
data = json.loads((ROOT / "tool" / "memory_add" / "config.json").read_text(encoding="utf-8"))
assert data["levels"]["memory_add"] == 6
ex.set_level("memory_add", 2)
data = json.loads((ROOT / "tool" / "memory_add" / "config.json").read_text(encoding="utf-8"))
assert "levels" not in data, "回到类默认时应清掉覆盖"

# ---------- 执行期授权 ----------
async def auth_checks():
    denied = await ex.execute("memory_add", {"content": "记住了"}, {
        "actor": {"openid": "u1", "name": "小明", "level": 1}, "session_id": "c2c:u1"})
    assert denied["ok"] is False and "权限不足" in denied["error"], denied

    # 未登记发送者按 default 1；L2 工具在执行期必须被挡住
    stranger = perms.resolve("stranger")
    assert stranger["level"] == 1, stranger
    denied = await ex.execute("memory_add", {"content": "记住了"}, {
        "actor": stranger, "session_id": "c2c:stranger"})
    assert denied["ok"] is False and "需要 L2" in denied["error"], denied

    denied = await ex.execute("admin_manage", {"action": "list"}, {
        "actor": {"openid": "u1", "name": "小明", "level": 4}, "session_id": "c2c:u1"})
    assert denied["ok"] is False and "权限不足" in denied["error"], denied

    allowed = await ex.execute("admin_manage", {"action": "list"}, {
        "actor": {"openid": "u1", "name": "Gove", "level": 5}, "session_id": "c2c:u1"})
    assert allowed["ok"] is True and allowed.get("members"), allowed

    no_actor = await ex.execute("silence", {}, {"session_id": "c2c:u1"})
    assert no_actor["ok"] is False and "权限不足" in no_actor["error"], "缺少 actor 必须拒绝"

    unknown = await ex.execute("nope", {}, {"actor": {"level": 5}})
    assert unknown["ok"] is False

    ex.set_level("memory_add", 6)
    locked = await ex.execute("memory_add", {"content": "记住了"}, {
        "actor": {"openid": "u1", "name": "小明", "level": 5}, "session_id": "c2c:u1"})
    assert locked["ok"] is False and "永久锁" in locked["error"], locked
    ex.set_level("memory_add", 2)


asyncio.run(auth_checks())
print("OK: actors, resolve, full dispatch, level override, execute-time auth")
storage.close()
