"""用真实 DeepSeek 验证新提示词下 表情/语音/记忆 工具的触发率（只观察，不执行工具）。

这是人工观察脚本，不是离线回归：它读本机 db/config.json 的密钥并真的调用付费接口。
默认跳过；要跑时用 GGBOT_LIVE_TESTS=1 python tests/regression/test_tool_usage.py。
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

if os.environ.get("GGBOT_LIVE_TESTS") != "1":
    print("[SKIP] 真实模型触发率观察需要本机配置与网络；设 GGBOT_LIVE_TESTS=1 才跑")
    raise SystemExit(0)

from ggbot.core.config import Config  # noqa: E402
from ggbot.core.presence import SYSTEM_TEMPLATE
from ggbot.llm.llm import LLMClient
from tool import ToolExecutor

cfg = Config()
ex = ToolExecutor(cfg, None, None, None)
llm = LLMClient(cfg)

CASES = [
    ("私聊", "今天被老板骂了，好难受"),
    ("私聊", "我叫阿泽，以后叫我小泽就行，我喜欢猫，讨厌香菜"),
    ("群聊", "哈哈哈哈哈这也太搞笑了"),
    ("私聊", "你还记得我喜欢什么吗"),
]

for scene, text in CASES:
    messages = [
        {"role": "system", "content": SYSTEM_TEMPLATE},
        {"role": "user", "content": f"【本轮消息】（只回应这里的内容）\n[小明] {text}"},
    ]
    resp = llm.chat(messages, ex.schemas())
    msg = resp.choices[0].message
    calls = [(tc.function.name, tc.function.arguments) for tc in (msg.tool_calls or [])]
    content = (msg.content or "").strip()
    print(f"[{scene}] {text}")
    print("  tools:", calls or "（未调用，正文代发）")
    if content:
        print("  text:", content[:80])
