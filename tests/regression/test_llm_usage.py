"""验证 LLM 请求/响应 usage 日志与会话列归属（本地临时）。

口径：请求行 = 服务商总数 + 工具/历史/新增三段（和等于总数），响应行 = 输出 + 命中；
字样里不出现「估算拆分」，也不出现第 N 次。
"""
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.llm.llm import LLMClient


class Handler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []
        self.sessions = {}

    def emit(self, record):
        msg = record.getMessage()
        self.lines.append(msg)
        self.sessions[msg] = getattr(record, "session", None)


class FakeProvider:
    """只实现 LLMClient 需要的 provider 契约：单次 complete 返回原始响应。"""

    def __init__(self, usage):
        self.model = "test-model"
        self.request = {}
        self.client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kw: SimpleNamespace(usage=usage)
                )
            )
        )

    def complete(self, messages, **kwargs):
        return self.client.chat.completions.create(messages=messages)


def make_client(usage):
    c = object.__new__(LLMClient)
    c.cfg = SimpleNamespace(llm={})
    c.model = "test-model"
    c.request = {}
    c.chat_provider = FakeProvider(usage)
    c.aux_provider = c.chat_provider
    return c


def main():
    logger = logging.getLogger("ggbot.llm")
    logger.setLevel(logging.DEBUG)
    h = Handler()
    logger.addHandler(h)

    messages = [
        {"role": "system", "content": "系统提示"},
        {"role": "user", "content": "历史问题"},
        {"role": "assistant", "content": "历史回答"},
        {"role": "user", "content": "【本轮消息】现在几点了"},
    ]
    tools = [{"type": "function", "function": {"name": "send_text", "parameters": {}}}]
    usage = SimpleNamespace(
        prompt_tokens=1000, completion_tokens=20,
        prompt_tokens_details=SimpleNamespace(cached_tokens=800),
    )
    c = make_client(usage)
    resp = c.chat(messages, tools, base_len=len(messages) - 1, session="群聊AAAAAAAA")
    assert resp is not None

    req = next(x for x in h.lines if x.startswith("LLM 请求"))
    res = next(x for x in h.lines if x.startswith("LLM 响应"))
    # 请求行：服务商总数打头，三段拆开放在括号里，和等于总数；不带「估算拆分」字样与第 N 次
    head, _, tail = req.partition(" tokens (")
    assert head == "LLM 请求 1000", req
    parts = [int(x.split()[1]) for x in tail.rstrip(")").split(" | ")]
    assert [x.split()[0] for x in tail.rstrip(")").split(" | ")] == ["工具", "历史", "新增"], req
    assert sum(parts) == 1000, (parts, req)
    assert res == "LLM 响应 20 tokens (命中 800/1000 (80%))", res
    assert not any("估算拆分" in x or "第 " in x for x in h.lines), h.lines
    # 会话列：显式传入 session 时，请求/响应两行都归到同一会话（不再落 系统00000000）
    assert h.sessions[req] == "群聊AAAAAAAA" and h.sessions[res] == "群聊AAAAAAAA", h.sessions
    print("[PASS] request", req)
    print("[PASS] response", res)

    # 未传 session 时不写会话字段（由格式化器兜底）
    h.lines.clear()
    h.sessions.clear()
    c.chat(messages, tools, base_len=3)
    req0 = next(x for x in h.lines if x.startswith("LLM 请求"))
    assert h.sessions[req0] is None, h.sessions
    print("[PASS] session_optional")

    # DeepSeek 风格缓存字段
    h.lines.clear()
    usage2 = SimpleNamespace(prompt_tokens=500, completion_tokens=10, prompt_cache_hit_tokens=400)
    c2 = make_client(usage2)
    c2.chat(messages, tools, base_len=1)
    res2 = next(x for x in h.lines if x.startswith("LLM 响应"))
    assert res2 == "LLM 响应 10 tokens (命中 400/500 (80%))", res2
    print("[PASS] deepseek_cache", res2)

    # 无 usage / 无缓存字段
    h.lines.clear()
    make_client(None).chat(messages, tools)
    assert not any(x.startswith("LLM 响应") for x in h.lines), h.lines
    est = next(x for x in h.lines if x.startswith("LLM 请求"))
    assert est.startswith("LLM 请求 ≈"), est  # 缺 usage 时总量明确标注估算
    assert "工具" in est and "历史" in est and "新增" in est, est
    h.lines.clear()
    make_client(SimpleNamespace(prompt_tokens=100, completion_tokens=5)).chat(messages, tools)
    res3 = next(x for x in h.lines if x.startswith("LLM 响应"))
    assert "命中 -" in res3 and "费用" not in res3, res3
    print("[PASS] missing_fields", est, "|", res3)

    # 429 限流：辅助模型按 Retry-After 等；没有头就按分钟级长退避，避免短重试烧光
    import ggbot.llm.llm as llm_mod

    class RateErr(Exception):
        status_code = 429

        def __init__(self, retry_after=None):
            super().__init__("rate limited")
            headers = {"retry-after": retry_after} if retry_after is not None else {}
            self.response = SimpleNamespace(status_code=429, headers=headers)

    class FlakyProvider(FakeProvider):
        def __init__(self, errors):
            super().__init__(SimpleNamespace(prompt_tokens=10, completion_tokens=2))
            self.errors = list(errors)
            self.calls = 0

        def complete(self, messages, **kwargs):
            self.calls += 1
            if self.errors:
                raise self.errors.pop(0)
            return super().complete(messages, **kwargs)

    waits = []
    orig_sleep = llm_mod.time.sleep
    llm_mod.time.sleep = waits.append
    try:
        c3 = make_client(SimpleNamespace(prompt_tokens=10, completion_tokens=2))
        c3.aux_provider = FlakyProvider([RateErr("7"), RateErr()])
        c3._aux_chat([{"role": "user", "content": "hi"}], retries=3)
        assert waits == [7.0, 30.0], waits  # 第二次无 Retry-After：patient 模式 attempt=1 → 15*(1+1)
        print("[PASS] rate_limit_backoff", waits)
    finally:
        llm_mod.time.sleep = orig_sleep

    logger.removeHandler(h)


if __name__ == "__main__":
    main()
    print("ALL PASS")
