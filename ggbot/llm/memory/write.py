"""记忆写入：取代判定、去重、入队与单条落库。

运行期统一走 `commit` 入队；后台 worker 通过 `_commit_now` 每次处理一条。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

import numpy as np

from ggbot.core.storage_meta import (
    MEMORY_SCOPE_GLOBAL, subject_key,
)
from ggbot.llm.memory_types import kind_of

from .rules import (
    CANDIDATE_K, CANDIDATE_SCORE, DEDUP_SCORE, SUBJECT_POOL, TS_FMT,
    bigrams, default_scope, is_expired, normalize_expires, subject_matches,
)

logger = logging.getLogger("ggbot.memory")


class WriteMixin:
    def _nearest(self, vec: np.ndarray, kind: str, subject: str | None,
                 session_id: str | None, min_score: float,
                 rows: list[dict] | None = None,
                 subject_id: str | None = None) -> tuple[dict, float] | None:
        """同类同归属里最相似的一条（写入去重用）。

        profile 按稳定 id 跨群归并；同名但 id 不同的两条永远不合并。匿名事件仍按会话隔离去重。
        """
        if subject is None and session_id is None:
            return None
        qn = float(np.linalg.norm(vec))
        best: tuple[dict, float] | None = None
        pool = rows if rows is not None else self.storage.get_all_memories()
        need = max(min_score, DEDUP_SCORE) if kind == "profile" else min_score
        for m in pool:
            if (m.get("type") or "profile") != kind:
                continue
            if kind == "event" and session_id:
                msid = m.get("source_session") or m.get("session_id")
                if msid != session_id:
                    continue
            if subject is None:
                if (m.get("session_id") or None) != (session_id or None):
                    continue
                if m.get("subject"):
                    continue
            elif not subject_matches(subject_id, subject, m):
                continue
            blob = m.get("embedding")
            if not blob:
                continue
            sim = self._score(vec, qn, np.frombuffer(blob, dtype=np.float32))
            if sim >= need and (best is None or sim > best[1]):
                best = (m, sim)
        return best

    def _text_near(self, content: str, kind: str, subject: str | None,
                   session_id: str | None, rows: list[dict],
                   thr: float, subject_id: str | None = None) -> tuple[dict, float] | None:
        """关键词模式下的"同一条"判定：同作用域同类同归属里 bigram 包含度 ≥ thr 的最相似一条。

        没配向量时原来写入完全不去重、合并直接跳过，重复只增不减；包含度用较小集合做分母，
        "小明喜欢喝奶茶" 与 "小明喜欢喝奶茶，尤其冰的" 算同一条的新说法。归属同样先看稳定 id。
        """
        grams = bigrams(content)
        if not grams:
            return None
        best: tuple[dict, float] | None = None
        for m in rows:
            if (m.get("type") or "profile") != kind:
                continue
            if kind == "event" and session_id:
                msid = m.get("source_session") or m.get("session_id")
                if msid != session_id:
                    continue
            if subject is None:
                if (m.get("session_id") or None) != (session_id or None):
                    continue
                if m.get("subject"):
                    continue
            elif not subject_matches(subject_id, subject, m):
                continue
            g = bigrams(m.get("content") or "")
            if not g:
                continue
            sim = len(grams & g) / min(len(grams), len(g))
            if sim >= thr and (best is None or sim > best[1]):
                best = (m, sim)
        return best

    # ---------- 写入 ----------

    def add(self, content: str, kind: str = "profile",
            session_id: str | None = None, subject: str | None = None,
            expires_at: str | None = None, source_msg_id: str | None = None,
            scope: str | None = None) -> str:
        """直写一条记忆（低层同步接口，不走队列与取代判定）：同类同归属里余弦 ≥0.95 视为同一条，改写而不是新增。

        subject 里有 `#id` 会解析成稳定 subject_id；同名不同 id 不会互相改写。
        运行期写入统一走 `commit` 入队，本方法留给内部构造与测试。
        """
        kind = kind_of(kind)
        display, subject_id = self.storage.resolve_subject(subject, session_id)
        content = (content or "").strip()
        expires_at = normalize_expires(expires_at)
        scope = MEMORY_SCOPE_GLOBAL if kind == "profile" else (
            scope or default_scope(kind, session_id))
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
                session_id, content, kind, None, display, expires_at,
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
            session_id, content, kind, vec.tobytes(), display, expires_at,
            subject_id=subject_id, source_session=session_id,
            source_msg_id=source_msg_id, scope=scope)

    def _candidates(self, fact: dict, vec, rows: list[dict]) -> list[dict]:
        """一条新事实的相关旧条目：整本台账里的向量近邻 + 同一个人最近的档案/事件。

        同 subject 按时间倒序取：档案是滚动更新的，拿库序前几条会把旧状态送给模型、
        最新那条反而看不到，于是"新说法改写旧说法"改不到点子上，重复越攒越多。
        """
        subject = fact.get("subject")
        subject_id = fact.get("subject_id")
        same_subject = sorted(
            (r for r in rows if subject and subject_matches(subject_id, subject, r)),
            key=lambda r: r.get("ts") or "", reverse=True)[:SUBJECT_POOL]
        if vec is not None:
            qn = float(np.linalg.norm(vec))
            scored = []
            for m in rows:
                if not m.get("embedding"):
                    continue
                sim = self._score(vec, qn, np.frombuffer(m["embedding"], dtype=np.float32))
                if sim >= CANDIDATE_SCORE:
                    scored.append((sim, m))
            scored.sort(key=lambda x: -x[0])
            near = [m for _, m in scored[:CANDIDATE_K]]
        else:
            near = [m for _, m in self._keyword_scores(fact["content"], rows)[:CANDIDATE_K]]
        seen, out = set(), []
        for m in same_subject + near:
            if m["id"] not in seen:
                seen.add(m["id"])
                out.append(m)
        return out

    def _reconcile(self, facts: list[dict], pools: list[list[dict]]) -> dict[int, dict] | None:
        """一批一次判定：把新事实与各自看到的旧条目交给 LLM，回来一套处置。"""
        if self.llm is None:
            return None
        olds: dict[int, dict] = {}
        number_of: dict[str, int] = {}
        for pool in pools:
            for m in pool:
                if m["id"] not in number_of:
                    n = len(olds) + 1
                    olds[n] = m
                    number_of[m["id"]] = n
        if not olds:
            return None
        items = [{"i": i + 1, "content": f["content"], "kind": f["kind"],
                  "subject": f.get("subject") or ""}
                 for i, f in enumerate(facts)]
        old_items = [{"n": n, "content": o["content"], "kind": o.get("type") or "profile",
                      "subject": o.get("subject") or ""} for n, o in sorted(olds.items())]
        try:
            verdicts = self.llm.reconcile_memories(items, old_items)
        except Exception as e:  # noqa: BLE001
            logger.warning("记忆取代判定失败，退回直写: %s", e)
            return None
        out: dict[int, dict] = {}
        for v in verdicts:
            if not isinstance(v, dict):
                continue
            try:
                i = int(v.get("i")) - 1
            except (TypeError, ValueError):
                continue
            if not 0 <= i < len(facts):
                continue
            # target 是模型给的旧条目编号：非数字（"abc"、true、"旧1"）一律当没给，
            # 不能把 int() 的 ValueError 抛到外面——那会让这条记忆彻底写不进去。
            try:
                target = int(v.get("target")) if v.get("target") not in (None, "") else None
            except (TypeError, ValueError):
                target = None
            retire = []
            for n in v.get("retire") or []:
                try:
                    if int(n) in olds:
                        retire.append(olds[int(n)]["id"])
                except (TypeError, ValueError):
                    continue
            out[i] = {
                "action": str(v.get("action") or "new"),
                "target_id": olds[target]["id"] if target in olds else None,
                "content": str(v.get("content") or "").strip(),
                "retire": retire,
            }
        return out

    def _prepare_facts(self, facts: list[dict], session_id: str | None = None) -> list[dict]:
        prepared: list[dict] = []
        for f in facts:
            content = str(f.get("content") or "").strip()
            if not content:
                continue
            kind = kind_of(f.get("kind"))
            try:
                expires = normalize_expires(f.get("expires_at"))
            except ValueError as e:
                # 模型顺手编的日期不该拖垮整批写入：丢掉这个到期时间，其余照常落库
                logger.warning("记忆到期时间不合规，按不过期处理: %s", e)
                expires = None
            if not expires and f.get("expires_in_days"):
                try:
                    days = int(f["expires_in_days"])
                except (TypeError, ValueError):
                    days = 0
                if days > 0:
                    expires = (datetime.now() + timedelta(days=days)).strftime(TS_FMT)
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
                "scope": (MEMORY_SCOPE_GLOBAL if kind == "profile" else
                          (f.get("scope") or default_scope(kind, source_session))),
                "expires_at": expires,
            })
        return prepared

    def commit(self, facts: list[dict], session_id: str | None = None) -> dict:
        """把一批新记忆记进限速队列；真正的写入（取代判定 + 落库）由 worker 每分钟处理一条。

        facts 每项 {content, kind, subject, expires_at}。返回 queued 为本次入队条数，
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
        now = datetime.now()
        rows = [r for r in self.storage.get_all_memories() if not is_expired(r, now)]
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
                if f["subject"]:
                    same = subject_matches(f["subject_id"], f["subject"], row)
                    if not same and not f["subject_id"] and not row.get("subject_id"):
                        # 旧数据没有稳定 id：显式作废仍允许按同名，但必须同来源会话，
                        # 否则 A 群的小明会把 B 群另一个小明的旧条目作废
                        same = ((f["subject"] == (row.get("subject") or ""))
                                and (row.get("source_session") or row.get("session_id"))
                                == (f["source_session"] or f["session_id"]))
                    if same:
                        retire_ids.append(rid)
                elif (row.get("source_session") or row.get("session_id")) == (
                        f["source_session"] or f["session_id"]):
                    retire_ids.append(rid)
                else:
                    logger.warning("记忆作废目标身份不匹配，忽略: %s", rid)
            target_id = v.get("target_id")
            target_row = rows_by_id.get(target_id) if target_id else None
            # 模型偶尔会把 update 指到向量相近的另一个人身上：身份对不上就绝不允许改写
            if target_row:
                fid = f["subject_id"] or None
                tid = target_row.get("subject_id") or None
                if fid or tid:
                    same_person = (fid == tid)
                elif f["kind"] == "profile":
                    # 两边都没有稳定 id：只有同来源会话的同名档案才允许改写，别群同名的人不能碰
                    same_person = ((f["subject"] or "") == (target_row.get("subject") or "")
                                   and (target_row.get("source_session")
                                        or target_row.get("session_id"))
                                   == (f["source_session"] or f["session_id"]))
                else:
                    # event 候选池已按来源会话筛过，同类同会话即可
                    same_person = True
                if not same_person:
                    logger.warning(
                        "记忆取代目标身份不匹配，改按新增写入: subject_id=%s/%s · 来源会话=%s/%s",
                        fid, tid, f["source_session"] or f["session_id"],
                        target_row.get("source_session") or target_row.get("session_id"))
                    target_id = None
            content = v.get("content") or f["content"]
            if action == "drop":
                dropped += 1
                continue
            if action == "update" and target_id:
                # 改写必须把新事实的归属与到期一起带过去：只换正文会留下旧条目的
                # subject/到期，改完仍按旧截止日期被清掉，或继续挂在别人名下。
                # 但“新事实没提到期”不等于“取消到期”：只有真的给了新日期才覆盖，
                # 否则保留旧截止时间，避免补充内容把还有效的约束提前清掉。
                extra = {"expires_at": f["expires_at"]} if f["expires_at"] else {}
                ident = ({"subject": f["subject"], "subject_id": f["subject_id"],
                          "subject_id_set": True} if f["subject"] is not None else {})
                self.update(target_id, content,
                            scope=f["scope"], source_session=f["source_session"],
                            source_msg_id=f["source_msg_id"], **ident, **extra)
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
                extra = {"expires_at": f["expires_at"]} if f["expires_at"] else {}
                ident = ({"subject": f["subject"], "subject_id": f["subject_id"],
                          "subject_id_set": True} if f["subject"] is not None else {})
                self.update(dup[0]["id"], content,
                            scope=f["scope"], source_session=f["source_session"],
                            source_msg_id=f["source_msg_id"], **ident, **extra)
                updated += 1
                continue
            self.storage.add_memory(
                f["session_id"], content, f["kind"],
                vec.astype(np.float32).tobytes() if vec is not None else None,
                f["subject"], f["expires_at"], subject_id=f["subject_id"],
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
               expires_at: str | None = None, subject_id: str | None = None,
               subject_id_set: bool = False, scope: str | None = None,
               source_session: str | None = None,
               source_msg_id: str | None = None) -> bool:
        """编辑记忆（改内容会重新向量化），条目不存在返回 False。

        expires_at 传空串表示"取消到期"；subject 传空串表示"不归属于某个人"。
        改 subject 时会重新解析稳定 id；只改正文不会动身份与来源。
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
        # None = 不动到期时间；给了值就归一，清空要保留成假值（""）传给存储层
        if expires_at is not None:
            expires_at = normalize_expires(expires_at) or ""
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
            expires_at=expires_at,
            subject_id=subject_id,
            subject_id_set=subject_id_set,
            scope=scope,
            source_session=source_session,
            source_msg_id=source_msg_id,
        )
        return True