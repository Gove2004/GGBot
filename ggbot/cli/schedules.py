"""CLI 日程命令：列表、详情、取消、删除、清历史与按保留策略清理。"""

from __future__ import annotations

import time

from ggbot.core.config import Config
from ggbot.core.storage import Storage
from ggbot.util.session import session_label

from .common import _clip, _confirm


def _schedules_for_cli(cfg: Config, storage: Storage):
    """日程的操作面：配置读的是 tool/schedule/config.json，状态全在 schedules 表里。"""
    from tool.base import ToolRuntime
    from tool.schedule.schedule import Schedules

    return Schedules(ToolRuntime(cfg, storage, None, None))


def cmd_schedule_list(storage: Storage, sid: str | None, status: str | None,
                      limit: int, q: str | None) -> None:
    from tool.schedule._rule import fmt_due, rule_label, span_text

    rows = storage.list_schedules(sid, status, None, q, None, None, limit, 0)
    if not rows:
        print("（暂无日程）")
        return
    now = int(time.time())
    print(f"{'ID':>6} {'会话':<12} {'状态':<9} {'周期':<9} {'已触发':>5} {'到期':<17} "
          f"{'距今':>8} {'谁排的':<8} 内容")
    print("-" * 130)
    for r in rows:
        gap = int(r["due_ts"]) - now
        times = int(r.get("times") or 1)
        fired = int(r.get("fired_count") or 0)
        fires = f"{fired}/{times}" if r.get("repeat") and times > 0 else str(fired)
        fails = f" 失败{int(r.get('fail_count') or 0)}" if int(r.get("fail_count") or 0) else ""
        print(f"{r['id']:>6} {session_label(r['session_id']):<12} {r['status']:<9} "
              f"{rule_label(r.get('repeat') or ''):<9} {fires:>5} {fmt_due(r['due_ts']):<17} "
              f"{span_text(abs(gap)) + ('后' if gap >= 0 else '前'):>8} "
              f"{_clip(r.get('owner_name') or '—', 8):<8} {_clip(r.get('content'), 40)}{fails}")


def cmd_schedule_show(storage: Storage, rid: int) -> None:
    from tool.schedule._rule import fmt_due, rule_label

    row = storage.get_schedule(rid)
    if not row:
        raise SystemExit(f"日程不存在: {rid}")
    times = int(row.get("times") or 1)
    print(f"#{row['id']}  {row['status']}  {session_label(row['session_id'])}")
    print(f"  到期    {fmt_due(row['due_ts'])}")
    print(f"  重复    {rule_label(row.get('repeat') or '')}"
          + (f"（已触发 {int(row.get('fired_count') or 0)} 场，"
             + (f"计划 {times} 场）" if times > 0 else "不限场次）") if row.get("repeat") else ""))
    print(f"  内容    {row['content']}")
    if row.get("action"):
        print(f"  要做的事 {row['action']}")
    print(f"  谁排的  {row.get('owner_name') or '—'}")
    print(f"  创建    {row.get('created_at') or '—'}   最后一场 {row.get('last_fired_at') or '—'}")
    if int(row.get("fail_count") or 0):
        print(f"  失败    {row['fail_count']} 次：{row.get('last_error') or '—'}")


def cmd_schedule_cancel(storage: Storage, rid: int, yes: bool) -> None:
    row = storage.get_schedule(rid)
    if not row:
        raise SystemExit(f"日程不存在: {rid}")
    if row["status"] != "pending":
        raise SystemExit(f"#{rid} 已经结束了（{row['status']}），取消不了")
    from tool.schedule._rule import fmt_due, rule_label

    tail = f"（整条{rule_label(row['repeat'])}日程，已触发 {int(row.get('fired_count') or 0)} 场）" if row["repeat"] else ""
    if not yes and not _confirm(f"取消 #{rid} {fmt_due(row['due_ts'])} {row['content']}{tail}？"):
        print("已取消操作")
        return
    storage.finish_schedule(rid, "cancelled")
    print(f"已取消 #{rid}，到点不会再触发")


def cmd_schedule_delete(storage: Storage, rid: int, yes: bool) -> None:
    row = storage.get_schedule(rid)
    if not row:
        raise SystemExit(f"日程不存在: {rid}")
    if not yes and not _confirm(f"删除 #{rid}（{row['status']}）这条记录？"):
        print("已取消操作")
        return
    storage.delete_schedule(rid)
    print(f"已删除 #{rid}")


def cmd_schedule_purge(storage: Storage, status: str | None, sid: str | None,
                       days: int | None, yes: bool) -> None:
    if status == "pending":
        raise SystemExit("待触发的行不能批量删，请用 schedule cancel")
    if not any((status, sid, days)):
        raise SystemExit("需要 --status / --session / --before-days 至少一个条件")
    label = " / ".join(str(x) for x in (status, sid, f"{days}天前" if days else None) if x)
    if not yes and not _confirm(f"删除匹配 {label} 的历史日程（待触发的不算）？"):
        print("已取消操作")
        return
    before_ts = int(time.time()) - days * 86400 if days else None
    print(f"已删除 {storage.purge_schedules(sid, status, before_ts)} 条历史日程")


def cmd_schedule_sweep(schedules, yes: bool) -> None:
    cfg = schedules.config
    if not yes and not _confirm(
        f"清理历史：终态行超过 {cfg.get('keep_history_days')} 天的删掉，"
        f"整表超 {cfg.get('max_rows')} 行再从最旧的删起？"):
        print("已取消操作")
        return
    r = schedules.sweep()
    print(f"到期删 {r['aged']} · 超限删 {r['over']}（剩 {r['total']} 条，保留 {r['keep_days']} 天）")