"""会话管理接口回归：整会话转记忆 + 删除会话（本地临时库）。

覆盖：
- POST /api/sessions/{sid}/archive：全部历史按批提炼进记忆（不受 overflow 限制、
  archive_enabled=false 也照做），成功后清空上下文并把游标归零
- 中途写失败：409，已落地的批次算数，剩下的历史与游标原样留着（不清上下文）
- DELETE /api/sessions/{sid}：会话行 + 消息 + 锚点 + 出站 + 该会话任务一起删，长期记忆保留
- 两个端点都先丢弃 Presence 运行态；未知会话 404、未登录 401
- SessionDAO.last_message_id / delete_session 的库层口径
"""

import atexit
import gc
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.presence.archiver import HistoryArchiver  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore  # noqa: E402
from ggbot.web import server  # noqa: E402

WORK = ROOT / "temp" / "_session_admin_test"
shutil.rmtree(WORK, ignore_errors=True)
atexit.register(lambda: (gc.collect(), shutil.rmtree(WORK, ignore_errors=True)))
WORK.mkdir(parents=True)

G = "group:SESSADMIN0001"
H = "group:SESSADMIN0002"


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
    llm={"system_prompt": "", "base_url": "", "api_key": "", "model": "stub"},
    embedding={"enabled": False, "model": "", "base_url": "", "api_key": "", "batch_size": 8},
    memory={"max_memories": 800, "forget_after_days": 30,
            "sweep_every_writes": 50, "reconcile": False},
    # 自动归档故意关着：面板这一键是显式动作，不该被满窗那条开关挡住
    context={"archive_batch_messages": 16, "archive_overflow_messages": 32,
             "max_history_messages": 128, "archive_enabled": False},
    data={"web": {"token": "tok", "log_level": "DEBUG"}},
)


class StubLLM:
    def __init__(self):
        self.calls = []

    def extract_memories(self, text, max_items=3, session=None):
        self.calls.append(text)
        return [{"content": f"第{len(self.calls)}段的事实", "kind": "event",
                 "subject": "", "importance": 2}]


class StubMemory:
    def __init__(self):
        self.batches = []
        self.fail = False

    def commit(self, facts, session_id=None):
        if self.fail:
            raise RuntimeError("embedding 服务不可用")
        self.batches.append((facts, session_id))
        return {"written": len(facts), "updated": 0, "dropped": 0, "retired": 0}


class Presence:
    executor = None
    perms = None

    def __init__(self, archiver):
        self.archiver = archiver
        self.forgotten = []

    def status(self):
        return {"state": "offline", "sessions": []}

    async def forget_session(self, sid):
        self.forgotten.append(sid)


storage = Storage(cfg.db_path)
mem = MemoryStore(cfg, storage, None)
llm = StubLLM()
archive_mem = StubMemory()
archiver = HistoryArchiver(cfg, storage, llm, archive_mem)
presence = Presence(archiver)
client = TestClient(server.create_app(cfg, storage, mem, presence))
anon = TestClient(server.create_app(cfg, storage, mem, presence))


def seed(sid, n):
    storage.get_or_create_session(sid, "group")
    ids = []
    for i in range(n):
        ids.append(storage.add_message(sid, "user" if i % 2 == 0 else "assistant",
                                       "u1", f"第{i}句"))
    return ids


def archive(sid):
    return client.post(f"/api/sessions/{sid}/archive")


def drop(sid):
    return client.delete(f"/api/sessions/{sid}")


# ---- 0) 鉴权与未知会话 ----
assert anon.post(f"/api/sessions/{G}/archive").status_code == 401
assert anon.delete(f"/api/sessions/{G}").status_code == 401
assert client.post("/api/login", json={"token": "tok"}).status_code == 200
assert archive("group:NOPE").status_code == 404
assert drop("group:NOPE").status_code == 404
print("[PASS] auth/404")

