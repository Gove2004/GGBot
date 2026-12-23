"""页面读数契约：侧栏 10 页 = 后端的 PAGES = 前端的渲染表，一处不多一处不少。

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
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.auth import Permissions  # noqa: E402
from ggbot.core.presence.context import ContextBuilder  # noqa: E402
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
        self.context = {"max_history_messages": 128, "token_budget": 2048}
        self.web_cfg = {"token": "tok", "cookie_secure": False, "trust_proxy": False}
        self.embedding = {"enabled": False, "model": "", "base_url": "", "api_key": "",
                          "batch_size": 8}
        self.memory = {"reconcile": False}
        self.vision = {"enabled": False, "model": "", "base_url": ""}
        self.llm = {"system_prompt": "", "model": "stub"}
        self.permissions = {"default_level": 1}
        self.data = {"web": {"token": "tok", "log_level": "DEBUG"},
                     "llm": {"system_prompt": "", "model": "stub"},
                     "permissions": {"default_level": 1}}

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


# ---- 1) 页面名单：侧栏 10 页 = 后端 10 个数据页 ----
html = io.open(STATIC / "index.html", encoding="utf-8").read()
nav_pages = re.findall(r'class="nav-item[^"]*"\s+[^>]*data-page="(\w+)"', html)
if len(nav_pages) != 10:  # 属性顺序换了也不能看漏
    nav_pages = re.findall(r'data-page="(\w+)"', html)
all_pages = nav_pages
meta_pages = re.findall(r'^\s{2}(\w+): "', block_of(read_js("util.js"), "const PAGE_META"), re.M)
render_body = block_of(read_js("refresh.js"), "const PAGE_RENDER")
render_pages = re.findall(r"^\s{2}(\w+): \(d\)", render_body, re.M)
assert len(nav_pages) == len(set(nav_pages)) == 10, f"侧栏页面名单异常：{nav_pages}"
assert meta_pages == nav_pages, f"PAGE_META 的顺序没跟侧栏一致：{meta_pages}"
assert sorted(render_pages) == sorted(all_pages), f"PAGE_RENDER 没覆盖全部侧栏页：{render_pages}"
print(f"[PASS] 四处页面名单一致（侧栏 {len(nav_pages)} 页）")

# ---- 2) 未登录：每一页都挡，包括 shell ----
for name in all_pages:
    assert anon.get(f"/api/page/{name}").status_code == 401, f"{name} 没登录也给了数据"
assert anon.get("/api/shell").status_code == 401
print("[PASS] auth")

# ---- 2b) 空 token 时面板只能监听回环地址，对外监听必须拒绝启动 ----
from ggbot.web.server import resolve_web_bind  # noqa: E402


def bind(host, token="", port=11028):
    return resolve_web_bind(SimpleNamespace(web_cfg={"host": host, "port": port, "token": token}))


assert bind("127.0.0.1") == ("127.0.0.1", 11028)
assert bind("::1") == ("::1", 11028)
assert bind("0.0.0.0") is None, "空 token 绑定公网必须拒绝"
assert bind("192.168.1.5") is None, "空 token 绑定内网网卡也必须拒绝"
assert bind("0.0.0.0", "secret") == ("0.0.0.0", 11028), "有 token 才允许对外监听"
print("[PASS] empty_token_bind_guard")

assert client.post("/api/login", json={"token": "tok"}).status_code == 200

# ---- 2c) 会话页只列真实会话：附件走签名 URL，系统与全局会话 404 ----
SID_A = "group:AAAABBBB11112222"
SID_B = "c2c:CCCC22222222"
storage.get_or_create_session(SID_B, "c2c")
img = WORK / "emoji" / "demo.png"
img.parent.mkdir(parents=True, exist_ok=True)
img.write_bytes(b"\x89PNG demo")
storage.add_message(SID_A, "user", "u1", "apple 你好", sender_name="小明",
                    read_state="read", reply_state="answered",
                    attachments=[{"content_type": "image/png", "filename": "demo.png",
                                  "url": "https://example.com/demo.png", "size": 1234,
                                  "local_path": str(img), "asr_text": ""}])
storage.add_message(SID_A, "assistant", "bot", "banana reply")
storage.add_message(SID_B, "user", "u2", "berry history", sender_name="小红",
                    read_state="read", reply_state="answered")
storage.add_message(SID_B, "user", "u2", "cherry private", sender_name="小红")

# 会话页只列真实会话：系统与全局都不出现在列表里
sessions = client.get("/api/page/sessions").json()["sessions"]
assert all(s["id"] not in ("global:timeline", "system:0000") for s in sessions), sessions
assert {SID_A, SID_B} <= {s["id"] for s in sessions}, sessions
detail = client.get(f"/api/sessions/{SID_A}/messages").json()["messages"]
assert any(m["attachments"] and m["attachments"][0]["url"].startswith("/media/")
           and "local_path" not in m["attachments"][0] for m in detail), detail
for hidden_sid in ("global:timeline", "system:0000"):
    assert client.get(f"/api/sessions/{hidden_sid}/messages").status_code == 404, hidden_sid
    assert client.delete(f"/api/sessions/{hidden_sid}/context").status_code == 404, hidden_sid
print("[PASS] sessions list + hidden sessions")

# ---- 3) 未知页 404：拼错的页名要响，不能静默给一张空页 ----
r = client.get("/api/page/nope")
assert r.status_code == 404, r.status_code
assert "没有这一页" in r.json()["detail"], r.json()
print("[PASS] unknown_page")

# ---- 4) 每页快照的键 == 该页渲染函数从 d 上取的键 ----
for name in all_pages:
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
# 数据规模读数跟着每秒的 shell 一起下发，仪表盘才能先看出消息在变多
assert {"oldest_ts", "db_bytes"} <= set(shell["stats"]), sorted(shell["stats"])
assert shell["stats"]["db_bytes"] > 0, "DB 体积读数为 0"
assert presence.calls - before == 1, "在线态又被算了两遍：合并 shell 的意义就没了"
# 运行环境与运行情况：主机、进程、模型接入、面板监听与存储版本都随 shell 下发
env = shell["stats"]["env"]
assert {"app_version", "python_version", "os_name", "machine", "hostname", "pid",
        "cpu_count", "rss_bytes", "threads", "web_bind", "web_auth", "root",
        "tools_total", "tools_enabled", "db_schema",
        "aux_mode", "log_file", "log_bytes"} <= set(env), sorted(env)
assert "memory_limit" not in env, "记忆上限已移除，环境卡片不该再下发上限"
assert env["web_bind"] == "127.0.0.1:11028" and env["web_auth"] is True, env
rt = shell["stats"]["runtime"]
assert {"started_at", "last_activity_ts", "llm_avg_ms", "llm_max_ms"} <= set(rt), sorted(rt)
assert not ({"cost", "cost_text", "currency"} & set(rt)), sorted(rt)
index_html = (STATIC / "index.html").read_text(encoding="utf-8")
assert "pricing" not in index_html and "费用单价" not in index_html, "费用估计配置还在页面里"
print("[PASS] shell runtime env detail")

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
                "/api/context/archive/status",
                "/api/sessions/{sid}/messages", "/api/sessions/{sid}/archive/status",
                "/api/qq/onboard/status",
                "/media/{exp}/{sig}/{rel:path}",
                "/emoji/{rel:path}"}, sorted(gets)
for gone in ("/api/status", "/api/stats", "/api/messages", "/api/logs", "/api/memories",
             "/api/memories/search", "/api/memories/sweep", "/api/tasks", "/api/life",
             "/api/emojis", "/api/tools", "/api/actors", "/api/config", "/api/system-prompt"):
    assert gone not in gets, f"{gone} 还能读：页面会重新各拉各的"
assert "/api/memories/sweep" not in writes, "遗忘扫描接口已移除"
all_js = "".join(read_js(p) for p in (STATIC / "js").glob("*.js"))
for stale in ('"/api/status"', '"/api/stats"', '"/api/messages"', '"/api/logs"',
              '"/api/memories/search"'):
    assert stale not in all_js, f"前端还在读已删的接口：{stale}"
for keep in ("/api/memories", "/api/schedules/sweep", "/api/emojis/import",
             "/api/actors", "/api/config", "/api/system-prompt"):
    assert keep in writes, f"写入路由 {keep} 不见了：页面快照只该管读"
print(f"[PASS] 读只剩 {len(gets)} 条 GET，写入 {len(writes)} 条按资源走")

# ---- 7) 轮询口径钉在代码里：只有会自己变的页挂定时器 ----
# 浏览器后台标签会把长寿命 setInterval 节流到分钟级，实测数不出秒数，只能在测试里钉住这份节奏
live = dict(re.findall(r"(\w+): (\d+)",
                       re.search(r"const PAGE_LIVE = \{[^}]*\}", read_js("refresh.js")).group(0)))
assert live == {"schedule": "5000", "logs": "1000"}, \
    f"会自己变的页只有这两张：{live}"
poll = read_js("poll.js")
assert "refreshShell()" in poll and "}, 1000)" in poll, "外壳不是每秒一次"
assert "PAGE_LIVE[state.page]" in poll, "页面定时器没吃 PAGE_LIVE，切页就是白等"
assert "memoryTab" not in poll and "memory-tab" not in poll, "记忆页不再有上下文子视图轮询"
css_pages = (ROOT / "ggbot/web/static/css/pages.css").read_text(encoding="utf-8")
assert ".log-wrap" in css_pages and "overflow-y: auto" in css_pages[css_pages.index(".log-wrap"): css_pages.index(".log-wrap") + 240], \
    "日志控制台容器应自己纵向滚动"
assert "tick % 5 !== 0" in poll, "日志页带筛选时没有降频，仍在每秒回溯 2MB"
assert 'qs("#log-level").value !== "DEBUG"' in poll, \
    "等级门槛也是筛选，没算进日志页降频条件"
print(f"[PASS] 轮询：shell 1s + {live}")

# ---- 8) memory.js：记忆平铺，不显示类别/归属/命中/保留分；只显示整理队列状态 ----
node = shutil.which("node")
assert node, "memory.js 行为断言需要 node"
for js_name in ("memory.js", "events.js"):
    assert "memory-sweep" not in read_js(js_name), f"{js_name} 还在引用已删除的遗忘扫描"
assert "mem-cap" not in index_html, "遗忘上限提示元素还在页面里"
assert 'data-action="memory-new"' not in index_html, "记忆页新增记忆按钮还在页面里"
assert "openMemoryNew" not in read_js("memory.js") and "addMemory" not in read_js("memory.js"), \
    "memory.js 还留着新增记忆逻辑"
assert "memory-new" not in read_js("events.js") and "memory-add" not in read_js("events.js"), \
    "events.js 还留着新增记忆事件"
script = f"""
const fs = require("fs"), vm = require("vm");
globalThis.state = {{memQueue: null, memItems: [], memoryQuery: "", memSel: null}};
// 用 util.js 里真正的 esc（不是恒等桩），XSS 转义必须是真断言
const utilSrc = fs.readFileSync({json.dumps(str(STATIC / "js" / "util.js"))}, "utf8");
const escSrc = utilSrc.match(/const esc = [\\s\\S]*?\\}}\\[c\\]\\)\\);/)[0]
  .replace("const esc =", "globalThis.esc =");
