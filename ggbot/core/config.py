"""配置加载：读取 config.json，提供 dict 访问与默认兜底。

config.json 实际结构（与文件保持一致）：
- 顶层 appid / appsecret：QQ 机器人凭据
- models：四个模型角色
  - chat：主对话（OpenAI 兼容，含 request / pricing / context / 人设）
  - aux：辅助聊天模型（记忆提炼/合并；留空继承 chat）
  - vision：识图（空字段继承 chat）
  - embedding：向量化（可选；不配置则记忆退回关键词检索）
- behavior / storage / web

旧版顶层 deepseek / llm / vision / embedding 会在加载时一次性迁移进 models。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("ggbot.config")

from ggbot.prompts.vision import DEFAULT_VISION_PROMPT

BASE_DIR = Path(__file__).resolve().parent.parent.parent
EXAMPLE_NAME = "config.example.json"

# 允许热更新的配置路径（其余只读，避免误改关键结构）。
# 这份名单是「config.json 里哪些键可以被外部改写」的契约，跟配置本身同源，
# 不放在面板层是因为 CLI 和测试也要问同一个问题，而面板只是使用者之一。
ALLOWED_SETTINGS = [
    "models.chat.request.temperature",
    "models.chat.request.top_p",
    "models.chat.request.max_tokens",
    "models.chat.request.thinking",
    "models.chat.request.stop",
    "behavior.presence.mode",
    "behavior.presence.start_online",
    "behavior.presence.online_duration_sec",
    "behavior.presence.offline_interval_sec",
    "behavior.presence.wake_on_at_message",
    "behavior.presence.wake_on_c2c",
    "behavior.presence.wake_on_private",
    "behavior.presence.wake_interval_min",
    "behavior.presence.online_window_min",
    "behavior.presence.online_extend_per_turn_min",
    "behavior.presence.online_max_min",
    "behavior.presence.session_turn_gap_min_sec",
    "behavior.presence.session_turn_gap_max_sec",
    "behavior.presence.max_unread_per_turn",
    "behavior.presence.reply_gate_enabled",
    "behavior.presence.stale_min",
    "behavior.presence.renew_on_reply",
    "behavior.presence.renew_per_reply_sec",
    "behavior.presence.renew_max_sec",
    "behavior.presence.proactive_enabled",
    "behavior.presence.proactive_per_minute",
    "behavior.presence.proactive_per_day",
    "behavior.presence.self_names",
    "behavior.presence.wake_on_name",
    "behavior.reply.segment_gap_sec",
    "behavior.reply.max_segments",
    "behavior.reply.debounce_sec",
    "behavior.reply.debounce_max_sec",
    "behavior.backlog.max_scan_messages",
    "behavior.backlog.online_max_messages",
    "models.chat.context.max_history_messages",
    "models.chat.context.history_slide_ratio",
    "models.chat.context.token_budget",
    "models.chat.context.message_format",
    "models.chat.context.archive_overflow_messages",
    "models.chat.context.archive_batch_messages",
    "models.chat.context.archive_enabled",
    "life.enabled",
    "life.role",
    "life.max_writes_per_day",
    "models.vision.enabled",
    "models.vision.thinking",
    "models.vision.prompt",
    "models.vision.max_chars",
    "models.vision.max_tokens",
    "models.vision.timeout_sec",
    "models.chat.pricing.currency",
    "models.chat.pricing.input_per_mtok",
    "models.chat.pricing.cached_input_per_mtok",
    "models.chat.pricing.output_per_mtok",
    "models.chat.pricing.peak_weekdays_only",
    "models.chat.pricing.peak_hours",
    "models.chat.pricing.off_peak_multiplier",
    "web.log_level",
]

# 白名单里仍需重启才生效的项：建连参数在进程启动时固定（面板据此打「需重启」标记）
RESTART_SETTINGS = [
    "models.vision.timeout_sec",
]

# 模型连接字段：不进 ALLOWED_SETTINGS（其中含 api_key），由专用模型接口 + 面板模型卡片处理。
# chat 的连接改动一律需重启；aux/vision/embedding 也一样，只有行为参数是热更新。
MODEL_FIELDS = {
    "chat": ("provider", "base_url", "api_key", "model"),
    "aux": ("enabled", "provider", "base_url", "api_key", "model"),
    "vision": ("provider", "base_url", "api_key", "model"),
    "embedding": ("enabled", "provider", "base_url", "api_key", "model", "batch_size"),
}
MODEL_PROVIDERS = ("", "openai", "openai-compatible")

DEFAULT_AUX = {
    "enabled": True,
    "provider": "openai",
    "base_url": "",
    "api_key": "",
    "model": "",
    "request": {},
    "pricing": {},
}
DEFAULT_VISION = {
    "enabled": True,
    "provider": "openai",
    "base_url": "",
    "api_key": "",
    "model": "",
    "thinking": "",
    "prompt": DEFAULT_VISION_PROMPT,
    "max_chars": 240,
    "max_tokens": 200,
    "timeout_sec": 30,
}
DEFAULT_EMBEDDING = {
    "enabled": True,
    "provider": "",
    "base_url": "",
    "api_key": "",
    "model": "",
    "batch_size": 32,
}

# 密钥字段：任何对外回执（面板、CLI）都要先按这些键名脱敏
SECRET_KEYS = ("api_key", "secret", "appsecret", "token", "auth_code", "password")

# 系统提示词（人设）的字数上限：内置默认约 2.6k 字，留出重写和加设定的余量
SYSTEM_PROMPT_MAX_CHARS = 20000

_INVALID = object()


def _as_number(cast, value):
    if isinstance(value, bool):
        return _INVALID
    try:
        return cast(value)
    except (TypeError, ValueError):
        return _INVALID


def coerce_setting(current, value):
    """按当前配置的类型校验/转换；不合法返回 _INVALID。

    数值一律不接受负值：白名单里全是时长、条数、概率与单价，负数没有对应语义，
    而写进去的代价是运行期才炸（比如负的在线时长）。
    """
    if isinstance(current, bool):
        if isinstance(value, bool):
            out = value
        elif isinstance(value, str) and value.lower() in ("true", "false"):
            out = value.lower() == "true"
        else:
            out = _INVALID
    elif isinstance(current, float):
        out = _as_number(float, value)
    elif isinstance(current, int):
        out = _as_number(int, value)
    elif isinstance(current, list):
        # 列表型键（llm.request.stop / llm.pricing.peak_hours）：只接受字符串列表。
        # 否则一个字符串会被消费方当数组逐字符迭代，静默算出错误结果。
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            out = _INVALID
        else:
            out = list(value)
    elif isinstance(current, str):
        out = str(value)
    else:
        out = value
    if isinstance(out, (int, float)) and not isinstance(out, bool) and out < 0:
        return _INVALID
    return out



def retention_policy(cfg) -> dict:
    """消息保留策略（storage.*）：0 表示关闭，只清理已归档且非待处理的消息。

    做成独立函数而不是 Config 属性：入口与归档器都要用，测试里的轻量 cfg
    也能直接喂进来（没有 storage 段就按全关处理）。
    """
    sc = getattr(cfg, "storage_cfg", None) or {}

    def _n(key: str) -> int:
        try:
            return max(0, int(sc.get(key, 0) or 0))
        except (TypeError, ValueError):
            return 0

    return {"keep_days": _n("message_retention_days"),
            "max_messages": _n("max_messages")}


class Config:
    """config.json 加载器。字段缺失时用默认值兜底，避免启动崩溃。"""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else BASE_DIR / "db" / "config.json"
        self._save_lock = threading.Lock()
        if not self.path.exists():
            example = self.path.with_name(EXAMPLE_NAME)
            if example.exists():
                shutil.copyfile(example, self.path)
                raise RuntimeError(
                    f"已根据模板生成 {self.path}，请填写 appid / appsecret、"
                    "models.chat.api_key / models.chat.base_url / models.chat.model"
                    "（models.embedding 可留空）后重新启动"
                )
            raise RuntimeError(f"缺少配置文件 {self.path}，请从 {EXAMPLE_NAME} 复制后填写")
        with open(self.path, encoding="utf-8") as f:
            self.data = json.load(f)
        if self._migrate():
            self.save()

        # QQ 凭据：config 顶层 appid / appsecret / bot_openid
        self.behavior = self.data.get("behavior", {})
        self.storage_cfg = self.data.get("storage", {})
        self.web_cfg = self.data.get("web", {})

    @property
    def qq(self) -> dict:
        """QQ 凭据现读：bot_openid 是运行中才学到的，快照在 __init__ 里会导致
        学完之后 `_mentioned_self` 仍读旧值，全量消息的 @ 永远认不出来。"""
        return {
            "appid": self.data.get("appid", ""),
            "secret": self.data.get("appsecret", ""),
            "bot_openid": self.data.get("bot_openid", ""),
        }

    def _backup_config(self, suffix: str, *, stamp: bool = False) -> None:
        """迁移前留一份备份；失败不阻断启动。"""
        name = f"{self.path}.bak-{suffix}"
        if stamp:
            name += f"-{datetime.now():%Y%m%d%H%M%S}"
        try:
            shutil.copy2(self.path, name)
        except OSError:
            pass

    def _migrate(self) -> bool:
        """旧版 deepseek/llm/vision/embedding → 统一 models 段；返回是否有改动。"""
        changed = False

        def fill(section: dict, defaults: dict) -> None:
            nonlocal changed
            for key, value in defaults.items():
                if key not in section:
                    section[key] = value
                    changed = True

        models = self.data.get("models")
        if not isinstance(models, dict):
            models = {}
            changed = True

        legacy_keys = [k for k in ("deepseek", "llm", "vision", "embedding") if k in self.data]
        if legacy_keys:
            self._backup_config("models", stamp=True)
            changed = True
        legacy_deepseek = self.data.pop("deepseek", None)
        legacy_llm = self.data.pop("llm", None)
        legacy_vision = self.data.pop("vision", None)
        legacy_embedding = self.data.pop("embedding", None)

        chat = models.setdefault("chat", {})
        if not isinstance(chat, dict):
            chat = models["chat"] = {}
            changed = True
        for source in (legacy_deepseek, legacy_llm):
            if isinstance(source, dict):
                for key, value in source.items():
                    if key not in chat:
                        chat[key] = value
                        changed = True
        # 连接键也给默认值：旧 llm 段一定带 base_url/api_key/model，但 provider 是新键；
        # 补齐后迁移结果与 config.example.json 的 models.chat 形状一致，面板模型卡片不会空着。
        fill(chat, {"provider": "openai", "base_url": "", "api_key": "", "model": "",
                    "system_prompt": "", "request": {}, "pricing": {}, "context": {}})
        context = chat.setdefault("context", {})
        if not isinstance(context, dict):
            context = chat["context"] = {}
            changed = True
        for key, default in (("message_format", "pipe"),
                             ("history_slide_ratio", 0.5),
                             ("archive_overflow_messages", 512)):
            if key not in context:
                context[key] = default
                changed = True

        vision = models.setdefault("vision", {})
        if not isinstance(vision, dict):
            vision = models["vision"] = {}
            changed = True
        if isinstance(legacy_vision, dict):
            for key, value in legacy_vision.items():
                if key not in vision:
                    vision[key] = value
                    changed = True
        fill(vision, DEFAULT_VISION)

        embedding = models.setdefault("embedding", {})
        if not isinstance(embedding, dict):
            embedding = models["embedding"] = {}
            changed = True
        if isinstance(legacy_embedding, dict):
            for key, value in legacy_embedding.items():
                if key not in embedding:
                    embedding[key] = value
                    changed = True
        fill(embedding, DEFAULT_EMBEDDING)

        aux = models.setdefault("aux", {})
        if not isinstance(aux, dict):
            aux = models["aux"] = {}
            changed = True
        fill(aux, DEFAULT_AUX)

        self.data["models"] = models
        prompt = str(chat.get("system_prompt") or "")
        if prompt and "【你是谁】" in prompt and "【行动】" in prompt:
            # 26.12.3 起人设改成整段口语设定：旧版内置人设曾被面板原样存进配置，
            # 这里清空让新内置默认接管；先留一份备份，线上重启即生效。
            self._backup_config("system-prompt")
            chat["system_prompt"] = ""
            changed = True

        if "memory" not in self.data:
            self.data["memory"] = {
                "max_memories": 1024,
                "forget_after_days": 30,
                "sweep_every_writes": 50,
                "reconcile": True,
            }
            changed = True
        if "life" not in self.data:
            self.data["life"] = {
                "enabled": True,
                "role": "neutral",
                # 0 = 不限：一天写几条日记是它自己的事，不该按天卡次数
                "max_writes_per_day": 0,
            }
            changed = True
        # 消息保留策略默认全关：存量配置只补键不改变行为，用户显式改大才清理
        storage = self.data.setdefault("storage", {})
        for key in ("message_retention_days", "max_messages"):
            if key not in storage:
                storage[key] = 0
                changed = True
        # 主动发送闸门三键：outbox 一直在读（带默认值），但旧配置与模板里曾缺项，
        # 面板也改不了；补齐让模板成为唯一真相，存量配置下次启动自动带上
        presence = self.data.setdefault("behavior", {}).setdefault("presence", {})
        for key, default in (("proactive_enabled", True),
                             ("proactive_per_minute", 20),
                             ("proactive_per_day", 0),
                             ("self_names", "童心然"),
                             ("wake_on_name", True),
                             ("mode", "window"),
                             ("wake_on_private", True),
                             ("wake_interval_min", 60),
                             ("online_window_min", 1),
                             ("online_extend_per_turn_min", 1),
                             ("online_max_min", 60),
                             ("session_turn_gap_min_sec", 5),
                             ("session_turn_gap_max_sec", 10),
                             ("max_unread_per_turn", 30),
                             ("reply_gate_enabled", True),
                             ("stale_min", 120)):
            if key not in presence:
                presence[key] = default
                changed = True
        return changed

    @property
    def llm(self) -> dict:
        """主聊天模型配置：兼容旧代码一直使用的 cfg.llm 读法。"""
        return (self.data.get("models") or {}).get("chat") or {}

    @property
    def models(self) -> dict:
        """四个模型角色的原始配置（未做继承解析）。"""
        return self.data.get("models") or {}

    @property
    def model(self) -> str:
        return self.llm.get("model", "")

    @property
    def request(self) -> dict:
        """对话请求参数（temperature/top_p/max_tokens/stop/stream 等，按服务商支持取舍）。"""
        return self.llm.get("request", {})

    @property
    def embedding(self) -> dict:
        """向量化配置（仅读 config.json，项目靠配置文件驱动，无环境变量覆盖）。

        api_key / base_url / model 任一缺失或 enabled=false 时视为未启用，
        记忆改用关键词检索，不影响启动。
        """
        emb = (self.data.get("models") or {}).get("embedding") or {}
        base_url = str(emb.get("base_url", "") or "").strip()
        model = str(emb.get("model", "") or "").strip()
        api_key = str(emb.get("api_key", "") or "").strip()
        try:
            batch_size = max(1, int(emb.get("batch_size", 32)))
        except (TypeError, ValueError):
            # 手改配置写成 "32条" / null 不该让启动直接崩，回默认批次
            batch_size = 32
        return {
            "provider": str(emb.get("provider", "") or "").strip(),
            "base_url": base_url,
            "model": model,
            "api_key": api_key,
            "batch_size": batch_size,
            "enabled": bool(emb.get("enabled", True)) and bool(base_url and model and api_key),
        }

    @property
    def aux(self) -> dict | None:
        """辅助聊天模型：记忆提炼/合并等后台任务使用。

        返回解析后的完整连接配置；以下情况返回 None（调用方回退主模型）：
        - enabled=false；
        - 整个 aux 段没有任何显式内容（连接、request、pricing 都空）；
        - 继承主模型后仍缺 base_url / api_key / model。
        """
        a = (self.data.get("models") or {}).get("aux") or {}
        if not isinstance(a, dict) or a.get("enabled") is False:
            return None
        chat = self.llm or {}
        explicit = any(str(a.get(k) or "").strip()
                       for k in ("base_url", "api_key", "model"))
        explicit = explicit or bool(a.get("request")) or bool(a.get("pricing"))
        if not explicit:
            return None

        merged = {
            "provider": str(a.get("provider") or chat.get("provider") or "openai").strip(),
            "base_url": str(a.get("base_url") or chat.get("base_url") or "").strip(),
            "api_key": str(a.get("api_key") or chat.get("api_key") or "").strip(),
            "model": str(a.get("model") or chat.get("model") or "").strip(),
        }
        if not all(merged[k] for k in ("base_url", "api_key", "model")):
            logger.warning("辅助模型继承主模型后仍不完整，回退主模型")
            return None
        for key in ("request", "pricing"):
            base = chat.get(key) if isinstance(chat.get(key), dict) else {}
            extra = a.get(key) if isinstance(a.get(key), dict) else {}
            merged[key] = {**base, **extra}
        return merged

    @property
    def memory(self) -> dict:
        """记忆层参数：遗忘（整库上限/淡出）与取代（写入判定）。缺省即用代码里的默认值，
        读取处每次现读，所以面板/配置文件改了不用重启。

        容量只有一条整库上限：原来还有一条「每份档案上限」，两把尺子同时淘汰，
        既难解释也会把某个人的档案整组削掉，已去掉（旧配置里的 max_per_subject 直接忽略）。"""
        m = self.data.get("memory", {}) or {}
        return {
            "max_memories": max(50, int(m.get("max_memories", 1024))),
            "forget_after_days": max(7, int(m.get("forget_after_days", 30))),
            "sweep_every_writes": max(10, int(m.get("sweep_every_writes", 50))),
            "reconcile": bool(m.get("reconcile", True)),
        }

    @property
    def vision(self) -> dict:
        """识图配置：base_url / api_key / model 留空时沿用 llm 段（同一厂商直接可用）。

        thinking 不参与沿用：与对话同厂商且未显式配置时固定 disabled。
        """
        v = (self.data.get("models") or {}).get("vision") or {}
        llm = self.llm or {}

        def pick(key: str) -> str:
            return str(v.get(key) or llm.get(key) or "").strip()

        def integer(key: str, default: int) -> int:
            try:
                value = int(v.get(key, default))
            except (TypeError, ValueError):
                return default
            return value if value > 0 else default

        base_url, api_key, model = pick("base_url"), pick("api_key"), pick("model")
        thinking = str(v.get("thinking") or "").strip()
        same_endpoint = base_url.rstrip("/") == str(llm.get("base_url") or "").rstrip("/")
        if not thinking and same_endpoint:
            # 识图只要一句话，思考是纯亏：flash 这类推理模型会把 max_tokens 全花在思考上、
            # 正文返空（线上实测）。所以同厂商时固定禁用，不跟随对话的 thinking——
            # 对话开思考是对话的事，不该顺手把识图弄坏。显式写了 enabled 仍照办。
            thinking = "disabled"
        return {
            "enabled": bool(v.get("enabled", True)) and bool(base_url and api_key and model),
            "base_url": base_url,
            "api_key": api_key,
            "model": model,
            "thinking": thinking,
            "provider": str(v.get("provider") or llm.get("provider") or "openai").strip(),
            "prompt": str(v.get("prompt") or DEFAULT_VISION_PROMPT),
            "max_chars": integer("max_chars", 240),
            "max_tokens": integer("max_tokens", 200),
            "timeout_sec": integer("timeout_sec", 30),
        }

    @property
    def context(self) -> dict:
        """上下文预算与历史格式。"""
        return self.llm.get("context", {})

    @property
    def life(self) -> dict:
        """预写日记配置；缺省关闭（老配置/测试不会突然多出一段上下文）。"""
        return self.data.get("life", {})

    @property
    def presence(self) -> dict:
        return self.behavior.get("presence", {})

    @property
    def reply(self) -> dict:
        return self.behavior.get("reply", {})

    @property
    def backlog(self) -> dict:
        return self.behavior.get("backlog", {})

    @property
    def temp_dir(self) -> Path:
        d = self.storage_cfg.get("temp_dir", "temp")
        p = Path(d)
        if not p.is_absolute():
            p = BASE_DIR / p
        p.mkdir(parents=True, exist_ok=True)
        return p

    def media_dir(self, kind: str) -> Path:
        """媒体子目录（收到的表情包/语音/其他附件分目录存放，不平铺）。

        kind 取值：emoji / voice / video / other。目录名可由
        storage.media_dirs.<kind> 覆盖，缺省与 kind 同名。
        """
        m = self.storage_cfg.get("media_dirs", {}) or {}
        sub = m.get(kind, kind) or kind
        d = self.temp_dir / sub
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def db_path(self) -> Path:
        d = self.storage_cfg.get("db_path", "db/ggbot.db")
        p = Path(d)
        if not p.is_absolute():
            p = BASE_DIR / p
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def tool_dir(self) -> Path:
        """Tool 自包含目录（项目根 tool/）：代码、config.json 与持久化数据同目录。"""
        d = BASE_DIR / "tool"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def logs_dir(self) -> Path:
        """日志目录：随 storage.temp_dir 走（temp/logs），目录自动创建。"""
        d = self.temp_dir / "logs"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def log_file(self) -> Path:
        return self.logs_dir / "ggbot.log"

    def get_by_path(self, dotted: str):
        """按 'a.b.c' 读取嵌套配置。"""
        node = self.data
        for part in dotted.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                return None
        return node

    def set_by_path(self, dotted: str, value) -> bool:
        """按 'a.b.c' 更新已有配置项。

        改的是 self.data 里的 dict 本身，运行对象每次现读，保存即生效；
        路径中任一层不存在则返回 False（不新建键，避免误改结构）。
        """
        parts = dotted.split(".")
        node = self.data
        for part in parts[:-1]:
            if not isinstance(node, dict) or part not in node:
                return False
            node = node[part]
        if not isinstance(node, dict) or parts[-1] not in node:
            return False
        node[parts[-1]] = value
        return True

    def apply_setting(self, dotted: str, value) -> bool:
        """外部改写单个配置项的唯一入口：白名单 → 类型 → 落库，三道都过才算接受。

        名单校验放在这里而不是调用方，是因为「哪些键能改」属于配置的契约，
        少问一次就等于多开一个口子。llm.system_prompt 刻意不走来路：人设只有一条
        独立的写入路径（见面板的人设页），不进批量保存。
        """
        if dotted not in ALLOWED_SETTINGS:
            return False
        coerced = coerce_setting(self.get_by_path(dotted), value)
        if coerced is _INVALID:
            return False
        return self.set_by_path(dotted, coerced)

    def apply_model_fields(self, role: str, fields: dict) -> list[str]:
        """模型卡片的专用写入入口（api_key 刻意不走 ALLOWED_SETTINGS）。

        只接受 MODEL_FIELDS 里声明的字段；类型/URL/长度不合法的字段静默跳过，
        返回实际写入的字段名（调用方据此记日志，绝不记录字段值）。
        """
        allowed = MODEL_FIELDS.get(role)
        if not allowed or not isinstance(fields, dict):
            return []
        models = self.data.setdefault("models", {})
        section = models.setdefault(role, {})
        if not isinstance(section, dict):
            section = models[role] = {}
        updated: list[str] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "enabled":
                if not isinstance(value, bool):
                    continue
                section[key] = value
            elif key == "batch_size":
                try:
                    n = int(value)
                except (TypeError, ValueError):
                    continue
                if not 1 <= n <= 1024:
                    continue
                section[key] = n
            elif key in ("provider", "base_url", "api_key", "model"):
                text = str(value).strip()
                if key == "provider" and text.lower() not in MODEL_PROVIDERS:
                    continue
                if key == "base_url" and text and not text.startswith(("http://", "https://")):
                    continue
                if key == "model" and len(text) > 200:
                    continue
                if key == "api_key" and len(text) > 512:
                    continue
                section[key] = text
            updated.append(key)
        return updated

    def save(self) -> None:
        """写回 config.json（保留缩进与中文）。

        先写同目录临时文件再 os.replace：直接截断重写时，进程在写一半被杀
        （发版重启、断电）就只剩半份 JSON，下次启动直接起不来。
        """
        with self._save_lock:
            payload = json.dumps(self.data, ensure_ascii=False, indent=2) + "\n"
            tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{id(self)}.tmp")
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(payload)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.path)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
