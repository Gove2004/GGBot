"""版本号单一来源回归：升版只改 ggbot.__version__，面板显示的三处跟着变。

- `GET /` 返回的 HTML 里，标签页标题、登录卡、侧栏底部三处版本号都是新版本号，不留 {{VERSION}} 占位；
- 源文件 `index.html` 里仍是占位符（前端不写死第二份版本号，否则发版必漏改）。
"""

import atexit
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi.testclient import TestClient

import ggbot
from ggbot.web import server

ROOT = Path(__file__).resolve().parents[2]
TMP = Path(__file__).resolve().parent / "_version_badge"
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)

from ggbot.core.storage import Storage  # noqa: E402

DB = TMP / "g.db"
# 旧版本留下的测试库可能没有新的记忆列；每次重建，避免把迁移问题混进版本徽标用例
for p in (DB, Path(str(DB) + "-wal"), Path(str(DB) + "-shm")):
    p.unlink(missing_ok=True)
storage = Storage(DB)


class Cfg:
    temp_dir = TMP
    db_path = DB
    reply = {}
    web = {"token": "tok", "log_level": "INFO"}
    web_cfg = {"token": "tok", "log_level": "INFO"}
    log_file = TMP / "ggbot.log"
    tool_dir = TMP / "tool"

    def set_by_path(self, path, value):
        return True

    def save(self):
        return None


cfg = Cfg()
cfg.storage = storage
client = TestClient(server.create_app(cfg, storage, object(), SimpleNamespace(
    status=lambda: {"state": "offline", "sessions": [], "default_level": 2},
    perms=object(), executor=object())))
atexit.register(lambda: (client.close(), storage.close(), shutil.rmtree(TMP, ignore_errors=True)))

r = client.get("/")
assert r.status_code == 200, r.status_code
html = r.text
print("版本:", ggbot.__version__)
print("HTML 里出现新版本号:", html.count(ggbot.__version__), "处 | 残留占位:", "{{VERSION}}" in html)
assert html.count(ggbot.__version__) >= 3, html.count(ggbot.__version__)
assert "{{VERSION}}" not in html

src = (ROOT / "ggbot" / "web" / "static" / "index.html").read_text(encoding="utf-8")
assert src.count("{{VERSION}}") >= 3, src.count("{{VERSION}}")
# 源文件里不许出现当前版本号的样子（图标的路径坐标里有 "v3.5"、"3.5 9.5h17" 这种，先把 svg 整段摘掉）
plain = re.sub(r"<svg\b.*?</svg>", "", src, flags=re.S)
for hard in (f"v{ggbot.__version__}", f">{ggbot.__version__}<", f'="{ggbot.__version__}"'):
    assert hard not in plain, hard
print("源文件占位符:", src.count("{{VERSION}}"), "处")
print("[PASS] version_badge")
