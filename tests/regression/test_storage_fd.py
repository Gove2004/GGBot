"""SQLite 连接泄漏回归：连接随操作关闭，fd/句柄不随调用数增长（本地临时）。

服务器崩过一次的原因：Storage._conn() 把每次 sqlite3.connect 的连接塞进
_open_conns 且从不 close——505 个连接就是约 1010 个 fd，顶满 soft nofile(1024)
之后面板 accept 报 Errno 24，asyncio 失败即重试把 2 核 CPU 吃满。
sqlite3 的连接当上下文管理器只提交、不关闭，所以关闭必须由 _conn() 自己兜住。
churn 覆盖一轮发言真正碰到的表：消息（未读/已读 + 待处理/已回）、reply_anchors、sends。
"""

import atexit
import ctypes
import gc
import os
import sqlite3
import sys
import time
import weakref
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import ggbot.core.storage as storage_mod
from ggbot.core.storage import REPLY_ANSWERED, Storage

WORK = Path(__file__).resolve().parent / "_fd_test"
DB = WORK / "fdtest.db"


class TrackedConn(sqlite3.Connection):
    """sqlite3.Connection 本体不支持弱引用，套一层子类才留得住探针。"""


class SqliteSpy:
    """只代理 storage 里用到的两个名字，并把每个连出来的连接记成弱引用。"""

    Row = sqlite3.Row

    def __init__(self):
        self.refs: list = []

    def connect(self, *args, **kwargs):
        conn = sqlite3.connect(*args, factory=TrackedConn, **kwargs)
        self.refs.append(weakref.ref(conn))
        return conn

    def alive(self) -> int:
        gc.collect()
        return sum(1 for ref in self.refs if ref() is not None)


def held() -> int | None:
    """当前进程还占着多少指向本库的 fd（Linux/macOS），Windows 退化成句柄总数。

    两种口径都只要求"不随调用数增长"：泄漏的连接不管在哪个口径上都是只涨不落。
    """
    fd_dir = Path("/proc/self/fd")
    if fd_dir.is_dir():
        n = 0
        for entry in fd_dir.iterdir():
            try:
                target = os.readlink(entry)
            except OSError:
                continue
            if Path(target).name.startswith(DB.name):
                n += 1
        return n
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.GetProcessHandleCount.restype = ctypes.c_int
        kernel32.GetProcessHandleCount.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        count = ctypes.c_ulong()
        if kernel32.GetProcessHandleCount(kernel32.GetCurrentProcess(), ctypes.byref(count)):
            return int(count.value)
    return None


def churn(storage: Storage, sid: str, rounds: int, sender: str) -> None:
    for i in range(rounds):
        mid = storage.add_message(sid, "user", f"{sender}{i}", f"消息 {i}", msg_id=f"{sender}-{i}")
        storage.get_recent_messages(sid, limit=20)
        storage.message_exists(f"{sender}-{i}")
        storage.count_backlog(sid)
        storage.finish_backlog([f"{sender}-{i}"], REPLY_ANSWERED)
        # 出站这本账每轮都要碰：锚点续号 + 回执流水
        storage.save_reply_anchor(sid, f"{sender}-{i}", event_id=None, scene="group",
                                  next_seq=2, expires_at=time.strftime(
                                      "%Y-%m-%d %H:%M:%S", time.localtime(time.time() + 300)))
        storage.get_reply_anchor(sid, f"{sender}-{i}")
        storage.add_send(sid, msg_id=f"{sender}-{i}", msg_seq=1, via="passive",
                         kind="正文", ok=True)
        storage.recent_sends(sid, 5)
        storage.set_archive_cursor(sid, mid)
        storage.get_archive_cursor(sid)
        storage.get_session(sid)
        storage.add_memory(sid, f"事实 {sender} {i}", type_="fact", importance=3)
        storage.list_memories(session_id=sid, limit=5)
        storage.stats()
        assert mid > 0


def main():
    WORK.mkdir(parents=True, exist_ok=True)
    for p in (DB, Path(str(DB) + "-wal"), Path(str(DB) + "-shm")):
        p.unlink(missing_ok=True)
    atexit.register(_purge)

    spy = SqliteSpy()
    real = storage_mod.sqlite3
    storage_mod.sqlite3 = spy
    try:
        storage = Storage(DB)
        sid = storage.get_or_create_session("group:FDTEST", "group")

        # 1) 建库后跑 50 轮：连接不该被任何地方长期持有
        churn(storage, sid, 50, "u1")
        assert spy.refs, "探针没记录到连接"
        assert spy.alive() == 0, f"50 轮操作后仍有 {spy.alive()} 个连接活着"
        base = held()

        # 2) 再跑 400 轮：fd/句柄不涨（泄漏的判据就是它随调用数线性增长）
        churn(storage, sid, 400, "u2")
        assert spy.alive() == 0, f"400 轮后仍有 {spy.alive()} 个连接活着"
        if base is not None:
            now = held()
            assert now is not None and now - base <= 8, f"{base} → {now}，fd/句柄随调用增长"
            unit = "个库 fd" if Path("/proc/self/fd").is_dir() else "个进程句柄"
        else:
            unit = "Windows 句柄不可用"

        # 3) with 块里抛异常：未提交的写入随关闭丢弃（原来的 rollback 语义还在）
        try:
            with storage._conn() as c:
                c.execute(
                    "INSERT INTO messages(session_id, role, sender, content, ts) VALUES(?,?,?,?,?)",
                    (sid, "user", "ghost", "没提交的那条", "2026-01-01"),
                )
                raise RuntimeError("中途炸掉")
        except RuntimeError:
            pass
        assert not any(m["sender"] == "ghost" for m in storage.get_recent_messages(sid, limit=100))

        # 4) 数据照常读写：450 轮写入都在库里，读回的是干净的行
        rows = storage.get_recent_messages(sid, limit=50)
        assert len(rows) == 50 and rows[0]["content"].startswith("消息 "), len(rows)

        # 5) close() 把 WAL 归并回主库：-wal 不残留内容，之后仍可正常开连接读写
        storage.close()
        wal = Path(str(DB) + "-wal")
        assert not wal.exists() or wal.stat().st_size == 0, wal.stat().st_size
        assert storage.count_backlog(sid) == 0
        spy.refs.clear()

        print(f"[PASS] 连接随操作关闭 · 450 轮零长驻 · {base}→{held()} {unit}")
    finally:
        storage_mod.sqlite3 = real


def _purge():
    gc.collect()  # 仍被帧引用的连接会锁住 -wal，先回收再删
    for attempt in range(10):
        try:
            for p in (DB, Path(str(DB) + "-wal"), Path(str(DB) + "-shm")):
                p.unlink(missing_ok=True)
            WORK.rmdir()
            return
        except OSError:
            time.sleep(0.2)


if __name__ == "__main__":
    main()
    print("ALL PASS")
