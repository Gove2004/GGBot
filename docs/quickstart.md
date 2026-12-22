# 快速开始

> 返回 [文档中心](index.md) · [README](../README.md)。从零安装、填配置、启动，并完成 QQ 平台侧设置。
> 字段全表看 [参考手册](reference.md)；面板操作看 [Web 面板](web-panel.md)。

---

## 快速部署

### 1. 准备

- Python 3.12+（`numpy==2.5.4` 只从 3.12 起提供轮子；实测 3.13）
- QQ 开放平台机器人：可在首次启动后通过面板「设置 → QQ 绑定」用手机 QQ 扫码获取 `AppID` / `AppSecret`，也可以提前手动填写；平台侧需订阅群@、单聊等事件（见「QQ 平台侧配置要求」）

### 2. 安装依赖

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Linux 用 `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`。

抓取的浏览器兜底是可选的，不装在清单里：`pip install playwright` → `python -m playwright install chromium` → `python -m playwright install-deps`（Linux 上装 Chromium 需要的系统共享库）。浏览器本体几百 MB，不装则遇到只回拦截页的站点会照实说没装。

### 3. 全局配置

首次启动时若 `db/config.json` 不存在，会自动从 `db/config.example.json` 生成一份模板配置并继续启动，不会因为没有 QQ 凭据拦住面板；也可以手动复制：

```powershell
Copy-Item db\config.example.json db\config.json
```

启动后在面板「设置 → QQ 绑定」点「扫码绑定」，用手机 QQ 扫码并确认机器人（推荐选「创建新机器人」，选已有机器人会重新下发 AppSecret，旧部署可能失效）；绑定成功后凭据自动写入 `appid` / `appsecret` 并清空旧 `bot_openid`，进程内热重连 QQ 网关，无需重启。也可以继续手动编辑 `db/config.json`。

| 配置 | 必填 | 说明 |
| --- | --- | --- |
| `appid` / `appsecret` | 可扫码 | QQ 机器人凭据；面板「设置 → QQ 绑定」扫码写入后可自动连接，也支持手填 |
| `models.chat.base_url` / `.api_key` / `.model` | 是 | 主聊天模型：任意 OpenAI 兼容服务；模型需支持 function calling |
| `models.chat.system_prompt` | 否 | 人设整段（系统提示词）；留空 = 用 `ggbot/prompts/identity.py` 里的内置默认。日常改它不用碰配置文件：面板「提示词」页读写就是这个键 |
| `models.aux.*` | 否 | 辅助模型，只承担记忆提炼与记忆合并；`enabled=false` 或字段全空时跟随 `models.chat`（空字段各自继承），配置不完整按未启用处理 |
| `models.embedding.base_url` / `.api_key` / `.model` | 否 | 任意 OpenAI 兼容 `/embeddings`；缺任一项或 `enabled=false` 时记忆自动改用关键词检索，不影响启动 |
| `memory.inject` | 否 | 每轮按本轮内容自动注入几条相关记忆（默认 true）；弱模型不主动调 `memory_search`，靠固定注入补上 |
| `memory.reconcile` | 否 | worker 写入前的 LLM 取代判定开关（默认 false，弱模型只追加+去重）；开着才判 new/update/drop/retire。记忆无上限/无遗忘扫描，不再有 `max_memories` / `forget_after_days` / `sweep_every_writes` |
| `memory.merge` | 否 | 后台 LLM 相似合并开关（默认 true）；worker 启动扫一次，之后写入/改写/作废成功时按 10 分钟限频扫描（启动即扫不受限），把相似簇不断综合成一条（记忆写入即永久，靠合并模糊化） |
| `models.vision.base_url` / `.api_key` / `.model` | 否 | 任意支持图片输入的 OpenAI 兼容多模态模型；留空沿用 `models.chat` 三项（同厂商直接可用），`enabled=false` 时图片只保留 `[图片]` 占位 |
| `web.token` | 建议 | 面板登录令牌；公网部署请改成强随机字符串。留空时面板只允许监听 `127.0.0.1`，绑定 `0.0.0.0` 等对外地址会直接拒绝启动 |
| `permissions.default_level` | 否 | 未登记发送者的默认等级（默认 1：陌生人只能聊天，L2 工具要显式提级）；成员等级只在面板「用户」页手动设置，没有配置侧引导 |
| `storage.public_base_url` | 否 | 仅超过 10MB 的本地媒体回退签名链接时需要 |
| `storage.message_retention_days` | 否 | 消息保留天数（默认 0=关闭）；只清理**各会话归档游标之前、已归档且非待处理**的消息，未归档与积压永不删除。保留清理由主循环独立的每小时周期任务执行，不受 `archive_enabled=false` 影响 |
| `storage.max_messages` | 否 | 消息条数上限（默认 0=关闭）；与天数同时配置时取并集，同样只动已归档、非待处理的消息 |
| `behavior.presence.wake_interval_min` / `online_window_min` / `online_extend_per_turn_min` / `online_max_min` | 否 | 离线时最多每 60 分钟尝试开窗；初始开窗 1 分钟，每完成一次会话回复 +1 分钟，单次封顶 60 分钟 |
| `behavior.presence.session_turn_gap_min_sec` / `session_turn_gap_max_sec` / `max_unread_per_turn` / `stale_min` / `reply_gate_enabled` / `wake_on_private` | 否 | 会话之间 5–10 秒轮转、每轮默认最多读 30 条（0 = 不限，交给上下文预算）、超过 120 分钟的旧消息与纯表情/收尾语不打扰模型、私聊立即开窗 |
| `models.chat.context.history_slide_ratio` | 否 | 历史滑窗比例（模板 0.5，当前窗口按条数截断）；其余 context 键见参考手册 |

