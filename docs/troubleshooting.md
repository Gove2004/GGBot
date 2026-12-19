# 故障排除

> 返回 [文档中心](index.md)。按症状查：先看日志与面板读数，再按下面各节定位。
> 正常行为与字段含义见 [参考手册](reference.md)；部署链路见 [运维与部署](ops.md)。

---

## 先看哪里

| 线索 | 位置 |
|---|---|
| 启动是否成功 | 控制台输出；`temp/logs/ggbot.log` 第一条应是 `GGBot v<版本> 启动` |
| 启动后的就绪信息 | `日志就绪` / `存储就绪` / `记忆就绪` / `LLM 就绪` / `识图就绪` / `工具就绪` / `Web 就绪` / `Bot 就绪` |
| 面板实时状态 | 仪表盘「在场状态 / 本次启动 / 运行环境」；侧栏左上角 GGBot 右侧的全局在线状态与顶栏待处理数 |
| 一条消息走到哪 | 日志里的 `收到` → `上下文` → `LLM 请求` → `发送`；失败会有 `发送失败` / `被动回复失败，降级主动发送` |
| 出站被拒原因 | 面板「会话」页的「最近出站」；或 `sends` 表 |
| 部署失败现场 | `systemctl status ggbot`、`journalctl -u ggbot -n 40`、`tail -40 temp/logs/ggbot.log` |

日志等级：面板「设置 → 上下文与积压 → 日志等级」或 `web.log_level`；临时可用 `main.py --log-level DEBUG`。

---

## 启动与依赖

### 启动直接退出，提示已有实例

```
[GGBot] 已有实例运行（pid=1234），请先停止它再启动。
```

原因：`db/.bot.lock` 单实例锁发现同目录已有存活进程。先停旧进程（`Ctrl+C`、`systemctl stop ggbot` 或 `kill <PID>`）；确认进程已死后锁文件还在，可手动删 `db/.bot.lock` 再启动。

### `ModuleNotFoundError` / 依赖版本不对

- 确认用的是项目 venv：Windows `.\.venv\Scripts\python.exe`，Linux/macOS `.venv/bin/python`。
- 重装依赖：`.\.venv\Scripts\python.exe -m pip install -r requirements.txt`。
- 启动脚本的依赖探测只认 `botpy, aiohttp, openai, fastapi, uvicorn, numpy, pysilk`；新增依赖时要同步补探测行，否则缺包也会被判“依赖齐全”。
- 旧版 FastAPI 会报 `APIRouter.__init__() got an unexpected keyword argument 'on_startup'` 一类错误——就是用了全局 Python，换回 `.venv`。

### `db/config.json` 不存在

首次启动会自动从 `db/config.example.json` 生成。也可以手动复制后再填：

```powershell
Copy-Item db\config.example.json db\config.json
```

至少填 `appid` / `appsecret` 与 `models.chat.base_url` / `api_key` / `model`。配置不完整时日志会给出对应警告，面板可能起得来但机器人不会响应。

### 面板拒绝启动

日志：

```
web.token 为空，但 web.host=0.0.0.0 不是本机回环地址：面板拒绝启动。
```

原因：空令牌时鉴权直接放行，只允许监听 `127.0.0.1` / `localhost` / `::1`。修复：填强随机 `web.token`，或把 `web.host` 改回 `127.0.0.1`。

### 端口被占用

`OSError: [WinError 10048]` / `Address already in use`：改 `web.port`，或终止占用端口的进程。机器人本体连 QQ 走 WebSocket，不需要对外入站端口。

### 测试超时或莫名失败

- 回归用例单例 120 秒超时；先单独跑那个文件看真实输出。
- 只认非零退出码与显式 `[FAIL]`；stderr 里的预期 Traceback 不算失败。
- 用全局 Python 跑测试也会遇到依赖/版本问题，统一 `.venv`。

---

## QQ 收发

### 能收到消息，但群里显示“服务异常，暂时无法响应”

