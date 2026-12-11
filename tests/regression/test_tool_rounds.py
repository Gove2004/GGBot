"""工具往返上限：默认 16 轮，跑满就按不回复收尾（且留下可排查的日志）。

以前是 6 轮——一段「搜一下、再抓一页、再比上次的读数」的正常链路很容易撞上，
撞上时静默 return "__NO_REPLY__"，日程那边还会被记成一次 silence，最费解。
"""

import asyncio
import inspect
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import tool as tool_pkg  # noqa: E402
from tool import agent_loop  # noqa: E402


def fake_llm(content="", calls=None):
    tool_calls = [SimpleNamespace(id=f"c{i}", function=SimpleNamespace(name=n, arguments=a))
                  for i, (n, a) in enumerate(calls or [])] or None
    msg = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class LoopLLM:
    """每轮都要再调一次工具，永不收手。"""

    def __init__(self):
        self.calls = 0

    def chat(self, history, tools=None, **kwargs):
        self.calls += 1
        return fake_llm(calls=[("send_emoji", "{}")])


class Exec:
    def __init__(self):
        self.calls = []

    def schemas(self):
        return [{"type": "function", "function": {"name": "send_emoji"}}]

    async def execute(self, name, args, ctx):
        self.calls.append(name)
        return {"ok": True}

    async def send_text(self, ctx, content):
        self.calls.append(("send_text", content))
        return {"ok": True}


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def main():
    default = inspect.signature(agent_loop).parameters["max_rounds"].default
    assert default == 16, default
    print(f"[PASS] 默认往返上限 {default} 轮")

    handler = Capture()
    logging.getLogger("ggbot.tools").addHandler(handler)
    logging.getLogger("ggbot").addHandler(handler)
    try:
        llm, ex = LoopLLM(), Exec()
        out = asyncio.run(agent_loop(llm, ex, [], {}, max_rounds=3))
    finally:
        logging.getLogger("ggbot.tools").removeHandler(handler)
        logging.getLogger("ggbot").removeHandler(handler)

    assert out == "__NO_REPLY__", out
    assert llm.calls == 3 and len(ex.calls) == 3, (llm.calls, ex.calls)
    print("[PASS] 上限 3 时严格只跑 3 轮且不发正文")

    hit = [ln for ln in handler.lines if "轮用尽" in ln]
    assert hit, handler.lines
    print(f"[PASS] 用尽时留日志: {hit[0]}")

    assert tool_pkg.__dict__.get("agent_loop") is agent_loop
    print("ALL PASS")


main()
