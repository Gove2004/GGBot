"""第三批运维/小项回归：附件下载连接复用与协议校验、日志偏移、DB 备份轮换、shell 可观测字段。"""

import asyncio
import atexit
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from aiohttp import web

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.qq.bot import QQBot  # noqa: E402
from ggbot.web.readers.logs import _LOG_CACHE, _logs_snapshot  # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="ggbot_b3_ops_"))
atexit.register(shutil.rmtree, WORK, ignore_errors=True)
FAIL = []


def check(name, got, want=True):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


# ---------- 1) 附件下载：非 http(s) 拒绝；复用同一 ClientSession；close 收尾 ----------
async def media_checks():
    bot = object.__new__(QQBot)
    bot._media_session = None
    for bad in ("file:///etc/passwd", "ftp://example.com/a", "not-a-url", "javascript:alert(1)"):
        try:
            await bot._download_to(bad, WORK / "bad.bin", 100)
            check(f"media_reject_{bad.split(':')[0]}", False, "应抛 ValueError")
        except ValueError as e:
            check(f"media_reject_{bad.split(':')[0]}", "http(s)" in str(e), True)
    check("media_reject_creates_no_session", bot._media_session, None)

    async def handler(request):
        return web.Response(body=b"hello")

    app = web.Application()
    app.router.add_get("/f", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    url = f"http://127.0.0.1:{port}/f"
    try:
        p1, p2 = WORK / "a.bin", WORK / "b.bin"
        n1 = await bot._download_to(url, p1, 100)
        session = bot._media_session
        n2 = await bot._download_to(url, p2, 100)
        check("media_download_bytes", (n1, n2, p1.read_bytes(), p2.read_bytes()), (5, 5, b"hello", b"hello"))
        check("media_session_reused", session is not None and bot._media_session is session and not session.closed, True)
        await bot.close()
        check("media_session_closed_on_bot_close", session.closed, True)
    finally:
        await runner.cleanup()


asyncio.run(media_checks())

# ---------- 2) 日志行带文件偏移；重复内容两行 offset 不同 ----------
log = WORK / "dup.log"
line = "2026-01-01 00:00:00,000 | INFO  | 群聊#8825  | 同样的报错\n"
log.write_text(line + line, encoding="utf-8")
_LOG_CACHE.clear()
snap = _logs_snapshot(log, "DEBUG", "", "", 10)
rows = snap["rows"]
check("logs_rows_two", len(rows), 2)
check("logs_offsets_present_distinct",
      len(rows) == 2 and all(isinstance(r.get("offset"), int) for r in rows)
      and rows[0]["offset"] != rows[1]["offset"], True)
check("logs_content_same", rows[0]["content"] == rows[1]["content"] == "同样的报错", True)
_LOG_CACHE.clear()

# ---------- 3) _backup_db 只留最近 5 份 ----------
import main as main_mod  # noqa: E402

db = WORK / "ggbot.db"
with sqlite3.connect(db) as c:
    c.execute("CREATE TABLE t(x INTEGER)")
    c.execute("INSERT INTO t VALUES (1)")
    c.commit()
for i in range(7):
    (WORK / f"ggbot.db.bak-2026010{i}_000000").write_bytes(b"old")
bak = main_mod._backup_db(db)
check("backup_created", bak is not None and bak.exists(), True)
baks = sorted(WORK.glob("ggbot.db.bak-*"))
check("backup_kept_five", len(baks), main_mod.DB_BACKUP_KEEP)
check("backup_keeps_latest", bak in baks, True)
with sqlite3.connect(bak) as c:
    check("backup_readable", c.execute("SELECT x FROM t").fetchone()[0], 1)

# ---------- 4) 会话清理回收锁与闸门字典 + context.close 收线程池 ----------
from ggbot.core.outbox import ProactiveGate  # noqa: E402
from ggbot.core.presence.context import ContextBuilder  # noqa: E402
from ggbot.core.presence.decision import TurnDecider  # noqa: E402

d = object.__new__(TurnDecider)
d._session_locks = {}
lk = asyncio.new_event_loop().run_until_complete(asyncio.sleep(0)) if False else None
# 直接在同步里造锁：只需验证 forget 对空闲锁/在用锁的取舍
from types import SimpleNamespace  # noqa: E402
import asyncio as _asyncio  # noqa: E402

async def lock_checks():
    dec = object.__new__(TurnDecider)
    dec._session_locks = {}
    idle = _asyncio.Lock()
    busy = _asyncio.Lock()
    await busy.acquire()
    dec._session_locks = {"idle": idle, "busy": busy}
    dec.forget_session("idle")
    dec.forget_session("busy")
    check("forget_unlocked_lock_reclaimed", "idle" not in dec._session_locks, True)
    check("forget_locked_lock_kept", "busy" in dec._session_locks, True)
    busy.release()


_asyncio.run(lock_checks())
gate = ProactiveGate(SimpleNamespace(presence={}))
gate.note("group:G1")
gate.forget("group:G1")
check("gate_forget_clears_dicts", ("group:G1" in gate._turns, "group:G1" in gate._day), (False, False))

ctx = ContextBuilder(SimpleNamespace(llm={}, context={}, memory={}), SimpleNamespace(), SimpleNamespace())
pool = ctx._memory_pool
ctx.close()
check("context_close_shuts_pool", ctx._memory_pool is None, True)
check("context_close_idempotent", (ctx.close(), ctx._memory_pool), (None, None))
check("context_submit_after_close_none", ctx._memory_submit("hello"), None)

# manager.source 汇口
mgr_src = (ROOT / "ggbot/core/presence/manager.py").read_text(encoding="utf-8")
check("manager_forget_reclaims_all",
      "self.decision.forget_session(sid)" in mgr_src and "self.outbox.forget_session(sid)" in mgr_src)
check("manager_stop_closes_context", "self.context.close()" in mgr_src)

# ---------- 5) shell 返回 runtime 新字段 ----------
shell_src = (ROOT / "ggbot/web/resources/shell.py").read_text(encoding="utf-8")
check("shell_memory_pending", "memory_queue_pending" in shell_src and "p.storage.memory_job_pending_count" in shell_src)
check("shell_waiting_overlay", 'rt["waiting"] = int(out.get("waiting") or 0)' in shell_src)
html = (ROOT / "ggbot/web/static/index.html").read_text(encoding="utf-8")
dash = (ROOT / "ggbot/web/static/js/dash.js").read_text(encoding="utf-8")
for rid in ("rt-llm-fail", "rt-send-fail", "rt-mem-pending", "rt-waiting"):
    check(f"dash_dom_{rid}", f'id="{rid}"' in html and f"#{rid}" in dash)
check("dash_warn_threshold", 'classList.toggle("warn"' in dash and "> 20" in dash)

print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)