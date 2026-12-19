"""Web 面板 IP 限流与登录锁定回归。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi.testclient import TestClient

from ggbot.web import security, server


class Cfg:
    web_cfg = {"token": "s3cret"}
    data = {"web": {"token": "s3cret", "log_level": "INFO"}}
    log_file = Path("temp/logs/ggbot.log")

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
    def status(self):
        return {"state": "offline", "sessions": []}


def make_app():
    return server.create_app(Cfg(), object(), object(), Presence())


def test_api_window():
    old_limit = security.API_RATE_LIMIT
    security.API_RATE_LIMIT = 5
    try:
        client = TestClient(make_app())
        codes = [client.get("/api/auth").status_code for _ in range(6)]
        assert codes[:5] == [200] * 5, codes
        assert codes[5] == 429, codes
        resp = client.get("/api/auth")
        assert resp.headers.get("retry-after"), resp.headers
        assert "Content-Security-Policy" in resp.headers
    finally:
        security.API_RATE_LIMIT = old_limit
    print("[PASS] api_window")


def test_login_lock():
    old_fails = security.LOGIN_MAX_FAILS
    security.LOGIN_MAX_FAILS = 3
    try:
        client = TestClient(make_app())
        codes = [client.post("/api/login", json={"token": "bad"}).status_code for _ in range(4)]
        assert codes[:3] == [401, 401, 401], codes
        assert codes[3] == 429, codes
        resp = client.post("/api/login", json={"token": "s3cret"})
        assert resp.status_code == 429
        assert resp.headers.get("retry-after")
    finally:
        security.LOGIN_MAX_FAILS = old_fails
    print("[PASS] login_lock")


def test_login_ok():
    client = TestClient(make_app())
    resp = client.post("/api/login", json={"token": "s3cret"})
    assert resp.status_code == 200, resp.text
    # 挑一个只吃 cfg 的页面读接口：这里的 storage/presence 是够不上真实读数的假件
    assert client.get("/api/page/settings").status_code == 200
    client.post("/api/logout")
    assert client.get("/api/page/settings").status_code == 401
    assert client.get("/api/shell").status_code == 401
    print("[PASS] login_ok")


if __name__ == "__main__":
    test_api_window()
    test_login_lock()
    test_login_ok()
    print("ALL PASS")
