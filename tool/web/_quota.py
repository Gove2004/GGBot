"""搜索每日配额：计数落盘，跨进程重启不丢（SearchPro 按次计费）。"""

from __future__ import annotations

import json
import threading
import time


def _today() -> str:
    return time.strftime("%Y-%m-%d")


class _DailyQuota:
    """当天的搜索次数。计数落在 tool/web/search_usage.json：每次发版都会重启一次进程，
    放内存里等于每天多放行几次，而 SearchPro 是按次计费的。"""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def _read(self) -> tuple[str, int]:
        """只认今天的那份；跨天或读不出都从 0 开始（新的一天由 take 写回）。"""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            count = max(0, int(data.get("count") or 0))
        except (OSError, ValueError, TypeError):
            return (_today(), 0)
        if str(data.get("day") or "") != _today():
            return (_today(), 0)
        return (_today(), count)

    def take(self, limit: int) -> tuple[bool, int]:
        """占一次额度，返回 (放行, 当天已用)。limit<=0 = 不限；被拦下的那次不占用额度。"""
        if limit <= 0:
            return (True, 0)
        with self._lock:
            day, count = self._read()
            if count >= limit:
                return (False, count)
            count += 1
            try:
                self.path.write_text(json.dumps({"day": day, "count": count}), encoding="utf-8")
            except OSError:
                pass  # 写不回就退化成"少计几次"：宁可当天多放行，不该因为落盘失败拒掉一次搜索
            return (True, count)