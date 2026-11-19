"""Web 权限 API：成员等级与工具门槛（需登录）。"""

import atexit
import gc
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.auth import Permissions
from ggbot.core.storage import Storage
from ggbot.web import server
from tool import ToolExecutor

ROOT = Path(__file__).resolve().parent / "_web_perm_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: (gc.collect(), shutil.rmtree(ROOT, ignore_errors=True)))  # 运行后不留临时目录
ROOT.mkdir(parents=True)

db = ROOT / "ggbot.db"
storage = Storage(db)


class Cfg:
    def __init__(self):
        self.db_path = db
        self.temp_dir = ROOT / "temp"
        self.tool_dir = ROOT / "tool"
        self.reply = {}
        self.log_file = ROOT / "ggbot.log"
        self.web_cfg = {"token": "tok"}
        self.data = {
            "web": {"token": "tok", "log_level": "INFO"},
            "permissions": {"default_level": 2, "owners": []},
        }

    def get_by_path(self, path):
        node = self.data
        for key in path.split("."):
            node = node.get(key) if isinstance(node, dict) else None
        return node

    def set_by_path(self, path, value):
        return True

    def save(self):
        return None


cfg = Cfg()
perms = Permissions(cfg, storage)
ex = ToolExecutor(cfg, storage, None, None)


class Presence:
    def __init__(self):
        self.executor = ex
        self.perms = perms

    def status(self):
        return {"state": "offline", "sessions": [], "default_level": perms.default_level}


client = TestClient(server.create_app(cfg, storage, object(), Presence()))

# 未登录不可访问
assert client.get("/api/page/permissions").status_code == 401
assert client.post("/api/actors", json={"openid": "u1", "level": 3}).status_code == 401
assert client.post("/api/tools/send_text/level", json={"level": 6}).status_code == 401

assert client.post("/api/login", json={"token": "tok"}).status_code == 200

# 成员列表（权限页的快照一次给全：成员表 + 工具门槛表 + 等级契约）
r = client.get("/api/page/permissions")
assert r.status_code == 200, r.text
d = r.json()["permissions"]
assert d["default_level"] == 2
assert d["members"] == []
# 等级的名字表与上下限是一份契约（后端 _level_contract），挂在快照的 levels 上：
# 前端不留兜底名字也不留兜底数字，工具页拿到的必须是同一份
lv = r.json()["levels"]
assert lv["max_level"] == 5 and lv["locked_level"] == 6
assert lv["level_names"]["0"] == "禁止" and lv["level_names"]["5"] == "归属"
assert [t["name"] for t in r.json()["tools"]], "工具清单没跟着给，门槛表就是空的"
assert client.get("/api/page/tools").json()["levels"] == lv, "工具页没带同一份等级契约，名字表就成两份了"

# 设置成员
r = client.post("/api/actors", json={"openid": "user-1", "level": 4, "name": "阿泽"})
assert r.status_code == 200, r.text
assert r.json()["actor"]["level"] == 4
assert perms.resolve("user-1") == {"openid": "user-1", "name": "阿泽", "level": 4, "known": True}
assert storage.get_actor("user-1")["level"] == 4

# 非法等级 / 空 openid
assert client.post("/api/actors", json={"openid": "user-1", "level": 6}).status_code == 400
assert client.post("/api/actors", json={"openid": "user-1", "level": -1}).status_code == 400
assert client.post("/api/actors", json={"openid": "  ", "level": 3}).status_code == 400

# 工具门槛
r = client.post("/api/tools/send_email/level", json={"level": 2})
assert r.status_code == 200, r.text
assert r.json()["level"] == 2
assert ex.registry.tools["send_email"].required_level() == 2
data = json.loads((ROOT / "tool" / "email" / "config.json").read_text(encoding="utf-8"))
assert data["levels"]["send_email"] == 2

r = client.post("/api/tools/send_email/level", json={"level": 6})
assert r.status_code == 200 and r.json()["level"] == 6
assert "send_email" not in [s["function"]["name"] for s in ex.schemas()], "6 = 永久锁：不下发"

assert client.post("/api/tools/send_email/level", json={"level": 0}).status_code == 400
assert client.post("/api/tools/send_email/level", json={"level": 7}).status_code == 400
assert client.post("/api/tools/nope/level", json={"level": 2}).status_code == 404

# 工具页与权限页吃同一份 tools 数据集，门槛口径两边都得对
r = client.get("/api/page/tools")
assert r.status_code == 200
row = next(t for t in r.json()["tools"] if t["name"] == "generate_image")
assert row["min_level"] == 4 and row["level_default"] == 4

print("OK: web actors/tool level API, auth gate, validation, lock")
storage.close()
