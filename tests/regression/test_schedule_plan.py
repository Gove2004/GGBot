"""阶段 2：预写日记生成 plan 日程，上下文读当前块，手动改写同步回日程。

盯的是合并后的第一段：day_script 不再只写 life_days，plan 日程成为主读，
聊天上下文注入的格式与生活日志的记录幂等键都不变。
"""

import asyncio
import atexit
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ggbot.core.presence import day_script  # noqa: E402
from ggbot.core.presence.context import ContextBuilder  # noqa: E402
from ggbot.core.storage import Storage  # noqa: E402
from ggbot.util.session import SYSTEM_SESSION_ID  # noqa: E402
from test_startup_online import StubLLM  # noqa: E402

ROOT = Path(tempfile.mkdtemp())
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))


def test_generate_writes_plans() -> None:
    st = Storage(ROOT / "plan.db")
    day = day_script.today()
    row = day_script.ensure_day(st, day)
    start, end = day_script._day_bounds(day)
    plans = st.list_day_plans(start, end)
    assert plans, "预写日记没有写成 plan 日程"
    assert len(plans) == len(row["blocks"]), (len(plans), len(row["blocks"]))
    for p in plans:
        assert p["kind"] == "plan" and p["source"] == "ai", p
        assert p["origin"] == "ai_nightly" and p["scope"] == "global", p
        assert p["wake"] == 0 and p["status"] == "pending", p
        assert p["due_ts"] == p["start_ts"], p
        assert p["end_ts"] and p["end_ts"] > p["start_ts"], p
    # 双写过渡：life_days 仍在，回滚时旧页面还能读
    assert st.get_life_day(day)["blocks"] == row["blocks"]

    # 重复 ensure 不会重复插行
    day_script.ensure_day(st, day)
    assert len(st.list_day_plans(start, end)) == len(plans)

    # 当前块按 plan 读：第一块开始后一分钟
    first = plans[0]
    now = datetime.fromtimestamp(int(first["start_ts"]) + 60)
    cur = day_script.current(st, now)
    assert cur and cur["schedule_id"] == first["id"], cur
    assert cur["event"] == first["content"], cur
    assert day_script.is_sleeping(st, now) == ("睡" in first["content"])
    st.close()


def test_context_injects_plan_once() -> None:
    st = Storage(ROOT / "ctx.db")
    sid = st.get_or_create_session("group:P", "group")
    st.add_message(sid, "user", "u1", "在吗", msg_id="a", sender_name="小红")
    day_script.ensure_day(st, day_script.today())
    cfg = SimpleNamespace(
        context={"max_history_messages": 10, "token_budget": 10000,
                 "archive_batch_messages": 0, "archive_enabled": False,
                 "message_format": "pipe"},
        life={"enabled": True}, llm={})
    ctx = ContextBuilder(cfg, st, StubLLM())
    msg = {"sender": "u1", "sender_name": "小红", "content": "在吗",
           "session_id": sid, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

    async def once() -> str:
        asm = await ctx.assemble(sid, [msg], overflow=0)
        return "\n".join(m["content"] for m in asm.messages)

    text = asyncio.run(once())
    assert "|系统0000|日程状态|" in text, text
    sys_msgs = st.get_recent_messages(SYSTEM_SESSION_ID, 10)
    assert len(sys_msgs) == 1, sys_msgs
    assert str(sys_msgs[0]["msg_id"]).startswith("sched:"), sys_msgs[0]
    asyncio.run(once())
    assert len(st.get_recent_messages(SYSTEM_SESSION_ID, 10)) == 1, "同一块只记一次"
    # 系统记录不进模型历史：只在 start 注入一次，不和历史重复
    assert text.count("|系统0000|日程状态|") == 1, text
    st.close()


def test_manual_write_syncs_plans() -> None:
    st = Storage(ROOT / "write.db")
    day = "2026-12-02"
    day_script.ensure_day(st, day)
    start, end = day_script._day_bounds(day)
    before = st.list_day_plans(start, end)
    out = day_script.write(st, day, "15:10", "15:30", "喝了杯奶茶")
    assert out["ok"], out
    plans = st.list_day_plans(start, end)
    # 切开原来那一块，前后两段 + 新事件：比原来多两块
    assert len(plans) == len(before) + 2, (len(before), len(plans))
    assert any("奶茶" in p["content"] for p in plans), plans
    got = day_script.at(st, day, "15:20")
    assert got["block"]["event"] == "喝了杯奶茶", got
    # life_days 与 plan 日程两份都在，内容一致
    assert st.get_life_day(day)["blocks"] == day_script._rows_to_blocks(plans)

    # 重新生成只改行内容，不换行 id：到点记录的幂等键不会因为文案变了就重写
    day2 = "2026-12-03"
    day_script.ensure_day(st, day2)
    s2, e2 = day_script._day_bounds(day2)
    ids = sorted(int(p["id"]) for p in st.list_day_plans(s2, e2))
    regen = day_script.regenerate(st, day2, seeds=["她喜欢猫"])
    assert regen["blocks"] and "她喜欢猫" in " ".join(b["event"] for b in regen["blocks"])
    assert sorted(int(p["id"]) for p in st.list_day_plans(s2, e2)) == ids
    st.close()


def main() -> None:
    test_generate_writes_plans()
    test_context_injects_plan_once()
    test_manual_write_syncs_plans()
    print("ALL PASS test_schedule_plan")


if __name__ == "__main__":
    main()
