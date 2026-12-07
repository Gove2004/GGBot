"""模型角色配置：旧段迁移、四角色解析、辅助模型继承/关闭/回退。"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.config import Config, MODEL_FIELDS


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


TMP = Path(tempfile.mkdtemp(prefix="ggbot_models_"))

BASE_LEGACY = {
    "appid": "a", "appsecret": "s",
    "llm": {
        "base_url": "https://chat.example/v1", "api_key": "ck", "model": "chat-m",
        "request": {"temperature": 0.6},
        "pricing": {"currency": "¥", "input_per_mtok": 2},
        "context": {"max_history_messages": 256},
    },
    "vision": {"enabled": True, "base_url": "https://vision.example/v1",
               "api_key": "vk", "model": "vision-m"},
    "embedding": {"enabled": False, "base_url": "", "api_key": "", "model": ""},
    "web": {"host": "127.0.0.1", "port": 1, "token": "t", "log_level": "INFO"},
    "storage": {"temp_dir": "temp/_models", "db_path": "db/_models.db"},
}


def write(name, data):
    path = TMP / name
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


# 1. 旧 llm/vision/embedding → models，旧键删除并留备份
path = write("legacy.json", BASE_LEGACY)
cfg = Config(path)
saved = json.loads(path.read_text(encoding="utf-8"))
check("migrated_models", "models" in saved and "llm" not in saved
      and "vision" not in saved and "embedding" not in saved, sorted(saved))
check("chat_moved", cfg.model == "chat-m" and cfg.llm["request"]["temperature"] == 0.6)
check("vision_inherits", cfg.vision["base_url"] == "https://vision.example/v1"
      and cfg.vision["model"] == "vision-m")
check("embedding_moved", cfg.embedding["enabled"] is False)
check("aux_absent_means_none", cfg.aux is None)
check("backup_written", bool(list(TMP.glob("legacy.json.bak-models-*"))))
# 一次性迁移的产物必须与模板同形：chat 也要补 provider 等连接键，面板模型卡片不能空着
check("chat_shape_complete", cfg.llm.get("provider") == "openai"
      and set(cfg.llm) >= {"provider", "base_url", "api_key", "model",
                           "system_prompt", "request", "pricing", "context"},
      sorted(cfg.llm))
check("chat_provider_saved",
      saved["models"]["chat"]["provider"] == "openai", saved["models"]["chat"].get("provider"))
Config(path)  # 再开一次：已是 models 结构，不应重复备份
check("migration_idempotent",
      len(list(TMP.glob("legacy.json.bak-models-*"))) == 1)

# 1b. 手改坏 batch_size 不该让启动崩，回默认批次
bad = json.loads(json.dumps(BASE_LEGACY))
bad["embedding"]["batch_size"] = "32条"
check("embedding_batch_guard",
      Config(write("bad_batch.json", bad)).embedding["batch_size"] == 32)

# 2. aux 全量覆盖
data = json.loads(json.dumps(BASE_LEGACY))
data["models"] = {
    "chat": data["llm"],
    "aux": {"enabled": True, "provider": "openai", "base_url": "https://aux.example/v1",
            "api_key": "ak", "model": "aux-m",
            "request": {"max_tokens": 512}, "pricing": {"output_per_mtok": 1}},
    "vision": data["vision"],
    "embedding": data["embedding"],
}
cfg = Config(write("aux_full.json", data))
aux = cfg.aux
check("aux_full", aux and aux["model"] == "aux-m" and aux["api_key"] == "ak", aux)
check("aux_request_merge", aux["request"]["temperature"] == 0.6
      and aux["request"]["max_tokens"] == 512, aux["request"])
check("aux_pricing_merge", aux["pricing"]["input_per_mtok"] == 2
      and aux["pricing"]["output_per_mtok"] == 1, aux["pricing"])

# 3. aux 半配置继承 chat；关闭时回退
data["models"]["aux"] = {"enabled": True, "model": "aux-m2"}
cfg = Config(write("aux_partial.json", data))
check("aux_partial_inherits", cfg.aux["base_url"] == "https://chat.example/v1"
      and cfg.aux["api_key"] == "ck" and cfg.aux["model"] == "aux-m2", cfg.aux)
data["models"]["aux"]["enabled"] = False
cfg = Config(write("aux_off.json", data))
check("aux_disabled", cfg.aux is None)

# 4. 专用写入契约：只收 MODEL_FIELDS，非法值不落盘
cfg = Config(write("apply.json", {"models": {"chat": data["llm"], "aux": {}, "vision": {},
                                             "embedding": {}}}))
check("model_fields_contract", "api_key" in MODEL_FIELDS["chat"]
      and "batch_size" in MODEL_FIELDS["embedding"])
updated = cfg.apply_model_fields("aux", {"enabled": True, "model": "m", "bogus": 1})
check("apply_unknown_rejected", updated == ["enabled", "model"], updated)
updated = cfg.apply_model_fields("chat", {"base_url": "ftp://x"})
check("apply_bad_url_rejected", updated == []
      and cfg.llm["base_url"] == "https://chat.example/v1", updated)
updated = cfg.apply_model_fields("embedding", {"batch_size": 0})
check("apply_bad_batch_rejected", updated == [], updated)

# 5. 示例模板本身就是新结构
example = json.loads((Path(__file__).resolve().parents[2] / "db" / "config.example.json")
                     .read_text(encoding="utf-8"))
check("example_models", "models" in example and set(example["models"]) >=
      {"chat", "aux", "vision", "embedding"}, sorted(example.get("models", {})))
print("ALL PASS")
