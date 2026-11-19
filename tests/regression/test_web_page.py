"""页面读数契约：侧栏的十页 = 后端的 PAGES = 前端的渲染表，一处不多一处不少。

重构后面板只剩两条读路径（/api/shell 与 /api/page/<name>），好处是切一页只发一次请求，
代价是「页面 → 数据集 → 渲染函数」这条链任何一环改名都不会报错：
后端少给一个键，前端就把 undefined 画成空白页。所以把五件事钉死：

1. 侧栏的 data-page、PAGE_META、PAGE_RENDER、后端 PAGES 四处必须是同一批页面；
2. 每页快照的键，必须正好是该页渲染函数从 d 上取的键——不多给（省掉的 GET 就是省掉的往返），
   也不少给（少给就是一张白屏）；
3. 每一页的读都要登录，未登录 401；未知页 404；
4. /api/shell 是合并后的那一条：presence.status() 一次调用算完，旧的按资源 GET 已经真的没了；
5. 只有数据会自己变的页面（仪表盘 / 日程 / 日志）挂着轮询定时器，其余页面进出才拉一次。
"""

import atexit
import gc
import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.auth import Permissions  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore  # noqa: E402
from ggbot.web import server  # noqa: E402

STATIC = ROOT / "ggbot" / "web" / "static"
WORK = ROOT / "temp" / "_web_page_test"
shutil.rmtree(WORK, ignore_errors=True)
atexit.register(lambda: (gc.collect(), shutil.rmtree(WORK, ignore_errors=True)))
WORK.mkdir(parents=True)


class Cfg:
    def __init__(self):
        self.db_path = WORK / "ggbot.db"
        self.temp_dir = WORK
        self.tool_dir = WORK / "tool"
        self.reply = {}
        self.model = "stub"
        self.log_file = WORK / "ggbot.log"
        self.web_cfg = {"token": "tok", "cookie_secure": False, "trust_proxy": False}
        self.embedding = {"enabled": False, "model": "", "base_url": "", "api_key": "",
                          "batch_size": 8}
        self.memory = {"max_memories": 800, "max_per_subject": 12, "forget_after_days": 90,
                       "sweep_every_writes": 50, "reconcile": False}
        self.vision = {"enabled": False, "model": "", "base_url": ""}
        self.llm = {"system_prompt": "", "model": "stub"}
        self.permissions = {"default_level": 1, "owners": []}
        self.data = {"web": {"token": "tok", "log_level": "DEBUG"},
                     "llm": {"system_prompt": "", "model": "stub"},
                     "permissions": {"default_level": 1, "owners": []}}

    def get_by_path(self, path):
        node = self.data
        for key in path.split("."):
            node = node.get(key) if isinstance(node, dict) else None
        return node

    def set_by_path(self, path, value):
        return True

    def save(self):
        return None


cfg = Cfg()
storage = Storage(cfg.db_path)
storage.get_or_create_session("group:AAAABBBB11112222", "group")
perms = Permissions(cfg, storage)


class Presence:
    """status() 计数：每秒一次的 shell 读数不该把在线态算两遍。"""

    executor = None

    def __init__(self):
        self.perms = perms
        self.calls = 0

    def status(self):
        self.calls += 1
        return {"state": "offline", "sessions": [], "online_sessions": 0,
                "default_level": perms.default_level}


presence = Presence()
app = server.create_app(cfg, storage, MemoryStore(cfg, storage, None), presence)
client = TestClient(app)
anon = TestClient(app)


def read_js(name):
    return io.open(STATIC / "js" / name, encoding="utf-8").read()


def block_of(text, anchor):
    start = text.index(anchor)
    return text[start:text.index("\n};", start)]


# ---- 1) 四处页面名单必须是同一批 ----
html = io.open(STATIC / "index.html", encoding="utf-8").read()
nav_pages = re.findall(r'class="nav-item[^"]*"\s+[^>]*data-page="(\w+)"', html)
if len(nav_pages) != 10:  # 属性顺序换了也不能看漏
    nav_pages = re.findall(r'data-page="(\w+)"', html)
