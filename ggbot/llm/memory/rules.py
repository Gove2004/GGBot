"""记忆领域的纯规则：常量、时间口径、归属判定、相似度辅助。

这里不碰存储与网络，所有函数都是纯函数，供检索、写入、合并、队列各层共用。
"""

from __future__ import annotations

import re
from datetime import datetime

from ggbot.core.storage_meta import MEMORY_SCOPE_GLOBAL, MEMORY_SCOPE_SESSION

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