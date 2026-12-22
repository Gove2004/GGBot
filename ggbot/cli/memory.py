"""CLI 记忆命令：查看、检索、入队新增、编辑、删除与合并登记。"""

from __future__ import annotations

from ggbot.core.storage import Storage
from ggbot.llm.memory import KIND_LABELS, MemoryStore

from .common import _clip, _confirm


def cmd_memory_list(storage: Storage, memory: MemoryStore, sid: str | None, limit: int,
                   subject: str | None, kind: str | None) -> None:
    rows = memory.panel_rows(storage.list_memories(sid, limit, 0, subject, kind))
    if not rows:
        print("（暂无记忆）")
        return
    print(f"{'ID':<17} {'类':<8} {'归属':<10} 内容")
    print("-" * 100)
    for m in rows:
        scope = m.get("subject") or "—"
        print(
            f"{m['id']:<17} {m['kind']:<8} {_clip(scope, 10):<10} "
            f"{_clip(m.get('content'), 60)}"
        )


def cmd_memory_search(memory: MemoryStore, query: str, k: int) -> None:
    hits = memory.search(query, k)
    if not hits:
        print("没有找到相关记忆")
        return
    for h in hits:
        subject = f"/{h['subject']}" if h.get("subject") else ""
        src = f" @{h.get('source_session')}" if h.get("source_session") else ""
        print(f"{h['score']:.4f}  [{h['kind']}{subject}{src}]  {h['content']}")


def cmd_memory_add(memory: MemoryStore, content: str, kind: str, subject: str | None,
                   sid: str | None) -> None:
    out = memory.commit([{
        "content": content,
        "kind": kind,
        "subject": subject or "",
        "session_id": sid,
    }])
    if not out.get("queued"):
        print("没有可入队的记忆（内容为空？）")
        return
    pending = memory.storage.memory_job_pending_count()
    print(f"已记入记忆队列（本次入队 {out['queued']} 条，待处理 {pending} 条；由运行中的服务每分钟处理一条）")


def cmd_memory_edit(memory: MemoryStore, mid: str, content: str | None,
                    subject: str | None, kind: str | None) -> None:
    if all(v is None for v in (content, subject, kind)):
        raise SystemExit("需要 --content / --subject / --kind")
    if kind is not None and kind not in KIND_LABELS:
        raise SystemExit(f"kind 只能是 {' 或 '.join(KIND_LABELS)}")
    try:
        ok = memory.update(mid, content, subject, kind)
    except ValueError as e:
        raise SystemExit(str(e)) from e
    print(f"已更新记忆 {mid}" if ok else f"记忆不存在: {mid}")


def cmd_memory_delete(storage: Storage, mid: str, yes: bool) -> None:
    if not storage.get_memory(mid):
        raise SystemExit(f"记忆不存在: {mid}")
    if not yes and not _confirm(f"删除记忆 {mid}？"):
        print("已取消")
        return
    storage.delete_memory(mid)
    print(f"已删除记忆 {mid}")


def cmd_memory_purge(storage: Storage, subject: str | None, kind: str | None,
                     sid: str | None, yes: bool) -> None:
    if not any((subject, kind, sid)):
        raise SystemExit("需要 --subject / --kind / --session 至少一个条件（清空整库请用 main.py --reset-db）")
    label = " / ".join(str(x) for x in (subject, kind, sid) if x)
    if not yes and not _confirm(f"删除匹配 {label} 的全部记忆？"):
        print("已取消")
        return
    print(f"已删除 {storage.delete_memories_by(sid, subject, kind)} 条记忆")


def cmd_memory_merge(memory: MemoryStore, threshold: float | None, yes: bool) -> None:
    label = f"≥ {threshold}" if threshold is not None else "自动（随记忆条数放宽 0.95→0.80）"
    if not yes and not _confirm(
        f"扫描相似度 {label} 的相似记忆并登记合并任务？后台会每分钟调一次模型合并一组。"):
        print("已取消")
        return
    r = memory.merge_similar(threshold)
    print(f"阈值 {r['threshold']} · 发现 {r['groups']} 组 · 新入队 {r['queued']} 组 · "
          f"待处理 {r['pending']} 条 · 当前共 {r['total']} 条")


def cmd_memory_reindex(memory: MemoryStore, yes: bool) -> None:
    """换过嵌入模型后按当前模型重嵌全部记忆向量。"""
    status = memory.embed_status()
    if not status.get("enabled"):
        raise SystemExit("embedding 未启用（关键词模式），没有可重嵌的向量")
    if not yes and not _confirm(
            f"按当前模型 {status.get('model') or '（未命名）'} 重嵌全部 {status.get('total', 0)} 条记忆的向量？"):
        print("已取消")
        return
    try:
        out = memory.reindex_embeddings()
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"重嵌失败：{e}") from e
    print(f"已重嵌 {out['updated']}/{out['total']} 条记忆（维度 {out['dim']}）")