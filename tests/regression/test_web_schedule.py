"""日程页回归：/api/page/schedule 快照的筛选与统计口径、改/取消/删/清理的边界、前端拆分后资源引用完整。

覆盖：
- 默认返回全部（含历史）；status=pending 只列在排（due_ts 从近到远）；
  status=all / 单个状态才含历史；失败停掉的（failed）默认也不在在排队列里
- items/total/offset 三者是同一份条件（「载入更多」靠 total 算还剩几页，口径不能分叉）
- stats 是全会话口径，不受当前筛选影响；limits 把工具侧的上限透给面板
- 取消只动 pending：非 pending 再点取消报 400，不存在的 id 报 404
- 改（PUT）：时间必须是将来且不超 max_days，正文不能空也不能超 max_content_chars，
  pending 与 failed 改得了（failed 改一次就是重新排上，失败计数跟着清零），其余终态报 400；
  巡检刚好抢先把这行跑掉 → 409
- 删（DELETE /{id}）物理删一行；批量清（DELETE /api/schedules）只碰终态，
  无条件和 status=pending 都要报 400
- 按保留期清理（POST /api/schedules/sweep）删掉落定够旧的历史，pending 一条不动
- 日程工具没挂载时：列表还看得了（limits 为空），但改/清理报 503
- 拆分后 index.html 引的每个 /static/ 文件都必须真实存在，且 js/ css/ 里没有一个文件是没被引用的
  （拆分漏文件时页面是白屏，肉眼回归容易看漏）
"""

import atexit
import gc
import re
import shutil
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.web import server  # noqa: E402
from tool.schedule.schedule import DEFAULT_CONFIG  # noqa: E402

WORK = ROOT / "temp" / "_web_schedule_test"
shutil.rmtree(WORK, ignore_errors=True)
atexit.register(lambda: (gc.collect(), shutil.rmtree(WORK, ignore_errors=True)))
WORK.mkdir(parents=True)

WEB_DIR = ROOT / "ggbot" / "web" / "static"

# 面板上限走的是 tool/schedule/config.json，测试里把正文压到 40 字好验边界
CFG = {**DEFAULT_CONFIG, "max_content_chars": 40, "max_days": 30,
       "keep_history_days": 30, "max_rows": 1000}


class FakeRT:
    """Schedules(rt) 需要的最小操作面：一张表 + 一份配置。"""

    def __init__(self, storage):
        self.storage = storage

    def load_config(self, name, defaults=None):
        return dict(CFG)


class Presence:
    def __init__(self, rt=None):
        self.executor = type("X", (), {"rt": rt})() if rt is not None else None
        self.perms = None

    def status(self):
        return {"state": "offline", "sessions": []}


class Cfg:
    def __init__(self):
        from ggbot.core.storage import Storage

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


cfg = Cfg()
st = cfg.storage
G, C = "group:AAAABBBB11112222", "c2c:CCCCDDDD33334444"
st.get_or_create_session(G, "group")
st.get_or_create_session(C, "c2c")
now = int(time.time())


def add(sid, owner, name, due, content, rule="", times=1):
    return st.add_schedule("task", "user", content, due, due, None, "session", sid,
                           owner, name, content, rule, times, True, "public", "user")


p1 = add(G, "11111111", "小林", now + 600, "带登山杖")
p2 = add(C, "33333333", "Gove", now + 120, "看下快递", rule="daily", times=5)
p3 = add(G, "11111111", "小林", now - 90, "交材料")
# 跑完的行的到期时间放到 10 天前，好验「按时间清历史」那一格
f1 = add(G, "22222222", "阿哲", now - 10 * 86400, "已经跑完的")
st.finish_schedule(f1, "done", "2026-10-20 14:00:00")
c1 = add(C, "33333333", "Gove", now - 7200, "取消掉的")
st.finish_schedule(c1, "cancelled")
e1 = add(G, "22222222", "阿哲", now - 900000, "很久以前过期")
st.finish_schedule(e1, "expired", "2026-01-01 10:00:00")
e2 = add(C, "33333333", "Gove", now - 900000, "也很旧的历史")
st.finish_schedule(e2, "done", "2026-01-02 10:00:00")

