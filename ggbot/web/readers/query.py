"""读接口公共口径：查询参数解析、等级契约、本地日界。"""

from __future__ import annotations

import time

from fastapi import Request

from ggbot.core.auth import LEVEL_LOCKED, LEVEL_LOCKED_NAME, LEVEL_MAX, LEVEL_NAMES


def level_contract() -> dict:
    """等级这本契约：级别名字表与上下限。面板要显示「L几 什么」都从这里取，前端不留第二份。"""
    return {"level_names": {str(k): v for k, v in LEVEL_NAMES.items()},
            "max_level": LEVEL_MAX, "locked_level": LEVEL_LOCKED,
            "locked_name": LEVEL_LOCKED_NAME}


def day_start_ts(now_ts: int) -> int:
    """服务器本地「今天零点」的 unix 秒（面板算「今天要发几条」按这个切）。"""
    lt = time.localtime(now_ts)
    return int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)))


# 兼容旧名
_day_start_ts = day_start_ts


class Q:
    """query 参数的取值口径：缺省、非法、越界都在这层收掉，loader 里只留业务。"""

    def __init__(self, request: Request):
        self._d = request.query_params

    def text(self, key: str) -> str:
        return (self._d.get(key) or "").strip()

    def num(self, key: str, default: int, lo: int | None = None, hi: int | None = None) -> int:
        raw = self._d.get(key)
        try:
            n = default if raw in (None, "") else int(raw)
        except ValueError:
            n = default
        if lo is not None:
            n = max(lo, n)
        if hi is not None:
            n = min(hi, n)
        return n


_Q = Q