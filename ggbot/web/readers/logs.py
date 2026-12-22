"""日志页读数：按 (inode, 偏移) 增量缓存解析最近日志并按条件筛选。"""

from __future__ import annotations

import asyncio
import re
import threading
from collections import deque
from pathlib import Path

from ggbot.util.logging_setup import LEVEL_ORDER, TAIL_MAX_WINDOW_BYTES
from ggbot.util.session import SYSTEM_LABEL

from .query import _Q

# 四列日志：时间 | 等级 | 会话 | 内容（等级/会话按宽度右填充空格）。
# 只认这一份格式：日志是追加写的，但对不上的行（堆栈续行）本来就走原样保留的兜底，
# 旧的三列/五列格式不需要再对冲——那几版只活了几小时就被换掉，线上日志里没有它们。
LOG_LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) \| (\w+)\s*\| "
    r"((?:群聊|私聊|系统)#?[0-9A-Za-z]{4,8})\s*\| (.*)$"
)

LOG_LINES_DEFAULT = 400
LOG_LINES_MAX = 2000

# 面板的日志缓存按文件偏移增量续读：首次只摸最近 2MB，之后只读新追加的字节。
# 轮转（inode 变）、截断或同尺寸改写都会让缓存失效，不会把上一份文件的内容串进来。
LOG_CACHE_MAX_ROWS = 50000
_LOG_CACHE: dict[str, dict] = {}
_LOG_CACHE_LOCK = threading.Lock()


def _log_line_level(line: str) -> int:
    """和 logging_setup.tail_log 同一口径：只认第二列的等级，认不出返回 0。"""
    parts = line.split(" | ", 2)
    return LEVEL_ORDER.get(parts[1].strip().upper(), 0) if len(parts) > 1 else 0


def _parse_log_rows(data: bytes, base: int, last_level: int) -> tuple[list[dict], int]:
    """把一段以换行结尾的字节解析成行；返回 (行, 最后一条有效等级)。

    base 是这段数据在文件里的绝对偏移，行的 end 也按绝对偏移记，后面才能按窗口裁头。
    没有等级列的堆栈续行继承上一条的等级，和 tail_log 的筛选口径保持一致。
    """
    rows: list[dict] = []
    pos = base
    for raw_bytes in data.split(b"\n")[:-1]:
        pos += len(raw_bytes) + 1
        raw = raw_bytes.decode("utf-8", "replace")
        if raw.endswith("\r"):
            raw = raw[:-1]
        level = _log_line_level(raw)
        effective = level or last_level
        last_level = effective
        m = LOG_LINE_RE.match(raw)
        if m:
            ts, lv, sess, content = m.groups()
        else:
            # 认不出的行 = 异常堆栈续行；原样归到「系统」，别丢整行
            ts, lv, sess, content = "", "-", SYSTEM_LABEL, raw
        rows.append({"ts": ts, "level": lv, "session": sess, "content": content,
                     "rank": effective, "end": pos})
    return rows, last_level


def _new_log_cache(path: Path, st, ident: tuple[int, int]) -> dict:
    """首次读最近 2MB，之后只从 offset 往后读；起点落在行中间时丢掉半截。"""
    size = int(st.st_size)
    start = max(0, size - TAIL_MAX_WINDOW_BYTES)
    try:
        with open(path, "rb") as f:
            f.seek(start)
            data = f.read()
    except OSError:
        return {"ident": ident, "offset": start, "mtime_ns": st.st_mtime_ns,
                "last_level": 0, "rows": deque()}

    base = start
    if start > 0:
        nl = data.find(b"\n")
        if nl < 0:  # 尾部连一个完整行都还没有：下次从原起点重读
            return {"ident": ident, "offset": start, "mtime_ns": st.st_mtime_ns,
                    "last_level": 0, "rows": deque()}
        base += nl + 1
        data = data[nl + 1:]

    end = data.rfind(b"\n")
    if end < 0:
        return {"ident": ident, "offset": base, "mtime_ns": st.st_mtime_ns,
                "last_level": 0, "rows": deque()}
    rows, last = _parse_log_rows(data[:end + 1], base, 0)
    return {"ident": ident, "offset": base + end + 1, "mtime_ns": st.st_mtime_ns,
            "last_level": last, "rows": deque(rows)}


