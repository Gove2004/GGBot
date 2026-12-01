"""单来源契约回归：面板上这些数只有后端一份来源。

覆盖：
- kind_of / clamp_importance：脏值收进契约（类别落到第一类、重要度贴上下界）
- POST /api/memories 落库前先归一：瞎写的 kind、越界的 importance 进库时已是契约内的值
- PUT / DELETE 的 400 提示由 KIND_LABELS 拼出，前端不必抄一份类别叫法
- 记忆页 payload 带 kinds / importance_min / importance_max：选项与 ★ 数由它生成
- 工具页与权限页带同一份 levels 契约：名字表、上下限、最高档的叫法
- 人设页带 max_chars；日志不传 lines 时后端 LOG_LINES_DEFAULT 说了算
- memory_add 发给模型的 schema 跟着契约走（enum 就是 KIND_LABELS）
- admin_manage 已改为仅运维：不下发给模型，_help 的档位数与「6 为永久锁」仍从名字表拼
- 静态扫描：去注释后面板源码与这份工具里不许再出现这些手写数
"""

import atexit
import gc
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.auth import (  # noqa: E402
    LEVEL_LOCKED, LEVEL_LOCKED_NAME, LEVEL_MAX, LEVEL_NAMES, Permissions,
)
from ggbot.core.config import SYSTEM_PROMPT_MAX_CHARS  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import (  # noqa: E402
    IMPORTANCE_MAX, IMPORTANCE_MIN, KIND_LABELS, MemoryStore, clamp_importance, kind_of,
)
from ggbot.web import readers, server  # noqa: E402
from ggbot.web.readers import LOG_LINES_DEFAULT  # noqa: E402
from tool import ToolExecutor  # noqa: E402

WORK = ROOT / "temp" / "_single_source_test"
shutil.rmtree(WORK, ignore_errors=True)
atexit.register(lambda: (gc.collect(), shutil.rmtree(WORK, ignore_errors=True)))
WORK.mkdir(parents=True)

G = "group:AAAABBBB11112222"
FIRST_KIND = list(KIND_LABELS)[0]
LOG = WORK / "ggbot.log"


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
    reply={}, model="stub", log_file=LOG,
    llm={"system_prompt": "", "base_url": "", "api_key": "", "model": "stub"},
    embedding={"enabled": False, "model": "", "base_url": "", "api_key": "", "batch_size": 8},
    memory={"max_memories": 800, "forget_after_days": 90,
            "sweep_every_writes": 50, "reconcile": False},
    data={"web": {"token": "tok", "log_level": "DEBUG"},
          "permissions": {"default_level": 2}},
)
storage = Storage(cfg.db_path)
storage.get_or_create_session(G, "group")
memory = MemoryStore(cfg, storage, None)
executor = ToolExecutor(cfg, storage, None, None)


class Presence:
    executor = executor
    perms = Permissions(cfg, storage)

    def status(self):
        return {"state": "offline", "sessions": []}


client = TestClient(server.create_app(cfg, storage, memory, Presence()))
assert client.post("/api/login", json={"token": "tok"}).status_code == 200

# ---- 1) 归一函数：脏值只会落到契约里面 ----
assert kind_of("profile") == "profile" and kind_of("event") == "event"
assert kind_of("") == FIRST_KIND, "空类别要落到契约的第一类"
assert kind_of("瞎写") == FIRST_KIND
assert clamp_importance(0) == IMPORTANCE_MIN
assert clamp_importance(99) == IMPORTANCE_MAX
assert clamp_importance(None) == IMPORTANCE_MIN
assert clamp_importance(3) == 3
print("[PASS] normalize")

# ---- 2) 面板写入：用户输入不静默归一；模型写入仍按 kind_of 兜底 ----
want = f"kind 只能是 {' 或 '.join(KIND_LABELS)}"
r = client.post("/api/memories", json={
    "content": "测试脏值归一", "kind": "瞎写", "importance": 99, "session_id": G})
assert r.status_code == 400 and r.json()["detail"] == want, r.text
r = client.post("/api/memories", json={
    "content": "测试脏值归一", "kind": "event", "importance": 99, "session_id": G})
assert r.status_code == 200, r.text
row = next(x for x in memory.panel_rows(storage.list_memories(session_id=G))
           if x["content"] == "测试脏值归一")
assert row["kind"] == "event", row
assert row["importance"] == IMPORTANCE_MAX, row
# 模型给的非法类别仍在写入侧落到契约第一类，不让一条脏值卡住整批记忆
memory.commit([{"content": "模型脏类别", "kind": "瞎写", "session_id": G}])
model_row = next(x for x in memory.panel_rows(storage.list_memories(session_id=G))
                 if x["content"] == "模型脏类别")
assert model_row["kind"] == FIRST_KIND, model_row
print("[PASS] add_normalized")

