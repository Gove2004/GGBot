"""相似合并：按作用域识别相似簇、登记合并任务，由 worker 调 LLM 综合。"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime

import numpy as np

from ggbot.core.storage_meta import MEMORY_SCOPE_GLOBAL, MEMORY_SCOPE_SESSION

from .rules import bigrams, tidy_threshold

logger = logging.getLogger("ggbot.memory")


class MergeMixin:
    @staticmethod
    def _merge_scope(row: dict) -> tuple:
        """合并只在同一条语义范围内做。

        profile 按稳定 id 分组（没 id 才退回名字），session 作用域的档案再按来源会话细分，
        同名不同 id 不会被合并；session 作用域的事件按来源会话分组，global 事件才按全局名字/行分组。
        """
        kind = row.get("type") or "profile"
        subject = str(row.get("subject") or "").strip()
        subject_id = str(row.get("subject_id") or "").strip()
        sid = row.get("session_id") or row.get("source_session") or ""
        scope = row.get("scope") or MEMORY_SCOPE_GLOBAL
        if kind == "profile":
            # 有稳定 id 才归并；按会话隔离后 session 作用域的档案还要同会话，别群同名同 id 不合并
            if subject_id:
                if scope == MEMORY_SCOPE_SESSION and sid:
                    return (kind, "session_subject", sid, subject_id)
                return (kind, "subject_id", subject_id)
            return (kind, "row", str(row.get("id") or id(row)))
        if scope == MEMORY_SCOPE_SESSION and sid:
            # 同一会话里也要按人分开，避免把两个同名 id 的事件合并
            return (kind, "session", sid, subject_id or subject or "")
        if subject:
            return (kind, "subject_id" if subject_id else "subject", subject_id or subject)
        if sid:
            return (kind, "session", sid)
        return (kind, "row", str(row.get("id") or id(row)))

    def _pair_sim(self, a: dict, b: dict) -> float:
        """两条记忆的相似度：同维向量用余弦，向量缺失/维度不一致（换过嵌入模型）退回关键词包含度。"""
        if self.enabled:
            ea, eb = a.get("embedding"), b.get("embedding")
            if ea and eb:
                va = np.frombuffer(ea, dtype=np.float32)
                vb = np.frombuffer(eb, dtype=np.float32)
                if va.size and va.size == vb.size:
                    return self._score(va, float(np.linalg.norm(va)), vb)
        ga = bigrams(a.get("content") or "")
        gb = bigrams(b.get("content") or "")
        return len(ga & gb) / min(len(ga), len(gb)) if ga and gb else 0.0

    def _pairwise_sims(self, group: list[dict]) -> list[list[float]]:
        """组内两两相似度：按向量维度分桶，每桶一次矩阵乘法算完余弦；
        无向量或维度不一致的配对退回关键词包含度（与 `_pair_sim` 同口径）。"""
        n = len(group)
        sims: list[list[float | None]] = [[None] * n for _ in range(n)]
        grams = [bigrams(r.get("content") or "") for r in group]
        for i in range(n):
            sims[i][i] = 1.0
        if self.enabled:
            buckets: dict[int, list[tuple[int, np.ndarray]]] = {}
            for i, row in enumerate(group):
                blob = row.get("embedding")
                if not blob:
                    continue
                v = np.frombuffer(blob, dtype=np.float32)
                if not v.size:
                    continue
                norm = float(np.linalg.norm(v))
                buckets.setdefault(int(v.size), []).append(
                    (i, v / norm if norm >= 1e-9 else v))
            for items in buckets.values():
                if len(items) < 2:
                    continue
                mat = np.stack([v for _, v in items])
                cos = mat @ mat.T
                for a in range(len(items)):
                    for b in range(a + 1, len(items)):
                        i, j = items[a][0], items[b][0]
                        sims[i][j] = sims[j][i] = float(cos[a, b])
        for i in range(n):
            for j in range(i + 1, n):
                if sims[i][j] is None:
                    ga, gb = grams[i], grams[j]
                    sims[i][j] = sims[j][i] = (
                        len(ga & gb) / min(len(ga), len(gb)) if ga and gb else 0.0)
        return [[float(v or 0.0) for v in row] for row in sims]

    def _similar_clusters(self, rows: list[dict], threshold: float | None,
                          now: datetime | None = None) -> tuple[float, list[list[dict]]]:
        """找出「相似到可以合并」的条目簇（面板预览与自动合并同一口径）。

        只在 `_merge_scope` 分出的组内比较：profile 必须有同一个稳定 id，
        session 事件必须在同一来源会话，避免把不同人的相似句子抹成一条。
        阈值随总条数放宽，且对所有类别一视同仁（不再给 profile 夹 0.95 下限）；
        换过嵌入模型的旧维向量不抛错，按关键词相似度参与。
        返回（实际阈值, 簇列表）；簇内按写入时间从新到旧排。
        """
        thr = threshold if threshold is not None else tidy_threshold(len(rows))
        groups: dict[tuple, list[dict]] = {}
        for r in rows:
            groups.setdefault(self._merge_scope(r), []).append(r)
        clusters: list[list[dict]] = []
        for group in groups.values():
            n = len(group)
            if n < 2:
                continue
            cut = thr
            sims = self._pairwise_sims(group)
            parent = list(range(n))

            def find(x: int) -> int:
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x

            for i in range(n):
                for j in range(i + 1, n):
                    if sims[i][j] >= cut:
                        ri, rj = find(i), find(j)
                        if ri != rj:
                            parent[rj] = ri
            members: dict[int, list[int]] = {}
            for i in range(n):
                members.setdefault(find(i), []).append(i)
            for idxs in members.values():
                if len(idxs) < 2:
                    continue
                cluster = [group[i] for i in idxs]
                cluster.sort(key=lambda r: ((r.get("ts") or ""), str(r.get("id") or "")),
                             reverse=True)
                clusters.append(cluster)
        clusters.sort(key=lambda c: ((c[0].get("ts") or ""), str(c[0].get("id") or "")),
                      reverse=True)
        return thr, clusters

    def similar_groups(self, threshold: float | None = None) -> dict:
        """「合并相似」的预览：只识别，不改库。"""
        now = datetime.now()
        rows, _mat, _pos = self._memory_snapshot()
        thr, clusters = self._similar_clusters(rows, threshold, now)
        out = []
        for cluster in clusters:
            pairs = [self._pair_sim(cluster[i], cluster[j])
                     for i in range(len(cluster)) for j in range(i + 1, len(cluster))]
            out.append({
                "score": round(max(pairs), 3) if pairs else 0.0,
                "kind": cluster[0].get("type") or "profile",
                "subject": cluster[0].get("subject") or "",
                "ids": [r["id"] for r in cluster],
                "contents": [str(r.get("content") or "") for r in cluster],
            })
        return {"threshold": round(thr, 2), "scanned": len(rows), "groups": out}

    @staticmethod
    def _merge_key(cluster: list[dict]) -> str:
        parts = sorted(
            f"{r.get('id')}:{hashlib.sha1(str(r.get('content') or '').encode('utf-8')).hexdigest()[:8]}"
            for r in cluster
        )
        return "merge:" + hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:20]

    def enqueue_similar_merges(self, threshold: float | None = None) -> dict:
        """扫描相似簇并写成合并任务；真正合并由 worker 每分钟调一次 LLM 完成一条。

        memory.merge 显式关闭时才不登记合并任务；默认开，近似条目不断综合、模糊化。
        """
        if not self.m.get("merge", True):
            return {"threshold": 0.0, "scanned": 0, "groups": 0, "queued": 0,
                    "pending": self.storage.memory_job_pending_count(), "disabled": True}
        now = datetime.now()
        rows, _mat, _pos = self._memory_snapshot()
        thr, clusters = self._similar_clusters(rows, threshold, now)
        queued = 0
        for cluster in clusters:
            payload = {"ids": [r["id"] for r in cluster], "threshold": round(thr, 4)}
            if self.storage.enqueue_memory_job(
                "merge", payload, key=self._merge_key(cluster)
            ) is not None:
                queued += 1
        return {
            "threshold": round(thr, 2),
            "scanned": len(rows),
            "groups": len(clusters),
            "queued": queued,
            "pending": self.storage.memory_job_pending_count(),
        }

    def merge_similar(self, threshold: float | None = None) -> dict:
        """把识别出的相似簇登记进合并队列（不在这里同步调模型）。"""
        out = self.enqueue_similar_merges(threshold)
        return {
            "threshold": out["threshold"],
            "groups": out["groups"],
            "queued": out["queued"],
            "merged": 0,
            "pending": out["pending"],
            "total": len(self.storage.get_all_memories()),
            "disabled": out.get("disabled", False),
        }

    def _merge_cluster_job(self, payload: dict) -> dict:
        """执行一条合并任务：请 LLM 把簇内条目综合成一条，写回并删掉其余条目。"""
        ids = [str(i) for i in payload.get("ids") or []]
        rows = []
        for mid in ids:
            r = self.storage.get_memory(mid)
            if r:
                rows.append(r)
        if len(rows) < 2:
            return {"status": "skipped", "reason": "条目已不足两条", "merged": 0, "reduced": 0}
        if self.llm is None:
            return {"status": "skipped", "reason": "未配置模型", "merged": 0, "reduced": 0}
        items = [{
            "id": r["id"],
            "content": str(r.get("content") or ""),
            "kind": r.get("type") or "profile",
            "subject": r.get("subject") or "",
        } for r in rows]
        merged = self.llm.merge_memories(items)
        merged = str(merged or "").strip()
        if not merged:
            return {"status": "skipped", "reason": "模型判定不合并", "merged": 0, "reduced": 0}
        keep = max(rows, key=lambda r: ((r.get("ts") or ""), str(r.get("id") or "")))
        rest = [r["id"] for r in rows if r["id"] != keep["id"]]
        if self.enabled:
            vec = self.embed(merged).astype(np.float32).tobytes()
        else:
            vec = b""
        self.storage.update_memory(keep["id"], content=merged, embedding=vec)
        self.storage.delete_memories(rest)
        logger.info("记忆合并（LLM）%d→1: %s => %s", len(rows),
                    " / ".join(str(r.get("content") or "")[:40] for r in rows),
                    merged[:100])
        return {"status": "done", "merged": 1, "reduced": len(rest),
                "keep": keep["id"], "content": merged}