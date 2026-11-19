"""本地媒体发送路径限制：只允许 temp/ 与 tool/emoji/ 里的图片，且排除日志文件。"""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.qq.bot import QQBot

ROOT = Path(__file__).resolve().parents[2]


class Cfg:
    temp_dir = ROOT / "temp"
    tool_dir = ROOT / "tool"


def call(source: str):
    stub = SimpleNamespace(cfg=Cfg(), api=None)
    return asyncio.run(QQBot.upload_and_send_media(stub, "target", "group", 1, source))


def expect_reject(source: str, needle: str):
    ok, msg = call(source)
    assert ok is False, (source, ok, msg)
    assert needle in msg, (source, msg)
    return msg


def main():
    expect_reject(str(ROOT / "db" / "config.json"), "只允许 temp/ 与 tool/emoji/")
    expect_reject("../db/config.json", "只允许 temp/ 与 tool/emoji/")
    expect_reject(str(ROOT / "README.md"), "只允许 temp/ 与 tool/emoji/")
    expect_reject("logs/ggbot.log", "不能发送日志")
    expect_reject(str(ROOT / "tool" / "email" / "config.json"), "只允许 temp/ 与 tool/emoji/")
    expect_reject(str(ROOT / "tool" / "media" / "audio" / "voice_ref.wav"), "只允许 temp/ 与 tool/emoji/")
    # tool/emoji/ 现在代码和素材同级，所以只认图片扩展名：配置与 .py 一样发不出去
    expect_reject(str(ROOT / "tool" / "emoji" / "config.json"), "只允许 temp/ 与 tool/emoji/")
    expect_reject(str(ROOT / "tool" / "emoji" / "emoji.py"), "只允许 temp/ 与 tool/emoji/")
    expect_reject(str(ROOT / "tool" / "emoji" / "no_such.png"), "本地文件不存在")
    expect_reject("tool/emoji/config.json", "本地文件不存在")
    ok, msg = call("temp/__missing__.png")
    assert ok is False and "本地文件不存在" in msg, msg
    print("OK: local media restricted to temp/ and tool/emoji/ images, logs and configs denied")


if __name__ == "__main__":
    main()