client = TestClient(server.create_app(cfg, st, object(), Presence(FakeRT(st))))
assert client.post("/api/login", json={"token": "tok"}).status_code == 200
print("[PASS] login")


def listing(**kw):
    # 日程页的快照里 schedules 这一份数据的口径，和旧的单独接口完全一致。
    # 面板默认是「全部（含历史）」，但这里验「在排」的分页/排序口径，默认就按 pending 取。
    kw.setdefault("status", "pending")
    r = client.get("/api/page/schedule", params=kw)
    assert r.status_code == 200, r.text
    return r.json()["schedules"]


# ---- 1) 默认返回全部（历史也看得到）；在排的到期近的排前面 ----
d = client.get("/api/page/schedule").json()["schedules"]
assert {x["id"] for x in d["items"]} == {p1, p2, p3, f1, c1, e1, e2}, d["items"]
assert d["total"] == 7, "默认视图应包含历史 Task"
d = listing()
assert [x["id"] for x in d["items"]] == [p3, p2, p1], d["items"]  # 过点的排最前，越近到期越前
assert d["total"] == 3 and d["offset"] == 0, d
assert all(x["status"] == "pending" for x in d["items"])
assert d["limits"]["max_pending"] == DEFAULT_CONFIG["max_pending"] and d["limits"]["max_content_chars"] == 40, d["limits"]
print("[PASS] default_all_and_pending_order")

# ---- 2) stats 是全会话口径，不跟着筛选变 ----
s = d["stats"]
assert s["pending"] == 3 and s["total"] == 7, s
assert s["cancelled"] == 1 and s["expired"] == 1 and s["done"] == 2 and s["failed"] == 0, s
assert s["overdue"] == 1, s  # p3 过点了
assert s["periodic"] == 1, s  # 只有 p2 带规则
assert listing(session_id=C)["stats"]["pending"] == 3, "stats 不受 session 筛选影响"
assert listing(status="all")["stats"]["pending"] == 3, "stats 不受 status 筛选影响"
# 「今天」不含已过点的：p1/p2 今天触发，p3 过点了只记在 overdue 里，不重复计一格
# （23:45 之后跑的话 p1/p2 落到明天，这一格就不强求）
if (now % 86400) < 86400 - 900:
    assert s["today"] == 2 and s["overdue"] == 1, s
print("[PASS] stats_global")

# ---- 3) 会话筛选 / 状态筛选 / 关键词 ----
d = listing(session_id=C)
assert [x["id"] for x in d["items"]] == [p2], d
assert d["total"] == 1, d
d = listing(status="all")
assert {x["id"] for x in d["items"]} == {p1, p2, p3, f1, c1, e1, e2}, d
assert d["total"] == 7, d
d = listing(status="done")
assert {x["id"] for x in d["items"]} == {f1, e2}, d
d = listing(q="快递")
assert [x["id"] for x in d["items"]] == [p2], d
d = listing(q="阿哲", status="all")
assert {x["id"] for x in d["items"]} == {f1, e1}, d
print("[PASS] filters")

# ---- 4) limit/offset 与 total 同一份口径（「载入更多」要算得准） ----
d = listing(limit=2)
assert [x["id"] for x in d["items"]] == [p3, p2], d
assert d["total"] == 3, "total 是整份条件的行数，不是本页条数"
d = listing(limit=2, offset=2)
assert [x["id"] for x in d["items"]] == [p1], d
assert listing(limit=0)["total"] == 3 and listing(limit=5000)["total"] == 3
print("[PASS] paging")

