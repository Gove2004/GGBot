"""验证：发送者等级、工具门槛、全量下发与执行期授权。"""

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
    data={"permissions": {"default_level": 1}},
)

# ---------- 等级解析 ----------
perms = Permissions(cfg, storage)
assert perms.default_level == 1, "陌生人默认只到 L1，L2 工具要显式提级"
assert not storage.list_actors(), "构造不能写任何成员：L5 只在面板手动设置，没有配置引导"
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
vip_row = next(m for m in members if m["openid"] == "vip")
assert vip_row["explicit"] and vip_row["level"] == 5, vip_row
assert any(m["openid"] == "sender-1" and m["level"] == 1 and not m["explicit"] for m in members)

# ---------- 没有 owners 引导：构造不写成员、不发 WARN ----------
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
    again = Permissions(SimpleNamespace(data={"permissions": {"default_level": 1}}), storage)
finally:
    auth_log.removeHandler(handler)
    auth_log.setLevel(old_level)
assert again.default_level == 1
assert not records, "owners 机制已删，构造不该再有任何告警"
assert not hasattr(again, "owners") and not hasattr(again, "_bootstrap"), "owners 引导机制应整个移除"

# ---------- 全量下发 ----------
ex = ToolExecutor(cfg, storage, None, None)


def names():
    return [s["function"]["name"] for s in ex.schemas()]


l = names()
assert "send_text" not in l, "正文由 outbound 通道发，不进工具列表"
assert "send_text" not in ex.registry.tools, "正文通道不是 Tool（住在 ggbot/core/outbound.py）"
assert not hasattr(ex, "hints"), "工具提示词注入已去掉，全靠 schema 里的 description"
assert "memory_add" in l and "admin_manage" not in l, "后台管理不再下发给模型"
assert "generate_image" not in ex.registry.tools and "bash" not in ex.registry.tools, \
    "生图与宿主机 shell 已整条移除"
assert ex.registry.tools["send_email"].required_level() == 3
assert ex.registry.tools["send_voice"].required_level() == 2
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
