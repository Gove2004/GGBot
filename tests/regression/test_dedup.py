"""入站去重回归：msg_id 索引在位、重启后重推不再回第二遍、内存去重与「收到」行口径不变。"""

import asyncio
import atexit
import logging
import shutil
import sqlite3
import sys
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.storage import Storage
from ggbot.qq.bot import QQBot, _RichGroupMessage

ROOT = Path(__file__).resolve().parent / "_dedup_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)

GROUP = "8825F8A7" * 4
SID = f"group:{GROUP}"
LABEL = "群聊8825F8"
SENDER = "54019C24" + "x" * 24


class ProbePresence:
    def __init__(self):
        self.inbound = []

    async def handle_message(self, msg):
        self.inbound.append(msg)


def probe_bot(storage) -> QQBot:
    """绕过登录与网关，只填 _route/_normalize 用到的属性（与 test_log_format 同一套）。"""
    b = object.__new__(QQBot)
    b.vision = None
    b.presence = ProbePresence()
    b.cfg = SimpleNamespace(qq={}, storage_cfg={}, temp_dir=ROOT / "temp")
    b.storage = storage
    b._seen = OrderedDict()  # 现在是 FIFO 队列，超上限按插入顺序淘汰
    b._max_seen = 100
    return b


def raw(msg_id: str) -> dict:
    return {"id": msg_id, "content": "再说一遍", "group_openid": GROUP,
            "author": {"member_openid": SENDER, "username": "小明"},
            "timestamp": "2026-10-30T10:00:00+08:00"}


def route(bot: QQBot, msg_id: str) -> None:
    asyncio.run(QQBot._route(bot, _RichGroupMessage(None, "e1", raw(msg_id)), LABEL,
                             is_at=True, passive_ok=False))


def collect(fn):
    """跑 fn，收 ggbot.bot 的日志行（DEBUG 也收，测试进程没有 logging_setup）。"""
    rows: list[tuple[str, str]] = []

    class Cap(logging.Handler):
        def emit(self, record):
            rows.append((record.levelname, record.getMessage()))

    log = logging.getLogger("ggbot.bot")
    old_level, old_prop = log.level, log.propagate
    log.setLevel(logging.DEBUG)
    handler = Cap()
    log.addHandler(handler)
    try:
        fn()
    finally:
        log.removeHandler(handler)
        log.setLevel(old_level)
        log.propagate = old_prop
    return rows


def index_names(db_path: Path) -> list[str]:
    conn = sqlite3.connect(db_path)
    try:
        return [r[1] for r in conn.execute("PRAGMA index_list(messages)").fetchall()]
    finally:
        conn.close()


def test_index():
    db = ROOT / "idx.db"
    st = Storage(db)
    assert "idx_messages_msg_id" in index_names(db), index_names(db)
    # 老库（没有这个索引）重开一次就补上：SCHEMA 每次启动都 executescript
    conn = sqlite3.connect(db)
    conn.execute("DROP INDEX idx_messages_msg_id")
    conn.commit()
    conn.close()
    assert "idx_messages_msg_id" not in index_names(db)
    st.close()
    Storage(db)
    assert "idx_messages_msg_id" in index_names(db), index_names(db)
    print("[PASS] dedup_index")


def test_replay_after_restart():
    """模拟重启：_seen 空，但那条消息已在库里 → 不再入库、不再交回 presence、不打「收到」。"""
    st = Storage(ROOT / "restart.db")
    st.add_message(SID, "user", SENDER, "再说一遍", msg_id="m1", is_at=True)

    def run():
        route(probe_bot(st), "m1")

    rows = collect(run)
    assert [t for _, t in rows if t.startswith("收到 [")] == [], rows
    assert any("库中已有" in t for _, t in rows), rows
    assert all(lvl == "DEBUG" for lvl, _ in rows), rows  # 去重只留 DEBUG，不吵 INFO
    c = sqlite3.connect(ROOT / "restart.db")
    n = c.execute("SELECT COUNT(*) FROM messages WHERE msg_id='m1'").fetchone()[0]
    c.close()
    assert n == 1, n  # 去重发生在入库之前
    st.close()
    print("[PASS] dedup_replay")


def test_new_and_in_process():
    """新消息照常放行；同进程里再推一次走内存快路，措辞不带「库中已有」。"""
    st = Storage(ROOT / "fresh.db")

    def first():
        route(probe_bot(st), "m2")

    rows = collect(first)
    assert [t for _, t in rows if t.startswith("收到 [")] == ["收到 [小明/54019C24] @=1: 再说一遍"], rows
    assert not [t for _, t in rows if "重复" in t], rows

    def again():
        bot = probe_bot(st)
        bot._seen = OrderedDict([("m2", None)])  # 内存里已见过，不该再碰库
        route(bot, "m2")

    rows2 = collect(again)
    assert any("重复/空消息忽略 id=m2" in t for _, t in rows2), rows2
    assert not any("库中已有" in t for _, t in rows2), rows2
    assert not [t for _, t in rows2 if t.startswith("收到 [")], rows2
    st.close()
    print("[PASS] dedup_memory")


def test_without_storage():
    """没接 storage（CLI/测试里的裸 bot）时行为照旧：只靠内存去重，不因查库报错。"""
    def run():
        route(probe_bot(None), "m3")

    rows = collect(run)
    assert [t for _, t in rows if t.startswith("收到 [")], rows
    assert not [t for _, t in rows if "重复" in t], rows
    print("[PASS] dedup_no_storage")


def test_seen_bounded():
    """内存去重表有上限：超了从头淘汰，不能无限涨（长跑进程的隐性泄漏）。"""
    st = Storage(ROOT / "bounded.db")
    bot = probe_bot(st)
    bot._max_seen = 3
    for i in range(5):
        route(bot, f"b{i}")
    assert list(bot._seen) == ["b2", "b3", "b4"], bot._seen
    st.close()
    print("[PASS] dedup_bounded")


def main():
    test_index()
    test_replay_after_restart()
    test_new_and_in_process()
    test_seen_bounded()
    test_without_storage()
    print("OK: 入站去重")


if __name__ == "__main__":
    main()
