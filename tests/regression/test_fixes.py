"""Verify media upload (base64), text splitting, QQ face cleanup and silk conversion."""

import asyncio
import base64
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.qq.bot import clean_content
from ggbot.core.outbox import Outbox
from ggbot.core.outbound import Outbound


def test_clean_content():
    ext = base64.b64encode('{"text":"偷笑"}'.encode()).decode()
    raw = f'<faceType=1,faceId="427",ext="{ext}"> 来了 <@EF825904E76A4D5809BB643036F4024A>'
    assert clean_content(raw) == "[表情:偷笑] 来了 @EF825904", clean_content(raw)
    assert clean_content(raw, bot_openid="EF825904E76A4D5809BB643036F4024A") == "[表情:偷笑] 来了"
    assert clean_content('<faceType=6,faceId="0",ext="">') == "[表情]"
    assert clean_content('<faceType=6,faceId="0">') == "[表情]"
    print("PASS clean_content")


class FakeBot:
    def __init__(self, fail_passive=False):
        self.texts = []
        self.media = []
        self.api = self  # QQBot.upload_and_send_media uses bot.api.*
        self.fail_passive = fail_passive

    async def send_text(self, target, content, scene, msg_id=None, msg_seq=1, event_id=None,
                        display=None):
        if msg_id and self.fail_passive:
            raise RuntimeError("msg_id expired")
        self.texts.append((content, msg_id, msg_seq))

    async def upload_and_send_media(self, target, scene, file_type, source, msg_id=None, msg_seq=1):
        self.media.append((file_type, Path(source).name, msg_id, msg_seq))
        return True, Path(source).name


class FakeStorage:
    def __init__(self):
        self.sends = []

    def add_message(self, *a, **k):
        return 1

    def add_send(self, sid, *, msg_id, msg_seq, via, kind, ok, detail=""):
        self.sends.append((via, msg_seq, ok))


def test_send_text_splits_lines():
    bot = FakeBot()
    cfg = SimpleNamespace(reply={"segment_gap_sec": 0},
                          presence={}, temp_dir=Path("temp"))
    st = FakeStorage()
    ob = Outbound(cfg, st, bot, Outbox(cfg, st))
    ctx = {"target": "g", "scene": "group", "session_id": "group:g", "msg_id": "m1", "msg_seq": 1}
    asyncio.run(ob.send(ctx, "在呢\n\n刚说要我干啥"))
    assert [t[0] for t in bot.texts] == ["在呢", "刚说要我干啥"], bot.texts
    assert [t[2] for t in bot.texts] == [1, 2], bot.texts
    assert bot.texts[0][1] == "m1"
    assert st.sends == [("passive", 1, True), ("passive", 2, True)], st.sends
    print("PASS send_text splits")

    # 被动回复失败 → 降级主动发送（不带 msg_id）：主动那条必须用序号 1，
    # 不能沿用进入 _send_one 时算出的被动局部 seq（这里故意把 ctx 置到 2）
    bot = FakeBot(fail_passive=True)
    st = FakeStorage()
    ob = Outbound(cfg, st, bot, Outbox(cfg, st))
    ctx = {"target": "g", "scene": "group", "session_id": "group:g", "msg_id": "m1", "msg_seq": 2}
    asyncio.run(ob.send(ctx, "在呢"))
    assert bot.texts == [("在呢", None, 1)], bot.texts
    assert st.sends == [("passive", 2, False), ("fallback", 1, True)], st.sends
    print("PASS passive -> active fallback")


class FakeHTTP:
    def __init__(self):
        self.calls = []

    async def request(self, route, json=None, **kw):
        self.calls.append((route.url, json))
        return {"file_uuid": "u", "file_info": "info", "ttl": 0}


class FakeAPI:
    def __init__(self):
        self._http = FakeHTTP()
        self.sent = []

    async def post_group_message(self, **kw):
        self.sent.append(("group", kw))

    async def post_c2c_message(self, **kw):
        self.sent.append(("c2c", kw))


def test_upload_base64():
    from ggbot.qq.bot import QQBot

    cfg = SimpleNamespace(temp_dir=Path("temp"), qq={}, storage_cfg={})
    bot = QQBot.__new__(QQBot)
    bot.cfg = cfg
    bot.api = FakeAPI()
    Path("temp").mkdir(exist_ok=True)
    local = (Path("temp") / "_test_upload.png").resolve()
    local.write_bytes(b"fake-image-bytes")
    try:
        ok, detail = asyncio.run(bot.upload_and_send_media("g", "group", 1, str(local), "m1", 2))
    finally:
        local.unlink(missing_ok=True)
    assert ok, detail
    url, payload = bot.api._http.calls[0]
    assert url.endswith("/v2/groups/g/files"), url
    assert payload["file_type"] == 1 and payload["srv_send_msg"] is False
    assert base64.b64decode(payload["file_data"]) == b"fake-image-bytes"
    assert payload["file_name"] == local.name
    kind, kw = bot.api.sent[0]
    assert kind == "group" and kw["msg_type"] == 7 and kw["media"]["file_info"] == "info"
    assert kw["msg_id"] == "m1" and kw["msg_seq"] == 2
    print("PASS upload base64")


def test_remote_url_upload():
    from ggbot.qq.bot import QQBot

    bot = QQBot.__new__(QQBot)
    bot.cfg = SimpleNamespace(temp_dir=Path("temp"), qq={}, storage_cfg={})
    bot.api = FakeAPI()
    ok, detail = asyncio.run(bot.upload_and_send_media("u", "c2c", 1, "https://x/y.png"))
    assert ok, detail
    url, payload = bot.api._http.calls[0]
    assert url.endswith("/v2/users/u/files"), url
    assert payload["url"] == "https://x/y.png" and "file_data" not in payload
    print("PASS upload remote url")


def test_silk_encode():
    from tool.media.voice_clone import _to_silk

    src = Path("temp/tool/media/audio/mimo_1793189419661.wav")
    if not src.is_file():
        print("SKIP silk (sample wav missing)")
        return
    out = _to_silk(src)
    data = out.read_bytes()
    assert data.startswith(b"\x02#!SILK_V3"), data[:12]
    assert out.stat().st_size < src.stat().st_size
    print(f"PASS silk encode ({src.stat().st_size} -> {len(data)} bytes)")


if __name__ == "__main__":
    test_clean_content()
    test_send_text_splits_lines()
    test_upload_base64()
    test_remote_url_upload()
    test_silk_encode()
