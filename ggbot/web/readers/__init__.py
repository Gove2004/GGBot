"""面板的读数层：GET /api/page/<name>，一进页面一次拿齐。

面板的读全部收在这一条接口上：一次往返就是这一页要画的完整快照，筛选/分页参数原样带在 query 上，
口径校验留在各页自己的 loader 里。写操作不跟着动——仍然按资源走（resources / settings），
改完由前端重新拉一次这一页。
一份数据一个名字（sessions / memories / schedules…），多页共用的那份只有一份实现。

一页要读哪几份数据全在 PAGES 这张表里；前端 PAGE_META 有同名条目才拉得到数据。
实现按领域拆在 query / sessions / logs / datasets 四个子模块，本文件只留路由表与对外导入面。
"""

from __future__ import annotations

from fastapi import HTTPException, Request

from ggbot.web.guards import panel_of, protected_router

from .datasets import (
    _ds_dash, _ds_emojis, _ds_memories, _ds_permissions, _ds_schedules,
    _ds_settings, _ds_system_prompt, _ds_tools,
)
from .logs import (  # noqa: F401
    LOG_CACHE_MAX_ROWS, LOG_LINE_RE, LOG_LINES_DEFAULT, LOG_LINES_MAX,
    _LOG_CACHE, _LOG_CACHE_LOCK, _append_log_cache, _ds_logs, _log_line_level,
    _logs_snapshot, _new_log_cache, _parse_log_rows, _sync_log_cache,
)
from .query import (  # noqa: F401
    _Q, _day_start_ts, day_start_ts, level_contract,
)
from .sessions import (  # noqa: F401
    SESSIONS_LIMIT, TIMELINE_LIMIT, TIMELINE_LIMIT_MAX,
    _ds_session_options, _ds_sessions, _ds_timeline,
    _live_session_options, _live_sessions, _timeline_snapshot,
)

router = protected_router()

PAGES: dict[str, list] = {
    "dash": [_ds_dash],
    "logs": [_ds_logs],
    "sessions": [_ds_sessions],
    "context": [_ds_session_options, _ds_timeline],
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