"""面板的安全层与把手：令牌/Cookie 鉴权、按 IP 的限流、跨站拦截、密钥脱敏。

路由不再自己写鉴权：受保护的 router 统一挂 `Depends(authenticated)`，加一条路由就自动带上门禁，
不存在「新接口忘了 _auth」这种漏法。
登录那三条是本模块自己的 router，它们必须在门禁之外（拿到 Cookie 之前不可能通过鉴权）。

Panel 还是面板伸进运行中对象的唯一一只把手：工具注册表、表情库、日程、权限模块都从这里取，
路由不 direct reach 进 presence 的内部结构。
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import platform
import secrets
import shutil
import socket
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from ggbot.core.config import BASE_DIR, SECRET_KEYS

logger = logging.getLogger("ggbot.web")

COOKIE_NAME = "ggbot_panel"
SESSION_MAX_AGE = 7 * 24 * 3600
LOGIN_MAX_FAILS = 8
LOGIN_WINDOW_SEC = 60
API_RATE_LIMIT = 240
API_RATE_WINDOW_SEC = 10
RATE_MAP_MAX = 2048

# 安全响应头（无内联脚本/样式，前端全部走 /static）
CSP = (
    "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; "
    # img-src 额外放行 https：temp 过期后附件视图会退回 QQ 平台外链图
    "form-action 'self'; img-src 'self' data: https:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; font-src 'self'"
)

SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def mask_secrets(node):
    """递归脱敏：密钥字段显示为 ***。"""
    if isinstance(node, dict):
        return {k: ("***" if k in SECRET_KEYS else mask_secrets(v)) for k, v in node.items()}
    if isinstance(node, list):
        return [mask_secrets(v) for v in node]
    return node


def _session_value(token: str) -> str:
    """Cookie 值：令牌的 HMAC，浏览器端不持有原始令牌。"""
    return hmac.new(token.encode("utf-8"), b"ggbot-panel-v1", hashlib.sha256).hexdigest()


def _same_origin(origin: str | None, host: str | None) -> bool:
    if not origin:
        return True
    try:
        return urlparse(origin).netloc == (host or "")
    except ValueError:
        return False


def _rel(path) -> str:
    resolved = Path(path).resolve()
    try:
        return resolved.relative_to(BASE_DIR).as_posix()
    except ValueError:
        return resolved.as_posix()


def _rss_bytes() -> int | None:
    """当前进程常驻内存：Linux 读 /proc，Windows 走 psapi；拿不到返回 None。"""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _Counters(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(_Counters), wintypes.DWORD]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
            counters = _Counters()
            counters.cb = ctypes.sizeof(_Counters)
            handle = kernel32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize)
        except Exception:  # noqa: BLE001
            return None
        return None
    try:
        with open("/proc/self/status", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        return None
    return None


class Panel:
    """一次 create_app 一份：配置里的 web 段、限流账本，以及通往运行中对象的把手。"""

    def __init__(self, cfg, storage, memory, presence):
        self.cfg = cfg
        self.storage = storage
        self.memory = memory
        self.presence = presence
        web = cfg.web_cfg or {}
        self.token = str(web.get("token") or "")
        self.cookie_secure = bool(web.get("cookie_secure", False))
        self.trust_proxy = bool(web.get("trust_proxy", False))
        self.login_fails: dict[str, list[float]] = {}
        self.api_hits: dict[str, list[float]] = {}

    # ---------- 鉴权 ----------

    def authenticate(self, request: Request) -> None:
        if not self.token:
            return
        x_token = request.headers.get("x-token")
        if x_token and secrets.compare_digest(x_token.encode("utf-8"),
                                             self.token.encode("utf-8")):
            return
        got = request.cookies.get(COOKIE_NAME, "")
        if got and secrets.compare_digest(got.encode("utf-8"),
                                         _session_value(self.token).encode("utf-8")):
            return
        raise HTTPException(status_code=401, detail="unauthorized")

    def cookie_ok(self, cookies) -> bool:
        if not self.token:
            return True
        got = cookies.get(COOKIE_NAME, "")
        return bool(got) and secrets.compare_digest(
            got.encode("utf-8"), _session_value(self.token).encode("utf-8")
        )

    # ---------- 限流 ----------

    def client_ip(self, request: Request) -> str:
        # 仅在明确启用反代时信任 X-Forwarded-For 的首个地址，避免直连时被伪造绕过限流
        if self.trust_proxy:
            forwarded = request.headers.get("x-forwarded-for", "")
            first = forwarded.split(",", 1)[0].strip()
            if first:
                return first
        return request.client.host if request.client else "unknown"

    def rate_limited(self, ip: str) -> int:
        """记录一次 API 请求；超过窗口上限时返回需等待的秒数。"""
        now = time.monotonic()
        hits = [t for t in self.api_hits.get(ip, []) if now - t < API_RATE_WINDOW_SEC]
        if len(hits) >= API_RATE_LIMIT:
            self.api_hits[ip] = hits
            return max(1, int(API_RATE_WINDOW_SEC - (now - hits[0])) + 1)
        hits.append(now)
        self.api_hits[ip] = hits
        if len(self.api_hits) > RATE_MAP_MAX:
            cutoff = now - API_RATE_WINDOW_SEC
            stale = [k for k, v in self.api_hits.items() if not v or v[-1] < cutoff]
            for key in stale:
                self.api_hits.pop(key, None)
            if len(self.api_hits) > RATE_MAP_MAX:
                overflow = len(self.api_hits) - RATE_MAP_MAX
                for key in sorted(self.api_hits, key=lambda k: self.api_hits[k][-1])[:overflow]:
                    self.api_hits.pop(key, None)
        return 0

    def login_guard(self, ip: str) -> None:
        now = time.monotonic()
        recent = [t for t in self.login_fails.get(ip, []) if now - t < LOGIN_WINDOW_SEC]
        self.login_fails[ip] = recent
        if len(recent) >= LOGIN_MAX_FAILS:
            retry = max(1, int(LOGIN_WINDOW_SEC - (now - recent[0])) + 1)
            raise HTTPException(
                status_code=429,
                detail=f"尝试过于频繁，请 {retry} 秒后再试",
                headers={"Retry-After": str(retry)},
            )

    def login_failed(self, ip: str) -> None:
        self.login_fails.setdefault(ip, []).append(time.monotonic())

    # ---------- 运行环境摘要 ----------

    def env(self) -> dict:
        """面板「运行环境」摘要：模型、进程、主机与路径，不含任何密钥。"""
        from ggbot import __version__
        from ggbot.core.storage_meta import DB_SCHEMA_VERSION

        cfg = self.cfg
        vision = cfg.vision
        embedding = cfg.embedding
        web = getattr(cfg, "web_cfg", None) or {}
        llm = getattr(cfg, "llm", None) or {}
        aux = getattr(cfg, "aux", None)
        aux_cfg = (getattr(cfg, "models", None) or {}).get("aux") or {}
        if isinstance(aux, dict) and aux.get("model"):
            aux_mode, aux_model = "custom", str(aux.get("model") or "")
            aux_host = urlparse(str(aux.get("base_url") or "")).netloc or ""
        elif aux_cfg.get("enabled") is False:
            aux_mode, aux_model, aux_host = "disabled", "", ""
        else:
            aux_mode, aux_model, aux_host = "inherit", "", ""

        log_file = getattr(cfg, "log_file", None)
        log_bytes = 0
        if log_file is not None:
            try:
                log_bytes = Path(log_file).stat().st_size
            except OSError:
                log_bytes = 0
        cfg_path = getattr(cfg, "path", None)
        memory_cfg = getattr(cfg, "memory", None) or {}
        host = str(web.get("host") or "127.0.0.1")
        port = int(web.get("port") or 11028)
        token = str(web.get("token") or "").strip()

        ex = self.executor
        registry = getattr(ex, "registry", None) if ex is not None else None
        tools = getattr(registry, "tools", None) or {}
        tools_total = len(tools)
        tools_enabled = sum(1 for t in tools.values() if t.is_enabled())

        try:
            disk = shutil.disk_usage(BASE_DIR)
            disk_free, disk_total = disk.free, disk.total
        except OSError:
            disk_free, disk_total = None, None
        try:
            load_avg = list(os.getloadavg()) if hasattr(os, "getloadavg") else None
        except OSError:
            load_avg = None

        return {
            "app_version": __version__,
            "chat_model": cfg.model or "-",
            "chat_host": urlparse(str(llm.get("base_url") or "")).netloc or "-",
            "chat_provider": str(llm.get("provider") or "openai"),
            "aux_mode": aux_mode,
            "aux_model": aux_model,
            "aux_host": aux_host,
            "vision_model": vision["model"] if vision["enabled"] else "",
            "vision_host": urlparse(str(vision["base_url"] or "")).netloc or "",
            "memory_model": embedding["model"] if embedding["enabled"] else "",
            "memory_mode": "向量" if embedding["enabled"] else "关键词",
            "memory_limit": memory_cfg.get("max_memories"),
            "log_level": str(web.get("log_level", "DEBUG")),
            "log_file": _rel(log_file) if log_file is not None else "",
            "log_bytes": log_bytes,
            "presence_mode": str((getattr(cfg, "presence", None) or {}).get("mode") or "legacy"),
            "life_enabled": bool((getattr(cfg, "life", None) or {}).get("enabled")),
            "os_name": platform.system() or "-",
            "os_release": platform.release() or "",
            "machine": platform.machine() or "-",
            "python_version": platform.python_version(),
            "python_impl": platform.python_implementation(),
            "hostname": socket.gethostname() or "-",
            "pid": os.getpid(),
            "cpu_count": os.cpu_count() or 0,
            "rss_bytes": _rss_bytes(),
            "threads": threading.active_count(),
            "load_avg": load_avg,
            "disk_free_bytes": disk_free,
            "disk_total_bytes": disk_total,
            "root": str(BASE_DIR),
            "config": _rel(cfg_path) if cfg_path is not None else "",
            "web_bind": f"{host}:{port}",
            "web_auth": bool(token),
            "web_trust_proxy": bool(web.get("trust_proxy", False)),
            "tools_total": tools_total,
            "tools_enabled": tools_enabled,
            "db_schema": DB_SCHEMA_VERSION,
            "db": _rel(cfg.db_path),
            "temp": _rel(cfg.temp_dir),
        }

    # ---------- 通往运行中对象的把手 ----------

    @property
    def executor(self):
        return getattr(self.presence, "executor", None)

    def tool(self, name: str):
        """按名字取一个已挂载的工具；没挂载就 404（工具页的启停与门槛都问它）。"""
        ex = self.executor
        tool = ex.registry.tools.get(name) if ex is not None else None
        if tool is None:
            raise HTTPException(status_code=404, detail="tool not found")
        return tool

    def emoji_lib(self):
        ex = self.executor
        tool = ex.registry.tools.get("send_emoji") if ex is not None else None
        return getattr(tool, "lib", None)

    def emoji_lib_or_503(self):
        lib = self.emoji_lib()
        if lib is None:
            raise HTTPException(503, "表情工具未启用（工具页里打开 send_emoji 才能管理素材）")
        return lib

    def schedules_or_none(self):
        """日程的操作面；工具没挂载就返回 None（配置是 tool/schedule/config.json）。"""
        rt = getattr(self.executor, "rt", None)
        if rt is None:
            return None
        from tool.schedule.schedule import Schedules

        return Schedules(rt)

    def schedules(self):
        schedules = self.schedules_or_none()
        if schedules is None:
            raise HTTPException(503, "日程工具未挂载，暂时改不了日程")
        return schedules

    def perms(self):
        p = getattr(self.presence, "perms", None)
        if p is None:
            raise HTTPException(status_code=503, detail="权限模块未就绪")
        return p


def panel_of(request: Request) -> Panel:
    return request.app.state.panel


async def authenticated(request: Request) -> None:
    """受保护 router 的门禁依赖。"""
    panel_of(request).authenticate(request)


def protected_router() -> APIRouter:
    """带门禁的资源路由都挂在这上面：写新接口不必再自己调一次鉴权。"""
    return APIRouter(dependencies=[Depends(authenticated)])


# ---------- 登录（唯一不设门禁的三条 API） ----------


class LoginIn(BaseModel):
    token: str = ""


open_router = APIRouter()


@open_router.get("/api/auth")
async def auth_state(request: Request):
    return {"authenticated": panel_of(request).cookie_ok(request.cookies),
            "required": bool(panel_of(request).token)}


@open_router.post("/api/login")
async def login(body: LoginIn, request: Request, response: Response):
    p = panel_of(request)
    ip = p.client_ip(request)
    p.login_guard(ip)
    if p.token and not secrets.compare_digest(
        (body.token or "").encode("utf-8"), p.token.encode("utf-8")
    ):
        p.login_failed(ip)
        raise HTTPException(status_code=401, detail="令牌无效")
    p.login_fails.pop(ip, None)
    if p.token:
        response.set_cookie(
            COOKIE_NAME,
            _session_value(p.token),
            max_age=SESSION_MAX_AGE,
            httponly=True,
            samesite="strict",
            secure=p.cookie_secure,
            path="/",
        )
    return {"ok": True}


@open_router.post("/api/logout")
async def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


def same_origin(request: Request) -> bool:
    """中间件用：跨站的写请求一律拦掉。"""
    return _same_origin(request.headers.get("origin"), request.headers.get("host"))
