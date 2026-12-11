"""取代判定（commit）回归：新事实写进去之前，先把被它推翻的旧记忆处理掉。

覆盖：
- 没有 LLM / 关掉 reconcile / 判定抛异常 → 退回直写，照样落库
- action=update 改写旧条目（不新增）；action=drop 一个字都不写；retire 作废被推翻的旧条目
- 模型给出乱编号（target 越界、retire 非数字）时按「新增」处理，不崩
- 一批多条只发一次判定请求
- expires_in_days 落到 expires_at；到期条目检索取不到
- 只给日期（`2026-11-20`）的到期时间写入/编辑都补成当天 23:59:59；空串 = 取消到期
- 写入攒够 sweep_every_writes 条顺手跑一次遗忘扫描
"""

import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore, is_expired, normalize_expires  # noqa: E402

WORK = Path(__file__).resolve().parent / "_commit_test.db"
FAILURES = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAILURES.append(name)


class FakeLLM:
    """按预置脚本回判定，记录每次看到的输入。"""

    def __init__(self, verdicts=None, boom=False):
        self.verdicts = verdicts or []
        self.boom = boom
        self.calls = []

    def reconcile_memories(self, items, known, session=None):
        self.calls.append({"items": items, "known": known})
        if self.boom:
            raise RuntimeError("模型没答")
        return self.verdicts


_OPEN: list = []   # 连接是每线程常驻的，换库前要先把上一只关掉，Windows 才删得掉文件


def new_store(llm=None, reconcile=True, sweep_every=1000):
    while _OPEN:
        _OPEN.pop().close()
    for p in (WORK, Path(str(WORK) + "-wal"), Path(str(WORK) + "-shm")):
        p.unlink(missing_ok=True)
    storage = Storage(WORK)
    _OPEN.append(storage)
    m = object.__new__(MemoryStore)
    m.cfg = SimpleNamespace(memory={
        "max_memories": 800, "forget_after_days": 90,
        "sweep_every_writes": sweep_every, "reconcile": reconcile,
    })
    m.storage = storage
    m.llm = llm
    m.enabled = False   # 关掉向量：走关键词候选，测试不依赖嵌入服务
    m._writes = 0
    m._reconcile_runs = 0
    return m


def fact(content, kind="profile", subject="", importance=3, **extra):
    return {"content": content, "kind": kind, "subject": subject,
            "importance": importance, **extra}


def contents(store):
    return sorted(r["content"] for r in store.storage.get_all_memories())


# ---------- 1) 没有 LLM：直写 ----------
s = new_store(llm=None)
out = s.commit([fact("小明喜欢喝美式")])
check("no_llm_written", (out["written"], out["updated"]), (1, 0))
check("no_llm_row", contents(s), ["小明喜欢喝美式"])

# ---------- 2) update：改写旧条目，不新增 ----------
s = new_store()
s.commit([fact("小明喜欢喝美式")])
llm = FakeLLM([{"i": 1, "action": "update", "target": 1, "content": "小明现在只喝拿铁"}])
s.llm = llm
out = s.commit([fact("小明改喝拿铁了")])
check("update_counts", (out["written"], out["updated"], out["retired"]), (0, 1, 0))
check("update_row", contents(s), ["小明现在只喝拿铁"])
check("one_call_per_batch", len(llm.calls), 1)
check("saw_old_entry", llm.calls[0]["known"][0]["content"], "小明喜欢喝美式")

# ---------- 2b) 模型把 update 指到同名另一个人：身份不匹配，改按新增 ----------
s = new_store()
s.storage.set_actor("AAAAAAAA0001", 2, name="小明")
s.storage.set_actor("BBBBBBBB0001", 2, name="小明")
s.commit([fact("小明喜欢喝美式", subject="小明#AAAAAAAA")])
s.llm = FakeLLM([{"i": 1, "action": "update", "target": 1,
                  "content": "小明现在只喝拿铁"}])
out = s.commit([fact("小明改喝拿铁了", subject="小明#BBBBBBBB")])
check("cross_id_update_rejected", (out["written"], out["updated"]), (1, 0))
check("cross_id_rows", len(s.storage.get_all_memories()), 2)
by_oid = {r["subject_id"]: r["content"] for r in s.storage.get_all_memories()}
check("cross_id_old_untouched", by_oid["AAAAAAAA0001"], "小明喜欢喝美式")

# ---------- 3) drop：同样的话不再写一遍 ----------
s = new_store()
s.commit([fact("小红在准备考研")])
s.llm = FakeLLM([{"i": 1, "action": "drop", "target": 1}])
out = s.commit([fact("小红准备考研中")])
check("drop_counts", (out["written"], out["dropped"]), (0, 1))
check("drop_row", contents(s), ["小红在准备考研"])