# ---- 1) 整会话转记忆：40 条按 16 一批 = 3 批，全部消化后上下文清零 ----
ids = seed(G, 40)
assert storage.last_message_id(G) == ids[-1]
r = archive(G)
assert r.status_code == 200, r.text
d = r.json()
assert (d["batches"], d["messages"], d["written"]) == (3, 40, 3), d
assert d["cleared"] == 40 and d["ok"] is True, d
assert len(llm.calls) == 3, "40 条 / 每批 16 = 3 次提炼（16+16+8）"
assert len(archive_mem.batches) == 3 and archive_mem.batches[0][1] == G
assert storage.get_session(G)["message_count"] == 0, "转完记忆上下文要清零"
assert storage.get_archive_cursor(G) == 0, "清空上下文把游标一起归零"
assert presence.forgotten[-1] == G, "先丢弃运行态再清库"
assert not archiver._tasks, "整会话归档结束后不留占位"
print("[PASS] archive_all", "40 条 → 3 批记忆，上下文与游标清零")

# ---- 2) 空会话：没有历史也算成功，不清出负数 ----
r = archive(G)
assert r.status_code == 200 and r.json()["batches"] == 0 and r.json()["cleared"] == 0, r.text
print("[PASS] archive_empty")

# ---- 3) 写入失败：409，历史与游标原样留着 ----
ids_h = seed(H, 40)
archive_mem.fail = True
r = archive(H)
assert r.status_code == 409, r.text
assert storage.get_session(H)["message_count"] == 40, "失败不能清上下文"
assert storage.get_archive_cursor(H) == 0, "首批就失败：游标不动"
assert not archiver._tasks
archive_mem.fail = False
r = archive(H)
assert r.status_code == 200 and r.json()["messages"] == 40, r.text
assert storage.get_session(H)["message_count"] == 0
print("[PASS] archive_failure_keeps_history", "失败 409 保留历史，重试补完")

# ---- 4) 游标已推进过：只消化剩下的，不重复提炼 ----
ids2 = seed(G, 20)
storage.set_archive_cursor(G, ids2[9])
before = len(llm.calls)
r = archive(G)
assert r.status_code == 200 and r.json()["messages"] == 10, r.text
assert len(llm.calls) == before + 1, "游标之后的 10 条一批就够"
print("[PASS] archive_respects_cursor")

# ---- 5) 删除会话：消息/锚点/出站/任务一起走，记忆保留 ----
ids3 = seed(G, 6)
storage.add_task(G, "u1", "小明", int(time.time()) + 3600, "到点提醒喝水")
storage.add_task(H, "u1", "小明", int(time.time()) + 3600, "别的会话的任务")
storage.add_memory(G, "小明喜欢喝美式", "profile", 3, subject="小明")
storage.add_send(G, msg_id="m1", msg_seq=1, via="passive", kind="text", ok=True)
r = drop(G)
assert r.status_code == 200, r.text
d = r.json()
assert d["messages"] == 6 and d["tasks"] == 1, d
assert storage.get_session(G) is None
assert storage.list_sessions() and all(s["id"] != G for s in storage.list_sessions())
assert storage.list_tasks(session_id=G, status=None) == []
assert len(storage.list_tasks(session_id=H, status="pending")) == 1, "别的会话任务不受影响"
assert len(storage.list_memories(session_id=G)) == 1, "长期记忆保留"
assert storage.recent_sends(G) == [], "出站回执跟着会话一起删"
assert presence.forgotten[-1] == G
assert drop(G).status_code == 404
print("[PASS] delete_session", "会话/消息/任务删干净，记忆与别的会话不动")

# ---- 6) 删掉的会话再来消息会重新建立 ----
sid_again = storage.get_or_create_session(G, "group")
assert sid_again == G and storage.get_session(G)["message_count"] == 0
print("[PASS] recreate_after_delete")

storage.close()
print("\nsession_admin: all checks passed")