# ---- 5) rule_label 由后端算好，面板不再自己映射 ----
d = listing()
by_id = {x["id"]: x for x in d["items"]}
assert by_id[p1]["rule_label"] == "一次性", by_id[p1]
assert by_id[p2]["rule_label"] == "每天", by_id[p2]
print("[PASS] rule_label")

# ---- 6) 取消：pending 变 cancelled，在排视图里消失 ----
assert client.post(f"/api/schedules/{p1}/cancel").status_code == 200
assert st.get_schedule(p1)["status"] == "cancelled"
assert [x["id"] for x in listing()["items"]] == [p3, p2], "取消后在排视图只剩两条"
assert listing(status="all")["stats"]["cancelled"] == 2
# 取消的边界：非 pending 不再取消、不存在的 id 404
r = client.post(f"/api/schedules/{f1}/cancel")
assert r.status_code == 400 and "done" in r.json()["detail"], r.text
assert client.post("/api/schedules/999999/cancel").status_code == 404
print("[PASS] cancel_bounds")

# ---- 7) 改（PUT）：时间/正文各自的上限，pending 与 failed 改得了 ----
future = now + 7200
assert client.put(f"/api/schedules/{p3}", json={"due_ts": future}).status_code == 200
row = st.get_schedule(p3)
assert row["due_ts"] == future and row["status"] == "pending", row
assert client.put(f"/api/schedules/{p3}", json={"content": "  记得交材料  "}).status_code == 200
assert st.get_schedule(p3)["content"] == "记得交材料", st.get_schedule(p3)["content"]
assert client.put(f"/api/schedules/{p3}", json={"due_ts": future - 60,
                                                "content": "两个一起改"}).status_code == 200
assert client.put(f"/api/schedules/{p3}", json={"content": "长" * 41}).status_code == 400
assert client.put(f"/api/schedules/{p3}", json={"content": ""}).status_code == 400
assert client.put(f"/api/schedules/{p3}", json={}).status_code == 400
assert client.put(f"/api/schedules/{p3}", json={"due_ts": now - 5}).status_code == 400, "改到过去等于现在就跑"
assert client.put(f"/api/schedules/{p3}", json={"due_ts": now + 31 * 86400}).status_code == 400, "超 max_days"
assert client.put(f"/api/schedules/{f1}", json={"content": "改历史"}).status_code == 400
assert client.put("/api/schedules/999999", json={"content": "没有这行"}).status_code == 404
# 巡检抢在前面把这行跑掉了：校验时还是 pending，落库时已经改不到 → 409
st.update_schedule = lambda *a, **k: 0
try:
    r = client.put(f"/api/schedules/{p2}", json={"content": "赶上了巡检"})
    assert r.status_code == 409, r.text
finally:
    del st.update_schedule
assert st.get_schedule(p2)["content"] == "看下快递"
print("[PASS] edit_bounds")

# ---- 7b) 失败停掉的：改一次就是重新排上，失败计数清零 ----
x1 = add(G, "11111111", "小林", now + 3600, "连着失败停掉了")
res = st.fail_schedule(x1, "模型请求或工具报错（详情见日志）", 1)
assert res["terminal"] and st.get_schedule(x1)["status"] == "failed", res
assert x1 not in [x["id"] for x in listing()["items"]], "failed 不在默认的待触发视图里"
assert [x["id"] for x in listing(status="failed")["items"]] == [x1]
assert client.put(f"/api/schedules/{x1}", json={"due_ts": now + 1800}).status_code == 200, "重排"
row = st.get_schedule(x1)
assert row["status"] == "pending" and row["fail_count"] == 0 and row["last_error"] is None, row
st.delete_schedule(x1)  # 收尾删掉，别搅动后面的条数口径
print("[PASS] failed_rearm")

# ---- 8) 单条删除：物理删掉，取消才算"不再触发" ----
assert client.delete(f"/api/schedules/{c1}").status_code == 200
assert st.get_schedule(c1) is None
assert client.delete("/api/schedules/999999").status_code == 404
print("[PASS] delete_one")

