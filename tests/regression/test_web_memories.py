"""记忆页接口回归：分组查询、取代写入、遗忘扫描、整组清理与鉴权。

覆盖：
- GET /api/memories 带 kind/subject 过滤、保留分与上限口径（limits）
- GET /api/memories 的 usage 是整库容量读数：与遗忘扫描同口径，且不跟着筛选走
- GET /api/memories/search 只是看一眼：不写命中次数
- POST /api/memories 走 commit（取代判定），空内容 400
- PUT 校验 kind、未知 id 400/404、到期日传空串 = 取消到期
- POST /api/memories/sweep 返回四类计数
- POST /api/memories/similar 自动识别相似分组（预览不写库）、merge-similar 合并正文
- DELETE /api/memories 整组清理：没条件时 400，绝不整库删
- 未登录 401
"""

import atexit
import gc
import shutil
import sys
from datetime import datetime, timedelta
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
    memory={"max_memories": 800, "forget_after_days": 90,
            "sweep_every_writes": 50, "reconcile": False},
    data={"web": {"token": "tok", "log_level": "DEBUG"}},
)
storage = Storage(cfg.db_path)
storage.get_or_create_session(G, "group")
mem = MemoryStore(cfg, storage, None)


class Presence:
    executor = None
    perms = None

    def status(self):
        return {"state": "offline", "sessions": []}


client = TestClient(server.create_app(cfg, storage, mem, Presence()))
anon = TestClient(server.create_app(cfg, storage, mem, Presence()))

# ---- 0) 未登录一律 401 ----
assert anon.get("/api/page/memory").status_code == 401
assert anon.post("/api/memories/sweep").status_code == 401
print("[PASS] auth")

assert client.post("/api/login", json={"token": "tok"}).status_code == 200


def page(**kw):
    """记忆页的一次读数：筛选参数原样带在 query 上，q 就是「检索」而不是列表。"""
    r = client.get("/api/page/memory", params=kw)
    assert r.status_code == 200, r.text
    return r.json()["memories"]


# ---- 1) 列表带保留分与上限口径 ----
mid = storage.add_memory(G, "小明喜欢喝美式", "profile", 3, subject="小明")
storage.add_memory(G, "上周一起爬了南山", "event", 2, subject="小明")
d = page(limit=50)
assert d["limits"] == {"max_memories": 800, "forget_after_days": 90}, d
assert d["total"] == 2, d
row = next(x for x in d["items"] if x["id"] == mid)
assert row["kind"] == "profile" and row["subject"] == "小明", row
assert 0.0 <= row["retention"] <= 1.0 and row["quiet_days"] >= 0, row
assert row["expired"] is False, row
print("[PASS] listing")

# ---- 1b) 容量读数：整库口径，不受筛选影响 ----
u = d["usage"]
assert u == {"stored": 2, "expired": 0, "faded": 0, "countable": 2, "over_cap": 0,
             "max_memories": 800}, u
assert page(subject="阿泽")["usage"] == u, \
    "读数说的是整库，筛到空也不该跟着变 0"
print("[PASS] usage")

# ---- 2) 类别 / 归属过滤 ----
assert [x["content"] for x in page(kind="event")["items"]] == ["上周一起爬了南山"]
assert page(kind="event")["total"] == 1
assert page(subject="小明", kind="profile")["total"] == 1
assert page(subject="阿泽")["total"] == 0
print("[PASS] filters")

# ---- 3) 检索不写命中次数 ----
before = storage.get_memory(mid)["hit_count"]
hits = page(q="小明喝什么")
assert hits["searched"] is True, hits
assert hits["items"] and hits["items"][0]["id"] == mid, hits
assert "retention" in hits["items"][0] and hits["items"][0]["kind"] == "profile", hits
assert storage.get_memory(mid)["hit_count"] == before, "面板看一眼不该算想起来过"
print("[PASS] search_no_touch")

# ---- 4) 写入走 commit：类别、归属、到期日都落库 ----
r = client.post("/api/memories", json={
    "content": "小明周五前要交稿", "kind": "event", "subject": "小明",
    "importance": 4, "expires_at": "2026-11-20", "session_id": G,
})
assert r.status_code == 200 and r.json()["written"] == 1, r.text
new_id = next(r["id"] for r in storage.list_memories(subject="小明", kind="event")
              if r["content"] == "小明周五前要交稿")
