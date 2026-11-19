"""表情包页回归：表情页的读的是素材目录本身，图片路由不越界，面板动得动素材。

覆盖：
- 一个统一库：库目录里的图和旧 stickers/、user/ 子目录里的图并列列出，条目不再带 source
- GET /api/page/emojis：只读视图（file/desc/added_at/url/use_count/last_used_at/has_vec + mode/上限），
  向量不外泄；库目录一有增删立刻重扫，没变时按 TTL 复用同一次扫描，?force=1 强制重扫
- PUT /emoji/<rel>：改描述（清空退回文件名、超长 400、不在库里 404）
- DELETE /emoji/<rel>：连图片文件一起删，索引行跟着没了
- POST /api/emojis/import：原始字节 + 查询参数（没有 multipart 依赖），内容去重、非图片 400
- 「刷新」按钮走 force=1；/static 回源校验（no-cache）、/api no-store
- /emoji/<rel>：Cookie 鉴权、限制在素材根目录内、只给图片；越界 / 非图 / 不存在都 404
- 全部写动作都要登录
- 消息流页整页下线，仪表盘的「最近消息」改从 /api/page/dash 的 recent 里读
"""

import atexit
import base64
import gc
import json
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import READ_READ, REPLY_NONE, Storage  # noqa: E402
from ggbot.web import server  # noqa: E402
from tool import ToolExecutor  # noqa: E402

WORK = ROOT / "temp" / "_web_emojis_test"
shutil.rmtree(WORK, ignore_errors=True)
atexit.register(lambda: (gc.collect(), shutil.rmtree(WORK, ignore_errors=True)))
WORK.mkdir(parents=True)

WEB_DIR = ROOT / "ggbot" / "web" / "static"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
GIF = b"GIF89a" + b"\x00" * 40
OTHER = b"\x89PNG\r\n\x1a\n" + b"\x01" * 24   # 内容不同的一张图，用来验证按内容去重

EMOJI_DIR = WORK / "tool" / "emoji"
(EMOJI_DIR / "user").mkdir(parents=True, exist_ok=True)
(EMOJI_DIR / "happy.png").write_bytes(PNG)          # 新统一库：图直接放库目录
(EMOJI_DIR / "thumbs_up.png").write_bytes(PNG)
(EMOJI_DIR / "user" / "ok.gif").write_bytes(PNG)    # 旧机器的子目录里的图也算同一个库

db = WORK / "ggbot.db"
storage = Storage(db)
cfg = SimpleNamespace(
    db_path=db,
    temp_dir=WORK / "temp",
    tool_dir=WORK / "tool",
    reply={},
    log_level="DEBUG",
    data={"web": {"token": "tok", "log_level": "DEBUG"}},
    web_cfg={"token": "tok"},
)
cfg.get_by_path = lambda p: None
storage.get_or_create_session("group:AAAABBBB11112222", "group")


class Presence:
    def __init__(self):
        self.executor = ToolExecutor(cfg, storage, None, None)
        self.perms = None

    def status(self):
        return {"state": "offline", "sessions": []}


presence = Presence()
assert "send_emoji" in presence.executor.registry.tools, "表情三件套应能被注册表发现"
client = TestClient(server.create_app(cfg, storage, None, presence))
assert client.post("/api/login", json={"token": "tok"}).status_code == 200


def page(**kw):
    """表情页的一次读数：force=1 是让后端立刻重扫目录，不吃扫目录缓存。"""
    r = client.get("/api/page/emojis", params=kw)
    assert r.status_code == 200, r.text
    return r.json()["emojis"]


def files():
    return page(force=1)["items"]


# ---- 1) 列表：目录里有图就出现在这里，不分来源、描述先用文件名兜底 ----
d = page()
items = d["items"]
by_file = {x["file"]: x for x in items}
assert set(by_file) == {"happy.png", "thumbs_up.png", "user/ok.gif"}, items
assert by_file["happy.png"]["desc"] == "happy"
assert by_file["thumbs_up.png"]["desc"] == "thumbs up", "下划线当空格，方便关键词降级匹配"
assert all(set(x) == {"file", "desc", "added_at", "url", "use_count",
                      "last_used_at", "has_vec"} for x in items), "不回向量，也不回 source"