# ---- 9) 批量清历史：只碰终态，条件不能空 ----
r = client.delete("/api/schedules")
assert r.status_code == 400 and "条件" in r.json()["detail"], r.text
assert client.delete("/api/schedules", params={"status": "pending"}).status_code == 400
# 会话里没有终态行时删 0 条，pending 一条也不许被顺手带走
assert client.delete("/api/schedules", params={"session_id": "group:none"}).json()["removed"] == 0
assert listing()["total"] == 2, "清理不碰在排的行"
# 按会话清：只带走该会话的落定行（c1 已单删，这里该走的是 e2）
assert client.delete("/api/schedules", params={"session_id": C}).json()["removed"] == 1
assert st.get_schedule(e2) is None
assert {x["id"] for x in listing()["items"]} == {p2, p3}, "pending 一条不少"
# 按状态清
assert client.delete("/api/schedules", params={"status": "expired"}).json()["removed"] == 1
assert st.get_schedule(e1) is None
# 按时间清：到期时间足够旧的落定行才退场（f1 的到期在 10 天前）
assert client.delete("/api/schedules", params={"before_days": 3, "status": "done"}).json()["removed"] == 1
assert st.get_schedule(f1) is None
assert listing()["total"] == 2, "还在排的 p2/p3 一条不少"
print("[PASS] purge_guards")

# ---- 10) 按保留期清理：够旧的历史退场，pending 一动不动 ----
keep = add(G, "11111111", "小林", now + 86400, "明天还要跑")
stale = add(G, "11111111", "小林", now - 40 * 86400, "四十天前的历史")
st.finish_schedule(stale, "done", "2026-09-01 09:00:00")
before_pending = listing()["total"]
r = client.post("/api/schedules/sweep")
assert r.status_code == 200, r.text
body = r.json()
assert body["keep_days"] == 30 and body["aged"] == 1 and body["over"] == 0, body
assert st.get_schedule(stale) is None and st.get_schedule(keep)["status"] == "pending", body
assert listing()["total"] == before_pending, "sweep 不碰在排的行"
assert client.delete(f"/api/schedules/{keep}").status_code == 200
print("[PASS] sweep")

# ---- 11) 日程工具没挂载：看得了列表，改不了也清不了 ----
bare = TestClient(server.create_app(cfg, st, object(), Presence()))
assert bare.post("/api/login", json={"token": "tok"}).status_code == 200
r = bare.get("/api/page/schedule")
assert r.status_code == 200, r.text
assert all(v is None for v in r.json()["schedules"]["limits"].values()), r.json()["schedules"]["limits"]
assert bare.put(f"/api/schedules/{p2}", json={"content": "没挂工具"}).status_code == 503
assert bare.post("/api/schedules/sweep").status_code == 503
assert bare.delete("/api/schedules", params={"status": "done"}).status_code == 200, "直接走表的清理不依赖工具"
print("[PASS] tool_not_mounted")

# ---- 12) 未登录仍然要挡 ----
anon = TestClient(server.create_app(cfg, st, object(), Presence(FakeRT(st))))
assert anon.get("/api/page/schedule").status_code in (401, 403), anon.get("/api/page/schedule").status_code
assert anon.post(f"/api/schedules/{p2}/cancel").status_code in (401, 403)
assert anon.put(f"/api/schedules/{p2}", json={"content": "x"}).status_code in (401, 403)
assert anon.post("/api/schedules/sweep").status_code in (401, 403)
print("[PASS] auth_required")

# ---- 13) 前端拆分：index.html 引用的资源都在，且没有一个拆出来的文件是漏引的 ----
html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
refs = re.findall(r'(?:href|src)="/static/([^"]+)"', html)
assert refs, "index.html 里没找到 /static/ 引用"
for rel in refs:
    assert (WEB_DIR / rel).is_file(), f"引用了不存在的文件：/static/{rel}"
