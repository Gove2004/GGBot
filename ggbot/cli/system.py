"""CLI 系统命令：数据概览、会话列表、上下文查看、清空与重置。"""

from __future__ import annotations

from ggbot.core.storage import Storage
from ggbot.util.session import session_label

from .common import (
    _REPLY_FLAG, _SEND_VIA, _clip, _confirm, _print_sessions, _resolve_session,
)


def cmd_stats(storage: Storage) -> None:
    s = storage.stats()
    print("GGBot 数据概览")
    print(f"  会话      {s['sessions']}")
    print(f"  消息      {s['messages']}（今日 {s['messages_today']}）")
    print(f"  待处理    {s['waiting']}")
    print(f"  记忆      {s['memories']}")
    print(f"  待触发日程 {s.get('schedules_pending', 0)}")


def cmd_sessions(storage: Storage, limit: int) -> None:
    _print_sessions(storage.list_sessions(limit))


def cmd_context(storage: Storage, ref: str, limit: int) -> None:
    sid = _resolve_session(storage, ref)
    row = storage.get_session(sid)
    print(f"会话 {sid}（{session_label(sid)}）")
    if not row:
        raise SystemExit("会话不存在")
    print(f"消息 {row.get('message_count')}，待处理 {row.get('waiting_count')}，更新于 {row.get('updated_at')}")
    print(f"[最近 {limit} 条]")
    for m in storage.get_recent_messages(sid, limit):
        role = "机器人" if m.get("role") == "assistant" else "成员"
        flag = _REPLY_FLAG.get(m.get("reply_state")) or ""
        print(f"{m.get('ts')}  {role:<4} {_clip(m.get('content'), 80)}{flag}")
    sends = storage.recent_sends(sid, 5)
    if sends:
        print("[最近出站]")
        for s in sends:
            print(f"{s.get('ts')}  {_SEND_VIA.get(s.get('via') or '', s.get('via') or '发送'):<6} "
                  f"{_clip(s.get('kind'), 12):<14} {'已送达' if s.get('ok') else '被拒：' + _clip(s.get('detail'), 60)}")


def cmd_clear(storage: Storage, ref: str, yes: bool) -> None:
    sid = _resolve_session(storage, ref)
    if not yes and not _confirm(f"清空会话 {sid} 的消息与出站记录？"):
        print("已取消")
        return
    removed = storage.clear_session_context(sid)
    print(f"已清空 {sid}：{removed['messages']} 条消息，归档进度与出站记录已重置")


def cmd_reset_chat(storage: Storage, yes: bool) -> None:
    if not yes and not _confirm("清空全部会话与消息（保留记忆/配置）？"):
        print("已取消")
        return
    n = storage.reset_chat_data()
    print(f"已清理 messages={n['messages']} sessions={n['sessions']}（记忆保留）")