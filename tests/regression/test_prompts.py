"""提示词单一来源：defaults 兼容层、记忆提示词、识图默认值与占位提示。"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.config import Config
from ggbot.core.presence.defaults import SCHEDULE_BLOCK as OLD_SCHEDULE
from ggbot.core.presence.defaults import SYSTEM_TEMPLATE as OLD_SYSTEM
from ggbot.prompts.context import NEW_MESSAGE_PREFIX, tail_bridge
from ggbot.prompts.identity import SYSTEM_TEMPLATE
from ggbot.prompts.memory import EXTRACT_SYSTEM, RECONCILE_SYSTEM, extract_prompt, reconcile_prompt
from ggbot.prompts.schedule import SCHEDULE_BLOCK
from ggbot.prompts.tools import PLACEHOLDER_HINT
from ggbot.prompts.vision import DEFAULT_VISION_PROMPT


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


check("identity_shim", OLD_SYSTEM == SYSTEM_TEMPLATE and "童心然" in SYSTEM_TEMPLATE)
check("schedule_shim", OLD_SCHEDULE == SCHEDULE_BLOCK and "【日程到点】" in SCHEDULE_BLOCK)
check("new_message_prefix", NEW_MESSAGE_PREFIX.startswith("你收到了一条新消息"))
check("tail_bridge", "当前会话（群聊A）" in tail_bridge("群聊A"))

prompt = extract_prompt("小明#123 说周五交稿", 3)
check("extract_prompt", "小明#123 说周五交稿" in prompt and "最多 3 条" in prompt
      and EXTRACT_SYSTEM.startswith("你负责从聊天记录"))
rec = reconcile_prompt(
    [{"i": 1, "kind": "event", "subject": "小明", "content": "周五交稿"}],
    [{"n": 1, "kind": "event", "subject": "小明", "content": "下周交稿"}],
)
check("reconcile_prompt", "已有记忆" in rec and "1. [event/小明] 周五交稿" in rec
      and RECONCILE_SYSTEM.startswith("你负责合并"))
check("placeholder_hint", "send_emoji" in PLACEHOLDER_HINT)

# 识图默认提示词从 prompts.vision 来：模板缺省时 config 兜底成同一份
tmp = Path(tempfile.mkdtemp(prefix="ggbot_prompts_")) / "c.json"
tmp.write_text(json.dumps({"models": {"chat": {"base_url": "https://a/v1", "api_key": "k",
                                               "model": "m"},
                                       "aux": {}, "vision": {}, "embedding": {}},
                           "web": {"host": "127.0.0.1", "port": 1, "token": "t"},
                           "storage": {"temp_dir": "temp/_p", "db_path": "db/_p.db"}}),
               encoding="utf-8")
cfg = Config(tmp)
check("vision_default", cfg.vision["prompt"] == DEFAULT_VISION_PROMPT)
print("ALL PASS")
