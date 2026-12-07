"""辅助聊天模型路由：记忆提炼/合并走 aux，未配置时回退主模型。"""
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.config import Config
from ggbot.llm.llm import LLMClient


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


TMP = Path(tempfile.mkdtemp(prefix="ggbot_aux_"))


class FakeProvider:
    model = "fake"
    request = {}
    client = None

    def __init__(self, name):
        self.name = name
        self.calls = []

    def complete(self, messages, **kwargs):
        self.calls.append(messages)
        msg = SimpleNamespace(content="[]", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=None)


def make_cfg(aux):
    data = {
        "models": {
            "chat": {"base_url": "https://chat.example/v1", "api_key": "ck",
                     "model": "chat-m", "request": {}, "pricing": {},
                     "context": {}},
            "aux": aux,
            "vision": {"enabled": False},
            "embedding": {"enabled": False},
        },
        "web": {"host": "127.0.0.1", "port": 1, "token": "t", "log_level": "INFO"},
        "storage": {"temp_dir": "temp/_aux", "db_path": "db/_aux.db"},
    }
    path = TMP / "c.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return Config(path)


# 1. 配了 aux：两个记忆任务都打到 aux
cfg = make_cfg({"enabled": True, "base_url": "https://aux.example/v1",
                "api_key": "ak", "model": "aux-m"})
chat, aux = FakeProvider("chat"), FakeProvider("aux")
llm = LLMClient(cfg, models=SimpleNamespace(chat=chat, aux=aux, embedding=None))
llm.extract_memories("小明说他周五交稿", session="群聊1A2B")
llm.reconcile_memories([{"i": 1, "kind": "event", "subject": "小明", "content": "周五交稿"}],
                       [], session="群聊1A2B")
check("aux_called", len(aux.calls) == 2, len(aux.calls))
check("chat_untouched", len(chat.calls) == 0, len(chat.calls))

# 2. 没配 aux：自动回退主模型
cfg = make_cfg({})
chat, aux = FakeProvider("chat"), FakeProvider("aux")
llm = LLMClient(cfg, models=SimpleNamespace(chat=chat, aux=None, embedding=None))
llm.extract_memories("随便一段", session="s")
check("fallback_to_chat", len(chat.calls) == 1 and len(aux.calls) == 0,
      (len(chat.calls), len(aux.calls)))

# 3. aux 价格覆盖只影响 aux 记账（这里只校验解析结果，不抓日志）
cfg = make_cfg({"enabled": True, "model": "aux-m",
                "pricing": {"input_per_mtok": 0.5, "output_per_mtok": 1}})
chat, aux = FakeProvider("chat"), FakeProvider("aux")
llm = LLMClient(cfg, models=SimpleNamespace(chat=chat, aux=aux, embedding=None))
check("aux_pricing_resolved", llm.aux_pricing.get("input_per_mtok") == 0.5,
      llm.aux_pricing)
print("ALL PASS")
