"""GGBot 运维 CLI 入口与命令分派。

用法（在项目根目录）：
    .venv\\Scripts\\python -m ggbot.cli stats
    .venv\\Scripts\\python -m ggbot.cli sessions
    .venv\\Scripts\\python -m ggbot.cli context 群1A2B3C4D
    .venv\\Scripts\\python -m ggbot.cli clear 群1A2B3C4D --yes

    .venv\\Scripts\\python -m ggbot.cli memory list [--session 群1A2B3C4D] [--subject 小明]
    .venv\\Scripts\\python -m ggbot.cli memory search 喜欢的食物
    .venv\\Scripts\\python -m ggbot.cli memory add "小明喜欢喝美式" --subject 小明
    .venv\\Scripts\\python -m ggbot.cli memory edit <id> --content "新的内容"
    .venv\\Scripts\\python -m ggbot.cli memory delete <id> --yes
    .venv\\Scripts\\python -m ggbot.cli memory merge --yes
    .venv\\Scripts\\python -m ggbot.cli memory reindex --yes
    .venv\\Scripts\\python -m ggbot.cli memory queue
    .venv\\Scripts\\python -m ggbot.cli memory retry-failed --yes

    .venv\\Scripts\\python -m ggbot.cli schedule list [--status all] [--session 群1A2B3C4D]
    .venv\\Scripts\\python -m ggbot.cli schedule show 12
    .venv\\Scripts\\python -m ggbot.cli schedule cancel 12 --yes
    .venv\\Scripts\\python -m ggbot.cli schedule sweep --yes

会话引用支持：完整 id（group:... / c2c:...）、4 位标签（群聊#1A2B / 私聊#3C4D）、openid 前缀。
记忆分两类：profile（某个人的当前状态）与 event（发生过的一件事，被推翻才消失）；写入即永久，靠合并模糊化。
日程排程只在对话里做，CLI 与面板只负责查看、改时间与正文、取消与清理历史。
"""

from __future__ import annotations

from ggbot.cli.common import (  # noqa: F401
    _REPLY_FLAG, _SEND_VIA, _clip, _confirm, _llm_for_cli, _print_sessions, _resolve_session,
)
from ggbot.cli.memory import (  # noqa: F401
    cmd_memory_add, cmd_memory_delete, cmd_memory_edit, cmd_memory_list,
    cmd_memory_merge, cmd_memory_purge, cmd_memory_queue, cmd_memory_reindex,
    cmd_memory_retry_failed, cmd_memory_search,
)
from ggbot.cli.parser import build_parser
from ggbot.cli.schedules import (  # noqa: F401
    _schedules_for_cli, cmd_schedule_cancel, cmd_schedule_delete, cmd_schedule_list,
    cmd_schedule_purge, cmd_schedule_show, cmd_schedule_sweep,
)
from ggbot.cli.system import (  # noqa: F401
    cmd_clear, cmd_context, cmd_reset_chat, cmd_sessions, cmd_stats,
)
from ggbot.core.config import Config
from ggbot.core.storage import Storage
from ggbot.llm.memory import MemoryStore


def main() -> None:
    args = build_parser().parse_args()
    cfg = Config()
    storage = Storage(cfg.db_path)
    try:
        if args.cmd == "stats":
            cmd_stats(storage)
        elif args.cmd == "sessions":
            cmd_sessions(storage, args.limit)
        elif args.cmd == "context":
            cmd_context(storage, args.session, args.limit)
        elif args.cmd == "clear":
            cmd_clear(storage, args.session, args.yes)
        elif args.cmd == "reset-chat":
            cmd_reset_chat(storage, args.yes)
        elif args.cmd == "memory":
            sid = _resolve_session(storage, args.session) if getattr(args, "session", None) else None
            if args.mem_cmd == "delete":
                cmd_memory_delete(storage, args.memory_id, args.yes)
                return
            if args.mem_cmd == "purge":
                cmd_memory_purge(storage, args.subject, args.kind, sid, args.yes)
                return
            if args.mem_cmd == "queue":
                cmd_memory_queue(storage, args.limit)
                return
            if args.mem_cmd == "retry-failed":
                cmd_memory_retry_failed(storage, args.yes)
                return
            memory = MemoryStore(cfg, storage, _llm_for_cli(cfg))
            if args.mem_cmd == "list":
                cmd_memory_list(storage, memory, sid, args.limit, args.subject, args.kind)
            elif args.mem_cmd == "search":
                cmd_memory_search(memory, args.query, args.k)
            elif args.mem_cmd == "add":
                cmd_memory_add(memory, args.content, args.kind, args.subject, sid)
            elif args.mem_cmd == "edit":
                cmd_memory_edit(memory, args.memory_id, args.content,
                                args.subject, args.kind)
            elif args.mem_cmd == "merge":
                cmd_memory_merge(memory, args.threshold, args.yes)
            elif args.mem_cmd == "reindex":
                cmd_memory_reindex(memory, args.yes)
        elif args.cmd == "schedule":
            sid = _resolve_session(storage, args.session) if getattr(args, "session", None) else None
            if args.schedule_cmd == "show":
                cmd_schedule_show(storage, args.schedule_id)
                return
            if args.schedule_cmd == "cancel":
                cmd_schedule_cancel(storage, args.schedule_id, args.yes)
                return
            if args.schedule_cmd == "delete":
                cmd_schedule_delete(storage, args.schedule_id, args.yes)
                return
            if args.schedule_cmd == "purge":
                cmd_schedule_purge(storage, args.status, sid, args.before_days, args.yes)
                return
            schedules = _schedules_for_cli(cfg, storage)
            if args.schedule_cmd == "sweep":
                cmd_schedule_sweep(schedules, args.yes)
            else:
                st = "pending" if args.status is None else (
                    None if args.status == "all" else args.status)
                cmd_schedule_list(storage, sid, st, min(max(args.limit, 1), 500), args.q)
    finally:
        storage.close()


__all__ = ["main", "build_parser"]