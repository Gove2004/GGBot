"""日志筛选回归：等级门槛 + 先筛后截 + 大小写不敏感（面板「筛选失效」的口径锁定）。

覆盖修复口径：
- 等级是门槛不是等值：选 INFO 得到 INFO/WARNING/ERROR/CRITICAL，选 ERROR 只剩 ERROR 及以上
- 先按等级筛、后截断：老日志里的 WARNING 不会被最近的 DEBUG 噪声挤掉
- 会话/内容筛选扫整段等级合格流（tail_log(lines=None)），命中数在 total 里给全，logs 只回最近 N 行
- 会话/内容匹配忽略大小写；解析不出格式的行（traceback 续行）也走同一套筛选，不再绕过
- 无等级列的行继承上一条等级：选 WARNING 时堆栈正文跟着报错第一行一起出
"""

import atexit
import gc
import shutil
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.util.logging_setup import _line_level, tail_log
from ggbot.web import server

WORK = ROOT / "temp" / "_log_filter_test"
shutil.rmtree(WORK, ignore_errors=True)
atexit.register(lambda: (gc.collect(), shutil.rmtree(WORK, ignore_errors=True)))
WORK.mkdir(parents=True)

LOG = WORK / "ggbot.log"


def line(ts: str, lvl: str, sess: str, msg: str) -> str:
    """按 FMT 的宽度拼一行（等级 -5、会话 -10），和真实日志文件一致。"""
    return f"{ts} | {lvl:<5} | {sess:<10} | {msg}"


GROUP = "群聊" + "8825F8A7"
OTHER = "群聊" + "AAAA1111"

# 3000 行 DEBUG 噪声压在前面：那条 WARNING 在老口径里（先截 400 行）永远搜不到
body = [line(f"2026-10-30 08:00:{i % 60:02d},000", "DEBUG", OTHER, f"噪声 {i}") for i in range(3000)]
body.insert(10, line("2026-10-30 07:00:00,000", "WARNING", GROUP, "提醒到期触发 #7（很久以前的一次告警）"))
body.append(line("2026-10-30 09:00:00,000", "ERROR", GROUP, "被动回复失败，降级主动发送"))
body.append("Traceback (most recent call last):")
body.append("  File \"x.py\", line 1, in <module>")
body.append(line("2026-10-30 09:00:01,000", "INFO", OTHER, "普通一行"))
LOG.write_text("\n".join(body) + "\n", encoding="utf-8")

# ---- 1) 等级门槛（不是等值匹配）----
assert _line_level(line("2026-10-30 09:00:00,000", "INFO", GROUP, "x")) == 20
assert _line_level(line("2026-10-30 09:00:00,000", "DEBUG", GROUP, "x")) == 10
assert _line_level("Traceback (most recent call last):") == 0

debug_all = tail_log(LOG, None, level="DEBUG")
assert len(debug_all) == len(body), f"DEBUG = 全部行：{len(debug_all)} != {len(body)}"

info = tail_log(LOG, level="INFO")
assert not any("| DEBUG" in ln for ln in info), "INFO 门槛不该带 DEBUG 噪声"
assert any("很久以前的一次告警" in ln for ln in info), "先筛后截：老 WARNING 必须在"
assert any("降级主动发送" in ln for ln in info)
assert len(info) == 5, f"INFO 及以上 = 告警/报错/2 行堆栈/普通行，实得 {len(info)}"

warn = tail_log(LOG, level="WARNING")
assert [ln.split(" | ")[1].strip() for ln in warn if " | " in ln] == ["WARNING", "ERROR"], warn
assert len(warn) == 4, f"WARNING 及以上 = 告警+报错+堆栈 2 行，实得 {len(warn)}"
assert any("Traceback" in ln for ln in warn), "堆栈续行继承上一条 ERROR，不能掉"

err = tail_log(LOG, level="ERROR")
assert len(err) == 3 and err[0].split(" | ")[1].strip() == "ERROR", err
assert err[1].startswith("Traceback") and err[2].startswith("  File"), err
assert not any("很久以前" in ln for ln in err), "WARNING 低于 ERROR 门槛，不该被搜到"

