"""各业务页的读数 loader：日程、记忆、表情、工具、仪表盘、人设、设置、权限。"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from urllib.parse import quote

from ggbot.core.config import (
    ALLOWED_SETTINGS, MODEL_FIELDS, MODEL_PROVIDERS, RESTART_SETTINGS,
)
from ggbot.llm.memory import KIND_LABELS
from ggbot.web.guards import mask_secrets
from ggbot.web.settings import prompts_payload, system_prompt_payload

from .query import _Q, _day_start_ts, level_contract


async def _ds_schedules(p, q: _Q) -> dict:
    from ggbot.core.presence import day_script
    from ggbot.core.schedule import rule_label as _rule_label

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
    # 记忆按会话隔离（注入/检索只在本会话）；面板是管理台账，浏览整本、不按会话筛，session_id 留在回包里供调试
    subject, kind = q.text("subject") or None, q.text("kind") or None
    needle = q.text("q")
    out = {
        # 类别的取值与叫法是记忆这一层的契约：面板从这份生成，前端不留第二份手写数
        "kinds": KIND_LABELS,
        # 限速队列状态：待处理 / 失败 / 上次处理时间，与筛选无关
        "queue": await asyncio.to_thread(p.memory.queue_stats),
        "searched": bool(needle),
    }
    if needle:
        # 「检索」也只列命中；queue 照样带上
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
    # 面板要能看见全部工具：ai_facing=false 的（当前只有后台管理）只是不下发给模型，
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
    return {"system_prompt": system_prompt_payload(p), "prompts": prompts_payload(p)}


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