"""记忆页接口回归：平铺查询、入队写入、合并队列、整组清理与鉴权。

覆盖：
- GET /api/memories 带 kind/subject 过滤；不再有 limits/usage/保留分/命中字段，改为 queue 状态
- GET /api/memories/search 只是看一眼：不写任何计数
- POST /api/memories 只入队，由 worker 每分钟处理一条后落库；空内容/坏日期/坏类别 400
- 已移除 /api/memories/sweep 路由
- PUT 校验 kind、未知 id 400/404、到期日传空串 = 取消到期
- POST /api/memories/similar 预览不写库；merge-similar 只登记合并任务，worker 调 LLM 合并
- DELETE /api/memories 整组清理：没条件时 400，绝不整库删
- 未登录 401
"""

import atexit
import gc
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore  # noqa: E402
from ggbot.web import server  # noqa: E402

WORK = ROOT / "temp" / "_web_memories_test"
shutil.rmtree(WORK, ignore_errors=True)
atexit.register(lambda: (gc.collect(), shutil.rmtree(WORK, ignore_errors=True)))
WORK.mkdir(parents=True)

G = "group:AAAABBBB11112222"


class Cfg(SimpleNamespace):
    def get_by_path(self, path):
        node = self.data
        for key in path.split("."):
            node = node.get(key) if isinstance(node, dict) else None
        return node

    def set_by_path(self, path, value):
        return True

    def save(self):
        return None


cfg = Cfg(
    web_cfg={"token": "tok", "cookie_secure": False, "trust_proxy": False},
    db_path=WORK / "ggbot.db", temp_dir=WORK, tool_dir=WORK / "tool",
    reply={}, model="stub", log_file=WORK / "ggbot.log",
    embedding={"enabled": False, "model": "", "base_url": "", "api_key": "", "batch_size": 8},
    memory={"reconcile": False, "merge": True, "inject": True},
    data={"web": {"token": "tok", "log_level": "DEBUG"}},
)
storage = Storage(cfg.db_path)
storage.get_or_create_session(G, "group")
mem = MemoryStore(cfg, storage, None)


class MergeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def merge_memories(self, items):
        self.calls.append(items)
        return self.reply


class Presence:
    executor = None
    perms = None

    def status(self):
        return {"state": "offline", "sessions": []}


client = TestClient(server.create_app(cfg, storage, mem, Presence()))
anon = TestClient(server.create_app(cfg, storage, mem, Presence()))

_CLOCK = [1_000_000_000.0]


def drain():
    """把队列里的任务按 60 秒间隔逐个处理完（测试用假时钟）。"""
    done = []
    while mem.queue_stats()["pending"] > 0:
        _CLOCK[0] += 60
        out = mem.run_due(now=_CLOCK[0])
        if not out:
            break
        done.append(out)
    return done


# ---- 0) 未登录一律 401 ----
assert anon.get("/api/page/memory").status_code == 401
assert anon.post("/api/memories/merge-similar").status_code == 401
print("[PASS] auth")

assert client.post("/api/login", json={"token": "tok"}).status_code == 200


def page(**kw):
    """记忆页的一次读数：筛选参数原样带在 query 上，q 就是「检索」而不是列表。"""
    r = client.get("/api/page/memory", params=kw)
    assert r.status_code == 200, r.text
    return r.json()["memories"]


# ---- 1) 列表：平铺、带 queue 状态，不再有上限/保留分/命中 ----
mid = storage.add_memory(G, "小明喜欢喝美式", "profile", subject="小明")
storage.add_memory(G, "上周一起爬了南山", "event", subject="小明")
d = page(limit=50)
assert "limits" not in d and "usage" not in d, d
assert d["total"] == 2, d
row = next(x for x in d["items"] if x["id"] == mid)
assert row["kind"] == "profile" and row["subject"] == "小明", row
assert "retention" not in row and "hit_count" not in row and "quiet_days" not in row, row
assert row["expired"] is False, row
assert d["queue"] == {"pending": 0, "failed": 0, "last_at": None, "interval_sec": 60}, d["queue"]
print("[PASS] listing")

# ---- 1b) 队列状态是整库口径，不受筛选影响 ----
assert page(subject="阿泽")["queue"] == d["queue"]
print("[PASS] queue_global")

# ---- 2) 类别 / 归属过滤 ----
assert [x["content"] for x in page(kind="event")["items"]] == ["上周一起爬了南山"]
assert page(kind="event")["total"] == 1
assert page(subject="小明", kind="profile")["total"] == 1
assert page(subject="阿泽")["total"] == 0
print("[PASS] filters")

# ---- 3) 检索只读 ----
hits = page(q="小明喝什么")
assert hits["searched"] is True, hits
assert hits["items"] and hits["items"][0]["id"] == mid, hits
assert "retention" not in hits["items"][0] and hits["items"][0]["kind"] == "profile", hits
assert storage.get_memory(mid)["content"] == "小明喜欢喝美式"
print("[PASS] search_readonly")

# ---- 4) 写入：POST 只入队，worker 处理后才落库 ----
r = client.post("/api/memories", json={
    "content": "小明周五前要交稿", "kind": "event", "subject": "小明",
    "expires_at": "2026-11-20", "session_id": G,
})
assert r.status_code == 200 and r.json() == {"ok": True, "queued": 1}, r.text
assert storage.count_memories() == 2, "入队时不该直接落库"
assert page()["queue"]["pending"] == 1
assert len(drain()) == 1
assert page()["queue"]["pending"] == 0
new_id = next(r["id"] for r in storage.list_memories(subject="小明", kind="event")
              if r["content"] == "小明周五前要交稿")
