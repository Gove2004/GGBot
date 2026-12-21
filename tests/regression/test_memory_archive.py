"""历史窗口满后「消化 + 缩窗」回归（本地临时，按会话独立）。

历史按会话独立：每个会话的历史窗口只装该会话归档游标（sessions.archived_upto）之后的最近
max_history_messages 条。装满的那一轮，在后台把**该会话窗口最旧的 archive_overflow_messages 条**
按 archive_batch_messages 分批提炼写进长期记忆；游标推进后窗口随之减半，剩下的尾巴逐字节不动
（缓存前缀只在消化那次失效），等新消息再攒满才消化下一轮。默认 1024 / 512 / 64 = 满窗后 8 批 × 64 条。
长期记忆也按会话隔离：各会话提炼的事实带上来源会话、只在该会话里检索得到，别的群互不可见。
"""

import asyncio
import atexit
import gc
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import ggbot.core.presence.decision as decision_mod
from ggbot.core.outbox import Outbox
from ggbot.core.presence import PresenceManager
from ggbot.core.storage import READ_READ, REPLY_ANSWERED, REPLY_NONE, Storage

_STORES: list = []   # 连接每线程常驻：收尾必须显式关，Windows 才删得掉临时库


_TMP = Path(tempfile.mkdtemp(prefix="ggbot_archive_"))
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)


def _purge():
    while _STORES:
        try:
            _STORES.pop().close()
        except Exception:  # noqa: BLE001
            pass
    gc.collect()


atexit.register(_purge)


class StubLLM:
    def __init__(self):
        self.calls = []

    def extract_memories(self, text, max_items=6, session=None):
        self.calls.append(text)
        return [
            {"content": "小明喜欢喝美式，不加糖", "kind": "profile", "subject": "小明"},
            {"content": "这一轮商量了爬山集合时间", "kind": "event", "subject": ""},
        ]

    @staticmethod
    def estimate_tokens(text):
        return len(text or "")

    def estimate_messages_tokens(self, messages):
        return sum(self.estimate_tokens(m.get("content") or "") for m in messages)


class StubExecutor:
    """归档测试只走到上下文组装那一步：真 Outbox 供装配，正文一条都不发。"""

    def __init__(self, outbox):
        self.outbox = outbox

    def schemas(self):
        return []


class StubMemory:
    def __init__(self):
        self.batches = []  # [(facts, session_id)]
        self.fail = False

    def search(self, query, k=3, min_score=None, session_id=None):
        return []

    def commit(self, facts, session_id=None):
        if self.fail:
            raise RuntimeError("embedding 服务不可用")
        self.batches.append((facts, session_id))
        return {"queued": len(facts)}

    @property
    def facts(self):
        return [f for batch, _ in self.batches for f in batch]


captured: dict = {}


async def fake_agent_loop(_llm, _executor, messages, ctx, max_rounds=6, base_len=None):
    captured["messages"] = messages
    captured["base_len"] = base_len
    return ""


decision_mod.agent_loop = fake_agent_loop


def make_pm(storage, ctx_cfg, mem=None, llm=None):
    cfg = SimpleNamespace(presence={}, reply={}, backlog={}, context=ctx_cfg, llm={})
    # 归档用的是 HistoryArchiver 自己那份 llm，所以 llm 必须从装配时传进来（事后改 pm.llm 改不到它）
    llm = llm or StubLLM()
    pm = PresenceManager(cfg, storage, llm, StubExecutor(Outbox(cfg, storage)),
                         bot=None, memory=mem)
    pm.perms.set_level("u1", 5, name="小明")
    return pm


def history_of(n=None):
    """本轮请求里的历史段（跳过开头的人设，去掉尾部的本轮消息）。"""
    msgs = captured["messages"]
    return msgs[1:1 + n] if n is not None else msgs[1:-1]


def current_msg(sid):
    return {
        "session_id": sid, "content": "在吗", "msg_id": "cur1",
        "sender": "u1", "sender_name": "小明", "is_at": True, "passive_ok": True,
    }


async def run_round(pm, sid):
    captured.clear()
    msg = current_msg(sid)
    await pm.decision._agent_loop(sid, [msg], {"session_id": sid})
    return history_of(captured["base_len"] - 1)


async def settle(pm, sid):
    task = pm.archiver._tasks.get(sid)
    if task is not None:
        await task


