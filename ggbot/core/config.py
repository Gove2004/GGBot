"""配置加载：读取 config.json，提供 dict 访问与默认兜底。

config.json 实际结构（与文件保持一致）：
- 顶层 appid / appsecret：QQ 机器人凭据
- models：四个模型角色
  - chat：主对话（OpenAI 兼容，含 request / context / 人设）
  - aux：辅助聊天模型（记忆提炼/合并；留空继承 chat）
  - vision：识图（空字段继承 chat）
  - embedding：向量化（可选；不配置则记忆退回关键词检索）
- behavior / storage / web

配置字段以当前模板为准；缺键在启动时补齐默认值，不保留旧版结构的运行期兼容。
契约与纯函数在 config_schema.py，派生参数解析在 config_resolve.py，本文件只负责加载/保存与访问。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from pathlib import Path

from ggbot.core.config_resolve import (
    resolve_aux, resolve_embedding, resolve_memory, resolve_vision,
)
# 再导出：调用方与测试仍从 ggbot.core.config 取这些名字
from ggbot.core.config_schema import (  # noqa: F401
    ALLOWED_SETTINGS, DEFAULT_AUX, DEFAULT_EMBEDDING, DEFAULT_VISION,
    MODEL_FIELDS, MODEL_PROVIDERS, RESTART_SETTINGS, SECRET_KEYS,
    SYSTEM_PROMPT_MAX_CHARS, _INVALID, _as_number, coerce_setting,
    fill_defaults, retention_policy,
)

from ggbot.paths import BASE_DIR

logger = logging.getLogger("ggbot.config")
EXAMPLE_NAME = "config.example.json"


class Config:
    """config.json 加载器。字段缺失时用默认值兜底，避免启动崩溃。"""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else BASE_DIR / "db" / "config.json"
        self._save_lock = threading.Lock()
        if not self.path.exists():
            example = self.path.with_name(EXAMPLE_NAME)
            if not example.exists():
                raise RuntimeError(f"缺少配置文件 {self.path}，请从 {EXAMPLE_NAME} 复制后填写")
            # 首次安装不拦启动：先按模板落一份配置，面板起来后可在设置页扫码绑定 QQ、
            # 填模型接入；main 发现凭据仍是占位符时只等 Web 面板，不会去连网关
            shutil.copyfile(example, self.path)
            logger.warning("已根据模板生成 %s，请启动后在面板完成 QQ 扫码绑定与模型配置", self.path)
        with open(self.path, encoding="utf-8") as f:
            self.data = json.load(f)
        if self._ensure_defaults():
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

    def _ensure_defaults(self) -> bool:
        return fill_defaults(self.data)

    # ---------- 模型与行为派生 ----------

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
        return resolve_embedding(self.data)

    @property
    def aux(self) -> dict | None:
        return resolve_aux(self.data)

    @property
    def memory(self) -> dict:
        return resolve_memory(self.data)

    @property
    def vision(self) -> dict:
        return resolve_vision(self.data)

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

    # ---------- 路径 ----------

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

    # ---------- 读写入口 ----------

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

    def apply_qq_credentials(self, appid: str, secret: str) -> bool:
        """扫码绑定的专用写入入口：只写 appid / appsecret 并清空 bot_openid。

        凭据不走 ALLOWED_SETTINGS 批量保存；返回是否切换到了另一个机器人
        （旧 bot_openid 已失效，调用方据此记日志/提示）。
        """
        appid = str(appid or "").strip()
        secret = str(secret or "").strip()
        if not appid or len(appid) > 64 or not (appid.isascii() and appid.isalnum()):
            raise ValueError("AppID 格式不合法")
        if (not secret or len(secret) > 512 or any(c.isspace() or ord(c) < 32 for c in secret)):
            raise ValueError("AppSecret 格式不合法")
        old = str(self.data.get("appid") or "").strip()
        switched = bool(old and old != appid)
        self.data["appid"] = appid
        self.data["appsecret"] = secret
        self.data["bot_openid"] = ""
        self.save()
        return switched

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