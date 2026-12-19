# 文档中心

> GGBot 文档总入口。当前版本以 `ggbot/__init__.py` 的 `__version__` 为准（写作时为 **26.12.19**）。
> 文档是代码的抄本：两者说法不一致时，以 `db/config.example.json`、`ggbot/core/config_schema.py` 和实际代码为准。

---

## 我想……

| 我想… | 看这里 |
|---|---|
| 从零装到能说话 | [快速开始](quickstart.md) |
| 查某个配置字段是什么意思 | [参考手册](reference.md) |
| 把机器人部署到云服务器 / 日常运维 | [运维与部署](ops.md) |
| 看懂 Web 控制面板、改前端 | [Web 面板](web-panel.md) |
| 改代码、跑测试、提交改动 | [开发指南](development.md) |
| 看懂分层、边界与模块拆分 | [代码架构](architecture.md) |
| 写一个新的 Tool 插件 | [Tool 开发](tool-development.md) |
| 出故障了，按症状排查 | [故障排除](troubleshooting.md) |
| 知道某个行为**为什么**这么定 | [设计取舍](../MEMORY.md) |
| 追溯历史缺陷与修复 | [历史审查](../REVIEW.md) |
| 看还没落地的设计稿 | [上线驱动 + 预写日记 v5.4](ai-system-v5.md) · [日程模块设计稿](schedule-module-design.md) |

---

## 文档职责边界

同一件事只在一份文档里展开，其余地方只留一句指路，避免多份抄本各自过期。

| 文档 | 只回答 | 不负责 |
|---|---|---|
| [README](../README.md) | 这是什么、六大模块、文档地图、最短启动命令 | 字段细节与排障 |
| [quickstart](quickstart.md) | 第一次安装、配置文件怎么填、启动、QQ 平台侧要求 | 完整字段表（指向 reference） |
| [reference](reference.md) | 配置全字段、行为参数、消息形态、工具清单、权限、记忆、架构、目录 | 操作步骤与排障流程 |
| [ops](ops.md) | 云服务器部署、systemd、日志、CLI、发布后验证 | 本机开发环境搭建 |
| [web-panel](web-panel.md) | 按页视图模式、十个侧栏页面（记忆含两个子视图）、登录与安全、HTTP API、前端文件结构与加页约定 | 后端业务逻辑 |
| [development](development.md) | 本地环境、启动、测试契约、代码分层、常见改动路径、提交规范 | 部署细节（指向 ops） |
| [architecture](architecture.md) | 分层依赖、关键边界、模块拆分约定与架构守卫 | 字段细节与部署步骤 |
| [tool-development](tool-development.md) | Tool 基座、字段、发现机制、配置、权限、`ctx`、发送、示例与检查清单 | 工具的业务背景（指向 reference） |
| [troubleshooting](troubleshooting.md) | 症状 → 排查 → 修复 | 正常运行时的完整说明 |
| [MEMORY](../MEMORY.md) | 已定过的设计取舍与踩坑原因 | 当前字段表 |
| [REVIEW](../REVIEW.md) | 2026-11 的审查快照与已修复项 | 当前实现 |

> `ai-system-v5.md` 与 `schedule-module-design.md` 是**设计稿**，不是现状说明。落地后的行为以 [reference](reference.md) 与代码为准。

---

## 三条常用阅读路径

1. **第一次部署**：[快速开始](quickstart.md) → [QQ 平台侧要求](quickstart.md#qq-平台侧配置要求发送失败的常见原因) → [故障排除](troubleshooting.md)
2. **改行为 / 改代码**：[参考手册](reference.md) 的关键行为与目录 → [开发指南](development.md) → [Tool 开发](tool-development.md)（如果新增能力）
3. **线上出问题**：[运维与部署](ops.md) 的日志与探活 → [故障排除](troubleshooting.md) → [参考手册](reference.md) 对应机制

---

## 一分钟上手

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
start_windows.bat
```

Linux：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./start_linux.sh
```

macOS：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
bash start_mac.command
```

首次启动若 `db/config.json` 不存在，会从 `db/config.example.json` 自动生成；填好 `models.chat` 三项即可先起面板，QQ 凭据在面板「设置 → QQ 绑定」扫码写入（或手填 `appid` / `appsecret`）。面板默认在 `http://127.0.0.1:11028`，登录令牌是 `db/config.json → web.token`。

---

## 写作约定

新增或修改文档时按这几条来，能让下一轮维护少踩坑：

1. **版本号只有一个来源**：`ggbot/__init__.py → __version__`。文档里可以写“写作时是多少”，但不要把它当成核对依据；启动日志、面板标题与 CLI 都读同一份。
2. **命令统一在项目根执行**。Windows 一律写 `.\.venv\Scripts\python.exe`；Linux / macOS 写 `.venv/bin/python`。不要用全局 `python`——依赖装在 venv 里，全局解释器常常是旧版 FastAPI。
3. **配置字段以模板和代码为准**：字段表先看 `db/config.example.json`，默认值、热更新白名单与校验再看 `ggbot/core/config_schema.py`（读写入口仍是 `ggbot/core/config.py`）。文档里的 JSON 是带注释的抄本，不是第二份配置。
4. **行为以代码为准**。写“现在怎么跑”之前，先看对应模块；只有明确标注“设计稿”的文档才允许写未实现的内容。
5. **改行为就改文档**：同一次提交里更新对应段落与链接；链接一律用相对路径，不写本机绝对路径。
6. **密钥不入文档**：不写真实 `api_key`、`appsecret`、`web.token`、服务器地址或 SSH 私钥；示例统一用占位值。
7. **数字尽量少写死**：工具数量、测试脚本数量、页面数量这类会变的东西，优先写“当前代码是……”或直接指向启动日志 / 面板读数；必须写时，在改动处一并更新。
8. **不为旧版留运行期兼容**：只认当前数据/配置格式；破坏性变更在 `ggbot/migrations/versions/` 加一次性迁移、用 `python deploy/migrate.py` 执行（见 [开发指南](development.md#版本迭代与兼容)），跑完可随版本删掉旧迁移模块。
