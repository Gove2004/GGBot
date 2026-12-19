"""QQ 扫码绑定回归：AES-GCM 向量、QR 结构、凭据写入约束、轮询状态机与 Web 路由。"""

import asyncio
import base64
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ggbot.qq import onboard, qrcode  # noqa: E402
from ggbot.qq.aesgcm import aes_encrypt_block, aes_gcm_decrypt  # noqa: E402
from ggbot.qq.onboard import QrOnboardService  # noqa: E402


# ---- 1) AES-256 / GCM 标准向量 ----
k = bytes.fromhex("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f")
p = bytes.fromhex("00112233445566778899aabbccddeeff")
assert aes_encrypt_block(k, p).hex() == "8ea2b7ca516745bfeafc49904b496089", "AES-256 分组向量不符"

zkey, ziv = b"\0" * 32, b"\0" * 12
assert aes_gcm_decrypt(zkey, ziv, b"", bytes.fromhex("530f8afbc74536b9a963b4f1c4cb738b")) == b""
ct = bytes.fromhex("cea7403d4d606b6e074ec5d3baf39d18")
tag = bytes.fromhex("d0d1c8a799996bf0265b98b5d48ab919")
assert aes_gcm_decrypt(zkey, ziv, ct, tag) == b"\0" * 16
try:
    aes_gcm_decrypt(zkey, ziv, ct, bytes([tag[0] ^ 1]) + tag[1:])
except ValueError:
    pass
else:
    raise AssertionError("篡改 GCM 标签仍通过")

# 多分组 NIST AES-256-GCM 向量
nk = bytes.fromhex("feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308")
niv = bytes.fromhex("cafebabefacedbaddecaf888")
npt = bytes.fromhex(
    "d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a72"
    "1c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39")
nct = bytes.fromhex(
    "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa"
    "8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f662")
ntag = bytes.fromhex("eb9f796c8d356fc31a8433884b696f4f")
assert aes_gcm_decrypt(nk, niv, nct, ntag) == npt, "多分组 GCM 向量不符"

# 绑定报文布局：base64(IV 12 | ciphertext | tag 16)，明文是 AppSecret 原文
raw = ziv + ct + tag
secret_plain = onboard.decrypt_secret(base64.b64encode(raw).decode(),
                                       base64.b64encode(zkey).decode())
assert secret_plain == "\0" * 16
print("[PASS] AES-256-GCM 向量与密文布局")


# ---- 2) QR 结构 ----
url = "https://q.qq.com/qqbot/openclaw/connect.html?task_id=12345678-1234-1234-1234-1234567890ab&_wv=2"
m = qrcode.encode(url)
assert len(m) == 37 and all(len(row) == 37 for row in m), "QR 尺寸不是 V5 的 37"
# 左上定位图形 7×7 黑框 + 白环 + 3×3 黑心
for y in range(7):
    for x in range(7):
        dist = max(abs(x - 3), abs(y - 3))
        assert m[y][x] == (dist not in (2, 4)), (x, y)
# 时序带交替
for i in range(8, 37 - 8):
    assert m[6][i] == (i % 2 == 0), i
# 右下校正图形中心 (30,30) 外圈黑、中间白、中心黑
assert m[30][30] and not m[30][29] and m[30][28]
# 固定黑模块 (x=8, y=29)
assert m[29][8], "固定黑模块缺失"
du = qrcode.data_url(url)
assert du.startswith("data:image/svg+xml;base64,")
svg = base64.b64decode(du.split(",", 1)[1]).decode("utf-8")
assert svg.startswith("<svg") and "<path" in svg
try:
    qrcode.encode("x" * 107)
except ValueError:
    pass
else:
    raise AssertionError("超过 V5-L 容量应拒绝")
print("[PASS] QR V5-L 结构与 SVG 输出")


# ---- 3) Config.apply_qq_credentials ----
from ggbot.core.config import Config  # noqa: E402