def seed(storage, sid, n, start=0):
    """n 条历史（一问一答成对），返回消息 id 列表。"""
    ids = []
    for i in range(start, start + n // 2):
        ids.append(storage.add_message(sid, "user", "u1", f"第{i}问",
                                       read_state=READ_READ, reply_state=REPLY_ANSWERED,
                                       sender_name="小明"))
        ids.append(storage.add_message(sid, "assistant", "bot", f"第{i}答",
                                       read_state=READ_READ, reply_state=REPLY_NONE))
    return ids


CTX = {"max_history_messages": 128, "archive_batch_messages": 16,
       "archive_overflow_messages": 64, "archive_enabled": True}


async def main():
    db = _TMP / "archive_test.db"
    storage = Storage(db)
    _STORES.append(storage)
    _fresh_dbs = [db]
    _fresh_stores = _STORES   # 兼容原来的引用名：fresh() 建出来的库也一起收尾

    def fresh():
        """每段换一只空库，各会话游标才从 0 起。"""
        p = db.with_name(f"archive_test_{len(_fresh_dbs)}.db")
        _fresh_dbs.append(p)
        st = Storage(p)
        _fresh_stores.append(st)
        return st

    # ---------- 默认口径：满 1024 消化 512，分 8 批 ----------
    default = make_pm(storage, {})
    assert default.context.history_limit == 1024, default.context.history_limit
    assert default.archiver.batch == 64, default.archiver.batch
    assert default.archiver.overflow == 512, default.archiver.overflow
    assert default.context.budget_tokens == 128000, default.context.budget_tokens
    assert default.archiver.overflow // default.archiver.batch == 8, "满窗一次事件 8 批写入记忆"
    print("[PASS] defaults", "history=1024 overflow=512 batch=64 一次事件 8 批")

    # ---------- 消化量钳位：永远给窗口留下一批，不会一次清光 ----------
    pm_clamp = make_pm(storage, {"max_history_messages": 128, "archive_batch_messages": 16,
                                 "archive_overflow_messages": 512})
    assert pm_clamp.archiver.overflow == 112, pm_clamp.archiver.overflow
    pm_off = make_pm(storage, {"max_history_messages": 128, "archive_batch_messages": 200,
                               "archive_overflow_messages": 512})
    assert pm_off.archiver.batch == 200 and pm_off.archiver.overflow == 0
    assert not pm_off.archiver.enabled, "一批就装满窗口：没有可消化的余量，视为不归档"
    print("[PASS] clamp", "128 窗口 + 16 批量 → 消化 112 条上限；128 窗口 + 200 批量 → 不归档")

    # ---------- 锯齿：满窗 128 → 消化最旧 64 → 窗口 64 → 再攒满 → 再消化 ----------
    storage = fresh()
    sid = storage.get_or_create_session("group:SAWTOOTH", "group")
    ids = seed(storage, sid, 128)
    mem = StubMemory()
    llm = StubLLM()
    pm = make_pm(storage, dict(CTX), mem, llm)

    h1 = await run_round(pm, sid)
    assert len(h1) == 128, len(h1)
    assert sid in pm.archiver._tasks, "满窗那轮应调度该会话的后台归档"
    await settle(pm, sid)
    assert len(llm.calls) == 4, f"64 条按 16 一批 = 4 次提炼，实际 {len(llm.calls)}"
    assert storage.get_archive_cursor(sid) == ids[63], storage.get_archive_cursor(sid)
    assert len(mem.facts) == 8 and sorted({f["kind"] for f in mem.facts}) == ["event", "profile"]
    assert mem.batches[0][1] == sid and mem.facts[0]["subject"] == "小明", \
        "会话批次应把来源会话写进记忆"
    assert "小明" in llm.calls[0]

    # 下一轮：窗口真的缩到 64，且留下的正是原先最新的一半（尾巴逐字节不动 → 缓存前缀稳定）
    h2 = await run_round(pm, sid)
    assert len(h2) == 64, len(h2)
    assert h2[1:] == h1[-63:] and h2[0]["content"].split("|", 1)[1:] == h1[-64]["content"].split("|", 1)[1:], \
        "缩窗后保留的必须是消化前最新的那一半"
    assert sid not in pm.archiver._tasks, "窗口没满不应再调度"
    assert storage.get_archive_cursor(sid) == ids[63], "没满不动游标"

    # 再攒 64 条 → 又满 → 又消化 64 → 窗口回到 64
    ids += seed(storage, sid, 64, start=64)
    h3 = await run_round(pm, sid)
    assert len(h3) == 128, len(h3)
    await settle(pm, sid)
    assert storage.get_archive_cursor(sid) == ids[127], storage.get_archive_cursor(sid)
    h4 = await run_round(pm, sid)
    assert len(h4) == 64 and h4[1:] == h3[-63:] \
        and h4[0]["content"].split("|", 1)[1:] == h3[-64]["content"].split("|", 1)[1:], "第二轮锯齿同样只换最旧的一半"
    print("[PASS] sawtooth", "满窗128→消化最旧64(4批)→窗口64→攒满→再消化，尾巴不变")

    # ---------- 某一批写失败：游标停在原地，下一轮从同一批重试 ----------
    storage.set_archive_cursor(sid, ids[127])
    seed(storage, sid, 64, start=128)          # 重新攒满 128
    mem.fail = True
    llm.calls.clear()
    hf = await run_round(pm, sid)
    assert len(hf) == 128, len(hf)
    await settle(pm, sid)
    assert len(llm.calls) == 1, "失败后不再往下批"
    assert storage.get_archive_cursor(sid) == ids[127], "写入失败不应推进游标"
    mem.fail = False
    llm.calls.clear()
    await run_round(pm, sid)
    await settle(pm, sid)
    assert len(llm.calls) == 4, len(llm.calls)
    assert storage.get_archive_cursor(sid) == ids[191], storage.get_archive_cursor(sid)
    print("[PASS] archive_retry", "失败停在首批不推进游标，下一轮同一批重试补完")
    storage.close()

    # ---------- 各会话独立：A 群归档不动 B 群游标，来源会话各写各的 ----------
    storage = fresh()
    sid_a = storage.get_or_create_session("group:INDA", "group")
    sid_b = storage.get_or_create_session("group:INDB", "group")
    ids_a = seed(storage, sid_a, 64)
    ids_b = seed(storage, sid_b, 32)
    mem_ind, llm_ind = StubMemory(), StubLLM()
    pm_ind = make_pm(storage, dict(CTX), mem_ind, llm_ind)
    await pm_ind.archiver._to_memory_session(
        sid_a, storage.get_archive_batch(sid_a, 0, ids_a[-1] + 1, 100))
    assert storage.get_archive_cursor(sid_a) == ids_a[-1]
    assert storage.get_archive_cursor(sid_b) == 0, "归档 A 不该动 B 的游标"
    assert mem_ind.batches[0][1] == sid_a
    await pm_ind.archiver._to_memory_session(
        sid_b, storage.get_archive_batch(sid_b, 0, ids_b[-1] + 1, 100))
    assert storage.get_archive_cursor(sid_b) == ids_b[-1]
    assert all(f.get("source_session") in (sid_a, sid_b) for f in mem_ind.facts)
    assert len(llm_ind.calls) == 2, "两个会话各提炼一次"
    print("[PASS] session_independent", "各会话游标独立推进，来源会话各写各的，记忆同一本台账")

    # 面板「并入记忆」遍历各会话：游标归零后一次把两个会话都消化完
    storage.set_archive_cursor(sid_a, 0)
    storage.set_archive_cursor(sid_b, 0)
    mem_all, llm_all = StubMemory(), StubLLM()
    pm_all = make_pm(storage, dict(CTX), mem_all, llm_all)
    out = await pm_all.archiver.archive_all_global()
    assert out["ok"] and out["messages"] == 96, out
    assert out["batches"] == 6, f"A 64/16=4 批 + B 32/16=2 批 = 6 批，实际 {out['batches']}"
    assert storage.get_archive_cursor(sid_a) == ids_a[-1]
    assert storage.get_archive_cursor(sid_b) == ids_b[-1]
    assert pm_all.archiver.ALL_KEY not in pm_all.archiver._tasks, "同步归档跑完不留占位"
    print("[PASS] archive_all_sessions", "并入记忆遍历各会话：96 条 6 批，两个游标都推到最新")
    storage.close()

    # ---------- 游标远远落后：先把没进过窗口的最旧历史补进记忆，不跳过 ----------
    storage = fresh()
    sid_lag = storage.get_or_create_session("group:LAG", "group")
    ids_lag = seed(storage, sid_lag, 700)
    mem_lag = StubMemory()
    llm_lag = StubLLM()
    pm_lag = make_pm(storage, dict(CTX), mem_lag, llm_lag)
    hl = await run_round(pm_lag, sid_lag)
    assert len(hl) == 128, len(hl)
    await settle(pm_lag, sid_lag)
    assert len(llm_lag.calls) == 4 and storage.get_archive_cursor(sid_lag) == ids_lag[63]
    # 游标还在窗口之前，所以窗口仍满、下一轮接着从最旧消化，直到追上锯齿
    hl2 = await run_round(pm_lag, sid_lag)
    assert len(hl2) == 128, "游标未进入窗口前不缩窗"
    await settle(pm_lag, sid_lag)
    assert storage.get_archive_cursor(sid_lag) == ids_lag[127], storage.get_archive_cursor(sid_lag)
    print("[PASS] cursor_catchup", "700 条旧库：从最旧一批批补进记忆，追上后才开始缩窗")
    storage.close()

    # ---------- 代码默认（1024 / 512 / 64）：满窗一次正好 8 批 ----------
    storage = fresh()
    sid8 = storage.get_or_create_session("group:BATCH8", "group")
    ids8 = seed(storage, sid8, 1024)
    mem8, llm8 = StubMemory(), StubLLM()
    pm8 = make_pm(storage, {}, mem8, llm8)  # 不传配置，吃代码默认
    h8 = await run_round(pm8, sid8)
    assert len(h8) == 1024, len(h8)
    await settle(pm8, sid8)
    assert len(llm8.calls) == 8, len(llm8.calls)
    assert storage.get_archive_cursor(sid8) == ids8[511], storage.get_archive_cursor(sid8)
    h8b = await run_round(pm8, sid8)
    assert len(h8b) == 512 and h8b[1:] == h8[-511:] \
        and h8b[0]["content"].split("|", 1)[1:] == h8[-512]["content"].split("|", 1)[1:], "1024/1024 → 512/1024"
    print("[PASS] default_8_batches", "1024 满窗消化最旧 512 = 8 批 × 64，窗口回到 512/1024")
    storage.close()

    # ---------- 关掉归档：窗口满也不消化，窗口就一直顶格 128 ----------
    storage = fresh()
    sid_off = storage.get_or_create_session("group:DISABLED", "group")
    seed(storage, sid_off, 128)
    mem_off, llm_off = StubMemory(), StubLLM()
    ctx_off = dict(CTX)
    ctx_off["archive_enabled"] = False
    pm_disabled = make_pm(storage, ctx_off, mem_off, llm_off)
    hd = await run_round(pm_disabled, sid_off)
    assert len(hd) == 128 and sid_off not in pm_disabled.archiver._tasks
    assert not llm_off.calls and storage.get_archive_cursor(sid_off) == 0
    print("[PASS] archive_disabled", "开关关闭：不消化也不缩窗，历史照旧顶格")

    # ---------- 清空上下文把游标一起归零 ----------
    storage.clear_session_context(sid_off)
    assert storage.get_archive_cursor(sid_off) == 0
    he = await run_round(pm_disabled, sid_off)
    assert he == [], "清空后窗口空着重新开始"
    print("[PASS] clear_resets_cursor", "清上下文连同游标一起回到 0")

    # ---------- 批间限速：提炼按 archive_interval_sec 歇，不连发轰炸辅助模型 ----------
    storage = fresh()
    sid_pace = storage.get_or_create_session("group:PACE", "group")
    seed(storage, sid_pace, 128)
    ctx_pace = dict(CTX)
    ctx_pace["archive_interval_sec"] = 7
    pm_pace = make_pm(storage, ctx_pace, StubMemory(), StubLLM())
    assert pm_pace.archiver.pace_sec == 7
    paced: list = []

    async def _spy_pace():
        paced.append(pm_pace.archiver.pace_sec)

    pm_pace.archiver._pace = _spy_pace   # 只数次数，不真睡 7 秒
    await run_round(pm_pace, sid_pace)
    await settle(pm_pace, sid_pace)
    assert len(paced) == 4 and set(paced) == {7}, f"消化 64 条 = 4 批，每批歇一次，实际 {paced}"
    pm_fast = make_pm(storage, dict(CTX), StubMemory(), StubLLM())
    assert pm_fast.archiver.pace_sec == 0, "代码兜底 0 = 不限速（测试/手工 cfg）"
    print("[PASS] archive_pace", "批间按 archive_interval_sec 限速，0 不限速")

    storage.close()
    for st in _fresh_stores:   # 连接是每线程常驻的：不关就删不掉临时库（Windows 会报占用）
        st.close()
    # 临时库由 atexit 的 _purge 统一删：此时 asyncio 的线程池与后台任务都已收干净


if __name__ == "__main__":
    asyncio.run(main())
    print("ALL PASS")