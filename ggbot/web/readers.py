"""面板的读数层：GET /api/page/<name>，一进页面一次拿齐。

面板的读全部收在这一条接口上：一次往返就是这一页要画的完整快照，筛选/分页参数原样带在 query 上，
口径校验留在各页自己的 loader 里。写操作不跟着动——仍然按资源走（resources / settings），
改完由前端重新拉一次这一页。
一份数据一个名字（sessions / memories / schedules…），多页共用的那份只有一份实现。

一页要读哪几份数据全在 PAGES 这张表里；前端 PAGE_META 有同名条目才拉得到数据。
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from functools import lru_cache
from urllib.parse import quote

from fastapi import HTTPException, Request

from ggbot.core.auth import LEVEL_LOCKED, LEVEL_LOCKED_NAME, LEVEL_MAX, LEVEL_NAMES
from ggbot.core.config import (
    ALLOWED_SETTINGS, MODEL_FIELDS, MODEL_PROVIDERS, RESTART_SETTINGS,
)
from ggbot.llm.memory import IMPORTANCE_MAX, IMPORTANCE_MIN, KIND_LABELS
from ggbot.util.media import attachments_view
from ggbot.util.session import (
    GLOBAL_LABEL,
    GLOBAL_SESSION_ID,
    SYSTEM_LABEL,
    SYSTEM_SESSION_ID,
    SYSTEM_SESSION_LABEL,
    session_label,
)
from ggbot.web.guards import mask_secrets, panel_of, protected_router
from ggbot.web.settings import system_prompt_payload

# 四列日志：时间 | 等级 | 会话 | 内容（等级/会话按宽度右填充空格）。
# 只认这一份格式：日志是追加写的，但对不上的行（堆栈续行）本来就走原样保留的兜底，
# 旧的三列/五列格式不需要再对冲——那几版只活了几小时就被换掉，线上日志里没有它们。
LOG_LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) \| (\w+)\s*\| "
    r"((?:群聊|私聊|系统)#?[0-9A-Za-z]{4,8})\s*\| (.*)$"
)

# 页面读数的固定量：会话清单一次给全、全局时间线一次 200 条、
# 日志页一次取最近 400 行（前端不再自己报数，面板要的窗口大小只在这一定义）
SESSIONS_LIMIT = 500
TIMELINE_LIMIT = 200
TIMELINE_LIMIT_MAX = 1000
LOG_LINES_DEFAULT = 400
LOG_LINES_MAX = 2000

router = protected_router()


def level_contract() -> dict:
    """等级这本契约：级别名字表与上下限。面板要显示「L几 什么」都从这里取，前端不留第二份。"""
    return {"level_names": {str(k): v for k, v in LEVEL_NAMES.items()},
            "max_level": LEVEL_MAX, "locked_level": LEVEL_LOCKED,
            "locked_name": LEVEL_LOCKED_NAME}


def _day_start_ts(now_ts: int) -> int:
    """服务器本地「今天零点」的 unix 秒（面板算「今天要发几条」按这个切）。"""
    lt = time.localtime(now_ts)
    return int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)))


class _Q:
    """query 参数的取值口径：缺省、非法、越界都在这层收掉，loader 里只留业务。"""

    def __init__(self, request: Request):
        self._d = request.query_params

    def text(self, key: str) -> str:
        return (self._d.get(key) or "").strip()

    def num(self, key: str, default: int, lo: int | None = None, hi: int | None = None) -> int:
        raw = self._d.get(key)
        try:
            n = default if raw in (None, "") else int(raw)
        except ValueError:
            n = default
        if lo is not None:
            n = max(lo, n)
        if hi is not None:
            n = min(hi, n)
        return n


# 会话清单不带参数：面板要的永远是「全部会话」，
# 参数留着只会让「记忆页的 limit」和「会话清单的 limit」撞名。
async def _ds_sessions(p, q: _Q) -> dict:
    return {"sessions": await asyncio.to_thread(_live_sessions, p, SESSIONS_LIMIT)}


async def _ds_session_options(p, q: _Q) -> dict:
    """日程页只要下拉：不付 list_sessions 的会话计数与最后一条。"""
    return {"sessions": await asyncio.to_thread(_live_session_options, p, SESSIONS_LIMIT)}


def _global_session_row(p) -> dict:
    """全局会话是聚合视图，不是 sessions 表里的行；计数和最后一条直接读全局时间线。"""
    last = p.storage.recent_messages_global(1)
    last = last[-1] if last else {}
    return {
        "id": GLOBAL_SESSION_ID,
        "key": GLOBAL_SESSION_ID,
        "scene": "global",
        "label": GLOBAL_LABEL,
        "virtual": True,
        "message_count": p.storage.count_messages_global(),
        "waiting_count": 0,
        "last_ts": last.get("ts"),
        "last_message": last.get("content"),
        "last_role": last.get("role"),
        "updated_at": last.get("ts"),
        "live": {"state": "offline", "reason": "timeline", "remaining_sec": 0, "idle_sec": None},
    }


def _live_sessions(p, limit: int) -> list[dict]:
    if not p.storage.get_session(SYSTEM_SESSION_ID):
        p.storage.get_or_create_session(SYSTEM_SESSION_ID, "system")
    system = p.storage.get_session(SYSTEM_SESSION_ID)
    rows = [r for r in p.storage.list_sessions(limit)
            if r.get("id") not in (GLOBAL_SESSION_ID, SYSTEM_SESSION_ID)]
    live = {s["sid"]: s for s in (p.presence.status().get("sessions") or [])}

    def fill(row: dict) -> dict:
        sid = row.get("id")
        row["label"] = SYSTEM_SESSION_LABEL if sid == SYSTEM_SESSION_ID else session_label(sid)
        row["live"] = live.get(sid) or {
            "state": "offline", "reason": "idle", "remaining_sec": 0, "idle_sec": None}
        return row

    out = [_global_session_row(p)]
    if system:
        out.append(fill(system))
    out.extend(fill(row) for row in rows)
    return out


def _live_session_options(p, limit: int) -> list[dict]:
    """下拉只需要 label/id；系统与全局不是可筛选的会话，直接不进载荷。"""
    out = []
    for row in p.storage.list_session_options(limit):
        sid = row.get("id")
        if sid in (GLOBAL_SESSION_ID, SYSTEM_SESSION_ID):
            continue
        row["label"] = session_label(sid)
        out.append(row)
    return out


def _timeline_snapshot(p, limit: int, before_id: int = 0, session_id: str | None = None,
                       role: str | None = None, q: str | None = None) -> dict:
    """全局时间线快照：跨会话最新 limit 条 + 全局游标读数。

    上下文不再按会话切墙（v4.0），所以「会话与时间线」页右侧默认画这一条，
    会话详情只是点进去看某个群的原始记录；游标之后的条数就是还没进记忆的那段。
    带 before_id 时往上翻：取 id 更小的那一段，has_more 告诉面板还能不能继续翻。
    session_id / role / q 是面板的筛选条件，翻页与计数沿用同一口径。
    """
    cursor = p.storage.get_global_cursor()
    items = (p.storage.recent_messages_global_before(
                before_id, limit, session_id, role, q) if before_id
             else p.storage.recent_messages_global(limit, session_id, role, q))
    for m in items:
        m["attachments"] = attachments_view(p.cfg, m.get("attachments"))
    oldest = int(items[0]["id"]) if items else 0
    return {
        "items": items,
        "cursor": cursor,
        "unarchived": p.storage.count_messages_global(cursor),
        "total": p.storage.count_messages_global(0, session_id, role, q),
        "window": int((getattr(p.cfg, "context", None) or {}).get("max_history_messages", 1024)),
        "oldest": oldest,
        "has_more": bool(oldest) and p.storage.count_messages_before_global(
            oldest, session_id, role, q) > 0,
    }


async def _ds_timeline(p, q: _Q) -> dict:
    role = q.text("role")
    return {"timeline": await asyncio.to_thread(
        _timeline_snapshot, p,
        q.num("limit", TIMELINE_LIMIT, 1, TIMELINE_LIMIT_MAX),
        q.num("before_id", 0, 0),
        q.text("session_id") or None,
        role if role in ("user", "assistant") else None,
        q.text("q") or None)}


@lru_cache(maxsize=8)
def _logs_snapshot(log_file, mtime_ns, size, inode, level: str, session: str, needle: str,
                   n: int) -> dict:
    """在后台线程里读日志并解析：5MB 文件读 + 正则逐行匹配不能占着事件循环。

    mtime_ns / size / inode 只参与缓存键：文件没长、筛选条件没变时，每秒轮询直接复用
    上一份解析结果。带会话/关键词筛选时 tail_log 会回溯最多 2MB，缓存把「筛着日志挂机」
    的重复读放大收掉；文件一追加或轮转（inode 变）就自然重读。
    """
    from ggbot.util.logging_setup import tail_log

    # 会话/内容筛选要先筛后截：先取最近 n 行再筛，等于只能在这么宽的窗口里搜，
    # 窗口外的日志永远筛不出来（等级门槛在 tail_log 里已经先筛过）
    raw = tail_log(log_file, None if (session or needle) else n, level)
    ses, want = session.lower(), needle.lower()
    logs = []
    for line in raw:
        m = LOG_LINE_RE.match(line)
        if m:
            ts, lv, sess, content = m.groups()
        else:
            # 认不出的行 = 异常堆栈的续行（四列格式是现在唯一的写法）。原样归到
            # 「系统」保留，别因为解析失败就丢整行，否则报错只剩第一句
            ts, lv, sess, content = "", "-", SYSTEM_LABEL, line
        if ses and ses not in sess.lower():
            continue
        if want and want not in content.lower():
            continue
        logs.append({"ts": ts[:23], "level": lv, "session": sess, "content": content})
    return {"rows": logs[-n:], "total": len(logs)}


async def _ds_logs(p, q: _Q) -> dict:
    level = q.text("level") or "DEBUG"
    session, needle = q.text("session"), q.text("q")
    n = q.num("lines", LOG_LINES_DEFAULT, 1, LOG_LINES_MAX)
    try:
        st = p.cfg.log_file.stat()
        sig = (st.st_mtime_ns, st.st_size, getattr(st, "st_ino", 0))
    except OSError:
        sig = (0, 0, 0)
    snap = await asyncio.to_thread(
        _logs_snapshot, p.cfg.log_file, sig[0], sig[1], sig[2], level, session, needle, n)
    try:
        log_name = p.cfg.log_file.relative_to(
            p.cfg.log_file.parent.parent.parent).as_posix()
    except ValueError:
        log_name = p.cfg.log_file.name
    return {"logs": {"level": level, "file": log_name, "logs": snap["rows"],
                     "total": snap["total"]}}


async def _ds_schedules(p, q: _Q) -> dict:
    from ggbot.core.presence import day_script
    from tool.schedule._rule import rule_label as _rule_label

    st = q.text("status") or "all"
    st = None if st == "all" else st
    sid, needle = q.text("session_id") or None, q.text("q") or None
    offset = q.num("offset", 0, 0)
    rows = await asyncio.to_thread(
        p.storage.list_schedules, sid, st, "task", needle, None, None,
        q.num("limit", 200, 1, 500), offset)
    total = await asyncio.to_thread(
        p.storage.count_schedules, sid, st, "task", needle)
    now = int(time.time())
    stats = await asyncio.to_thread(p.storage.schedule_stats, now, _day_start_ts(now))
    for r in rows:
        r["rule_label"] = _rule_label(r.get("repeat") or "")
    schedules = p.schedules_or_none()
    tool_cfg = schedules.config if schedules else {}

    # 日程页顶部：今天的时间线（plan 块），和下面的 task 列表共用这一页
    day = q.text("day") or day_script.today()
    if day == day_script.today():
        await asyncio.to_thread(day_script.ensure_day, p.storage, day)
    try:
        day_start = int(datetime.strptime(day, "%Y-%m-%d").timestamp())
    except ValueError:
        day, day_start = day_script.today(), int(datetime.now().replace(
            hour=0, minute=0, second=0, microsecond=0).timestamp())
    plans = await asyncio.to_thread(p.storage.list_day_plans, day_start, day_start + 86400)

    def clock(ts) -> str:
        return datetime.fromtimestamp(int(ts)).strftime("%H:%M")

    timeline = []
    for r in plans:
        end = clock(r["end_ts"]) if r.get("end_ts") else "24:00"
        timeline.append({
            "id": r["id"], "start": clock(r["start_ts"]),
            "end": "24:00" if end == "00:00" else end,
            "event": r.get("content") or "",
            "status": r["status"], "origin": r.get("origin") or "",
            "now": int(r["start_ts"]) <= now < int(r["end_ts"] or r["start_ts"]),
        })
    return {"schedules": {
        "items": rows, "total": total, "offset": offset, "stats": stats,
        "day": day, "timeline": timeline,
        "limits": {k: tool_cfg.get(k) for k in
                   ("max_pending", "max_days", "max_content_chars",
                    "min_interval_sec", "max_failures", "keep_history_days",
                    "max_rows", "miss_grace_sec")}}}


async def _ds_memories(p, q: _Q) -> dict:
    # v4.0 记忆是全局台账：面板不再提供「按会话筛选/分组」，session_id 只留在回包里供调试
    subject, kind = q.text("subject") or None, q.text("kind") or None
    needle = q.text("q")
    mcfg = p.memory.m
    out = {
        "limits": {"max_memories": mcfg["max_memories"],
                   "forget_after_days": mcfg["forget_after_days"]},
        # 类别的取值与叫法、重要度的区间是记忆这一层的契约：
        # 面板的选项、徽章和 ★ 数都从这份生成，前端不留第二份手写数
        "kinds": KIND_LABELS,
        "importance_min": IMPORTANCE_MIN,
        "importance_max": IMPORTANCE_MAX,
        # 整库容量读数与筛选无关，而且已经按遗忘扫描的口径扣掉到期/淡出
        "usage": await asyncio.to_thread(p.memory.usage),
        "searched": bool(needle),
    }
    if needle:
        # 「检索」也只列命中，但 limits/usage 照样带上——临界提示在检索时说的是同一套口径
        hits = await asyncio.to_thread(
            p.memory.search, needle, q.num("k", 50, 1, 50))
        out["items"] = await asyncio.to_thread(p.memory.panel_rows, hits)
        out["total"] = len(out["items"])
    else:
        rows = await asyncio.to_thread(
            p.storage.list_memories, None, q.num("limit", 200, 1, 500), q.num("offset", 0, 0),
            subject, kind)
        out["items"] = await asyncio.to_thread(p.memory.panel_rows, rows)
        out["total"] = await asyncio.to_thread(p.storage.count_memories, None, subject, kind)
    return {"memories": out}


async def _ds_emojis(p, q: _Q) -> dict:
    lib = p.emoji_lib()
    if lib is None:
        return {"emojis": {"items": [], "mode": "none", "max_stickers": 0, "max_image_bytes": 0}}
    # force=1：面板「刷新」按钮要立刻看到刚丢进目录的图；平时用扫目录缓存
    rows = await lib.rows(force=bool(q.num("force", 0, 0, 1)))
    return {"emojis": {
        "mode": lib.matcher.mode,
        "max_stickers": int(lib.config.get("max_stickers", 0) or 0),
        "max_image_bytes": lib.max_image_bytes,
        "items": [
            {
                "file": r["file"],
                "desc": r["desc"],
                "added_at": r["added_at"],
                "use_count": r["use_count"],
                "last_used_at": r["last_used_at"],
                "has_vec": r["vec"] is not None,
                "url": f"/emoji/{quote(r['file'])}",
            }
            for r in rows
        ],
    }}


async def _ds_tools(p, q: _Q) -> dict:
    ex = p.executor
    # 面板要能看见全部工具：ai_facing=false 的（生图 / bash / 后台管理）只是不下发给模型，
    # 运维仍要能在这里启停、改门槛，卡片上用「仅运维」标出来。
    rows = [] if ex is None else list(ex.list_tools())
    for row in rows:
        # 密钥只在这里脱敏：工具页与调试接口都从这份读数走
        row["config"] = mask_secrets(row.get("config") or {})
    # 门槛要显示成「L4 心腹」，级别名字表得跟着这一页来；用户页也带同一份 level_contract
    return {"tools": rows, "levels": level_contract()}


async def _ds_dash(p, q: _Q) -> dict:
    """仪表盘快照：此刻的生活块与在场模式（窗口模式的读数口径和旧版不同）。"""
    from ggbot.core.presence import day_script

    life = getattr(p.cfg, "life", None) or {}
    line = ""
    if life.get("enabled"):
        line = await asyncio.to_thread(day_script.current_line, p.storage)
    presence = getattr(p.cfg, "presence", None) or {}
    return {"dash": {
        "plan_line": line or "",
        "mode": str(presence.get("mode") or "legacy"),
    }}


async def _ds_system_prompt(p, q: _Q) -> dict:
    return {"system_prompt": system_prompt_payload(p)}


async def _ds_settings(p, q: _Q) -> dict:
    return {"settings": {
        "config": mask_secrets(p.cfg.data),
        "allowed": ALLOWED_SETTINGS,
        "restart": RESTART_SETTINGS,
        "model_fields": {role: list(fields) for role, fields in MODEL_FIELDS.items()},
        "model_providers": list(MODEL_PROVIDERS),
    }}


async def _ds_permissions(p, q: _Q) -> dict:
    perms = p.perms()
    return {"permissions": {"members": perms.members(), "default_level": perms.default_level},
            "levels": level_contract()}


PAGES: dict[str, list] = {
    "dash": [_ds_dash],
    "logs": [_ds_logs],
    "sessions": [_ds_sessions, _ds_timeline],
    "schedule": [_ds_session_options, _ds_schedules],
    # 记忆页没有会话筛选/下拉，不必为了隐藏的会话列表付一次全量 list_sessions
    "memory": [_ds_memories],
    "emojis": [_ds_emojis],
    "persona": [_ds_system_prompt],
    "settings": [_ds_settings],
    "permissions": [_ds_permissions],
    "tools": [_ds_tools],
}


@router.get("/api/page/{name}")
async def page_data(name: str, request: Request):
    loaders = PAGES.get(name)
    if loaders is None:
        raise HTTPException(status_code=404, detail="没有这一页")
    p = panel_of(request)
    q = _Q(request)
    out: dict = {}
    for load in loaders:
        out.update(await load(p, q))
    return out