vm.runInThisContext(escSrc);
if (globalThis.esc("<img src=x onerror=1>") !== "&lt;img src=x onerror=1&gt;") {{
  throw new Error("util.js 的 esc 没转义尖括号: " + globalThis.esc("<img src=x onerror=1>"));
}}
const nodes = {{}};
globalThis.qs = (id) => nodes[id] || (nodes[id] = {{innerHTML: "", className: "",
                                                      textContent: "", value: "",
                                                      classList: {{toggle() {{}}}}}});
const src = fs.readFileSync({json.dumps(str(STATIC / "js" / "memory.js"))}, "utf8");
vm.runInThisContext(src + "\\n;globalThis.__mem={{memRow,paintMemories,memHead,renderMemories}};");
const one = __mem.memRow({{content: "小明喜欢喝美式", subject: "阿泽", kind: "event",
                           ts: "2026-12-19 10:00:00", expires_at: null, score: null}});
if (one.includes("阿泽") || one.includes("事件流水") || one.includes("未归属")) {{
  throw new Error("记忆行还在展示类别/归属: " + one);
}}
if (one.includes("★") || one.includes("命中") || one.includes("安静") || one.includes("保留分")) {{
  throw new Error("记忆行还在展示星/命中/保留分: " + one);
}}
const xss = __mem.memRow({{content: "<img src=x onerror=alert(1)>", ts: "<script>1</script>"}});
if (xss.includes("<img") || xss.includes("<script>") || !xss.includes("&lt;img")) {{
  throw new Error("记忆行内容没转义（XSS）: " + xss);
}}
__mem.paintMemories([
  {{id: "a", content: "第一条", ts: "2026-12-19 10:00:00", expires_at: null}},
  {{id: "b", content: "第二条", ts: "2026-12-19 09:00:00", expires_at: null}},
], 2, false);
const html = nodes["#mem-body"].innerHTML;
if (html.includes("关于") || html.includes("mem-group")) throw new Error("记忆列表还在分组: " + html);
if ((html.match(/class="mem-item"/g) || []).length !== 2) throw new Error("两条记忆没平铺出来");
if ((html.match(/memory-edit/g) || []).length !== 2) throw new Error("记忆行没有直接带编辑按钮");
if ((html.match(/memory-delete/g) || []).length !== 2) throw new Error("记忆行没有直接带删除按钮");
if (html.includes('data-action="memory-view"')) throw new Error("记忆台账还在走旧的详情选中");
if (nodes["#mem-total"].textContent.includes("上限")) throw new Error("表头还在显示上限: " + nodes["#mem-total"].textContent);
globalThis.state.memQueue = {{pending: 3, failed: 1, last_at: null, interval_sec: 60}};
__mem.memHead(2, false);
const head = nodes["#mem-total"].textContent;
if (!head.includes("整理队列 3 条") || !head.includes("失败 1 条")) {{
  throw new Error("队列状态没进表头: " + head);
}}
// 分页：total 大于已载入条数时显示「载入更多」与进度文案，renderMemories 记录 offset
let hidden = null;
nodes["#mem-more"].classList.toggle = (_c, force) => {{ hidden = force; }};
__mem.renderMemories({{items: [{{id: "a", content: "第一条", ts: "2026-12-19 10:00:00"}},
  {{id: "b", content: "第二条", ts: "2026-12-19 09:00:00"}}], total: 5, offset: 0, searched: false}});