本地日志可能没有 ERROR（平台 HTTP 200 但未投递）。逐项核对 [快速开始](quickstart.md#qq-平台侧配置要求发送失败的常见原因)：

1. 机器人已加入目标群；
2. 群主在 QQ 客户端打开「机器人主动在群聊内发言」（普通消息接话需要）；
3. 开放平台订阅了群@事件 `GROUP_AT_MESSAGE_CREATE`；
4. 消息里的 URL 已在后台「消息 URL 配置」登记；
5. 频控没超：群被动每条消息 5 分钟最多 5 次；群主动单群 20 条/分钟、1000 条/天。

### 离线被@不唤醒 / 认不出@

- 未订阅 @ 事件时，只能靠全量消息里的 `<@openid>` 与 `bot_openid` 精确比对。检查 `db/config.json → bot_openid` 是否为空；空且没订阅 @ 事件就认不出。
- 已订阅 @ 事件时，第一条 @ 事件会学习 `bot_openid`；@ 事件晚到会把库里那行的 `is_at` 补上，不会丢。
- 私聊不唤醒：看 `behavior.presence.wake_on_private`（窗口模式）或 `wake_on_c2c`（legacy）。

### 重复回复同一条消息

- 入站有内存 `_seen` + 数据库 `msg_id` 两级去重；重启后内存清空，靠库拦。
- 平台重推旧消息、且 `msg_id` 为空或库里没有时，会被当新消息。先看日志是否出现同一条两次 `收到`；若是两条不同 `msg_id`，属于平台侧重复推送。
- `@ 事件晚到，补 @ 标记` 是正常修复路径，不是重复回复。

### 发图 / 语音 / 表情失败

- 媒体来源只允许 `temp/` 与 `tool/emoji/` 的图片；越界路径会被拒绝。
- 本地文件走 base64 直传；超 10MB 改签名链接，需要 `storage.public_base_url`。
- 语音需要 `tool/media/audio/config.json → api_key` 且 `voice_ref.wav` 在位；表情需要 `tool/emoji/` 有可用图片。
- 被动发送失败会自动降级主动；日志 `被动回复失败，降级主动发送: …` 属于正常恢复，若同时出现 `群主需开启「机器人主动在群聊内发言」`，按上面 QQ 平台要求处理。

---

## Web 面板

### 一直停在登录页 / 401

- 令牌是 `db/config.json → web.token`，不是 QQ 凭据。
- 登录成功 Cookie 名是 `ggbot_panel`；浏览器禁用 Cookie、或反代改写了 Cookie 域，会一直 401。
- 用 `X-Token` 请求头也能访问 API，便于脚本排障。

### 登录 429「尝试过于频繁」

同一 IP 60 秒内失败 8 次会锁到窗口结束。等提示的秒数，或确认令牌后再试。`Retry-After` 头带等待秒数。

### API 429「请求过于频繁」

同一 IP 每 10 秒最多 240 次 API 请求。常见原因：多个标签页同时开着日志/日程自动刷新，或反代没有把真实 IP 分开。等几秒；公网部署时按需设 `web.trust_proxy=true` 让限流按 `X-Forwarded-For` 识别客户端。

### 写操作返回 403 `cross-origin request blocked`

非 GET 请求的 `Origin` 与 `Host` 不一致。通过反向代理访问时，确认代理转发 `Host` 与 `Origin`；不要从别的站点表单直接 POST。

### 页面空白、按钮没反应

- 浏览器控制台若有 CSP 报错：面板禁止内联脚本/样式，新增脚本必须放 `/static/js/` 并在 `index.html` 用外链引入。
- 某个页面拉不到数据：看 `GET /api/page/<name>` 是否 404「没有这一页」——该页没在 `ggbot/web/readers/__init__.py → PAGES` 注册。
- 工具页/表情页提示未启用：对应工具在面板「工具」页被关，或素材/密钥缺失（见下节）。

### 并入记忆失败 / 某批返回 409

面板「上下文」页「并入记忆」走后台任务，页面会轮询进度；若显示失败，`error` 会带具体原因（例如辅助模型 429 限流、embedding 接口失败）。429 限流由后端自动按 `Retry-After` / 15s 递增退避重试（最多 6 次）；仍失败就停在那批，已写进去的批次与游标不会回退，等限流窗口过去后重试即可，不会重复写。免费档在高频聊天时容易撞分钟级限流，建议错峰或升级模型额度。同步接口 `POST /api/context/archive` 同样在失败时返回 409。

### 日志页只看到最近一段

面板只读最近 2MB（`temp/logs/ggbot.log` 的尾部）。更早的看轮转文件；日志文件本身按 5MB × 5 轮转、跨重启追加。

---

## 模型、识图与记忆

### LLM 请求失败 / 一直不回复

- 看日志 `LLM 就绪` 的模型与地址是否是预期值；`models.chat` 三项缺一不可。
- 兼容性：请求固定非流式；`thinking` 只对支持的厂商发送；`reasoning_effort` / `top_k` / 惩罚项当前不透传。
- 频控或额度：日志会记录 HTTP 状态与错误摘要；面板「本次启动」能看到调用次数、tokens 用量与延迟。
- 主模型失败不会自动切 aux；aux 只跑记忆提炼/合并。

### 识图没生效 / 只有 `[图片]`

- `models.vision.enabled=false`，或 `base_url` / `api_key` / `model` 留空且未继承到可用的 chat 连接。
- 与 chat 同服务商时，`thinking` 默认固定 `disabled`（避免推理模型把 `max_tokens` 花在思考上）；需要显式开再填 `enabled`。
- 识图失败只记警告并保留 `[图片]` 占位，消息继续处理；看日志里的识图错误。
- 面板改识图参数大多热生效；`models.vision.timeout_sec` 标了“需重启”。

### 记忆检索变成关键词

`models.embedding` 的 `api_key` / `base_url` / `model` 任一为空，或 `enabled=false`，记忆与表情都退回关键词/二元组匹配，不请求外部服务。这是设计内降级，不是故障；要语义检索就补齐三项。

### 记忆越来越多

- 记忆没有容量上限，也不会自动遗忘/淡出；到期只认每条自己的 `expires_at`（过期条目不出现在检索里，面板仍可见并可手动删）。
- 写入与合并走持久化限速队列：`memory_jobs` 每 60 秒最多处理一条，避免打爆服务商 RPM。面板记忆页表头会显示「整理队列 N 条 / 失败 N 条 / 上次处理时间」，积压多时耐心等或检查日志里的 `记忆任务执行失败`。
- 条目多时相似合并阈值会自动放宽（0.95→0.80），每次合并调一次辅助模型综合成一条；可在面板点「合并相似」预览并登记任务，或 CLI `memory merge`。

### 记忆里出现同一个人两条档案

- 按 `subject_id` 收敛；同名不同 openid 不会并档。
- 数据库结构版本不符（旧数据没有 `subject_id` 或 `PRAGMA user_version` 落后）时先跑一次 `python deploy/migrate.py`（见 [运维与部署](ops.md)）。

---

## 日程与生活日记

### 日程到点没执行

- 巡检精度是 `tool/schedule/config.json → scan_interval_sec`（默认 15 秒）。
- 停机错过：一次性项超过 `miss_grace_sec` 直接置 `expired`，不补跑；周期项跳过没赶上的场次，继续往后排。
- 创建者等级被降到 0：这一场返回 `denied`，不再执行。
- 连着失败 `max_failures` 次会置 `failed`；面板改一次（清失败计数、回 `pending`）即可重新排上。
- 被主动频控拦下是 `blocked`，下一轮重试；不是永久失败。

### 面板里不能新建日程

设计如此：`when` / `repeat` 的解析只在 `tool/schedule/_rule.py`，面板与 CLI 只能查看、改时间与正文、取消与清理历史。新建在对话里让模型调 `schedule_add`。

### 预写日记没生成 / 睡觉时被吵

- `life.enabled=false` 时不会生成，也不会按日记判断睡眠。
- 生成发生在 0 点后第一次 tick；生成失败只记警告，不阻塞消息。
- 窗口模式的定时开窗会读当前日记块，睡眠时段不主动开窗；@ / 私聊 / 任务仍可叫醒。

---

## 部署与运维

### push 后 Actions 红叉 / 探活失败

按 [运维与部署](ops.md) 的顺序看：

1. `systemctl status ggbot`
2. `journalctl -u ggbot -n 40`
3. `tail -40 temp/logs/ggbot.log`

常见原因：`db/config.json` 没推全、`.venv` 损坏、端口被占、`web.enable=false` 但用端口探活（脚本已按配置判断，不需要改）、依赖安装失败。

### 部署后素材 / 表情 / 密钥没了

`rsync --delete` 只保护 `deploy/rsync-filter.txt` 里的条目。表情素材、`tool/media/audio/`、`tool/web/search_usage.json`、数据库与配置、迁移台账/备份都在排除清单里；服务器上手工放的其他文件会被清掉。换工具分类目录后由统一迁移 0003 在部署时搬数据与 `levels` 旧键（也可手动 `python deploy/migrate.py`）。

### 服务起来后 fd 用尽（`Errno 24`）

systemd unit 已带 `LimitNOFILE=65535`；确认 `/etc/systemd/system/ggbot.service` 是最新渲染结果（`deploy_server.sh` 会自动比对覆盖），否则重新部署或重跑 `install_service.sh`。

### Playwright 抓取不可用

浏览器兜底是可选依赖，故意不进 `requirements.txt`。需要时：

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
```

Linux 还要 `python -m playwright install-deps`。没装时工具会照实返回“未安装”，不会假装抓到。

---

## 仍然无法定位

1. 把 `web.log_level` 调到 `DEBUG`，复现一次。
2. 收集：启动版本行、`工具就绪`、复现时间段的日志、面板「运行环境」截图（模型名/路径不含密钥）。
3. 对照 [参考手册](reference.md) 的对应机制确认预期行为；确实与文档不符时，以代码为准并补文档/用例。
