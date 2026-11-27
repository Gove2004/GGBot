"""腾讯元宝搜索（SearchPro）：标准库直连、错误码翻人话、发布时间归一、相关性兜底。

`_post_json` 是本模块全局，测试以 `_search._post_json` 打桩；`_search_yuanbao` 调它走本模块名字。
"""

from __future__ import annotations

import html as html_lib
import json
import re
import socket
import urllib.error
import urllib.request

from ._html import _squash
from ._ssrf import USER_AGENT

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _published(raw: str) -> str:
    """发布时间归一成 YYYY-MM-DD；服务给的写法不统一，认不出来就不给这个字段（给了空的模型会当成"今天"）。"""
    text = _squash(str(raw or ""))
    if not text:
        return ""
    m = re.search(r"\d{4}-\d{2}-\d{2}", text)  # ISO：2026-10-29
    if m:
        return m.group(0)
    m = re.search(r"(\d{1,2})\s+(\d{1,2})月\s+(\d{4})", text)  # 中文：29 10月 2026
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})", text)  # 英文月名：29 Oct 2026
    mon = _MONTHS.get(m.group(2)[:3].lower()) if m else None
    if mon:
        return f"{m.group(3)}-{mon:02d}-{int(m.group(1)):02d}"
    return ""


WSA_HOST = "https://api.wsa.cloud.tencent.com"
QUERY_MAX_BYTES = 1500          # 官方：Query 的 UTF-8 字节上限，超了报 InvalidParameter
SNIPPET_MAX_CHARS = 300
# 错误码只说一件事，而且决定「该不该重试」，翻成人话再回给模型
_ERROR_HINTS = {
    "UnauthorizedOperation": "API KEY 无效（控制台「服务 API KEY」重建后写进 tool/web/config.json）",
    "ResourceNotFound": "元宝搜索服务未开通（先去控制台开通服务）",
    "ResourceUnavailable": "账号欠费或免费额度用尽",
    "RequestLimitExceeded": "调用太频繁，稍后再试",
    "InvalidParameter": "检索参数不合法",
    "InternalError": "服务内部错误",
}


def _clip_query(query: str) -> str:
    """超上限时按字节截，decode 用 ignore 丢掉被切断的半个字符。"""
    raw = query.encode("utf-8")
    if len(raw) <= QUERY_MAX_BYTES:
        return query
    return raw[:QUERY_MAX_BYTES].decode("utf-8", "ignore")


