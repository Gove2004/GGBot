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

    def reindex_embeddings(self) -> dict:
        """按当前嵌入模型把全部记忆重新向量化（换模型/换维度后的运维入口）。"""
        if not self.enabled:
            raise ValueError("embedding 未启用，无法重嵌向量")
        rows = self.storage.get_all_memories()
        if not rows:
            return {"total": 0, "updated": 0, "dim": 0}
        vecs = self.embed_many([str(r.get("content") or "") for r in rows])
        dim = int(vecs[0].size) if vecs else 0
        updated = 0
        for row, vec in zip(rows, vecs):
            self.storage.update_memory(row["id"], embedding=vec.astype("float32").tobytes())
            updated += 1
        return {"total": len(rows), "updated": updated, "dim": dim}