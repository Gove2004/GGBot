"""上下文组装 / 积压上限 / token 口径回归测试（本地临时）。

新口径：请求 = 静态人设 + 历史窗口（按条数截断，默认 1024，每条带 [时:分]）
+ 本轮消息；相关记忆不再自动注入（只用 memory_search 工具查）；会话摘要与 system 里的工具提示词都已去掉。
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import ggbot.core.presence as pm_mod  # noqa: F401 - 包级再导出，顺带确认对外名字还在
import ggbot.core.presence.decision as decision_mod
from ggbot.core.outbox import Outbox
from ggbot.core.presence import SYSTEM_TEMPLATE, PresenceManager
from ggbot.core.storage import READ_READ, REPLY_ANSWERED, REPLY_NONE, Storage


class StubLLM:
    @staticmethod
    def estimate_tokens(text):
        if not text:
            return 0
        cjk = sum(1 for ch in text if "一" <= ch <= "龥")
        return int(cjk + (len(text) - cjk) / 4) + 8

    def estimate_messages_tokens(self, messages):
        return sum(self.estimate_tokens(m.get("content") or "") for m in messages)


class StubExecutor:
    """这一份只测上下文组装：agent 循环被改写、正文一条都不发，
    只挂一个真 Outbox 让 PresenceManager 接得出装配。"""

    def __init__(self, outbox):
        self.outbox = outbox
        self.calls = []

    def schemas(self):
        return []

    async def run_turn(self, llm, messages, ctx, base_len=None):
        self.calls.append((llm, messages, ctx, base_len))
        return ""


class StubMemory:
    def __init__(self, hits=None):
        self.hits = hits if hits is not None else [
            {"content": "小明喜欢喝美式，不加糖"},
            {"content": "小红最近在准备考研"},
        ]
        self.queries = []

    def search(self, query, k=3, min_score=None, touch=False):
        self.queries.append((query, k, min_score, touch))
        return self.hits[:k]


def make_pm(storage, context, memory=None):
    cfg = SimpleNamespace(
        presence={}, reply={},
        backlog={"max_scan_messages": 256, "online_max_messages": 16},
        context=context,
        llm={},
    )
    pm = PresenceManager(cfg, storage, StubLLM(), StubExecutor(Outbox(cfg, storage)),
                         bot=None, memory=memory)
    pm.perms.set_level("u1", 3, name="小明")
    pm.perms.set_level("u2", 1, name="小红")
    return pm


async def main():
    db = Path(__file__).resolve().parent / "_ctx_test.db"
    for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        p.unlink(missing_ok=True)
    storage = Storage(db)
    sid = storage.get_or_create_session("group:TESTGROUP", "group")

    for i in range(80):
        storage.add_message(sid, "user", "u1", f"第{i}轮问题：" + "聊" * 40, msg_id=f"h{i}u",
                            read_state=READ_READ, reply_state=REPLY_ANSWERED, sender_name="小明",
                            ts=f"2026-11-30 00:{i % 60:02d}:00")
        storage.add_message(sid, "assistant", "bot", f"第{i}轮回答：" + "好" * 40, msg_id=f"h{i}a",
                            read_state=READ_READ, reply_state=REPLY_NONE,
                            ts=f"2026-11-30 00:{i % 60:02d}:10")

    # ---------- 默认口径 ----------
    default = make_pm(storage, {})
    assert default.context.history_limit == 1024, default.context.history_limit
    assert default.context.budget_tokens == 128000, default.context.budget_tokens
    assert default.archiver.batch == 64, default.archiver.batch
    assert default.archiver.overflow == 512, default.archiver.overflow
    assert default.inbound.backlog_limit == 256, default.inbound.backlog_limit
    assert not hasattr(storage, "get_summary") and not hasattr(storage, "save_summary"), \
        "会话摘要机制已去掉（128k 预算装得下 1024 条历史）"
    print("[PASS] defaults", "history=1024 budget=128000 batch=64 overflow=512 backlog=256")

    # 默认路径：没有测试覆写 agent_loop 时，_agent_loop 必须按绑定方法签名调用 executor.run_turn
    probe_ctx = {"session_id": sid}
    probe_msgs = [{
        "session_id": sid, "content": "默认路径探针", "msg_id": "probe1",
        "sender": "u1", "sender_name": "小明", "is_at": True, "passive_ok": True,
        "ts": "2026-11-30 00:14:00",
    }]
    decision_mod.agent_loop = None
    await default.decision._agent_loop(sid, probe_msgs, probe_ctx)
    calls = default.decision.executor.calls
    assert len(calls) == 1, calls
    llm_arg, messages_arg, ctx_arg, base_len_arg = calls[0]
    assert llm_arg is default.llm and ctx_arg is probe_ctx, "默认 run_turn 的 llm/ctx 位置错位"
    assert messages_arg[0]["role"] == "system" and messages_arg[-1]["content"].startswith("你收到了一条新消息")
    assert base_len_arg == len(messages_arg) - 1, (base_len_arg, len(messages_arg))
    print("[PASS] default_executor_path", "绑定方法调用未重复传 executor")

    captured = {}

    async def fake_agent_loop(_llm, _executor, messages, ctx, max_rounds=6, base_len=None):
        captured["messages"] = messages
        captured["base_len"] = base_len
        captured["ctx"] = ctx
        return ""

    decision_mod.agent_loop = fake_agent_loop

    mem = StubMemory()
    pm = make_pm(storage, {"max_history_messages": 128, "token_budget": 2000,
                           "archive_batch_messages": 32, "archive_overflow_messages": 512,
                           "archive_enabled": False}, mem)

    msgs = [{
        "session_id": sid, "content": "现在几点了", "msg_id": "cur1",
        "sender": "u1", "sender_name": "小明", "is_at": True, "passive_ok": True,
        "ts": "2026-11-30 00:14:00",
    }]
    await pm.decision._agent_loop(sid, msgs, {"session_id": sid})

    messages = captured["messages"]
    assert messages[0] == {"role": "system", "content": SYSTEM_TEMPLATE}, "首段必须是原样静态人设"
    assert messages[-1]["content"].startswith("你收到了一条新消息"), messages[-1]
    assert "00:14|群聊#TEST|小明#u1|现在几点了 @你" in messages[-1]["content"], messages[-1]
    assert all("{memory_digest}" not in m["content"] and "{tool_hints}" not in m["content"]
               for m in messages), "人设不再带占位符"
    body = messages[1:-1]
    assert len(body) == 128, len(body)
    assert body[-1] == {"role": "assistant",
                        "content": "第79轮回答：" + "好" * 40}, body[-1]
    assert body[0]["role"] == "user" and body[0]["content"].startswith(
        "11-30 00:16|群聊#TEST|小明#u1|第16轮问题"), body[0]
    assert "更早的对话摘要" not in json_dumps(messages), "请求里不再有摘要段"
    assert all(m["role"] != "system" for m in messages[1:]), "记忆段已彻底退出上下文"
    assert mem.queries == [], "固定注入已删除：组装上下文不再自己检索记忆"
    assert captured["base_len"] == 1 + 128, captured["base_len"]
    # 面板上下文页读的是这次真实请求的快照：系统提示词 / 工具 / 日程与状态 / messages
    snap = pm.context.requests_snapshot()["selected"]
    assert snap["session_id"] == sid and snap["kind"] == "message", snap
    assert snap["system_prompt"] == SYSTEM_TEMPLATE and snap["messages"] == messages, snap
    assert snap["tools"] == [] and snap["base_len"] == 1 + 128 and snap["tokens"] > 0, snap
    # 日程驱动请求同样记录，并带上日程信息
    captured.clear()
    sched = {"id": 5, "due_ts": 1700000000, "content": "提醒喝水", "action": "叫小明喝水",
             "owner": "u1", "owner_name": "小明"}
    await pm.decision._agent_loop(sid, [], {"session_id": sid}, schedule=sched)
    snap2 = pm.context.requests_snapshot()["selected"]
    assert snap2["kind"] == "schedule" and snap2["schedule"]["content"] == "提醒喝水", snap2["schedule"]
    assert "日程" in snap2["messages"][-1]["content"] and "提醒喝水" in snap2["messages"][-1]["content"], snap2["messages"][-1]
    total = pm.llm.estimate_messages_tokens(messages)
    print("[PASS] context_assembly",
          f"system=静态 历史={len(body)}/128 本轮=1 无记忆段 total={total}")

    # 即便记忆库里能搜到东西，也不自动注入；检索只由模型调 memory_search 触发
    pm_nomem = make_pm(storage, {"max_history_messages": 128, "archive_enabled": False},
                       StubMemory(hits=[{"content": "不该出现在上下文里"}]))
    captured.clear()
    await pm_nomem.decision._agent_loop(sid, msgs, {"session_id": sid})
    assert len(captured["messages"]) == 1 + 128 + 1, len(captured["messages"])
    assert "不该出现在上下文里" not in json_dumps(captured["messages"])
    print("[PASS] memory_not_injected", "记忆命中也不自动进上下文")

    # 前缀稳定性 + 全局合并时间线：人设段跨会话逐字节一致，历史里两个会话的标签都在
    sid2 = storage.get_or_create_session("c2c:U2", "c2c")
    storage.add_message(sid2, "user", "u2", "私聊历史", msg_id="pv1",
                        read_state=READ_READ, reply_state=REPLY_ANSWERED, sender_name="小红")
    captured.clear()
    await pm.decision._agent_loop(
        sid2, [dict(msgs[0], session_id=sid2, sender="u2", sender_name="小红", msg_id="cur2")],
        {"session_id": sid2})
    other = captured["messages"]
    assert other[0]["content"] == SYSTEM_TEMPLATE, "人设段不含任何每轮变量"
    assert other[-1]["content"].startswith("你收到了一条新消息")
    joined = json_dumps(other[1:-1])
    assert "|群聊#TEST|" in joined and "|私聊#U2|" in joined, "全局时间线应带两个会话的标签"
    assert "其它会话最近动态" not in joined, "摘要注入已去掉（改靠合并时间线）"
    print("[PASS] cache_prefix_stable", "人设段跨会话逐字节一致 + 全局合并历史")

    # 离线积压：300 条待处理，扫描上限 256 条进上下文，置已读却是全部 300 条
    for i in range(300):
        storage.add_message(sid, "user", "u2", f"积压{i}", msg_id=f"p{i}", sender_name="小红")
    assert len(pm.inbound.backlog_of(sid)) == 256, len(pm.inbound.backlog_of(sid))
    read = pm.inbound.read_backlog(sid)
    assert read == 300, read
    assert storage.count_backlog(sid) == 0, storage.count_backlog(sid)
    print("[PASS] backlog_limit", f"scan=256/256 read={read} waiting_left=0")

    # 在线窗口：最多留 16 条，更早的只读不回
    st = pm.inbound.state_of(sid)
    st.go_online("manual")
    for i in range(20):
        await pm.handle_message({
            "key": "group:TESTGROUP", "scene": "group", "sender": "u3",
            "sender_name": "小刚", "content": f"在线{i}", "msg_id": f"o{i}",
            "msg_seq": i, "event_id": None, "is_at": True, "passive_ok": True,
        })
    queued = [m["msg_id"] for m in pm.inbound.window(sid)]
    assert len(queued) == 16, queued
    assert storage.count_backlog(sid) == 16, storage.count_backlog(sid)
    assert queued[0] == "o4", queued
    await pm.inbound.cancel_window(sid)
    print("[PASS] online_limit", f"queued={len(queued)}/16 waiting=16")

    # 静态人设：模板里不留任何运行时占位符；整段是缓存前缀，所以只能全是常量
    assert "{" not in SYSTEM_TEMPLATE and "}" not in SYSTEM_TEMPLATE, "人设已无占位符"
    # 人设只写「是个真人」，不交代来历：名字/研发者/版本/赞助都不该再出现
    for gone in ("GGBot", "Gove", "鹿LwL", "v3", "【你的底子】"):
        assert gone not in SYSTEM_TEMPLATE, f"人设里不该再有来历设定: {gone}"
    assert "童心然" in SYSTEM_TEMPLATE
    assert "【工具提示】" not in SYSTEM_TEMPLATE and "【更早的对话摘要】" not in SYSTEM_TEMPLATE
    print("[PASS] system_template", f"chars={len(SYSTEM_TEMPLATE)} 全静态")

    storage.close()
    for p in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
        p.unlink(missing_ok=True)


def json_dumps(obj):
    import json
    try:
        return json.dumps(obj, ensure_ascii=False)
    except TypeError:
        return str(obj)


if __name__ == "__main__":
    asyncio.run(main())
    print("ALL PASS")
