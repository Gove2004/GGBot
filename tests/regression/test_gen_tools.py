"""Agnes 生图离线回归：开关门槛、参数校验、请求体、参考图边界、重试、产物落地与日志。"""

import atexit
import asyncio
import base64
import io
import json
import re
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.storage import Storage
from tool.base import ToolRegistry, ToolRuntime
from tool.media import gen

ROOT = Path(__file__).resolve().parent / "_gen_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)

PNG = b"\x89PNG\r\n\x1a\n" + b"ihdr" + b"\x00" * 40
B64_PNG = base64.b64encode(PNG).decode()
B64_JPG = f"data:image/jpeg;base64,{B64_PNG}"

MEDIA = ROOT / "temp"
MEDIA.mkdir(parents=True, exist_ok=True)
(MEDIA / "cat.jpg").write_bytes(PNG)
REF_JPG = str(MEDIA / "cat.jpg")

storage = Storage(ROOT / "ggbot.db")
cfg = SimpleNamespace(db_path=ROOT / "ggbot.db", temp_dir=MEDIA,
                      tool_dir=ROOT / "tool", reply={})


class FakeBot:
    """只接住 send_media 需要的上传调用；上传细节不在本测试范围。"""

    def __init__(self):
        self.sent = []

    async def upload_and_send_media(self, target, scene, file_type, source, msg_id, seq):
        self.sent.append((file_type, source))
        return True, Path(source).name


bot = FakeBot()
rt = ToolRuntime(cfg, storage, memory=None, bot=bot)
reg = ToolRegistry(rt)
CTX = {"session_id": "group:54019C24feed", "target": "T", "scene": "group",
       "msg_id": "m1", "msg_seq": 1, "actor": {"level": 5, "openid": "A" * 32, "name": "小明"}}
GEN_DIR = MEDIA / "tool" / "media" / "generate"


class Resp:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


class FakeNet:
    """按顺序吐响应，并记下每个请求（URL、body、Authorization）。"""

    def __init__(self, *items):
        self.items = list(items)
        self.requests = []

    def __call__(self, req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        body = None if isinstance(req, str) else req.data
        self.requests.append({
            "url": url,
            "json": json.loads(body) if body else None,
            "auth": "" if isinstance(req, str) else dict(req.headers).get("Authorization", ""),
        })
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, dict):
            return Resp(json.dumps(item).encode("utf-8"))
        return Resp(item)

    def last(self):
        return self.requests[-1]


def set_config(**changes) -> None:
    data = dict(rt.load_config("media/generate", gen.GenerateImage.default_config))
    data.update(changes)
    rt.save_config("media/generate", data)


def run_tool(name: str, args: dict) -> dict:
    return asyncio.run(reg.tools[name].run(args, CTX))


def call(name: str, args: dict, *items):
    """跑一次工具，网络按 items 响应（time.sleep 直接跳过，重试不真等）。"""
    net = FakeNet(*items)
    with mock.patch.object(urllib.request, "urlopen", net), mock.patch("time.sleep"):
        return run_tool(name, args), net


def test_gate():
    # 没填 key：配置里 enabled，但 is_enabled=false → 不进下发列表（与 voice_clone 同口径）
    assert reg.tools["generate_image"].is_enabled() is False
    assert reg.get("generate_image") is None
    off = {t.name for t in reg.dispatched()}
    assert "generate_image" not in off, off
    assert "generate_video" not in reg.tools, "生视频工具已下线"
    assert reg.tools["generate_image"].key == "media/generate"
    set_config(api_key="sk-test")
    on = {t.name for t in reg.dispatched()}
    assert "generate_image" not in on, "生图已从 AI 工具列表移除，填 key 也不下发"
    assert reg.tools["generate_image"].required_level() == 4, "生成要烧钱、要等——跟 clear_context 同档"
    assert (ROOT / "tool" / "media" / "generate" / "config.json").exists()
    print("[PASS] gen_gate")


def test_validate():
    assert run_tool("generate_image", {})["error"] == "prompt 为空"
    bad = run_tool("generate_image", {"prompt": "画只猫", "ratio": "5:4"})
    assert not bad["ok"] and "1:1" in bad["error"], bad
    assert "描述过长" in run_tool("generate_image", {"prompt": "猫" * 900})["error"]
    assert "最多 3 张" in run_tool("generate_image", {"prompt": "猫", "refs": ["a.png"] * 4})["error"]
    # 参考图只允许 temp/ 与 tool/emoji/：否则低等级的人能借生图读任意本机文件
    assert "只允许" in run_tool("generate_image", {"prompt": "猫", "refs": [sys.executable]})["error"]
    logs = MEDIA / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "x.png").write_bytes(PNG)
    assert "只允许" in run_tool("generate_image", {"prompt": "猫", "refs": [str(logs / "x.png")]})["error"]
    conf = ROOT / "tool" / "media" / "generate" / "config.json"
    assert "只允许" in run_tool("generate_image", {"prompt": "猫", "refs": [str(conf)]})["error"]
    # emoji 目录现在也放着代码，只认图片扩展名：config.json 与 .py 一样当"不在白名单"
    emoji_conf = ROOT / "tool" / "emoji" / "config.json"
    assert emoji_conf.is_file()
    assert "只允许" in run_tool("generate_image", {"prompt": "猫", "refs": [str(emoji_conf)]})["error"]
    assert "只允许" in run_tool("generate_image", {"prompt": "猫",
                                                  "refs": [str(ROOT / "tool" / "emoji" / "emoji.py")]})["error"]
    assert "不存在" in run_tool("generate_image", {"prompt": "猫", "refs": ["nope.png"]})["error"]
    set_config(api_key="")
    assert "api_key" in run_tool("generate_image", {"prompt": "猫"})["error"]
    set_config(api_key="sk-test")
    print("[PASS] gen_validate")


