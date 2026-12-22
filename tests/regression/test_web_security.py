"""Web 安全契约回归：跨 Origin 403、Cookie 属性、401/403、安全响应头、X-Token。"""

import atexit
import gc
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from ggbot.llm.memory import MemoryStore  # noqa: E402
from ggbot.web import server  # noqa: E402
from ggbot.web.security import COOKIE_NAME  # noqa: E402

WORK = Path(__file__).resolve().parent / "_web_security_test"
shutil.rmtree(WORK, ignore_errors=True)
atexit.register(lambda: (gc.collect(), shutil.rmtree(WORK, ignore_errors=True)))
WORK.mkdir(parents=True)
FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


class Cfg(SimpleNamespace):
    def get_by_path(self, path):
        return None

    def set_by_path(self, path, value):
        return True

    def save(self):
        return None


class Presence:
    executor = None
    perms = None

    def status(self):
        return {"state": "offline", "sessions": []}


cfg = Cfg(
    web_cfg={"token": "tok-secret", "cookie_secure": True, "trust_proxy": False},
    db_path=WORK / "ggbot.db", temp_dir=WORK, tool_dir=WORK / "tool",
    reply={}, model="stub", log_file=WORK / "ggbot.log",
    embedding={"enabled": False, "model": "", "base_url": "", "api_key": "", "batch_size": 8},
    memory={"reconcile": False, "merge": True, "inject": True},
    data={"web": {"token": "tok-secret", "log_level": "DEBUG"}},
)
storage = Storage(cfg.db_path)
mem = MemoryStore(cfg, storage, None)
app = server.create_app(cfg, storage, mem, Presence())

# ---- 0) 安全响应头 ----
c0 = TestClient(app)
r = c0.get("/")
h = {k.lower(): v for k, v in r.headers.items()}
check("index_ok", r.status_code, 200)
check("csp_header", "default-src 'self'" in h.get("content-security-policy", "")
      and "frame-ancestors 'none'" in h.get("content-security-policy", ""), True)
check("nosniff", h.get("x-content-type-options"), "nosniff")
check("frame_deny", h.get("x-frame-options"), "DENY")
check("referrer_policy", h.get("referrer-policy"), "no-referrer")
check("index_cache_nostore", h.get("cache-control"), "no-store")

# ---- 1) 未登录：受保护 API 401 ----
anon = TestClient(app)
check("anon_page_401", anon.get("/api/page/memory").status_code, 401)
check("anon_write_401", anon.post("/api/memories", json={"content": "x"}).status_code, 401)
check("anon_retry_failed_401", anon.post("/api/memories/retry-failed").status_code, 401)
check("anon_auth_state", anon.get("/api/auth").json(), {"authenticated": False, "required": True})

# ---- 2) 登录：错误令牌 401，正确令牌 200 + Cookie 属性 ----
check("login_wrong_401", anon.post("/api/login", json={"token": "wrong"}).status_code, 401)
# cookie_secure=True 的 Cookie 只会在 HTTPS 请求上带回来
good = TestClient(app, base_url="https://testserver")
resp = good.post("/api/login", json={"token": "tok-secret"})
check("login_ok", resp.status_code, 200)
set_cookie = resp.headers.get("set-cookie", "")
low = set_cookie.lower()
check("cookie_name", f"{COOKIE_NAME}=" in set_cookie, True)
check("cookie_httponly", "httponly" in low, True)
check("cookie_samesite_strict", "samesite=strict" in low.replace(" ", ""), True)
check("cookie_secure", "secure" in low.split(";")[1:] or "; secure" in low, True)
check("cookie_path_root", "path=/" in low, True)
check("cookie_max_age", "max-age=" in low, True)
check("login_cookie_auth", good.get("/api/auth").json().get("authenticated"), True)
check("cookie_page_200", good.get("/api/page/memory").status_code, 200)

# ---- 3) X-Token 头可用（CLI/脚本），错误令牌 401 ----
check("x_token_ok", anon.get("/api/page/memory",
                             headers={"X-Token": "tok-secret"}).status_code, 200)
check("x_token_wrong_401", anon.get("/api/page/memory",
                                    headers={"X-Token": "nope"}).status_code, 401)

# ---- 4) 跨 Origin 写请求 403（中间件先于鉴权与处理） ----
evil = {"Origin": "http://evil.example"}
r = anon.post("/api/login", json={"token": "tok-secret"}, headers=evil)
check("cross_origin_login_403", r.status_code, 403)
check("cross_origin_login_no_cookie", "set-cookie" in {k.lower() for k in r.headers}, False)
r = good.post("/api/memories", json={"content": "x"}, headers=evil)
check("cross_origin_write_403", r.status_code, 403)
check("cross_origin_write_no_side_effect", len(storage.get_all_memories()), 0)
r = good.post("/api/memories", json={"content": "正常写入"},
              headers={"Origin": "https://testserver"})
check("same_origin_write_ok", r.status_code, 200)
# GET 不受 Origin 拦截
check("cross_origin_get_still_200", anon.get(
    "/api/page/memory", headers=evil,
    cookies={COOKIE_NAME: good.cookies.get(COOKIE_NAME)}).status_code, 200)

# ---- 5) 新重放接口：已登录可用，未登录 401 已测；无失败任务返回 0 ----
r = good.post("/api/memories/retry-failed")
check("retry_failed_ok", (r.status_code, r.json()), (200, {"ok": True, "retried": 0}))

# ---- 6) 登出：清 Cookie 后不再有效 ----
c_out = TestClient(app, base_url="https://testserver")
c_out.post("/api/login", json={"token": "tok-secret"})
check("logout_ok", c_out.post("/api/logout").status_code, 200)
c_out.cookies.clear()
check("after_logout_401", c_out.get("/api/page/memory").status_code, 401)

storage.close()
print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)