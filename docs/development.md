# 开发指南

> 返回 [文档中心](index.md)。本地环境、启动、测试契约、代码分层、常见改动路径与提交规范。
> 部署到服务器不在本文，见 [运维与部署](ops.md)；新增 Tool 见 [Tool 开发](tool-development.md)。

---

## 本地环境

- Python 3.12+（`numpy==2.5.4` 只从 3.12 起提供轮子；本机与 CI 实测 3.13）。
- Windows、Linux、macOS 都可开发；命令示例以项目根为工作目录。
- 依赖必须装在项目自己的 `.venv` 里。全局解释器上的 FastAPI 版本可能过旧，`APIRouter(on_startup=…)` 这类写法会直接报错。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Linux / macOS：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

可选的浏览器抓取兜底（不装也能跑，遇到只回拦截页的站点会照实说没装）：

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
```

---

## 启动与调试

| 方式 | 命令 | 说明 |
|---|---|---|
| Windows 前台 | `start_windows.bat` | Ctrl+C 停止；脚本会探测依赖，缺了才装 |
| 直接运行 | `.\.venv\Scripts\python.exe main.py` | 日志等级取 `web.log_level` |
| 临时改日志等级 | `.\.venv\Scripts\python.exe main.py --log-level DEBUG` | 覆盖配置，不改文件 |
| 清理聊天数据 | `.\.venv\Scripts\python.exe main.py --reset-chat` | 清 messages / sessions / 出站记账，保留记忆与成员等级 |
| 重建数据库 | `.\.venv\Scripts\python.exe main.py --reset-db` | 先做数据库快照，再删库重建；成员等级也会清空 |
| Linux 后台 | `./start_linux.sh` | nohup 起进程，PID 打屏，`kill <PID>` 停止 |
| macOS 前台 | `bash start_mac.command` | 与 Windows 脚本同逻辑 |

- 进程带 `db/.bot.lock` 单实例锁：同一项目目录只允许一个进程，重复启动会打印已有 PID 并以退出码 2 结束。
- 首次启动若 `db/config.json` 不存在，会从 `db/config.example.json` 自动生成并继续启动；缺少 QQ 凭据不拦面板，可在「设置 → QQ 绑定」扫码写入后热连接。
- 面板默认 `http://127.0.0.1:11028`；`web.enable=false` 时不起面板，机器人照常收发。
- 日志写 `temp/logs/ggbot.log`（5MB × 5 轮转，跨重启追加），同时输出到 stderr。

---

## 代码分层

```
main.py                 组装：配置 → 存储 → LLM → 工具 → Presence → Web → QQ 网关
ggbot/
├── core/               业务核心
│   ├── config.py         配置加载 / 保存 / 热更新入口（再导出配置契约）
│   ├── config_schema.py  白名单、默认值补全、类型校验、脱敏键名（纯函数）
│   ├── config_resolve.py 模型角色与记忆参数派生
│   ├── auth.py           发送者等级 0–5、成员表、门槛常量
│   ├── storage.py        SQLite 入口：连接管理 + 各域 DAO 组合
│   ├── storage_meta.py   SCHEMA 与状态常量
│   ├── storage_dao/      按域拆的 mixin：sessions / messages / sends / actors / schedules / memories
│   ├── outbox.py         出站账本：被动锚点、主动频控、发送回执
│   ├── outbound.py       正文发送通道（不是 Tool）
│   ├── runtime_stats.py  本次启动内存统计
│   └── presence/         消息流主循环
│       ├── manager.py      装配 + 生命周期 + 面板快照
│       ├── window.py       窗口模式：全局在线窗口 + 会话队列
│       ├── state.py        legacy 模式：逐会话上下线与续期
│       ├── inbound.py      legacy 入站分流
│       ├── decision.py     发言决策与回合执行
│       ├── context.py      上下文组装
│       ├── archiver.py     满窗归档进记忆
│       ├── day_script.py   预写日记读取 / 生成 / 当前块
│       └── trigger.py      回合触发器
├── llm/                模型层：providers / models / llm / vision / memory/ 包 / tokens / usage / memory_types
├── prompts/            提示词文案常量（identity / schedule / context / memory / vision / tools）
├── qq/                 QQ 网关：bot / message / inbound / media / send / onboard / aesgcm / qrcode
├── cli/                运维 CLI 命令包
├── migrations/         一次性迁移系统与 versions/
├── util/               日志、文本规则、会话标签、媒体签名、时间等叶子工具
└── web/                控制面板：server / guards / security / panel / readers / resources / settings / qq_onboard + static/
tool/                   插件：base.py 基座 + _engine/ 执行器与循环 + <分类>/<模块>.py + 各自 config.json 与数据
tests/
├── regression/         离线回归（自动发现）
└── e2e/                Playwright 浏览器冒烟（手动 / CI 单独跑）
deploy/                 服务器部署脚本与 systemd 模板
```

