"""Provider 契约：单次请求的参数拼装、embedding 排序、未知 provider 回退。"""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.llm.providers import (
    ChatProvider, EmbeddingProvider, build_chat_provider,
)


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


class FakeChatClient:
    def __init__(self):
        self.seen = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.seen.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))])


client = FakeChatClient()
provider = ChatProvider(
    {"model": "m", "request": {"temperature": 0.3, "thinking": "disabled"}},
    role="chat", client=client,
)
resp = provider.complete([{"role": "user", "content": "hi"}],
                         tools=[{"type": "function", "function": {"name": "x"}}])
check("chat_response", resp.choices[0].message.content == "ok")
kw = client.seen[0]
check("chat_kwargs", kw["model"] == "m" and kw["temperature"] == 0.3
      and kw["tools"][0]["function"]["name"] == "x"
      and kw["extra_body"]["thinking"]["type"] == "disabled", kw)

# overrides 可以单次覆盖 model / max_tokens（识图用）
provider.complete([], overrides={"model": "vision-m", "max_tokens": 12})
kw = client.seen[1]
check("chat_overrides", kw["model"] == "vision-m" and kw["max_tokens"] == 12, kw)

# Agnes：thinking 走 chat_template_kwargs.enable_thinking，空的 stop 不发
agnes = ChatProvider(
    {"model": "agnes-3.0-flash", "base_url": "https://api.agnes-ai.cn/v1",
     "request": {"thinking": "disabled", "stop": []}},
    role="chat", client=client,
)
agnes.complete([{"role": "user", "content": "hi"}])
kw = client.seen[-1]
check("agnes_thinking_disabled",
      kw.get("extra_body") == {"chat_template_kwargs": {"enable_thinking": False}}
      and "stop" not in kw, kw)
agnes_on = ChatProvider(
    {"model": "agnes-3.0-flash", "base_url": "https://api.agnes-ai.cn/v1",
     "request": {"thinking": "enabled"}},
    role="chat", client=client,
)
agnes_on.complete([{"role": "user", "content": "hi"}])
check("agnes_thinking_enabled",
      client.seen[-1].get("extra_body") == {"chat_template_kwargs": {"enable_thinking": True}},
      client.seen[-1].get("extra_body"))

# 未知 provider 回退到 openai 兼容，不抛错
unknown = build_chat_provider({"provider": "some-vendor", "model": "m"}, client=client)
check("unknown_provider_fallback", unknown.provider == "openai")


class FakeEmbeddingClient:
    def __init__(self):
        self.embeddings = SimpleNamespace(create=self.create)
        self.seen = []

    def create(self, **kwargs):
        self.seen.append(kwargs)
        return SimpleNamespace(data=[
            SimpleNamespace(index=1, embedding=[2.0, 2.0]),
            SimpleNamespace(index=0, embedding=[1.0, 1.0]),
        ])


emb_client = FakeEmbeddingClient()
emb = EmbeddingProvider({"enabled": True, "model": "e", "batch_size": 8}, client=emb_client)
rows = emb.embed_batch(["a", "b"])
check("embedding_sorted", rows[0].tolist() == [1.0, 1.0]
      and rows[1].tolist() == [2.0, 2.0], [r.tolist() for r in rows])
check("embedding_call", emb_client.seen[0]["model"] == "e"
      and emb_client.seen[0]["input"] == ["a", "b"])

disabled = EmbeddingProvider({"enabled": False, "model": "e"})
check("embedding_disabled", disabled.enabled is False and disabled.client is None)
print("ALL PASS")
