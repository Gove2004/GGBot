"""资源路由公共件：查询参数解析与概览计数缓存。"""

from __future__ import annotations

import time

from fastapi import Request

# 会话详情一次给最近 100 条、出站回执一次给 10 条；往上看靠 before_id 翻
SESSION_DETAIL_LIMIT = 100
SESSION_DETAIL_MAX = 500
SEND_RECEIPTS = 10


def int_query(request: Request, key: str, default: int, lo: int, hi: int) -> int:
    try:
        n = int(request.query_params.get(key) or default)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(hi, n))


_int_query = int_query

# /api/shell 每秒轮询：概览计数缓存 3 秒。会话总量、消息总量这类数不会在 3 秒内
# 发生需要实时到秒的变化，但四次 COUNT 每秒都做会白白占着库。
_STATS_TTL_SEC = 3.0
_stats_cache: dict[str, tuple[float, dict]] = {}


def stats_snapshot(storage) -> dict:
    key = str(getattr(storage, "db_path", ""))
    now = time.monotonic()
    hit = _stats_cache.get(key)
    if hit and now - hit[0] < _STATS_TTL_SEC:
        return dict(hit[1])
    data = storage.stats()
    _stats_cache[key] = (now, dict(data))
    return data


_stats_snapshot = stats_snapshot