if (state.memOffset !== 2) throw new Error("renderMemories 没记录 offset: " + state.memOffset);
if (hidden !== false) throw new Error("还有更多记忆时按钮应显示");
if (!nodes["#mem-more-note"].textContent.includes("2 / 共 5 条")) {{
  throw new Error("分页进度文案不对: " + nodes["#mem-more-note"].textContent);
}}
__mem.paintMemories([{{id: "a", content: "第一条", ts: "2026-12-19 10:00:00"}}], 1, false);
if (hidden !== true) throw new Error("全部载入后按钮应隐藏");
__mem.paintMemories([{{id: "a", content: "第一条", ts: "2026-12-19 10:00:00"}}], 1, true);
if (hidden !== true) throw new Error("检索结果不应显示载入更多");
"""
r = subprocess.run([node, "-e", script], capture_output=True, text=True)
assert r.returncode == 0, (r.stdout + r.stderr)
print("[PASS] memory.js 平铺无类别/归属/命中 + 队列状态")

# ---- 9) sessions.js：取到会话数据后必须真的把左侧列表画出来（曾经只刷新详情、列表停在「加载中」） ----
script = f"""
const fs = require("fs"), vm = require("vm");
globalThis.state = {{sessions: [], selectedSession: null, sessionMeta: null, sessionMsgs: [],
  sessionTotal: 0, sessionHasMore: false, sessionSeq: 0, status: null}};