with tempfile.TemporaryDirectory() as td:
    path = Path(td) / "config.json"
    example = json.loads((ROOT / "db" / "config.example.json").read_text(encoding="utf-8"))
    example.update({"appid": "123456", "appsecret": "old-secret", "bot_openid": "old-openid"})
    path.write_text(json.dumps(example, ensure_ascii=False), encoding="utf-8")
    cfg = Config(path)
    switched = cfg.apply_qq_credentials("654321", "new-secret-value")
    assert switched is True
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["appid"] == "654321" and saved["appsecret"] == "new-secret-value"
    assert saved["bot_openid"] == "", "换绑必须清空旧 bot_openid"
    assert cfg.apply_qq_credentials("654321", "another") is False
    for bad_appid, bad_secret in (("", "s"), ("中文", "s"), ("123", ""), ("123", "has space")):
        try:
            cfg.apply_qq_credentials(bad_appid, bad_secret)
        except ValueError:
            pass
        else:
            raise AssertionError(f"非法凭据被接受: {bad_appid!r}/{bad_secret!r}")
print("[PASS] apply_qq_credentials 校验与落盘")


# ---- 4) QrOnboardService 状态机 ----
class FakeCfg:
    def __init__(self):
        self.applied = []

    def apply_qq_credentials(self, appid, secret):
        self.applied.append((appid, secret))
        return True


async def test_service():
    cfg = FakeCfg()
    svc = QrOnboardService(cfg, poll_interval=0.005, poll_timeout=2.0)
    created = []
    polls = iter([
        {"status": 1},
        {"status": 3},
        {"status": 0},
        {"status": 2, "bot_appid": "10086", "bot_encrypt_secret": "ZW5j"},
    ])

    async def fake_create(source=""):
        n = len(created) + 1
        created.append(n)
        tid = f"task-{n}"
        return tid, "a2V5", f"https://q.qq.com/connect?task_id={tid}"

    async def fake_poll(task_id):
        return next(polls)

    async def fake_validate(appid, secret):
        assert (appid, secret) == ("10086", "secret-value")

    old = (onboard.create_bind_task, onboard.poll_bind_result, onboard.validate_credentials,
           onboard.decrypt_secret)
    onboard.create_bind_task = fake_create
    onboard.poll_bind_result = fake_poll
    onboard.validate_credentials = fake_validate
    onboard.decrypt_secret = lambda enc, key: "secret-value"
    try:
        st = await svc.start()
        assert st["status"] == 1 and st["qr_url"].endswith("task-1")
        assert st["qr_image"].startswith("data:image/svg+xml;base64,")
        assert "secret" not in json.dumps(st) and "task_id" not in st, st
        for _ in range(100):
            if svc.snapshot()["status"] == 2:
                break
            await asyncio.sleep(0.01)
        snap = svc.snapshot()
        assert snap["status"] == 2 and snap["appid"] == "10086", snap
        assert created == [1, 2], "过期后应换新二维码"
        assert cfg.applied == [("10086", "secret-value")], cfg.applied

        # 错误状态落 -1 并停止
        async def bad_create(source=""):
            return "task-e", "a2V5", "https://q.qq.com/connect?task_id=e"

        async def bad_poll(task_id):
            return {"status": -1, "msg": "任务已失效"}

        onboard.create_bind_task = bad_create
        onboard.poll_bind_result = bad_poll
        await svc.start()
        for _ in range(100):
            if svc.snapshot()["status"] == -1:
                break
            await asyncio.sleep(0.01)
        assert svc.snapshot()["error"] == "任务已失效", svc.snapshot()

        # 超时也会结束，不无限轮询
        async def slow_poll(task_id):
            return {"status": 1}

        onboard.poll_bind_result = slow_poll
        svc2 = QrOnboardService(FakeCfg(), poll_interval=0.005, poll_timeout=0.03)
        await svc2.start()
        for _ in range(100):
            if svc2.snapshot()["status"] == -1:
                break
            await asyncio.sleep(0.01)
        assert "超时" in svc2.snapshot()["error"], svc2.snapshot()

        # cancel 清空状态
        await svc.cancel()
        assert svc.snapshot()["status"] == 0 and svc.snapshot()["qr_url"] == ""
    finally:
        (onboard.create_bind_task, onboard.poll_bind_result, onboard.validate_credentials,
         onboard.decrypt_secret) = old


asyncio.run(test_service())
print("[PASS] QrOnboardService 轮询、换码、超时与取消")


# ---- 5) Web 路由装配与鉴权 ----
from fastapi.testclient import TestClient  # noqa: E402
from ggbot.web import server  # noqa: E402