meta_pages = re.findall(r"^\s{2}(\w+): \[", block_of(read_js("util.js"), "const PAGE_META"), re.M)
render_body = block_of(read_js("refresh.js"), "const PAGE_RENDER")
render_pages = re.findall(r"^\s{2}(\w+): \(d\)", render_body, re.M)
assert len(nav_pages) == len(set(nav_pages)) == 10, f"侧栏页面名单异常：{nav_pages}"
assert meta_pages == nav_pages, f"PAGE_META 的顺序没跟侧栏一致：{meta_pages}"
assert render_pages == nav_pages, f"PAGE_RENDER 没跟侧栏一致：{render_pages}"
print(f"[PASS] 四处页面名单一致（{len(nav_pages)} 页）")

# ---- 2) 未登录：每一页都挡，包括 shell ----
for name in nav_pages:
    assert anon.get(f"/api/page/{name}").status_code == 401, f"{name} 没登录也给了数据"
assert anon.get("/api/shell").status_code == 401
print("[PASS] auth")

assert client.post("/api/login", json={"token": "tok"}).status_code == 200

# ---- 3) 未知页 404：拼错的页名要响，不能静默给一张空页 ----
r = client.get("/api/page/nope")
assert r.status_code == 404, r.status_code
assert "没有这一页" in r.json()["detail"], r.json()
print("[PASS] unknown_page")

# ---- 4) 每页快照的键 == 该页渲染函数从 d 上取的键 ----
for name in nav_pages:
    body = re.search(rf"^\s{{2}}{name}: \(d\) => (.*)$", render_body, re.M).group(1)
    wants = set(re.findall(r"\bd\.(\w+)", body))
    got = set(client.get(f"/api/page/{name}").json().keys())
    assert got == wants, f"{name} 页：后端给 {sorted(got)}，前端读 {sorted(wants)}"
print("[PASS] page payloads 与渲染入口对齐")

# ---- 5) shell 是合并的那一条，presence 一次调用算完 ----
before = presence.calls
shell = client.get("/api/shell").json()
assert set(shell) == {"status", "stats"}, sorted(shell)
assert shell["status"]["state"] == "offline"
assert presence.calls - before == 1, "在线态又被算了两遍：合并 shell 的意义就没了"
print("[PASS] shell merged（status + stats，presence 一次）")

# ---- 6) 读只剩两条：按资源的 GET 全删了，写入照旧 ----
from fastapi.routing import APIRoute  # noqa: E402

def route_list(app):
    """面板后端拆成多张 router 后，include_router 在 FastAPI 0.162 里是个 _IncludedRouter 壳，
    真正的 APIRoute 得从壳里取——不然这里只会扫到首页与签名媒体两条。"""
    out = []
    for rt in app.routes:
        inner = getattr(rt, "original_router", None)
        out.extend(r for r in (inner.routes if inner is not None else [rt])
                   if isinstance(r, APIRoute))
    return out


gets = {rt.path for rt in route_list(app) if "GET" in rt.methods}
writes = {rt.path for rt in route_list(app) if rt.methods & {"POST", "PUT", "DELETE"}}
assert gets == {"/", "/api/auth", "/api/shell", "/api/page/{name}",
                "/api/sessions/{sid}/messages", "/media/{exp}/{sig}/{rel:path}",
                "/emoji/{rel:path}"}, sorted(gets)
for gone in ("/api/status", "/api/stats", "/api/messages", "/api/logs", "/api/memories",
             "/api/memories/search", "/api/tasks", "/api/emojis", "/api/tools",
             "/api/actors", "/api/config", "/api/system-prompt"):
    assert gone not in gets, f"{gone} 还能读：页面会重新各拉各的"
all_js = "".join(read_js(p) for p in (STATIC / "js").glob("*.js"))
for stale in ('"/api/status"', '"/api/stats"', '"/api/messages"', '"/api/logs"',
              '"/api/memories/search"'):
    assert stale not in all_js, f"前端还在读已删的接口：{stale}"
for keep in ("/api/memories", "/api/tasks/sweep", "/api/emojis/import",
             "/api/actors", "/api/config", "/api/system-prompt"):
    assert keep in writes, f"写入路由 {keep} 不见了：页面快照只该管读"
