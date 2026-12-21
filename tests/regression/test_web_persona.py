"""面板「提示词」页回归：人设可读、可存、可回默认，且常驻对象立刻生效；内置提示词库只读展示。

读走提示词页的快照（GET /api/page/persona 里的 system_prompt 与 prompts），写走 POST /api/system-prompt；
两边都断言 ContextBuilder.system_prompt 现读到同一份，最后检查前端接线。
"""
import atexit
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.config import ALLOWED_SETTINGS, SYSTEM_PROMPT_MAX_CHARS, Config
from ggbot.core.outbox import Outbox
from ggbot.core.presence import SYSTEM_TEMPLATE, PresenceManager
from ggbot.web.server import create_app

TMP = Path(tempfile.mkdtemp(prefix="ggbot_persona_"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
CFG_PATH = TMP / "config.json"
TOKEN = "persona-token"

BASE = {
    "appid": "app-id", "appsecret": "app-secret",
    "llm": {
        "base_url": "https://example.invalid/v1", "api_key": "key", "model": "chat-model",
        "request": {"temperature": 0.6},
        "context": {"max_history_messages": 128, "token_budget": 2000},
    },
    "behavior": {"presence": {}, "reply": {}, "backlog": {}},
    "storage": {"temp_dir": str(TMP / "temp"), "db_path": str(TMP / "test.db")},
    "web": {"host": "127.0.0.1", "port": 11029, "token": TOKEN, "log_level": "INFO"},
}


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


def write_raw(cfg_dict):
    CFG_PATH.write_text(json.dumps(cfg_dict, ensure_ascii=False), encoding="utf-8")


def persona_view(d):
    """把内置默认整段隐掉，只留断言关心的字段（不然 PASS 行里塞满提示词）。"""
    return {k: (f"<{len(v)}字>" if k == "default" else v) for k, v in d.items()}


# 1. 老配置里没有 llm.system_prompt：加载时补一个空串，面板才写得进去
write_raw(json.loads(json.dumps(BASE)))
check("key_absent_before", "system_prompt" not in
      json.loads(CFG_PATH.read_text(encoding="utf-8"))["llm"])
cfg = Config(CFG_PATH)
check("migrate_backfill", cfg.llm.get("system_prompt") == "", cfg.llm.get("system_prompt"))
check("backfill_saved_to_disk",
      json.loads(CFG_PATH.read_text(encoding="utf-8"))["models"]["chat"]["system_prompt"] == "")

# 2. 留空 = 用代码里的内置默认；改了立刻生效（同一个常驻对象，不重建）
pm = PresenceManager(cfg, None, None, SimpleNamespace(outbox=Outbox(cfg, None)), None,
                     memory=object())
check("empty_uses_builtin", pm.context.system_prompt == SYSTEM_TEMPLATE)
cfg.set_by_path("models.chat.system_prompt", "   ")  # 全空白也算留空
check("whitespace_uses_builtin", pm.context.system_prompt == SYSTEM_TEMPLATE)
cfg.set_by_path("models.chat.system_prompt", "你是一只只说三句话的猫。")
check("custom_live_read", pm.context.system_prompt == "你是一只只说三句话的猫。", pm.context.system_prompt)

# 3. 接口：没登录读不到（人设的读收在人设页的快照里）
client = TestClient(create_app(cfg, None, None, None))
check("api_needs_token", client.get("/api/page/persona").status_code == 401)
hdr = {"X-Token": TOKEN}


def persona_read():
    return client.get("/api/page/persona", headers=hdr).json()["system_prompt"]


d = persona_read()
check("api_get_custom", d["custom"] == "你是一只只说三句话的猫。" and d["is_custom"] is True, persona_view(d))
check("api_get_default_is_builtin", d["default"] == SYSTEM_TEMPLATE
      and d["effective"] == "你是一只只说三句话的猫。")
check("api_get_max_chars", d["max_chars"] == SYSTEM_PROMPT_MAX_CHARS)

# 4. 保存：内存 + 磁盘同时更新，常驻对象无需重启就换上新人设
saved = client.post("/api/system-prompt", headers=hdr,
                    json={"prompt": "你是一个话很少的机器人。"}).json()
check("api_post_echo", saved["custom"] == "你是一个话很少的机器人。"
      and saved["is_custom"] is True, persona_view(saved))
check("api_post_live_read", pm.context.system_prompt == "你是一个话很少的机器人。")
check("api_post_on_disk",
      json.loads(CFG_PATH.read_text(encoding="utf-8"))["models"]["chat"]["system_prompt"]
      == "你是一个话很少的机器人。")
check("api_post_restart_free",
      persona_read()["effective"]
      == "你是一个话很少的机器人。")

# 5. 清空 = 回到内置默认
cleared = client.post("/api/system-prompt", headers=hdr, json={"prompt": ""}).json()
check("api_clear_falls_back", cleared["is_custom"] is False
      and cleared["effective"] == SYSTEM_TEMPLATE and pm.context.system_prompt == SYSTEM_TEMPLATE)

# 6. 超长拦截（前端也会挡，后端这道是防线）
r = client.post("/api/system-prompt", headers=hdr,
                json={"prompt": "字" * (SYSTEM_PROMPT_MAX_CHARS + 1)})
check("api_rejects_too_long", r.status_code == 400, f"{r.status_code} {r.text[:80]}")
check("api_limit_accepted", client.post(
    "/api/system-prompt", headers=hdr,
    json={"prompt": "字" * SYSTEM_PROMPT_MAX_CHARS}).status_code == 200)
client.post("/api/system-prompt", headers=hdr, json={"prompt": ""})

# 7. 人设走独立路由，通用设置白名单里没有它（免得两处都能改）
check("not_in_allowed_settings", "models.chat.system_prompt" not in ALLOWED_SETTINGS)
check("generic_route_rejects_it", client.post(
    "/api/config", headers=hdr,
    json=[{"path": "models.chat.system_prompt", "value": "偷改"}]).json()["rejected"]
    == ["models.chat.system_prompt"])
check("builtin_untouched", cfg.llm.get("system_prompt") == "")

# 8. 内置提示词库：人设之外的功能提示词全文都在快照里，文案与 prompts 层同源
from ggbot.prompts import (  # noqa: E402
    DEFAULT_VISION_PROMPT, EXTRACT_SYSTEM, LIFE_STATE_PREFIX, MERGE_SYSTEM,
    NEW_MESSAGE_PREFIX, PLACEHOLDER_HINT, RECONCILE_SYSTEM, SCHEDULE_BLOCK,
)
page = client.get("/api/page/persona", headers=hdr).json()
lib = page["prompts"]
texts = "\n".join(it["text"] for g in lib for it in g["items"])
for name, frag in (("extract", EXTRACT_SYSTEM), ("reconcile", RECONCILE_SYSTEM),
                   ("merge", MERGE_SYSTEM), ("schedule", SCHEDULE_BLOCK.strip()),
                   ("new_message", NEW_MESSAGE_PREFIX.strip()),
                   ("life_state", LIFE_STATE_PREFIX.strip()),
                   ("placeholder", PLACEHOLDER_HINT),
                   ("vision", DEFAULT_VISION_PROMPT)):
    check(f"lib_has_{name}", frag in texts)
check("lib_groups", [g["group"] for g in lib] == ["对话上下文", "记忆后台", "识图"], lib)
vision_item = lib[-1]["items"][0]
check("lib_vision_default", vision_item["is_custom"] is False
      and vision_item["default"] == DEFAULT_VISION_PROMPT)
check("lib_no_write_route", client.post("/api/prompts", headers=hdr, json={}).status_code
      in (404, 405))

# 9. 前端接线：导航项、页面、脚本、路由表都在，且编辑框不吃通用配置的 data-path
STATIC = Path(__file__).resolve().parents[2] / "ggbot" / "web" / "static"
html = (STATIC / "index.html").read_text(encoding="utf-8")
check("nav_item", 'data-page="persona"' in html and "<span>提示词</span>" in html)
check("page_section", 'id="page-persona"' in html and 'id="persona-text"' in html)
check("prompt_lib_section", 'id="prompt-lib"' in html)
check("script_tag", '/static/js/persona.js' in html)
textarea = [ln for ln in html.splitlines() if 'id="persona-text"' in ln][0]
check("textarea_no_data_path", "data-path" not in textarea, textarea.strip())
check("page_meta", 'persona: "提示词"' in (STATIC / "js" / "util.js").read_text(encoding="utf-8"))
nav = (STATIC / "js" / "nav.js").read_text(encoding="utf-8")
check("nav_reads_page_snapshot", "reloadPage(name)" in nav and "refreshPersona" not in nav)
events = (STATIC / "js" / "events.js").read_text(encoding="utf-8")
check("actions_wired", all(k in events for k in
                           ("refresh-persona", "persona-default", "persona-save")))
# 「重载」按钮是明确要拉的一次，带参数才能绕过编辑中的暂缓（见 refresh.js 的 PAGE_HOLD）
check("reload_bypasses_hold", 'reloadPage("persona", { force: "1" })' in events)

refresh_all = (STATIC / "js" / "refresh.js").read_text(encoding="utf-8")
# 1 秒轮询与页面定时器都不能碰编辑器：正在打字的时候后端值会把改动冲掉
poll = (STATIC / "js" / "poll.js").read_text(encoding="utf-8")
page_live = re.search(r"const PAGE_LIVE = \{[^}]*\}", refresh_all).group(0)
check("not_polled", "persona" not in poll and "persona" not in page_live, page_live)
check("held_while_dirty", "persona: () => personaDirty()" in refresh_all)
check("rendered_from_snapshot", "applyPersona(d.system_prompt)" in refresh_all
      and "renderPromptLib(d.prompts)" in refresh_all)
persona_js = (STATIC / "js" / "persona.js").read_text(encoding="utf-8")
check("dirty_fn", "function personaDirty()" in persona_js)
check("prompt_lib_fn", "function renderPromptLib(" in persona_js)

CFG_PATH.unlink(missing_ok=True)
print("ALL PASS")
