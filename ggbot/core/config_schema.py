"""配置契约：可热更新白名单、模型字段、默认值、类型校验与模板补全。

这里只有纯数据与纯函数，不读写文件；Config 负责加载/保存，面板与 CLI 查同一份契约。
"""

from __future__ import annotations

from ggbot.prompts.vision import DEFAULT_VISION_PROMPT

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
    "models.chat.context.archive_overflow_messages",
    "models.chat.context.archive_batch_messages",
    "models.chat.context.archive_enabled",
    "life.enabled",
    "life.role",
    "models.vision.enabled",
    "models.vision.thinking",
    "models.vision.prompt",
    "models.vision.max_chars",
    "models.vision.max_tokens",
    "models.vision.timeout_sec",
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

    数值一律不接受负值：白名单里全是时长、条数、概率与比例，负数没有对应语义，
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
        # 列表型键（models.chat.request.stop）：只接受字符串列表。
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


def fill_defaults(data: dict) -> bool:
    """按当前模板补齐缺失键；不转换旧版字段（旧版升级由一次性迁移脚本完成）。"""
    changed = False

    def fill(section: dict, defaults: dict) -> None:
        nonlocal changed
        for key, value in defaults.items():
            if key not in section:
                section[key] = value
                changed = True

    models = data.get("models")
    if not isinstance(models, dict):
        models = data["models"] = {}
        changed = True

    chat = models.setdefault("chat", {})
    if not isinstance(chat, dict):
        chat = models["chat"] = {}
        changed = True
    fill(chat, {"provider": "openai", "base_url": "", "api_key": "", "model": "",
                "system_prompt": "", "request": {}, "context": {}})
    context = chat.setdefault("context", {})
    if not isinstance(context, dict):
        context = chat["context"] = {}
        changed = True
    for key, default in (("history_slide_ratio", 0.5),
                         ("archive_overflow_messages", 512)):
        if key not in context:
            context[key] = default
            changed = True

    vision = models.setdefault("vision", {})
    if not isinstance(vision, dict):
        vision = models["vision"] = {}
        changed = True
    fill(vision, DEFAULT_VISION)

    embedding = models.setdefault("embedding", {})
    if not isinstance(embedding, dict):
        embedding = models["embedding"] = {}
        changed = True
    fill(embedding, DEFAULT_EMBEDDING)

    aux = models.setdefault("aux", {})
    if not isinstance(aux, dict):
        aux = models["aux"] = {}
        changed = True
    fill(aux, DEFAULT_AUX)

    data["models"] = models

    mem = data.get("memory")
    if not isinstance(mem, dict):
        data["memory"] = {"reconcile": True}
        changed = True
    elif "reconcile" not in mem:
        mem["reconcile"] = True
        changed = True
    if "life" not in data:
        data["life"] = {
            "enabled": True,
            "role": "neutral",
        }
        changed = True
    # 消息保留策略默认全关：存量配置只补键不改变行为，用户显式改大才清理
    storage = data.setdefault("storage", {})
    for key in ("message_retention_days", "max_messages"):
        if key not in storage:
            storage[key] = 0
            changed = True
    # 主动发送闸门三键：outbox 一直在读（带默认值），但旧配置与模板里曾缺项，
    # 面板也改不了；补齐让模板成为唯一真相，存量配置下次启动自动带上
    presence = data.setdefault("behavior", {}).setdefault("presence", {})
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