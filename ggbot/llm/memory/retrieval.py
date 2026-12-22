"""记忆检索：嵌入请求、向量矩阵缓存、混合召回与 profile 收敛。

只读，不改任何计数或状态；无 embedding 或向量接口失败时退回关键词。
"""

from __future__ import annotations

import logging
import threading
import time

import numpy as np

from .rules import bigrams

logger = logging.getLogger("ggbot.memory")


class RetrievalMixin:
    # ---------- 嵌入 ----------

    def embed(self, text: str) -> np.ndarray:
        """单条文本 → 向量。"""
        return self._request([text])[0]

    def embed_many(self, texts: list[str]) -> list[np.ndarray]:
        out: list[np.ndarray] = []
        for i in range(0, len(texts), self.batch_size):
            out.extend(self._request(texts[i : i + self.batch_size]))
        return out

    def _request(self, texts: list[str]) -> list[np.ndarray]:
        """嵌入请求：最多两次。检索线程也不能被一次服务抖动拖到分钟级——
        聊天回合那边的 5 秒超时到了只会让线程继续占着，重试越多，堆积越久。"""
        last_err: Exception | None = None
        for attempt in range(2):
            try:
                return self._embedding.embed_batch(texts)
            except Exception as e:  # noqa: BLE001
                last_err = e
                logger.warning("embedding 调用失败（第 %d 次）: %s", attempt + 1, e)
                if attempt < 1:
                    time.sleep(0.5)
        raise RuntimeError(f"Embedding API 调用失败: {last_err}")

    @staticmethod
    def _score(q: np.ndarray, qn: float, v: np.ndarray) -> float:
        denom = qn * float(np.linalg.norm(v))
        if denom < 1e-9:
            return 0.0
        return float(np.dot(q, v)) / denom

    def _memory_snapshot(self
                         ) -> tuple[list[dict], np.ndarray | None, dict[str, int]]:
        """记忆行 + 归一化向量矩阵 + id → 行号映射（进程内缓存）。

        写路径会递增 storage.memory_revision()；这里只在版本变化时回表重读。
        两次检索之间没有写入时，行与矩阵都直接复用，不再扫全表 BLOB；
        相似度用一次矩阵乘法算完，不再对每条记忆逐个 frombuffer / 求范数。
        """
        lock = getattr(self, "_vec_lock", None)
        if lock is None:  # 测试里用 __new__ 造对象，缓存字段按需补齐
            lock = self._vec_lock = threading.Lock()
            self._vec_rev = -1
            self._vec_rows = []
            self._vec_ids = []
            self._vec_mat = None
            self._vec_pos = {}
        rev = int(getattr(self.storage, "memory_revision", lambda: 0)())
        with lock:
            if rev != self._vec_rev:
                rows = self.storage.get_all_memories()
                ids, vecs = [], []
                dim = None
                for row in rows:
                    blob = row.get("embedding")
                    if not blob:
                        continue
                    v = np.frombuffer(blob, dtype=np.float32)
                    if not v.size:
                        continue
                    if dim is None:
                        dim = int(v.size)
                    elif int(v.size) != dim:
                        continue  # 换过向量模型的旧数据：退回关键词，别让整张矩阵建不起来
                    norm = float(np.linalg.norm(v))
                    ids.append(row["id"])
                    vecs.append(v / norm if norm >= 1e-9 else v)
                self._vec_rows = rows
                self._vec_ids = ids
                self._vec_mat = np.stack(vecs) if vecs else None
                self._vec_pos = {mid: i for i, mid in enumerate(ids)}
                self._vec_rev = rev
            return self._vec_rows, self._vec_mat, self._vec_pos

    def _matrix_sims(self, vec) -> dict[str, float] | None:
        """用缓存后的归一化矩阵一次算出 query 与所有同维记忆的余弦；维度对不上返回 None。

        写路径的候选/去重与合并扫描共用这一份缓存，不再逐行 frombuffer/求范数；
        维度不一致（换过嵌入模型）时由调用方退回逐行跳过异维向量或关键词路径。
        """
        if vec is None:
            return None
        _, mat, pos = self._memory_snapshot()
        if mat is None:
            return None
        v = np.asarray(vec, dtype=np.float32)
        if not v.size or mat.shape[1] != v.shape[0]:
            return None
        qn = float(np.linalg.norm(v))
        if qn < 1e-9:
            return None
        sims = mat @ (v / qn)
        return {mid: float(sims[i]) for mid, i in pos.items()}

    # ---------- 检索 ----------

    def _keyword_scores(self, query: str, rows: list[dict]) -> list[tuple[float, dict]]:
        q = (query or "").strip().lower()
        if not q:
            return []
        qgrams = bigrams(q)
        qchars = {ch for ch in q if not ch.isspace()}
        scored: list[tuple[float, dict]] = []
        for m in rows:
            text = (m.get("content") or "").lower()
            if not text:
                continue
            overlap = len(qgrams & bigrams(text))
            hits = len(qchars & set(text))
            if not overlap and hits < 2:
                continue
            score = max(
                overlap / max(1, len(qgrams)),
                hits / max(1, len(qchars)) * 0.6,
            )
            scored.append((score, m))
        return scored

    @staticmethod
    def _visible(row: dict, session_id: str | None) -> bool:
        """会话作用域过滤：session_id=None 看整本台账；否则全局条目处处可见、
        会话条目只在来源会话（source_session 优先，退回 session_id）里可见。"""
        if session_id is None:
            return True
        from ggbot.core.storage_meta import MEMORY_SCOPE_SESSION
        if (row.get("scope") or "global") != MEMORY_SCOPE_SESSION:
            return True
        return (row.get("source_session") or row.get("session_id")) == session_id

    @staticmethod
    def _result(m: dict, score: float) -> dict:
        return {
            "id": m["id"],
            "content": m["content"],
            "kind": m.get("type") or "profile",
            "subject": m.get("subject") or "",
            "subject_id": m.get("subject_id") or "",
            "session_id": m["session_id"],
            "source_session": m.get("source_session") or m.get("session_id"),
            "source_msg_id": m.get("source_msg_id") or "",
            "score": round(score, 4),
            "ts": m["ts"],
        }

    @staticmethod
    def _collapse_profiles(hits: list[dict]) -> list[dict]:
        """同一份 profile 只留最新一条：旧说法不再和当前状态一起返回。

        没有稳定 id 的 profile 不参与收敛（同名也可能是两个人）。
        """
        latest: dict[str, dict] = {}
        out: list[dict] = []
        for h in hits:
            # 只有锚定了稳定 id 的 profile 才收敛；没有 id 的同名条目可能是两个人，不能替用户猜
            if h["kind"] != "profile" or not h.get("subject_id"):
                out.append(h)
                continue
            key = f"id:{h['subject_id']}"
            old = latest.get(key)
            if old is None or (h.get("ts") or "") >= (old.get("ts") or ""):
                latest[key] = h
        out.extend(latest.values())
        out.sort(key=lambda h: (-h["score"], h.get("ts") or ""))
        return out

    def search(self, query: str, k: int = 5,
               min_score: float | None = None, session_id: str | None = None) -> list[dict]:
        """检索记忆：向量与关键词混合召回，profile 按 subject 收敛到最新一条。

        按会话隔离：给了 session_id 就只召回该会话可见的记忆——全局条目（无来源会话）处处可见，
        会话条目只在来源会话里可见；session_id=None（CLI/面板浏览整本台账）才不过滤。
        没配 embedding 或向量接口失败时退回关键词，不会因为一条向量都没有就返回空。
        检索只读，不改任何计数。
        """
        all_rows, mat, pos = self._memory_snapshot()
        rows = [r for r in all_rows if self._visible(r, session_id)]
        candidates = rows
        kw_scores = {m["id"]: s for s, m in self._keyword_scores(query, candidates)}
        scored: list[tuple[float, dict]] = []
        vector_used = False
        if self.enabled:
            if any(r["id"] in pos for r in candidates):
                try:
                    q = self.embed(query).astype(np.float32)
                except Exception as e:  # noqa: BLE001
                    logger.warning("查询嵌入失败，本次退回关键词检索: %s", e)
                    q = None
                if q is not None and mat is not None and mat.shape[1] == q.shape[0]:
                    qn = float(np.linalg.norm(q))
                    sims = ((mat @ q) / qn if qn >= 1e-9
                            else np.zeros(len(pos), dtype=np.float32))
                    vector_used = True
                    for m in candidates:
                        kw = kw_scores.get(m["id"], 0.0)
                        p = pos.get(m["id"])
                        if p is not None:
                            sim = float(sims[p])
                            # 向量命中为主，关键词强命中可把一条近似条目拉回来
                            score = max(sim, kw * 0.8)
                            cut = min_score
                        else:
                            # 没有向量的旧条目/关键词模式写入的条目也要参与召回
                            score = kw
                            cut = min_score * 0.6 if min_score is not None else None
                        # 零相关不进结果：min_score=None 时若不设这道闸，没向量的行会以 0 分占满 k 个名额
                        if score <= 0:
                            continue
                        if cut is not None and score < cut:
                            continue
                        scored.append((score, m))
        if not vector_used:
            # 纯关键词模式不套向量阈值：二元组重合度天然偏低，套 0.35 会把旧条目全滤掉
            for m in candidates:
                score = kw_scores.get(m["id"])
                if score is not None:
                    scored.append((score, m))
        # 同分按更新时间新的在前：先按时间排一遍，再按分数稳定排序
        scored.sort(key=lambda x: x[1].get("ts") or "", reverse=True)
        scored.sort(key=lambda x: -x[0])
        return self._collapse_profiles(
            [self._result(m, s) for s, m in scored])[:max(0, k)]