# ---- 2) 截断只在筛完之后 ----
assert len(tail_log(LOG, 1, level="INFO")) == 1
assert tail_log(LOG, 2, level="INFO")[-1] == info[-1], "截的是筛完的尾部 N 行"
assert len(tail_log(LOG, None, level="INFO")) == len(info), "lines=None = 不截断"
assert tail_log(WORK / "不存在.log") == []

# ---- 3) 日志页读数：会话/内容筛选扫全文，total 给命中总数 ----


class Cfg:
    def __init__(self):
        from ggbot.core.storage import Storage

        self.db_path = WORK / "ggbot.db"
        self.storage = Storage(self.db_path)
        self.temp_dir = WORK
        self.tool_dir = WORK / "tool"
        self.reply = {}
        self.log_file = LOG
        self.web_cfg = {"token": "tok"}
        self.data = {"web": {"token": "tok", "log_level": "INFO"}}

    def get_by_path(self, path):
        node = self.data
        for key in path.split("."):
            node = node.get(key) if isinstance(node, dict) else None
        return node

    def set_by_path(self, path, value):
        return True

    def save(self):
        return None


from ggbot.core.auth import Permissions  # noqa: E402
from tool import ToolExecutor  # noqa: E402

cfg = Cfg()
perms = Permissions(cfg, cfg.storage)
ex = ToolExecutor(cfg, cfg.storage, None, None)


class Presence:
    executor = ex
    perms = perms

    def status(self):
        return {"state": "offline", "sessions": [], "default_level": 2}


client = TestClient(server.create_app(cfg, cfg.storage, object(), Presence()))
assert client.post("/api/login", json={"token": "tok"}).status_code == 200


def get(**kw):
    # 日志页的读收在 /api/page/logs 里，这一份数据叫 logs
    r = client.get("/api/page/logs", params=kw)
    assert r.status_code == 200, r.text
    return r.json()["logs"]


d = get(lines=400, level="INFO")
assert d["total"] == 5 and len(d["logs"]) == 5
assert {x["level"] for x in d["logs"]} >= {"WARNING", "ERROR", "INFO"}

# 会话筛选：小写 8 位 id 也要能命中大写日志（旧口径大小写敏感 + 只在 400 行窗口里找）
d = get(lines=400, level="DEBUG", session="8825f8a7")
assert d["total"] == 2, f"会话命中 2 条（告警+报错），实得 {d['total']}"
assert all(GROUP in x["session"] for x in d["logs"])

# 内容筛选：搜到 3000 行噪声之前的老 WARNING —— 这正是「筛选失效」的现象
d = get(lines=400, level="DEBUG", q="很久以前")
assert d["total"] == 1 and "提醒到期触发" in d["logs"][0]["content"], d
d = get(lines=400, level="DEBUG", q="traceback")
assert d["total"] == 1, f"内容匹配忽略大小写：{d['total']}"
d = get(lines=400, level="DEBUG", q="不存在的内容")
assert d["total"] == 0 and d["logs"] == []

# 关键词 + 等级一起用：等级先筛，关键词在筛完的流里搜
d = get(lines=400, level="WARNING", q="降级")
assert d["total"] == 1 and d["logs"][0]["level"] == "ERROR"
d = get(lines=400, level="ERROR", q="很久以前")
assert d["total"] == 0, "WARNING 已低于 ERROR 门槛，不该被搜到"

# total 与 logs 分开：筛完还有更多命中时，logs 只回最近 N 行
d = get(lines=3, level="DEBUG")
assert d["total"] == len(d["logs"]) == 3, d
d = get(lines=3, level="DEBUG", q="噪声")
assert d["total"] == 3000 and len(d["logs"]) == 3, (d["total"], len(d["logs"]))
assert d["file"].endswith("ggbot.log")

# 解析不出格式的行不再绕过筛选：默认归系统标签，按会话筛时要能被筛掉
d = get(lines=400, level="DEBUG", session="8825F8A7", q="call")
assert d["total"] == 0, "堆栈续行属于系统标签，不能混进会话筛选结果"

cfg.storage.close()
print("OK: log level threshold, filter-before-truncate, page/logs session/q/case")
