"""进程内运行统计：本次启动以来的会话、消息、工具与 LLM 用量。

只做内存累加（重启归零），供 Web 面板与日志展示；不落库，避免和持久化统计混淆。
"""

from __future__ import annotations

import threading
import time


class RuntimeStats:
    def __init__(self) -> None:
        self.started_at = time.time()
        self.last_activity_ts = self.started_at
        self._lock = threading.Lock()
        self._sessions: set[str] = set()
        self.received = 0
        self.sent = 0
        self.tool_calls = 0
        self.llm_calls = 0
        self.vision_calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.cached_tokens = 0
        self.llm_total_ms = 0
        self.llm_timed_calls = 0
        self.llm_last_ms: int | None = None
        self.llm_max_ms = 0
        self.llm_failures = 0
        self.send_failures = 0
        self.memory_queue_pending = 0
        self.waiting = 0

    def _touch(self) -> None:
        self.last_activity_ts = time.time()

    def inbound(self, session_id: str | None) -> None:
        with self._lock:
            self.received += 1
            if session_id:
                self._sessions.add(session_id)
            self._touch()

    def outbound(self) -> None:
        with self._lock:
            self.sent += 1
            self._touch()

    def llm_failed(self) -> None:
        """一次逻辑 LLM 调用最终失败（不可重试或重试耗尽），按调用计一次。"""
        with self._lock:
            self.llm_failures += 1
            self._touch()

    def send_failed(self) -> None:
        with self._lock:
            self.send_failures += 1
            self._touch()

    def set_backlog(self, *, memory_queue_pending: int | None = None,
                    waiting: int | None = None) -> None:
        """DB 侧积压读数由 shell 快照写入，供 runtime.snapshot 与其他指标一起展示。"""
        with self._lock:
            if memory_queue_pending is not None:
                self.memory_queue_pending = max(0, int(memory_queue_pending))
            if waiting is not None:
                self.waiting = max(0, int(waiting))

    def tool(self) -> None:
        with self._lock:
            self.tool_calls += 1
            self._touch()

    def llm(self, prompt: int | None, completion: int | None,
            cached: int | None, vision: bool = False,
            elapsed_ms: int | None = None) -> None:
        with self._lock:
            self.llm_calls += 1
            if vision:
                self.vision_calls += 1
            self.prompt_tokens += max(0, int(prompt or 0))
            self.completion_tokens += max(0, int(completion or 0))
            self.cached_tokens += max(0, int(cached or 0))
            if elapsed_ms is not None:
                ms = max(0, int(elapsed_ms))
                self.llm_total_ms += ms
                self.llm_timed_calls += 1
                self.llm_last_ms = ms
                self.llm_max_ms = max(self.llm_max_ms, ms)
            self._touch()

    def snapshot(self) -> dict:
        with self._lock:
            tokens = self.prompt_tokens + self.completion_tokens
            avg_ms = (round(self.llm_total_ms / self.llm_timed_calls)
                      if self.llm_timed_calls else None)
            return {
                "started_at": int(self.started_at),
                "last_activity_ts": int(self.last_activity_ts),
                "uptime_sec": int(time.time() - self.started_at),
                "sessions": len(self._sessions),
                "received": self.received,
                "sent": self.sent,
                "tool_calls": self.tool_calls,
                "llm_calls": self.llm_calls,
                "vision_calls": self.vision_calls,
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "cached_tokens": self.cached_tokens,
                "tokens": tokens,
                "llm_avg_ms": avg_ms,
                "llm_last_ms": self.llm_last_ms,
                "llm_max_ms": self.llm_max_ms if self.llm_timed_calls else None,
                "llm_failures": self.llm_failures,
                "send_failures": self.send_failures,
                "memory_queue_pending": self.memory_queue_pending,
                "waiting": self.waiting,
            }


runtime = RuntimeStats()