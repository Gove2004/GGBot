"""记忆限速队列 worker：持久化节奏、单条处理与后台线程生命周期。"""

from __future__ import annotations

import json
import logging
import threading
import time

from .rules import (
    MERGE_SCAN_INTERVAL_SEC, META_LAST_WORK, META_MERGE_SCAN,
    WORK_INTERVAL_SEC, WORK_MAX_ATTEMPTS,
)

logger = logging.getLogger("ggbot.memory")


class QueueMixin:
    def queue_stats(self) -> dict:
        stats = self.storage.memory_job_stats()
        raw = self.storage.get_meta(META_LAST_WORK)
        last_at = None
        try:
            last_at = int(float(raw)) if raw else None
        except (TypeError, ValueError):
            last_at = None
        return {
            "pending": int(stats.get("pending", 0)),
            "failed": int(stats.get("failed", 0)),
            "last_at": last_at,
            "interval_sec": WORK_INTERVAL_SEC,
        }

    def _worker_lock(self) -> threading.Lock:
        lock = getattr(self, "_work_lock", None)
        if lock is None:
            lock = self._work_lock = threading.Lock()
        return lock

    def _scan_similar_merges(self, now: float | None = None,
                             force: bool = False) -> dict | None:
        """相似合并扫描降频：默认两次扫描至少隔 MERGE_SCAN_INTERVAL_SEC（10 分钟），
        启动时 force 扫一次。返回 None 表示本次限频跳过。"""
        ts = float(time.time() if now is None else now)
        if not force:
            raw = self.storage.get_meta(META_MERGE_SCAN)
            try:
                last = float(raw) if raw else 0.0
            except (TypeError, ValueError):
                last = 0.0
            if last and 0 <= ts - last < MERGE_SCAN_INTERVAL_SEC:
                return None
        out = self.enqueue_similar_merges()
        self.storage.set_meta(META_MERGE_SCAN, str(ts))
        return out

    def run_due(self, now: float | None = None) -> dict | None:
        """若距离上次处理已满 60 秒且队列有待办，处理队首一条；否则返回 None。"""
        with self._worker_lock():
            if self.storage.memory_job_pending_count() <= 0:
                return None
            ts = float(time.time() if now is None else now)
            raw = self.storage.get_meta(META_LAST_WORK)
            try:
                last = float(raw) if raw else 0.0
            except (TypeError, ValueError):
                last = 0.0
            if last and 0 <= ts - last < WORK_INTERVAL_SEC:
                return None
            job = self.storage.next_memory_job()
            if not job:
                return None
            self.storage.set_meta(META_LAST_WORK, str(ts))
            job_id = int(job["id"])
            kind = str(job.get("kind") or "")
            attempts = int(job.get("attempts") or 0)
            try:
                payload = json.loads(job.get("payload") or "{}")
                if kind == "write":
                    res = self._commit_now([payload])
                    self.storage.update_memory_job(job_id, "done", attempts, None)
                    pending = self.storage.memory_job_pending_count()
                    logger.info(
                        "记忆队列写入：新增 %d · 改写 %d · 不写 %d · 作废 %d（队列剩 %d）",
                        res["written"], res["updated"], res["dropped"], res["retired"], pending)
                    if res["written"] or res["updated"] or res["retired"]:
                        try:
                            out = self._scan_similar_merges(now=ts)
                            if out and out.get("queued"):
                                logger.info("记忆相似合并扫描：发现 %d 组，新入队 %d 组",
                                            out.get("groups", 0), out.get("queued", 0))
                        except Exception as e:  # noqa: BLE001
                            logger.warning("记忆相似合并扫描失败: %s", e)
                    res.update({"kind": "write", "job_id": job_id, "status": "done"})
                    return res
                if kind == "merge":
                    if not self.m.get("merge", True):
                        self.storage.update_memory_job(job_id, "skipped", attempts, "相似合并已停用")
                        return {"kind": "merge", "job_id": job_id, "status": "skipped",
                                "merged": 0, "reduced": 0}
                    res = self._merge_cluster_job(payload)
                    status = str(res.pop("status", "done"))
                    if status == "skipped":
                        self.storage.update_memory_job(
                            job_id, "skipped", attempts, str(res.get("reason") or ""))
                        logger.info("记忆合并跳过: %s", res.get("reason") or "")
                    else:
                        self.storage.update_memory_job(job_id, "done", attempts, None)
                    res.update({"kind": "merge", "job_id": job_id, "status": status})
                    return res
                raise RuntimeError(f"未知记忆任务类型: {kind}")
            except Exception as e:  # noqa: BLE001
                attempts += 1
                status = "failed" if attempts >= WORK_MAX_ATTEMPTS else "pending"
                self.storage.update_memory_job(job_id, status, attempts, str(e)[:300])
                logger.warning("记忆任务执行失败（%s #%d 第 %d 次）: %s",
                               kind or "?", job_id, attempts, e)
                return {"kind": kind, "job_id": job_id, "status": status,
                        "attempts": attempts, "error": str(e)}

    def start_worker(self, scan_on_start: bool = True) -> None:
        """启动后台线程：启动时扫描一次相似合并，之后每秒检查、每 60 秒最多处理一条。"""
        thread = getattr(self, "_worker_thread", None)
        if thread is not None and thread.is_alive():
            return
        stop = getattr(self, "_worker_stop", None)
        if stop is None:
            stop = self._worker_stop = threading.Event()
        stop.clear()

        def loop() -> None:
            if scan_on_start:
                try:
                    out = self._scan_similar_merges(force=True)
                    if out and out.get("queued"):
                        logger.info("记忆相似合并扫描：发现 %d 组，新入队 %d 组",
                                    out.get("groups", 0), out.get("queued", 0))
                except Exception as e:  # noqa: BLE001
                    logger.warning("记忆相似合并扫描失败: %s", e)
            while not stop.wait(1.0):
                try:
                    self.run_due()
                except Exception as e:  # noqa: BLE001
                    logger.warning("记忆队列 worker 异常: %s", e)

        self._worker_thread = threading.Thread(
            target=loop, name="ggbot-memory-worker", daemon=True)
        self._worker_thread.start()
        logger.info("记忆队列 worker 已启动（每 %d 秒最多处理一条）", WORK_INTERVAL_SEC)

    def stop_worker(self, timeout: float = 5.0) -> None:
        stop = getattr(self, "_worker_stop", None)
        thread = getattr(self, "_worker_thread", None)
        if stop is not None:
            stop.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._worker_thread = None