print(f"[PASS] 读只剩 {len(gets)} 条 GET，写入 {len(writes)} 条按资源走")

# ---- 7) 轮询口径钉在代码里：只有会自己变的页挂定时器 ----
# 浏览器后台标签会把长寿命 setInterval 节流到分钟级，实测数不出秒数，只能在测试里钉住这份节奏
live = dict(re.findall(r"(\w+): (\d+)",
                       re.search(r"const PAGE_LIVE = \{[^}]*\}", read_js("refresh.js")).group(0)))
assert live == {"dash": "5000", "task": "5000", "logs": "1000"}, f"会自己变的页只有这三张：{live}"
poll = read_js("poll.js")
assert "refreshShell()" in poll and "}, 1000)" in poll, "外壳不是每秒一次"
assert "PAGE_LIVE[state.page]" in poll, "页面定时器没吃 PAGE_LIVE，切页就是白等"
print(f"[PASS] 轮询：shell 1s + {live}")

# ---- 8) memory.js：同名跨群不能并成一组，超限提示不能因 top_count 已剔到 cap 而消失 ----
node = shutil.which("node")
assert node, "memory.js 行为断言需要 node"
script = f"""
const fs = require("fs"), vm = require("vm");
globalThis.state = {{memUsage: null, memKinds: {{profile: "人物档案", event: "事件流水"}},
                     memImpMin: 1, memImpMax: 5, memItems: []}};
globalThis.esc = (s) => String(s);
globalThis.labelFromKey = (k) => k;
globalThis.qs = () => ({{className: "", innerHTML: ""}});
const src = fs.readFileSync({json.dumps(str(STATIC / "js" / "memory.js"))}, "utf8");
vm.runInThisContext(src + "\\n;globalThis.__mem={{memScopes,memScopeLabel,groupFoot,memCap}};");
const items = [];
for (const sid of ["group:a", "group:b"]) {{
  for (let i = 0; i < 4; i++) items.push({{kind: "profile", subject: "小明", session_id: sid, id: sid + i}});
}}
const scopes = __mem.memScopes(items, "profile");
if (scopes.length !== 2) throw new Error("同名跨群被并成 " + scopes.length + " 组");
if (!scopes.every((g) => g.rows.length === 4)) throw new Error("组内条数不对");
if (new Set(scopes.map((g) => g.session)).size !== 2) throw new Error("分组没带 session");
const label = __mem.memScopeLabel("小明", "group:a", "profile");
if (!label.includes("group:a")) throw new Error("组标签没带会话: " + label);
const foot = __mem.groupFoot(label, 4, "小明", "profile", "group:a");
if (!foot.includes('data-session="group:a"')) throw new Error("组尾清理丢了会话: " + foot);
const globalFoot = __mem.groupFoot(label, 1, "小明", "profile", "", true);
if (!globalFoot.includes('data-global="1"')) throw new Error("全局组没带显式标记: " + globalFoot);
const scopedFoot = __mem.groupFoot(label, 4, "小明", "profile", "group:a", false);
if (!scopedFoot.includes('data-global="0"')) throw new Error("群组被误标成全局: " + scopedFoot);
let html = "", cls = "";
globalThis.qs = () => ({{set innerHTML(v) {{ html = v; }}, set className(v) {{ cls = v; }},
                        get innerHTML() {{ return html; }}, get className() {{ return cls; }}}});
globalThis.state.memUsage = {{max_memories: 800, countable: 700, top_count: 3,
                              max_per_subject: 3, top_subject: "小明",
                              over_cap: 2, expired: 0, faded: 0}};
__mem.memCap();
if (!html.includes("超限 2 条待清理")) throw new Error("超限提示被 top_count 静默隐藏: " + html);
if (!cls.includes("warn")) throw new Error("超限提示样式没出: " + cls);
"""
r = subprocess.run([node, "-e", script], capture_output=True, text=True)
assert r.returncode == 0, (r.stdout + r.stderr)
print("[PASS] memory.js 同名跨群分组 + 超限提示")

print("\nweb_page: all checks passed")
storage.close()
