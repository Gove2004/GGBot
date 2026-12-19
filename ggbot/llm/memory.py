"""长期记忆：结构化写入 + 向量检索 + 取代判定 + 限速队列与 LLM 合并。

两类记忆各有各的活法：
- `profile`（人物档案）：关于某个人的当前状态，同一份档案靠"新说法改写旧说法"滚动更新
- `event`（事件流水）：发生过的事，按时间追加；到期只认条目自己的 expires_at

写入不再直接爆发式落库：`commit` 只把事实记进 `memory_jobs` 队列，由后台 worker
每 60 秒最多处理一条——写入时做一次取代判定（LLM），合并时做一次综合（LLM），
避免短时间内打爆服务商 RPM。近似重复合并阈值随记忆条数放宽，且合并结果由 LLM 综合，
不再做正文拼接；没有容量上限、命中强化与到期淡出。

- 嵌入走云端 OpenAI 兼容接口（POST /embeddings），无本地模型依赖；向量存 SQLite（float32 BLOB）
- 未配置 embedding 时自动降级为关键词检索与关键词去重，不影响机器人启动
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta

import numpy as np

from ggbot.core.storage_meta import (
    MEMORY_SCOPE_GLOBAL, MEMORY_SCOPE_SESSION, split_subject_label, subject_key,
)
from ggbot.llm.memory_types import KIND_LABELS, kind_of
from ggbot.llm.providers import build_embedding_provider

logger = logging.getLogger("ggbot.memory")

DEDUP_SCORE = 0.95        # 没走取代判定时：余弦到这一步才算同一条
CANDIDATE_SCORE = 0.55    # 取代判定的候选门槛：够得着的旧条目才拿给模型看
CANDIDATE_K = 5           # 每条新事实最多带几张向量近邻进判定
SUBJECT_POOL = 8          # 同一个人的档案最多带几张进判定

TS_FMT = "%Y-%m-%d %H:%M:%S"

# 合并（近似重复）阈值：记忆越多越宽松。条数一多，同一件事的不同说法很难再撞上 0.95，
# 固定阈值只会让合并越来越无效；按规模放宽，最低降到 TIDY_MIN，防止误合不相干条目。
# 真正合并前还有一次 LLM 判断，阈值可以放得比原来更宽。
TIDY_BASE = 0.95
TIDY_MIN = 0.80
TIDY_PER = 50  # 每多 50 条放宽 0.01

# 记忆队列 worker：每 60 秒最多处理一条（写入或合并），避免 RPM 爆发。
WORK_INTERVAL_SEC = 60
WORK_MAX_ATTEMPTS = 3
META_LAST_WORK = "memory_worker_last_ts"


def _tidy_threshold(count: int) -> float:
    return max(TIDY_MIN, TIDY_BASE - (count // TIDY_PER) * 0.01)


def subject_matches(new_id: str | None, new_name: str | None, row: dict) -> bool:
    """写入去重时的「同一个人」判定。

    只要任意一边有稳定 id，就必须 id 相等；两边都没 id 一律不自动合并。
    于是「同名不同 id」永远不会自动合并，旧数据里没法锚定 id 的同名条目也不会
    被新来的已锚定条目改掉。
    """
    old_id = (row.get("subject_id") or "").strip() or None
    if new_id or old_id:
        return bool(new_id) and new_id == old_id
    # 两边都没有稳定 id：同名也可能是两个人，按「不自动合并」处理
    return False


def default_scope(kind: str, source_session: str | None) -> str:
    """profile 是全局档案；event 有来源会话就只在该会话里默认可见。"""
    if kind == "profile" or not source_session:
        return MEMORY_SCOPE_GLOBAL
    return MEMORY_SCOPE_SESSION


def bigrams(text: str) -> set[str]:
    s = "".join(ch for ch in text if not ch.isspace())
    if len(s) < 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


_TS_RE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})"
    r"(?: (?P<time>\d{2}:\d{2})"
    r"(?::(?P<sec>\d{2})(?:\.(?P<frac>\d{1,6}))?)?)?$"
)


def _parse_ts(value) -> datetime | None:
    """认 3 种写法：带秒、不带秒、只有日期；认不出返回 None。

    以前用 `s[:width]` 去匹配前缀，"2026-11-20 10" 会被当成日期、"08:30:5" 会被
    当成 08:30:00——半截时间静默变成另一个时刻，比报错更难查。这里先整串校验，
    多一个字符、少一位秒都直接判非法。
    """
    s = str(value or "").strip().replace("T", " ")
    if not s:
        return None
    m = _TS_RE.fullmatch(s)
    if not m:
        return None
    try:
        if m.group("time") is None:
            return datetime.strptime(s, "%Y-%m-%d")
        if m.group("sec") is None:
            return datetime.strptime(s, "%Y-%m-%d %H:%M")
        if m.group("frac") is None:
            return datetime.strptime(s, TS_FMT)
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S.%f")
    except ValueError:
        return None


def _as_ts(value) -> datetime | None:
    """库里的时间字符串 → datetime；空值或畸形按「没有这个时间」处理。

    只有日期的旧写法按当天最后一秒算，与 normalize_expires 的写入口径保持一致，
    否则 `2026-11-20` 会被读成当天 00:00，刚写进去就已经过期。
    """
    s = str(value or "").strip().replace("T", " ")
    if not s:
        return None
    dt = _parse_ts(s)
    if dt is not None and len(s) <= 10:
        dt = dt.replace(hour=23, minute=59, second=59)
    return dt


def normalize_expires(value) -> str | None:
    """到期时间归一：只给日期按当天最后一秒算，空值归 None（不过期）。

    写入路径（工具/面板/CLI/归档）都过这里，否则 `2026-11-20` 这种只有日期的写法
    `_as_ts` 认不出来，到期会变成"永不到期"。认不出来的写法直接抛 ValueError：
    写入侧宁可让调用方看到错误，也不能收下一条永远不会到期的记忆。
    """
    s = str(value or "").strip().replace("T", " ")
    if not s:
        return None
    dt = _parse_ts(s)
    if dt is None:
        raise ValueError(f"到期时间认不出来：{s}（要 YYYY-MM-DD 或 YYYY-MM-DD HH:MM[:SS]）")
    if len(s) <= 10:
        dt = dt.replace(hour=23, minute=59, second=59)
    return dt.strftime(TS_FMT)


def is_expired(row: dict, now: datetime | None = None) -> bool:
    """到期作废：约定与近况写进去时就带了截止日期。"""
    exp = _as_ts(row.get("expires_at"))
    return exp is not None and exp < (now or datetime.now())


class MemoryStore:
    def __init__(self, cfg, storage, llm=None, embedding=None):
        self.cfg = cfg
        self.storage = storage
        self.llm = llm
        self._embedding = embedding or build_embedding_provider(cfg.embedding)
        self.model = self._embedding.model
        self.base_url = self._embedding.base_url
        self.batch_size = self._embedding.batch_size
        self.enabled = self._embedding.enabled
        self.client = self._embedding.client
        # 取代判定累计触发次数：只作观测（日志里报频次），不参与任何门控
        self._reconcile_runs = 0
        # 队列处理串行锁：web/CLI/后台线程同时调 run_due 也只处理一条
        self._work_lock = threading.Lock()
        self._worker_stop = threading.Event()
        self._worker_thread: threading.Thread | None = None
        # 进程内向量矩阵缓存：storage 的 memory_revision 变了才重建（见 _memory_snapshot）
        self._vec_lock = threading.Lock()
        self._vec_rev = -1
        self._vec_rows: list[dict] = []
        self._vec_ids: list[str] = []
        self._vec_mat: np.ndarray | None = None
        self._vec_pos: dict[str, int] = {}
        if not self.enabled:
            logger.info("embedding 未启用，长期记忆使用关键词检索")

    @property
    def m(self) -> dict:
        """取代判定的参数，每次现读（面板改完不用重启）。"""
        return self.cfg.memory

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
            "expires_at": m.get("expires_at"),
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
               min_score: float | None = None) -> list[dict]:
        """检索记忆：向量与关键词混合召回，profile 按 subject 收敛到最新一条。

        记忆只有一本台账：不再按会话/来源过滤，从哪个群学的、在哪个群问，查到的都是同一批。
        没配 embedding 或向量接口失败时退回关键词，不会因为一条向量都没有就返回空。
        检索只读，不改任何计数。
        """
        all_rows, mat, pos = self._memory_snapshot()
        rows = [r for r in all_rows if not is_expired(r)]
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

    def _nearest(self, vec: np.ndarray, kind: str, subject: str | None,
                 session_id: str | None, min_score: float,
                 rows: list[dict] | None = None,
                 subject_id: str | None = None) -> tuple[dict, float] | None:
        """同类同归属里最相似的一条（写入去重用）。

        profile 按稳定 id 跨群归并；同名但 id 不同的两条永远不合并。匿名事件仍按会话隔离去重。
        """
        if subject is None and session_id is None:
            return None
        qn = float(np.linalg.norm(vec))
        best: tuple[dict, float] | None = None
        pool = rows if rows is not None else self.storage.get_all_memories()
        need = max(min_score, DEDUP_SCORE) if kind == "profile" else min_score
        for m in pool:
            if (m.get("type") or "profile") != kind:
                continue
            if kind == "event" and session_id:
                msid = m.get("source_session") or m.get("session_id")
                if msid != session_id:
                    continue
            if subject is None:
                if (m.get("session_id") or None) != (session_id or None):
                    continue
                if m.get("subject"):
                    continue
            elif not subject_matches(subject_id, subject, m):
                continue
            blob = m.get("embedding")
            if not blob:
                continue
            sim = self._score(vec, qn, np.frombuffer(blob, dtype=np.float32))
            if sim >= need and (best is None or sim > best[1]):
                best = (m, sim)
        return best

    def _text_near(self, content: str, kind: str, subject: str | None,
                   session_id: str | None, rows: list[dict],
                   thr: float, subject_id: str | None = None) -> tuple[dict, float] | None:
        """关键词模式下的"同一条"判定：同作用域同类同归属里 bigram 包含度 ≥ thr 的最相似一条。

        没配向量时原来写入完全不去重、合并直接跳过，重复只增不减；包含度用较小集合做分母，
        "小明喜欢喝奶茶" 与 "小明喜欢喝奶茶，尤其冰的" 算同一条的新说法。归属同样先看稳定 id。
        """
        grams = bigrams(content)
        if not grams:
            return None
        best: tuple[dict, float] | None = None
        for m in rows:
            if (m.get("type") or "profile") != kind:
                continue
            if kind == "event" and session_id:
                msid = m.get("source_session") or m.get("session_id")
                if msid != session_id:
                    continue
            if subject is None:
                if (m.get("session_id") or None) != (session_id or None):
                    continue
                if m.get("subject"):
                    continue
            elif not subject_matches(subject_id, subject, m):
                continue
            g = bigrams(m.get("content") or "")
            if not g:
                continue
            sim = len(grams & g) / min(len(grams), len(g))
            if sim >= thr and (best is None or sim > best[1]):
                best = (m, sim)
        return best

    # ---------- 写入 ----------

    def add(self, content: str, kind: str = "profile",
            session_id: str | None = None, subject: str | None = None,
            expires_at: str | None = None, source_msg_id: str | None = None,
            scope: str | None = None) -> str:
        """直写一条记忆（低层同步接口，不走队列与取代判定）：同类同归属里余弦 ≥0.95 视为同一条，改写而不是新增。

        subject 里有 `#id` 会解析成稳定 subject_id；同名不同 id 不会互相改写。
        运行期写入统一走 `commit` 入队，本方法留给内部构造与测试。
        """
        kind = kind_of(kind)
        display, subject_id = self.storage.resolve_subject(subject, session_id)
        content = (content or "").strip()
        expires_at = normalize_expires(expires_at)
        scope = MEMORY_SCOPE_GLOBAL if kind == "profile" else (
            scope or default_scope(kind, session_id))
        if not self.enabled:
            dup = self._text_near(content, kind, display, session_id,
                                  self.storage.get_all_memories(), DEDUP_SCORE, subject_id)
            if dup is not None:
                m, sim = dup
                self.storage.update_memory(
                    m["id"], content=content, embedding=b"",
                )
                logger.info("记忆去重（关键词包含度 %.3f），改写既有条目 %s", sim, m["id"])
                return m["id"]
            return self.storage.add_memory(
                session_id, content, kind, None, display, expires_at,
                subject_id=subject_id, source_session=session_id,
                source_msg_id=source_msg_id, scope=scope)
        vec = self.embed(content).astype(np.float32)
        dup = self._nearest(vec, kind, display, session_id, DEDUP_SCORE,
                            subject_id=subject_id)
        if dup is not None:
            m, sim = dup
            self.storage.update_memory(
                m["id"], content=content, embedding=vec.tobytes(),
            )
            logger.info("记忆去重（相似度 %.3f），改写既有条目 %s", sim, m["id"])
            return m["id"]
        return self.storage.add_memory(
            session_id, content, kind, vec.tobytes(), display, expires_at,
            subject_id=subject_id, source_session=session_id,
            source_msg_id=source_msg_id, scope=scope)

    def _candidates(self, fact: dict, vec, rows: list[dict]) -> list[dict]:
        """一条新事实的相关旧条目：整本台账里的向量近邻 + 同一个人最近的档案/事件。

        同 subject 按时间倒序取：档案是滚动更新的，拿库序前几条会把旧状态送给模型、
        最新那条反而看不到，于是"新说法改写旧说法"改不到点子上，重复越攒越多。
        """
        subject = fact.get("subject")
        subject_id = fact.get("subject_id")
        same_subject = sorted(
            (r for r in rows if subject and subject_matches(subject_id, subject, r)),
            key=lambda r: r.get("ts") or "", reverse=True)[:SUBJECT_POOL]
        if vec is not None:
            qn = float(np.linalg.norm(vec))
            scored = []
            for m in rows:
                if not m.get("embedding"):
                    continue
                sim = self._score(vec, qn, np.frombuffer(m["embedding"], dtype=np.float32))
                if sim >= CANDIDATE_SCORE:
                    scored.append((sim, m))
            scored.sort(key=lambda x: -x[0])
            near = [m for _, m in scored[:CANDIDATE_K]]
        else:
            near = [m for _, m in self._keyword_scores(fact["content"], rows)[:CANDIDATE_K]]
        seen, out = set(), []
        for m in same_subject + near:
            if m["id"] not in seen:
                seen.add(m["id"])
                out.append(m)
        return out

    def _reconcile(self, facts: list[dict], pools: list[list[dict]]) -> dict[int, dict] | None:
        """一批一次判定：把新事实与各自看到的旧条目交给 LLM，回来一套处置。"""
        if self.llm is None:
            return None
        olds: dict[int, dict] = {}
        number_of: dict[str, int] = {}
        for pool in pools:
            for m in pool:
                if m["id"] not in number_of:
                    n = len(olds) + 1
                    olds[n] = m
                    number_of[m["id"]] = n
        if not olds:
            return None
        items = [{"i": i + 1, "content": f["content"], "kind": f["kind"],
                  "subject": f.get("subject") or ""}
                 for i, f in enumerate(facts)]
        old_items = [{"n": n, "content": o["content"], "kind": o.get("type") or "profile",
                      "subject": o.get("subject") or ""} for n, o in sorted(olds.items())]
        try:
            verdicts = self.llm.reconcile_memories(items, old_items)
        except Exception as e:  # noqa: BLE001
            logger.warning("记忆取代判定失败，退回直写: %s", e)
            return None
        out: dict[int, dict] = {}
        for v in verdicts:
            if not isinstance(v, dict):
                continue
            try:
                i = int(v.get("i")) - 1
            except (TypeError, ValueError):
                continue
            if not 0 <= i < len(facts):
                continue
            # target 是模型给的旧条目编号：非数字（"abc"、true、"旧1"）一律当没给，
            # 不能把 int() 的 ValueError 抛到外面——那会让这条记忆彻底写不进去。
            try:
                target = int(v.get("target")) if v.get("target") not in (None, "") else None
            except (TypeError, ValueError):
                target = None
            retire = []
            for n in v.get("retire") or []:
                try:
                    if int(n) in olds:
                        retire.append(olds[int(n)]["id"])
                except (TypeError, ValueError):
                    continue
            out[i] = {
                "action": str(v.get("action") or "new"),
                "target_id": olds[target]["id"] if target in olds else None,
                "content": str(v.get("content") or "").strip(),
                "retire": retire,
            }
        return out

    def _prepare_facts(self, facts: list[dict], session_id: str | None = None) -> list[dict]:
        prepared: list[dict] = []
        for f in facts:
            content = str(f.get("content") or "").strip()
            if not content:
                continue
            kind = kind_of(f.get("kind"))
            try:
                expires = normalize_expires(f.get("expires_at"))
            except ValueError as e:
                # 模型顺手编的日期不该拖垮整批写入：丢掉这个到期时间，其余照常落库
                logger.warning("记忆到期时间不合规，按不过期处理: %s", e)
                expires = None
            if not expires and f.get("expires_in_days"):
                try:
                    days = int(f["expires_in_days"])
                except (TypeError, ValueError):
                    days = 0
                if days > 0:
                    expires = (datetime.now() + timedelta(days=days)).strftime(TS_FMT)
            raw_session = f.get("session_id") or session_id
            display, subject_id = self.storage.resolve_subject(f.get("subject"), raw_session)
            if f.get("subject_id"):
                subject_id = str(f["subject_id"])
            source_session = f.get("source_session") or raw_session
            prepared.append({
                "content": content,
                "kind": kind,
                "subject": subject_key(display),
                "subject_id": subject_id,
                "session_id": raw_session,
                "source_session": source_session,
                "source_msg_id": f.get("source_msg_id"),
                "scope": (MEMORY_SCOPE_GLOBAL if kind == "profile" else
                          (f.get("scope") or default_scope(kind, source_session))),
                "expires_at": expires,
            })
        return prepared

    def commit(self, facts: list[dict], session_id: str | None = None) -> dict:
        """把一批新记忆记进限速队列；真正的写入（取代判定 + 落库）由 worker 每分钟处理一条。

        facts 每项 {content, kind, subject, expires_at}。返回 queued 为本次入队条数，
        written/updated/dropped/retired 是同步执行口径的占位（入队时均为 0）。
        """
        prepared = self._prepare_facts(facts, session_id)
        if not prepared:
            return {"queued": 0, "written": 0, "updated": 0, "dropped": 0, "retired": 0}
        queued = 0
        for f in prepared:
            if self.storage.enqueue_memory_job("write", f) is not None:
                queued += 1
        pending = self.storage.memory_job_pending_count()
        if queued:
            logger.info("记忆入队 %d 条（待处理 %d 条）", queued, pending)
        return {"queued": queued, "written": 0, "updated": 0, "dropped": 0, "retired": 0}

    def _commit_now(self, prepared: list[dict]) -> dict:
        """同步执行一批已整理好的事实（只由 worker 的写入任务调用）。"""
        vecs = None
        if self.enabled:
            try:
                vecs = self.embed_many([f["content"] for f in prepared])
            except Exception as e:  # noqa: BLE001
                logger.warning("新记忆嵌入失败，退回关键词候选: %s", e)
        now = datetime.now()
        rows = [r for r in self.storage.get_all_memories() if not is_expired(r, now)]
        pools = [self._candidates(f, vecs[i] if vecs else None, rows)
                 for i, f in enumerate(prepared)]
        verdicts = None
        if any(pools) and self.m["reconcile"]:
            # 观测埋点（不改门控）：触发频次 / 候选规模 / 判定分布，供评估取代判定值不值
            self._reconcile_runs = getattr(self, "_reconcile_runs", 0) + 1
            logger.debug("记忆取代判定触发（累计第 %d 次）: 新事实 %d 条 · 候选旧条目 %d 条",
                         self._reconcile_runs, len(prepared), sum(len(p) for p in pools))
            try:
                verdicts = self._reconcile(prepared, pools)
            except Exception as e:  # noqa: BLE001 - 判定坏了只退回直写，不能拖垮落库
                logger.warning("记忆取代判定结果不可用，退回直写: %s", e)
                verdicts = None
            if verdicts is not None:
                dist: dict[str, int] = {}
                for v in verdicts.values():
                    act = v.get("action") or "new"
                    dist[act] = dist.get(act, 0) + 1
                logger.debug("记忆取代判定分布: %s（覆盖 %d/%d 条）",
                             " · ".join(f"{k} {n}" for k, n in sorted(dist.items())) or "无",
                             len(verdicts), len(prepared))

        written = updated = dropped = 0
        retire_ids: list[str] = []
        rows_by_id = {r["id"]: r for r in rows}
        for i, f in enumerate(prepared):
            v = (verdicts or {}).get(i) or {}
            action = v.get("action") or "new"
            # retire 只能落在本条的候选池里，且必须和本条是同一个人/同一会话：
            # 模型编出来的 id、或向量相近的别人，都不允许被作废
            pool = {r["id"]: r for r in (pools[i] if i < len(pools) else [])}
            for rid in v.get("retire") or []:
                row = pool.get(rid)
                if not row:
                    continue
                if f["subject"]:
                    same = subject_matches(f["subject_id"], f["subject"], row)
                    if not same and not f["subject_id"] and not row.get("subject_id"):
                        # 旧数据没有稳定 id：显式作废仍允许按同名，但必须同来源会话，
                        # 否则 A 群的小明会把 B 群另一个小明的旧条目作废
                        same = ((f["subject"] == (row.get("subject") or ""))
                                and (row.get("source_session") or row.get("session_id"))
                                == (f["source_session"] or f["session_id"]))
                    if same:
                        retire_ids.append(rid)
                elif (row.get("source_session") or row.get("session_id")) == (
                        f["source_session"] or f["session_id"]):
                    retire_ids.append(rid)
                else:
                    logger.warning("记忆作废目标身份不匹配，忽略: %s", rid)
            target_id = v.get("target_id")
            target_row = rows_by_id.get(target_id) if target_id else None
            # 模型偶尔会把 update 指到向量相近的另一个人身上：身份对不上就绝不允许改写
            if target_row:
                fid = f["subject_id"] or None
                tid = target_row.get("subject_id") or None
                if fid or tid:
                    same_person = (fid == tid)
                elif f["kind"] == "profile":
                    # 两边都没有稳定 id：只有同来源会话的同名档案才允许改写，别群同名的人不能碰
                    same_person = ((f["subject"] or "") == (target_row.get("subject") or "")
                                   and (target_row.get("source_session")
                                        or target_row.get("session_id"))
                                   == (f["source_session"] or f["session_id"]))
                else:
                    # event 候选池已按来源会话筛过，同类同会话即可
                    same_person = True
                if not same_person:
                    logger.warning(
                        "记忆取代目标身份不匹配，改按新增写入: subject_id=%s/%s · 来源会话=%s/%s",
                        fid, tid, f["source_session"] or f["session_id"],
                        target_row.get("source_session") or target_row.get("session_id"))
                    target_id = None
            content = v.get("content") or f["content"]
            if action == "drop":
                dropped += 1
                continue
            if action == "update" and target_id:
                # 改写必须把新事实的归属与到期一起带过去：只换正文会留下旧条目的
                # subject/到期，改完仍按旧截止日期被清掉，或继续挂在别人名下。
                # 但“新事实没提到期”不等于“取消到期”：只有真的给了新日期才覆盖，
                # 否则保留旧截止时间，避免补充内容把还有效的约束提前清掉。
                extra = {"expires_at": f["expires_at"]} if f["expires_at"] else {}
                ident = ({"subject": f["subject"], "subject_id": f["subject_id"],
                          "subject_id_set": True} if f["subject"] is not None else {})
                self.update(target_id, content,
                            scope=f["scope"], source_session=f["source_session"],
                            source_msg_id=f["source_msg_id"], **ident, **extra)
                updated += 1
                continue
            vec = vecs[i] if vecs else None
            if vec is not None:
                dup = self._nearest(vec.astype(np.float32), f["kind"], f["subject"],
                                   f["session_id"], DEDUP_SCORE, rows,
                                   subject_id=f["subject_id"])
            else:
                dup = self._text_near(content, f["kind"], f["subject"],
                                      f["session_id"], rows, DEDUP_SCORE,
                                      subject_id=f["subject_id"])
            if dup is not None:
                extra = {"expires_at": f["expires_at"]} if f["expires_at"] else {}
                ident = ({"subject": f["subject"], "subject_id": f["subject_id"],
                          "subject_id_set": True} if f["subject"] is not None else {})
                self.update(dup[0]["id"], content,
                            scope=f["scope"], source_session=f["source_session"],
                            source_msg_id=f["source_msg_id"], **ident, **extra)
                updated += 1
                continue
            self.storage.add_memory(
                f["session_id"], content, f["kind"],
                vec.astype(np.float32).tobytes() if vec is not None else None,
                f["subject"], f["expires_at"], subject_id=f["subject_id"],
                source_session=f["source_session"], source_msg_id=f["source_msg_id"],
                scope=f["scope"])
            written += 1

        if retire_ids:
            self.storage.delete_memories(sorted(set(retire_ids)))
            logger.info("记忆取代：作废被推翻的旧条目 %d 条", len(set(retire_ids)))
        return {"written": written, "updated": updated, "dropped": dropped,
                "retired": len(set(retire_ids))}

    def update(self, memory_id: str, content: str | None = None,
               subject: str | None = None, kind: str | None = None,
               expires_at: str | None = None, subject_id: str | None = None,
               subject_id_set: bool = False, scope: str | None = None,
               source_session: str | None = None,
               source_msg_id: str | None = None) -> bool:
        """编辑记忆（改内容会重新向量化），条目不存在返回 False。

        expires_at 传空串表示"取消到期"；subject 传空串表示"不归属于某个人"。
        改 subject 时会重新解析稳定 id；只改正文不会动身份与来源。
        """
        old = self.storage.get_memory(memory_id)
        if not old:
            return False
        vec = None
        if content is not None:
            content = content.strip()
            if not content:
                raise ValueError("记忆内容不能为空")
            # 未启用 embedding 时清空旧向量，避免内容与向量不一致
            vec = self.embed(content).astype(np.float32) if self.enabled else b""
        # None = 不动到期时间；给了值就归一，清空要保留成假值（""）传给存储层
        if expires_at is not None:
            expires_at = normalize_expires(expires_at) or ""
        if subject is not None and not subject_id_set:
            display, resolved = self.storage.resolve_subject(subject)
            if not resolved and subject_key(display) == subject_key(old.get("subject")):
                # 改的只是展示名写法/大小写且解析不出新 id：保留原身份，别把档案拆成两份
                resolved = old.get("subject_id") or None
            subject, subject_id = display, resolved
            subject_id_set = True
        elif (subject_id_set and not subject_id and subject is not None
              and subject_key(subject) == subject_key(old.get("subject"))):
            # 正文更新时解析不出 id，但归属名没变：沿用原身份
            subject_id = old.get("subject_id") or None
        self.storage.update_memory(
            memory_id,
            content=content,
            embedding=vec.tobytes() if isinstance(vec, np.ndarray) else vec,
            subject=subject,
            type_=kind,
            expires_at=expires_at,
            subject_id=subject_id,
            subject_id_set=subject_id_set,
            scope=scope,
            source_session=source_session,
            source_msg_id=source_msg_id,
        )
        return True

    # ---------- 相似合并（扫描 / 预览 / LLM 合并任务） ----------

    @staticmethod
    def _merge_scope(row: dict) -> tuple:
        """合并只在同一条语义范围内做。

        profile 按稳定 id 分组（没 id 才退回名字），同名不同 id 不会被合并；
        session 作用域的事件按来源会话分组，global 事件才按全局名字/行分组。
        """
        kind = row.get("type") or "profile"
        subject = str(row.get("subject") or "").strip()
        subject_id = str(row.get("subject_id") or "").strip()
        sid = row.get("session_id") or row.get("source_session") or ""
        scope = row.get("scope") or MEMORY_SCOPE_GLOBAL
        if kind == "profile":
            # 有稳定 id 才跨群归并；没有 id 的同名档案可能是两个人，按行隔离
            if subject_id:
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

    def _similar_clusters(self, rows: list[dict], threshold: float | None,
                          now: datetime | None = None) -> tuple[float, list[list[dict]]]:
        """找出「相似到可以合并」的条目簇（面板预览与自动合并同一口径）。

        只在 `_merge_scope` 分出的组内比较：profile 必须有同一个稳定 id，
        session 事件必须在同一来源会话，避免把不同人的相似句子抹成一条。
        阈值随总条数放宽，且对所有类别一视同仁（不再给 profile 夹 0.95 下限）。
        返回（实际阈值, 簇列表）；簇内按写入时间从新到旧排。
        """
        vec_rows = [r for r in rows if r.get("embedding")] if self.enabled else list(rows)
        thr = threshold if threshold is not None else _tidy_threshold(len(rows))
        groups: dict[tuple, list[dict]] = {}
        for r in vec_rows:
            groups.setdefault(self._merge_scope(r), []).append(r)
        clusters: list[list[dict]] = []
        for group in groups.values():
            n = len(group)
            if n < 2:
                continue
            cut = thr
            sims = [[0.0] * n for _ in range(n)]
            if self.enabled:
                mat = np.stack([np.frombuffer(r["embedding"], dtype=np.float32) for r in group])
                norms = np.linalg.norm(mat, axis=1)
                mat = mat / np.where(norms < 1e-9, 1.0, norms)[:, None]
                raw = mat @ mat.T
                for i in range(n):
                    for j in range(i + 1, n):
                        sims[i][j] = sims[j][i] = float(raw[i][j])
            else:
                grams = [bigrams(r.get("content") or "") for r in group]
                for i in range(n):
                    for j in range(i + 1, n):
                        if not grams[i] or not grams[j]:
                            continue
                        sim = len(grams[i] & grams[j]) / min(len(grams[i]), len(grams[j]))
                        sims[i][j] = sims[j][i] = sim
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
        rows = [r for r in self.storage.get_all_memories() if not is_expired(r, now)]
        thr, clusters = self._similar_clusters(rows, threshold, now)
        out = []
        for cluster in clusters:
            pairs = []
            for i in range(len(cluster)):
                for j in range(i + 1, len(cluster)):
                    a, b = cluster[i], cluster[j]
                    if self.enabled and a.get("embedding") and b.get("embedding"):
                        va = np.frombuffer(a["embedding"], dtype=np.float32)
                        vb = np.frombuffer(b["embedding"], dtype=np.float32)
                        sim = self._score(va, float(np.linalg.norm(va)), vb)
                    else:
                        ga, gb = bigrams(a.get("content") or ""), bigrams(b.get("content") or "")
                        sim = len(ga & gb) / min(len(ga), len(gb)) if ga and gb else 0.0
                    pairs.append(sim)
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
        """扫描相似簇并写成合并任务；真正合并由 worker 每分钟调一次 LLM 完成一条。"""
        now = datetime.now()
        rows = [r for r in self.storage.get_all_memories() if not is_expired(r, now)]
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
        }

    def _merge_cluster_job(self, payload: dict) -> dict:
        """执行一条合并任务：请 LLM 把簇内条目综合成一条，写回并删掉其余条目。"""
        ids = [str(i) for i in payload.get("ids") or []]
        now = datetime.now()
        rows = []
        for mid in ids:
            r = self.storage.get_memory(mid)
            if r and not is_expired(r, now):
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

    # ---------- 限速队列 worker ----------

    def queue_stats(self) -> dict:
        stats = self.storage.memory_job_stats()
        raw = self.storage.get_meta(META_LAST_WORK)
        last_at = None
        try:
            last_at = int(float(raw)) if raw else None
        except (TypeError, ValueError):
            last_at = None
        return {
            "pending": int(stats.get("pending", 0)),
            "failed": int(stats.get("failed", 0)),
            "last_at": last_at,
            "interval_sec": WORK_INTERVAL_SEC,
        }

    def _worker_lock(self) -> threading.Lock:
        lock = getattr(self, "_work_lock", None)
        if lock is None:
            lock = self._work_lock = threading.Lock()
        return lock

    def run_due(self, now: float | None = None) -> dict | None:
        """若距离上次处理已满 60 秒且队列有待办，处理队首一条；否则返回 None。"""
        with self._worker_lock():
            if self.storage.memory_job_pending_count() <= 0:
                return None
            ts = float(time.time() if now is None else now)
            raw = self.storage.get_meta(META_LAST_WORK)
            try:
                last = float(raw) if raw else 0.0
            except (TypeError, ValueError):
                last = 0.0
            if last and 0 <= ts - last < WORK_INTERVAL_SEC:
                return None
            job = self.storage.next_memory_job()
            if not job:
                return None
            self.storage.set_meta(META_LAST_WORK, str(ts))
            job_id = int(job["id"])
            kind = str(job.get("kind") or "")
            attempts = int(job.get("attempts") or 0)
            try:
                payload = json.loads(job.get("payload") or "{}")
                if kind == "write":
                    res = self._commit_now([payload])
                    self.storage.update_memory_job(job_id, "done", attempts, None)
                    pending = self.storage.memory_job_pending_count()
                    logger.info(
                        "记忆队列写入：新增 %d · 改写 %d · 不写 %d · 作废 %d（队列剩 %d）",
                        res["written"], res["updated"], res["dropped"], res["retired"], pending)
                    if res["written"] or res["updated"] or res["retired"]:
                        try:
                            self.enqueue_similar_merges()
                        except Exception as e:  # noqa: BLE001
                            logger.warning("记忆相似合并扫描失败: %s", e)
                    res.update({"kind": "write", "job_id": job_id, "status": "done"})
                    return res
                if kind == "merge":
                    res = self._merge_cluster_job(payload)
                    status = str(res.pop("status", "done"))
                    if status == "skipped":
                        self.storage.update_memory_job(
                            job_id, "skipped", attempts, str(res.get("reason") or ""))
                        logger.info("记忆合并跳过: %s", res.get("reason") or "")
                    else:
                        self.storage.update_memory_job(job_id, "done", attempts, None)
                    res.update({"kind": "merge", "job_id": job_id, "status": status})
                    return res
                raise RuntimeError(f"未知记忆任务类型: {kind}")
            except Exception as e:  # noqa: BLE001
                attempts += 1
                status = "failed" if attempts >= WORK_MAX_ATTEMPTS else "pending"
                self.storage.update_memory_job(job_id, status, attempts, str(e)[:300])
                logger.warning("记忆任务执行失败（%s #%d 第 %d 次）: %s",
                               kind or "?", job_id, attempts, e)
                return {"kind": kind, "job_id": job_id, "status": status,
                        "attempts": attempts, "error": str(e)}

    def start_worker(self, scan_on_start: bool = True) -> None:
        """启动后台线程：启动时扫描一次相似合并，之后每秒检查、每 60 秒最多处理一条。"""
        thread = getattr(self, "_worker_thread", None)
        if thread is not None and thread.is_alive():
            return
        stop = getattr(self, "_worker_stop", None)
        if stop is None:
            stop = self._worker_stop = threading.Event()
        stop.clear()

        def loop() -> None:
            if scan_on_start:
                try:
                    out = self.enqueue_similar_merges()
                    if out.get("queued"):
                        logger.info("记忆相似合并扫描：发现 %d 组，新入队 %d 组",
                                    out.get("groups", 0), out.get("queued", 0))
                except Exception as e:  # noqa: BLE001
                    logger.warning("记忆相似合并扫描失败: %s", e)
            while not stop.wait(1.0):
                try:
                    self.run_due()
                except Exception as e:  # noqa: BLE001
                    logger.warning("记忆队列 worker 异常: %s", e)

        self._worker_thread = threading.Thread(
            target=loop, name="ggbot-memory-worker", daemon=True)
        self._worker_thread.start()
        logger.info("记忆队列 worker 已启动（每 %d 秒最多处理一条）", WORK_INTERVAL_SEC)

    def stop_worker(self, timeout: float = 5.0) -> None:
        stop = getattr(self, "_worker_stop", None)
        thread = getattr(self, "_worker_thread", None)
        if stop is not None:
            stop.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._worker_thread = None

    # ---------- 面板 ----------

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