def _cnt(k: int) -> int:
    """元宝的 Cnt 只认 10/20/30/40/50 五档，传别的直接报错，所以向上取档。"""
    return min(50, max(10, -(-k // 10) * 10))


def _api_error(code: str = "", detail: str = "", status: int | None = None) -> str:
    """错误码只说明该不该重试；服务另给的 Message 一起带上，方便看出是哪一个参数撞了。"""
    hint = _ERROR_HINTS.get(code)
    if not hint:
        hint = f"搜索服务返回 HTTP {status}" if status else "搜索服务出错"
    extra = "，".join(x for x in (code, detail) if x)
    return f"{hint}（{extra}）" if extra else hint


def _error_body(raw_body: str) -> tuple[str, str]:
    """HTTP 错误体里的码可能是 {Code}，也可能是 {Response: {Error: {Code, Message}}}。"""
    try:
        data = json.loads(raw_body or "{}")
    except json.JSONDecodeError:
        return ("", "")
    err = (data.get("Response") or {}).get("Error") or {}
    return (str(data.get("Code") or err.get("Code") or ""), str(err.get("Message") or data.get("Message") or ""))


def _page(raw) -> dict:
    """服务把每条结果又包了一层 JSON 字符串，逐条再解一次；解不出就是没有这条。"""
    if isinstance(raw, dict):
        return raw
    try:
        page = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return page if isinstance(page, dict) else {}


def _search_yuanbao(query: str, k: int, cfg: dict) -> list[dict]:
    api_key = str(cfg.get("api_key") or "").strip()
    if not api_key:
        raise RuntimeError("元宝搜索需要 api_key（控制台「服务 API KEY」里那串 sk- 开头）")
    payload: dict = {"Query": _clip_query(query), "Cnt": _cnt(k)}
    mode = cfg.get("mode")
    if mode not in (None, ""):
        try:
            payload["Mode"] = int(mode)
        except (TypeError, ValueError):
            raise RuntimeError("mode 只能是 0（公开网页）/ 1（权威垂直信源）/ 2（混合）")
    site = str(cfg.get("site") or "").strip()
    if site:
        payload["Site"] = site
    timeout = min(30.0, max(3.0, float(cfg.get("timeout_sec", 15) or 15)))
    data = _post_json(f"{WSA_HOST}/SearchPro", payload, {"Authorization": f"Bearer {api_key}"}, timeout)
    resp = data.get("Response") or data   # 真实返回整体包在 Response 里，官方文档写的是展开后的那一层
    err = resp.get("Error") or {}
    # 鉴权失败、参数不合法都是 HTTP 200 + Response.Error，只有传输层问题才走 HTTPError
    if err:
        raise RuntimeError(_api_error(str(err.get("Code") or ""), str(err.get("Message") or "")))
    pages = [_page(p) for p in (resp.get("Pages") or [])]
    out = []
    for item in pages:
        link = str(item.get("url") or "").strip()
        if not link:
            continue
        snippet = _squash(str(item.get("passage") or item.get("content") or ""))[:SNIPPET_MAX_CHARS]
        row = {
            "title": _squash(str(item.get("title") or "")),
            "url": link,
            "snippet": snippet,
        }
        published = _published(str(item.get("date") or ""))
        if published:
            row["published"] = published
        source = _squash(str(item.get("site") or ""))
        if source:
            row["site"] = source
        out.append(row)
        if len(out) >= k:
            break
    return out


def _post_json(url: str, payload: dict, headers: dict, timeout: float) -> dict:
    """标准库直连元宝：只 POST JSON，错误码尽量翻成人话（错误体可能读得出也可能读不出）。"""
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={**headers, "Content-Type": "application/json; charset=utf-8", "User-Agent": USER_AGENT},
        method="POST",
    )
    status = 200
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200) or 200
            body = resp.read(4_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            raw = e.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - 错误体读不出来就只按状态码报
            raw = ""
        raise RuntimeError(_api_error(*_error_body(raw), status=e.code)) from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"搜索服务连接失败: {e.reason}") from e
    except (TimeoutError, socket.timeout) as e:
        raise RuntimeError("搜索超时") from e
    try:
        return json.loads(body or "{}")
    except json.JSONDecodeError as e:
        raise RuntimeError(f"搜索返回格式异常（HTTP {status}）") from e


def _search(query: str, k: int, cfg: dict) -> list[dict]:
    rows = _search_yuanbao(query, k, cfg)
    # 元宝的标题和摘录是网页文案，实体转义（&amp; &#39;）留在里面会污染模型看到的字
    return [{**r, "title": html_lib.unescape(r["title"]),
             "snippet": html_lib.unescape(r["snippet"])} for r in rows]


# ---------- 相关性兜底 ----------

_CJK_RUN = re.compile(r"[一-鿿]+")
_LATIN_WORD = re.compile(r"[A-Za-z0-9]{2,}")


def _query_terms(query: str) -> set[str]:
    """关键词拆成可匹配的项：拉丁/数字按词，中文按二元组（整句匹配不上，单字又太宽）。"""
    terms = {w.lower() for w in _LATIN_WORD.findall(query)}
    for run in _CJK_RUN.findall(query):
        if len(run) == 1:
            terms.add(run)
        else:
            terms.update(run[i:i + 2] for i in range(len(run) - 1))
    return terms


def _low_relevance(query: str, results: list[dict]) -> bool:
    """搜索引擎对没收录的词会退回单字匹配（搜"瑟克斯遗纪"给出"瑟"的百科词条）。
    标题+摘要里几乎找不到查询词时判为不相干，让模型知道该换词或直说不知道。"""
    terms = _query_terms(query)
    if not terms or not results:
        return False
    best = 0.0
    for row in results:
        text = f"{row.get('title') or ''}{row.get('snippet') or ''}"
        best = max(best, sum(1 for t in terms if t in text) / len(terms))
    return best < 0.3