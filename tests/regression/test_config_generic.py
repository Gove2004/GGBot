"""通用配置回归：旧段迁移、模板自举、embedding 可选/关键词降级、Web 设置路径。"""

import json
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ggbot.core.config import ALLOWED_SETTINGS, Config  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.llm import LLMClient  # noqa: E402
from ggbot.llm.memory import MemoryStore  # noqa: E402

BASE = {
    "appid": "x", "appsecret": "y",
    "behavior": {"presence": {}, "reply": {}, "backlog": {}},
    "storage": {"temp_dir": "temp"},
    "web": {"log_level": "INFO"},
}


def test_migrate(tmp: Path):
    path = tmp / "legacy.json"
    data = dict(BASE)
    data["deepseek"] = {"base_url": "https://a/v1", "api_key": "k", "model": "m",
                        "request": {"temperature": 0.5}, "context": {"max_history_messages": 7}}
    data["embedding"] = {"base_url": "", "model": "", "api_key": ""}
    path.write_text(json.dumps(data), encoding="utf-8")
    cfg = Config(path)
    assert "deepseek" not in cfg.data and "models" in cfg.data and "llm" not in cfg.data
    assert cfg.model == "m" and cfg.request["temperature"] == 0.5
    assert cfg.embedding["enabled"] is False
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "deepseek" not in saved and "llm" not in saved, "迁移未写回文件"
    assert "vision" in saved["models"], "迁移未补齐 vision 段"
    assert cfg.vision["enabled"] and cfg.vision["model"] == "m", cfg.vision
    print("[PASS] migrate deepseek -> llm + vision fallback")


def test_bootstrap(tmp: Path):
    d = tmp / "fresh"
    d.mkdir()
    example = json.loads((ROOT / "db" / "config.example.json").read_text(encoding="utf-8"))
    assert example["permissions"]["default_level"] == 1, "示例配置不能漏回 2"
    (d / "config.example.json").write_text(json.dumps(example), encoding="utf-8")
    try:
        Config(d / "config.json")
    except RuntimeError as e:
        assert "已根据模板生成" in str(e)
    else:
        raise AssertionError("缺少配置时应提示")
    assert (d / "config.json").exists()
    print("[PASS] bootstrap from config.example.json")


def test_embedding_optional(tmp: Path):
    data = dict(BASE)
    data["llm"] = {"base_url": "https://a/v1", "api_key": "k", "model": "m"}
    data["embedding"] = {"enabled": True, "base_url": "", "model": "", "api_key": ""}
    path = tmp / "keyword.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    cfg = Config(path)
    storage = Storage(tmp / "mem.db")
    mem = MemoryStore(cfg, storage)
    assert mem.enabled is False and mem.client is None
    sid = storage.get_or_create_session("c2c:TEST0001", "c2c")
    mid = mem.add("小明喜欢喝美式，不加糖", session_id=sid)
    hits = mem.search("小明喜欢喝什么", k=3)
    assert hits and hits[0]["id"] == mid, hits
    mem.update(mid, content="小明喜欢喝拿铁")
    assert mem.search("拿铁")
    assert mem.sweep() == {"expired": 0, "faded": 0, "over_cap": 0, "merged": 0, "total": 1}
    assert mem.embed_status()["enabled"] is False
    assert not storage.get_memory(mid)["embedding"]
    storage.close()
    print("[PASS] embedding optional + keyword fallback")


def test_vision_backfill(tmp: Path):
    data = dict(BASE)
    data["llm"] = {"base_url": "https://a/v1", "api_key": "k", "model": "chat"}
    data["vision"] = {"enabled": True, "model": "vision", "max_chars": 200}
    path = tmp / "vision_old.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    cfg = Config(path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "thinking" in saved["models"]["vision"], f"vision 段未补齐 thinking: {saved['models']['vision']}"
    assert cfg.vision["thinking"] == "disabled", cfg.vision   # 落盘的还是空，读出来固定 disabled
    print("[PASS] vision block backfills thinking on load")


