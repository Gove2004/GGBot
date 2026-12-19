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

# 兼容既有导入面：调用方仍从 ggbot.llm.memory 取这些名字
from ggbot.llm.memory_types import KIND_LABELS, kind_of  # noqa: F401

from .rules import (  # noqa: F401
    CANDIDATE_K, CANDIDATE_SCORE, DEDUP_SCORE, META_LAST_WORK,
    SUBJECT_POOL, TIDY_BASE, TIDY_MIN, TIDY_PER, TS_FMT,
    WORK_INTERVAL_SEC, WORK_MAX_ATTEMPTS,
    _as_ts, _parse_ts, _tidy_threshold, bigrams, default_scope,
    is_expired, normalize_expires, subject_matches, tidy_threshold,
)
from .store import MemoryStore

__all__ = [
    "MemoryStore",
    "KIND_LABELS", "kind_of",
    "DEDUP_SCORE", "CANDIDATE_SCORE", "CANDIDATE_K", "SUBJECT_POOL",
    "TS_FMT", "TIDY_BASE", "TIDY_MIN", "TIDY_PER",
    "WORK_INTERVAL_SEC", "WORK_MAX_ATTEMPTS", "META_LAST_WORK",
    "tidy_threshold", "_tidy_threshold", "subject_matches", "default_scope",
    "bigrams", "normalize_expires", "is_expired",
]