"""面板模型接入：鉴权、脱敏、专用写入、api_key 只写不读、非法输入拒绝。"""
import json
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.config import Config
from ggbot.web.server import create_app


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


TOKEN = "models-token"
tmp = Path(tempfile.mkdtemp(prefix="ggbot_web_models_"))
CFG = tmp / "config.json"
CFG.write_text(json.dumps({
    "appid": "a", "appsecret": "s",
    "models": {"chat": {"base_url": "https://chat.example/v1", "api_key": "chat-secret",
                        "model": "chat-m", "request": {}, "pricing": {}, "context": {}},
               "aux": {}, "vision": {}, "embedding": {}},
    "web": {"host": "127.0.0.1", "port": 1, "token": TOKEN, "log_level": "INFO"},
    "storage": {"temp_dir": "temp/_wm", "db_path": "db/_wm.db"},
}), encoding="utf-8")
cfg = Config(CFG)
client = TestClient(create_app(cfg, None, None, None))
hdr = {"X-Token": TOKEN}


def disk_models():
    return json.loads(CFG.read_text(encoding="utf-8"))["models"]


# 1. 鉴权与脱敏
check("needs_token", client.get("/api/page/settings").status_code == 401)
settings = client.get("/api/page/settings", headers=hdr).json()["settings"]
check("masked_key", settings["config"]["models"]["chat"]["api_key"] == "***")
check("model_fields_payload", "api_key" in settings["model_fields"]["aux"]
      and "batch_size" in settings["model_fields"]["embedding"])

# 2. 写入四个角色；api_key 不出现在响应里
r = client.post("/api/models", headers=hdr, json={
    "aux": {"enabled": True, "model": "aux-m", "base_url": "https://aux.example/v1",
            "api_key": "sk-aux-secret"},
    "vision": {"model": "vision-m"},
    "embedding": {"enabled": False, "batch_size": 16},
}).json()
check("updated_roles", set(r["updated"]) == {"aux", "vision", "embedding"}, r["updated"])
check("restart_required", r["restart_required"] is True)
check("key_never_echoed", "sk-aux-secret" not in json.dumps(r, ensure_ascii=False))
check("disk_written", disk_models()["aux"]["api_key"] == "sk-aux-secret"
      and disk_models()["aux"]["model"] == "aux-m"
      and disk_models()["embedding"]["batch_size"] == 16)

# 3. api_key 遮罩值/留空保持原值；clear 才清空
client.post("/api/models", headers=hdr, json={"aux": {"api_key": "***"}})
check("masked_keeps", disk_models()["aux"]["api_key"] == "sk-aux-secret")
client.post("/api/models", headers=hdr, json={"aux": {"clear_api_key": True}})
check("clear_works", disk_models()["aux"]["api_key"] == "")

# 4. 非法 role/字段/URL/batch 被拒
r = client.post("/api/models", headers=hdr, json={
    "nope": {"model": "x"},
    "chat": {"model": "chat-2", "bogus": 1, "base_url": "ftp://bad"},
    "embedding": {"batch_size": 0},
}).json()
check("reject_unknown_role", "nope" in r["rejected"], r["rejected"])
check("reject_unknown_field", "chat.bogus" in r["rejected"], r["rejected"])
check("bad_url_ignored", disk_models()["chat"]["base_url"] == "https://chat.example/v1")
check("bad_batch_ignored", disk_models()["embedding"]["batch_size"] == 16)
print("ALL PASS")