row = storage.get_memory(new_id)
assert row["expires_at"] == "2026-11-20 23:59:59", row  # 只给日期就补到当天结束
assert client.post("/api/memories", json={"content": "   "}).status_code == 400
before = storage.count_memories()
before_pending = page()["queue"]["pending"]
# 新增入口和编辑入口同一口径：非法日期、非法 kind 都当面 400，不能静默入队
assert client.post("/api/memories", json={
    "content": "坏日期", "expires_at": "2026-11-20 10"}).status_code == 400
assert client.post("/api/memories", json={
    "content": "坏类别", "kind": "瞎写"}).status_code == 400
assert storage.count_memories() == before and page()["queue"]["pending"] == before_pending
print("[PASS] add_queued")

# ---- 5) 编辑：kind 校验、清空到期、未知 id ----
assert client.put(f"/api/memories/{new_id}", json={"kind": "瞎写"}).status_code == 400
assert client.put(f"/api/memories/{new_id}", json={"subject": "阿泽"}).status_code == 200
assert storage.get_memory(new_id)["subject"] == "阿泽"
assert client.put(f"/api/memories/{new_id}", json={"expires_at": "2026-11-20 10"}).status_code == 400
assert client.put(f"/api/memories/{new_id}", json={"expires_at": ""}).status_code == 200
assert storage.get_memory(new_id)["expires_at"] is None
assert client.put("/api/memories/nope", json={"content": "x"}).status_code == 404
assert client.put(f"/api/memories/{new_id}", json={}).status_code == 400
print("[PASS] edit")

# ---- 6) 遗忘扫描接口已移除 ----
assert client.post("/api/memories/sweep").status_code in (404, 405)
print("[PASS] sweep_removed")

# ---- 6b) 全局组只删 session_id IS NULL，不能拿空 session 当「不过滤」 ----
gid = storage.add_memory(None, "全局的小刚", "profile", subject="小刚")
aid = storage.add_memory("group:a", "A 群的小刚", "profile", subject="小刚")
bid = storage.add_memory("group:b", "B 群的小刚", "profile", subject="小刚")
assert client.delete("/api/memories", params={"global_only": "1"}).status_code == 400
assert client.delete("/api/memories", params={
    "subject": "小刚", "global_only": "1", "session_id": "group:a"}).status_code == 400
r = client.delete("/api/memories", params={
    "subject": "小刚", "kind": "profile", "global_only": "1"})
assert r.status_code == 200 and r.json()["removed"] == 1, r.text
assert storage.get_memory(gid) is None
assert storage.get_memory(aid) and storage.get_memory(bid), "全局组清理误删了群档案"
remaining = storage.list_memories(subject="小刚", kind="profile")
assert {x["session_id"] for x in remaining} == {"group:a", "group:b"}, remaining
r = client.delete("/api/memories", params={"subject": "小刚", "kind": "profile"})
assert r.status_code == 200 and r.json()["removed"] == 2, r.text
print("[PASS] purge_global_only")

# ---- 7) 整组清理：没条件不动手，有条件按条件删 ----
assert client.delete("/api/memories").status_code == 400
assert client.delete("/api/memories", params={"kind": "瞎写"}).status_code == 400
assert client.delete("/api/memories", params={"subject": "小明", "kind": "profile"}).json()["removed"] == 1
assert client.delete("/api/memories", params={"session_id": G}).json()["removed"] == 2
assert storage.count_memories() == 0, "删完只剩空库，整库清空仍然走 reset"
print("[PASS] purge")

# ---- 8) 合并相似：预览不写库；确认后登记合并任务；worker 调一次 LLM 综合成一条 ----
a = storage.add_memory(None, "阿泽喜欢打篮球", "profile", subject="阿泽", subject_id="A" * 32)
b = storage.add_memory(None, "阿泽喜欢打篮球，每周三次", "profile", subject="阿泽", subject_id="A" * 32)
c = storage.add_memory(None, "阿泽喜欢打篮球和跑步", "profile", subject="阿泽", subject_id="A" * 32)
other = storage.add_memory(None, "小美喜欢画画", "profile", subject="小美", subject_id="B" * 32)
r = client.post("/api/memories/similar")
assert r.status_code == 200, r.text
groups = r.json()["groups"]
assert len(groups) == 1 and set(groups[0]["ids"]) == {a, b, c}, groups
assert storage.count_memories() == 4, "预览不该改库"
mem.llm = MergeLLM("阿泽喜欢打篮球，每周三次，也喜欢跑步")
r = client.post("/api/memories/merge-similar")
assert r.status_code == 200, r.text
body = r.json()
assert body["groups"] == 1 and body["queued"] == 1 and body["merged"] == 0, body
assert storage.count_memories() == 4, "登记任务还不该改库"
done = drain()
assert len(done) == 1 and done[0]["kind"] == "merge" and done[0]["status"] == "done", done
assert len(mem.llm.calls) == 1 and len(mem.llm.calls[0]) == 3
remaining = storage.get_all_memories()
assert len(remaining) == 2, remaining
merged = next(x for x in remaining if x["subject"] == "阿泽")
assert merged["content"] == "阿泽喜欢打篮球，每周三次，也喜欢跑步", merged
assert storage.get_memory(other) is not None, "不同人的档案不能合并"
print("[PASS] merge_similar_queue")

storage.close()
print("ALL PASS")