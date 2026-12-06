"""会话管理接口回归：全局时间线转记忆 + 会话清理 / 删除（本地临时库）。

覆盖：
- POST /api/context/archive：全局游标之后的全部历史按批提炼进记忆（不受 overflow
  限制、archive_enabled=false 也照做），消息保留、只推进全局游标
- 跨会话：G 与 H 的消息在同一条时间线上按批消化，写入记忆时 session_id=None
- 中途写失败：409，已落地的批次算数，游标停在失败处
- GET /api/page/sessions 带 timeline：游标 / 游标之后条数 / 总量 / 窗口
- DELETE /api/sessions/{sid}/context：只清该会话消息与出站记录，全局游标不动
- DELETE /api/sessions/{sid}：会话行 + 消息 + 锚点 + 出站 + 该会话任务一起删，长期记忆保留
- 未知会话 404、未登录 401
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
from ggbot.util.session import GLOBAL_SESSION_ID, SYSTEM_SESSION_ID  # noqa: E402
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


def archive():
    return client.post("/api/context/archive")


def drop(sid):
    return client.delete(f"/api/sessions/{sid}")


# ---- 0) 鉴权与未知会话 ----
assert anon.post("/api/context/archive").status_code == 401
assert anon.delete(f"/api/sessions/{G}").status_code == 401
assert client.post("/api/login", json={"token": "tok"}).status_code == 200
assert drop("group:NOPE").status_code == 404
print("[PASS] auth/404")

# ---- 1) 全局转记忆：40 条按 16 一批 = 3 批，消息保留、只推进游标 ----
ids = seed(G, 40)
assert storage.last_message_id_global() == ids[-1]
r = archive()
assert r.status_code == 200, r.text
d = r.json()
assert (d["batches"], d["messages"], d["written"]) == (3, 40, 3), d
assert d["ok"] is True and d["cursor"] == ids[-1], d
assert len(llm.calls) == 3, "40 条 / 每批 16 = 3 次提炼（16+16+8）"
assert len(archive_mem.batches) == 3 and archive_mem.batches[0][1] == G
assert storage.get_session(G)["message_count"] == 40, "转记忆不删消息，面板还要看时间线"
assert storage.get_global_cursor() == ids[-1], "游标推进到最新一条"
assert not archiver._tasks, "整库归档结束后不留占位"
print("[PASS] archive_global", "40 条 → 3 批记忆，消息保留、游标到最新")

# ---- 2) 再点一次：没有游标之后的历史，什么都不做 ----
r = archive()
assert r.status_code == 200 and r.json()["batches"] == 0 and r.json()["messages"] == 0, r.text
assert r.json()["cursor"] == ids[-1]
print("[PASS] archive_empty")

# ---- 3) 跨会话同一条时间线：H 的消息接在 G 后面，一起消化 ----
ids_h = seed(H, 30)
r = archive()
assert r.status_code == 200, r.text
d = r.json()
assert (d["batches"], d["messages"]) == (2, 30), d
assert archive_mem.batches[-1][1] == H, "单会话批次应把来源会话写进记忆"
assert storage.get_global_cursor() == ids_h[-1]
print("[PASS] archive_cross_session", "H 的 30 条并入同一游标，2 批消化")

# ---- 4) 写入失败：409，游标停在失败处，消息原样留着 ----
ids_g2 = seed(G, 20)
archive_mem.fail = True
r = archive()
assert r.status_code == 409, r.text
assert storage.get_global_cursor() == ids_h[-1], "首批就失败：游标不动"
assert storage.get_session(G)["message_count"] == 60, "消息不能因为失败被删"
assert not archiver._tasks
archive_mem.fail = False
r = archive()
assert r.status_code == 200 and r.json()["messages"] == 20, r.text
assert storage.get_global_cursor() == ids_g2[-1]
print("[PASS] archive_failure_keeps_messages", "失败 409 游标不动，重试补完")

# ---- 5) 游标已推进过：只消化剩下的，不重复提炼 ----
seed(H, 10)
ids2 = seed(G, 10)
storage.set_global_cursor(ids2[4])
before = len(llm.calls)
r = archive()
assert r.status_code == 200 and r.json()["messages"] == 5, r.text
assert len(llm.calls) == before + 1, "游标之后的 5 条一批就够"
print("[PASS] archive_respects_cursor")

# ---- 6) 会话页读数：全局时间线 + 游标口径 ----
page = client.get("/api/page/sessions").json()
tl = page["timeline"]
assert page["sessions"], page
assert page["sessions"][0]["id"] == GLOBAL_SESSION_ID, page["sessions"][:2]
assert page["sessions"][0]["label"] == "全局会话", page["sessions"][0]
assert page["sessions"][1]["id"] == SYSTEM_SESSION_ID, page["sessions"][:2]
assert page["sessions"][1]["label"] == "系统会话", page["sessions"][1]
g = client.get(f"/api/sessions/{GLOBAL_SESSION_ID}/messages")
assert g.status_code == 200 and g.json()["session"]["label"] == "全局会话", g.text
s = client.get(f"/api/sessions/{SYSTEM_SESSION_ID}/messages")
assert s.status_code == 200 and s.json()["session"]["label"] == "系统会话", s.text
assert client.delete(f"/api/sessions/{GLOBAL_SESSION_ID}").status_code == 400
assert client.delete(f"/api/sessions/{GLOBAL_SESSION_ID}/context").status_code == 400
assert tl["cursor"] == storage.get_global_cursor(), tl
assert tl["total"] == storage.stats()["messages"], tl
assert tl["unarchived"] == 0, "刚归档完，游标之后应为 0"
assert tl["window"] == 128 and len(tl["items"]) <= 200, tl
assert all(m.get("session_id") for m in tl["items"]), tl["items"][:1]
print("[PASS] timeline_page", "游标 / 游标之后 / 总量 / 窗口由后端一次给齐")

# ---- 6b) 往更早翻：会话详情与全局时间线都按 before_id 分段，顺序不乱 ----
d1 = client.get(f"/api/sessions/{G}/messages", params={"limit": 15}).json()
assert len(d1["messages"]) == 15 and d1["total"] == 70, d1["total"]
d2 = client.get(f"/api/sessions/{G}/messages",
                params={"limit": 15, "before_id": d1["messages"][0]["id"]}).json()
ids = [m["id"] for m in d2["messages"] + d1["messages"]]
assert len(d2["messages"]) == 15 and ids == sorted(ids) and len(set(ids)) == 30, ids
assert d2["messages"][-1]["id"] < d1["messages"][0]["id"], "before_id 取的是更早的一段"
p1 = client.get("/api/page/sessions", params={"limit": 20}).json()["timeline"]
assert len(p1["items"]) == 20 and p1["has_more"] is True, p1
p2 = client.get("/api/page/sessions",
                params={"limit": 20, "before_id": p1["items"][0]["id"]}).json()["timeline"]
assert len(p2["items"]) == 20 and p2["oldest"] < p1["oldest"], (p1["oldest"], p2["oldest"])
assert p2["items"][-1]["id"] < p1["items"][0]["id"], "全局时间线没有真的往更早翻"
print("[PASS] message_paging", "会话详情与全局时间线都能按 before_id 载入更早")

# ---- 7) 清空单个会话：只删该会话消息与出站，全局游标不动 ----
cursor_before = storage.get_global_cursor()
storage.add_send(G, msg_id="m1", msg_seq=1, via="passive", kind="text", ok=True)
r = client.delete(f"/api/sessions/{G}/context")
assert r.status_code == 200 and r.json()["messages"] == 70, r.text
assert storage.get_session(G)["message_count"] == 0
assert storage.recent_sends(G) == [], "出站回执跟着这批消息一起删"
assert storage.get_global_cursor() == cursor_before, "清一个会话不该动全局游标"
assert presence.forgotten[-1] == G, "先丢弃运行态再清库"
print("[PASS] clear_session_context", "只清该会话，全局游标与其它会话不受影响")

# ---- 8) 删除会话：消息/锚点/出站/日程一起走，记忆保留 ----
ids3 = seed(G, 6)
storage.add_schedule("task", "user", "到点提醒喝水", int(time.time()) + 3600,
                     int(time.time()) + 3600, None, "session", G, "u1", "小明",
                     "到点提醒喝水", "", 1, True, "public", "user")
storage.add_schedule("task", "user", "别的会话的日程", int(time.time()) + 3600,
                     int(time.time()) + 3600, None, "session", H, "u1", "小明",
                     "别的会话的日程", "", 1, True, "public", "user")
storage.add_memory(G, "小明喜欢喝美式", "profile", 3, subject="小明")
r = drop(G)
assert r.status_code == 200, r.text
d = r.json()
assert d["messages"] == 6 and d["schedules"] == 1, d
assert storage.get_session(G) is None
assert storage.list_sessions() and all(s["id"] != G for s in storage.list_sessions())
assert storage.list_schedules(G, status=None) == []
assert len(storage.list_schedules(H, status="pending")) == 1, "别的会话日程不受影响"
assert len(storage.list_memories(session_id=G)) == 1, "长期记忆保留"
assert storage.recent_sends(G) == [], "出站回执跟着会话一起删"
assert presence.forgotten[-1] == G
assert drop(G).status_code == 404
print("[PASS] delete_session", "会话/消息/日程删干净，记忆与别的会话不动")

# ---- 9) 删掉的会话再来消息会重新建立 ----
sid_again = storage.get_or_create_session(G, "group")
assert sid_again == G and storage.get_session(G)["message_count"] == 0
print("[PASS] recreate_after_delete")

storage.close()
print("\nsession_admin: all checks passed")