> 分层边界、拆分约定与架构守卫见 [代码架构](architecture.md)；本树只作快速定位，模块拆分以该文档为准。

约定：

- **入站 → 分流 → 决策 → 出站**是一条链；出站账本只有 `Outbox` 一份，正文与媒体、回合内与回合外共用。
- **上下文组装只有 `context.py` 一处**；提示词文案只在 `ggbot/prompts/`，业务代码引用常量。
- **工具能力只在 `tool/`**；`ggbot/` 不直接实现工具业务。
- **状态常量与 SCHEMA 只在 `storage_meta.py`**；各 DAO 不复制表结构。
- **版本号只在 `ggbot/__init__.py`**；页面、CLI、启动日志都读同一份。

### 版本迭代与兼容

本项目不持续兼容旧版，每次迭代所需的转换只做一次性迁移：

- **运行期只认当前格式**：不在业务代码里保留双格式读取、旧字段回退、旧 import 路径 shim 或空壳兼容层；不为了“旧配置还能跑”在运行时分支里长期兜底。
- **破坏性变更配一次性迁移**：改了配置结构、数据表/数据含义或文件格式时，同一次提交里在 `ggbot/migrations/versions/` 新增一个迁移模块（`ID` 递增、`DESCRIPTION`、`apply(ctx)`），用统一入口执行：

  ```bash
  python deploy/migrate.py            # 执行待执行迁移
  python deploy/migrate.py --dry-run  # 只打印将做什么，不写盘
  python deploy/migrate.py status     # 已执行 / 待执行
  ```

  线上由 `deploy_server.sh` 在重启前自动调用，失败会中止部署。执行器负责：按 ID 顺序、`db/migrations.json` 台账去重、执行前备份配置与 SQLite 到 `db/backups/migrate-时间/`、互斥锁、校验已执行迁移未被改动。改表结构时同时把 `ggbot/core/storage_meta.py` 的 `DB_SCHEMA_VERSION` 加 1；迁移全量跑完后执行器会写 `PRAGMA user_version`，`Storage` 启动时版本不符直接拒绝并提示跑迁移。
- **迁移写法**：只改当前需要变的那一个版本；配置用 `ctx.read_json / save_json`（成功后原子落盘，dry-run 不写），数据库只做事务内改动或先备份再改；必须幂等、可 dry-run、只转换旧格式/旧默认，保留用户自己改过的值；新格式直接写结果，不留双格式读取。
- **不要改已发布的迁移**：台账会校验模块 checksum，改了就拒绝执行；需要修补时新增下一个 ID 的迁移。
- **删除时机**：线上与本地都确认执行完成后，可以随版本删除旧迁移模块（台账里保留 `[历史]` 记录即可）；新代码不引用它，也不把迁移逻辑带回启动路径。
- **无法自动迁移就明说**：检测到旧库/旧格式直接报错并给出迁移命令，不静默降级、不试着猜。
- **改动同步**：配置模板、`config.example.json`、白名单、面板字段、文档与回归测试同一次提交更新。

---

## 测试

### 离线回归

```powershell
.\.venv\Scripts\python.exe tests\run_regression.py
```

契约：

- 自动发现 `tests/regression/test_*.py`，按文件名排序逐个以子进程运行；每个用例单独超时 120 秒，超时即失败。
- 判定只看两件事：**退出码非 0**，或输出里出现显式 `[FAIL]`。预期异常打出的 Traceback 不算失败，避免误伤。
- 全部跑完打印 `PASS=<通过数> FAIL=<失败数>`；有失败时打印该用例最后 8 行输出。
- 用例在项目根执行，`PYTHONPATH` 自动加上项目根；不需要 pytest，也不依赖网络（需要外部服务的路径都走 stub / 本地临时库）。
- 拉起的临时库与临时目录不碰 `db/ggbot.db`：能用系统临时目录的用系统临时目录；历史遗留的固定夹具放在 `tests/regression/_*`（`.gitignore` 已忽略），用例结束用 `atexit` / `shutil.rmtree` 清掉，别把测试库留在仓库里。

