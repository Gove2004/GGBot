"""面板的资源接口：外壳读数、会话、表情素材、日程、记忆——按资源走的那一半（读快照在 readers）。

一页的完整快照走 GET /api/page/<name>；这里只放写操作，加上两条不进聚合的读：
/api/shell 是每秒轮询的在线态，会话详情是点进某个会话才读的那一条。
鉴权由各子路由的依赖统一带上，处理函数里不再各写一遍 `_auth(request, x_token)`。

实现按资源域拆在 shell / emojis / schedules / memories 子模块，本文件只汇总路由。
"""

from __future__ import annotations

from fastapi import APIRouter

from .common import (  # noqa: F401
    SEND_RECEIPTS, SESSION_DETAIL_LIMIT, SESSION_DETAIL_MAX,
    _int_query, _stats_cache, _stats_snapshot, int_query, stats_snapshot,
)
from .emojis import (  # noqa: F401
    EmojiDescIn, emoji_delete, emoji_desc, emoji_image, emoji_import, router as emojis_router,
)
from .memories import (  # noqa: F401
    MemoryEditIn, MemoryIn, memory_add, memory_delete, memory_delete_group,
    memory_edit, memory_merge_similar, memory_similar, router as memories_router,
)
from .schedules import (  # noqa: F401
    ScheduleEditIn, cancel_schedule, delete_schedule, edit_schedule,
    purge_schedule_history, router as schedules_router, sweep_schedules,
)
from .shell import (  # noqa: F401
    _session_payload, context_archive, router as shell_router,
    session_clear, session_delete, session_messages, shell,
)

router = APIRouter()
for sub in (shell_router, emojis_router, schedules_router, memories_router):
    # 直接摊平进主路由表：各子路由已自带鉴权依赖，少一层 include 壳也让 app.routes 保持扁平
    router.routes.extend(sub.routes)