# ---------- 4) retire：顺带作废被推翻的旧条目 ----------
s = new_store()
s.commit([fact("小明喜欢喝美式", subject="小明")])
s.commit([fact("小明周末常去爬山", subject="小明")])
s.llm = FakeLLM([{"i": 1, "action": "new", "content": "小明不喝咖啡了", "retire": [1]}])
out = s.commit([fact("小明戒咖啡了", subject="小明")])
check("retire_counts", (out["written"], out["retired"]), (1, 1))
check("retire_rows", contents(s), ["小明不喝咖啡了", "小明周末常去爬山"])

# ---------- 5) 模型乱答：越界编号按新增处理 ----------
s = new_store()
s.commit([fact("小明喜欢喝美式")])
s.llm = FakeLLM([{"i": 1, "action": "update", "target": 99, "retire": ["x", None]}])
out = s.commit([fact("阿泽担心集合时间")])
check("garbage_counts", (out["written"], out["updated"], out["retired"]), (1, 0, 0))
check("garbage_keeps_old", len(s.storage.get_all_memories()), 2)

# ---------- 5b) target 不是数字（"abc"）：当没指认，按新增写，不能崩掉整批 ----------
s = new_store()
s.commit([fact("小明喜欢喝美式")])
s.llm = FakeLLM([{"i": 1, "action": "update", "target": "abc", "content": "小明改喝拿铁"}])
out = s.commit([fact("小明改喝拿铁了")])
check("bad_target_counts", (out["written"], out["updated"]), (1, 0))
check("bad_target_keeps_old", contents(s), ["小明喜欢喝美式", "小明改喝拿铁"])

# 判定返回的不是字典（模型答成数组里的字符串）：跳过这一条，其余照常
s = new_store()
s.commit([fact("小红在准备考研")])
s.llm = FakeLLM(["瞎写", {"i": 1, "action": "update", "target": 1,
                          "content": "小红已经上岸"}])
out = s.commit([fact("小红上岸了")])
check("non_dict_verdict", (out["updated"], out["written"]), (1, 0))
check("non_dict_rows", contents(s), ["小红已经上岸"])

# ---------- 6) 判定抛异常：退回直写 ----------
s = new_store()
s.commit([fact("小明喜欢喝美式")])
s.llm = FakeLLM(boom=True)
out = s.commit([fact("小林不吃香菜")])
check("boom_falls_back", (out["written"], out["updated"]), (1, 0))
check("boom_rows", contents(s), ["小明喜欢喝美式", "小林不吃香菜"])

# ---------- 7) 关掉 reconcile：候选再相关也不判（判定被关，但写入侧去重仍在） ----------
s = new_store(reconcile=False)
s.commit([fact("小明喜欢喝美式")])
s.llm = FakeLLM([{"i": 1, "action": "drop"}])
out = s.commit([fact("小明养了一只猫")])
check("reconcile_off", (out["written"], out["dropped"]), (1, 0))
# 同一条的新说法：reconcile 关着也走写入侧去重，改写而不是再攒一条
out2 = s.commit([fact("小明喜欢喝美式，尤其冰的")])
check("reconcile_off_still_dedup", (out2["written"], out2["updated"]), (0, 1))

# ---------- 8) 空内容 / 非法类别被收拾 ----------
s = new_store()
out = s.commit([fact("   "), fact("阿泽是群主", kind="瞎写的")])
rows = s.storage.get_all_memories()
check("blank_skipped", out["written"], 1)
check("kind_normalized", rows[0]["type"], "profile")

