"""会话管理接口回归：按会话转记忆 + 会话清理 / 删除（本地临时库）。

覆盖：
- POST /api/context/archive：遍历各会话，把每个会话游标之后的历史按批提炼进记忆
  （不受 overflow 限制、archive_enabled=false 也照做），消息保留、只推进该会话游标
- 各会话独立：G 与 H 各自一条时间线、各自的游标，写入记忆时带各自来源会话
- 中途写失败：409，已落地的批次算数，游标停在失败处
- 会话页不含系统/全局；归档接口按当前库推进游标
- DELETE /api/sessions/{sid}/context：只清该会话消息与出站记录，别的会话游标不动
- DELETE /api/sessions/{sid}：会话行 + 消息 + 锚点 + 出站 + 该会话任务一起删，长期记忆保留
- POST /api/sessions/{sid}/archive/start + GET .../archive/status：会话详情「归入记忆」只消化该会话，
  不动别的会话游标；空游标成功；失败游标不动；归档在跑时 409；未知/隐藏会话 404、未登录 401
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
    memory={"reconcile": False},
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
                 "subject": ""}]


class StubMemory:
    def __init__(self):
        self.batches = []
        self.fail = False

    def commit(self, facts, session_id=None):
        if self.fail:
            raise RuntimeError("embedding 服务不可用")
        self.batches.append((facts, session_id))
        return {"queued": len(facts)}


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
# 后台归档任务要跨请求存活（真实 uvicorn 只有一个常驻事件循环），不能每个请求各起一个临时 portal
client.__enter__()
atexit.register(client.__exit__, None, None, None)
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

# ---- 1) 转记忆：G 40 条按 16 一批 = 3 批，消息保留、只推进该会话游标 ----
ids = seed(G, 40)
assert storage.last_message_id(G) == ids[-1]
r = archive()
assert r.status_code == 200, r.text
d = r.json()
assert (d["batches"], d["messages"], d["queued"]) == (3, 40, 3), d
assert d["ok"] is True and d["cursor"] == 40, d
assert len(llm.calls) == 3, "40 条 / 每批 16 = 3 次提炼（16+16+8）"
assert len(archive_mem.batches) == 3 and archive_mem.batches[0][1] == G
assert storage.get_session(G)["message_count"] == 40, "转记忆不删消息，面板还要看时间线"
assert storage.get_archive_cursor(G) == ids[-1], "游标推进到最新一条"
assert not archiver._tasks, "整库归档结束后不留占位"
print("[PASS] archive_session", "G 40 条 → 3 批记忆，消息保留、游标到最新")

# ---- 2) 再点一次：没有游标之后的历史，什么都不做 ----
r = archive()
assert r.status_code == 200 and r.json()["batches"] == 0 and r.json()["messages"] == 0, r.text
print("[PASS] archive_empty")

# ---- 3) 各会话独立：H 的 30 条走自己的游标，2 批消化，不动 G ----
ids_h = seed(H, 30)
r = archive()
assert r.status_code == 200, r.text
d = r.json()
assert (d["batches"], d["messages"]) == (2, 30), d
assert archive_mem.batches[-1][1] == H, "会话批次应把来源会话写进记忆"
assert storage.get_archive_cursor(H) == ids_h[-1]
assert storage.get_archive_cursor(G) == ids[-1], "归档 H 不该动 G 的游标"
print("[PASS] archive_independent", "H 的 30 条走自己的游标，2 批消化，G 不受影响")

# ---- 4) 写入失败：409，游标停在失败处，消息原样留着 ----
ids_g2 = seed(G, 20)
archive_mem.fail = True
r = archive()
assert r.status_code == 409, r.text
assert "写入记忆失败" in r.json()["detail"], r.text
assert storage.get_archive_cursor(G) == ids[-1], "首批就失败：游标不动"
assert storage.get_session(G)["message_count"] == 60, "消息不能因为失败被删"
assert not archiver._tasks
archive_mem.fail = False
r = archive()
assert r.status_code == 200 and r.json()["messages"] == 20, r.text
assert storage.get_archive_cursor(G) == ids_g2[-1]
print("[PASS] archive_failure_keeps_messages", "失败 409 游标不动，重试补完")

# ---- 5) 游标已推进过：只消化剩下的，不重复提炼 ----
ids2 = seed(G, 10)
storage.set_archive_cursor(G, ids2[4])
before = len(llm.calls)
r = archive()
assert r.status_code == 200 and r.json()["messages"] == 5, r.text
assert len(llm.calls) == before + 1, "游标之后的 5 条一批就够"
print("[PASS] archive_respects_cursor")

# ---- 5b) 面板异步入口：start 立即返回，status 轮询到完成；再点一次不会重复开任务 ----
J = storage.get_or_create_session("group:ASYNCTEST", "group")
seed(J, 5)
r = client.post("/api/context/archive/start")
assert r.status_code == 200 and r.json()["running"] is True, r.text
for _ in range(200):
    st = client.get("/api/context/archive/status").json()
    if not st["running"]:
        break
    time.sleep(0.01)
assert st["ok"] is True and st["messages"] == 5 and st["batches"] == 1, st
assert not archiver._tasks, "后台归档结束后不留占位"
r = client.post("/api/context/archive/start")
assert r.status_code == 200, r.text
for _ in range(200):
    st = client.get("/api/context/archive/status").json()
    if not st["running"]:
        break
    time.sleep(0.01)
assert st["messages"] == 0 and st["ok"] is True, st
print("[PASS] archive_async", "start/status 后台跑完，完成后空任务成功返回")

# ---- 6) 会话页只列真实会话 ----
page = client.get("/api/page/sessions").json()
assert set(page) == {"sessions", "total"}, page
assert page["total"] == len(page["sessions"]) == 3, (page["total"], len(page["sessions"]))
assert all(s["id"] not in (GLOBAL_SESSION_ID, SYSTEM_SESSION_ID) for s in page["sessions"]), page["sessions"][:2]
assert any(s["id"] == G for s in page["sessions"]), page["sessions"][:2]
for hidden_sid in (GLOBAL_SESSION_ID, SYSTEM_SESSION_ID):
    hidden = client.get(f"/api/sessions/{hidden_sid}/messages")
    assert hidden.status_code == 404, hidden.text
    assert client.delete(f"/api/sessions/{hidden_sid}").status_code == 404
    assert client.delete(f"/api/sessions/{hidden_sid}/context").status_code == 404
print("[PASS] sessions_page", "会话页不含系统/全局")

# ---- 6b) 往更早翻：会话详情按 before_id 分段，顺序不乱 ----
d1 = client.get(f"/api/sessions/{G}/messages", params={"limit": 15}).json()
assert len(d1["messages"]) == 15 and d1["total"] == 70, d1["total"]
d2 = client.get(f"/api/sessions/{G}/messages",
                params={"limit": 15, "before_id": d1["messages"][0]["id"]}).json()
ids = [m["id"] for m in d2["messages"] + d1["messages"]]
assert len(d2["messages"]) == 15 and ids == sorted(ids) and len(set(ids)) == 30, ids
assert d2["messages"][-1]["id"] < d1["messages"][0]["id"], "before_id 取的是更早的一段"
print("[PASS] message_paging", "会话详情能按 before_id 载入更早")

# ---- 6c) 会话详情「归入记忆」：只消化给定会话，别的会话游标不动 ----
K = "group:SESSARCH0001"
L = "group:SESSARCH0002"
ids_k = seed(K, 40)
seed(L, 7)
cursor_l_before = storage.get_archive_cursor(L)
cursor_g_before = storage.get_archive_cursor(G)
before_calls = len(llm.calls)
assert anon.post(f"/api/sessions/{K}/archive/start").status_code == 401
assert anon.get(f"/api/sessions/{K}/archive/status").status_code == 401
for gone_sid in ("group:NOPE", GLOBAL_SESSION_ID, SYSTEM_SESSION_ID):
    assert client.post(f"/api/sessions/{gone_sid}/archive/start").status_code == 404, gone_sid
    assert client.get(f"/api/sessions/{gone_sid}/archive/status").status_code == 404, gone_sid


def archive_one(sid):
    r = client.post(f"/api/sessions/{sid}/archive/start")
    assert r.status_code == 200, r.text
    assert r.json()["running"] is True and r.json()["sid"] == sid, r.text
    st = r.json()
    for _ in range(400):
        st = client.get(f"/api/sessions/{sid}/archive/status").json()
        if not st["running"] and st.get("finished_at"):
            break
        time.sleep(0.01)
    return st


st = archive_one(K)
assert st["ok"] is True and (st["batches"], st["messages"], st["queued"]) == (3, 40, 3), st
assert st["sid"] == K and st["running"] is False
assert len(llm.calls) == before_calls + 3, "40 条 / 每批 16 = 3 次提炼（16+16+8）"
assert archive_mem.batches[-1][1] == K, "批次来源应写 K"
assert storage.get_archive_cursor(K) == ids_k[-1], "游标推进到 K 最新一条"
assert storage.get_session(K)["message_count"] == 40, "归入记忆不删消息"
assert storage.get_archive_cursor(L) == cursor_l_before, "归入 K 不动 L 的游标"
assert storage.get_archive_cursor(G) == cursor_g_before, "归入 K 不动 G 的游标"
assert storage.get_session(L)["message_count"] == 7
assert not archiver._tasks, "单会话归档结束后不留占位"
print("[PASS] archive_session_one", "K 的 40 条只走自己的游标，G/L 不动")

st = archive_one(K)
assert st["ok"] is True and (st["batches"], st["messages"], st["queued"]) == (0, 0, 0), st
print("[PASS] archive_session_empty")

st0 = client.get(f"/api/sessions/{L}/archive/status").json()
assert st0["running"] is False and st0["messages"] == 0 and st0["ok"] is True, st0
# 归档在跑（该会话自动归档或全局归档占住）时拒绝再点：409；状态也能看出 running
orig_running = archiver._running
archiver._running = lambda key=None: True
try:
    r = client.post(f"/api/sessions/{L}/archive/start")
    assert r.status_code == 409 and "正在运行" in r.json()["detail"], r.text
    assert client.get(f"/api/sessions/{L}/archive/status").json()["running"] is True
finally:
    archiver._running = orig_running
print("[PASS] archive_session_busy")

# 中途写入失败：状态里 ok=False 带原因，游标停在失败处，消息原样留着；重试补完
ids_l2 = seed(L, 20)
archive_mem.fail = True
st = archive_one(L)
assert st["ok"] is False and "写入记忆失败" in st["error"], st
assert st["running"] is False and st["messages"] == 0, st
assert storage.get_archive_cursor(L) == cursor_l_before, "失败游标不动"
assert storage.get_session(L)["message_count"] == 27, "失败不删消息"
archive_mem.fail = False
st = archive_one(L)
assert st["ok"] is True and st["messages"] == 27, st
assert storage.get_archive_cursor(L) == ids_l2[-1], "重试后游标补到最新"
print("[PASS] archive_session_failure", "失败 ok=False 游标不动，重试补完")

# ---- 7) 清空单个会话：只删该会话消息与出站，别的会话游标不动 ----
cursor_before = storage.get_archive_cursor(H)
storage.add_send(G, msg_id="m1", msg_seq=1, via="passive", kind="text", ok=True)
r = client.delete(f"/api/sessions/{G}/context")
assert r.status_code == 200 and r.json()["messages"] == 70, r.text
assert storage.get_session(G)["message_count"] == 0
assert storage.recent_sends(G) == [], "出站回执跟着这批消息一起删"
assert storage.get_archive_cursor(G) == 0, "清上下文连同该会话游标归零"
assert storage.get_archive_cursor(H) == cursor_before, "清一个会话不该动别的会话游标"
assert presence.forgotten[-1] == G, "先丢弃运行态再清库"
print("[PASS] clear_session_context", "只清该会话，别的会话游标不受影响")

# ---- 8) 删除会话：消息/锚点/出站/日程一起走，记忆保留 ----
ids3 = seed(G, 6)
storage.add_schedule("task", "user", "到点提醒喝水", int(time.time()) + 3600,
                     int(time.time()) + 3600, None, "session", G, "u1", "小明",
                     "到点提醒喝水", "", 1, True, "public", "user")
storage.add_schedule("task", "user", "别的会话的日程", int(time.time()) + 3600,
                     int(time.time()) + 3600, None, "session", H, "u1", "小明",
                     "别的会话的日程", "", 1, True, "public", "user")
storage.add_memory(G, "小明喜欢喝美式", "profile", subject="小明")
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