def test_vision_config(tmp: Path):
    data = dict(BASE)
    data["llm"] = {"base_url": "https://a/v1", "api_key": "k", "model": "chat",
                   "request": {"thinking": "disabled"}}
    data["vision"] = {"enabled": True, "base_url": "", "api_key": "", "model": "",
                      "max_chars": 0, "max_tokens": "bad"}
    path = tmp / "vision.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    cfg = Config(path)
    v = cfg.vision
    assert v["enabled"] and v["base_url"] == "https://a/v1"
    assert v["api_key"] == "k" and v["model"] == "chat"
    assert v["max_chars"] == 240 and v["max_tokens"] == 200, v
    assert v["thinking"] == "disabled", v          # 同厂商且未显式配置：识图固定禁用思考
    # 对话开了思考不能把识图一起拖坏（flash 会把 max_tokens 吃在推理上、正文返空）
    data["llm"]["request"] = {"thinking": "enabled"}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert Config(path).vision["thinking"] == "disabled", "识图跟随了对话的 thinking"
    data["vision"] = {"enabled": True, "base_url": "", "api_key": "", "model": "",
                      "thinking": "enabled"}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert Config(path).vision["thinking"] == "enabled", "显式配置被覆盖"
    data["vision"] = {"enabled": True, "base_url": "https://v/v1", "api_key": "vk",
                      "model": "vision-model"}
    path.write_text(json.dumps(data), encoding="utf-8")
    v = Config(path).vision
    assert v["base_url"] == "https://v/v1" and v["model"] == "vision-model"
    assert v["thinking"] == "", v                  # 换了服务商就不透传扩展字段
    data["vision"] = {"enabled": True, "base_url": "https://v/v1", "api_key": "vk",
                      "model": "vision-model", "thinking": "enabled"}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert Config(path).vision["thinking"] == "enabled"
    data["vision"] = {"enabled": False}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert Config(path).vision["enabled"] is False
    print("[PASS] vision config inheritance / override / disable")


def test_llm_validation(tmp: Path):
    data = dict(BASE)
    data["llm"] = {"base_url": "", "api_key": "", "model": ""}
    path = tmp / "llm_bad.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    try:
        LLMClient(Config(path))
    except RuntimeError as e:
        assert "models.chat 配置不完整" in str(e)
    else:
        raise AssertionError("空 llm 配置应报错")
    data["llm"] = {"base_url": "https://a/v1", "api_key": "k", "model": "m"}
    path.write_text(json.dumps(data), encoding="utf-8")
    client = LLMClient(Config(path))
    assert client.model == "m" and str(client.client.base_url).startswith("https://a/v1")
    print("[PASS] llm config validation (vendor-neutral)")


def test_legacy_prompt_reset(tmp: Path):
    data = dict(BASE)
    data["llm"] = {"system_prompt": "【你是谁】\n童心然\n【行动】\n旧版人设"}
    path = tmp / "legacy_prompt.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    cfg = Config(path)
    assert cfg.llm["system_prompt"] == "", "旧版内置人设应清空，改用新默认"
    assert Path(f"{path}.bak-system-prompt").exists(), "清空前应先备份"
    assert json.loads(path.read_text(encoding="utf-8"))["models"]["chat"]["system_prompt"] == ""
    print("[PASS] legacy system_prompt reset")


def test_web_paths():
    example = json.loads((ROOT / "db" / "config.example.json").read_text(encoding="utf-8"))

    def has(d, dotted):
        node = d
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return False
            node = node[part]
        return True

    html = (ROOT / "ggbot" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    ui_paths = set(re.findall(r'data-path="([^"]+)"', html))
    allowed = set(ALLOWED_SETTINGS)  # 白名单直接取真值，不再从某个源文件里刮字符串
    missing = sorted(p for p in ui_paths if not has(example, p))
    assert not missing, f"示例配置缺少 UI 路径: {missing}"
    assert ui_paths <= allowed, f"UI 路径不在白名单: {ui_paths - allowed}"
    assert not any(p.startswith("deepseek.") for p in ui_paths | allowed)
    leaked = sorted(p for p in allowed if p.split(".")[-1] in ("api_key", "base_url", "token", "secret"))
    assert not leaked, f"白名单不应包含凭据路径: {leaked}"
    print(f"[PASS] web settings {len(ui_paths)} paths in example & whitelist（白名单 {len(allowed)} 项，无凭据）")


with tempfile.TemporaryDirectory() as td:
    tmp = Path(td)
    test_migrate(tmp)
    test_bootstrap(tmp)
    test_embedding_optional(tmp)
    test_vision_backfill(tmp)
    test_vision_config(tmp)
    test_llm_validation(tmp)
    test_legacy_prompt_reset(tmp)
    test_web_paths()
    print("ALL PASS")