# ---------- 9) expires_in_days 落到到期，到期后检索不到 ----------
s = new_store()
s.commit([fact("小明周五前要交稿", kind="event", expires_in_days=2)])
row = s.storage.get_all_memories()[0]
check("expires_written", row["expires_at"][:10],
      (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d"))
check("search_finds_live", [h["content"] for h in s.search("交稿")], ["小明周五前要交稿"])
s.storage.update_memory(row["id"], expires_at=(datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"))
check("search_skips_expired", s.search("交稿"), [])

# ---------- 10) 攒够写入条数顺手跑遗忘 ----------
s = new_store(sweep_every=2)
s.commit([fact("去年的约定", kind="event",
               expires_at=(datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"))])
check("sweep_not_yet", len(s.storage.get_all_memories()), 1)
s.commit([fact("小明喜欢喝美式")])
check("sweep_after_writes", contents(s), ["小明喜欢喝美式"])

# ---------- 11) 只给日期的到期时间：写入与编辑都补成当天最后一秒（CLI 就传 `--expires 2026-11-20`） ----------
s = new_store()
s.commit([fact("小明周五前要交稿", kind="event", expires_at="2026-11-20")])
row = s.storage.get_all_memories()[0]
check("date_only_on_write", row["expires_at"], "2026-11-20 23:59:59")
check("date_only_reads_as_expiry", is_expired(row, datetime(2026, 11, 20, 12)), False)
check("date_only_expires_end_of_day", is_expired(row, datetime(2026, 11, 21)), True)
s.update(row["id"], expires_at="2026-12-01")
check("date_only_on_edit", s.storage.get_memory(row["id"])["expires_at"], "2026-12-01 23:59:59")
s.update(row["id"], expires_at="")
check("clear_expiry_still_clears", s.storage.get_memory(row["id"])["expires_at"], None)
s.update(row["id"], expires_at="2026-12-05")
s.update(row["id"], content="小明周五前要交稿")
check("edit_content_keeps_expiry", s.storage.get_memory(row["id"])["expires_at"], "2026-12-05 23:59:59")

# ---------- 12) 改写时把新事实的归属与到期一起带过去 ----------
# 日期必须相对今天取将来：commit 只把未到期条目放进候选池，写死的日期一过期这条就测不到了
old_exp = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
new_exp = (datetime.now() + timedelta(days=10)).strftime("%Y-%m-%d")
s = new_store()
s.commit([fact("周五交稿", kind="event", subject="小明", expires_at=old_exp)])
s.llm = FakeLLM([{"i": 1, "action": "update", "target": 1,
                  "content": "改到下周一交稿"}])
out = s.commit([fact("交稿改期", kind="event", subject="小明", expires_at=new_exp)])
row = s.storage.get_all_memories()[0]
check("update_counts_with_expiry", out["updated"], 1)
check("update_carries_expiry", row["expires_at"], f"{new_exp} 23:59:59")
check("update_carries_subject", row["subject"], "小明")
# 新说法没带截止日期：不是「取消到期」，旧约束仍有效
s.llm = FakeLLM([{"i": 1, "action": "update", "target": 1,
                  "content": "交稿又改期了"}])
out = s.commit([fact("交稿又改期", kind="event", subject="小明")])
row = s.storage.get_memory(row["id"])
check("update_without_new_expiry_keeps_old", row["expires_at"], f"{new_exp} 23:59:59")
s.update(row["id"], expires_at="2026-12-01 08:30")
check("datetime_without_seconds", s.storage.get_memory(row["id"])["expires_at"],
      "2026-12-01 08:30:00")

# 半截时间不能被前缀匹配悄悄收下
for bad in ("2026-11-20 10", "2026-11-20 08:30:5", "2026-11-20 08:30:00x"):
    try:
        normalize_expires(bad)
    except ValueError:
        ok = True
    else:
        ok = False
    check(f"strict_expiry_{bad}", ok, True)

# ---------- 13) 取代判定埋点：触发频次 / 候选数 / 判定分布只观测、不改门控 ----------
s = new_store()
s.commit([fact("小明喜欢喝美式", subject="小明")])
s.llm = FakeLLM([{"i": 1, "action": "update", "target": 1, "content": "小明改喝拿铁"}])
records: list[str] = []


class _Grab(logging.Handler):
    def emit(self, record):
        records.append(record.getMessage())


mem_logger = logging.getLogger("ggbot.memory")
grab = _Grab(level=logging.DEBUG)
old_level = mem_logger.level
mem_logger.setLevel(logging.DEBUG)
mem_logger.addHandler(grab)
try:
    out = s.commit([fact("小明改喝拿铁", subject="小明")])
finally:
    mem_logger.removeHandler(grab)
    mem_logger.setLevel(old_level)
check("telemetry_updated", out["updated"], 1)
trigger = [m for m in records if m.startswith("记忆取代判定触发")]
dist = [m for m in records if m.startswith("记忆取代判定分布")]
check("telemetry_trigger_once", len(trigger), 1)
check("telemetry_trigger_counts",
      bool(trigger) and "累计第 1 次" in trigger[0] and "新事实 1 条" in trigger[0], True)
check("telemetry_dist", bool(dist) and "update 1" in dist[0], True)
# 关掉 reconcile：门控照旧不判，也不该留下埋点
records.clear()
s2 = new_store(reconcile=False)
s2.commit([fact("小明喜欢喝美式", subject="小明")])
s2.llm = FakeLLM([{"i": 1, "action": "drop"}])
mem_logger.setLevel(logging.DEBUG)
mem_logger.addHandler(grab)
try:
    s2.commit([fact("小明喜欢喝美式", subject="小明")])
finally:
    mem_logger.removeHandler(grab)
    mem_logger.setLevel(old_level)
check("telemetry_off_silent", [m for m in records if m.startswith("记忆取代判定")], [])
s2.storage.close()

s.storage.close()
print("FAIL" if FAILURES else "ALL PASS", FAILURES or "")
sys.exit(1 if FAILURES else 0)
