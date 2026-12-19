<img src="ggbot/web/static/img/ggbot.png" alt="GGBot" width="88">

# GGBot — QQ 群聊机器人

基于官方 QQ 开放平台 api-v2（qq-botpy 1.2.1）+ 任意 OpenAI 兼容的 LLM 服务（function calling）+ 可选的 OpenAI 兼容向量服务（不配置时记忆自动降级为关键词检索）的群聊机器人。项目不绑定具体厂商：换 `base_url` / `model` / `api_key` 即可切换。

**六大模块：**
1. **消息收发网关**（`ggbot/qq/bot.py`）— 群@/单聊事件接收、归一化、去重，富媒体附件落地 `temp/`
2. **AI 请求装置与模型层**（`ggbot/llm/` + `ggbot/prompts/`）— 每个模型角色一个 provider（`providers.py`）：主聊天、辅助聊天（记忆提炼/合并）、识图、向量；`models.py` 统一解析 `config.json → models`，`llm.py` / `vision.py` / `memory/` 只负责重试、记忆与记账；提示词文案集中在 `ggbot/prompts/`，业务代码只引用常量
3. **Tool 插件系统**（`tool/base.py` + `tool/_engine/` + `tool/<分类>/`）— 一切皆 Tool：按能力域分包的 toolset 自包含代码/配置/数据，启动时自动发现并动态挂载进上下文
4. **消息流 / 上下文组织 / 持久化记忆**（`ggbot/core/presence/` 包 + `ggbot/core/outbox.py` / `outbound.py` + `ggbot/core/storage.py` + `ggbot/llm/memory/` 包）— 入站分流、在线窗口、发言决策、上下文组装、满窗归档各是一个模块，出站（能不能发、以什么身份发、发完记什么账）只有一处
5. **权限系统**（`ggbot/core/auth.py` + `tool/base.py` + `tool/admin/`）— 发送者等级 0–5、Tool 调用门槛 1–6；启用的工具一律下发给模型，门槛只在执行期校验，越权直接失败返回；归属者可在对话里用 `admin_manage` 按昵称/4 位 id 授权
6. **Web 控制面板**（`ggbot/web/`）— FastAPI + 原生前端，深色/浅色双主题（可切，没选过就跟随系统），四组导航共 11 页：**现场**（仪表盘、日志）、**对话**（会话、日程、上下文）、**知识**（记忆、表情包、人设）、**配置**（设置、用户、工具）。视图按页面职责选择：仪表盘、日志、上下文、记忆、表情包、人设、设置、用户、工具单页铺开，只有会话、日程用列表 + 详情分栏；手机（≤ 900px）单页自然滚动，分栏页走侧栏 → 列表 → 详情三级钻取。仪表盘看在线窗口与本次启动读数，日志是全宽的等级门槛 + 先筛后截等宽控制台，会话页只列真实聊天会话（查看原始消息、附件、最近出站，可清空或删除），上下文页按当前库与配置现算一份实时上下文（系统提示词、工具、当前状态与日程、待处理输入与历史窗口；每 5 秒刷新，不保存请求历史），记忆页顶部两个子视图是长期记忆平铺台账（浏览、检索、编辑、删除、合并相似与限速队列状态）与同一份实时上下文，日程是今天时间线 + 待触发/周期任务，表情包可浏览、改描述、删除，人设页编辑系统提示词，设置页八组配置热更新（含「QQ 绑定」扫码连接），用户页管理已有成员等级，工具页按分类启停与改门槛。面板以浏览监控与配置运维为主，不提供上传图、添加成员、新增记忆等录入入口。详见 [Web 面板](docs/web-panel.md)。

> 根 README 只做索引：怎么装、怎么运维、字段是什么意思，分别落在下面几份文档里。
> 当前版本 **26.12.19**（唯一来源是 `ggbot/__init__.py`，页面、CLI 与部署探活都读这一份）。

## 快速启动

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
start_windows.bat
```

Linux 用 `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && ./start_linux.sh`；macOS 用 `bash start_mac.command`。首次启动会从 `db/config.example.json` 生成 `db/config.json`，先填好 `models.chat` 三项即可起面板；QQ 凭据可在面板「设置 → QQ 绑定」扫码写入并热连接，也可以手填 `appid` / `appsecret`。面板默认 `http://127.0.0.1:11028`，令牌是 `web.token`。

## 文档地图

| 文档 | 内容 | 什么时候看 |
|---|---|---|
| [文档中心](docs/index.md) | 按「我想…」导航、文档职责边界、写作约定 | 第一次找文档 |
| [快速开始](docs/quickstart.md) | 准备、安装依赖、配置文件、启动、QQ 平台侧要求 | 从零装到能说话 |
| [参考手册](docs/reference.md) | 配置全字段、关键行为、消息形态、Tool 管理、权限门槛、记忆、架构、目录 | 查字段/机制/动代码之前 |
| [代码架构](docs/architecture.md) | 分层依赖、关键边界、模块拆分约定与架构守卫 | 要动目录结构或新增模块时 |
| [运维与部署](docs/ops.md) | 云服务器自动部署、日志与 Web 面板、运维 CLI、回归验证、已知限制 | 机器人已经在跑 |
| [Web 面板](docs/web-panel.md) | 按页视图模式、手机分场景钻取、十一个侧栏页面、实时上下文、登录与安全、HTTP API、加页约定 | 用面板或改前端 |
| [开发指南](docs/development.md) | 本地环境、启动、测试契约、代码分层、常见改动路径、提交规范 | 改代码之前 |
| [Tool 开发](docs/tool-development.md) | 基座、字段、发现机制、配置、权限、`ctx`、发送、示例与检查清单 | 新增一个工具能力 |
| [故障排除](docs/troubleshooting.md) | 启动/依赖、QQ 收发、面板、模型/识图/记忆、日程、部署 | 出问题先查这里 |
| [历史审查](REVIEW.md) | 2026-11 的深度审查快照与已修复项说明 | 想追溯旧缺陷 |
| [设计取舍](MEMORY.md) | 已经定过的行为取舍与踩坑原因 | 改行为之前 |
| [上线驱动 v5.4 设计稿](docs/ai-system-v5.md) | 窗口模式与预写日记的设计稿 | 想理解设计来源（现状以参考手册为准） |
| [日程模块设计稿](docs/schedule-module-design.md) | 日程与预写日记合并的设计稿 | 同上 |

> Ctrl-F 定位：搜字段名（`proactive_per_minute`、`min_score`、`schedule_add`……）或小节名，都能在对应文档里落到那一段。