# ---- 3) 校验提示由契约拼出：改叫法不必改前端 ----
want = f"kind 只能是 {' 或 '.join(KIND_LABELS)}"
r = client.put(f"/api/memories/{row['id']}", json={"kind": "瞎写"})
assert r.status_code == 400 and r.json()["detail"] == want, r.text
r = client.delete("/api/memories", params={"kind": "瞎写"})
assert r.status_code == 400 and r.json()["detail"] == want, r.text
print("[PASS] kind_400")

# ---- 4) 记忆页把契约带下来：选项、★ 数、区间都从这份生成 ----
d = client.get("/api/page/memory").json()["memories"]
assert d["kinds"] == KIND_LABELS, d
assert d["importance_min"] == IMPORTANCE_MIN and d["importance_max"] == IMPORTANCE_MAX, d
print("[PASS] memory_page")

# ---- 5) 等级契约一份：用户页与工具页各取自己那份，等级契约同源 ----
lv = client.get("/api/page/permissions").json()["levels"]
assert lv == readers.level_contract(), "面板读到的等级契约不是后端那一份"
assert lv["level_names"] == {str(k): v for k, v in LEVEL_NAMES.items()}, lv
assert lv["max_level"] == LEVEL_MAX and lv["locked_level"] == LEVEL_LOCKED, lv
assert lv["locked_name"] == LEVEL_LOCKED_NAME, lv
assert client.get("/api/page/tools").json()["levels"] == lv, "用户页与工具页的等级契约不一致"
print("[PASS] level_page")

# ---- 6) 人设字数上限、日志窗口口径由后端给 ----
sp = client.get("/api/page/persona").json()["system_prompt"]
assert sp["max_chars"] == SYSTEM_PROMPT_MAX_CHARS, sp
lines = [f"2026-11-05 10:{i // 60:02d}:{i % 60:02d},000 | INFO | 群聊{G[-8:]} | 第 {i} 行"
         for i in range(LOG_LINES_DEFAULT + 60)]
LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
lg = client.get("/api/page/logs").json()["logs"]
assert lg["total"] == len(lg["logs"]) == LOG_LINES_DEFAULT, lg["total"]
assert lg["logs"][-1]["content"] == f"第 {LOG_LINES_DEFAULT + 59} 行", lg["logs"][-1]
assert len(client.get("/api/page/logs", params={"lines": 50}).json()["logs"]["logs"]) == 50
print("[PASS] persona_and_logs")

# ---- 7) 发给模型的 schema 也跟着契约走 ----
props = executor.registry.tools["memory_add"].parameters["properties"]
assert props["kind"]["enum"] == list(KIND_LABELS), props["kind"]
assert f"{IMPORTANCE_MIN}-{IMPORTANCE_MAX}" in props["importance"]["description"], props["importance"]
mp = executor.registry.tools["admin_manage"]
assert "admin_manage" not in {t.name for t in executor.registry.dispatched()}, \
    "admin_manage 已改为仅运维工具，不下发给模型"
assert "\n" not in mp.description and len(mp.description) <= 20, mp.description
assert mp.min_level == LEVEL_MAX, mp.min_level
help_out = mp._help()
assert len(help_out["levels"]) == LEVEL_MAX + 1, help_out
assert help_out["levels"][0]["name"] == LEVEL_NAMES[0], help_out
assert help_out["levels"][LEVEL_MAX]["name"] == LEVEL_NAMES[LEVEL_MAX], help_out
assert f"{LEVEL_LOCKED} 为{LEVEL_LOCKED_NAME}" in help_out["note"], help_out["note"]
print("[PASS] tool_schema")

# ---- 8) 静态扫描：去注释后面板源码与这份工具都不留第二份手写数 ----
STATIC = [ROOT / "ggbot" / "web" / "static" / "index.html",
          ROOT / "tool" / "admin" / "permissions.py"] + \
    sorted((ROOT / "ggbot" / "web" / "static" / "js").glob("*.js"))
LEVEL_TEXT = re.compile(r"L\d+\s*(?:" + "|".join(LEVEL_NAMES.values()) + ")")
FORBIDDEN = [str(SYSTEM_PROMPT_MAX_CHARS), LEVEL_LOCKED_NAME,
             "★" * (IMPORTANCE_MAX + 1), "lines:", "p.limit"] + \
    list(KIND_LABELS.values()) + [f'<option value="{k}"' for k in KIND_LABELS]


def strip_comments(text: str) -> str:
    out = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    out = re.sub(r"<!--.*?-->", "", out, flags=re.S)
    return "\n".join(ln for ln in out.splitlines()
                     if not ln.lstrip().startswith(("//", "<!--", "#")))


for path in STATIC:
    code = strip_comments(path.read_text(encoding="utf-8"))
    for word in FORBIDDEN:
        assert word not in code, f"{path.name} 里还手写着「{word}」"
    m = LEVEL_TEXT.search(code)
    assert m is None, f"{path.name} 里还手写着等级「{m.group(0)}」"
print(f"[PASS] static_scan ({len(STATIC)} 个文件)")

storage.close()
print("ALL PASS")
