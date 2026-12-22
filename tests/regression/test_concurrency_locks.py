"""并发锁回归：kvdb 上限检查+写入原子；表情 usage 计数不丢；表情发送并发不绕过每轮上限。"""

import asyncio
import atexit
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from tool.emoji._emoji_store import EmojiStore  # noqa: E402
from tool.emoji.emoji import EmojiLibrary  # noqa: E402
from tool.kvdb._kv_store import KVStore  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="ggbot_locks_"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


# ---------- 1) kvdb：max_keys=3，12 路并发写不同 key，只放行 3 条 ----------
kv_dir = TMP / "kv"
kv_dir.mkdir()
kv_rt = SimpleNamespace(data_dir=lambda name: kv_dir)
kv = KVStore(kv_rt)
results = []
lock = threading.Lock()


def put_key(i):
    res, total = kv.put_within_limit("ns1", f"k{i}", f"v{i}", 3)
    with lock:
        results.append((i, res is not None, total))


threads = [threading.Thread(target=put_key, args=(i,)) for i in range(12)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("kv_concurrent_ok_count", sum(1 for _i, ok, _t in results if ok), 3)
check("kv_concurrent_stored", kv.count("ns1"), 3)
check("kv_rejected_report_total", all(total == 3 for _i, ok, total in results if not ok), True)
# 同 ns 另一个命名空间不受影响
check("kv_other_ns_independent", kv.put_within_limit("ns2", "k0", "v", 3)[0] is not None, True)
# 覆盖已有 key 不占新名额（满额也能改值）
res, _total = kv.put_within_limit("ns1", "k0", "new", 3)
check("kv_overwrite_when_full_ok", res is not None and res["created"] is False, True)
check("kv_overwrite_value", kv.get("ns1", "k0")["value"], "new")
kv.close()

# ---------- 2) 表情 usage 并发计数不丢 ----------
em_dir = TMP / "emoji"
em_dir.mkdir()
em_rt = SimpleNamespace(
    data_dir=lambda name: em_dir,
    load_config=lambda name, defaults: dict(defaults),
    cfg=SimpleNamespace(temp_dir=TMP, tool_dir=TMP / "tool"),
)
store = EmojiStore(em_rt)
for rel in ("a.png", "b.png"):
    (em_dir / rel).write_bytes(b"png")
store.rows(force=True)


def use_many():
    for _ in range(50):
        store.record_use("a.png")


ths = [threading.Thread(target=use_many) for _ in range(6)]
for t in ths:
    t.start()
for t in ths:
    t.join()
store.flush()
usage = store.usage()
check("emoji_usage_no_lost_update", int(usage["a.png"]["use_count"]), 300)
check("emoji_usage_last_used", bool(usage["a.png"]["last_used_at"]), True)


# ---------- 3) 表情发送并发：max_per_turn=1 时第二路必须被拦下，不重复发 ----------
class StubMatcher:
    mode = "hash"
    max_stickers = 10
    max_image_bytes = 1024

    async def embed(self, texts):
        return []

    async def rank(self, query, rows, k):
        await asyncio.sleep(0.02)
        return [dict(rows[0], score=0.99)], []

    def choose(self, hits, recent):
        return hits[0]


class StubStore:
    def __init__(self, root):
        self.root = root
        self.config = {"max_per_turn": 1, "min_interval_sec": 0}
        self.used = []

    def rows(self, force=False):
        return [{"file": "a.png", "desc": "开心", "added_at": "",
                 "use_count": 0, "last_used_at": "", "vec": np.array([1.0, 0.0])}]

    def ensure(self, rows):
        return 0

    def put_vector(self, rel, desc, vec):
        return None

    def flush(self):
        return None

    def record_use(self, rel):
        self.used.append(rel)


async def emoji_concurrency():
    sent = []

    class FakeRT:
        bot = SimpleNamespace(vision=None)

        async def send_media(self, ctx, file_type, source, label):
            await asyncio.sleep(0.03)
            sent.append(source)
            return {"ok": True}

    lib = object.__new__(EmojiLibrary)
    lib.rt = FakeRT()
    lib.store = StubStore(em_dir)
    lib.matcher = StubMatcher()
    lib._last_sent = {}
    lib._recent = {}
    lib._send_lock = asyncio.Lock()

    # 同一回合上下文（真实并发来自同一 ctx 被两路工具调用共享）
    ctx1 = {"session_id": "group:G1"}
    ctx2 = ctx1
    r1, r2 = await asyncio.gather(
        lib.send({"query": "开心"}, ctx1),
        lib.send({"query": "开心"}, ctx2),
    )
    return r1, r2, sent, ctx1, ctx2, lib


r1, r2, sent, c1, c2, lib = asyncio.run(emoji_concurrency())
ok_count = sum(1 for r in (r1, r2) if r.get("ok"))
check("emoji_concurrent_only_one_sent", ok_count, 1)
check("emoji_concurrent_platform_calls", len(sent), 1)
denied = r2 if not r2.get("ok") else r1
check("emoji_concurrent_second_denied_msg", "本轮已发过表情" in denied.get("error", ""), True)
check("emoji_recent_once", len(lib._recent.get("group:G1") or []), 1)
check("emoji_count_one_ctx", int(c1.get("_emoji_count", 0)), 1)

print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)