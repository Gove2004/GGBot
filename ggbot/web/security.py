"""面板安全原语：安全响应头、密钥脱敏、Cookie 值签名、同源判定与进程资源读数。"""

from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
from urllib.parse import urlparse

from ggbot.core.config import BASE_DIR, SECRET_KEYS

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


def session_value(token: str) -> str:
    """Cookie 值：令牌的 HMAC，浏览器端不持有原始令牌。"""
    return hmac.new(token.encode("utf-8"), b"ggbot-panel-v1", hashlib.sha256).hexdigest()


_session_value = session_value


def _same_origin(origin: str | None, host: str | None) -> bool:
    if not origin:
        return True
    try:
        return urlparse(origin).netloc == (host or "")
    except ValueError:
        return False


def same_origin(request) -> bool:
    """中间件用：跨站的写请求一律拦掉。"""
    return _same_origin(request.headers.get("origin"), request.headers.get("host"))


def rel_path(path) -> str:
    resolved = Path(path).resolve()
    try:
        return resolved.relative_to(BASE_DIR).as_posix()
    except ValueError:
        return resolved.as_posix()


_rel = rel_path


def rss_bytes() -> int | None:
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


_rss_bytes = rss_bytes