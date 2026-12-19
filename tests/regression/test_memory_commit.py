"""取代判定（commit）回归：入队后由 worker 每分钟处理一条，写之前先判取代。

覆盖：
- commit 只入队不直接落库；run_due 在 60 秒间隔内不会连续处理两条
- 没有 LLM / 关掉 reconcile / 判定抛异常 → 退回直写，照样落库
- action=update 改写旧条目（不新增）；action=drop 一个字都不写；retire 作废被推翻的旧条目
- 模型给出乱编号（target 越界、retire 非数字）时按「新增」处理，不崩
- expires_in_days 落到 expires_at；到期条目检索取不到
- 只给日期（`2026-11-20`）的到期时间写入/编辑都补成当天 23:59:59；空串 = 取消到期
"""

import atexit
import logging
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore, is_expired, normalize_expires  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="ggbot_commit_"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
WORK = TMP / "commit_test.db"
FAILURES = []
_CLOCK = [1_000_000_000.0]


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


def new_store(llm=None, reconcile=True):
    while _OPEN:
        _OPEN.pop().close()
    for p in (WORK, Path(str(WORK) + "-wal"), Path(str(WORK) + "-shm")):
        p.unlink(missing_ok=True)
    storage = Storage(WORK)
    _OPEN.append(storage)
    m = object.__new__(MemoryStore)
    m.cfg = SimpleNamespace(memory={"reconcile": reconcile})
    m.storage = storage
    m.llm = llm
    m.enabled = False   # 关掉向量：走关键词候选，测试不依赖嵌入服务
    m._reconcile_runs = 0
    return m


def fact(content, kind="profile", subject="", **extra):
    return {"content": content, "kind": kind, "subject": subject, **extra}


def contents(store):
    return sorted(r["content"] for r in store.storage.get_all_memories())


def put(store, facts, session_id=None, llm="keep"):
    """入队并让 worker 处理这一条（测试用单调时钟绕过 60 秒间隔）。"""
    if llm != "keep":
        store.llm = llm
    store.commit(facts, session_id)
    _CLOCK[0] += 100
    out = store.run_due(now=_CLOCK[0])
    assert out is not None and out["kind"] == "write", out
    return out


# ---------- 0) commit 只入队；每分钟最多处理一条 ----------
s = new_store(llm=None)
q = s.commit([fact("第一条"), fact("第二条")])
check("commit_queues_only", (q["queued"], q["written"], len(s.storage.get_all_memories())), (2, 0, 0))
_START = _CLOCK[0] + 100
r1 = s.run_due(now=_START)
check("worker_one_per_tick", bool(r1) and r1["written"], True)
check("worker_rate_limited", s.run_due(now=_START + 59), None)
r2 = s.run_due(now=_START + 60)
check("worker_second_after_minute", bool(r2) and r2["written"], True)
check("worker_all_done", len(s.storage.get_all_memories()), 2)

# ---------- 1) 没有 LLM：直写 ----------
s = new_store(llm=None)
out = put(s, [fact("小明喜欢喝美式")], llm=None)
check("no_llm_written", (out["written"], out["updated"]), (1, 0))
check("no_llm_row", contents(s), ["小明喜欢喝美式"])

# ---------- 2) update：改写旧条目，不新增 ----------
s = new_store()
put(s, [fact("小明喜欢喝美式")], llm=None)
llm = FakeLLM([{"i": 1, "action": "update", "target": 1, "content": "小明现在只喝拿铁"}])
out = put(s, [fact("小明改喝拿铁了")], llm=llm)
check("update_counts", (out["written"], out["updated"], out["retired"]), (0, 1, 0))
check("update_row", contents(s), ["小明现在只喝拿铁"])
check("one_call_per_entry", len(llm.calls), 1)
check("saw_old_entry", llm.calls[0]["known"][0]["content"], "小明喜欢喝美式")

