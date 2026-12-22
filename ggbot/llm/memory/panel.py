"""记忆面板/CLI 的只读展示数据。"""

from __future__ import annotations


class PanelMixin:
    def panel_rows(self, rows: list[dict] | None = None) -> list[dict]:
        """面板与 CLI 用的版本：补 kind 标记（不再有保留分、命中统计与到期）。"""
        out = []
        for r in rows if rows is not None else self.storage.list_memories(None, 500):
            d = dict(r)
            # 旧库里废弃的 importance / expires_at 列不再对外输出
            d.pop("importance", None)
            d.pop("expires_at", None)
            d["kind"] = d.get("kind") or d.get("type") or "profile"
            out.append(d)
        return out

    def embed_status(self) -> dict:
        return {
            "enabled": self.enabled,
            "provider": self.cfg.embedding.get("provider", ""),
            "model": self.model,
            "total": len(self.storage.get_all_memories()),
        }