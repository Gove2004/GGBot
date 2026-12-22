"""CLI 参数解析器：命令树定义只在这一份。"""

from __future__ import annotations

import argparse

from ggbot.llm.memory import KIND_LABELS


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m ggbot.cli",
                                description="GGBot 会话 / 上下文 / 记忆管理")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("stats", help="数据概览")

    sp = sub.add_parser("sessions", help="会话列表")
    sp.add_argument("--limit", type=int, default=200)

    sp = sub.add_parser("context", help="查看某会话上下文")
    sp.add_argument("session")
    sp.add_argument("--limit", type=int, default=30)

    sp = sub.add_parser("clear", help="清空某会话上下文（保留记忆）")
    sp.add_argument("session")
    sp.add_argument("--yes", action="store_true")

    sp = sub.add_parser("reset-chat", help="清空全部会话与消息（保留记忆）")
    sp.add_argument("--yes", action="store_true")

    mem = sub.add_parser("memory", help="记忆管理")
    msub = mem.add_subparsers(dest="mem_cmd", required=True)

    sp = msub.add_parser("list", help="列出记忆（含归属与内容）")
    sp.add_argument("--session", default=None)
    sp.add_argument("--subject", default=None, help="只看某个人的档案")
    sp.add_argument("--kind", default=None, choices=list(KIND_LABELS))
    sp.add_argument("--limit", type=int, default=50)

    sp = msub.add_parser("search", help="语义检索记忆（整本台账，不分会话）")
    sp.add_argument("query")
    sp.add_argument("--k", type=int, default=5)

    sp = msub.add_parser("add", help="写入记忆（先和库里相关的旧条目比，判新增还是改写）")
    sp.add_argument("content")
    sp.add_argument("--kind", default="profile", choices=list(KIND_LABELS),
                    help="profile=某人的当前状态，event=发生过的一件事")
    sp.add_argument("--subject", default=None, help="这条是关于谁的")
    sp.add_argument("--session", default=None)

    sp = msub.add_parser("edit", help="编辑记忆（改内容会重新向量化）")
    sp.add_argument("memory_id")
    sp.add_argument("--content", default=None)
    sp.add_argument("--subject", default=None)
    sp.add_argument("--kind", default=None, choices=list(KIND_LABELS))

    sp = msub.add_parser("delete", help="删除记忆")
    sp.add_argument("memory_id")
    sp.add_argument("--yes", action="store_true")

    sp = msub.add_parser("purge", help="整组删除（按人 / 按类别 / 按会话）")
    sp.add_argument("--subject", default=None)
    sp.add_argument("--kind", default=None, choices=list(KIND_LABELS))
    sp.add_argument("--session", default=None)
    sp.add_argument("--yes", action="store_true")

    sp = msub.add_parser("merge", help="扫描相似记忆并登记合并任务（后台每分钟调模型合并一组）")
    sp.add_argument("--threshold", type=float, default=None,
                    help="合并相似度阈值；不填按记忆条数自动放宽（0.95 起，最低 0.80）")
    sp.add_argument("--yes", action="store_true")

    sp = msub.add_parser("reindex", help="按当前嵌入模型重嵌全部记忆向量（换模型/换维度后用）")
    sp.add_argument("--yes", action="store_true")

    sp = msub.add_parser("queue", help="查看记忆整理队列（待处理/失败计数与最近失败任务）")
    sp.add_argument("--limit", type=int, default=20)

    sp = msub.add_parser("retry-failed", help="把失败到终态的记忆任务重置为待处理（重放）")
    sp.add_argument("--yes", action="store_true")

    sch = sub.add_parser("schedule", help="日程管理：查看 / 改 / 取消 / 清理历史")
    ssub = sch.add_subparsers(dest="schedule_cmd", required=True)

    sp = ssub.add_parser("list", help="列出日程（含周期、已触发场次、距今多久）")
    sp.add_argument("--session", default=None)
    sp.add_argument("--status", default=None,
                    choices=["pending", "all", "done", "cancelled", "expired", "failed"],
                    help="默认只列待触发的；all 连历史一起看")
    sp.add_argument("--q", default=None, help="内容或人名里的关键词")
    sp.add_argument("--limit", type=int, default=50)

    sp = ssub.add_parser("show", help="看一条日程的全部字段")
    sp.add_argument("schedule_id", type=int)

    sp = ssub.add_parser("cancel", help="取消待触发的日程（周期项整条停下）")
    sp.add_argument("schedule_id", type=int)
    sp.add_argument("--yes", action="store_true")

    sp = ssub.add_parser("delete", help="物理删除一条记录（不代替取消）")
    sp.add_argument("schedule_id", type=int)
    sp.add_argument("--yes", action="store_true")

    sp = ssub.add_parser("purge", help="批量清历史：按状态 / 会话 / 多少天前（待触发的不算）")
    sp.add_argument("--status", default=None,
                    choices=["done", "cancelled", "expired", "failed"])
    sp.add_argument("--session", default=None)
    sp.add_argument("--before-days", type=int, default=None, dest="before_days",
                    help="只删落定时间（完成/取消/过期/失败那一刻）在这之前的")
    sp.add_argument("--yes", action="store_true")

    sp = ssub.add_parser("sweep", help="按保留天数与总行数上限清理历史")
    sp.add_argument("--yes", action="store_true")

    return p