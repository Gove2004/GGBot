"""配置加载：读取 config.json，提供 dict 访问与默认兜底。

config.json 实际结构（与文件保持一致）：
- 顶层 appid / appsecret：QQ 机器人凭据
- llm：OpenAI 兼容的对话服务（base_url / api_key / model / request / context）
- embedding：OpenAI 兼容的向量服务（可选；不配置则记忆退回关键词检索）
- behavior / storage / web

LLM 与 embedding 都不绑定厂商：只要兼容 OpenAI 接口，换 base_url / model / api_key 即可。
旧版的 deepseek 段会在加载时自动迁移为 llm。
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
EXAMPLE_NAME = "config.example.json"

# 允许热更新的配置路径（其余只读，避免误改关键结构）。
# 这份名单是「config.json 里哪些键可以被外部改写」的契约，跟配置本身同源，
# 不放在面板层是因为 CLI 和测试也要问同一个问题，而面板只是使用者之一。
ALLOWED_SETTINGS = [
    "llm.request.temperature",
    "llm.request.top_p",
    "llm.request.max_tokens",
    "llm.request.thinking",
    "llm.request.stop",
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
    "behavior.reply.debounce_sec",
    "behavior.reply.debounce_max_sec",
    "behavior.backlog.max_scan_messages",
    "behavior.backlog.online_max_messages",
    "llm.context.max_history_messages",
    "llm.context.history_slide_ratio",
    "llm.context.token_budget",
    "llm.context.message_format",
    "llm.context.archive_overflow_messages",
    "llm.context.archive_batch_messages",
    "llm.context.archive_enabled",
    "life.enabled",
    "life.role",
    "life.max_writes_per_day",
    "vision.enabled",
    "vision.model",
    "vision.thinking",
    "vision.prompt",
    "vision.max_chars",
    "vision.max_tokens",
    "vision.timeout_sec",
    "llm.pricing.currency",
    "llm.pricing.input_per_mtok",
    "llm.pricing.cached_input_per_mtok",
    "llm.pricing.output_per_mtok",
    "llm.pricing.peak_weekdays_only",
    "llm.pricing.peak_hours",
    "llm.pricing.off_peak_multiplier",
    "web.log_level",
]

# 白名单里仍需重启才生效的项：建连参数在进程启动时固定（面板据此打「需重启」标记）
RESTART_SETTINGS = [
    "vision.timeout_sec",
]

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
                    "llm.api_key / llm.base_url / llm.model（embedding 可留空）后重新启动"
                )
            raise RuntimeError(f"缺少配置文件 {self.path}，请从 {EXAMPLE_NAME} 复制后填写")
        with open(self.path, encoding="utf-8") as f:
            self.data = json.load(f)
        if self._migrate():
            self.save()

        # QQ 凭据：config 顶层 appid / appsecret / bot_openid
        self.llm = self.data.get("llm", {})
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

    def _migrate(self) -> bool:
        """旧版 deepseek 段 → 通用 llm 段；补齐 vision 段与 llm.system_prompt；返回是否有改动。"""
        changed = False
        legacy = self.data.pop("deepseek", None)
        if legacy is not None:
            llm = self.data.setdefault("llm", {})
            for key, value in legacy.items():
                llm.setdefault(key, value)
            changed = True
        if "system_prompt" not in self.data.setdefault("llm", {}):
            # 空串 = 用 presence 里的内置默认；面板「人设」页写这个键
            self.data["llm"]["system_prompt"] = ""
            changed = True
        prompt = str(self.data["llm"].get("system_prompt") or "")
        if prompt and "【你是谁】" in prompt and "【行动】" in prompt:
            # 26.12.3 起人设改成整段口语设定：旧版内置人设曾被面板原样存进配置，
            # 这里清空让新内置默认接管；先留一份备份，线上重启即生效。
            try:
                shutil.copy2(self.path, f"{self.path}.bak-system-prompt")
            except OSError:
                pass  # 备份失败不阻断启动，配置仍按新默认走
            self.data["llm"]["system_prompt"] = ""
            changed = True
        if "vision" not in self.data:
            self.data["vision"] = {
                "enabled": True,
                "base_url": "",
                "api_key": "",
                "model": "",
                "thinking": "",
                "prompt": "简单描述一下图片内容：主体、场景和画面里的关键文字，一两句话，不要客套。",
                "max_chars": 240,
                "max_tokens": 200,
                "timeout_sec": 30,
            }
            changed = True
        else:
            vision = self.data.get("vision")
            if isinstance(vision, dict) and "thinking" not in vision:
                vision["thinking"] = ""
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
                "max_writes_per_day": 6,
            }
            changed = True
        context = self.data.setdefault("llm", {}).setdefault("context", {})
        for key, default in (("message_format", "pipe"),
                             ("history_slide_ratio", 0.5),
                             ("archive_overflow_messages", 512)):
            if key not in context:
                context[key] = default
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
                             ("proactive_per_minute", 6),
                             ("proactive_per_day", 1000),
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
                             ("max_unread_per_turn", 8),
                             ("reply_gate_enabled", True),
                             ("stale_min", 120)):
            if key not in presence:
                presence[key] = default
                changed = True
        return changed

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
        emb = self.data.get("embedding", {}) or {}
        base_url = str(emb.get("base_url", "") or "").strip()
        model = str(emb.get("model", "") or "").strip()
        api_key = str(emb.get("api_key", "") or "").strip()
        return {
            "provider": str(emb.get("provider", "") or "").strip(),
            "base_url": base_url,
            "model": model,
            "api_key": api_key,
            "batch_size": max(1, int(emb.get("batch_size", 32))),
            "enabled": bool(emb.get("enabled", True)) and bool(base_url and model and api_key),
        }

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
        v = self.data.get("vision", {}) or {}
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
            "prompt": str(v.get("prompt") or "简单描述一下图片内容：主体、场景和画面里的关键文字，一两句话，不要客套。"),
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
