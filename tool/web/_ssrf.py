"""公网校验与 TLS：SSRF 防线（DNS rebinding 防护）与共享请求身份。

抓取与浏览器兜底两条道都从这里取公网校验；被测试打桩的 `_assert_public_url`
由调用方以 `_ssrf._assert_public_url(...)` 形式引用，桩才落得到。
"""

from __future__ import annotations

import ipaddress
import socket
import ssl
import threading
import urllib.parse

try:  # 可选依赖（httpx 会带）：Windows 上 OpenSSL 默认找不到系统根证书，用它兜底
    import certifi
except ImportError:  # pragma: no cover
    certifi = None

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

# 反爬/WAF 把纯 HTTP 客户端关在外面时的常见回法：拿到的是拦截页，值得用浏览器再试一次
BLOCK_STATUSES = {401, 403, 405, 412, 429, 503}


def _resolve_public(url: str) -> tuple[str, str, int]:
    """校验 url 并返回（url, 选定的公网 IP, 端口）。

    返回 IP 是为了让调用方直连这个地址：只校验再交给 urllib，连接时还会自己解析一次，
    DNS 在这两步之间改答案就能把请求送到内网（DNS rebinding）。
    """
    try:
        p = urllib.parse.urlparse(url)
    except ValueError as e:
        raise ValueError(f"URL 不合法: {e}") from e
    if p.scheme not in ("http", "https"):
        raise ValueError("只支持 http/https 链接")
    host = (p.hostname or "").strip()
    if not host:
        raise ValueError("链接缺少主机名")
    if p.username or p.password:
        raise ValueError("链接不允许包含用户名或密码")
    if any(ch in url for ch in ("\r", "\n", "\x00")):
        raise ValueError("链接含控制字符")
    low = host.lower().rstrip(".")
    if low == "localhost" or low.endswith((".local", ".internal", ".localhost")):
        raise ValueError("不允许访问本机或内网地址")
    port = p.port or (443 if p.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise ValueError(f"域名解析失败: {host}") from e
    chosen = None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        # 任何一个答案落在内网就整条拒绝：一个域名同时给出公网与内网地址时，
        # 只挑公网那个连，等于把请求策略留给 DNS 的排序
        if not ip.is_global or ip.is_multicast:
            raise ValueError(f"不允许访问内网/保留地址: {ip}")
        if chosen is None:
            chosen = str(ip)
    if chosen is None:
        raise ValueError(f"域名解析不到可用地址: {host}")
    return url, chosen, port


def _assert_public_url(url: str) -> str:
    """只做公网校验、不负责连接（浏览器兜底那条道用它逐请求复核）。"""
    return _resolve_public(url)[0]


_TLS_CONTEXT = None
_TLS_LOCK = threading.Lock()


def _tls_context():
    global _TLS_CONTEXT
    if _TLS_CONTEXT is None:
        with _TLS_LOCK:
            if _TLS_CONTEXT is None:
                cafile = certifi.where() if certifi is not None else None
                _TLS_CONTEXT = ssl.create_default_context(cafile=cafile)
    return _TLS_CONTEXT