# 代码架构

GGBot 按「组合根 → 入口适配 → 领域核心 → 基础工具」单向分层。依赖只能向下，越界由 `tests/regression/test_architecture.py` 静态拦截。

## 分层

| 层 | 位置 | 职责 | 允许依赖 |
|---|---|---|---|
| 基础 | `ggbot/paths.py`、`ggbot/util/` | 路径常量、文本/会话/媒体/日志纯工具 | 只依赖标准库与第三方库 |
| 配置契约 | `ggbot/core/config_schema.py`、`ggbot/core/config_resolve.py` | 白名单、模型字段、默认值补全、类型校验、派生参数解析（纯函数） | core / prompts |
| 领域核心 | `ggbot/core/` | `config.py` 加载保存；`storage_meta.py` schema 与 `storage_dao/*` 分域 DAO；`storage.py` 装配；`outbound` / `outbox` 出站账本；`presence/` 入站、作息、上下文、决策、归档 | core / util / prompts / paths |
| 模型与记忆 | `ggbot/llm/`、`ggbot/prompts/` | `llm.py` 主客户端与辅助任务；`providers.py` 供应商适配；`memory/` 记忆子系统；prompts 纯文案 | core（纯数据）/ prompts / util |
| 入口适配 | `ggbot/qq/`、`ggbot/web/`、`ggbot/cli/` | QQ 收发与扫码绑定、Web 面板读写、运维 CLI | core / llm / util / 自身子包 |
| 插件 | `tool/` | 各能力域工具放在 `tool/<category>/`；`tool/_engine/executor.py` 与 `runner.py` 为执行器与循环内部实现；`tool/base.py` 注册表 | core / llm / prompts / util |
| 组合根 | `main.py` | 读配置、建对象、注入依赖、起停后台任务（含记忆队列 worker） | 全部 |

## 关键边界

- `core` 不认识 `tool`、`web`、`qq`、`llm`：模型循环通过注入的 `executor.run_turn` 调用（`presence/decision.py` 不再导入 `tool.agent_loop`）。
- `llm` 不认识 `web` / `qq` / `tool` / `presence`：记忆子系统只依赖 `storage` 与注入的 `cfg` / `llm`。
- `util` 不认识任何业务层：路径根在 `ggbot/paths.py`，不反向导入 `core.config`。
- `web` 不直接碰 `qq`；需要运行中对象时一律通过 `Panel`（`web/panel.py`）这只把手，路由文件不穿透 presence 内部结构。
- `qq` 不依赖 `web` / `tool`：入站归一化、附件落地、出站发送各自独立。

## 模块拆分约定

- 单文件不超过 500 行；按变化原因拆，不按行数硬切。
- 保留旧导入面用门面文件再导出（如 `web/guards.py`、`tool/schedule/schedule.py`、`ggbot/llm/memory/__init__.py`），实现放子模块。
- 配置契约、校验与派生（`config_schema.py` / `config_resolve.py`）和读写（`config.py`）分离；面板与测试共用同一份契约。
- 存储访问按表域放 `core/storage_dao/`，`core/storage.py` 只负责连接、meta、事务与装配。
- Web 读数按 `readers/` 子包（`query` / `sessions` / `context` / `logs` / `datasets`），写接口按 `resources/` 子包（`shell` / `emojis` / `schedules` / `memories`）；「会话」页只给真实会话；侧栏「上下文」页与记忆页「上下文」子视图共用 `/api/page/context`，由 `ContextBuilder.live_snapshot()` 按当前全局历史窗口与待处理消息现算一份实时上下文（系统提示词/工具/当前状态与日程/messages），**不保存每次请求的快照**，也不是跨会话历史时间线；系统会话与全局聚合不作为会话详情暴露；安全原语在 `security.py`，`guards.py` 只做再导出；`panel.py` 是路由接触运行对象的唯一入口；QQ 扫码接口独立在 `web/qq_onboard.py`，通过 `Panel.onboard` 调 `ggbot/qq/onboard.py`，web 不直接导入 qq。新页面在 `readers/__init__.py` 的 `PAGES` 与 `readers/` 下对应子模块增加 loader。
- 记忆子系统 `ggbot/llm/memory/`：`rules.py` 纯规则、`retrieval.py` 嵌入与检索、`write.py` 写入与取代判定、`merge.py` 相似簇与 LLM 合并、`queue.py` 限速 worker、`panel.py` 展示读数、`store.py` 组合门面。
- QQ 网关 `ggbot/qq/`：`bot.py` 只留生命周期与事件入口；`message.py` 纯解析、`inbound.py` 入站、`media.py` 附件、`send.py` 出站、`onboard.py` 官方扫码绑定协议与轮询、`aesgcm.py` 纯 Python AES-256-GCM 解密、`qrcode.py` 二维码 SVG 生成。
- 工具引擎 `tool/_engine/` 以 `_` 开头，插件自动发现会跳过它；新增工具域只建 `tool/<category>/<module>.py` 导出 `get_tools(rt)`。
- CLI 按命令域拆在 `ggbot/cli/`（`system` / `memory` / `schedules` / `parser` / `__main__`）。

## 守卫

`tests/regression/test_architecture.py` 每次回归检查：

1. 各层禁止的导入前缀（反向依赖直接失败）；
2. 生产模块单文件行数不超过 500。