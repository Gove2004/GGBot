"""记忆领域的纯规则：常量、归属判定、相似度辅助。

这里不碰存储与网络，所有函数都是纯函数，供检索、写入、合并、队列各层共用。
记忆写入即永久，没有到期/过期一说；近似条目靠后台合并不断综合、模糊化。
"""

from __future__ import annotations

from ggbot.core.storage_meta import MEMORY_SCOPE_GLOBAL, MEMORY_SCOPE_SESSION

DEDUP_SCORE = 0.95        # 没走取代判定时：余弦到这一步才算同一条
CANDIDATE_SCORE = 0.55    # 取代判定的候选门槛：够得着的旧条目才拿给模型看
CANDIDATE_K = 5           # 每条新事实最多带几张向量近邻进判定
SUBJECT_POOL = 8          # 同一个人的档案最多带几张进判定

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
# 相似合并扫描降频：每次写入成功都全库扫一遍 O(N²) 不划算，默认至少间隔 10 分钟
MERGE_SCAN_INTERVAL_SEC = 600
META_MERGE_SCAN = "memory_merge_last_scan_ts"


def tidy_threshold(count: int) -> float:
    """记忆条数越多，合并阈值越低（每 50 条降 0.01，封底 TIDY_MIN）。"""
    return max(TIDY_MIN, TIDY_BASE - (count // TIDY_PER) * 0.01)


# 旧名保留为别名，测试与迁移脚本人手引用更短的私有名
_tidy_threshold = tidy_threshold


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
    """按会话隔离：有来源会话的记忆（profile 与 event 都一样）只在该会话里可见；
    没有来源会话的才落全局。kind 保留参数只为兼容旧调用面。"""
    if not source_session:
        return MEMORY_SCOPE_GLOBAL
    return MEMORY_SCOPE_SESSION


def bigrams(text: str) -> set[str]:
    s = "".join(ch for ch in text if not ch.isspace())
    if len(s) < 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}