def _append_log_cache(path: Path, cache: dict, st) -> None:
    """只读 offset 之后的新字节；最后一行还没写完就先留在文件里等下一轮。"""
    offset = cache["offset"]
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return
    end = data.rfind(b"\n")
    if end < 0:
        cache["mtime_ns"] = st.st_mtime_ns
        return
    rows, last = _parse_log_rows(data[:end + 1], offset, cache["last_level"])
    cache["rows"].extend(rows)
    cache["last_level"] = last
    cache["offset"] = offset + end + 1
    cache["mtime_ns"] = st.st_mtime_ns

    # 只保留最近 2MB（外加行数上限）：解析结果常驻，但不会跟着日志无限长。
    cutoff = max(0, int(st.st_size) - TAIL_MAX_WINDOW_BYTES)
    while cache["rows"] and cache["rows"][0]["end"] <= cutoff:
        cache["rows"].popleft()
    while len(cache["rows"]) > LOG_CACHE_MAX_ROWS:
        cache["rows"].popleft()


def _sync_log_cache(path: Path, st) -> dict:
    """按 inode + 偏移取缓存；轮转、截断、同尺寸改写都重建，追加只读新字节。"""
    key = str(path)
    ident = (int(getattr(st, "st_dev", 0)), int(getattr(st, "st_ino", 0)))
    cache = _LOG_CACHE.get(key)
    if (cache is None or cache["ident"] != ident or st.st_size < cache["offset"]
            or (st.st_size == cache["offset"] and st.st_mtime_ns != cache["mtime_ns"])):
        cache = _new_log_cache(path, st, ident)
        _LOG_CACHE[key] = cache
        if len(_LOG_CACHE) > 4:
            _LOG_CACHE.pop(next(iter(_LOG_CACHE)))
    elif st.st_size > cache["offset"]:
        _append_log_cache(path, cache, st)
    return cache


def _logs_snapshot(log_file, level: str, session: str, needle: str, n: int) -> dict:
    """在后台线程里读日志并解析：只从上次 offset 往后读，文件没长就不碰磁盘。

    首次最多回溯 2MB（会话/关键词筛选需要先筛后截）；之后日志追加只解析新字节。
    带筛选时 total 是窗口内的命中总数，logs 只回最近 n 行；不带筛选时 total 就是
    返回的行数——面板仍显示「最近 N 条」，不会因为缓存里还有更多行而报成「命中几万条」。
    """
    path = Path(log_file)
    try:
        st = path.stat()
    except OSError:
        with _LOG_CACHE_LOCK:
            _LOG_CACHE.pop(str(path), None)
        return {"rows": [], "total": 0}

    with _LOG_CACHE_LOCK:
        rows = list(_sync_log_cache(path, st)["rows"])

    threshold = LEVEL_ORDER.get((level or "").upper(), 10)
    ses, want = session.lower(), needle.lower()
    matched = []
    for row in rows:
        if row["rank"] < threshold:
            continue
        if ses and ses not in row["session"].lower():
            continue
        if want and want not in row["content"].lower():
            continue
        matched.append(row)

    selected = matched[-n:]
    filtered = bool(session or needle)
    return {
        "rows": [{"ts": x["ts"][:23], "level": x["level"], "session": x["session"],
                  "content": x["content"], "offset": x["end"]} for x in selected],
        "total": len(matched) if filtered else len(selected),
    }


async def _ds_logs(p, q: _Q) -> dict:
    level = q.text("level") or "DEBUG"
    session, needle = q.text("session"), q.text("q")
    n = q.num("lines", LOG_LINES_DEFAULT, 1, LOG_LINES_MAX)
    snap = await asyncio.to_thread(
        _logs_snapshot, p.cfg.log_file, level, session, needle, n)
    try:
        log_name = p.cfg.log_file.relative_to(
            p.cfg.log_file.parent.parent.parent).as_posix()
    except ValueError:
        log_name = p.cfg.log_file.name
    return {"logs": {"level": level, "file": log_name, "logs": snap["rows"],
                     "total": snap["total"]}}