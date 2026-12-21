"""v5.4：提示词瘦身、三段式历史（不注入时间）、预写日记、上线窗口。"""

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

from ggbot.core.presence import day_script  # noqa: E402
from ggbot.core.presence.context import ContextBuilder  # noqa: E402
from ggbot.prompts.identity import SYSTEM_TEMPLATE  # noqa: E402
from ggbot.core.storage import REPLY_ANSWERED, Storage  # noqa: E402
from ggbot.util.session import SYSTEM_SESSION_ID  # noqa: E402
from test_startup_online import StubLLM, inbound, make_pm  # noqa: E402
from tool.base import AI_HIDDEN, ToolRegistry, ToolRuntime  # noqa: E402


def test_prompt_and_tools() -> None:
    assert len(SYSTEM_TEMPLATE) <= 1200, len(SYSTEM_TEMPLATE)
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
    cfg = SimpleNamespace(temp_dir=root / "temp", tool_dir=root / "tool",
                          life={"enabled": True})
    reg = ToolRegistry(ToolRuntime(cfg, st, None, None))
    visible = {t.name: t for t in reg.dispatched()}
    assert not (AI_HIDDEN & set(visible)), AI_HIDDEN & set(visible)
    assert "send_voice" in visible and "kv_set" in visible
    assert "diary_at" in visible and "diary_write" in visible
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
    day_script.ensure_day(st, day_script.today())
    cfg = SimpleNamespace(
        context={"max_history_messages": 10, "token_budget": 10000,
                 "archive_batch_messages": 0, "archive_enabled": False,
                 "archive_enabled": True},
        life={"enabled": True}, llm={})
    ctx = ContextBuilder(cfg, st, StubLLM())
    asm = await ctx.assemble(sid, [{
        "sender": "u2", "sender_name": "小红", "content": "在吗",
        "session_id": sid, "ts": "2026-12-01 00:02:00",
    }], overflow=0)
    text = "\n".join(m["content"] for m in asm.messages)
    assert "群聊#G|小红#u1|旧消息" in text, text
    assert "群聊#G|小红#u2|新消息" in text, text
    assert "23:59|" not in text and "00:01|" not in text, "消息前不再注入时间"
    # 自己的历史回复不带输入格式：否则模型会把 `会话|用户|` 当成输出格式照抄
    assistant = [m for m in asm.messages if m["role"] == "assistant"]
    assert assistant and assistant[-1]["content"] == "旧回答", assistant
    assert "系统#0000|日程状态|" in text, text
    # 日记是每轮会变的动态状态，拼在最后一条 user 里（稳定历史在前，缓存前缀才不会被截断）
    assert text.index("系统#0000|日程状态|") > text.index("旧消息"), text
    assert "系统#0000|日程状态|" in asm.messages[-1]["content"], asm.messages[-1]
    # 同一条日程要落进系统会话，重复组装不能重复记录
    sys_msgs = st.get_recent_messages(SYSTEM_SESSION_ID, 10)
    assert len(sys_msgs) == 1, sys_msgs
    assert sys_msgs[0]["sender_name"] == "日程状态", sys_msgs[0]
    await ctx.assemble(sid, [{
        "sender": "u2", "sender_name": "小红", "content": "在吗",
        "session_id": sid, "ts": "2026-12-01 00:02:00",
    }], overflow=0)
    assert len(st.get_recent_messages(SYSTEM_SESSION_ID, 10)) == 1, "同一块只记一次"
    st.close()
    shutil.rmtree(root, ignore_errors=True)


def test_diary_write_and_query() -> None:
    root = Path(tempfile.mkdtemp())
    st = Storage(root / "t.db")
    day = "2026-12-02"
    row = day_script.ensure_day(st, day)
    assert day_script.validate(row["blocks"]) is None
    out = day_script.write(st, day, "15:10", "15:30", "喝了杯奶茶")
    assert out["ok"], out
    got = day_script.at(st, day, "15:20")
    assert got["block"]["event"] == "喝了杯奶茶", got
    assert day_script.validate(day_script._read_day_blocks(st, day)) is None
    assert day_script.write(st, day, "16:00", "16:10", "又写了一块")["ok"]
    # 写日记不设次数/块数上限：连续写 30 块也全部成功
    for i in range(30):
        minute = 8 * 60 + i * 2
        start, end = f"{minute // 60:02d}:{minute % 60:02d}", f"{(minute + 1) // 60:02d}:{(minute + 1) % 60:02d}"
        assert day_script.write(st, day, start, end, f"第 {i} 块")["ok"]
    assert len(day_script._read_day_blocks(st, day)) > 24
    # 生成新一天不读记忆：梦里、走神、夜里都不沾记忆内容，也不调用记忆列表
    class _NoSeedStore:
        def list_memories(self, *a, **kw):
            raise AssertionError("日记生成不该读记忆")
    blocks = day_script.generate(day)
    assert day_script.validate(blocks) is None
    events = " ".join(b["event"] for b in blocks)
    assert "梦到" not in events and "走神" not in events and "脑子里冒出" not in events, blocks
    seeded = day_script.ensure_day(_NoSeedStore(), "2026-12-03")
    assert day_script.validate(seeded["blocks"]) is None and "writes" not in seeded, seeded
    regen = day_script.regenerate(st, day)
    assert day_script.validate(regen["blocks"]) is None and "writes" not in regen, regen
    st.close()
    shutil.rmtree(root, ignore_errors=True)


async def _window() -> None:
    root = Path(tempfile.mkdtemp())
    storage, pm = make_pm({
        "mode": "window", "wake_interval_min": 60, "online_window_min": 1,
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

    async def fake(batch, st=None):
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
    pm.decision.run = lambda trigger, st=None: asyncio.sleep(0, result="sent")
    await pm.run_schedule("group:G", {"id": 1, "content": "到点看看"})
    assert pm.inbound.window_online
    assert pm.inbound._reason == "task"
    storage.close()
    shutil.rmtree(root, ignore_errors=True)


def main() -> None:
    test_prompt_and_tools()
    asyncio.run(_pipe_context())
    test_diary_write_and_query()
    asyncio.run(_window())
    print("ALL PASS test_v54_features")


if __name__ == "__main__":
    main()
