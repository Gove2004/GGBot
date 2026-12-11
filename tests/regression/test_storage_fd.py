"""SQLite 连接回归：连接每线程一条常驻，数量只随线程数增长、不随操作数增长（本地临时）。

历史事故：`Storage._conn()` 把每次 sqlite3.connect 的连接塞进 `_open_conns` 且从不 close——
505 个连接就是约 1010 个 fd，顶满 soft nofile(1024) 之后面板 accept 报 Errno 24，
asyncio 失败即重试把 2 核 CPU 吃满。所以这条用例盯的是「连接数不随操作数线性增长」；
现在的实现是每线程一条常驻连接（开连接 + PRAGMA 一次 4.4ms，短连接比读写本身还贵），
归一化由 close() 负责，它必须把所有线程的连接都关掉、WAL 归并干净。
churn 覆盖一轮发言真正碰到的表：消息（未读/已读 + 待处理/已回）、reply_anchors、sends。
"""

import atexit
import ctypes
import gc
import os
import sqlite3
import sys
import threading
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
        """还开着的连接数：已 close 的对象可能还没被回收，按能否执行来判才准。"""
        gc.collect()
        n = 0
        for ref in self.refs:
            conn = ref()
            if conn is None:
                continue
            try:
                conn.execute("SELECT 1")
                n += 1
            except sqlite3.ProgrammingError:
                pass      # 已关：closed database
            except sqlite3.Error:
                n += 1    # 开着的（哪怕这一下报锁，句柄还在）
        return n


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

        # 1) 建库后跑 50 轮：常驻连接只有当前线程那一条，不随操作累积
        churn(storage, sid, 50, "u1")
        assert spy.refs, "探针没记录到连接"
        assert spy.alive() == 1, f"50 轮操作后应只有 1 条常驻连接，实际 {spy.alive()} 条"

        # 2) 换线程：每个线程各自一条，总数随线程数封顶（先跑到线程数上限，再取句柄基线）
        workers = [threading.Thread(target=churn, args=(storage, sid, 20, f"t{i}"))
                   for i in range(3)]
        for t in workers:
            t.start()
        for t in workers:
            t.join()
        assert spy.alive() == 4, f"主线程 + 3 个工作线程应各留 1 条，实际 {spy.alive()}"
        base = held()

        # 3) 再跑 400 轮：连接数不涨（泄漏的判据就是它随调用数线性增长）
        churn(storage, sid, 400, "u2")
        assert spy.alive() == 4, f"450 轮后仍有 {spy.alive()} 条连接（应恒为 4 = 线程数）"

        if base is not None:
            now = held()
            assert now is not None and now - base <= 2, f"{base} → {now}，fd/句柄随调用增长"
            unit = "个库 fd" if Path("/proc/self/fd").is_dir() else "个进程句柄"
        else:
            unit = "Windows 句柄不可用"

        # 4) with 块里抛异常：未提交的写入随回滚丢弃（原来的 rollback 语义还在）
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

        # 5) 数据照常读写：450 轮写入都在库里，读回的是干净的行
        rows = storage.get_recent_messages(sid, limit=50)
        assert len(rows) == 50 and rows[0]["content"].startswith("消息 "), len(rows)

        # 6) close() 关掉所有线程的连接、把 WAL 归并回主库：之后仍可正常读写
        storage.close()
        gc.collect()  # 连接对象被 _conns 放开后才会真正析构、关掉句柄
        assert spy.alive() == 0, f"close() 之后仍有 {spy.alive()} 条连接活着"
        wal = Path(str(DB) + "-wal")
        assert not wal.exists() or wal.stat().st_size == 0, wal.stat().st_size
        assert storage.count_backlog(sid) == 0
        spy.refs.clear()

        print(f"[PASS] 每线程一条常驻连接 · 450 轮不增长 · 3 线程 4 条 · close() 归零 · {base}→{held()} {unit}")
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
