"""LLM 重试分类回归：4xx（429 除外）不重试，5xx 退避重试，429 走限流等待。

主聊天 chat 与后台 _aux_chat 同一口径；sleep 打桩避免真等。
"""

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

import ggbot.llm.llm as llm_mod  # noqa: E402
from ggbot.llm.llm import LLMClient, LLMError  # noqa: E402

FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


class FakeProvider:
    model = "test-model"
    request = {}

    def __init__(self, exc):
        self.exc = exc
        self.calls = 0
        self.client = SimpleNamespace()

    def complete(self, messages, **kwargs):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(usage=None, choices=[
            SimpleNamespace(message=SimpleNamespace(content="[]"))])


def make_client(exc):
    c = object.__new__(LLMClient)
    c.cfg = SimpleNamespace(llm={})
    c.chat_provider = FakeProvider(exc)
    c.aux_provider = c.chat_provider
    c.model = "test-model"
    c.request = {}
    return c


def make_http_err(status, headers=None):
    e = RuntimeError(f"HTTP {status}")
    e.status_code = status
    e.response = SimpleNamespace(status_code=status, headers=headers or {})
    return e


sleeps = []
_orig_sleep = llm_mod.time.sleep
llm_mod.time.sleep = lambda s: sleeps.append(s)
try:
    msgs = [{"role": "user", "content": "hi"}]

    # 401/400/403/404：参数或鉴权错误，一次就抛 LLMError，不重试、不 sleep
    for code in (400, 401, 403, 404):
        c = make_client(make_http_err(code))
        sleeps.clear()
        err = None
        try:
            c.chat(msgs, retries=3)
        except LLMError as e:
            err = e
        check(f"chat_http_{code}_raises", isinstance(err, LLMError), True)
        check(f"chat_http_{code}_calls", c.chat_provider.calls, 1)
        check(f"chat_http_{code}_no_sleep", len(sleeps), 0)
        check(f"chat_http_{code}_not_retryable", c._non_retryable(make_http_err(code)), True)

    # _aux_chat 对 401 同样不重试
    c = make_client(make_http_err(401))
    sleeps.clear()
    err = None
    try:
        c._aux_chat(msgs, retries=6)
    except LLMError as e:
        err = e
    check("aux_http_401_raises", isinstance(err, LLMError), True)
    check("aux_http_401_calls", c.aux_provider.calls, 1)
    check("aux_http_401_no_sleep", len(sleeps), 0)

    # 503：按 retries 重试，退避等待，最后耗尽抛 LLMError
    c = make_client(make_http_err(503))
    sleeps.clear()
    err = None
    try:
        c.chat(msgs, retries=3)
    except LLMError as e:
        err = e
    check("chat_http_503_raises", isinstance(err, LLMError), True)
    check("chat_http_503_calls", c.chat_provider.calls, 3)
    check("chat_http_503_retry_waits", sleeps, [1.5, 3.0])

    # 网络异常（无状态码）：维持旧退避
    c = make_client(ConnectionError("reset"))
    sleeps.clear()
    try:
        c.chat(msgs, retries=2)
    except LLMError:
        pass
    check("chat_network_calls", c.chat_provider.calls, 2)
    check("chat_network_wait", sleeps, [1.5])

    # 429：重试且走限流等待，不是普通短退避
    c = make_client(make_http_err(429, {"retry-after": "4"}))
    sleeps.clear()
    try:
        c.chat(msgs, retries=2)
    except LLMError:
        pass
    check("chat_429_calls", c.chat_provider.calls, 2)
    check("chat_429_wait_retry_after", sleeps, [4.0])
    check("chat_429_retryable", c._non_retryable(make_http_err(429)), False)

    c = make_client(make_http_err(429))
    sleeps.clear()
    try:
        c._aux_chat(msgs, retries=2)
    except LLMError:
        pass
    check("aux_429_calls", c.aux_provider.calls, 2)
    check("aux_429_patient_wait", sleeps, [15.0])
finally:
    llm_mod.time.sleep = _orig_sleep

print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)