class RouteCfg:
    data = {"web": {"token": "tok", "log_level": "DEBUG"}}
    web_cfg = {"token": "tok"}

    def get_by_path(self, path):
        return None

    def set_by_path(self, path, value):
        return True

    def save(self):
        return None


class FakeOnboard:
    def __init__(self):
        self.state = {"status": 1, "qr_url": "https://q.qq.com/x", "qr_image": "data:image/svg+xml;base64,AA==",
                      "appid": "", "error": "", "refreshed": False, "updated_at": 0}
        self.cancelled = 0
        self.started = 0

    async def start(self):
        self.started += 1
        return dict(self.state)

    def snapshot(self):
        return dict(self.state)

    async def cancel(self):
        self.cancelled += 1
        self.state["status"] = 0


fake = FakeOnboard()
app = server.create_app(RouteCfg(), object(), object(), object(), onboard=fake)
client = TestClient(app)
assert client.get("/api/qq/onboard/status").status_code == 401
assert client.post("/api/login", json={"token": "tok"}).status_code == 200
st = client.post("/api/qq/onboard/start").json()
assert st["status"] == 1 and fake.started == 1 and "secret" not in st
assert client.get("/api/qq/onboard/status").json()["qr_url"] == "https://q.qq.com/x"
assert client.post("/api/qq/onboard/cancel").json() == {"ok": True} and fake.cancelled == 1

bare = TestClient(server.create_app(RouteCfg(), object(), object(), object()))
bare.post("/api/login", json={"token": "tok"})
assert bare.post("/api/qq/onboard/start").status_code == 503
print("[PASS] Web onboarding 路由、鉴权与未就绪兜底")


# ---- 6) 启动流程：无凭据挂面板，扫码写配置后进程内热连/换绑 ----
import logging  # noqa: E402
from types import SimpleNamespace  # noqa: E402
import main as ggbot_main  # noqa: E402


class SuperviseCfg:
    def __init__(self):
        self.qq = {"appid": "QQ 机器人 AppID", "secret": "QQ 机器人 AppSecret", "bot_openid": ""}


class FakeBot:
    instances = []

    def __init__(self, cfg, presence=None, intents=None, storage=None):
        self.started = None
        self.closed = False
        self._stop = asyncio.Event()
        FakeBot.instances.append(self)

    async def start(self, appid, secret):
        self.started = (appid, secret)
        await self._stop.wait()

    async def close(self):
        self.closed = True
        self._stop.set()


async def test_supervisor():
    FakeBot.instances = []
    old_bot = ggbot_main.QQBot
    ggbot_main.QQBot = FakeBot
    try:
        cfg = SuperviseCfg()
        executor = SimpleNamespace(rt=SimpleNamespace(bot=None), outbound=SimpleNamespace(bot=None))
        presence = SimpleNamespace(bot=None)
        old_expect = list()  # placeholder
        task = asyncio.create_task(ggbot_main._bot_supervisor(
            cfg, None, executor, presence, None, logging.getLogger("test.supervisor")))
        await asyncio.sleep(0.05)
        assert all(inst.started is None for inst in FakeBot.instances), "占位凭据不应连网关"

        cfg.qq = {"appid": "123456", "secret": "secret-one", "bot_openid": ""}
        await asyncio.sleep(1.15)
        assert len(FakeBot.instances) >= 2, "拿到凭据后应创建新 QQBot"
        first = FakeBot.instances[-1]
        assert first.started == ("123456", "secret-one"), first.started
        assert executor.rt.bot is first and executor.outbound.bot is first and presence.bot is first

        cfg.qq = {"appid": "654321", "secret": "secret-two", "bot_openid": ""}
        await asyncio.sleep(1.15)
        second = FakeBot.instances[-1]
        assert second is not first and second.started == ("654321", "secret-two")
        assert first.closed, "换绑时旧 QQBot 应关闭"
        assert executor.rt.bot is second and executor.outbound.bot is second and presence.bot is second

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert second.closed, "supervisor 退出时应关闭当前 QQBot"
    finally:
        ggbot_main.QQBot = old_bot


asyncio.run(test_supervisor())
print("[PASS] 启动 supervisor：无凭据等待、扫码后热连、换绑重连")

print("\nqq_onboard: all checks passed")