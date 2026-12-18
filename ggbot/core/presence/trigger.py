"""统一触发：让模型开口的入口都先变成一份 TurnTrigger。

之前有三条并列入口（process_batch / reply_now / run_schedule），每条各自拿锁、开回合、
算权限、落账；任务（日程到点）还绕开了在线窗口的队列直接抢一轮。现在收成一处：

- 触发来源只决定「trigger 长什么样」：一批消息、一条日程，或者以后加别的；
- 调度层（window 的会话队列 / legacy 的 per-session 状态机）只负责决定「什么时候提交」；
- 回合执行（加锁 → outbox.open_turn → 组上下文 → agent_loop → 落账）只有
  TurnDecider.run 一条路径，返回同一个 TurnStatus。

这样新增触发源不用再抄一遍 open_turn / commit_turn / finish_backlog，也不会出现
两条路径的记账口径对不上。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class TurnKind(StrEnum):
    MESSAGES = "messages"
    SCHEDULE = "schedule"


class TurnStatus(StrEnum):
    """一场回合的结果。字符串值沿用旧 run_schedule 的返回值，面板/日志/巡检都按它判断。"""

    SENT = "sent"        # 真发出去了（正文或媒体都算）
    SILENCE = "silence"  # 跑完了但模型选择不说
    BLOCKED = "blocked"  # 出站被拦（锚点用尽且主动闸门拦下），这一场什么都没做
    ERROR = "error"      # 生成失败或工具报错，由调用方记失败
    DENIED = "denied"    # 权限主体已降为禁止，这轮跑不了


@dataclass(frozen=True)
class TurnTrigger:
    """一次会话回合的触发描述。"""

    kind: TurnKind
    sid: str
    msgs: list[dict] = field(default_factory=list)
    schedule: dict | None = None
    reason: str = "batch"  # 触发来源的标注：batch / wake / task ...

    @property
    def msg_ids(self) -> list[str]:
        return [m["msg_id"] for m in self.msgs if m.get("msg_id")]

    @classmethod
    def for_messages(cls, msgs: list[dict], *, reason: str = "batch") -> "TurnTrigger":
        sid = (msgs[-1].get("session_id") or "") if msgs else ""
        return cls(kind=TurnKind.MESSAGES, sid=sid, msgs=list(msgs), reason=reason)

    @classmethod
    def for_schedule(cls, sid: str, schedule: dict) -> "TurnTrigger":
        sid = sid or str(schedule.get("session_id") or "")
        return cls(kind=TurnKind.SCHEDULE, sid=sid, schedule=schedule, reason="task")