四个模型角色（chat / aux / vision / embedding）都不绑定厂商：DeepSeek、OpenAI、通义、SiliconFlow、自建网关等只要兼容 OpenAI 接口，改对应 `base_url` / `api_key` / `model` 即可。`models.chat.request.thinking` 是 DeepSeek 扩展，不支持的厂商留空（不发该字段）。

识图默认复用 `models.chat` 的连接与模型；如果聊天模型本身不支持图片输入，在 `models.vision.model` 里单独填多模态模型（DeepSeek 用 `deepseek-flash`）。收到图片时先由该模型生成一句描述，原文替换为 `[图片]（描述）` 入库再交给聊天模型，因此历史里能像普通文本一样检索；识图 tokens 单独计入日志和启动统计。四个角色的连接字段在面板「设置 → 模型接入」里改（api_key 只写不读，保存后不显示明文），连接参数需重启；行为字段仍热更新：`models.vision.*`（除 `base_url` / `api_key` / `provider`）保存即生效，识图的模型、提示词、字数、max_tokens 每次识别现读，启动时关着的识图被面板打开后自动补建连接——只有 `models.vision.timeout_sec`（建连时固定）在面板上标了「需重启」。

### 4. Tool 配置与素材

- 各工具的 `config.json`（在工具自己的数据目录下）在首次运行时按代码里的 `default_config` 自动生成，新增字段自动补齐；模板见同目录 `config.example.json`。
- 含密钥的工具配置（MiMo key、SMTP 授权码、元宝搜索 key）不入库；邮件收件人白名单、语音克隆、表情限流、搜索服务等可在 Web「工具」页或直接改配置文件（面板工具页没有逐工具的参数编辑）。
- **调用门槛**：每个工具的默认门槛写在代码里（`min_level`），可在该工具数据目录的 `config.json → levels` 按工具名单独覆盖（1–6，6 = 永久锁）；共享配置的工具共用分类目录（表情三件套共用 `tool/emoji/`、日程共用 `tool/schedule/`、键值共用 `tool/kvdb/`、联网共用 `tool/web/`、语音用 `tool/media/audio/`），无共享配置的工具在首次启停/配置时才按工具名落 `tool/<工具名>/config.json`。发送者等级在 Web「用户」页设置，工具启停与门槛在「工具」页。详见 [参考手册](reference.md) 的「权限与工具门槛」。
- 可选素材与凭据不入库。**部署时就定好的东西缺失 = 工具未启用**（不进下发列表）：语音克隆要 MiMo `api_key` 且 `tool/media/audio/voice_ref.wav` 在位，联网搜索要 `tool/web/config.json → api_key`（元宝搜索控制台的「服务 API KEY」，`sk-` 开头）。**会随聊天长大的素材不做下发条件**：仓库自带 64 张初始表情（在 `tool/emoji/stickers/`，文件名就是描述兜底），`send_emoji` 默认就有图可挑；继续加图直接放 `tool/emoji/`（一个统一库，不分内置/收藏），手动放进去的图只有文件名兜底描述，挑图质量差，在面板「表情包」页点开补一句描述，或用 `save_emoji` 让识图自动写。

