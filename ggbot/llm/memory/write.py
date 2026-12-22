"""记忆写入：直写、去重、入队与单条落库。

运行期统一走 `commit` 入队；后台 worker 通过 `_commit_now` 每次处理一条。
取代判定/候选池/身份守卫在 reconcile.py（ReconcileMixin）。
"""

from __future__ import annotations

import logging

import numpy as np

from ggbot.core.storage_meta import subject_key
from ggbot.llm.memory_types import kind_of

from .reconcile import ReconcileMixin
from .rules import (
    DEDUP_SCORE, default_scope, subject_matches,
)

logger = logging.getLogger("ggbot.memory")


class WriteMixin(ReconcileMixin):
    # ---------- 写入 ----------

    def add(self, content: str, kind: str = "profile",
            session_id: str | None = None, subject: str | None = None,
            source_msg_id: str | None = None,
            scope: str | None = None) -> str:
        """直写一条记忆（低层同步接口，不走队列与取代判定）：同类同归属里余弦 ≥0.95 视为同一条，改写而不是新增。

        subject 里有 `#id` 会解析成稳定 subject_id；同名不同 id 不会互相改写。
        运行期写入统一走 `commit` 入队，本方法留给内部构造与测试。
        """
        kind = kind_of(kind)
        display, subject_id = self.storage.resolve_subject(subject, session_id)
        content = (content or "").strip()
        scope = scope or default_scope(kind, session_id)
        if not self.enabled:
            dup = self._text_near(content, kind, display, session_id,
                                  self.storage.get_all_memories(), DEDUP_SCORE, subject_id)
            if dup is not None:
                m, sim = dup
                self.storage.update_memory(
                    m["id"], content=content, embedding=b"",
                )
                logger.info("记忆去重（关键词包含度 %.3f），改写既有条目 %s", sim, m["id"])
                return m["id"]
            return self.storage.add_memory(
                session_id, content, kind, None, display,
                subject_id=subject_id, source_session=session_id,
                source_msg_id=source_msg_id, scope=scope)
        vec = self.embed(content).astype(np.float32)
        dup = self._nearest(vec, kind, display, session_id, DEDUP_SCORE,
                            subject_id=subject_id)
        if dup is not None:
            m, sim = dup
            self.storage.update_memory(
                m["id"], content=content, embedding=vec.tobytes(),
            )
            logger.info("记忆去重（相似度 %.3f），改写既有条目 %s", sim, m["id"])
            return m["id"]
        return self.storage.add_memory(
            session_id, content, kind, vec.tobytes(), display,
            subject_id=subject_id, source_session=session_id,
            source_msg_id=source_msg_id, scope=scope)

    def _prepare_facts(self, facts: list[dict], session_id: str | None = None) -> list[dict]:
        prepared: list[dict] = []
        for f in facts:
            content = str(f.get("content") or "").strip()
            if not content:
                continue
            kind = kind_of(f.get("kind"))
            raw_session = f.get("session_id") or session_id
            display, subject_id = self.storage.resolve_subject(f.get("subject"), raw_session)
            if f.get("subject_id"):
                subject_id = str(f["subject_id"])
            source_session = f.get("source_session") or raw_session
            prepared.append({
                "content": content,
                "kind": kind,
                "subject": subject_key(display),
                "subject_id": subject_id,
                "session_id": raw_session,
                "source_session": source_session,
                "source_msg_id": f.get("source_msg_id"),
                "scope": f.get("scope") or default_scope(kind, source_session),
            })
        return prepared

    def commit(self, facts: list[dict], session_id: str | None = None) -> dict:
        """把一批新记忆记进限速队列；真正的写入（取代判定 + 落库）由 worker 每分钟处理一条。

        facts 每项 {content, kind, subject}。返回 queued 为本次入队条数，
        written/updated/dropped/retired 是同步执行口径的占位（入队时均为 0）。
        """
        prepared = self._prepare_facts(facts, session_id)
        if not prepared:
            return {"queued": 0, "written": 0, "updated": 0, "dropped": 0, "retired": 0}
        queued = 0
        for f in prepared:
            if self.storage.enqueue_memory_job("write", f) is not None:
                queued += 1
        pending = self.storage.memory_job_pending_count()
        if queued:
            logger.info("记忆入队 %d 条（待处理 %d 条）", queued, pending)
        return {"queued": queued, "written": 0, "updated": 0, "dropped": 0, "retired": 0}

    def _commit_now(self, prepared: list[dict]) -> dict:
        """同步执行一批已整理好的事实（只由 worker 的写入任务调用）。"""
        vecs = None
        if self.enabled:
            try:
                vecs = self.embed_many([f["content"] for f in prepared])
            except Exception as e:  # noqa: BLE001
                logger.warning("新记忆嵌入失败，退回关键词候选: %s", e)
        rows, _mat, _pos = self._memory_snapshot()
        # 取代判定关闭时（弱模型默认）不算候选池：直接走下面的去重+追加，省掉一次近邻搜索
        reconcile_on = bool(self.m.get("reconcile"))
        pools = ([self._candidates(f, vecs[i] if vecs else None, rows)
                  for i, f in enumerate(prepared)] if reconcile_on
                 else [[] for _ in prepared])
        verdicts = None
        if reconcile_on and any(pools):
            # 观测埋点（不改门控）：触发频次 / 候选规模 / 判定分布，供评估取代判定值不值
            self._reconcile_runs = getattr(self, "_reconcile_runs", 0) + 1
            logger.debug("记忆取代判定触发（累计第 %d 次）: 新事实 %d 条 · 候选旧条目 %d 条",
                         self._reconcile_runs, len(prepared), sum(len(p) for p in pools))
            try:
                verdicts = self._reconcile(prepared, pools)
            except Exception as e:  # noqa: BLE001 - 判定坏了只退回直写，不能拖垮落库
                logger.warning("记忆取代判定结果不可用，退回直写: %s", e)
                verdicts = None
            if verdicts is not None:
                dist: dict[str, int] = {}
                for v in verdicts.values():
                    act = v.get("action") or "new"
                    dist[act] = dist.get(act, 0) + 1
                logger.debug("记忆取代判定分布: %s（覆盖 %d/%d 条）",
                             " · ".join(f"{k} {n}" for k, n in sorted(dist.items())) or "无",
                             len(verdicts), len(prepared))

        written = updated = dropped = 0
        retire_ids: list[str] = []
        rows_by_id = {r["id"]: r for r in rows}
        for i, f in enumerate(prepared):
            v = (verdicts or {}).get(i) or {}
            action = v.get("action") or "new"
            # retire 只能落在本条的候选池里，且必须和本条是同一个人/同一会话：
            # 模型编出来的 id、或向量相近的别人，都不允许被作废
            pool = {r["id"]: r for r in (pools[i] if i < len(pools) else [])}
            for rid in v.get("retire") or []:
                row = pool.get(rid)
                if not row:
                    continue
                if self._retire_allowed(f, row):
                    retire_ids.append(rid)
                else:
                    logger.warning("记忆作废目标身份不匹配，忽略: %s", rid)
            target_id = v.get("target_id")
            target_row = rows_by_id.get(target_id) if target_id else None
            if target_row and not self._same_person_target(f, target_row):
                logger.warning(
                    "记忆取代目标身份不匹配，改按新增写入: subject_id=%s/%s · 来源会话=%s/%s",
                    f["subject_id"] or None, target_row.get("subject_id") or None,
                    f["source_session"] or f["session_id"],
                    target_row.get("source_session") or target_row.get("session_id"))
                target_id = None
            content = v.get("content") or f["content"]
            if action == "drop":
                dropped += 1
                continue
            if action == "update" and target_id:
                # 改写把新事实的归属一起带过去：只换正文会留下旧条目的 subject，继续挂在别人名下。
                ident = ({"subject": f["subject"], "subject_id": f["subject_id"],
                          "subject_id_set": True} if f["subject"] is not None else {})
                self.update(target_id, content,
                            scope=f["scope"], source_session=f["source_session"],
                            source_msg_id=f["source_msg_id"], **ident)
                updated += 1
                continue
            vec = vecs[i] if vecs else None
            if vec is not None:
                dup = self._nearest(vec.astype(np.float32), f["kind"], f["subject"],
                                   f["session_id"], DEDUP_SCORE, rows,
                                   subject_id=f["subject_id"])
            else:
                dup = self._text_near(content, f["kind"], f["subject"],
                                      f["session_id"], rows, DEDUP_SCORE,
                                      subject_id=f["subject_id"])
            if dup is not None:
                ident = ({"subject": f["subject"], "subject_id": f["subject_id"],
                          "subject_id_set": True} if f["subject"] is not None else {})
                self.update(dup[0]["id"], content,
                            scope=f["scope"], source_session=f["source_session"],
                            source_msg_id=f["source_msg_id"], **ident)
                updated += 1
                continue
            self.storage.add_memory(
                f["session_id"], content, f["kind"],
                vec.astype(np.float32).tobytes() if vec is not None else None,
                f["subject"], subject_id=f["subject_id"],
                source_session=f["source_session"], source_msg_id=f["source_msg_id"],
                scope=f["scope"])
            written += 1

        if retire_ids:
            self.storage.delete_memories(sorted(set(retire_ids)))
            logger.info("记忆取代：作废被推翻的旧条目 %d 条", len(set(retire_ids)))
        return {"written": written, "updated": updated, "dropped": dropped,
                "retired": len(set(retire_ids))}

    def update(self, memory_id: str, content: str | None = None,
               subject: str | None = None, kind: str | None = None,
               subject_id: str | None = None,
               subject_id_set: bool = False, scope: str | None = None,
               source_session: str | None = None,
               source_msg_id: str | None = None) -> bool:
        """编辑记忆（改内容会重新向量化），条目不存在返回 False。

        subject 传空串表示"不归属于某个人"。改 subject 时会重新解析稳定 id；只改正文不会动身份与来源。
        """
        old = self.storage.get_memory(memory_id)
        if not old:
            return False
        vec = None
        if content is not None:
            content = content.strip()
            if not content:
                raise ValueError("记忆内容不能为空")
            # 未启用 embedding 时清空旧向量，避免内容与向量不一致
            vec = self.embed(content).astype(np.float32) if self.enabled else b""
        if subject is not None and not subject_id_set:
            display, resolved = self.storage.resolve_subject(subject)
            if not resolved and subject_key(display) == subject_key(old.get("subject")):
                # 改的只是展示名写法/大小写且解析不出新 id：保留原身份，别把档案拆成两份
                resolved = old.get("subject_id") or None
            subject, subject_id = display, resolved
            subject_id_set = True
        elif (subject_id_set and not subject_id and subject is not None
              and subject_key(subject) == subject_key(old.get("subject"))):
            # 正文更新时解析不出 id，但归属名没变：沿用原身份
            subject_id = old.get("subject_id") or None
        self.storage.update_memory(
            memory_id,
            content=content,
            embedding=vec.tobytes() if isinstance(vec, np.ndarray) else vec,
            subject=subject,
            type_=kind,
            subject_id=subject_id,
            subject_id_set=subject_id_set,
            scope=scope,
            source_session=source_session,
            source_msg_id=source_msg_id,
        )
        return True