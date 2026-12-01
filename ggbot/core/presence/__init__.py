"""Presence 包：机器人「什么时候在场、说什么、怎么说」。

拆成四段，各管一件事（装配见 manager.py）：
- state.py —— 在线作息：一个会话什么时候上线、这一轮在线多久、回了一句话之后延到什么时候；
- inbound.py —— 入站编排：权限、入库、上下线、离线积压只读、在线窗口聚合；
- context.py —— 上下文组装：静态人设 + 历史窗口（带时间/群/用户标签）+ 本轮消息；记忆由工具查；
- decision.py —— 发言决策：这一轮说不说、走被动回复还是主动发送、说完记什么账。

历史归档（archiver.py）挂在满窗之后，默认人设（defaults.py）是给面板「人设」页兜底的原文。

v5.4 默认是全局上线窗口（`behavior.presence.mode=window`）：普通消息只入库，
@ / 私聊 / 任务到点 / 每 60 分钟才开窗；窗口内按 P0/P1/P2 排队、每 5-10 秒处理一个会话。
旧配置缺 `mode` 时仍走会话级作息（legacy），方便回退。
"""

from ggbot.core.presence.defaults import SYSTEM_TEMPLATE
from ggbot.core.presence.manager import PresenceManager

__all__ = ["PresenceManager", "SYSTEM_TEMPLATE"]