globalThis.esc = (s) => String(s ?? "");
globalThis.sessChip = (id) => String(id || "");
globalThis.stateBadge = () => "";
globalThis.fmtTs = () => "2026-12-19 10:00";
globalThis.labelFromKey = (k) => String(k || "");
globalThis.setMobileLevel = () => {{}};
const nodes = {{}};
globalThis.qs = (id) => nodes[id] || (nodes[id] = {{innerHTML: "", value: "", scrollTop: 0,
  scrollHeight: 0, textContent: "", classList: {{toggle() {{}}}}}});
const src = fs.readFileSync({json.dumps(str(STATIC / "js" / "sessions.js"))}, "utf8");
vm.runInThisContext(src + "\\n;globalThis.__sessions={{setSessions,renderSessions}};");
__sessions.setSessions([{{id: "group:ABC12345", label: "群聊#ABC1", last_message: "hello world",
  message_count: 3, waiting_count: 1, last_ts: 1700000000, live: {{state: "offline"}}}}]);
const html = nodes["#sessions-list"].innerHTML;
if (!html.includes("hello world") || !html.includes("group:ABC12345") || !html.includes("1 待处理")) {{
  throw new Error("会话列表没有渲染: " + html);
}}
if (html.includes("badge") || html.includes("在线") || html.includes("离线")) {{
  throw new Error("会话行不该再带逐会话在线标签: " + html);
}}
// 截断提示：后端只回最近 N 条但总数更大时说清楚
__sessions.setSessions([{{id: "group:ABC12345", label: "群聊#ABC1", last_message: "hello world",
  message_count: 3, waiting_count: 0, last_ts: 1700000000}}], 800);
