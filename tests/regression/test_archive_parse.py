"""归档 JSON 解析失败与合法空数组的区分回归。

- 模型输出不是合法 JSON 数组：extract_memories/reconcile_memories 抛 LLMParseError
- 归档提炼失败：游标不前进（下轮重试），错误写进进度
- 合法空数组：按「这批没有值得记的事实」推进游标；连续 3 批为空打告警
"""

import asyncio
import atexit
import logging
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.presence.archiver import HistoryArchiver  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.llm import LLMClient, LLMParseError  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="ggbot_archive_parse_"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
STORES = []
atexit.register(lambda: [s.close() for s in STORES])
FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


class FakeProvider:
    model = "test-model"
    request = {}

    def __init__(self, reply):
        self.reply = reply
        self.calls = 0
        self.client = SimpleNamespace()

    def complete(self, messages, **kwargs):
        self.calls += 1
        if isinstance(self.reply, Exception):
            raise self.reply
        return SimpleNamespace(usage=None, choices=[
            SimpleNamespace(message=SimpleNamespace(content=self.reply))])


def make_llm(reply):
    c = object.__new__(LLMClient)
    c.cfg = SimpleNamespace(llm={})
    c.chat_provider = FakeProvider(reply)
    c.aux_provider = c.chat_provider
    c.model = "test-model"
    c.request = {}
    return c


class StubMemory:
    def __init__(self):
        self.batches = []

    def commit(self, facts, session_id=None):
        self.batches.append((facts, session_id))
        return {"queued": len(facts)}


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


# ---------- 1) 严格 vs 非严格 JSON 数组解析 ----------
bad = "模型说了一堆话但没有数组 {broken"
err = None
try:
    LLMClient._json_array(bad, strict=True)
except LLMParseError as e:
    err = e
check("strict_invalid_raises", isinstance(err, LLMParseError), True)
check("nonstrict_invalid_empty", LLMClient._json_array(bad, strict=False), [])
check("strict_valid_list", LLMClient._json_array("```json\n[{\"a\": 1}]\n```", strict=True),
      [{"a": 1}])
check("strict_empty_list", LLMClient._json_array("[]", strict=True), [])
check("strict_dict_wrapped",
      LLMClient._json_array("{\"memories\": [{\"content\": \"x\"}]}", strict=True),
      [{"content": "x"}])
err2 = None
try:
    LLMClient._json_array("{\"foo\": 1}", strict=True)
except LLMParseError as e:
    err2 = e
check("strict_non_list_raises", isinstance(err2, LLMParseError), True)

# extract / reconcile 走严格解析
llm_bad = make_llm("不是 JSON")
err = None
try:
    llm_bad.extract_memories("对话")
except LLMParseError as e:
    err = e
check("extract_bad_json_raises", isinstance(err, LLMParseError), True)
err = None
try:
    llm_bad.reconcile_memories([{"i": 1, "content": "x", "kind": "profile", "subject": ""}],
                               [{"n": 2, "content": "y", "kind": "profile", "subject": ""}])
except LLMParseError as e:
    err = e
check("reconcile_bad_json_raises", isinstance(err, LLMParseError), True)
check("extract_empty_ok", make_llm("[]").extract_memories("对话"), [])
ok_items = make_llm('[{"content": "小明喜欢美式", "kind": "profile", "subject": "小明"}]')
check("extract_valid_item", ok_items.extract_memories("对话")[0]["content"], "小明喜欢美式")

# ---------- 2) 归档：解析失败游标不前进，合法空数组游标前进 ----------
db = TMP / "archive.db"
st = Storage(db)
STORES.append(st)
cfg = SimpleNamespace(
    memory={},
    context={"archive_enabled": True, "archive_batch_messages": 2,
             "archive_overflow_messages": 4, "max_history_messages": 10,
             "archive_interval_sec": 0},
)
sid = st.get_or_create_session("a", "group")
check("session_id", sid, "a")
ids = [st.add_message(sid, "user", "u1", f"第{i}问", sender_name="小明") for i in range(2)]
mem = StubMemory()

arm = HistoryArchiver(cfg, st, make_llm("坏了不是 JSON"), mem)
batch = st.get_archive_batch(sid, 0, 10 ** 9, 10)
check("archiver_batch_size", len(batch), 2)
out = asyncio.run(arm._to_memory_session(sid, batch))
check("parse_fail_returns_none", out, None)
check("parse_fail_cursor_stays", st.get_archive_cursor(sid), 0)
check("parse_fail_memory_untouched", len(mem.batches), 0)
check("parse_fail_error_recorded", "提炼失败" in arm._last_error, True)

# _archive_session 遇解析失败返回 False、游标仍不前进
res = asyncio.run(arm._archive_session(sid, 10 ** 9, 2, arm._blank_progress()))
check("archive_session_parse_fail_false", res, False)
check("archive_session_parse_fail_cursor", st.get_archive_cursor(sid), 0)

# 合法空数组：游标推进，连续三批为空打告警
cap = Capture()
lg = logging.getLogger("ggbot.presence")
lg.addHandler(cap)
lg.setLevel(logging.WARNING)
arm_empty = HistoryArchiver(cfg, st, make_llm("[]"), mem)
for round_no in range(1, 4):
    if round_no > 1:
        ids = [st.add_message(sid, "user", "u1", f"第{round_no}轮{i}问", sender_name="小明")
               for i in range(2)]
    b = st.get_archive_batch(sid, st.get_archive_cursor(sid), 10 ** 9, 10)
    tally = asyncio.run(arm_empty._to_memory_session(sid, b))
    check(f"empty_round{round_no}_tally", tally, {"messages": 2, "queued": 0})
    check(f"empty_round{round_no}_cursor", st.get_archive_cursor(sid), b[-1]["id"])
    check(f"empty_round{round_no}_streak", arm_empty._empty_streak, round_no)
warn = [x for x in cap.lines if "连续 3 批提炼为空" in x]
check("empty_streak_warned", len(warn) >= 1, True)
lg.removeHandler(cap)

# 有效结果把连续空计数清零
ids = [st.add_message(sid, "user", "u1", "再来一题", sender_name="小明")]
arm_ok = HistoryArchiver(cfg, st, make_llm('[{"content":"小明喜欢美式","kind":"profile","subject":"小明"}]'), mem)
b = st.get_archive_batch(sid, st.get_archive_cursor(sid), 10 ** 9, 10)
arm_ok._empty_streak = 5
tally = asyncio.run(arm_ok._to_memory_session(sid, b))
check("valid_resets_streak", arm_ok._empty_streak, 0)
check("valid_commits_fact", tally["queued"], 1)
check("valid_fact_session", mem.batches[-1][0][0]["source_session"], sid)

for s in STORES:
    s.close()
print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)