def test_image():
    out, net = call("generate_image", {"prompt": "赛博朋克猫，金色眼睛", "ratio": "16:9"},
                    {"data": [{"b64_json": B64_PNG}]})
    assert out["ok"], out
    sent_type, source = bot.sent[-1]
    path = Path(source)
    assert sent_type == 1, bot.sent
    assert path.parent == GEN_DIR and path.suffix == ".png", source
    assert path.read_bytes() == PNG
    payload = net.requests[0]["json"]
    assert payload["model"] == "agnes-image-2.1-flash", payload
    assert payload["prompt"] == "赛博朋克猫，金色眼睛"
    assert payload["ratio"] == "16:9" and payload["size"] == "2K"
    # 纯文生图不带 image：实测接口把空数组判成 "must not be empty" 直接 400
    assert payload["extra_body"] == {"response_format": "b64_json"}, payload
    assert net.requests[0]["auth"] == "Bearer sk-test"
    assert net.requests[0]["url"].endswith("/images/generations")
    # 发给模型的是"已发送"，入库的是 [图片] 标记（不是文件名，也不带密钥）
    assert storage.get_recent_messages(CTX["session_id"], 5)[-1]["content"] == "[图片]"
    print("[PASS] gen_image")


def test_image_ref_and_fallback():
    out, net = call("generate_image", {"prompt": "改成水彩风", "refs": [REF_JPG]},
                    {"data": [{"url": "https://cdn.example.com/out.png"}]}, PNG)
    assert out["ok"], out
    assert net.requests[0]["json"]["extra_body"] == {
        "image": [B64_JPG], "response_format": "b64_json"}
    assert net.requests[1]["url"] == "https://cdn.example.com/out.png"  # 只给 URL 的形态补一次下载
    assert Path(bot.sent[-1][1]).read_bytes() == PNG
    # 单张参考图常被模型写成字符串，照样收
    out2, net2 = call("generate_image", {"prompt": "改一版", "refs": REF_JPG},
                      {"data": [{"b64_json": B64_PNG}]})
    assert out2["ok"], out2
    assert net2.last()["json"]["extra_body"]["image"] == [B64_JPG]
    print("[PASS] gen_ref_dataurl")


def test_image_retry():
    err = urllib.error.HTTPError("https://api.agnes-ai.cn/v1/images/generations",
                                 503, "unavailable", None, io.BytesIO(b'{"e":"rate"}'))
    out, net = call("generate_image", {"prompt": "重试我"}, err, {"data": [{"b64_json": B64_PNG}]})
    assert out["ok"], out
    assert len(net.requests) == 2, net.requests
    bad, _ = call("generate_image", {"prompt": "一直失败"}, err, err)
    assert not bad["ok"] and "HTTP 503" in bad["error"], bad
    print("[PASS] gen_retry")


def test_log_lines():
    """生成日志的形状锁住（口径同识图行：只报数字，不带密钥、不复读提示词）。"""
    import logging

    rows = []

    class Cap(logging.Handler):
        def emit(self, record):
            rows.append((record.levelname, record.getMessage(),
                         getattr(record, "session", ""), record.name))

    cap = Cap()
    log = logging.getLogger("ggbot.tools.gen")
    old_level = log.level
    log.setLevel(logging.INFO)  # 测试进程没跑 logging_setup，根 logger 默认 WARNING 会吞掉 INFO
    log.addHandler(cap)
    try:
        call("generate_image", {"prompt": "一只戴帽子的猫", "ratio": "4:3"},
             {"data": [{"b64_json": B64_PNG}]})
    finally:
        log.removeHandler(cap)
        log.setLevel(old_level)
    specs = [r for r in rows if r[1].startswith("生图 ")]
    assert len(specs) == 1, specs
    assert re.fullmatch(r"生图 2K/4:3 \d+ B（\d+\.\d+s）", specs[0][1]), specs[0]
    assert specs[0][0] == "INFO" and specs[0][2] == "群聊54019C24", specs[0]
    assert specs[0][3] == "ggbot.tools.gen", specs[0]
    assert not any("sk-test" in r[1] or "agnes" in r[1].lower() for r in rows), rows
    print("[PASS] gen_log_lines")


def main():
    test_gate()
    test_validate()
    test_image()
    test_image_ref_and_fallback()
    test_image_retry()
    test_log_lines()
    storage.close()
    print("OK: agnes 生图")


if __name__ == "__main__":
    main()