### 浏览器冒烟（e2e）

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe tests\e2e\test_web_smoke.py
```

- **不在** `run_regression` 的自动发现范围（它在 `tests/e2e/`）。
- 脚本自己起临时 SQLite + 本机 uvicorn（随机端口），不碰线上数据。
- 覆盖：登录、侧栏「上下文」页（单页实时读数：系统提示词、工具、当前状态与日程、待处理输入与历史窗口）、记忆页只保留长期记忆台账（无上下文子视图）、会话页只列真实会话、390px 手机断点下列表 / 详情互斥与返回、会话详情翻页、无页面 JS 报错。
- 需要 Playwright 与 Chromium 已安装；CI 的 `test.yml` 单独跑这一项。

### 新增用例

- 回归用例放 `tests/regression/`，文件名 `test_<主题>.py`，直接 `if __name__ == "__main__":` 运行；失败时 `sys.exit(1)` 或打印 `[FAIL]`。
- 尽量锁行为而不是锁实现：例如“手机断点下列表隐藏”比“某个类名存在”更稳。
- 改部署脚本、配置模板、工具分类目录时，先跑 `test_deploy_scripts.py`、`test_config_drift.py`、`test_tool_layout.py` 这几项。

---

## 常见改动路径

| 想改什么 | 先看 | 通常还要同步 |
|---|---|---|
| 配置默认值 / 新增字段 | `db/config.example.json`、`ggbot/core/config_schema.py`、`ggbot/core/config_resolve.py` | 面板设置卡、`docs/reference.md`、`test_config_drift.py` |
| 可热更新字段 | `config_schema.py → ALLOWED_SETTINGS`（`config.py` 再导出） | 面板 `data-path`、`docs/reference.md` |
| 在场 / 窗口行为 | `presence/window.py` | `presence/manager.py` 的 `status()`、面板「在场与窗口」、`docs/reference.md` |
| legacy 作息 | `presence/state.py` / `inbound.py` | 只在 `behavior.presence.mode=legacy` 下生效，别和新窗口语义混写 |
| 上下文顺序 / 历史格式 | `presence/context.py`、`prompts/context.py` | `models.chat.context.*`、归档 `archiver.py`、`docs/reference.md` |
| 发言决策 / 工具循环 | `presence/decision.py`、`tool/_engine/runner.py` | 出站 `outbox.py`、`docs/reference.md` 的两条时间线 |
| QQ 扫码绑定 | `ggbot/qq/onboard.py`、`ggbot/web/qq_onboard.py` | `ggbot/web/static/js/qq_onboard.js`、`docs/web-panel.md` |
| 新增 / 修改 Tool | `tool/base.py`、同分类模块 | 见 [Tool 开发](tool-development.md) |
| 面板加页 / 改页 | `web/static/index.html`、`web/readers/`（`datasets.py` 的 loader 与 `__init__.py` 的 `PAGES`） | 见 [Web 面板](web-panel.md) 的加页约定 |
| 人设 / 提示词 | `ggbot/prompts/` | 面板「提示词」页只改 `models.chat.system_prompt`，其余内置提示词只读展示，内置默认仍在代码 |
| 日志格式 / 等级 | `ggbot/util/logging_setup.py` | 面板日志页、`docs/ops.md` 的日志形状 |
| 部署脚本 / 同步清单 | `deploy/` | `tests/regression/test_deploy_scripts.py`、`docs/ops.md` |
| 版本号 | `ggbot/__init__.py` | 不需要改页面模板（`{{VERSION}}` 由后端注入） |

---

## 提交规范

仓库现有的提交信息是中文，scope 用模块名，类型沿用常见前缀：

```
feat(web): 按页选择视图模式并保留独立上下文页
fix(presence): 作息循环自愈、同会话串行与失败锚点落账
perf(web): 面板读库线程化、sender_name 索引与请求超时
test: 回归超时兜底与 e2e 图片实检
docs: 同步模型解耦、统一配置与一次性迁移说明
```

约定：

- 一次提交只做一件事；文档与对应代码可以同一次提交，避免文档单独漂移。
- 提交前至少跑一遍离线回归；改前端再补一次 e2e。
- 不把 `db/config.json`、`tool/*/config.json`、数据库、日志、表情素材、音频提交进版本库（`.gitignore` 已挡）。
- 不主动 push；部署由 `git push origin master` 后的 GitHub Actions 接管。
- 发布时只改 `ggbot/__init__.py` 的 `__version__`，并同步 README / 文档里“写作时版本”的说明（如果有）。