assert by_file["user/ok.gif"]["url"] == "/emoji/user/ok.gif"
assert d["mode"] == "keyword", "没配 embedding 时面板要说清现在靠字面匹配"
assert d["max_stickers"] and d["max_image_bytes"] == 8 * 1024 * 1024
print("[PASS] emojis_list")

# ---- 2) 浏览是只读的：不写索引、不建向量缓存（一进页面就重算向量是要卡死的） ----
assert not (EMOJI_DIR / "index.json").exists(), "浏览不该落索引"
assert not (EMOJI_DIR / "vectors.json").exists(), "浏览不该算向量"
assert not (EMOJI_DIR / "usage.json").exists(), "浏览不该写使用统计"
print("[PASS] browse_is_readonly")

# ---- 3) 图片路由：给得出图，也守得住目录 ----
got = client.get("/emoji/happy.png")
assert got.status_code == 200 and got.content == PNG, got.status_code
assert got.headers["content-type"].startswith("image/"), got.headers["content-type"]
assert "private" in got.headers.get("cache-control", ""), "素材图不该被公共缓存收下"
assert client.get("/emoji/nope.png").status_code == 404
assert client.get("/emoji/index.json").status_code == 404, "索引不是图片"
assert client.get("/emoji/%2e%2e%2f%2e%2e%2fggbot.db").status_code == 404, "不许从素材目录跳出去"
assert client.get("/emoji//etc/passwd").status_code != 200
print("[PASS] emoji_image_bounds")

# ---- 4) 没登录：读写都要挡 ----
anon = TestClient(server.create_app(cfg, storage, None, Presence()))
assert anon.get("/api/page/emojis").status_code == 401
assert anon.get("/emoji/happy.png").status_code == 401
assert anon.put("/emoji/happy.png", json={"desc": "偷改"}).status_code == 401
assert anon.delete("/emoji/happy.png").status_code == 401
assert anon.post("/api/emojis/import?name=a.png", content=PNG).status_code == 401
assert (EMOJI_DIR / "happy.png").read_bytes() == PNG, "未登录的写不该落盘"
print("[PASS] auth_required")

# ---- 5) 改描述：落索引、按新描述算向量（这里没配 embedding，只落文本） ----
r = client.put("/emoji/happy.png", json={"desc": "开心得跳起来，适合对方报喜"})
assert r.status_code == 200 and r.json()["ok"], r.text
idx = json.loads((EMOJI_DIR / "index.json").read_text(encoding="utf-8"))
assert idx["version"] == 4, idx
assert next(x for x in idx["items"] if x["file"] == "happy.png")["desc"] == "开心得跳起来，适合对方报喜"
assert client.put("/emoji/nope.png", json={"desc": "x"}).status_code == 404, "不在库里的图改不了"
assert client.put("/emoji/happy.png", json={"desc": "长" * 201}).status_code == 400
assert client.put("/emoji/thumbs_up.png", json={"desc": "  "}).json()["desc"] == "thumbs up", \
    "清空描述就退回文件名"
print("[PASS] edit_desc")

# ---- 6) 删素材：连图片文件一起删，只留记录等于没删 ----
r = client.delete("/emoji/user/ok.gif")
assert r.status_code == 200 and r.json()["removed"] == "user/ok.gif", r.text
assert not (EMOJI_DIR / "user" / "ok.gif").exists(), "目录是唯一真相，文件必须真的没了"
assert "user/ok.gif" not in {x["file"] for x in files()}
assert client.delete("/emoji/user/ok.gif").status_code == 404, "重复删除如实报错"
print("[PASS] delete_asset")

# ---- 7) 上传：原始字节进 body，按内容摘要去重，非图片拒收 ----
r = client.post("/api/emojis/import?name=%E7%8C%AB%E5%92%AA%E6%97%A0%E8%AF%AD.gif", content=GIF)
assert r.status_code == 200, r.text
out = r.json()
assert out["ok"] and out["desc"] == "猫咪无语", out
assert out["name"].endswith(".gif") and (EMOJI_DIR / out["name"]).is_file(), out
r2 = client.post("/api/emojis/import?name=whatever.png", content=GIF)
assert r2.json()["ok"] and "已经在库里" in r2.json()["note"], r2.json()
assert client.post("/api/emojis/import?name=x.txt", content=b"hello").status_code == 400
assert client.post("/api/emojis/import?name=x.png", content=b"").status_code == 400
assert out["name"] in {x["file"] for x in files()}, "上传完刷新就该看得见"
print("[PASS] import_upload")

