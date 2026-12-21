"""Presence 包：机器人「什么时候在场、说什么、怎么说」。

各管一件事（装配见 manager.py）：
- window.py —— 在场编排：入站分流、全局在线窗口、会话队列与任务队列（唯一调度模型）；
- trigger.py —— 统一触发：一批消息 / 一条日程都先变成一份 TurnTrigger；
- context.py —— 上下文组装：静态人设 + 历史窗口（会话/用户标签）+ 本轮消息；记忆由工具查；
- decision.py —— 发言决策：这一轮说不说、走被动回复还是主动发送、说完记什么账。

历史归档（archiver.py）挂在满窗之后，预写日记（day_script.py）供窗口判断作息，
默认人设来自 `ggbot/prompts/identity.py`。

普通消息只入库，@ / 私聊 / 喊名 / 任务到点 / 每 60 分钟才开窗；窗口内按 P0/P1/P2
排队、每 5-10 秒处理一个会话，每完成一次回复续期一次（封顶 online_max_min）。
"""

from ggbot.core.presence.manager import PresenceManager
from ggbot.prompts.identity import SYSTEM_TEMPLATE

__all__ = ["PresenceManager", "SYSTEM_TEMPLATE"]