if (state.sessionsTotal !== 800) throw new Error("total 没存进 state: " + state.sessionsTotal);
if (!nodes["#sessions-total"].textContent.includes("仅显示最近 1 个会话，共 800 个")) {{
  throw new Error("会话截断提示不对: " + nodes["#sessions-total"].textContent);
}}
"""
r = subprocess.run([node, "-e", script], capture_output=True, text=True)
assert r.returncode == 0, (r.stdout + r.stderr)
print("[PASS] sessions.js 列表渲染")

# ---- 10) 写操作在途禁用 + 跨页/被取代的过期响应不渲染 ----
util_js = read_js("util.js")
events_js = read_js("events.js")
refresh_js = read_js("refresh.js")
api_js = read_js("api.js")
assert "async function busy(el, fn)" in util_js, "缺少写操作在途禁用工具 busy()"
for needle in ('await busy(el, () => saveMemory(id))',
               'await busy(el, () => deleteMemory(id))',
               'await busy(el, () => saveConfig())',
               'await busy(el, () => saveModels())',
               'await busy(el, () => savePersona())',
               'await busy(el, () => clearSession(sid))',
               'await busy(el, () => deleteSession(sid))',
               'busy(actorSel, () => saveActorLevel('):
    assert needle in events_js, f"写操作没套在途禁用: {needle}"
assert "state.page !== name || seqMap[name] !== mine" in refresh_js, \
    "loadPage 没做响应归属校验"
assert 'state.page !== "memory"' in read_js("memory.js"), "载入更多没做跨页归属校验"
assert 'name.startsWith("page:") && state.page !== name.slice(5)' in api_js, \
    "guarded 队列里的旧页面请求切页后仍在补跑"

script = f"""
const fs = require("fs"), vm = require("vm");
const resolvers = [];
const rendered = [];
globalThis.state = {{page: "memory", pageReqSeq: {{}}, memoryUseSearch: false}};
// refresh.js 里的 PAGE_RENDER.sessions 调的是全局 setSessions
globalThis.setSessions = (items) => rendered.push({{page: "sessions", d: items}});
globalThis.api = () => new Promise((resolve) => resolvers.push(resolve));
const refreshSrc = fs.readFileSync({json.dumps(str(STATIC / "js" / "refresh.js"))}, "utf8");
vm.runInThisContext(refreshSrc + "\\n;globalThis.__loadPage = loadPage;");
const utilSrc = fs.readFileSync({json.dumps(str(STATIC / "js" / "util.js"))}, "utf8");
const busySrc = utilSrc.match(/async function busy[\\s\\S]*?\\r?\\n\\}}/)[0]
  .replace("async function busy", "globalThis.busy = async function busy");
vm.runInThisContext(busySrc);
(async () => {{
  // 切走页面后，旧页响应回来不渲染
  const p = __loadPage("memory", {{}});
  state.page = "sessions";
  resolvers.shift()({{from: "memory-stale"}});
  await p;
  if (rendered.length !== 0) throw new Error("跨页过期响应被渲染: " + JSON.stringify(rendered));

  // 同页两次请求：先发的后回来作废，只画最新一次（sessions 无筛选控件，直接走 loadPage）
  state.page = "sessions";
  const pOld = __loadPage("sessions", {{a: "1"}});
  const pNew = __loadPage("sessions", {{a: "2"}});
  resolvers.shift()({{sessions: {{from: "old"}}}});
  await pOld;
  if (rendered.length !== 0) throw new Error("被取代的旧响应被渲染: " + JSON.stringify(rendered));
  resolvers.shift()({{sessions: {{from: "new"}}}});
  await pNew;
  if (rendered.length !== 1 || rendered[0].d.from !== "new") {{
    throw new Error("最新响应没渲染: " + JSON.stringify(rendered));
  }}

  // busy：在途禁点、重复触发被忽略、结束恢复
  const el = {{disabled: false, dataset: {{}}}};
  let release;
  const job = busy(el, () => new Promise((r) => {{ release = r; }}));
  if (!el.disabled || el.dataset.busy !== "1") throw new Error("在途时按钮没禁用");
  let againRan = false;
  const dup = await busy(el, () => {{ againRan = true; }});
  if (dup !== undefined || againRan) throw new Error("在途重复触发没被忽略");
  release("done");
  if (await job !== "done" || el.disabled !== false || el.dataset.busy) {{
    throw new Error("结束后按钮没恢复");
  }}
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
r = subprocess.run([node, "-e", script], capture_output=True, text=True)
assert r.returncode == 0, (r.stdout + r.stderr)
print("[PASS] 写操作在途禁用 + 过期响应归属校验")

print("\nweb_page: all checks passed")
storage.close()
