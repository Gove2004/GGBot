"""遗忘扫描（sweep）回归：到期 → 事件淡出 → 超上限淘汰 → 近似重复合并。

覆盖：
- 合并阈值仍随条数放宽（0.95 起，每 50 条降 0.01，最低 0.86），CLI 显式传值照用
- retention：重要度打底 + 新鲜度衰减 + 命中加成，决定「谁先被腾掉」
- 到期行删；事件安静过 forget_after_days 淡出，★4 以上与被命中过的放宽；档案不按年龄删
- 整库超 max_memories 时按保留分从低往高淘汰（容量只有这一把尺子，不再按人削档案）
- 近似重复只留保留分高的一条；auto=True（写入攒够顺手跑）不做这步
- 面板的容量读数 usage 与扫描同口径：到期与淡出先扣掉，最满的人按剔除超限后的分组算
- 日志行措辞「记忆遗忘 到期 a · 淡出 b · 超限 c · 合并 d（共 N 条）」
"""

import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.llm.memory import (  # noqa: E402
    HIT_LONGEN, TIDY_BASE, TIDY_MIN, MemoryStore, _tidy_threshold, retention,
)

FAILURES = []


def check(name, got, want):
    ok = abs(got - want) < 1e-9 if isinstance(want, float) else got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAILURES.append(name)


def days_ago(n: float) -> str:
    return (datetime.now() - timedelta(days=n)).strftime("%Y-%m-%d %H:%M:%S")


class FakeStorage:
    def __init__(self, rows):
        self.rows = rows
        self.deleted = []

    def get_all_memories(self):
        return list(self.rows)

    def capacity_rows(self):
        return list(self.rows)

    def delete_memories(self, ids):
        self.deleted.extend(ids)
        self.rows = [r for r in self.rows if r["id"] not in ids]


def store(rows, cfg=None, enabled=False):
    m = object.__new__(MemoryStore)
    m.enabled = enabled
    m.storage = FakeStorage(rows)
    m.llm = None
    m._writes = 0
    base = {"max_memories": 800, "forget_after_days": 90,
            "sweep_every_writes": 50, "reconcile": False}
    base.update(cfg or {})
    m.cfg = SimpleNamespace(memory=base)
    return m


def mk(mid, kind="profile", importance=3, age=0.0, subject=None, hits=0, expires=None,
       vec=None, subject_id=None, session_id=None):
    return {
        "id": mid, "session_id": session_id, "type": kind, "content": mid, "subject": subject,
        "subject_id": subject_id, "scope": "global",
        "importance": importance, "ts": days_ago(age), "hit_count": hits,
        # 命中时间按「上次想起就是那天」算，淡出判定看的是距最后一次被提起过了多久
        "last_hit_at": days_ago(age) if hits else None, "expires_at": expires,
        "embedding": vec.astype(np.float32).tobytes() if vec is not None else None,
    }


def unit(cos, dim=4):
    v = np.zeros(dim, dtype=np.float32)
    v[0] = cos
    v[1] = np.sqrt(max(0.0, 1.0 - cos * cos))
    return v


# ---------- 1) 合并阈值表 ----------
check("threshold_0", _tidy_threshold(0), TIDY_BASE)
check("threshold_49", _tidy_threshold(49), 0.95)
check("threshold_50", _tidy_threshold(50), 0.94)
check("threshold_450", _tidy_threshold(450), TIDY_MIN)

# ---------- 2) 保留分排序 ----------
fresh = mk("fresh", importance=3)
stale = mk("stale", importance=3, age=180)
hit = mk("hit", importance=3, age=180, hits=8)
check("retention_fresh>stale", retention(fresh, 90) > retention(stale, 90), True)
check("retention_hit>stale", retention(hit, 90) > retention(stale, 90), True)
check("retention_range", 0.0 <= retention(stale, 90) <= 1.0, True)

# ---------- 3) 到期 ----------
s = store([mk("alive", expires=days_ago(-3)), mk("due", expires=days_ago(1))])
out = s.sweep()
check("expired_only_due", (out["expired"], out["total"]), (1, 1))
check("expired_deleted", s.storage.deleted, ["due"])

