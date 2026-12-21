"""启动在场回归：进程重启后按全局在线窗口接话，普通消息只入库等开窗。

- 普通群消息（不@、不喊名）只入库进积压，窗口保持离线，等定时上线或唤醒；
- @ / 私聊 / 喊名立即开窗（reason=wake-on-*），窗口内由消费者挑会话回一轮；
- 定时上线 reason=scheduled，窗口开没开只看 window_online，不再逐会话倒计时。

本文件同时是链路测试的公共桩件（Cap / StubLLM / StubExecutor / inbound / make_pm），
其余 presence 回归都从这里复用，避免每个测试各造一套假件。
"""
import asyncio
import atexit
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.outbox import Outbox
from ggbot.core.presence import PresenceManager
from ggbot.core.storage import Storage

_DB = Path(__file__).resolve().parent / "_startup_online_test.db"
atexit.register(lambda: [Path(p).unlink(missing_ok=True)
                         for p in (_DB, str(_DB) + "-wal", str(_DB) + "-shm")])


class Cap(logging.Handler):
    """收集日志行，断言措辞与等级用。"""

    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class StubLLM:
    @staticmethod
    def estimate_tokens(text):
        return len(text or "")

    def estimate_messages_tokens(self, messages):
        return sum(self.estimate_tokens(m.get("content") or "") for m in messages)


class FakeBot:
    """假 QQ 网关：只记下每次发出的 (正文, msg_id, seq)，永不真发。"""

    def __init__(self, fail: bool = False):
        self.sent = []
        self.fail = fail

    async def send_text(self, target, wire, scene, msg_id, seq, event_id=None,
                        display=None, **kwargs):
        if self.fail:
            raise RuntimeError("平台拒绝了这条")
        self.sent.append({"target": target, "wire": wire, "scene": scene, "msg_id": msg_id,
                          "seq": seq, "event_id": event_id, "display": display or wire})

    async def upload_and_send_media(self, target, scene, file_type, source, msg_id, seq):
        self.sent.append({"target": target, "scene": scene, "media": source,
                          "msg_id": msg_id, "seq": seq})
        return True, f"素材{source}"


class StubExecutor:
    """工具执行器的最小替身：出站三件套（outbox / outbound / rt）齐活，agent 循环由测试改写。

    真实链路里 TurnDecider 只用 executor.outbound 与 executor.schemas/execute；
    这里给真 Outbox + 真 Outbound + 假 bot，发送路径与线上一字不差。
    """

    def __init__(self, cfg, storage, bot=None):
        self.cfg = cfg
        self.storage = storage
        self.bot = bot or FakeBot()
        self.outbox = Outbox(cfg, storage)
        self.outbound = _Outbound(cfg, storage, self.bot, outbox=self.outbox)
        self.rt = SimpleNamespace(bot=self.bot, outbox=self.outbox, cfg=cfg, storage=storage)

    def schemas(self):
        return []

    async def send_text(self, ctx, content):
        return await self.outbound.send(ctx, content)

    async def execute(self, name, args, ctx):
        return {"ok": False, "error": f"桩件不执行 {name}"}


def _Outbound(cfg, storage, bot, outbox):  # noqa: N802 - 只在这里用一次
    from ggbot.core.outbound import Outbound as _O

    return _O(cfg, storage, bot, outbox)


def make_cfg(presence=None, **over):
    p = {"wake_interval_min": 60, "online_window_min": 1,
         "online_extend_per_turn_min": 1, "online_max_min": 60,
         "session_turn_gap_min_sec": 0, "session_turn_gap_max_sec": 0,
         "max_unread_per_turn": 30, **(presence or {})}
    cfg = SimpleNamespace(
        presence=p,
        reply={"debounce_sec": 600, "debounce_max_sec": 601, **over.get("reply", {})},
        backlog=over.get("backlog", {"max_scan_messages": 256, "online_max_messages": 16}),
        context=over.get("context", {"max_history_messages": 128, "token_budget": 128000,
                                     "archive_batch_messages": 0, "archive_enabled": False}),
        llm=over.get("llm", {}),
        life=over.get("life", {"enabled": False}),
        temp_dir=Path("temp"),
        tool_dir=Path("tool"),
    )
    return cfg


CREATED: list = []   # 每只 Storage 连接都是线程常驻的：用例收尾要显式关，Windows 才删得掉临时库


def fresh_db(path: Path) -> Storage:
    # 同一个路径被反复重建时，先把还开着的连接关掉，否则 unlink 会报占用
    for st in list(CREATED):
        if Path(st.db_path) == Path(path):
            st.close()
            CREATED.remove(st)
    for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        p.unlink(missing_ok=True)
    st = Storage(path)
    CREATED.append(st)
    return st


def close_all() -> None:
    """关掉本模块建过的全部 Storage（atexit 里也要叫一遍）。"""
    while CREATED:
        try:
            CREATED.pop().close()
        except Exception:  # noqa: BLE001 - 收尾阶段别为了一个库炸掉整轮
            pass


def make_pm(presence, *, db: Path | None = None, bot=None, memory=None, **over):
    """一套干净的 存储 + 假执行器 + PresenceManager（默认不真发、不跑 LLM）。"""
    storage = fresh_db(db or _DB)
    cfg = make_cfg(presence, **over)
    executor = StubExecutor(cfg, storage, bot=bot)
    return storage, PresenceManager(cfg, storage, StubLLM(), executor, bot=executor.bot,
                                    memory=memory)


def inbound(msg_id, is_at=False, content=None, key="group:STARTUPT"):
    return {"key": key, "scene": "group", "sender": "u9", "sender_name": "小星",
            "content": content if content is not None else f"消息{msg_id}", "msg_id": msg_id,
            "msg_seq": 1, "event_id": None, "is_at": is_at, "passive_ok": is_at}


def run(presence, *, at=False):
    async def inner():
        storage, pm = make_pm(presence)
        storage.get_or_create_session("group:STARTUPT", "group")
        cap = Cap()
        logger = logging.getLogger("ggbot.presence")
        saved = logger.level
        logger.setLevel(logging.DEBUG)
        logger.addHandler(cap)
        try:
            await pm.handle_message(inbound("a1", is_at=at))
            await pm.handle_message(inbound("a2", is_at=at))
            win = pm.inbound
            return (win.window_online, win._reason, list(cap.lines),
                    storage.count_backlog("group:STARTUPT"))
        finally:
            logger.removeHandler(cap)
            logger.setLevel(saved)
            storage.close()
    return asyncio.run(inner())


def main():
    # 普通群消息：只入库进积压，窗口保持离线，等定时上线或唤醒
    online, reason, lines, waiting = run({})
    assert online is False and reason == "initial", (online, reason)
    assert not any("上线" in t for t in lines), lines
    assert waiting == 2, waiting

    # @ 消息：立即开窗，reason=wake-on-at；两条都还在积压里等消费者挑会话
    online2, reason2, lines2, waiting2 = run({}, at=True)
    assert online2 is True and reason2 == "wake-on-at", (online2, reason2)
    assert any("被@唤醒" in t for t in lines2), lines2
    assert waiting2 == 2, waiting2
    print("[PASS] startup_online", "普通消息只入库；@ 立即开窗")
    print("ALL PASS")


if __name__ == "__main__":
    main()