# ---------- 2b) 模型把 update 指到同名另一个人：身份不匹配，改按新增 ----------
s = new_store()
s.storage.set_actor("AAAAAAAA0001", 2, name="小明")
s.storage.set_actor("BBBBBBBB0001", 2, name="小明")
put(s, [fact("小明喜欢喝美式", subject="小明#AAAAAAAA")], llm=None)
llm = FakeLLM([{"i": 1, "action": "update", "target": 1,
                "content": "小明现在只喝拿铁"}])
out = put(s, [fact("小明改喝拿铁了", subject="小明#BBBBBBBB")], llm=llm)
check("cross_id_update_rejected", (out["written"], out["updated"]), (1, 0))
check("cross_id_rows", len(s.storage.get_all_memories()), 2)
by_oid = {r["subject_id"]: r["content"] for r in s.storage.get_all_memories()}
check("cross_id_old_untouched", by_oid["AAAAAAAA0001"], "小明喜欢喝美式")

# ---------- 3) drop：同样的话不再写一遍 ----------
s = new_store()
put(s, [fact("小红在准备考研")], llm=None)
out = put(s, [fact("小红准备考研中")],
          llm=FakeLLM([{"i": 1, "action": "drop", "target": 1}]))
check("drop_counts", (out["written"], out["dropped"]), (0, 1))
check("drop_row", contents(s), ["小红在准备考研"])

# ---------- 4) retire：顺带作废被推翻的旧条目 ----------
s = new_store()
put(s, [fact("小明喜欢喝美式", subject="小明")], llm=None)
put(s, [fact("小明周末常去爬山", subject="小明")], llm=None)
out = put(s, [fact("小明戒咖啡了", subject="小明")],
          llm=FakeLLM([{"i": 1, "action": "new", "content": "小明不喝咖啡了", "retire": [1]}]))
check("retire_counts", (out["written"], out["retired"]), (1, 1))
check("retire_rows", contents(s), ["小明不喝咖啡了", "小明周末常去爬山"])

# ---------- 5) 模型乱答：越界编号按新增处理 ----------
s = new_store()
put(s, [fact("小明喜欢喝美式")], llm=None)
out = put(s, [fact("阿泽担心集合时间")],
          llm=FakeLLM([{"i": 1, "action": "update", "target": 99, "retire": ["x", None]}]))
check("garbage_counts", (out["written"], out["updated"], out["retired"]), (1, 0, 0))
check("garbage_keeps_old", len(s.storage.get_all_memories()), 2)

# ---------- 5b) target 不是数字（"abc"）：当没指认，按新增写，不能崩掉 ----------
s = new_store()
put(s, [fact("小明喜欢喝美式")], llm=None)
out = put(s, [fact("小明改喝拿铁了")],
          llm=FakeLLM([{"i": 1, "action": "update", "target": "abc", "content": "小明改喝拿铁"}]))
check("bad_target_counts", (out["written"], out["updated"]), (1, 0))
check("bad_target_keeps_old", contents(s), ["小明喜欢喝美式", "小明改喝拿铁"])

# 判定返回的不是字典（模型答成数组里的字符串）：跳过这一条，其余照常
s = new_store()
put(s, [fact("小红在准备考研")], llm=None)
out = put(s, [fact("小红上岸了")],
          llm=FakeLLM(["瞎写", {"i": 1, "action": "update", "target": 1,
                               "content": "小红已经上岸"}]))
check("non_dict_verdict", (out["updated"], out["written"]), (1, 0))
check("non_dict_rows", contents(s), ["小红已经上岸"])

# ---------- 6) 判定抛异常：退回直写 ----------
s = new_store()
put(s, [fact("小明喜欢喝美式")], llm=None)
out = put(s, [fact("小林不吃香菜")], llm=FakeLLM(boom=True))
check("boom_falls_back", (out["written"], out["updated"]), (1, 0))
check("boom_rows", contents(s), ["小明喜欢喝美式", "小林不吃香菜"])