### 5. 启动

```powershell
start_windows.bat              # Windows 前台（Ctrl+C 停止）
# 或直接运行（日志等级取配置 web.log_level）：
.\.venv\Scripts\python.exe main.py
# Linux 后台：
./start_linux.sh
# macOS 前台（双击即可，或）：
bash start_mac.command
```

三个脚本行为一致：缺 `.venv` 就建（macOS/Linux 还在基础解释器被升级掉、venv 软链接失效时重建），都用 `import botpy, aiohttp, openai, httpx, fastapi, uvicorn, numpy, pysilk` 探测依赖，缺了才 `pip install -r requirements.txt`，都带 `--log-level DEBUG`。加依赖时这行探测要同步补模块名，否则环境缺包也会被判定"依赖齐全"，直到跑到对应工具才报错（`requirements.txt` 顶部有同样的提醒；探测模块名与 `requirements.txt` 一一对应，由 `tests/regression/test_deploy_scripts.py` 盯着）。只有 `start_linux.sh` 是后台：`nohup` 起进程、PID 打屏、`kill <PID>` 停止，控制台输出**每次启动覆盖**写入 `temp/logs/stdout.log`（只当启动失败的兜底，留档的一直是 `ggbot.log`）。`start_linux.sh` / `start_mac.command` 在版本库里带可执行位（Linux 上直接 `./start_linux.sh` 就能起），`deploy/` 下的脚本按 `bash deploy/xxx.sh` 调用、不需要可执行位；shell 脚本与 rsync 排除清单都钉成 LF 检出（`core.autocrlf=true` 的机器上也不会变成 CRLF——这两份文件都是给服务器上的 bash / rsync 读的）。

启动后：QQ gateway 连接成功 → 消息只入库 → @ / 私聊 / 任务到点 / 唤醒间隔到了才开在线窗口（默认初始 1 分钟，每完成一次会话回复 +1 分钟，最长 60 分钟；窗口内每 5–10 秒挑一个会话处理，每轮最多读 `behavior.presence.max_unread_per_turn` 条，默认 30，0=不限）→ 模型决定接不接话。

Web 面板：`http://127.0.0.1:11028`（首次访问输入 `db/config.json → web.token`；登录后写入 HttpOnly + SameSite=Strict Cookie，令牌不落 localStorage/URL）。面板不再强制三栏：仪表盘、日志、记忆、表情包、提示词、设置、用户、工具单页铺开，只有会话、日程用列表 + 详情分栏；手机（≤ 900px）单页自然滚动，分栏页走侧栏 → 列表 → 详情三级钻取。详见 [Web 面板](web-panel.md)。

跑测试与运维 CLI 也统一用项目 venv：

```powershell
.\.venv\Scripts\python.exe tests\run_regression.py
.\.venv\Scripts\python.exe -m ggbot.cli stats
```

---

## QQ 平台侧配置要求（发送失败的常见原因）

代码能**收**到群全量消息 ≠ 机器人能**发**消息。以下为 QQ 开放平台侧硬性要求，缺任一项都会出现「群里显示：该机器人的服务异常，暂时无法响应」而本地日志无 ERROR（HTTP 200 但未投递）：

1. **机器人必须已加入目标群**（未认证开发者仅能添加自己是群主/管理员身份的群；机器人进群能力在管理后台/客户端添加）
2. **群主需在 QQ 客户端打开【机器人主动在群聊内发言】**——2026-06-22 起主动推送能力全量开放；未打开则普通消息（没@机器人）的接话会失败，@/私聊的被动回复不受影响
3. **开放平台需订阅群@事件（`GROUP_AT_MESSAGE_CREATE`）**：未订阅则@本机器人的消息不推该事件（只有群全量流），此时只能靠全量消息里的 `<@openid>` 精确比对认@，需自己在 config 填 `bot_openid`（代码只从 @ 事件学，不再从全量消息猜）
4. 被动回复（@ 消息）依赖前置事件 ID `event_id`（代码已随消息事件透传）
5. 频控硬限制：群被动消息每条消息 5 分钟内最多回复 5 次；群主动消息单群 20 条/分钟、1000 条/天（本地默认再限 20 次/分钟，每日不限）
6. 消息内容含 URL 需在 q.qq.com 后台「开发设置 → 消息URL配置」预先配置，否则发送失败
