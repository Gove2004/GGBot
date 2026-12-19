"""记忆面板/CLI 的只读展示数据。"""

from __future__ import annotations

from datetime import datetime

from .rules import _as_ts


class PanelMixin:
    def panel_rows(self, rows: list[dict] | None = None) -> list[dict]:
        """面板与 CLI 用的版本：补 kind / expired 标记（不再有保留分与命中统计）。"""
        now = datetime.now()
        out = []
        for r in rows if rows is not None else self.storage.list_memories(None, 500):
            d = dict(r)
            # 旧库里废弃的 importance 列不再对外输出
            d.pop("importance", None)
            d["kind"] = d.get("kind") or d.get("type") or "profile"
            exp = _as_ts(d.get("expires_at"))
            d["expired"] = exp is not None and exp < now
            out.append(d)
        return out

    def embed_status(self) -> dict:
        return {
            "enabled": self.enabled,
            "provider": self.cfg.embedding.get("provider", ""),
            "model": self.model,
            "total": len(self.storage.get_all_memories()),
        }