# ---------- 7) 关掉 reconcile：候选再相关也不判（写入侧去重仍在） ----------
s = new_store(reconcile=False)
llm_off = FakeLLM([{"i": 1, "action": "drop"}])
put(s, [fact("小明喜欢喝美式")], llm=llm_off)
out = put(s, [fact("小明养了一只猫")])
check("reconcile_off", (out["written"], out["dropped"]), (1, 0))
# 同一条的新说法：reconcile 关着也走写入侧去重，改写而不是再攒一条
out2 = put(s, [fact("小明喜欢喝美式，尤其冰的")])
check("reconcile_off_still_dedup", (out2["written"], out2["updated"]), (0, 1))
check("reconcile_off_no_calls", len(llm_off.calls), 0)

# ---------- 8) 空内容 / 非法类别被收拾 ----------
s = new_store()
q = s.commit([fact("   "), fact("阿泽是群主", kind="瞎写的")])
check("blank_not_queued", q["queued"], 1)
_CLOCK[0] += 100
out = s.run_due(now=_CLOCK[0])
rows = s.storage.get_all_memories()
check("kind_normalized", (rows[0]["type"], out["written"]), ("profile", 1))

# ---------- 9) expires_in_days 落到到期，到期后检索不到 ----------
s = new_store()
put(s, [fact("小明周五前要交稿", kind="event", expires_in_days=2)], llm=None)
row = s.storage.get_all_memories()[0]
check("expires_written", row["expires_at"][:10],
      (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d"))
check("search_finds_live", [h["content"] for h in s.search("交稿")], ["小明周五前要交稿"])
s.storage.update_memory(row["id"], expires_at=(datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"))
check("search_skips_expired", s.search("交稿"), [])

# ---------- 11) 只给日期的到期时间：写入与编辑都补成当天最后一秒（CLI 就传 `--expires 2026-11-20`） ----------
s = new_store()
put(s, [fact("小明周五前要交稿", kind="event", expires_at="2026-11-20")], llm=None)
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
old_exp = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
new_exp = (datetime.now() + timedelta(days=10)).strftime("%Y-%m-%d")
s = new_store()
put(s, [fact("周五交稿", kind="event", subject="小明", expires_at=old_exp)], llm=None)
llm = FakeLLM([{"i": 1, "action": "update", "target": 1, "content": "改到下周一交稿"}])
out = put(s, [fact("交稿改期", kind="event", subject="小明", expires_at=new_exp)], llm=llm)
row = s.storage.get_all_memories()[0]
check("update_counts_with_expiry", out["updated"], 1)
check("update_carries_expiry", row["expires_at"], f"{new_exp} 23:59:59")
check("update_carries_subject", row["subject"], "小明")
# 新说法没带截止日期：不是「取消到期」，旧约束仍有效
llm = FakeLLM([{"i": 1, "action": "update", "target": 1, "content": "交稿又改期了"}])
out = put(s, [fact("交稿又改期", kind="event", subject="小明")], llm=llm)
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
put(s, [fact("小明喜欢喝美式", subject="小明")], llm=None)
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
    out = put(s, [fact("小明改喝拿铁", subject="小明")],
              llm=FakeLLM([{"i": 1, "action": "update", "target": 1, "content": "小明改喝拿铁"}]))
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
llm2 = FakeLLM([{"i": 1, "action": "drop"}])
put(s2, [fact("小明喜欢喝美式", subject="小明")], llm=llm2)
mem_logger.setLevel(logging.DEBUG)
mem_logger.addHandler(grab)
try:
    put(s2, [fact("小明喜欢喝美式", subject="小明")])
finally:
    mem_logger.removeHandler(grab)
    mem_logger.setLevel(old_level)
check("telemetry_off_silent", [m for m in records if m.startswith("记忆取代判定")], [])
s2.storage.close()

s.storage.close()
print("FAIL" if FAILURES else "ALL PASS", FAILURES or "")
sys.exit(1 if FAILURES else 0)