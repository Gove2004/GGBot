"""Tool 执行器与 agent 循环（对外门面）。

一切能力都是 Tool：插件按能力域放在项目根 tool/{core,admin,memory,media,emoji,life,schedule,kvdb,web,email}/，
启动时自动发现并按配置挂载 schema。每个 toolset 目录自包含代码、config.json 与持久化数据。
每个 Tool 带 min_level 门槛：全部启用的工具都下发给模型（不按等级裁剪），执行器按实际发送者校验，权限不足直接失败。
回合语义：模型只有一条说话通道——回复正文，由 ggbot.core.outbound 逐行拆成消息发出（正文不是工具，模型无从调用）；
媒体、沉默等才走工具（send_emoji / send_voice / silence …），silence 主动不接话。

实现按职责拆开：executor.py 只管调用执行，runner.py 只管循环，base.py 管注册表与运行时。
"""

from __future__ import annotations

from tool.base import Tool, ToolRegistry, ToolRuntime
from tool._engine import NO_REPLY, ToolExecutor, agent_loop

__all__ = ["ToolExecutor", "ToolRuntime", "ToolRegistry", "Tool", "agent_loop", "NO_REPLY"]