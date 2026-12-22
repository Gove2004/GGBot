"""浏览器冒烟（Playwright）：登录 → 实时上下文 → 会话详情 → 手机断点。

不在 run_regression 的自动发现范围（tests/regression/test_*.py），需要先装好
playwright 与 chromium：

    python -m pip install playwright
    python -m playwright install chromium
    python tests/e2e/test_web_smoke.py

脚本自己起一个临时 DB + uvicorn（随机本机端口），不碰线上数据。
"""

import base64
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import uvicorn
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.auth import Permissions  # noqa: E402
from ggbot.core.presence.context import ContextBuilder  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore  # noqa: E402
from ggbot.web import server  # noqa: E402

TOKEN = "e2e-token"
SID = "group:E2E000000000001"
TOTAL = 230  # 超过时间线单页 200，保证「载入更早」会出现


class Cfg:
    def __init__(self, root: Path):
        self.db_path = root / "ggbot.db"
        self.temp_dir = root
        self.tool_dir = root / "tool"
        self.log_file = root / "ggbot.log"
        self.reply = {}
        self.model = "stub"
        self.web_cfg = {"token": TOKEN, "cookie_secure": False, "trust_proxy": False}
        self.embedding = {"enabled": False, "model": "", "base_url": "", "api_key": "",
                          "batch_size": 8}
        self.memory = {"reconcile": False}
        self.vision = {"enabled": False, "model": "", "base_url": ""}
        self.llm = {"system_prompt": "你是测试人设", "model": "stub"}
        self.context = {"max_history_messages": 128}
        self.permissions = {"default_level": 1}
        self.storage_cfg = {}
        self.data = {"web": {"token": TOKEN, "log_level": "DEBUG"},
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


class Presence:
    executor = None

    def status(self):
        return {"state": "offline", "sessions": [], "online_sessions": 0,
                "default_level": 1}


class StubExecutor:
    """上下文页读工具 schema；其余页面的数据读取走同一对象的空工具表。"""

    def __init__(self, schemas):
        self._schemas = schemas
        self.registry = SimpleNamespace(tools={})

    def schemas(self):
        return self._schemas

    def list_tools(self):
        return []


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for(fn, timeout=15.0, interval=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if fn():
            return True
        time.sleep(interval)
    return False


def wait_count(page, selector, predicate, timeout=10.0):
    """轮询元素数量；CSP 禁止 page.wait_for_function 的 eval，只能从 Python 侧等。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        n = page.locator(selector).count()
        if predicate(n):
            return n
        page.wait_for_timeout(100)
    return page.locator(selector).count()


def images_loaded(page, selector) -> bool:
    """图片真的解码出来了：仅数 <img> 会把 404 / CSP 拦截 / 签名失效也算通过。"""
    try:
        return bool(page.locator(selector).evaluate_all(
            "els => els.length > 0 && els.every(e => e.complete && e.naturalWidth > 0)"))
    except Exception as exc:  # noqa: BLE001
        print("  image eval failed:", exc)
        return False


failures = []


def check(name, ok, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' · ' + str(detail)) if detail else ''}")
    if not ok:
        failures.append(name)


with tempfile.TemporaryDirectory(prefix="ggbot_e2e_") as td:
    work = Path(td)
    cfg = Cfg(work)
    storage = Storage(cfg.db_path)
    storage.get_or_create_session(SID, "group")
    due = int(time.time()) + 7200
    schedule_id = storage.add_schedule(
        "task", "user", "e2e 日程键盘", due, due, None, "session", SID,
        "u1", "小明", "e2e 日程键盘", "", 1, True, "public", "user")
    cfg.log_file.write_text(
        "2026-12-07 12:00:00,000 | INFO  | 系统#0000  | e2e 日志一\n", encoding="utf-8")
    png = work / "emoji" / "pixel.png"
    png.parent.mkdir(parents=True, exist_ok=True)
    png.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2ZQAAAABJRU5ErkJggg=="))
    for i in range(TOTAL):
        attachments = None
        if i == TOTAL - 1:  # 最新一条带图片附件：时间线首屏就能看到
            attachments = [{"content_type": "image/png", "filename": "pixel.png",
                            "size": png.stat().st_size, "url": "",
                            "local_path": str(png), "asr_text": ""}]
        # 最后一条保持 waiting：实时上下文以它为本轮待处理输入；其余已回消息进历史窗口
        state = {} if i == TOTAL - 1 else {"read_state": "read", "reply_state": "answered"}
        storage.add_message(SID, "user", "u1", f"e2e message {i}", sender_name="小明",
                            attachments=attachments, **state)
    memory = MemoryStore(cfg, storage, None)
    presence = Presence()
    presence.perms = Permissions(cfg, storage)
    presence.context = ContextBuilder(cfg, storage, None)
    tool_schema = [{"type": "function", "function": {
        "name": "send_text", "description": "发送群聊正文",
        "parameters": {"type": "object", "properties": {"content": {"type": "string"}}}}}]
    presence.executor = StubExecutor(tool_schema)
    app = server.create_app(cfg, storage, memory, presence)

    port = free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                        log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    assert wait_for(lambda: srv.started, 20), "uvicorn 没起来"

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("console", lambda msg: print("  console:", msg.text) if msg.type == "error" else None)

            page.goto(base, wait_until="networkidle")
            page.fill("#login-token", TOKEN)
            page.click("#login-form button[type='submit']")
            page.wait_for_selector("#app:not(.hidden)", timeout=10000)
            check("login", True)
            check("dashboard overview", page.locator("#page-dash .master-detail").count() == 0
                  and page.locator("#page-dash .dash-overview").count() == 1
                  and page.is_visible("#dash-hero") and page.is_visible("#env-db"))

            # 记忆页只展示、检索、编辑和删除已有条目，不再放上下文子视图
            page.click('.nav-item[data-page="memory"]')
            wait_for(lambda: "加载中" not in page.locator("#mem-total").inner_text(), 10)
            check("memory add entry removed",
                  page.locator('[data-action="memory-new"]').count() == 0
                  and page.locator("#mem-add").count() == 0)
            check("memory flat ledger", page.locator("#page-memory .master-detail").count() == 0
                  and page.locator("#memory-detail").count() == 0)
            check("memory no context subview",
                  page.locator('[data-action="memory-tab"]').count() == 0
                  and page.locator("#page-memory [data-context-live]").count() == 0
                  and page.is_visible("#page-memory .mem-ledger"))

            page.click('.nav-item[data-page="context"]')
            page.wait_for_selector("#page-context .ctx-live-body", timeout=10000)
            check("context sidebar page", page.is_visible("#page-context")
                  and not page.is_visible("#page-memory")
                  and page.locator("#page-context .master-detail").count() == 0
                  and page.locator(".ctx-pick").count() == 0
                  and page.locator("#context-session").count() == 1)
            detail_text = page.locator("#page-context [data-context-live]").inner_text()
            check("context archive button", page.is_visible('[data-action="context-archive"]'))
            check("context live tag", "实时" in detail_text and "上下文" in detail_text)
            check("context pending input", "你收到了一条新消息" in detail_text
                  and "e2e message 229" in detail_text)
            check("context history", "e2e message 228" in detail_text)
            check("context system prompt", "你是测试人设" in detail_text)
            check("context tools", "send_text" in detail_text and "工具 · 1 个" in detail_text)

            # 提示词页：人设编辑器 + 只读内置提示词库（三组八条，原生 details 折叠）
            page.click('.nav-item[data-page="persona"]')
            wait_for(lambda: page.locator("#prompt-lib .prompt-item").count() >= 8, 10)
            check("prompt nav label",
                  "提示词" in page.locator('.nav-item[data-page="persona"]').inner_text())
            check("prompt lib groups",
                  page.locator("#prompt-lib .prompt-group").count() == 3)
            check("prompt lib items",
                  page.locator("#prompt-lib .prompt-item").count() == 8)
            first = page.locator("#prompt-lib .prompt-item").first
            first.locator("summary").click()
            check("prompt lib expand",
                  "你收到了一条新消息" in first.locator(".prompt-text").inner_text())
            check("persona editor intact",
                  page.input_value("#persona-text") == "你是测试人设")

            # 日程页只喂会话下拉、不重画隐藏的会话列表；这里确认这条新路径能正常出页
            page.click('.nav-item[data-page="schedule"]')
            wait_for(lambda: "加载中" not in page.locator("#schedule-body").inner_text(), 10)
            check("schedule page", page.locator("#schedule-count").inner_text().startswith("在排"))
            check("schedule session options",
                  page.locator("#schedule-session option").count() >= 2)
            widths = page.evaluate("""() => {
                const root = document.querySelector('#page-schedule .master-detail');
                return [root.querySelector('.list-pane').getBoundingClientRect().width,
                        root.querySelector('.detail-pane').getBoundingClientRect().width];
            }""")
            check("desktop schedule list leads", widths[0] > widths[1] + 80, widths)

            # 日程行本身负责选中：role=button + Enter 可开详情；删除只在右栏，行内不再嵌按钮
            row = page.locator("#schedule-body .schedule-item").first
            check("schedule row semantics",
                  row.get_attribute("role") == "button"
                  and row.get_attribute("tabindex") == "0"
                  and page.locator("#schedule-body .schedule-item button").count() == 0)
            row.focus()
            page.keyboard.press("Enter")
            check("schedule keyboard", wait_for(
                lambda: "e2e 日程键盘" in page.locator("#schedule-detail").inner_text(), 5))
            check("schedule aria-current",
                  page.locator("#schedule-body .schedule-item[aria-current='true']").count() == 1)

            # 轮询只换变化的那一行：正文更新后焦点仍在同一条，不整块重画
            page.locator("#schedule-body .schedule-item").first.focus()
            storage.update_schedule(schedule_id, content="e2e 日程键盘（已改）")
            check("schedule incremental", wait_for(
                lambda: "已改" in page.locator("#schedule-body").inner_text(), 10))
            check("schedule poll keeps focus",
                  page.evaluate("document.activeElement && document.activeElement.dataset.id")
                  == str(schedule_id))

            # 确认弹窗没有输入框时，初始焦点应在「取消」，而不是右上角关闭或危险按钮
            page.click('#schedule-detail [data-action="schedule-delete"]')
            page.wait_for_selector("#modal-root:not(.hidden)", timeout=5000)
            check("confirm initial focus",
                  page.evaluate("document.activeElement.getAttribute('data-action')") == "confirm-no")
            page.click('#modal-foot [data-action="confirm-no"]')

            # 日志页：追加一行后轮询只补尾部，旧行不重复画
            page.click('.nav-item[data-page="logs"]')
            check("logs page", wait_for(lambda: page.locator("#log-body .log-line").count() == 1, 10))
            cfg.log_file.write_text(
                "2026-12-07 12:00:00,000 | INFO  | 系统#0000  | e2e 日志一\n"
                "2026-12-07 12:00:01,000 | WARNING | 系统#0000 | e2e 日志二\n",
                encoding="utf-8")
            check("logs incremental", wait_for(
                lambda: page.locator("#log-body .log-line").count() == 2, 6)
                and page.locator("#log-body").inner_text().count("e2e 日志一") == 1
                and "e2e 日志二" in page.locator("#log-body").inner_text())
            page.locator("#log-body .log-line").last.focus()
            page.keyboard.press("Enter")
            check("logs keyboard", wait_for(
                lambda: "e2e 日志二" in page.locator("#modal-body").inner_text(), 5))
            page.keyboard.press("Escape")
            check("logs modal closes", wait_for(
                lambda: "hidden" in (page.locator("#modal-root").get_attribute("class") or ""), 5))
            # 筛选后 0 条命中也要说「命中 0」，不能退回成「最近 0 条」
            page.fill("#log-q", "e2e 没有这条")
            check("logs empty filter count", wait_for(
                lambda: page.locator("#log-count").inner_text().startswith("命中 0"), 6))
            page.fill("#log-q", "")
            page.select_option("#log-level", "ERROR")
            check("logs empty level count", wait_for(
                lambda: page.locator("#log-count").inner_text().startswith("命中 0"), 6))
            page.select_option("#log-level", "DEBUG")

            # 成员页只展示与调整已有成员，不再提供手动添加入口
            page.click('.nav-item[data-page="permissions"]')
            wait_for(lambda: "未登记成员默认" in page.locator("#perm-sub").inner_text(), 10)
            check("actor add entry removed",
                  page.locator('[data-action="actor-new"]').count() == 0)

            page.click('.nav-item[data-page="tools"]')
            page.wait_for_selector("#tool-cats", timeout=10000)
            check("tool category select",
                  page.evaluate("document.querySelector('#tool-cats').tagName === 'SELECT'"))
            check("tool category options",
                  wait_for(lambda: page.locator("#tool-cats option").count() >= 1, 10))
            check("tools card grid", page.locator("#tool-list.tool-grid").count() == 1
                  and page.locator("#page-tools .master-detail").count() == 0)
            page.evaluate("""() => {
                renderToolsPage([{name: "send_text", category: "core", description: "发送正文",
                    config: {}, enabled: true, toggleable: true, min_level: 1,
                    level_default: 1, ai_facing: true}]);
            }""")
            check("tool card fully inline", page.locator("#tool-list .tool-card").count() == 1
                  and page.locator("#tool-list .tool-card [data-action='tool-toggle']").count() == 1
                  and page.locator("#tool-list .tool-card [data-tool-level]").count() == 1)

            page.click('.nav-item[data-page="emojis"]')
            page.wait_for_selector("#emoji-body.emoji-grid", timeout=10000)
            wait_for(lambda: "加载中" not in page.locator("#emoji-body").inner_text(), 10)
            check("emoji flat wall", page.locator("#page-emojis .master-detail").count() == 0
                  and page.locator('#page-emojis [data-action="emoji-upload"]').count() == 0)
            page.evaluate("""() => {
                state.emojiItems = [{file: "ggbot.png", url: "/static/img/ggbot.png", desc: "测试表情",
                    added_at: 0, use_count: 0, has_vec: false}];
                state.emojiMode = "none";
                paintEmojiGrid();
            }""")
            page.locator("#emoji-body .emoji-item").first.click()
            check("emoji modal detail", wait_for(
                lambda: page.locator("#modal-body #emoji-desc").count() == 1, 5))
            page.keyboard.press("Escape")
            wait_for(lambda: "hidden" in (page.locator("#modal-root").get_attribute("class") or ""), 5)

            page.click('.nav-item[data-page="sessions"]')
            page.wait_for_selector(f'.session-item[data-sid="{SID}"]', timeout=10000)
            check("sessions hide global/system",
                  page.locator('.session-item[data-sid="global:timeline"]').count() == 0
                  and page.locator('.session-item[data-sid="system:0000"]').count() == 0)
            page.set_viewport_size({"width": 390, "height": 844})
            check("mobile topbar menu mode",
                  page.locator("#m-back:not(.is-back)").count() == 1
                  and page.locator("#m-back").get_attribute("aria-label") == "打开导航")
            page.click("#m-back")
            wait_for(lambda: page.is_visible("#sidebar"), 5)
            check("mobile nav opens", page.locator("#app.m-nav").count() == 1)
            page.click('[data-action="close-mobile-nav"]')
            wait_for(lambda: page.is_visible("#page-sessions"), 5)
            check("mobile nav closes back", page.locator("#app.m-list").count() == 1)
            page.click(f'.session-item[data-sid="{SID}"]')
            page.wait_for_selector("#page-sessions .master-detail.show-detail", timeout=10000)
            page.wait_for_selector("#session-detail .chat", timeout=10000)
            check("mobile detail visible", page.is_visible("#session-detail .chat"))
            check("mobile topbar back mode",
                  page.locator("#m-back.is-back").count() == 1
                  and page.locator("#m-back").get_attribute("aria-label") == "返回列表")
            check("mobile list hidden", not page.is_visible("#page-sessions .list-pane"))
            cols = page.evaluate(
                "getComputedStyle(document.querySelector('#page-sessions .master-detail')).display")
            check("mobile drilldown", cols == "block", cols)
            check("session image attachment",
                  wait_for(lambda: images_loaded(page, "#session-detail .attach-image img"), 10))

            # 会话详情每页 100 条：230 条要点两次才能翻完
            for _ in range(3):
                prev = page.locator("#session-detail .chat").count()
                if prev >= TOTAL:
                    break
                page.click('[data-action="session-more"]')
                # 条件等待新一页真正渲染出来，不用固定睡眠赌时间
                wait_count(page, "#session-detail .chat",
                           lambda n, t=min(prev + 100, TOTAL): n >= t, timeout=5)
            chats = wait_count(page, "#session-detail .chat", lambda n: n >= TOTAL)
            check("mobile session load older", chats == TOTAL, chats)
            check("no page errors", not errors, errors[:2])

            browser.close()
    finally:
        srv.should_exit = True
        thread.join(timeout=10)
        storage.close()

print("\nweb smoke: " + ("ALL PASS" if not failures else f"FAILED {failures}"))
sys.exit(0 if not failures else 1)