# ---- 8) 扫目录缓存：库目录一变立刻重扫，没变时 TTL 内复用同一次结果 ----
store = presence.executor.registry.tools["send_emoji"].lib.store
store.files(force=True)
(EMOJI_DIR / "dropped.png").write_bytes(OTHER)
assert "dropped.png" in {x["file"] for x in page()["items"]}, \
    "往库目录丢一张图，不点刷新也该当场出现"
cached = store.files()
assert store.files() is cached, "目录没再变时 TTL 内复用同一次扫描（一进页面就重扫几千张才是卡）"
(EMOJI_DIR / "dropped.png").unlink()
assert "dropped.png" not in {x["file"] for x in files()}, "删掉的图刷新后就没了"
print("[PASS] scan_cache")

# ---- 9) 消息流页下线，但「最近消息」还在（仪表盘的读数带用）----
storage.add_message(
    "group:AAAABBBB11112222", "user", "s1", "在吗", None, "m1", 1, None, False, False,
    read_state=READ_READ, reply_state=REPLY_NONE, sender_name="小林",
)
assert storage.recent_messages_global(8), "仪表盘还在读这张表"
dash = client.get("/api/page/dash")
assert dash.status_code == 200 and len(dash.json()["recent"]) == 1, dash.text

html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
assert 'data-page="emojis"' in html and 'id="page-emojis"' in html
assert "/static/js/emojis.js" in html
assert 'data-page="messages"' not in html and 'id="page-messages"' not in html
assert (WEB_DIR / "js" / "messages.js").exists() is False
assert html.count('class="nav-item') == 10, "去掉消息流、加上表情包和人设，侧栏是 10 项"
for name in ("util.js", "nav.js", "poll.js", "refresh.js", "events.js", "sessions.js"):
    text = (WEB_DIR / "js" / name).read_text(encoding="utf-8")
    assert "refreshMessages" not in text and "#msg-" not in text, f"{name} 里还留着消息流的接线"
assert 'messages: [' not in (WEB_DIR / "js" / "util.js").read_text(encoding="utf-8")
print("[PASS] messages_page_gone")

# ---- 10) 一个统一库 + 面板动得动素材：接线齐全，但没有第二套状态 ----
js = (WEB_DIR / "js" / "emojis.js").read_text(encoding="utf-8")
assert "source" not in js and "内置" not in js and "收藏" not in js, "表情库里没有来源这回事"
assert "#emoji-source" not in js and 'id="emoji-source"' not in html
emoji_page = html.split('id="page-emojis"', 1)[1].split("</section>", 1)[0]
assert "内置" not in emoji_page and "收藏" not in emoji_page, "表情页里不能再挂来源分类"
for needle, why in (("paintEmojiGrid", "浏览"), ("renderEmojis", "页面读数"),
                    ("method: \"PUT\"", "改描述"),
                    ("method: \"DELETE\"", "删素材"), ("/api/emojis/import", "上传")):
    assert needle in js, f"emojis.js 里少了{why}的接线"
refresh_js = (WEB_DIR / "js" / "refresh.js").read_text(encoding="utf-8")
assert "renderEmojis(d.emojis)" in refresh_js, "表情页的读没接进页面快照"
events = (WEB_DIR / "js" / "events.js").read_text(encoding="utf-8")
assert 'emoji-file' in events and "uploadEmoji" in events, "上传入口没接线"
assert "emojis" not in re.search(r"const PAGE_LIVE = \{[^}]*\}", refresh_js).group(0), \
    "表情页吃轮询会把用户正在编辑的描述冲掉"
# 浏览页不该自己算向量：读走 rows()，只有工具动作与写入才用 items()
assert "lib.rows(" in (ROOT / "ggbot" / "web" / "readers.py").read_text(encoding="utf-8")
# 「刷新」就是要立刻重扫，不是再吃一次扫目录缓存
assert 'reloadPage("emojis", { force: "1" })' in events, "刷新按钮没走 force=1"
static = client.get("/static/js/emojis.js")
assert static.headers.get("cache-control") == "no-cache", \
    "前端文件要回源校验：改了不能让人抱着旧 JS 跑新页面"
assert client.get("/api/page/emojis").headers.get("cache-control") == "no-store"
print("[PASS] panel_management_wired")

print("\nweb_emojis: all checks passed")
