"""日记（生活线）持久化：一天一行，块只有时间范围与事件。"""

from __future__ import annotations

import json

from ggbot.core.storage_meta import _now, _row_to_dict


class LifeDAO:
    """life_days 表：预写当天时间线、白天追加/改写、按日期读取。"""

    def get_life_day(self, day: str) -> dict | None:
        """取某天的日记；blocks 已解析为列表，读不到返回 None。"""
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM life_days WHERE day=?", (day,)).fetchone()
        if not row:
            return None
        out = _row_to_dict(row)
        try:
            out["blocks"] = json.loads(out.get("blocks_json") or "[]")
        except (TypeError, ValueError):
            out["blocks"] = []
        return out

    def save_life_day(self, day: str, blocks: list[dict], writes: int = 0) -> None:
        """整天覆盖写入；created_at 只在第一次落库时写。"""
        text = json.dumps(blocks, ensure_ascii=False, separators=(",", ":"))
        now = _now()
        with self._lock, self._conn() as c:
            c.execute(
                "INSERT INTO life_days(day, blocks_json, writes, created_at, updated_at) "
                "VALUES(?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET "
                "blocks_json=excluded.blocks_json, writes=excluded.writes, "
                "updated_at=excluded.updated_at",
                (day, text, max(0, int(writes)), now, now),
            )