# ---------- 4) 事件淡出 / 档案不淡出 / 高重要度与命中豁免 ----------
rows = [
    mk("p_old", "profile", 3, age=400, subject="小明"),   # 档案再老也不按年龄删
    mk("e_old", "event", 3, age=400),                     # 事件：400 天 > 90 → 淡出
    mk("e_star", "event", 4, age=400),                    # ★4 以上留住
    mk("e_hit", "event", 2, age=200, hits=1),             # 命中过 → 门槛 90×3=270 天，200 天还留着
    mk("e_mid", "event", 2, age=100),                     # 100 天 > 90 → 淡出
]
s = store(rows, {"forget_after_days": 90})
out = s.sweep()
check("faded_ids", sorted(i for i in s.storage.deleted), ["e_mid", "e_old"])
check("faded_counts", (out["expired"], out["faded"], out["over_cap"]), (0, 2, 0))
check("fade_longen", HIT_LONGEN > 1, True)

# ---------- 5) 容量只有一把尺子：不再按人削档案 ----------
rows = [mk(f"p{i}", "profile", 1 + (i % 3), age=i * 30, subject="小明") for i in range(5)]
rows.append(mk("other", "profile", 1, age=999, subject="小红"))
s = store(rows)
out = s.sweep()
check("no_per_subject_cap", (out["over_cap"], out["total"]), (0, 6))
# 旧配置里残留的 max_per_subject 直接忽略，不再偷偷削某个人的档案
s = store(rows, {"max_per_subject": 3})
check("legacy_per_subject_ignored", s.sweep()["over_cap"], 0)

# ---------- 5b) 整库超限按保留分腾，跨群同名的人各算各的 ----------
def same_name_rows():
    rows = []
    for i in range(4):
        a = mk(f"a{i}", "profile", 1, age=400 + i, subject="小明")
        a["session_id"] = "group:a"
        rows.append(a)
    for i in range(4):
        b = mk(f"b{i}", "profile", 5, age=i, subject="小明")
        b["session_id"] = "group:b"
        rows.append(b)
    return rows


s = store(same_name_rows())
check("same_name_no_cap_no_delete", s.sweep()["total"], 8)
s = store(same_name_rows(), {"max_memories": 6})
out = s.sweep()
check("global_cap_over", out["over_cap"], 2)
# 腾掉的是保留分最低的两条（group:a 那批又老又低分），不是把某个人整组削掉
check("global_cap_kept_b", len([r for r in s.storage.rows if r["session_id"] == "group:b"]), 4)
check("global_cap_kept_a", len([r for r in s.storage.rows if r["session_id"] == "group:a"]), 2)

# ---------- 6) 整库上限 ----------
rows = [mk(f"m{i}", "profile", 1, age=i, subject=None) for i in range(6)]
s = store(rows, {"max_memories": 4})
out = s.sweep()
check("db_cap_over", out["over_cap"], 2)
check("db_cap_left", out["total"], 4)

# ---------- 6b) 容量读数 usage：与扫描同一条口径，只是不动数据 ----------
rows = [
    mk("due", "profile", 3, subject="小明", expires=days_ago(1)),   # 已到期：还在库里，但不占上限
    mk("gone", "event", 2, age=200),                                # 事件淡出：同上
    mk("live", "profile", 4, subject="小明"),
] + [mk(f"p{i}", "profile", 3, subject="小红") for i in range(4)]
s = store(rows, {"max_memories": 4})
u = s.usage()
check("usage_stored", u["stored"], 7)
check("usage_expired", u["expired"], 1)
check("usage_faded", u["faded"], 1)
check("usage_countable", u["countable"], 5)
check("usage_over_cap", u["over_cap"], 1)
check("usage_limits", u["max_memories"], 4)
check("usage_no_subject_keys", any(k in u for k in ("top_subject", "top_count", "max_per_subject")), False)
check("usage_readonly", s.storage.deleted, [])
check("usage_storage_untouched", len(s.storage.rows), 7)

# ---------- 7) 近似重复合并：留保留分高的那条 ----------
a = mk("A", "profile", 5, age=0, vec=unit(1.0))
b = mk("B", "profile", 2, age=0, vec=unit(0.97))
c = mk("C", "profile", 3, age=0, vec=unit(0.5))
# 无主/无会话的行现在按行隔离，不参与全库合并；要测合并得给稳定身份
for r in (a, b, c):
    r["subject"], r["subject_id"] = "小明", "MING"
s = store([a, b, c], enabled=True)
out = s.sweep(threshold=0.95)
check("merge_counts", (out["merged"], out["total"]), (1, 2))
check("merge_keeps_important", s.storage.deleted, ["B"])

