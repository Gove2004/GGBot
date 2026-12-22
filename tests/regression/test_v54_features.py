"""v5.4：提示词瘦身、三段式历史（不注入时间）、上线窗口。"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ggbot.core.presence.context import ContextBuilder  # noqa: E402
from ggbot.prompts.identity import SYSTEM_TEMPLATE  # noqa: E402
from ggbot.core.storage import REPLY_ANSWERED, Storage  # noqa: E402
from ggbot.util.session import SYSTEM_SESSION_ID  # noqa: E402
from test_startup_online import StubLLM, inbound, make_pm  # noqa: E402
from tool.base import AI_HIDDEN, ToolRegistry, ToolRuntime  # noqa: E402


def test_prompt_and_tools() -> None:
    # 详细默认人设约三千字，上限留到 5000 字；防回退见 test_context_limits 的静态人设断言
    assert len(SYSTEM_TEMPLATE) <= 5000, len(SYSTEM_TEMPLATE)
    root = Path(tempfile.mkdtemp())
    st = Storage(root / "t.db")
    # 语音工具的 is_enabled 要求 api_key + 参考音频：CI 没有本机的 tool/media/audio/config.json，
    # 这里给临时 tool_dir 写一份假配置，别让「工具可见」这条契约取决于跑测的机器。
    audio = root / "tool" / "media" / "audio"
    audio.mkdir(parents=True)
    # is_enabled 只检查参考音频是不是文件，不需要真音频；不复制仓库里 1.9MB 的样本
    (audio / "voice_ref.wav").write_bytes(b"RIFF")
    (audio / "config.json").write_text(json.dumps({
        "enabled": True, "api_key": "test-key", "reference_voice_path": "voice_ref.wav",
    }), encoding="utf-8")
    cfg = SimpleNamespace(temp_dir=root / "temp", tool_dir=root / "tool")
    reg = ToolRegistry(ToolRuntime(cfg, st, None, None))
    visible = {t.name: t for t in reg.dispatched()}
    assert not (AI_HIDDEN & set(visible)), AI_HIDDEN & set(visible)
    assert "send_voice" in visible and "kv_set" in visible
    for name, tool in visible.items():
        assert len(tool.description) <= 40, (name, tool.description)
    st.close()
    shutil.rmtree(root, ignore_errors=True)


async def _pipe_context() -> None:
    root = Path(tempfile.mkdtemp())
    st = Storage(root / "t.db")
    sid = st.get_or_create_session("group:G", "group")
    st.add_message(sid, "assistant", "bot", "旧回答", msg_id="c", ts="2026-11-30 23:58:00")
    st.add_message(sid, "user", "u1", "旧消息", msg_id="a", ts="2026-11-30 23:59:00",
                   sender_name="小红")
    st.add_message(sid, "user", "u2", "新消息", msg_id="b", ts="2026-12-01 00:01:00",
                   sender_name="小红")
    st.finish_backlog(["a", "b"], REPLY_ANSWERED)
    cfg = SimpleNamespace(
        context={"max_history_messages": 10, "token_budget": 10000,
                 "archive_batch_messages": 0, "archive_enabled": False,
                 "archive_enabled": True},
        llm={})
    ctx = ContextBuilder(cfg, st, StubLLM())
    asm = await ctx.assemble(sid, [{
        "sender": "u2", "sender_name": "小红", "content": "在吗",
        "session_id": sid, "ts": "2026-12-01 00:02:00",
    }], overflow=0)
    text = "\n".join(m["content"] for m in asm.messages)
    assert "小红|旧消息" in text, text
    assert "小红|新消息" in text, text
    assert "23:59|" not in text and "00:01|" not in text, "消息前不再注入时间"
    # 自己的历史回复不带输入格式：否则模型会把 `会话|用户|` 当成输出格式照抄
    assistant = [m for m in asm.messages if m["role"] == "assistant"]
    assert assistant and assistant[-1]["content"] == "旧回答", assistant
    st.close()
    shutil.rmtree(root, ignore_errors=True)


async def _window() -> None:
    root = Path(tempfile.mkdtemp())
    storage, pm = make_pm({
        "wake_interval_min": 60, "online_window_min": 1,
        "online_extend_per_turn_min": 1, "online_max_min": 60,
        "wake_on_at_message": True, "wake_on_name": False, "wake_on_private": True,
        "session_turn_gap_min_sec": 0, "session_turn_gap_max_sec": 0,
    }, db=root / "w.db")
    # 普通群消息只入库，不开窗
    await pm.handle_message(inbound("m1", content="随便聊聊", key="group:G"))
    sid = storage.get_or_create_session("group:G", "group")
    assert not pm.inbound.window_online
    assert storage.count_backlog(sid) == 1
    # @ 立即开窗
    await pm.handle_message(inbound("m2", is_at=True, content="在吗", key="group:G"))
    assert pm.inbound.window_online
    seen = []

    async def fake(batch):
        seen.append([m["msg_id"] for m in batch])
        return True

    pm.decision.process_batch = fake
    before = pm.inbound._deadline - pm.inbound._started
    await pm.inbound.tick()
    assert seen and seen[0] == ["m1", "m2"], seen
    assert pm.inbound._deadline - pm.inbound._started >= before + 59
    # 续期封顶 60 分钟。deadline 是 time.monotonic() 加大数再相减，末位舍入在 windows-latest
    # 上会翻出 3600.0000000x，留半秒容差——验的是「封顶在一小时」这个语义，不是浮点末位
    for _ in range(100):
        pm.inbound._extend()
    assert pm.inbound._deadline - pm.inbound._started <= 3600.5
    # 私聊立即开窗
    pm.inbound._state = "offline"
    await pm.handle_message({"key": "c2c:C", "scene": "c2c", "sender": "u7",
                             "sender_name": "小红", "content": "私聊", "msg_id": "m3",
                             "msg_seq": 1, "event_id": None, "is_at": False,
                             "passive_ok": False})
    assert pm.inbound.window_online
    # 闸门：纯收尾跳过，@ 必回
    assert pm.inbound._gate("group:G", [{"content": "嗯", "ts": "2026-12-01 10:00:00"}])
    assert not pm.inbound._gate("group:G", [{"content": "嗯", "is_at": True,
                                             "ts": "2026-12-01 10:00:00"}])
    # 日程到点也开窗并续期（window 模式走统一队列：run_schedule 排队 → 同一个消费者跑 decision.run）
    pm.inbound._state = "offline"
    pm.decision.run = lambda trigger: asyncio.sleep(0, result="sent")
    await pm.run_schedule("group:G", {"id": 1, "content": "到点看看"})
    assert pm.inbound.window_online
    assert pm.inbound._reason == "task"
    storage.close()
    shutil.rmtree(root, ignore_errors=True)


def main() -> None:
    test_prompt_and_tools()
    asyncio.run(_pipe_context())
    asyncio.run(_window())
    print("ALL PASS test_v54_features")


if __name__ == "__main__":
    main()
