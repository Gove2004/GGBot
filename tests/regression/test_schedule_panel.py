"""阶段 4：日程页把今天的时间线并进任务页，系统会话能回看日程记录。"""

import atexit
import gc
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.presence import day_script  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402
from ggbot.util.session import SYSTEM_SESSION_ID  # noqa: E402
from ggbot.web import server  # noqa: E402
from tool.schedule.schedule import DEFAULT_CONFIG, Schedules  # noqa: E402

WORK = Path(tempfile.mkdtemp())
atexit.register(lambda: (gc.collect(), shutil.rmtree(WORK, ignore_errors=True)))


class FakeRT:
    def __init__(self, storage):
        self.storage = storage

    def load_config(self, name, defaults=None):
        return {**DEFAULT_CONFIG, **(defaults or {})}


class Presence:
    def __init__(self, rt):
        self.executor = SimpleNamespace(rt=rt)
        self.perms = None

    def status(self):
        return {"state": "offline", "sessions": []}


class Cfg:
    def __init__(self):
        self.db_path = WORK / "ggbot.db"
        self.storage = Storage(self.db_path)
        self.temp_dir = WORK
        self.tool_dir = WORK / "tool"
        self.reply = {}
        self.log_file = WORK / "ggbot.log"
        self.web_cfg = {"token": "tok"}
        self.data = {"web": {"token": "tok", "log_level": "DEBUG"}}

    def get_by_path(self, path):
        node = self.data
        for key in path.split("."):
            node = node.get(key) if isinstance(node, dict) else None
        return node

    def set_by_path(self, path, value):
        return True

    def save(self):
        return None


def main() -> None:
    cfg = Cfg()
    st = cfg.storage
    day = day_script.today()
    day_script.ensure_day(st, day)
    # 旧 Task 迁过来后是 done；默认「全部」视图必须能看到它，不能只显示在排
    st.add_schedule("task", "user", "已经跑完的旧任务", int(time.time()) - 120,
                    session_id="group:old", owner="old-user", owner_name="旧用户",
                    origin="user", times=0, status="done", fired_count=1)
    client = TestClient(server.create_app(cfg, st, object(), Presence(FakeRT(st))))
    assert client.post("/api/login", json={"token": "tok"}).status_code == 200

    body = client.get("/api/page/schedule").json()["schedules"]
    assert body["day"] == day, body.get("day")
    assert any(r["content"] == "已经跑完的旧任务" for r in body["items"]), \
        "默认视图应包含历史 Task"
    tl = body["timeline"]
    assert tl, "日程页没有今天的时间线"
    assert len(tl) == len(st.list_day_plans(*day_script._day_bounds(day))), tl
    assert all(t["origin"] == "ai_nightly" for t in tl), tl
    assert all(t["start"] and t["end"] and t["event"] for t in tl), tl
    assert any(t["now"] for t in tl), "24 小时覆盖里总有一块是此刻"

    # 到点记录仍落系统会话，但系统会话不再出现在会话页列表里
    first = st.list_day_plans(*day_script._day_bounds(day))[0]
    Schedules(FakeRT(st))._record(first)
    assert st.get_session(SYSTEM_SESSION_ID)["message_count"] >= 1
    sessions = client.get("/api/page/sessions").json()["sessions"]
    assert all(s["id"] != SYSTEM_SESSION_ID for s in sessions), "系统会话又被列进会话页了"
    assert all(s["id"] != "global:timeline" for s in sessions), "全局会话又被列进会话页了"

    # 侧栏与页面标题已合并为「日程」
    html = (ROOT / "ggbot" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    assert "<span>日程</span>" in html and "今天的时间线" in html
    assert '<option value="all" selected>' in html, "日程页默认应看全部（含历史）"
    util = (ROOT / "ggbot" / "web" / "static" / "js" / "util.js").read_text(encoding="utf-8")
    assert 'schedule: ["日程"' in util, "PAGE_META 没改成日程"
    st.close()
    print("ALL PASS test_schedule_panel")


if __name__ == "__main__":
    main()