row = storage.get_memory(new_id)
assert row["expires_at"] == "2026-11-20 23:59:59", row  # 只给日期就补到当天结束
assert client.post("/api/memories", json={"content": "   "}).status_code == 400
before = storage.count_memories()
# 新增入口和编辑入口同一口径：非法日期、非法 kind 都当面 400，不能静默降级落库
assert client.post("/api/memories", json={
    "content": "坏日期", "expires_at": "2026-11-20 10"}).status_code == 400
assert client.post("/api/memories", json={
    "content": "坏类别", "kind": "瞎写"}).status_code == 400
assert storage.count_memories() == before
print("[PASS] add")

# ---- 5) 编辑：kind 校验、清空到期、未知 id ----
assert client.put(f"/api/memories/{new_id}", json={"kind": "瞎写"}).status_code == 400
assert client.put(f"/api/memories/{new_id}", json={"subject": "阿泽"}).status_code == 200
assert storage.get_memory(new_id)["subject"] == "阿泽"
# 半截时间不静默截断，面板入口给 400 而不是 500
assert client.put(f"/api/memories/{new_id}", json={"expires_at": "2026-11-20 10"}).status_code == 400
assert client.put(f"/api/memories/{new_id}", json={"expires_at": ""}).status_code == 200
assert storage.get_memory(new_id)["expires_at"] is None
assert client.put("/api/memories/nope", json={"content": "x"}).status_code == 404
assert client.put(f"/api/memories/{new_id}", json={}).status_code == 400
print("[PASS] edit")

# ---- 6) 遗忘扫描：过期的那条被清掉，四类计数都在 ----
storage.update_memory(new_id, expires_at=(datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"))
r = client.post("/api/memories/sweep")
assert r.status_code == 200, r.text
body = r.json()
assert body["expired"] == 1 and body["total"] == storage.count_memories(), body
assert set(body) == {"expired", "faded", "over_cap", "merged", "total"}, body
print("[PASS] sweep")

# ---- 6b) 全局组只删 session_id IS NULL，不能拿空 session 当「不过滤」 ----
gid = storage.add_memory(None, "全局的小刚", "profile", 3, subject="小刚")
aid = storage.add_memory("group:a", "A 群的小刚", "profile", 3, subject="小刚")
bid = storage.add_memory("group:b", "B 群的小刚", "profile", 3, subject="小刚")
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
# 同一 subject + kind 不加 global_only 仍是「全部作用域」，清掉 A/B 两群
r = client.delete("/api/memories", params={"subject": "小刚", "kind": "profile"})
assert r.status_code == 200 and r.json()["removed"] == 2, r.text
print("[PASS] purge_global_only")

# ---- 7) 整组清理：没条件不动手，有条件按条件删 ----
assert client.delete("/api/memories").status_code == 400
assert client.delete("/api/memories", params={"kind": "瞎写"}).status_code == 400
assert client.delete("/api/memories", params={"subject": "小明", "kind": "profile"}).json()["removed"] == 1
assert client.delete("/api/memories", params={"session_id": G}).json()["removed"] == 1
assert storage.count_memories() == 0, "删完只剩空库，整库清空仍然走 reset"
print("[PASS] purge")

# ---- 8) 合并相似：后端自动识别分组，预览不写库，确认后合并正文 ----
a = storage.add_memory(None, "阿泽喜欢打篮球", "profile", 3, subject="阿泽", subject_id="A" * 32)
b = storage.add_memory(None, "阿泽喜欢打篮球，每周三次", "profile", 4, subject="阿泽", subject_id="A" * 32)
c = storage.add_memory(None, "阿泽喜欢打篮球和跑步", "profile", 2, subject="阿泽", subject_id="A" * 32)
other = storage.add_memory(None, "小美喜欢画画", "profile", 3, subject="小美", subject_id="B" * 32)
r = client.post("/api/memories/similar")
assert r.status_code == 200, r.text
groups = r.json()["groups"]
assert len(groups) == 1 and set(groups[0]["ids"]) == {a, b, c}, groups
assert storage.count_memories() == 4, "预览不该改库"
r = client.post("/api/memories/merge-similar")
assert r.status_code == 200, r.text
body = r.json()
assert body["groups"] == 1 and body["merged"] == 2, body
remaining = storage.get_all_memories()
assert len(remaining) == 2, remaining
merged = next(x for x in remaining if x["subject"] == "阿泽")
assert merged["importance"] == 4, merged
for part in ("阿泽喜欢打篮球", "每周三次", "和跑步"):
    assert part in merged["content"], merged
assert storage.get_memory(other) is not None, "不同人的档案不能合并"
print("[PASS] merge_similar")

storage.close()
print("ALL PASS")
