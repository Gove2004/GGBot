"""纯 HTTP 抓取通道：直连已校验 IP、手动跟跳转、解码与正文提取、批量并发。

被 WAF 关在外面或只拿到空壳的那几页交给 `_browser._render_pages` 补（模块属性引用，桩落得到）。
`_http_get` / `_fetch` 是本模块全局，测试以 `_fetch._http_get` / `_fetch._fetch` 打桩。
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import socket
import ssl
import time
import urllib.parse

from . import _browser, _ssrf
from ._browser import BROWSER_MAX_PAGES
from ._html import _decode, _extract_html, _squash
from ._ssrf import BLOCK_STATUSES, USER_AGENT

THIN_CONTENT_CHARS = 120   # HTML 正文短过这个数基本就是 JS 还没跑的空壳（实测掘金首页只回 "Please wait..."）


def _as_bool(value) -> bool:
    """模型会把布尔写成 "true"/1/是，都算 true。"""
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y", "是", "要")
    return bool(value)


def _needs_render(page: dict) -> bool:
    """值得再用浏览器渲一遍的两种页：被拦截码关在外面的，和 200 但正文薄得像个空壳的。"""
    if page.get("blocked_status"):
        return True
    return bool(page.get("ok")) and bool(page.get("html")) and \
        len(page.get("content") or "") < THIN_CONTENT_CHARS


class _Blocked(RuntimeError):
    """站点回了个拦截码（不是 404 那种真没了），交给浏览器兜底。"""

    def __init__(self, status: int):
        super().__init__(f"网页返回 HTTP {status}")
        self.status = status


def _http_get(url: str, timeout: float, max_bytes: int) -> tuple[int, str, bytes, str]:
    """直连已校验 IP 的 HTTP(S) GET，手动跟最多 3 次跳转，返回（状态码, Content-Type, body, 最终 URL）。

    没用 urllib：它拿到的是 URL，连接时再解析一次 DNS，校验与连接之间可以被 rebinding 钻空子。
    这里先把 IP 定下来，再用 http.client 连 IP；Host 头与 TLS SNI 仍用域名，证书也按域名校验。
    """
    deadline = time.monotonic() + timeout
    for hop in range(4):
        target, ip, port = _ssrf._resolve_public(url)
        p = urllib.parse.urlparse(target)
        host = p.hostname or ""
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        # 路径里的中文、空格等先转成 %XX；Host 头要带端口（非默认端口时），IPv6 字面量要带方括号
        path = urllib.parse.quote(path, safe="/%:@!$&'()*+,;=-._~?")
        host_disp = f"[{host}]" if ":" in host else host
        host_header = host_disp if port == (443 if p.scheme == "https" else 80) else f"{host_disp}:{port}"
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            f"User-Agent: {USER_AGENT}\r\n"
            "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,"
            "text/plain;q=0.8,application/json;q=0.8,*/*;q=0.5\r\n"
            "Accept-Language: zh-CN,zh;q=0.9,en;q=0.8\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii", "strict")
        remaining = max(1.0, deadline - time.monotonic())
        sock = socket.create_connection((ip, port), timeout=remaining)
        resp = None
        try:
            if p.scheme == "https":
                sock = _ssrf._tls_context().wrap_socket(sock, server_hostname=host)
            sock.sendall(request)
            resp = http.client.HTTPResponse(sock, method="GET")
            resp.begin()
            status = resp.status
            location = resp.getheader("Location")
            if status in (301, 302, 303, 307, 308) and location:
                if hop >= 3:
                    raise RuntimeError("重定向次数过多")
                url = urllib.parse.urljoin(target, location)
                continue
            content_type = (resp.getheader("Content-Type") or "").lower()
            body = resp.read(max_bytes + 1)
            return status, content_type, body, target
        finally:
            if resp is not None:
                with contextlib.suppress(Exception):
                    resp.close()
            with contextlib.suppress(Exception):
                sock.close()
    raise RuntimeError("重定向次数过多")


def _fetch(url: str, cfg: dict, max_chars: int | None = None) -> dict:
    timeout = min(30.0, max(3.0, float(cfg.get("timeout_sec", 15) or 15)))
    max_bytes = min(5_000_000, max(50_000, int(cfg.get("fetch_max_bytes", 2_000_000) or 2_000_000)))
    limit_chars = max_chars or int(cfg.get("fetch_max_chars", 6000) or 6000)
    limit_chars = min(20_000, max(500, int(limit_chars)))
    try:
        status, content_type, raw, final_url = _http_get(url, timeout, max_bytes)
    except (TimeoutError, socket.timeout) as e:
        raise RuntimeError("抓取超时") from e
    except (OSError, http.client.HTTPException, ssl.SSLError) as e:
        raise RuntimeError(f"抓取失败: {e}") from e
    if status in BLOCK_STATUSES:
        raise _Blocked(status)
    if status >= 400:
        raise RuntimeError(f"网页返回 HTTP {status}")
    if content_type and not (
        content_type.startswith("text/")
        or "json" in content_type
        or "xml" in content_type
    ):
        raise RuntimeError(f"不支持的文件类型: {content_type.split(';')[0]}")

    truncated = len(raw) > max_bytes
    if truncated:
        raw = raw[:max_bytes]
    text = _decode(raw, content_type)
    is_html = "html" in content_type or (
        not content_type and "<html" in text[:500].lower()
    )
    if is_html:
        title, content = _extract_html(text)
    else:
        title, content = "", _squash(text)
    if len(content) > limit_chars:
        content = content[:limit_chars]
        truncated = True
    return {
        "url": final_url or url,
        "title": title,
        "content": content or "（页面没有可读正文）",
        "truncated": truncated,
        "html": is_html,   # 内部用的：正文薄不薄只有 HTML 页才值得用浏览器再试
    }


async def _http_page(url: str, cfg: dict, chars: int | None) -> dict:
    try:
        return {"ok": True, **(await asyncio.to_thread(_fetch, url, cfg, chars))}
    except _Blocked as e:
        return {"ok": False, "url": url, "error": str(e), "blocked_status": e.status}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "url": url, "error": str(e)}


async def _fetch_pages(urls: list[str], cfg: dict, chars: int | None) -> list[dict]:
    """两个工具共用的一条抓取通道：先纯 HTTP，被 WAF 关在外面或只拿到空壳的那几个再用浏览器补。"""
    pages = list(await asyncio.gather(*(_http_page(u, cfg, chars) for u in urls)))
    need = [i for i, p in enumerate(pages) if _needs_render(p)]
    for p in pages:
        p.pop("html", None)      # 内部判断用的字段，不交给模型
    if not need or not _as_bool(cfg.get("browser_render", False)):
        return pages
    if chars is None:   # 浏览器那条道用同一个字数口径，别渲染出比 HTTP 更长的一页
        chars = min(20_000, max(500, int(cfg.get("fetch_max_chars", 6000) or 6000)))
    retry = need[:BROWSER_MAX_PAGES]
    try:
        rendered = await _browser._render_pages([urls[i] for i in retry], cfg, chars)
    except Exception as e:  # noqa: BLE001  兜底自己也塌了就只说原委，别把 HTTP 那条错误盖掉
        for i in retry:
            if pages[i].get("ok"):   # 空壳页仍算抓到了东西，别为了兜底失败把正文换成错误
                continue
            pages[i]["error"] = f"{pages[i]['error']}；浏览器兜底也没用（{e}）"
        return pages
    for i, page in zip(retry, rendered):
        if page.get("ok") or not pages[i].get("ok"):
            pages[i] = page   # 浏览器也没进去时保留它自己的错误，不拿空壳冒充成功
    return pages