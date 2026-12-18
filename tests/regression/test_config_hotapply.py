"""回归：面板改配置免重启——白名单路径写进 cfg 后，运行对象现读到新值。

覆盖 POST /api/config 的实际写入路径（Config.set_by_path + save），
再断言 PresenceManager / VisionClient 这些常驻对象立刻反映出来。
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.config import (
    ALLOWED_SETTINGS,
    RESTART_SETTINGS,
    Config,
)
from ggbot.core.outbox import Outbox
from ggbot.core.presence import PresenceManager
from ggbot.llm.vision import VisionClient
from ggbot.core.config import ALLOWED_SETTINGS, RESTART_SETTINGS

CFG_PATH = Path(__file__).resolve().parent / "_hotapply_config.json"

BASE = {
    "appid": "app-id", "appsecret": "app-secret",
    "models": {
        "chat": {
            "base_url": "https://example.invalid/v1", "api_key": "key", "model": "chat-model",
            "request": {"temperature": 0.6},
            "context": {"max_history_messages": 128, "token_budget": 2000,
                        "archive_batch_messages": 32, "archive_overflow_messages": 200,
                        "archive_enabled": True},
            "pricing": {"currency": "¥", "input_per_mtok": 2.0, "output_per_mtok": 8.0},
        },
        "aux": {}, "embedding": {},
        "vision": {
            "enabled": False, "base_url": "", "api_key": "", "model": "", "thinking": "",
            "prompt": "旧提示词", "max_chars": 240, "max_tokens": 200, "timeout_sec": 30,
        },
    },
    "behavior": {
        "presence": {"online_duration_sec": 300, "wake_on_at_message": True},
        "reply": {"debounce_sec": 5, "debounce_max_sec": 10, "segment_gap_sec": 2},
        "backlog": {"max_scan_messages": 256, "online_max_messages": 16},
    },
    "storage": {"temp_dir": "temp/_hotapply", "db_path": "db/_hotapply.db"},
    "web": {"host": "127.0.0.1", "port": 11028, "token": "t", "log_level": "INFO"},
}


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


def fresh_cfg() -> Config:
    CFG_PATH.write_text(json.dumps(BASE, ensure_ascii=False), encoding="utf-8")
    return Config(CFG_PATH)


def panel_set(cfg: Config, path: str, value):
    """Web 面板那一步：写内存里的 dict（save 由接口统一做）。"""
    check(f"set {path}", cfg.set_by_path(path, value) is True)


def new_pm(cfg: Config, memory=object()) -> PresenceManager:
    """常驻的状态机：只构造一次，之后全靠现读。

    这份测试只看四段模块的配置出口，数据层一条都不碰，所以存储和执行器给空壳即可，
    但 Outbox 是 PresenceManager 装配时就要接上的真对象。
    """
    return PresenceManager(cfg, None, None, SimpleNamespace(outbox=Outbox(cfg, None)), None,
                           memory=memory)


# 1. 作息 / 回复节奏 / 积压 / 上下文：同一实例立刻反映
cfg = fresh_cfg()
pm = new_pm(cfg)
check("presence_defaults",
      pm.context.history_limit == 128 and pm.context.budget_tokens == 2000
      and pm.archiver.batch == 32 and pm.archiver.overflow == 96
      and pm.archiver.enabled is True
      and pm.inbound.backlog_limit == 256 and pm.inbound.online_limit == 16,
      (pm.context.history_limit, pm.context.budget_tokens, pm.archiver.batch,
       pm.archiver.overflow, pm.archiver.enabled,
       pm.inbound.backlog_limit, pm.inbound.online_limit))

panel_set(cfg, "models.chat.context.max_history_messages", 512)
panel_set(cfg, "models.chat.context.token_budget", 4096)
panel_set(cfg, "models.chat.context.archive_overflow_messages", 5000)  # 现读夹到 4096，再夹到窗口减一批
panel_set(cfg, "models.chat.context.archive_batch_messages", 999)   # 现读仍夹到上限 256
panel_set(cfg, "behavior.backlog.max_scan_messages", 32)
panel_set(cfg, "behavior.backlog.online_max_messages", 8)
panel_set(cfg, "behavior.presence.online_duration_sec", 60)
panel_set(cfg, "behavior.reply.debounce_max_sec", 20)
check("presence_live_reads",
      pm.context.history_limit == 512 and pm.context.budget_tokens == 4096
      and pm.archiver.batch == 256 and pm.archiver.overflow == 256
      and pm.inbound.backlog_limit == 32 and pm.inbound.online_limit == 8
      and pm.inbound.p["online_duration_sec"] == 60
      and pm.inbound.r["debounce_max_sec"] == 20,
      (pm.context.history_limit, pm.context.budget_tokens, pm.archiver.batch,
       pm.archiver.overflow, pm.inbound.backlog_limit, pm.inbound.online_limit))

panel_set(cfg, "models.chat.context.archive_enabled", False)
check("archive_switch_off", pm.archiver.enabled is False)
panel_set(cfg, "models.chat.context.archive_enabled", True)
check("archive_switch_on", pm.archiver.enabled is True)

# 没接记忆时归档永远关（与配置无关），接了才看配置
no_memory = new_pm(cfg, memory=None)
check("archive_needs_memory", no_memory.archiver.enabled is False)

# 2. 落盘后重开：值确实写进了 config.json，不是只在内存里
cfg.save()
reopened = Config(CFG_PATH)
check("saved_to_disk",
      reopened.context["max_history_messages"] == 512
      and reopened.context["archive_overflow_messages"] == 5000  # 落盘存原值，钳位只在读取时生效
      and reopened.backlog["online_max_messages"] == 8
      and reopened.presence["online_duration_sec"] == 60, reopened.context)

# 3. 识图：除建连参数外全部现读
cfg2 = fresh_cfg()
v = VisionClient(cfg2, client=object())
check("vision_starts_disabled", v.enabled is False and v.prompt == "旧提示词")
panel_set(cfg2, "models.vision.enabled", True)
panel_set(cfg2, "models.vision.prompt", "新提示词")
panel_set(cfg2, "models.vision.max_chars", 80)
panel_set(cfg2, "models.vision.max_tokens", 90)
panel_set(cfg2, "models.vision.model", "vision-model")
panel_set(cfg2, "models.chat.pricing.input_per_mtok", 1.5)
check("vision_live_reads",
      v.enabled is True and v.prompt == "新提示词" and v.max_chars == 80
      and v.max_tokens == 90 and v.model == "vision-model"
      and v.pricing["input_per_mtok"] == 1.5,
      (v.enabled, v.prompt, v.max_chars, v.max_tokens, v.model))
panel_set(cfg2, "models.vision.enabled", False)
check("vision_switch_off", v.enabled is False)

# 启动时关着、面板打开：按当前配置补建连接（不建真实请求）
cfg3 = fresh_cfg()
v3 = VisionClient(cfg3)
check("vision_no_client_at_start", v3.client is None and v3.enabled is False)
panel_set(cfg3, "models.vision.enabled", True)
check("vision_lazy_connect", v3.enabled is True and v3.client is not None
      and str(v3.client.base_url).startswith("https://example.invalid"))

# 4. 面板写不进去的键要计入 rejected（不再静默丢弃）
check("reject_missing_key", cfg3.set_by_path("models.chat.context.not_a_key", 1) is False)
check("reject_missing_section", cfg3.set_by_path("nope.value", 1) is False)
check("reject_non_dict_parent", cfg3.set_by_path("models.chat.model.nope", 1) is False)

# 5. 「需重启」标记的键必须在白名单里（面板才会挂上徽标）
check("restart_subset_of_allowed", set(RESTART_SETTINGS) <= set(ALLOWED_SETTINGS),
      set(RESTART_SETTINGS) - set(ALLOWED_SETTINGS))

# 6. 真实接口回执：白名单外的、类型不符的、键不存在的都算 rejected，不再静默丢弃
from fastapi.testclient import TestClient  # noqa: E402
from ggbot.web.server import create_app  # noqa: E402

cfg4 = fresh_cfg()
client = TestClient(create_app(cfg4, None, None, None))
hdr = {"X-Token": "t"}
body = [
    {"path": "models.chat.context.max_history_messages", "value": 48},
    {"path": "models.vision.max_chars", "value": 120},
    {"path": "models.chat.api_key", "value": "sk-steal"},
    {"path": "models.chat.context.not_a_key", "value": 1},
    {"path": "behavior.reply.debounce_sec", "value": "很快"},
]
r = client.post("/api/config", headers=hdr, json=body).json()
check("api_updated", sorted(r["updated"]) == ["models.chat.context.max_history_messages",
                                             "models.vision.max_chars"], r["updated"])
check("api_rejected", sorted(r["rejected"]) == ["behavior.reply.debounce_sec",
                                                 "models.chat.api_key",
                                                 "models.chat.context.not_a_key"], r["rejected"])
check("api_hot_applied", cfg4.get_by_path("models.chat.context.max_history_messages") == 48
      and new_pm(cfg4).context.history_limit == 48)
check("api_restart_list", client.get("/api/page/settings", headers=hdr).json()["settings"]["restart"]
      == RESTART_SETTINGS)
check("context_keys", set(ALLOWED_SETTINGS) >= {"models.chat.context.token_budget",
                                                "models.chat.context.archive_overflow_messages"}
      and "models.chat.context.summary_threshold_tokens" not in ALLOWED_SETTINGS,
      "摘要阈值随会话摘要机制一起去掉，面板改口只认新键")

CFG_PATH.unlink(missing_ok=True)
print("ALL PASS")