js_ref = [r for r in refs if r.startswith("js/")]   # 保持 index.html 里的引用顺序
css_ref = [r for r in refs if r.startswith("css/")]
on_disk = sorted(f"js/{p.name}" for p in (WEB_DIR / "js").glob("*.js"))
css_disk = sorted(f"css/{p.name}" for p in (WEB_DIR / "css").glob("*.css"))
assert sorted(js_ref) == on_disk, f"js 漏引：{set(on_disk) - set(js_ref)} / 多引：{set(js_ref) - set(on_disk)}"
assert sorted(css_ref) == css_disk, f"css 漏引：{set(css_disk) - set(css_ref)}"
assert "app.js" not in html and "style.css" not in html, "旧的单文件还在被引用"
for gone in ("reminders.js", "task.js", "life.js"):
    assert gone not in html and not (WEB_DIR / "js" / gone).exists(), f"旧的 {gone} 还在"
# 拆分必须是按原顺序切的，加载顺序乱了会 ReferenceError
assert js_ref.index("js/events.js") == len(js_ref) - 1, "events.js 必须最后加载"
# theme.js 是唯一被提到 <head> 抢跑的（首帧前定色，晚一步就闪），其余脚本仍以 util.js 开头
assert js_ref[js_ref.index("js/theme.js") + 1] == "js/util.js", "util.js 必须紧跟 theme.js：qs/esc/state 谁都要用"
assert js_ref.index("js/schedule.js") < js_ref.index("js/refresh.js"), "schedule.js 要在 refresh.js 之前"
assert css_ref[0] == "css/base.css" and css_ref[-1] == "css/responsive.css", "css 层叠顺序：responsive 必须最后"
print(f"[PASS] asset_refs（{len(js_ref)} 个 js + {len(css_ref)} 个 css）")

# ---- 14) 日程页在侧栏与页面注册表里都在（归在「对话」组，位置由 web_nav 钉） ----
assert 'data-page="schedule"' in html and 'id="page-schedule"' in html
assert 'data-page="task"' not in html and 'id="page-task"' not in html
assert html.count('class="nav-item') == 10, "侧栏应是 10 项（上下文并入记忆，用户与工具分页）"
for anchor in ("schedule-status", "schedule-session", "schedule-q", "schedule-body", "schedule-more",
               "schedule-count", "schedule-tip"):
    assert f'id="{anchor}"' in html, f"日程页缺 #{anchor}"
sc = (WEB_DIR / "js" / "schedule.js").read_text(encoding="utf-8")
evs = (WEB_DIR / "js" / "events.js").read_text(encoding="utf-8")
assert "renderSchedulePage" in sc and 'reloadPage("schedule")' in sc
assert "/api/page/schedule" not in sc, "读数据归 refresh.js 的页面快照，页面模块不该自己再打一次"
# 每个动作都要有人按（schedule.js 的行内按钮或 index.html 的工具栏）且有人接（events.js）
for action in ("schedule-delete", "schedule-purge", "schedule-purge-run", "schedule-sweep", "schedule-more"):
    assert f'data-action="{action}"' in (sc + html), f"日程页少了 {action} 按钮"
    assert f'"{action}"' in evs, f"events.js 没处理 {action}"
# 日程行只留删除：改期与取消都不再给按钮
for action in ("schedule-edit", "schedule-save", "schedule-cancel"):
    assert f'data-action="{action}"' not in (sc + html), f"日程页还留着 {action} 按钮"
    assert f'"{action}"' not in evs, f"events.js 还在处理 {action}"
# 面板刻意不给新建：排日程的 when 解析只有 tool/schedule/_rule.py 那一份实现
assert "schedule-add" not in (sc + html + evs), "面板不该有新建日程的入口"
print("[PASS] page_registered")

print("ALL PASS")
