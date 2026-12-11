"""启动默认在线回归：进程重启后第一条消息直接接话，不再先压一个离线周期。

- start_online 默认开启：会话状态机的第一条消息即上线（日志「启动上线」）；
- 显式配 False 时保持旧的离线积压语义（消息只入库，等定时窗口或 @ 唤醒）；
- 上线后 reason 不再是 initial，后续消息不会重复触发。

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
    p = {"online_duration_sec": 60, "offline_interval_sec": 600, **(presence or {})}
    cfg = SimpleNamespace(
        presence=p,
        reply={"debounce_sec": 600, "debounce_max_sec": 601, **over.get("reply", {})},
        backlog=over.get("backlog", {"max_scan_messages": 256, "online_max_messages": 16}),
        context=over.get("context", {"max_history_messages": 128, "token_budget": 128000,
                                     "archive_batch_messages": 0, "archive_enabled": False}),
        llm=over.get("llm", {}),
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


def run(presence):
    async def inner():
        storage, pm = make_pm(presence)
        sid = storage.get_or_create_session("group:STARTUPT", "group")
        cap = Cap()
        logger = logging.getLogger("ggbot.presence")
        saved = logger.level
        logger.setLevel(logging.DEBUG)
        logger.addHandler(cap)
        try:
            await pm.handle_message(inbound("a1"))
            st = pm.inbound.state_of(sid)
            await pm.handle_message(inbound("a2"))
            await pm.inbound.cancel_window(sid)
            return (st.state, st.reason, [m["msg_id"] for m in pm.inbound.window(sid)],
                    list(cap.lines), storage.count_backlog(sid))
        finally:
            logger.removeHandler(cap)
            logger.setLevel(saved)
            storage.close()
    return asyncio.run(inner())


def main():
    # 默认：上线接话，两条消息都进在线窗口等待聚合；reason 已被 go_online 改写，
    # 第二条不会重复触发启动上线
    state, reason, queued, lines, waiting = run({})
    assert (state, reason) == ("online", "startup"), (state, reason)
    assert any("启动上线" in t for t in lines), lines
    assert queued == ["a1", "a2"], queued

    # 关闭开关：保持离线积压，消息只入库等定时窗口或 @ 唤醒
    state2, reason2, queued2, lines2, waiting2 = run({"start_online": False})
    assert (state2, reason2) == ("offline", "initial"), (state2, reason2)
    assert not any("上线" in t for t in lines2), lines2
    assert not queued2 and waiting2 == 2, (queued2, waiting2)
    print("[PASS] start_online", "default=online/startup off=offline/initial")
    print("ALL PASS")


if __name__ == "__main__":
    main()