# ---------- 8) auto=True 跳过合并（写入顺手跑的那次不做全库比对） ----------
s = store([a, b, c], enabled=True)
out = s.sweep(auto=True)
check("auto_skips_merge", (out["merged"], out["total"]), (0, 3))
check("auto_untouched", s.storage.deleted, [])

# ---------- 7b) 合并只发生在同一个语义范围内 ----------
# 不同人的档案：同一句话也不合并
s = store([mk("ming", "profile", 5, subject="小明", vec=unit(1.0)),
           mk("hong", "profile", 5, subject="小红", vec=unit(1.0))], enabled=True)
check("merge_cross_subject_kept", (s.sweep(threshold=0.95)["merged"], len(s.storage.rows)), (0, 2))
# 没有归属的事件：同一会话里合并，跨会话不合并
x = mk("x", "event", 5, vec=unit(1.0))
x["session_id"] = "group:a"
y = mk("y", "event", 5, vec=unit(1.0))
y["session_id"] = "group:b"
s = store([x, y], enabled=True)
check("merge_cross_session_kept", s.sweep(threshold=0.95)["merged"], 0)
# 同名跨群：同一 subject_id 跨 session 归并成一条（A 群记的 B 群也认）
p = mk("p", "profile", 5, vec=unit(1.0), subject="小明", subject_id="MING",
       session_id="group:a")
q = mk("q", "profile", 5, vec=unit(1.0), subject="小明", subject_id="MING",
       session_id="group:b")
s = store([p, q], enabled=True)
check("merge_same_id_cross_session", s.sweep(threshold=0.95)["merged"], 1)
# 同名不同 id：哪怕正文/向量一样也不合并
p2 = mk("p2", "profile", 5, vec=unit(1.0), subject="小明", subject_id="MING_A",
        session_id="group:a")
q2 = mk("q2", "profile", 5, vec=unit(1.0), subject="小明", subject_id="MING_B",
        session_id="group:b")
s = store([p2, q2], enabled=True)
check("same_name_diff_id_kept", s.sweep(threshold=0.95)["merged"], 0)

# ---------- 9) 未启用向量：按 bigram 包含度合并（原来直接跳过，重复只增不减） ----------
ka = mk("KA", "profile", 5, subject="小明", subject_id="MING")
ka["content"] = "小明喜欢喝奶茶"
kb = mk("KB", "profile", 2, subject="小明", subject_id="MING")
kb["content"] = "小明喜欢喝奶茶，尤其冰的"
kc = mk("KC", "profile", 3, subject="小红", subject_id="HONG")
kc["content"] = "小红喜欢喝奶茶"
s = store([ka, kb, kc], enabled=False)
out = s.sweep()
check("keyword_merge", (out["merged"], out["total"]), (1, 2))
check("keyword_merge_keeps_important", s.storage.deleted, ["KB"])
check("keyword_cross_subject_kept", [r["id"] for r in s.storage.rows], ["KA", "KC"])
dup = s._text_near("小明喜欢喝奶茶", "profile", "小明", None, s.storage.rows, 0.95,
                  subject_id="MING")
check("text_near_hits", dup[0]["id"], "KA")

# ---------- 9b) 取代候选同 subject 取最近，而不是库序前几条 ----------
old = mk("OLD", "profile", 3, age=10, subject="小明", subject_id="MING")
new = mk("NEW", "profile", 3, age=0, subject="小明", subject_id="MING")
s = store([old, new], enabled=False)
cand = s._candidates({"content": "小明换了口味", "subject": "小明",
                      "subject_id": "MING", "session_id": None}, None, s.storage.rows)
check("candidates_recent_first", cand[0]["id"], "NEW")

# ---------- 10) 日志行措辞 ----------
records = []


class Capture(logging.Handler):
    def emit(self, record):
        records.append(record.getMessage())


logger = logging.getLogger("ggbot.memory")
handler = Capture()
prev_level = logger.level
logger.setLevel(logging.INFO)
logger.addHandler(handler)
try:
    store([mk("due", expires=days_ago(1))], {"forget_after_days": 90}).sweep()
finally:
    logger.removeHandler(handler)
    logger.setLevel(prev_level)
check("sweep_log_line",
      records[-1], "记忆遗忘 到期 1 · 淡出 0 · 超限 0 · 合并 0（共 0 条）")

print("FAIL" if FAILURES else "ALL PASS", FAILURES or "")
sys.exit(1 if FAILURES else 0)
