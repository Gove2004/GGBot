# 参考手册

> 返回 [文档中心](index.md) · [README](../README.md)。配置全字段、行为参数、消息形态、Tool、权限、记忆、架构与目录。
> 操作步骤看 [快速开始](quickstart.md) / [运维与部署](ops.md)；面板看 [Web 面板](web-panel.md)。

---

## 配置（db/config.json 全字段）

```json
{
  "appid": "...", "appsecret": "...",
  "bot_openid": "",                    // 机器人 openid：第一条群@事件送达时自动学（只认 robot 开头的 id），也可手工填；全量消息靠它精确比对认@
  "models": {
    "chat": {
      "provider": "openai",
      "base_url": "https://你的服务商/v1", "api_key": "...", "model": "模型名",
      "system_prompt": "",               // 人设整段；留空用代码里的内置默认，面板「提示词」页可改
      "request": { "thinking": "", "temperature": 1.0, "top_p": 1.0,
                   "max_tokens": 2048, "stop": [] },
      "context": { "max_history_messages": 1024, "history_slide_ratio": 0.5,
                   "token_budget": 128000,
                   "archive_overflow_messages": 512, "archive_batch_messages": 64,
                   "archive_interval_sec": 60, "archive_enabled": true }
    },
    "aux": { "enabled": true, "provider": "openai", "base_url": "", "api_key": "",
             "model": "", "request": {} },   // 空字段继承 chat；只跑记忆提炼与合并
    "vision": { "enabled": true, "provider": "openai", "base_url": "", "api_key": "", "model": "",
                "thinking": "",
                "prompt": "简单描述一下图片内容：主体、场景和画面里的关键文字，一两句话，不要客套。",
                "max_chars": 240, "max_tokens": 200, "timeout_sec": 30 },
    "embedding": { "enabled": true, "provider": "", "base_url": "", "api_key": "",
                   "model": "", "batch_size": 32 }
  },
  "memory": { "reconcile": false, "merge": true, "inject": true },
  "behavior": {
    "presence": { "wake_interval_min": 60,
                  "online_window_min": 1, "online_extend_per_turn_min": 1,
                  "online_max_min": 60,
                  "session_turn_gap_min_sec": 5, "session_turn_gap_max_sec": 10,
                  "max_unread_per_turn": 30,
                  "wake_on_at_message": true, "wake_on_private": true, "wake_on_name": true,
                  "reply_gate_enabled": true, "stale_min": 120,
                  "proactive_enabled": true, "proactive_per_minute": 20,
                  "proactive_per_day": 0,
                  "self_names": "童心然,然然" },
    "backlog": { "max_scan_messages": 256, "online_max_messages": 50 },
    "reply": { "segment_gap_sec": 2, "debounce_sec": 5, "debounce_max_sec": 10 }
  },
  "permissions": { "default_level": 1 },
  "storage": { "temp_dir": "temp", "db_path": "db/ggbot.db", "public_base_url": "",
               "temp_ttl_hours": 24, "download_video": false,
               "message_retention_days": 0, "max_messages": 0 },
  "web": { "enable": true, "host": "127.0.0.1", "port": 11028, "token": "<面板令牌>",
           "cookie_secure": false, "trust_proxy": false, "log_level": "DEBUG" }
}
```

> 这份就是 `db/config.example.json` 加上注释；两处说法不一致时以模板和代码里的默认值为准。
> `behavior.presence` 只有一套语义（按会话独立的在线窗口）：分钟键 `wake_interval_min` / `online_window_min` / `online_extend_per_turn_min` / `online_max_min`、轮转键 `session_turn_gap_min_sec` / `session_turn_gap_max_sec` / `max_unread_per_turn` 与闸门键 `reply_gate_enabled` / `stale_min` / `wake_on_private` / `wake_on_at_message` / `wake_on_name`。旧版逐会话作息（`mode` / `start_online` / `online_duration_sec` / `offline_interval_sec` / `renew_*` / `wake_on_c2c`）已整体移除，存量配置里残留的这些键不再被读。
>
> `proactive_*` 三项（允许主动发送 / 每分钟 / 每日上限）默认开、20 次/分钟、每日 0（不限）；`self_names`（她认得的名字，默认「童心然,然然」，喊全名或「然然」都认）/ `wake_on_name`（默认开）两项同样模板与面板都已带；旧配置缺这些键时启动自动回填默认值。
>
> `models.chat.context.history_slide_ratio`（模板 0.5）是历史滑窗比例的预留键，当前窗口按 `max_history_messages` 条数截断，不按比例压缩；历史消息统一为 `昵称|消息`（按会话独立，不带会话字段与 #id，不注入时间前缀，不再有格式开关）。AI 每日日程自我编排（预写日记 / `life` 配置段 / `day_script` / `diary_*` 工具）已整体移除，存量 `life` 段与 `kind='plan'` 日程由迁移 `0007_remove_life_plan` 清理；用户-facing 的任务/提醒日程（`kind='task'`）保留。

请求参数按所用服务商的支持情况填写（`models.chat.request`，`models.aux.request` 浅合并覆盖）：`temperature` / `top_p` / `max_tokens` / `stop` 原样透传；`thinking`（`enabled` / `disabled`）按服务商映射：Agnes（`agnes-*` 模型或 `agnes-ai.cn` 端点）发 `chat_template_kwargs.enable_thinking`，其余 OpenAI 兼容网关经 `extra_body` 发 `thinking.type`，不支持的厂商留空即可。`reasoning_effort`、`top_k`、`presence_penalty`、`frequency_penalty` 当前不透传；请求固定非流式。`base_url` 是否带 `/v1` 取决于服务商。

费用估计系统已移除：配置里不再有 `pricing` 段（旧键由一次性迁移 `0004_remove_pricing` 删除），DEBUG 日志与面板只按服务商返回的 `usage` 记录实际 token 与缓存命中（OpenAI 兼容字段 `prompt_tokens_details.cached_tokens`）；`prompt_tokens` 缺失时才退回本地估算，缓存字段缺失时命中显示 `-` 而不是 0。识图请求同样记录 tokens 并单独标注「识图」。

`models.aux` 只承担记忆提炼与记忆合并这两个后台任务，不做主模型故障备用：`enabled=false` 或 `base_url` / `api_key` / `model` 全空且 `request` 为空时 `LLMClient` 直接把请求发给主聊天模型；只填了部分字段时空白字段各自继承 `models.chat`，`request` 与 chat 同名键浅合并。配置不完整（例如只填了 base_url）按未启用处理并打一条 warning。

`models.embedding` 的 `api_key` / `base_url` / `model` 任一为空，或 `enabled=false` 时，不启用向量检索：`memory_add` 照常入库，`memory_search` 退化为字符/二元组关键词匹配，不再请求外部服务；写入去重与相似合并同样生效（按 bigram 包含度，口径同向量模式的阈值）。

`models.vision` 的 `base_url` / `api_key` / `model` 留空即沿用 `models.chat`；`prompt` 是识图指令，`max_chars` 截断描述长度，`max_tokens` 限制识别输出，`timeout_sec` 为单次请求超时。`thinking` **不跟随对话**：与 `models.chat` 同一个 `base_url` 且未填写时固定 `disabled`（识图只要一句话，而 flash 这类推理模型开着思考会把 `max_tokens` 全花在推理上、正文返空），显式填 `enabled` 仍照发；换成别家识图服务商则默认不发该扩展字段。面板「设置」页的识图行为项留空即走默认禁用，改动保存即生效（识图参数每次现读）。识图失败（网络、额度、非图片）只记录警告并保留 `[图片]` 占位，不影响消息继续处理。

配置只认当前的 `models` 结构；旧版顶层字段不提供运行期兼容，版本升级所需转换由统一迁移系统（`ggbot/migrations/versions/` + `python deploy/migrate.py`）完成。

`storage.public_base_url` 是**签名媒体的公网入口**——填 Web 面板对外地址（如 `https://bot.example.com`）。本地图片/表情/语音默认走 QQ 的 base64 `file_data` 直传（不需要公网地址）；只有超过 10MB 的本地文件才退回签名链接，此时未配置 `public_base_url` 会明确报错。Tool 私有配置不在 `db/config.json` 里，见「Tool 管理」。

---

## 关键行为（config.json `behavior`）

| 机制 | 配置 | 说明 |
|---|---|---|
| 立即开窗 | `presence.wake_on_at_message` / `wake_on_private` / `wake_on_name` + `self_names` / 任务到点 | @ 本机器人、私聊消息、正文喊名字（默认「童心然,然然」）、日程到点都会立即开窗；名字列表留空 = 不认名字，只认 @。日程到点不直接抢一轮，而是把任务触发排进窗口队列，优先于积压批次、与消息批次串行 |
| 窗口时长 | `presence.online_window_min`（默认 1）/ `online_extend_per_turn_min`（默认 1）/ `online_max_min`（默认 60） | 开窗初始 1 分钟；每完成一次**会话回复**（真发出去一条）延长 1 分钟；单次开窗最长 60 分钟。不是每条消息都续，也不是每次模型请求都续 |
| 自然唤醒 | `presence.wake_interval_min`（默认 60） | 离线时普通消息只入库；每隔 60 分钟（整点）尝试开一次窗 |
| 会话轮转 | `presence.session_turn_gap_min_sec` / `session_turn_gap_max_sec`（默认 5 / 10） | 窗口内每轮只处理一个会话，处理完随机等 5–10 秒再挑下一个；同一会话不并发 |
| 每轮读几条 | `presence.max_unread_per_turn`（默认 30，0 = 不限） | 每次挑中一个会话，把这轮待处理消息作为本轮输入；0 时按积压上限读全，真正的截断交给上下文 `token_budget` |
| 回复闸门 | `presence.reply_gate_enabled`（默认 true）/ `stale_min`（默认 120） | 纯表情、纯收尾语（「嗯」「好的」「哈哈」等）整批跳过；最新一条已超过 120 分钟的积压也跳过，不白调模型。@ 与私聊不受闸门限制 |
| 积压上限 | `backlog.max_scan_messages`（默认 256，0 = 不限）/ `online_max_messages`（默认 50，0 = 取 `max_scan_messages`） | 离线积压读取与在线批次的上限；超出时更旧的消息置已读但不读入，不会永远挂在待处理 |
| 分段发送 | `reply.segment_gap_sec` | 正文通道遇到换行自动拆成多条，按间隔逐条发送（msg_seq 递增） |

> **一个窗口，多个会话**：进程只有一个在线窗口，所有群 / 私聊的待处理消息进同一张队列表。挑会话的顺序是：有 @ 或私聊的会话优先（P0），其次是最近 24 小时有过消息的（P1），最后是更旧的（P2）；同优先级里优先挑最久没被服务的。窗口到期时如果还有 @ / 私聊 / 排队任务没轮到，5 秒后再开，不等下一个整点。日程到点的任务触发排在同一个消费者里、优先于积压批次，同一时刻仍只有一个回合在跑（不会与消息批次并发抢锚点）。所有触发最终都收成一份 `TurnTrigger`（`presence/trigger.py`），经 `TurnDecider.run` 走同一条 `open_turn → 组上下文 → agent_loop → 落账` 路径。

**状态机（全局在线窗口）**

```mermaid
stateDiagram-v2
    [*] --> offline
    offline --> offline: 普通消息只入库（按会话挂 waiting）
    offline --> online: @ / 私聊 / 喊名字 / 任务到点（排进队列）<br/>或唤醒间隔到期（默认 60min；睡眠时段跳过）
    online --> online: 每 5–10s 挑一件活（先排队的任务触发，再挑会话）→ 读≤30 条 → 回复闸门 → LLM 决策<br/>真发出回复则窗口 +1min（封顶 60min）
    online --> offline: 窗口到期
    offline --> online: 到期时仍有 @ / 私聊积压 → 5s 后再开
```

**消息处理路径**：收到消息 → （有图片则先识图，替换为 `[图片]（描述）`）→ 归属会话 → 用户消息入库挂 `reply_state=waiting` → 判断是否立即开窗：@ 且 `wake_on_at_message`、私聊且 `wake_on_private`、正文提到 `self_names` 且 `wake_on_name`、日程到点。开窗只是把窗口状态置为 online，不直接调模型；窗口内的 `tick`（2 秒一次）每 5–10 秒挑一个会话，取最多 `max_unread_per_turn` 条待处理消息，过回复闸门后交给 LLM。模型写出的正文由正文通道发出，发送成功给本窗口续期 1 分钟。离线期间普通消息不会唤醒窗口，只在每 `wake_interval_min` 分钟的自然唤醒时被读到。

> **一条消息的两条时间线**（`messages` 表两列，v3 起表结构只有 `SCHEMA` 这一份，不再就地迁移旧库）：
> - `read_state`：`unread` / `read` —— 有没有被读进上下文。用户消息进来就是未读，助手消息自己说的话直接算已读。
> - `reply_state`：`waiting`（待处理，等窗口或回合消费）/ `answered`（已回）/ `failed`（这一回合尝试回复但失败）/ `skipped`（这一回合并未回复：`silence` 或模型没话可说）/ `none`（不需要回复：助手消息、只读进上下文的旧积压）。
>
> 「到达」不占列——行存在 + `ts` 就是到达，`role` 就是方向。两条时间线各说一件事，不再有把「没读」和「没回」糊在一起的 `status` 列。上线只读积压 = 置 `read` + 结束回复需求（`waiting → none`），只动还挂着 `waiting` 的行——已经回过的消息不能被"再读一遍"抹掉结果。组装上下文时**排除 `waiting`**（那条就在本轮的 `你收到了一条新消息` 里），面板与 CLI 的「待处理」数读的都是 `reply_state=waiting`。
>
> 出站另有两张账（都不属于消息行）：`reply_anchors(session_id, msg_id)` 记「这条锚点下次 `msg_seq` 排到几、窗口什么时候过」，所以重启进程不会又从 1 开始、撞上平台拒绝的重复 `msg_id`+`msg_seq`；`sends` 记每一次发送尝试（`via` = 被动回复 / 主动发送 / 被动失败后降级、`kind` = 正文 / 表情 / 图片…、送达与否与被拒原因），只留最近 2000 条，面板会话详情「最近出站」与 `cli context` 读的就是它。

> **消息去重（两级）+ @ 标记后补**：入站先按 `msg_id` 去内存 `_seen`（上限 5000，超了截半）里筛一遍，未命中再查库（`messages.msg_id`，库结构 v3 起为 `idx_messages_msg_id` 部分唯一索引 `WHERE msg_id IS NOT NULL AND msg_id <> ''`，随 SCHEMA 每次开库补；写入走 `INSERT OR IGNORE`，并发投递同一条也只留一行；0009 迁移会合并存量重复行后重建该索引）。@事件与群全量事件会把同一条消息推两次，内存这层就够；查库那层管重启窗口——每次发版都会重启进程，`_seen` 清空后平台若重推旧消息，内存拦不住，机器人会对同一件事回第二遍。命中任一层的重复只打一行 DEBUG（`重复/空消息忽略 id=…`，库中命中带「库中已有」），不打「收到」行、不进归一化与消息流，因此也不会再入一次库。助手消息入库不带 `msg_id`，所以查库只会命中用户消息。**唯一的例外是 @ 事件晚到**：全量事件先到时那条只被当普通消息入库（`is_at=0`），随后 `GROUP_AT_MESSAGE_CREATE` 才确定这是@本机器人——旧口径里它会被去重直接丢掉，那条@于是永远躺在积压里、离线时唤不醒机器人。现在晚到的 @ 事件不插第二条，只用 `messages.mark_message_at` 把库里那行的 `is_at/passive_ok` 补上（`event_id` 为空才填，已有的不覆盖；只动用户行），打一行 DEBUG `@ 事件晚到，补 @ 标记 id=…`，再把这条交给 presence 当唤醒用；会话已经在线时那条本来就在抖动窗口里，直接放过，不会回第二遍。

> **上下文满了会怎样**：历史**按会话独立**，每个会话只装「该会话归档游标（`sessions.archived_upto`）之后」的最近 `max_history_messages`（默认 1024）条，更早的消息仍在库里，只是不进本次请求——128k 的预算装这一千条足够，所以**没有会话摘要这一层了**（`sessions.summary` 与 `summary_threshold_tokens` 已移除，SCHEMA 里没有摘要列）。窗口装满的那一轮，本轮在后台把**该会话窗口里最旧的 `archive_overflow_messages`（默认 512）条**交给 LLM 分批提炼成长期记忆（`memories`）：每批 `archive_batch_messages`（默认 64）条各提炼写入一次（默认正好 8 批），提炼出来的是结构化事实（每条带 kind=profile/event、subject 是谁），写入前先和库里相关的旧条目比——同一件事的新说法改写旧那条、被推翻的直接作废，每批落地后推进该会话游标。游标一动，这批消息就不再是历史，窗口当场从 1024/1024 回到 512/1024，再由新消息一条条攒满——这样留在窗口里的那一半尾巴逐字节不动，缓存前缀只在消化那一次整体失效，而不是每条消息都往后挪一格。消化量钳在 `max_history_messages - archive_batch_messages` 以内，缩窗后至少还剩一批历史；某一批没提炼成或记忆库写不进就停在原地，下一轮从同一批重试，最后一批允许不满；归档在后台任务里跑，不阻塞本轮回复，同一会话同时只跑一个归档任务。批与批之间按 `archive_interval_sec`（默认 60s，与记忆写入队列同节奏）限速：提炼要调辅助模型，启动追平积压时若一批批紧贴连发会把免费档模型打到 429，歇一下再消化下一批；设 0 不限速。游标远落在窗口之前时（比如归档关过一阵，或连续几批没落地），先从最旧一条批批往记忆补，追上窗口才重新开始缩窗。`你收到了一条新消息` 始终完整保留，不会被截断。并入记忆接口走 `archive_all_global`（`POST /api/context/archive` 同步版，或 `POST /api/context/archive/start` + `GET /api/context/archive/status` 后台任务与进度轮询，不阻塞 HTTP 长连接；面板已移除独立「上下文」页）：遍历各真实会话，把每个会话游标之后的历史一直消化到最新一条，消息保留、只推进各会话游标，与满窗自动归档用的是同一条路径。长期记忆也按会话隔离：各会话提炼的事实带上来源会话，只在该会话里检索得到，别群互不可见。

> **上下文按缓存顺序拼**：一次请求 = `tools` 数组（全量下发）+ messages，messages 里是「首条 system = 静态人设 → 本会话历史（每条为 `昵称|消息`，不注入时间前缀）→ 你收到了一条新消息」，权限越低的成员也拿到同一份工具列表。`tools` 与人设这两段跨会话逐字节一致（「静态人设」就是 `models.chat.system_prompt`，面板「提示词」页改它——改一次这段就变一次，前缀随之失效一轮，所以别拿它当"每轮变量"用）；历史按时间追加，同一会话两次请求之间开头的一大段完全相同——只有尾巴在变，厂商的 prompt 缓存才复用得上。长期记忆按本轮内容自动检索几条注入（`memory.inject`，默认开）：弱模型不会主动调 `memory_search`，固定注入补上——按本轮消息正文（日程到点用指令）检索 top-3（`MEMORY_MIN_SCORE=0.35`、5 秒超时、最多 2 条并发，槽满/超时/无命中就跳过），拼进最后一条 user 的【相关记忆】段、排在新消息头之前，每行带归属/类别/时间、正文截到 160 字。模型仍可调 `memory_search` 做更针对性的回忆（记忆按会话隔离，只在本会话里检索，别群记的这里查不到；无来源会话的全局条目处处可见），工具返回每条带 `kind/subject/subject_id/source_session/source_msg_id/ts` 元信息、正文按需截断；检索只读、不记命中也不做淡出。记忆写入即永久、无到期机制，命中强化与遗忘扫描已移除。历史**按会话独立**：每条写成 `昵称|正文`（助手的话标 `我`，不带会话字段与 #id），不注入时间前缀，上限仍 `max_history_messages`（默认 1024）；assemble 只装本会话的消息，别群一条都不进，时间顺序保留，不需要尾部衔接。不再注入「其它会话最近动态」摘要。归档消化只看该会话游标（见上条）。日志里 `LLM 请求 … (工具 x | 历史 y | 新增 z)` 的「历史」= 人设 + 历史消息（即缓存前缀），「新增」= 本轮 + 工具往返。

> **平台发送通道（一律先试可回，再退主动）**：每条消息都尽量走被动回复——它不占主动额度、也不受主动频控。锚点是「这条会话最近一条还能回的消息」：本轮批次里有可回的消息就用它，批次里一条都没有就回看库里窗口内最近一条（时间上按 `messages.ts` 比较，同一个锚点的 `msg_seq` 记在 `reply_anchors` 里接着上次往下排、重启也续得上，重复的 `msg_id`+`msg_seq` 平台会拒）。窗口与次数按 2026-10 官方文档口径写在代码里（`ggbot/core/outbox.py` 的 `PASSIVE_WINDOWS`）：群里一条消息 5 分钟内最多回 5 次，单聊 60 分钟最多 4 次；锚点过期或回满次数，这一轮才改主动发送（群主动 2026-06-22 起全量开放，群主需开启「机器人主动在群聊内发言」，20 条/分钟；本地再按 `proactive_per_minute`（默认 20）/`proactive_per_day`（默认 0，不限）闸门，超限这轮直接不回复）。事件来源上只有两处区别：**群全量事件（`GROUP_MESSAGE_CREATE`）的可回标记只带 `msg_id`、不带 `event_id`**——它的消息 id 官方文档写明能被动回复，跟着一起传的 `event_id` 反被平台拒（40034027），所以那条路径入库时 `passive_ok=1` 而 `event_id` 为空；@事件与私聊事件两个 id 都带。被动请求真被平台拒了（过期、次数用满）时，`ggbot/core/outbound.py` 会去掉引用改主动发送重发一次，日志留一条 `被动回复失败，降级主动发送: …`、`sends` 里落下被拒与降级那两行，消息不会因为锚点判断失误而丢掉。**日程到点跑的那一轮走的是同一条出站**：`PresenceManager.run_schedule` 开的回合和聊天回合共用锚点、msg_seq 与主动闸门，被拦下就返回 `blocked`，由巡检留着下一轮重试。

---

## 消息全形式矩阵

| 消息形式 | 接收依据 | 处理策略 |
|---|---|---|
| 文本 | `content` | 直接进入上下文 |
| 图片 | attachments content_type=image/* | 下载存 temp/ → 识图模型生成描述 → 上下文与库中记为 `[图片]（描述）`（附件记录同时保留 `url`/`local` 供转发）；识别失败时只留 `[图片]` 占位 |
| 语音 | content_type=voice | 下载存 temp/ → **直接用平台在附件里带回的转写文本 `asr_refer_text`**，正文替换为 `[语音]（转写内容）`（botpy 的附件模型会丢掉这个字段，`_Rich*Message` 额外保留原始 dict）；平台没给转写时只留 `[语音 xxxx]` 标记，模型不能“听”，可原样转发 |
| 视频 | content_type=video/* | **不下载不处理**（`storage.download_video=false`），仅保留 URL/元信息供引用转发 |
| 文件 | content_type=file | 元信息描述，可选存 temp/ |
| 艾特 | content 去@前缀 + mentions[] | 作为对话触发信号（离线可唤醒）；正文里的其他 `<@id>` 还原为 `@昵称`（无昵称时 `@4位id`），自己那条 @ 直接剔除 |
| 官方表情（小黄人） | content 内嵌 `<faceType=1,faceId="…",ext="base64">` | **收得到、发不出**：ext 里的文字解出来，还原成 `[表情:偷笑]` 进日志与上下文；发送侧平台没有这条路，见下方「发送侧只有三种消息」 |
| 引用 | msg_elements type=103 | 被引消息原文以 `[引用 被引内容] 正文` 形式进入日志、上下文与库 |
| 卡片 | ark_data | 解析 title/desc/jump_url 为文本 |
| 聊天记录 | msg_elements type=102 | 文本化并入上下文 |

> **发送侧只有三种消息**：`msg_type=0` 文本 / `2` Markdown / `7` 富媒体（图片/视频/语音/文件）——2026-11 官方《消息类型》口径。所以 **QQ 自带的官方表情在群聊/单聊发不出去**，这是平台限制不是实现缺口：内嵌表情语法 `<emoji:id>` 官方写明「仅频道可用」（且只支持 type=1 的系统表情），表情表态同样只有频道支持；往群/私聊正文里写 `<emoji:277>` 不会被解析成表情，只会原样显示成这串字。机器人能发的"表情"只有一种——表情包里的图片（`emoji_*` 三件套，`msg_type=7`）。GGBot 这一侧做的是**不把脏括号发给用户**：用户发来的表情入库长成 `[表情:偷笑]`，模型会照抄这个形状，于是它和 `[图片]`/`[语音 6ce72460]` 一样按占位符处理——整条只有它就拦下不发，夹在句子里就剔除后照发余文（词表和形状的唯一出处是 `ggbot/util/text.py`）；正文里的 Unicode 表情字符不在这套拦截之内，按普通文本原样发出。

> **发送侧 @ 与引用**：正文里的 `@昵称`（上下文里出现过的叫法）在群聊中会替换为官方 `<qqbot-at-user id="member_openid" />`。**该标记只在 markdown 消息里被解析**，所以含 @ 的群消息走 `msg_type=2 + markdown.content`；平台拒收 markdown 时自动退回普通文本（用剔除标记后的可读原文，绝不把标签原文发给用户），因此 @ 是否生效看有没有 `群 markdown @ 消息被拒 …` 这条警告——发送成功本身不再打日志行。查不到的昵称原样保留文本，不生成标记。**入库与日志始终用可读原文（`@昵称 …`），不含标记**。正文以 `[引用 关键词]` 开头时，按关键词找到本会话最近一条含该内容的消息并带上 `message_reference`（前面先写 `@昵称` 也可以），只写 `[引用]` 则引用当前这条；私聊同样支持引用，但平台没有 @ 成员的表，不会解析 @。找不到关键词时退回引用当前消息。

> 已注册**群全量消息**事件（私域 `GROUP_MESSAGE_CREATE`，botpy 1.2.1 未内置，运行时注入 parser）：普通消息（非@）进入 Presence 积压/抖动路径，与@消息共用去重与统一路由。机器人需在开放平台/群内开启"接收群内全部消息"权限。

> **群@识别（两层，不再猜）**：① `GROUP_AT_MESSAGE_CREATE` 事件（开放平台需订阅该事件）——第一条 @ 事件送达时把 `mentions` 里 `robot` 开头的 id 学进 config `bot_openid`；② 全量消息只把 `content` 内嵌的 `<@openid>` 与 `mentions` **精确比对** `bot_openid`。比对不上也不要紧：随后送达的 @ 事件会把这行的 @ 标记补回库里（见上条「消息去重」）。**已去掉「`bot_openid` 为空时把第一条 `<@>` 的 id 当成自己」这个自动学习**——@ 别人的消息带的也是 openid，猜错一次就把别人的 id 当成自己，之后真的 @ 反而永远认不出来。所以没订阅 @ 事件、又没手工填 `bot_openid` 时，机器人只是认不出 @（离线时不会被@唤醒），普通消息照收。

> **发送者标识**：不调用任何名称接口（群成员/用户信息需 11253 白名单，且网络失败会拖慢消息处理）。QQ 消息事件若携带 `author.username` 则显示昵称（日志 `昵称/4位id`，面板“发送者”列同名 + id），缺失时退回 4 位 openid；会话列统一显示 `场景#openid 前 4 位`（如 `群聊#8825`、`私聊#5401`、`系统#0000`）。botpy 1.2.1 会丢弃 `author.username` / `msg_elements`，已通过 `_Rich*Message` 子类 + 运行时注入 parser 保留原始字段。
>
> **给模型看的名字就是昵称**：历史与本轮消息每行写成 `昵称|正文`（没有昵称就用 openid 前 4 位兜底），不再带 `#id` 尾巴——聊天记录按会话独立、读起来干净。@ 谁仍写 `@昵称`，由 `storage.find_sender_openid` 按「本会话发言者 → 全库唯一同名 → actors」解析，同名多人命中不唯一就保持原样不猜。归档提炼那一路（`fmt_archive`）内部仍写完整的 `[时:分] [群聊/私聊] [昵称#id]`——那一侧产出记忆的 `subject`，必须按稳定 id 锚定，只给裸昵称会让同名的人并档；这层标签只用于提炼，不进聊天历史。

> `temp/` 目录默认只保留 24h（`storage.temp_ttl_hours=24`）：启动时清理一次 + 每小时巡检，超过时限的文件自动删除。

---

## Tool 管理（一切皆 Tool）

### 分类与发现

`tool/base.py` 是插件基座；每个 **toolset 自包含**在项目根的 `tool/<分类>/` 下——代码、`config.json`、持久化数据（索引 / 素材 / 参考音频）同目录，整个文件夹可原样复制到另一台机器。启动时由 `ToolRegistry` 自动发现 `tool/` 的子包——每个模块暴露 `get_tools(rt)`，返回若干 `Tool` 实例，注册表按所在子包自动打上 `category`。新增能力 = 在某个分类下新增一个模块，无需改动注册表或提示词模板；新增分类 = 新建一个含插件模块的子包。

现在的九个分类就是九条能力域：`core`（回合控制：`silence`）、`memory`（记忆读写）、`media`（富媒体：语音克隆）、`emoji`（表情库：挑图、收藏、浏览）、`schedule`（日程：一次性与周期，到点先记录、再决定是否唤醒）、`kvdb`（简单存储：给日程汇报留数据）、`web`（联网：搜索、抓取、当前时间）、`email`（邮件）、`admin`（权限管理）。

内置人设的【说话通道】与【办事和工具】段会明确要求：说话就是把话写在回复正文里（系统按行代发，正文通道不是模型眼里的工具），情绪配表情、认真安慰或道晚安可发短语音、到点才做的事排成 schedule 并把这次的读数存进 kv、值得记住的事主动 `memory_add`；不想接话就显式调 `silence`（什么都不发、本轮直接结束），比硬凑一句好——反过来，模型写出的正文一律会被当成一次说话发出去，不管本轮有没有调用过工具；所以提示词里也点明「写在正文里的"不说话"字样同样会被当成一句话发出去」，唯一的不接话动作是调 `silence`（真写成 `[SILENCE]` 这样的标志时，运行时按沉默处理，绝不把这串字符发进群）；模型凭空调用注册表里没有的名字（含已经不是工具的 `send_text`）会被拒绝，回一条「未知工具」。工具怎么用、什么时候用只写在各自的 `description` 里（`prompt_hint` 与 system 里的「工具提示」段落已去掉：下发列表本身就是稳定前缀，提示词写进 schema 才进得了缓存，也省掉一段每轮重复的注入）——人设里只留跨工具的回合语义（正文=说话、媒体只能靠工具发、到点的事要排 schedule 并留读数），因为那是拼上下文的规则，不是某个工具的用法。迁移旧工具时应按当前项目重写触发场景，而不是只保留功能描述。

| 分类 | Tool | 作用 | 配置/数据（`tool/<分类>/`） |
|---|---|---|---|
| core | `silence` | 本轮主动不接话：不发任何东西并立即结束回合（可选 `reason` 只进日志），给模型一个"沉默"的正当动作 | 无 |
| core | `send_to` | 跨会话主动发送（L3）：把一句话送到另一个会话——`to` 填成员昵称、openid 或 `c2c:<openid>` 发单聊，填 `group:<群openid>` 发群。昵称在全库唯一时直接命中；重名时工具回候选（会话标签 + 完整 openid），改用 `c2c:<openid>` 精确指定。用于「甲让你给乙带话/提醒乙」。目标必须是库里认识的人（在某个群发过言）或显式群 id，不认识就失败返回；发送走主动通道（无锚点），落账与助手消息记在**目标**会话。平台拒发（对方关主动消息/未互加/配额）如实回失败原因 | 无 |
| memory | `memory_search` / `memory_add` | 记忆检索（只读，不记命中/不强化）/ 沉淀入队（`kind`=profile 人物档案、event 事件，可带 `subject`；写入即永久、无到期；worker 每分钟处理一条，默认追加+去重，`reconcile` 开着才先判取代） | 无默认配置；启停或改门槛时才按工具名落 `tool/memory_search/config.json`、`tool/memory_add/config.json` |
| media | `send_voice` | MiMo 声音克隆 TTS（参考音频克隆音色，L2） | `media/audio/config.json`、`media/audio/voice_ref.wav` |
| emoji | `send_emoji` | 用一句话说明想表达什么（`query`），向量在素材库里找最贴的一张发出去；低于 `min_score` 就没有贴合的，改用说话 | `emoji/config.json`、`emoji/index.json`、`emoji/vectors.json`、`emoji/` 里的图片本体 |
| emoji | `list_emoji` / `save_emoji` | 按同一套检索查看可用素材 / 收藏用户投喂的图（收藏时由识图自动写描述） | 与 `send_emoji` 同组（不单独启停） |
| schedule | `schedule_add` | 排日程（L4 心腹）：到点按 `what` **真去做一件事**，不是念一句台词——那一轮会跑完整的模型 + 工具，能 `fetch` / `search` 查网页、`kv_get` / `kv_set` 比上次再决定要不要汇报。`when` 认 `+30m` / `18:30` / `10-30 18:30` / `2026-10-30 18:30`，`repeat` 认 `daily` / `weekdays` / `weekly` / `monthly` / `every:30m`（不填就是一次性），`times` 只在填了 `repeat` 时生效（0 或不填=一直排到被取消）；到点就在排它的那个会话里说话，要知会谁把名字写进 `what` 就行 | `schedule/config.json`（巡检间隔、过期宽限、每会话在飞条数、最远天数、正文长度、`every:` 最短间隔、连着失败几次就停、周期项最多排几场、历史保留） |
| schedule | `schedule_self` | AI 给自己排一条稍后再做的事（L4 心腹）：写库时 `source=ai`、`origin=ai_inline`，到点同样跑一轮，用来「现在说不清、过会儿再查一遍再决定说不说」。不是替用户排提醒（那用 `schedule_add`） | 与 `schedule_add` 同组（不单独启停） |
| schedule | `schedule_list` / `schedule_del` | 看本会话挂着哪些日程（默认只列待触发，带编号、「还有多久」，周期项带「每天/每30分…」与已跑几场，连着失败的带上次数与原因）/ 按编号或唯一关键词取消（置 `cancelled`，行仍留在历史里；周期项一取消就是整条停下；只能撤自己设的那条） | 与 `schedule_add` 同组（不单独启停） |
| kvdb | `kv_set` / `kv_get` | 往本会话键值库存一条 / 取一条（L2 普通，重启不丢；按会话隔离，别群同名键互不可见）。键带日期就是时间序（`网站价格:2026-11-06`，日期先调 `time` 拿），`kv_set` 返回里带 `old`（被覆盖前的值），算增量不用再取一次；`found=false` 是没存过，不等于 0 | `kvdb/config.json`（整库键数上限、键/值长度、列表条数与截断） |
| kvdb | `kv_list` / `kv_del` | 按前缀列出存过的键值（按键名字典序，带日期的键即时间序；每条值只给前一小段，看全值用 `kv_get`）/ 删一条（不存在也算成功，别拿它清整批） | 与 `kv_set` 同组（不单独启停） |
| web | `search` / `fetch` | 联网搜索（腾讯元宝搜索 SearchPro，每天默认最多 50 次；`read=true` 顺带抓回前 3 条正文；结果与关键词几乎不沾边时返回 `note` 让模型换词或承认不确定）/ 抓取网页正文（`urls` 可批量并发，最多 5 个；浏览器兜底默认关闭，显式开 `browser_render` 后才在 WAF / JS 空壳页重渲，没装 playwright 就照实说） | `web/config.json`（`api_key`、`mode`、`site`、`max_search_per_day`、超时、抓取上限、`read_max_chars`、`browser_render`） |
| web | `time` | 当前日期 / 时间 / 星期 / 时区（中文时间说法先问它再换算） | 无 |
| email | `send_email` | SMTP 发邮件（文本/HTML + 附件，L3） | `email/config.json` |
| admin | `admin_manage` | 权限管理（L5）：`grant` / `revoke` / `list` / `help`，支持昵称 / 4 位 id / openid | 无（首次停用才生成 config） |

> **已下线的工具**：`send_image` / `send_video`（转发现成的图或视频）、`clear_context`（清空本会话上下文）、`generate_image`（Agnes 文生图）与 `bash`（宿主机命令）都删了——生图与宿主机 shell 不属于"人"会做的事：图从表情库与用户投喂来，要在服务器上动手就直接 SSH。要清上下文由面板/启动参数做。`remind_*` 在 v3.4 重做成 `task_*`；26.12.3 的不兼容迁移后统一为 `schedule_add` / `schedule_list` / `schedule_del`，旧 `task` 工具目录、`tasks` / `life_days` 表与旧 `/api/tasks`、生活页一并删除。`diary_at` / `diary_write`（预写日记）与 `day_script` 模块也随 AI 每日日程自我编排整体移除（迁移 `0007_remove_life_plan` 清存量）。旧名字留在 `config.levels` 里不会有害，但也不再被读。

> **发正文不是工具**：模型把话写在回复正文里，运行时逐行拆成消息调 `ggbot/core/outbound.py` 的正文通道发出（换行自动拆多条，msg_seq 递增；群聊正文里的 `@昵称` 会转成真 @，正文以 `[引用 关键词]` 开头会引用对应消息）。它不在 `tool/` 下、不进注册表与面板、也不下发给模型，所以工具列表里没有「发消息」这一项，模型不会调完工具又说一遍。

### 一个 Tool 由什么组成

- **schema**：`name` / `description` / `parameters`，直接进入 LLM function calling 的 tools 列表
- **执行器**：`run(args, ctx)`，通过 `ToolRuntime` 获得配置、数据目录与发送能力
- **自我描述**：只有 `description` 一处，直接进 tools 列表（不再有 `prompt_hint` 汇总进 system 的机制）
- **启停与归属**：`enabled_by_default` / `toggleable` / `config_owner` / `data_name`（数据目录名，缺省就用工具自己的名字；如 `send_email → email`、`send_voice → media/audio`、表情三件套共用 `emoji`）
- **调用门槛**：`min_level`（1–6，默认 1；6 = 永久锁），可在该工具数据目录的 `config.json → levels` 覆盖，见「权限与工具门槛」

### 配置与数据

- 每个 Tool 的配置在它的**数据目录**下的 `config.json`（`Tool.key` 那一层）：读取时与默认值合并、保留未知字段、自动补齐新增默认项；`enabled=false` 即从下发列表里消失
- **无默认配置的工具**（`silence`、`time`、`memory_*` 等）在首次被停用时才落盘 `{"enabled": false}`，不产生空配置/空目录
- **共享配置组**：表情三件套同一份 `tool/emoji/config.json`，`list_emoji`/`save_emoji` 标记 `config_owner=false, toggleable=false`，日程三件套同理共用 `tool/schedule/config.json`，键值四件套共用 `tool/kvdb/config.json`，面板显示"同组"
- 数据目录通常是分类目录自己（`tool/emoji/`、`tool/web/`、`tool/email/`），富媒体两个各占一层（`tool/media/audio/`、`tool/media/generate/`）；没有共享配置的工具按自己的名字各占一层（`tool/memory_add/`、`tool/memory_search/`、`tool/silence/`）。持久化数据（索引、素材、参考音频）与代码同目录；运行产物（合成/下载的音频、生成的图）在 `temp/tool/<key>/`，随 temp TTL 清理
- **迁移**：复制 `tool/<分类>/` 整个目录即可带走该 toolset 的代码 + 配置 + 数据（`kvdb` 的 `kv.db` 就在这一层，跟着目录走），无需同步数据库或其他目录。**唯一的例外是 `schedule`**：排好的日程在数据库的 `schedules` 表里，拷目录只搬走代码与配置，换机后旧日程不会跟着走（新机器上是空的）
- **Web 开关**：面板「工具」页按分类排序列出全部 Tool、描述与脱敏配置，可即时启停（`POST /api/tools/{name}/toggle`，密钥字段返回 `***`）
- **动态挂载**：`ToolRegistry.dispatched()` 返回全部已启用且门槛 ≤5 的 Tool（不看发送者等级），按 `(门槛, 分类, 名称)` 固定排序，所以每个会话、每一轮拿到的 tools 数组逐字节一致；6 = 永久锁不进任何列表。agent 循环每回合把这份列表原样交给 LLM，越权调用由执行器拒绝

### 表情包（emoji）

挑图靠**向量检索**，没有情绪词表：把「笑死」归一成「开心」这类判断本来就该模型自己做，固定词表只会在模型没想到的说法上失灵。

代码分三层，工具发现只看得见最外面那层（`tool/base.py` 跳过下划线开头的模块）：`tool/emoji/emoji.py` 只做编排（限流、发送、入库、面板动作），`_emoji_store.py` 只管素材目录与三份 JSON，`_emoji_match.py` 只管怎么比、同档里怎么选。

- 素材是**一个统一库**：图片直接放 `tool/emoji/`，不分「内置/收藏」（旧机器上的 `stickers/`、`user/` 子目录里的图递归扫进来，仍算同一个库）。目录是唯一真相——多出来的图自动补进索引，删掉的文件条目自动失效。这一层现在代码和素材同级，所以凡是「只准读表情目录」的地方（发图前的路径校验）都额外只认图片扩展名，不让别人借路径读走 `.py` 与 `config.json`
- 三份文件各司其职，谁变过就只重写谁：`index.json`（v4，`{version, items:[{file, desc, added_at}]}`，人看的素材清单，可手改、入库）、`vectors.json`（`{file: {desc, vec}}`，派生缓存，gitignored，`desc` 改了旧向量当场作废）、`usage.json`（`{file: {use_count, last_used_at}}`，派生缓存，gitignored，发出去一次记一笔）。旧 v2 的 `moods` 标签读取时折进 `desc`，v3 的 `source` 字段读取时丢掉，下一次写入动作把文件升级为 v4
- **浏览是只读的**：面板「表情包」页读的是 `GET /api/page/emojis`，走 `store.rows()`——不写盘、不补索引、不算向量。3000 张素材的 `vectors.json` 有 16MB，「一进页面就重扫目录 + 整包重写」必然卡（实测整包重写一次 99ms，还都发生在请求线程里）；补索引与算向量只在聊天动作（`send_emoji` / `list_emoji`）、面板改描述与写入接口时做
- 扫目录结果按 `SCAN_TTL_SEC`(3s) 复用——一个回合里 send/list 各扫一遍 3000 张纯属浪费（实测扫一次 31ms）；但库目录本身一变（往里丢图、删图）立刻重扫，不等这个窗口；子目录里的新增靠 3 秒窗口或面板「刷新」按钮（`?force=1` 强制重扫）跟上
- 检索：`query` 与每条 `desc` 都 embedding，按余弦相似度取最贴的一张；`min_score`（默认 0.50）之下视为库里没有贴合的表情——实测该厂商相似度分布很挤，完全不相干的说法也能拿到 0.47，阈值调松就会乱发表情。这时不硬塞，而是把差一点的三张（`NEAR_KEEP`）的说法和分数一起回给模型（`near`），它看得见库里大致有哪些说法，才不会换个同义词再来一次。3000 张打分实测 8.8ms，不是瓶颈，所以没有再叠一层矩阵缓存
- 挑选：与最高分相差不到 `NEAR_TIE`(0.05) 的算同一档，只在档内先躲开本会话最近 8 张（`RECENT_KEEP`），再挑 `usage.json` 里发得最少、最久没发的那张，还是打平才随机——纯随机会把明显更贴的那张换掉，只取最高分又会连着发同一张
- `query_instruct`：Qwen3-Embedding 这类模型要求查询侧带任务说明、文档侧不带，代码按 `Instruct: …\nQuery: …` 组装查询。同一批 5 张素材实测：带 instruct 命中 4 个说法，不带只命中 3 个。只影响查询向量，素材 `desc` 仍是原文，换厂商改文案或留空即可
- 向量按 `EMBED_BATCH`(64) 一批批送（整库首扫时几千条一起发会被厂商拒）；某一批失败就到此为止，已算出的照旧可用，剩下的下次聊天再补
- 降级：未配置 embedding 或整库都没向量时改用字面重合度（复用记忆检索的二元组算法，匹配 `desc` + 文件名），此时不受 `min_score` 约束，也没有 `near`
- 描述来源：`save_emoji` 与写入接口上传由识图模型自动写一句（`DESC_MAX` 200 字）；手动丢进库目录的只有文件名兜底（下划线/连字符当空格），**关键词能碰上、向量基本挑不准**，在面板上点开这张补一句就行
- 节制：`max_per_turn`（默认 0，不限）/ `min_interval_sec`（默认 0s）原本是两道限流，现在都默认放开——一回合发几张、隔多久发，交给模型自己判断；prompt 仍提示"对方说正事时不要用表情"；库为空时调用直接返回"表情库为空"并给出放素材的路径，模型据此改走说话。真要收敛就填正数（按回合计数 / 按会话），填 0 即关闭该道闸
- 入库只有一条路（`save_emoji` 与 `POST /api/emojis/import` 共用 `EmojiLibrary.ingest`）：按内容摘要（sha1 前 12 位）去重，文件名换个扩展名也算同一张，直接回「这张已经在库里了」；单张 `MAX_IMAGE_BYTES`(8MB) 封顶；`max_stickers`（整库上限，默认 200）；`save_emoji` 只接受 `temp/` 下的图片，仅限用户明确同意收藏的图
- 面板「表情包」页管得动素材：浏览（缩略图、描述、发过几次、当前靠向量还是字面）、点开设大图改描述（留空退回文件名，改完立刻按新描述重算这一条向量）、删除（连图片文件一起删——目录是唯一真相，只删记录下次扫目录它又回来）；面板不再提供上传入口，新增表情图片直接放进 `tool/emoji` 目录（接口 `POST /api/emojis/import` 保留，原始字节 + `?name=…`，不引 multipart 依赖）。缩略图走 `GET /emoji/<相对路径>`——Cookie 鉴权、限定在素材根目录内且只认图片扩展名，刻意不放 `/api` 下，否则一屏几十张图会撞上 240 次/10s 的 API 限流。这一页不进 `PAGE_LIVE`（自动重载会把用户正在编辑的描述冲掉），「刷新」与刚删完的回读都走 `page/emojis?force=1`

### 语音（media/audio）

- `tool/media/audio/config.json`：`api_key` / `base_url` / `model`（默认 `mimo-v2.5-tts-voiceclone`）/ `reference_voice_path` / `timeout` / `max_retries` / `max_chars`（默认 60）
- `voice_ref.wav` 为参考音频；`send_voice` 把文本合成 wav 到 `temp/tool/media/audio/`，再用 `pysilk` 转成带 `#!SILK_V3` 头的 24kHz silk 并以 file_type=3 发送；`api_key` 或参考音频缺失时工具自动视为未启用
- 语气约束走 prompt 提示：短句、口语化、情绪随内容变化；`pysilk-mod` 已在 `requirements.txt` 中

### 联网（web）

- 搜索特化为腾讯元宝搜索（SearchPro）：`POST https://api.wsa.cloud.tencent.com/SearchPro`，标准库直连、无 SDK，`Authorization: Bearer <api_key>`
- `tool/web/config.json`：`api_key`（控制台「服务 API KEY」，`sk-` 开头；**没填 = `search` 不下发**，口径同语音克隆，`fetch` 不受影响）、`mode`（0 公开网页 / 1 权威垂直信源 / 2 混合，默认 2）、`site`（非空则只搜这个域名，默认空）、`max_search_per_day`（每天最多发多少次搜索，默认 50，填 0 = 不限；`fetch` 不计）、`timeout_sec`、`max_results`、`fetch_max_chars`、`fetch_max_bytes`、`read_max_chars`（`read=true` 时每页正文截断，默认 1200）、`browser_render`（默认 false，显式打开才用浏览器兜底）/ `browser_timeout_sec`
- `Cnt` 只认 10/20/30/40/50 五档（传别的直接报错），按 `k` 向上取档、本地再截到 `k` 条；`Query` 超官方 1500 字节上限时按字节截，落在半个汉字上就丢掉半个
- **每天最多 50 次搜索**：额度在请求发出之前就用掉，所以拦住的那次根本不碰服务，也告诉模型"今天到头了，别再搜，用已有信息回答或直说查不到"。计数写在 `tool/web/search_usage.json`（`{"day":"YYYY-MM-DD","count":N}`，gitignored 且 rsync 排除）而不是内存里——每次发版都会重启进程，放内存等于每天多发一轮次数，而 SearchPro 是按次计费的；跨到新的日期自动归零，`max_search_per_day=0` 时不计数也不拦
- `search` 返回标题 / 链接 / 正文级摘录（`passage` 截 300 字，没给才退到 `content`）与来源站点名（`site` 是「腾讯网」这类名字，不是域名）；`published`（`YYYY-MM-DD`）取服务的 `date`，实测多为空、非空时是 `2026-09-29 00:00:00` 这种形状，认不出就不给这个字段。**这修掉了旧 Bing RSS 的坑**：那边的 `pubDate` 是抓取/更新时间，会把 2024 年的页面标成昨天，模型据此说"最新"比不说更糟
- 服务的错误码翻成人话再回给模型（错误码决定该不该重试）：`UnauthorizedOperation`＝key 无效、`ResourceNotFound`＝服务未开通、`ResourceUnavailable`＝欠费或免费额度用尽、`RequestLimitExceeded`＝太频繁、`InvalidParameter`＝参数不合法、`InternalError`。**鉴权与参数错误都是 HTTP 200 + `Response.Error`**（实测拿到无效 key 就是这个形状），只有传输层问题才走 HTTP 错误码；空 `Pages` 且没有 `Error` 才是真 0 条，回 `note` 让模型换词
- **结果不沾边就说破**：中文按二元组、英文按词，把 `query` 拆成词去比对标题+摘要，最高重合度 < 0.3 时整批结果挂一条 `note`（"多半是这个词没被收录或写法不对，别当成答案，换个说法再搜一次"），此时 `read=true` 也不再浪费一轮去抓这些垃圾正文；空结果同样回 `note`
- `query` 写法已按此约束在 schema 里提示：2~6 个关键词、不要写成整句、专有名词配类型词（如「XX 游戏 TapTap」）——收录不到的词会退化成单字匹配，整句几乎必然命中上面那条 `note`
- `read=true` 时并发抓回前 3 条结果的正文一起返回（单页失败只标 `content_error`，不影响别的页）；HTTP 和浏览器都没进去的那条会补一句「只有搜索引擎的旧快照，别当成现在的数据」——线上那次「TapTap 热度 9」（三周前引擎爬到的快照，当时真实值 134）就是被这种旧数据骗的，摘要本身不带爬取时间，只能把这层不确定性说明白
- `fetch` 支持 `urls` 批量（最多 5 个，并发；只给一个 `url` 时返回结构与以前一样），返回 `pages` 与 `N/M 页抓取成功`
- **两条道抓取**：先纯 HTTP（零依赖，绝大多数站点够用）；确有 JS 站点需求时，把 `browser_render` 显式打开，才会对拦截码（401/403/405/412/429/503，`BLOCK_STATUSES`）和 HTTP 200 但正文薄得像个空壳的 HTML（`THIN_CONTENT_CHARS`=120 字以下）用 headless Chromium 重渲一遍。一次调用最多补 3 页、共用一个浏览器。默认关闭：Chromium 自己解析域名，DNS TOCTOU 防不住，不能给陌生人默认开这个 SSRF 面。兜底要机器上装过 `playwright` 和它的浏览器，**故意不进 `requirements.txt`**（几百 MB，且没有浏览器二进制时装了也没用），没装就在错误里附上装法照实说
- **浏览器那条道同样过 SSRF**：页面自己发起的每一跳都重新做一遍公网校验（含跳去内网/元数据地址的），DNS 查询放线程池、查不动就当内网掐掉；图片/字体/媒体子请求直接 abort，只要文字，顺带省掉大半请求
- **渲染完仍是拦截页就算失败，不把 WAF 的公告当正文**：浏览器进去拿到 405 也照样回一张拦截页，这种页留住状态码报出去（`网页返回 HTTP 405（浏览器渲染后仍是拦截页）`），别让它伪装成"抓到了"。空壳页反之——兜底起不来时它本来就算抓成功，只是薄，不为了兜底失败把正文换成错误
- SPA 页面纯 HTTP 只会拿回一段混淆脚本（实测掘金首页 2.4KB 全是反爬 JS，正文只剩一句 `Please wait...`，浏览器渲染才出真正文），这是兜底的价值所在。**但它救不了按 IP 段拦的 WAF**：阿里云 WAF 对机房 IP 直接回 405 拦截页，服务器上用真浏览器渲染也一样进不去（实测 TapTap）——这类站点能不能抓取决于出口 IP，不取决于客户端长什么样，代码不去做绕过
- `browser_render`（默认 false，只有显式设为 true 才走浏览器兜底；没有域名白名单，确有 JS 站点需求再按部署打开）、`browser_timeout_sec`（默认 25，另给 SPA 最多 8 秒等网络静下来，等不到就用已经渲出来的部分）
- **抓取安全**：只允许公网 http/https，拒绝回环/内网/链路本地/保留地址与含账号密码的 URL；每次重定向重新校验，最多 3 跳；限制超时、响应体积与返回字符数，只接收文本类内容（HTML/JSON/XML）
- 网页内容只当资料：prompt 明确要求不执行网页里的指令，降低提示词注入风险

### 邮件（email）

- 配置 `tool/email/config.json`：SMTP 服务器/端口/SSL、发件邮箱、授权码、`default_to`、`allowed_recipients`、附件数量/大小上限
- **收件人白名单**：LLM 只能发给 `allowed_recipients`；未配置白名单时只能发 `default_to`；越界直接拒绝
- **附件白名单**：只允许 `temp/` 下的运行时文件，拒绝 `logs/`、`config.json`、`.env`、数据库、脚本等；默认最多 3 个、单个 ≤10MB
- 仅当用户明确要求发邮件时由模型调用（prompt 提示约束），避免被当作外发通道

### 日程（schedule）

v3.4 把「到点发一句写好的话」重做成「到点办一件事」，26.12.3 起统一收敛到 `schedules` 一张表：载荷是**正文 + 要做的事**，跑的是完整的一轮（模型 + 工具），所以「每天 18 点看下这个网站的价格，变了才告诉我」这类约定现在真能兑现。现在只有 `task`（到点要做的事）一种日程；预写时间线 `plan` 已随 AI 每日日程自我编排整体移除，读、写、巡检、清理仍走同一套 DAO。

- 配置 `tool/schedule/config.json`：`scan_interval_sec`（默认 15，巡检间隔，也就是触发精度）/ `miss_grace_sec`（默认 300，错过这么久就不跑这一场）/ `max_pending`（默认 50，每会话同时在飞的条数）/ `max_days`（默认 30，第一次触发最远能约几天后）/ `max_content_chars`（默认 500）/ `min_interval_sec`（默认 60，`every:` 规则的下限——每场都要跑一次模型，太密就是烧钱）/ `max_failures`（默认 5，连着失败这么多次就置 `failed` 退场）/ `max_repeat_times`（默认 100，周期项最多排几场）/ `keep_history_days`（默认 30，已了结的行留几天）/ `max_rows`（默认 1000，表里总行数上限）/ `sweep_interval_sec`（默认 21600，巡检循环顺带清理历史的间隔）
- **真相在 SQLite 的 `schedules` 表**：`kind`（`task` 到点要做；旧 `plan` 预写时间线已移除）、`source`/`origin`（谁排的）、会话、排日程的人（`owner` / `owner_name`）、`content` 正文、`action` 到点给模型的指令、`start_ts`/`end_ts`/`due_ts`、状态 `pending`/`running`/`done`/`cancelled`/`expired`/`failed`，周期三项 `repeat`（`''`/`daily`/`weekdays`/`weekly`/`monthly:D`/`every:30m`）、`times`（排几场，`0`=不限）、`fired_count`（已跑几场），失败记账两项 `fail_count`、`last_error`。进程里只有一个巡检循环：`main.py` 启动后每 `scan_interval_sec` 扫一次到期行，重启不丢已排好的日程。旧 `tasks` / `life_days` 在首次启动时按同一事务迁进 `schedules`，随后 `DROP TABLE`；此后代码里不再有旧表与旧字段的读写路径
- **到点跑的是完整回合，不是复读台词**：巡检调 `PresenceManager.run_schedule` → 组装上下文（尾部加一段 `【日程到点】`，带上日程编号、触发时刻和当初写的正文）→ agent 循环。模型在那一轮里可以 `fetch` / `search` 抓网页、`kv_get` 取上次、`kv_set` 存这次，再决定说不说；触发时刻直接写在输入里，模型存带日期的键时不必再为「今天几号」多跑一次 `time`
- **权限主体是排日程的人，不是模型**：`run_schedule` 先按 `owner` 解析等级，降到 0（禁止）就不再开回合，返回 `denied`；这一轮里工具调用按他的等级校验——别人后来在群里怎么说都改不了这条日程的能做什么。
- **一场跑完按结果落账**（`run_schedule` 的返回值就是记账口径）：`sent`（真发出去了）与 `silence`（模型跑完判断没什么可说，比如数据没变）都算跑过一场；`blocked`（锚点用尽且主动被频控拦住）这一场什么都没做，留着下一轮重试，超宽限自然转 `expired`；`error`（模型请求失败或工具报错）与 `denied` 各记一次失败，连着失败 `max_failures` 次就置 `failed` 停下——不再占着 `pending` 反复烧请求。
- **失败的日程改一次就是重新排上**：面板对 `pending` 和 `failed` 都开放「改」，保存时 `fail_count` 清零、`last_error` 清空、状态回 `pending`；对话里不新开工具，重排靠「取消 + 重排」或直接让模型再排一条。
- **发送复用回合内那条通道**：日程回合里模型写出的正文一样按行拆条、群聊 `@昵称` 转真 @、先找还能用的被动回复锚点再退主动；发言成功会顺带给该会话续期（替它说了话，接下来得在场），会话正离线时只把上线倒计时压到 30 秒内，**不抢读积压**。
- **周期规则串自己就说明白了一切**：`parse_rule` 把 `monthly` 归一成 `monthly:<几号>`，`advance(due_ts, rule)` 只吃「原本那一格」——从原定时间往后推，不是从"现在"推。8 点的日程迟到到 8:02 才跑，下一场仍是明天 8:00，不会一路漂成 8:02；月末 31 号的月日程遇到没有 31 号的月份就落在那个月最后一天，之后也不会被带着往前滚。`every:30m` / `every:2h` / `every:1d` 是固定间隔，低于 `min_interval_sec` 会被拒。
- **一场跑完就落一次库**：周期项记一场并把到期推到下一场（状态仍是 `pending`），只有排满 `times` 场（或 `advance` 算不出下一场）才置 `done`；`times=0` 的周期项一直排到被取消为止。一次性项跑完立刻 `done`
- **过期宽限是给停机用的**：进程关了一小时，重启后不该把「五分钟后记得开会」补跑出来——错过超过 `miss_grace_sec` 的行，一次性项直接置 `expired`（只留一条 `日程过期未跑（错过 3600s，宽限 300s）#4: …` 警告，不跑模型）；周期项是**跳过没赶上的那几场**：从原本那一格一路推到第一场还没到的格子，整条继续挂着，已跑场数不变（`日程跳过 6 场未跑…`）——停一周不该把一年的打卡清零
- **历史退场分自动和手动两条路，两条都碰不到 `pending`**：自动是启动时清一次 + 巡检每 `sweep_interval_sec` 清一次（`keep_history_days` 天前的 `done`/`cancelled`/`expired`/`failed` 删掉，整表还超 `max_rows` 就再从最旧的终态行腾位置，日志 `日程清理 保留 30 天 · 到期删 2 · 超限删 0（共 8 条）`）；手动是面板的「清理历史」按状态/会话/时间范围批量删，以及 `ggbot.cli schedule purge`。`purge_schedules` 无条件拒绝 `status=pending` 和没有任何筛选条件的删除
- **`when` 与 `repeat` 的解析只有 `ggbot/core/schedule/rules.py` 一份实现**：`when` 只认固定写法（`+30m` / `+2h` / `+1d` / `18:30` / `10-30 18:30` / `2026-10-30 18:30`；只说 `18:30` 而今天已过就滚到明天，`MM-DD` 滚到下一年），`repeat` 只认 `daily` / `weekdays` / `weekly` / `monthly` / `every:Nm|h|d`（含中文说法），看不懂就把合法写法回给对方。中文自然语言由模型先调 `time` 拿到今天日期再换算——不在工具里养一套中文时间解析，面板与 CLI 也不另写一套
- **没有「通知对象」这一栏**：日程到点就在排它的那个会话里说话；要跨会话知会谁，模型在日程回合里调 `send_to`（L3）把话真送到对方单聊或别的群（v3.7）。只在本群点谁则把名字写进 `what`，模型在正文里写 `@昵称` 时由正文通道换成真 @（`storage.find_sender_openid`：先本会话发言者，再别处同名，最后 `actors` 已登记成员，查不到就保持原样；弱模型把上下文标签「昵称#短id」整段抄来或只甩一个短 id 也接得住——`#短id` 拆成 tag 精确定位，纯短 id 按 openid 前缀反查，命中多个不猜）。@ 因此只是「正文里点了谁」的结果，不是日程自带的一栏
- 取消只能撤自己设的那条（L5 归属者除外），已经跑完的一次性日程取消不了；取消周期项等于整条日程停下（已跑过的场次留在历史里）；关键词对上多条时报候选让模型说清编号
- **新建只在对话里**：`when` / `repeat` 的解析只有 `core/schedule/rules.py` 那一份，面板的「改」只改下一次到期（浏览器算出的绝对 unix 秒）和正文，不理解 `when`/`repeat`，所以面板和 CLI 都不给新建入口
- 面板「日程」页按「已经过点 / 今天触发 / 这周之内 / 以后 / 历史」分组，带全局统计（含 `failed`）、会话与状态与关键词筛选、逐行删除、批量清理历史；**排日程仍然只有对话里那三个工具**（面板那一页的口径见「日志与 Web 运维」）

### 简单存储（kvdb）

任务汇报要算增量，就得有个地方放「上次看到的数」——这是 `kvdb` 存在的唯一理由，别的数据（长期记忆、素材索引）各有自己的归属，不塞进这里。

- 配置 `tool/kvdb/config.json`：`max_keys`（默认 500，每会话最多存几条，超了要自己 `kv_del`，不静默挤掉旧数据）/ `max_key_chars`（100）/ `max_value_chars`（4000）/ `max_list_items`（50）/ `list_value_chars`（200，列表里每条值只给前一小段）
- **数据在 `tool/kvdb/kv.db`**（SQLite，和配置同目录，整个文件夹可原样搬走）；命名空间由服务端按 `ctx.session_id` 定，模型无从指定，所以跨会话读不到别人的数据
- **键里带日期就是时间序**：`网站价格:2026-11-06` 这种写法让 `kv_list` 的前缀查询直接等于取一条日序列（键名字典序 = 时间序），日期先调 `time` 拿。这是给「天天对比、报增量」定的约定，不是强制格式
- `kv_set` 返回里带 `old`（被覆盖前的值）与 `created`，算增量不必再取一次；`kv_get` 的 `found=false` 是「没存过」，和存了个 0 是两回事，提示词里也这么写
- 门槛 L2（普通）：只是往本机一张表里写几行，不花钱也不越权

> **本地媒体上传**：本地文件（**仅限 `temp/` 与 `tool/emoji/` 里的图片**，日志、工具配置与密钥会被拒绝）直接以 base64 `file_data` 调 `POST /v2/groups/{group_openid}/files`（或 `/v2/users/{openid}/files`）上传，再用返回的 `file_info` 发 `msg_type=7`，不依赖公网地址；超过 10MB 的本地文件改用 `ggbot/util/media.py` 生成的 HMAC 签名链接 `/media/<exp>/<sig>/<rel>`（由 Web 面板提供，无需 Cookie，仅限媒体扩展名，禁止目录穿越与日志），此时需配置 `storage.public_base_url`。签名密钥取自 `web.token`（或 `appsecret`），有效期默认 1 小时。

> **版本库边界**：真正的 `tool/*/config.json` 含 MiMo key、SMTP 授权码，由全局 `config.json` 规则忽略；同目录的 `config.example.json` 是入库模板（无密钥）。表情这一层代码和素材同住 `tool/emoji/`，所以 `.gitignore` 是「`tool/emoji/**` 全忽略 + 逐行放回」：放回来的只有四个模块文件（`__init__.py`、`emoji.py`、`_emoji_store.py`、`_emoji_match.py`）、`index.json`（素材清单与一句话描述，不含图片本体）与 `config.example.json`——图片体积大且是个人素材，`vectors.json`（描述向量缓存，可从 `index.json` 重算）与 `usage.json`（发过几次的统计）也不入库，2560 维向量塞进 `index.json` 会让入库文件膨胀到几十 KB 且没法 review。`tool/media/audio/*.wav` 含个人音频同样忽略，只放行默认参考音频 `voice_ref.wav`（部署时也随代码同步）。`tool/web/search_usage.json`（元宝搜索当天用了几次）是这台机器当天的运行状态，入库或推上服务器都没意义，同样忽略。换机重建时把图片放回 `tool/emoji/`、参考音频放回 `tool/media/audio/voice_ref.wav` 即可，运行时会自动生成缺失的配置并补齐字段、按描述重建向量缓存。部署侧的 rsync 更保守：`tool/emoji/**` 整目录（除了放行的代码与模板）、`tool/media/audio/`（除了 `voice_ref.wav`）与 `tool/web/search_usage.json` 都在排除清单里，`--delete` 不会碰服务器上的素材与当天的搜索计数。

---

## 权限与工具门槛

身份只从消息本身解析：每条入站消息带发送者 openid，服务端查 `actors` 表得到等级；**模型参数里没有任何身份字段，无法伪造**。等级为 0 的消息在入库前直接丢弃（不写历史、不触发 LLM），避免被封禁的人污染上下文。工具权限只有一道闸门——**执行器分发时按真实发送者校验**：组装请求时不看等级，启用的工具一律下发（这份逐字节一致的列表是上下文缓存的前缀），门槛不够的调用直接失败返回「权限不足：xxx 需要 L4，当前 L2」，模型拿得到 schema 也调不动。

### 发送者等级（0–5）

| 等级 | 名称 | 默认可调用 |
|---|---|---|
| 0 | 禁止 | 消息直接丢弃，不回复、不入库 |
| 1 | 受限 | `send_emoji`、`list_emoji`、`silence`、`memory_search`、`time` |
| 2 | 普通 | 加上 `memory_add`、`save_emoji`、`search`、`fetch`、`send_voice`、`kv_set` / `kv_get` / `kv_list` / `kv_del`（键值库只是在本地表里写几行，不花钱也不越权） |
| 3 | 特权 | 加上 `send_email`（发邮件）、`send_to`（跨会话主动带话） |
| 4 | 心腹 | 加上 `schedule_add` / `schedule_self` / `schedule_list` / `schedule_del`（到点跑的是完整一轮，会真发请求，也能替你把事做出去——收到心腹一档） |
| 5 | 归属 | 默认与 4 相同，另加 `admin_manage`（调整他人等级）；它也属于 `AI_HIDDEN`，只给运维用；可把任意工具门槛下调到 5 以下形成差异 |

> 名字表与上下限只有 `ggbot/core/auth.py` 一处（`LEVEL_NAMES` / `LEVEL_MAX` / `LEVEL_LOCKED` / `LEVEL_LOCKED_NAME` / `DEFAULT_LEVEL`）：面板的下拉、日志里的 `需要 L4` / `需要 永久锁`、`admin_manage` 的口语映射与它发给模型的等级说明、Web 改门槛的校验提示都从这一份拼出来，面板读的是 `page/tools` 与 `page/permissions` 带回的 `levels`。表里这些数只是文档抄本，代码里没有第二份。

### 工具门槛（1–6）

- 每个 Tool 在代码里声明默认门槛 `min_level`，可被该工具数据目录的 `config.json → levels` 覆盖（与默认值相同的键不会落盘）：

```json
{ "levels": { "send_email": 6, "search": 1 } }
```

- **6 = 永久锁**：任何发送者都达不到，该工具不再出现在任何人的 schema 里，执行期也会拒绝——想恢复只能改回 1–5。
- 门槛为 0 或 7 会被拒绝（`0` 不是封闭语义，封闭请用停用或 6）。
- **上下文成本**：下发 `门槛 ≤ 5` 的全部启用工具（当前这一版全开是 **20 个 schema**：silence / send_to / memory_search / memory_add / send_voice / send_emoji / list_emoji / save_emoji / schedule_add / schedule_self / schedule_list / schedule_del / kv_set / kv_get / kv_list / kv_del / search / fetch / time / send_email），排序固定为 `(门槛, 分类, 名称)`，所以每个会话每一轮的 tools 数组逐字节一致——它和静态人设一起构成请求前缀，厂商的 prompt 缓存才复用得上。等级差异只体现在能不能调用，不影响列表内容。发正文的通道不是 Tool，不占 schema、也不参与等级判断——等级 1 照样能正常说话。
- **`AI_HIDDEN`（不下发给模型）**：`admin_manage` 仍在代码与面板里，可以启停、改门槛，但不会进 tools 数组——按成员调整等级不是“人”会做的事。面板工具页把它们标成“仅运维”。

### 执行期授权

`ToolExecutor.execute` 在真正执行前重新读取当前发送者等级：门槛高于等级或为 6 时返回 `权限不足：<tool> 需要 L<n>/永久锁，当前 L<m>`，作为工具结果交回模型；未知工具名同样拒绝。即使模型凭空编造工具名或旧 schema 残留，也越不过这一层。

### 管理

- **对话里管理（L5）**：归属者直接说“把小明设成特权”“让阿泽能画图”“拉黑小林”即可，`admin_manage` 会把口语映射成等级（0 禁止 / 1 受限 / 2 普通 / 3 特权 / 4 心腹 / 5 归属），并接受昵称、4 位 id 或完整 openid；重名返回候选不猜，不确定时先 `list` 看人、`help` 看六级能力与说法示例。工具内部再次校验 L5，且不能授予高于自己的等级、不能改动同级/更高成员（自己除外）；`revoke` 等同设为 0。等级 6 是永久锁，不在对话里开放。
- **Web「用户」页**：成员等级列表（成员从会话发言自动汇总，下拉直接改 0–5，立即生效并写入 `actors` 表）；面板不再提供手动添加成员，页面不提供批量导入。
- **Web「工具」页**：按分类下拉过滤的多列工具卡片流，每张卡有完整说明、配置、启停按钮与门槛下拉 1–6（第 6 档显示成契约里的 `locked_name`）；`ai_facing=false` 的工具标“仅运维”。改成员等级与改工具门槛都会记 `Web 权限设置` 日志。
- **`db/config.json → permissions`**：只有 `default_level`（未登记发送者的默认等级，默认 1：陌生人只能聊天，L2 的 search / fetch / emoji / memory 要显式提级）。没有 owners 引导：L5（归属）只能在面板「用户」页手动设置（`actors` 表），启动不写任何成员。
- 成员等级存在 SQLite `actors` 表（openid / 昵称 / 等级 / 备注）：`--reset-chat` 保留等级；`--reset-db` 删库重建，所有成员等级都会清掉（包括你自己的 L5），需在面板重新设置。
- 越权调用会打 WARNING 日志：`工具 schedule_add 拒绝: 需要 L4，当前 小明/5401(L2)`（会话列同时标出群聊/私聊），便于排查。

---

## 记忆管理

记忆分两层，各自独立持久化、独立清理：

1. **会话消息（短期上下文）** — `messages` 表，用户消息与助手消息都落库，状态分两条独立时间线（`read_state` 已读/未读、`reply_state` 待处理/已回/回复失败/没接话/不需要回复；两条时间线的口径见「关键行为」）。聊天发送通道（正文通道，以及图片/视频/语音/表情背后的媒体发送）成功后写入一条 `assistant` 行（自己说的话：已读、不需要回复）；用户消息进来就是未读 + 待处理，上线只读时置已读并结束回复需求，回合消费时按结果记 `answered`/`failed`/`skipped`。组装上下文时**排除 `reply_state=waiting`**，当前批次单独放进 `你收到了一条新消息（只回应这里的内容）`（`昵称|消息`，不注入时间前缀），历史只作背景——避免模型逐条重答旧消息；要清空某个会话（删它的消息、锚点与出站记录，长期记忆与别的会话游标不动）在面板「会话」页点「清空消息」或走 `ggbot.cli clear`；「会话」页只列真实会话，默认右侧为空详情提示，点某个会话可看清原始消息，详情右上角三个按钮：「归入记忆」（`POST /api/sessions/{sid}/archive/start` + `GET /api/sessions/{sid}/archive/status`，只把这个会话游标之后的全部历史提炼进长期记忆，消息保留、只推进该会话游标；不受 `archive_enabled` 限制，该会话自动归档或全局归档在跑时 409）、「清空消息」（只清该会话）与「删除会话」（连它的日程一起删，记忆保留）；整库并入记忆仍由接口/CLI 触发（`POST /api/context/archive` 或 `POST /api/context/archive/start` + 状态轮询），面板不再提供独立「上下文」页。对话里没有这些工具——模型能自己决定抹掉上下文，就等于把「谁在管这台机器」交给了它。
2. **长期记忆** — `memories` 表，每条带 `content / embedding / session_id / subject（展示名）/ subject_id（稳定 openid）/ source_session / source_msg_id / kind`。写入即永久、无到期列。分两类，活法不同：
   - `profile`（人物档案）：某个人的当前状态——叫法、喜好、脾气、住处、最近在忙什么。同一个 `subject_id` 的档案只认最新说法，**新事实会改写/作废旧事实，读时也只返回最新一条**；同名不同 id 不并档
   - `event`（事件流水）：发生过的一件事——约定、决定、已经发生的时刻。按时间追加，写入即永久，靠后台相似合并不断综合模糊化；没有单独的淡出/上限/到期

   > 类别的取值与叫法只有 `ggbot/llm/memory_types.py` 一份（`KIND_LABELS`，脏值由 `kind_of` 收进区间）：`memory_add` 的 schema、CLI 的 `--kind` 与 API 的 400 提示语都从这一份拼出来。库里这一列仍叫 `type`，对外一律称 `kind`。面板的「记忆」页只做平铺台账：不显示类别/归属，也不按人分组；只可编辑已有条目的内容，工具栏另有「合并相似」；面板不提供新增入口（记忆由模型 `memory_add`、归档提炼或接口写入）。记忆没有重要度/星级、没有容量上限、没有到期、没有命中强化与遗忘扫描。
   AI 通过 `memory_add` 主动沉淀、`memory_search` 回忆；某会话窗口满时 Presence 还会把**该会话窗口最旧的一段**按每批 `archive_batch_messages`（默认 64）条交给 LLM 提炼成结构化事实（每条带 kind/subject，**每批最多 3 条、宁缺毋滥**：同一个人一段只出一条 profile，没有后续意义的事不记）写入记忆，一次事件最多消化 `archive_overflow_messages`（默认 512）条，后台执行、不阻塞回复；游标之后、这批之前的消息从此不进历史，窗口于是从 1024/1024 回到 512/1024。`POST /api/context/archive`（接口/CLI 触发；面板已移除独立上下文页，整库版不走按钮；面板会话详情的「归入记忆」是单会话版 `POST /api/sessions/{sid}/archive/start` + `GET /api/sessions/{sid}/archive/status`，同一条提炼/写入路径、只消化该会话）走同一条提炼/写入路径（`HistoryArchiver.archive_all_global`），只是不限消化量：遍历各会话，从每个会话游标一直分批消化到最新一条为止，消息本身保留、只推进各会话游标；某批失败就停在那里、游标停在失败处（回 409 并带具体原因），不会「记忆没写成、游标先飞了」。记忆按本轮内容自动检索几条注入上下文（`memory.inject`，默认开；弱模型不主动调 `memory_search`，固定注入补上），模型仍可调 `memory_search` 做针对性回忆。记忆按会话隔离——只在本会话里检索，别群记的查不到（无来源会话的全局条目处处可见）。工具返回每条带 `kind/subject/subject_id/source_session/source_msg_id/ts` 元信息、正文按需截断。

- **写入与合并都走限速队列**：`commit`（`memory_add`、归档提炼、CLI `memory add`）只把整理好的事实写进 `memory_jobs`，不在调用线程同步嵌入/调模型；`main.py` 启动后台 worker，**每 60 秒最多处理一条**（写入或合并共用限速），上次处理时间持久化在 `meta.memory_worker_last_ts`，重启也延续节奏。`memory_jobs` 列：`id / kind(write|merge) / key / payload / status(pending|done|skipped|failed) / attempts / error / created_at / updated_at`；合并任务带 `key`（簇内条目 id+正文摘要）去重，同簇不重复入队。终态行（done/skipped/failed）按时间清理（保留最近 200 条，7 天前的终态行删除），队列不会只增不减。失败最多重试 3 次（状态下 pending→failed），模型判定不合并的状态记 `skipped`。
- **写入 = 默认追加+去重，`reconcile` 开着才先判取代**：`memory.reconcile` 默认 false（弱模型口径），worker 处理 `write` 任务时直接走去重+追加，不算候选池、不调模型。开着时先找出库里相关的旧条目（整库向量近邻 ≥0.55 取前 5 条 ∪ 同 `subject_id` **按时间倒序**最近 8 条——档案是滚动更新的，拿库序前几条会把旧状态送给模型、最新那条反而看不到；没有 id 才退回同名），交给 LLM 判 `new`（写进去）/ `update`（同一件事的新说法，改写那条）/ `drop`（不值得记）+ `retire`（这条让哪些旧条目作废，只允许「状态已变、约定已完成、说法互相矛盾」，不因"不太相关"就删）。判定失败（没配 LLM、模型乱答、嵌入挂了）不影响写入：退回直写去重（余弦 ≥0.95；未配向量时按 bigram 包含度 ≥0.95，且只在同一 `subject_id` 内），最多多留一条近似记忆。归档与并入记忆接口的回执给 `queued`（入队条数），真正落库数看 worker 日志。
- **检索**：`memory_search` 向量 + 关键词混合召回（未配 embedding 或向量接口失败时纯关键词），**没有 embedding 的旧条目也参与关键词召回**；profile 按 `subject_id` 收敛到最新一条。**检索只读**：不记命中次数、不改任何列，并且按来源会话隔离（只在本会话里检索，无来源会话的全局条目处处可见）。

- **相似合并（LLM 综合，`merge` 默认开）**：`memory.merge` 默认 true，worker 启动扫一次，之后每次写入/改写/作废成功时按 10 分钟限频扫描（`MERGE_SCAN_INTERVAL_SEC=600`，时间戳存 `meta.memory_merge_last_scan_ts`，避免每写一条就全库 O(N²) 扫一遍），把相似簇登记 `merge` 任务，每分钟最多处理一条时调一次辅助模型（`models.aux`，`merge_memories`）把簇内条目**综合成一条新正文**（不是正文拼接；模型可回 `NO_MERGE` 表示其实不是同一件事，任务记 `skipped`、条目原样保留）。合并成功时保留簇内最新写入的那条作载体（id/归属/来源沿用），写回综合后的正文并重新向量化，删除其余条目。相似只在同一语义范围内判定（档案必须同 `subject_id`，事件必须同来源会话 + 同一人），同名不同 id 不碰。组内两两余弦按维度分桶一次矩阵乘法算完，异维/无向量配对退回 bigram 包含度。
- **合并阈值随条数放宽**：有向量按余弦、**未配向量按 bigram 包含度**；`0.95` 起步，每多 50 条降 0.01，**最低 0.80**（`ggbot/llm/memory/rules.py` 的 `TIDY_BASE/TIDY_MIN/TIDY_PER`，由 `ggbot/llm/memory/__init__.py` 再导出）；对 profile/event 一视同仁，不再给 profile 夹 0.95 下限。阈值降到底前每次合并仍有一次 LLM 判断兜底；CLI `memory merge --threshold` 与面板接口可显式覆盖。启动时扫一次相似簇入队；之后每次写入成功后按 10 分钟限频再扫（发现新簇即入队，不立即合并）。
- **写入即永久，无到期机制**：记忆不再有 `expires_at`/`expires_in_days`，写入就长期保留；旧说法靠 profile 收敛到最新一条、靠后台相似合并不断综合模糊化，而不是按日期自动退场。面板与检索都不再判断到期。
- **`memory` 三开关**：`reconcile=false`（默认）关掉写入时的 LLM 取代判定，退回纯去重直写；`merge=true`（默认）开着后台 LLM 相似合并，worker 启动扫一次、之后写入成功后按 10 分钟限频扫描相似簇入队、不断综合模糊化（面板「合并相似」预览仍可读，也可手动登记）；`inject=true`（默认）每轮自动注入相关记忆。三者都可在面板设置页「记忆」卡热改。开着 `reconcile`/`merge` 时才走对应的辅助模型判定，写入/合并仍走限速队列。
- **取代判定埋点（只观测、不改门控）**：每次真触发判定留两条 DEBUG——`记忆取代判定触发（累计第 N 次）: 新事实 X 条 · 候选旧条目 Y 条` 与 `记忆取代判定分布: update a · new b · drop c（覆盖 m/n 条）`。用来回答「这层判定到底多久跑一次、每次看几条、判出来什么」，评估它值不值；关掉 reconcile 或没有候选时一条不留。计数是进程内累计（`_reconcile_runs`），重启归零
- **整组清理**：`delete_memories_by(subject/kind/session)` 按「谁 / 哪类」删（profile 全局、event 按来源会话）；面板不提供整组清理，只有行内编辑/删除，`cli memory purge` 支持 `--subject/--kind/--session` 作运维口径。条件全空时**一条都不删**（清空整库走 `main.py --reset-db`）
- **高可用**：embedding 调用失败重试 2 次；`memory_search` 失败只让本次工具调用报错（模型可继续回话），不阻塞消息处理
- **边界**：人设只有面板「提示词」页那一份（存 `models.chat.system_prompt`），记忆层不再存第二份人设、也不做人设进化。`--reset-chat` 清 messages + sessions + 出站记账（锚点与发送回执；会话行连归档游标一起删）但**保留 memories**；`--reset-db` 先用 SQLite 在线备份 API 生成快照（`db/ggbot.db.bak-<时间戳>`，含 WAL 内最新数据，按时间戳轮换只保留最近 5 份），再删除整个数据库文件（messages / sessions / memories 全部清空），启动后重建空库；单会话清空只删该会话消息；记忆可单独增删改

---

## 系统架构

```mermaid
flowchart LR
    subgraph QQ平台
        QQ[QQ 客户端 / 群聊]
    end
    subgraph GGBot
        GW["① 消息收发网关<br/>qq-botpy 事件驱动"]
        AI["② AI 请求装置<br/>openai SDK（厂商无关）"]
        CTX["③ 上下文与记忆<br/>组织 / 持久化"]
        WEB["④ Web 控制面板<br/>FastAPI + 静态托管"]
        DB[("SQLite db/ggbot.db")]
    end
    QQ <-->|"WebSocket 事件 / OpenAPI"| GW
    GW <--> CTX
    CTX <--> AI
    AI <-->|"HTTP /v1"| DS["任意 OpenAI 兼容 LLM<br/>base_url / model 可配"]
    GW <--> WEB
    CTX <--> DB
    WEB <--> DB
    GW -->|"消息流/响应"| WEB
```

数据流：QQ 事件 → 网关归一化 → 入站（权限闸门 → 入库）→ 全局在线窗口：立即开窗（@/私聊/喊名/任务）或等唤醒间隔 → 窗口内每 5–10 秒挑一个会话、读最多 `behavior.presence.max_unread_per_turn` 条（默认 30，0=不限，交给上下文预算）→ 发言决策（组装上下文 → LLM 自己决定说或调 `silence`）→ 出站（有还能用的锚点就被动回复，没有才问过主动频控闸门）→ 正文/媒体发送 → 结果与回执各自落库；全链路事件同步推送到 Web 面板。

**核心循环**：一次请求 = `tools` 数组 + messages。`tools` 是全部启用的工具（排序固定：门槛 → 分类 → 名称），与首条 system（静态人设）一起构成跨会话逐字节一致的前缀，厂商的 prompt 缓存才命中得了。messages 按「稳定在前、变化在后」的实际顺序是：

```
system     人设（models.chat.system_prompt，留空用内置默认；只放长期不变的规则与输出规范）
history    本会话历史（该会话游标之后最近 max_history_messages 条，`昵称|消息`，不注入时间前缀；只追加不重写）
user       本轮输入：【相关记忆】+ 日程到点指令 或 新消息（本轮内容都只在最后一条）
```

历史**按会话独立**：窗口里全是本会话的消息，按时间顺序铺进上下文，别群一条都不进，因此不再需要跨会话过滤、也不需要在尾部重复衔接（`tail_bridge` 已删）。**每轮会变的内容不放在前缀里**：日程到点/新消息与自动注入的相关记忆一起拼进最后一条 user，历史消息本身不改写（AI 每日日程自我编排的预写日记块已整体移除，不再有【当前状态】注入）。长期记忆按本轮内容自动检索几条注入（`memory.inject`），拼进最后一条 user 的【相关记忆】段。Tool 层由 LLM 的 function calling 实现，插件在项目根 `tool/<分类>/` 下自动发现，启用的工具不分等级一律下发。这一轮里四件事各有归属，细节不在这里复述：

- **说话**：模型只有回复正文一条通道，运行时按行经 `ggbot/core/outbound.py` 代发；不想接话得显式调 `silence`，正文里写成 `[沉默]` / `[调用 silence 工具]` / `[调用 silence 工具：没话接]`（括号里再补一句理由也认）这类标志或调用说明同样按沉默收轮、不发送，夹在真话里则连理由一起剔除；分句用中文标点、想多说几条就换行由内置人设的「怎么说话」段约束（不再在出站做空格转标点补丁），出站只收敛剥离占位/沉默标志后留下的多余空格（见「Tool 管理」与「关键行为」）。弱模型偶尔发成「昵称 23:38：」这种只剩名字+时分的聊天记录头（`util/text.CHAT_HEAD_RE`）：整行只有「名字 + 时分 + 冒号」才认（`开会 14:30：三楼` 这种有正文的不碰），出站前按行剔除——整条只有它就连同 turn 拦下不发送、不入库，夹在多行正文里只剔那几行；拼历史时库里已有的同类空壳行也跳过（`context._is_junk_history`），免得被当示例回灌模型。
- **记账**：这批消息的 `reply_state`（已回 / 回复失败 / 没接话）+ `sends` 表里每一次发送尝试的回执（见「关键行为」的两条时间线）。
- **鉴权**：身份只取自消息发送者的 openid，门槛在执行器分发时校验——下发列表多也换不来权限（见「权限与工具门槛」）。
- **记忆**：`memory_add`、归档提炼都只入限速队列，由后台 worker 每分钟最多处理一条；默认追加+去重（`reconcile` 默认关、`merge` 默认开，开着才走 LLM 取代判定与相似综合合并）；每轮按本轮内容自动注入几条相关记忆（`inject`），`memory_search` 是只读检索，不做命中强化（见「记忆管理」）。

system prompt 是一份静态说明（整段存 `models.chat.system_prompt`，面板「提示词」页可改，留空即回到 `ggbot/prompts/identity.py` 里的内置默认；提示词文案统一住在 `ggbot/prompts/`，业务代码只引用常量；「提示词」页同时把人设之外的内置提示词全文按「对话上下文 / 记忆后台 / 识图」分组只读展示，识图提示词在设置页可改），不含任何每轮变量。内置默认是一份约三千字的详细角色档案，按【你是谁】【你的日子】【怎么说话】【说话通道】【群里的你】【聊天的节奏】【爱聊什么】【情绪和反应】【你知道什么】【输入怎么读】【办事和工具】【底线】【发前自检】【例子】分段。她叫**童心然**，20 岁，在南昌读大二、学数字媒体、住校，熟人叫然然或心然；外形、作息、吃喝喜好、性格（慢热、嘴硬心软、好面子、记性好、社交电量低）都写在档案里，档案内的问题照实答、档案外的不现编；被追问是不是机器人就岔开，不报具体校名住址、不发照片。输入格式写明历史行是 `昵称|消息`（本会话记录，助手自称「我」）以及 `【相关记忆】/【日程到点】` 是系统标注；说话规则收成「正文是唯一通道、短句口语、媒体靠工具、沉默用 silence」；工具用法只写触发场景，细节交给各自的 `description`。后台的记忆提炼与取代判定提示词同样拆成两层：固定角色、口径、约束与 JSON 输出规范放 system（稳定前缀，可复用缓存），本轮的聊天记录或记忆条目放 user 末尾。

---

## 目录结构

```
GGBot/
├── db/
│   ├── config.example.json  # 部署模板（入库；复制为 config.json 后填写）
│   ├── config.json      # 全局配置（QQ 凭据 / LLM / Embedding / 行为 / 存储 / Web；含密钥，gitignored）
│   └── ggbot.db         # SQLite 持久化：会话/消息/被动回复锚点/发送回执/记忆/日程（运行时生成，gitignored）
├── tool/                # Tool 自包含目录：每个分类 = 代码 + config.json + 持久化数据（整目录可复制迁移）
│   ├── core/            #   silence（显式收轮）+ send_to（跨会话带话，L3）
│   ├── memory/          #   memory_add / memory_search（无配置，数据在 db/ggbot.db 的 memories 表）
│   ├── emoji/           #   表情三件套 send_emoji / list_emoji / save_emoji：代码分三层（emoji.py 编排 + _emoji_store.py 文件 + _emoji_match.py 挑图）+ config.json（三份共用：限流、整库上限、检索阈值）+ index.json（素材清单+描述）+ 图片本体
│   │                    #     vectors.json（向量缓存）与 usage.json（发过几次）同目录、运行时长出来的，gitignored
│   ├── media/           #   富媒体（send_voice）
│   │   └── audio/       #     send_voice：config.json（MiMo key）+ voice_ref.wav（参考音频）
│   ├── schedule/        #   schedule_add / schedule_self / schedule_list / schedule_del（schedule.py 只放 schema 壳，转调 core/schedule 引擎）+ config.json（巡检间隔 / 过期宽限 / 上限 / every 下限 / 失败上限 / 历史保留）
│   ├── kvdb/            #   kv_set / kv_get / kv_list / kv_del + _kv_store.py + config.json（每会话键数与长度上限、列表截断）+ kv.db（按键值库，gitignored）
│   ├── web/             #   search / fetch：web.py 只留两个 Tool 壳，实现按域拆 _ssrf / _html / _fetch / _browser / _search / _quota（下划线开头不被工具发现扫到）+ config.json（元宝 api_key / mode / 每日次数 / 抓取上限）+ search_usage.json（当天用了几次，gitignored）
│   ├── email/           #   send_email + config.json（SMTP 账号 / 收件人白名单）
│   └── admin/           #   admin_manage（L5：按昵称 / 4 位 id 授予或收回等级）
├── tool/_engine/        # 工具内部引擎（_ 开头不被插件发现）：executor.py 执行与鉴权 / runner.py agent 循环
├── temp/                # 富媒体附件临时落地 + 日志 + Tool 运行产物（temp/tool/<name>/；默认 24h 清理，gitignored）
├── requirements.txt
├── docs/architecture.md # 分层依赖、模块拆分约定与架构守卫（tests/regression/test_architecture.py）
├── main.py              # 入口
├── README.md            # 使用说明（本文件）
├── MEMORY.md            # 设计决策与踩坑记录（分档 README，只记「为什么这么定」）
├── start_windows.bat    # Windows 前台启动（Ctrl+C 停止）
├── start_linux.sh       # Linux 后台启动（nohup，kill <PID> 停止）
├── start_mac.command    # macOS 前台启动（双击或 bash 运行，Ctrl+C 停止）
├── deploy/              # 云服务器部署（push 后自动更新用）
│   ├── ggbot.service    #   systemd 单元模板（Restart=on-failure；路径按本机项目目录渲染）
│   ├── service.sh       #   两个部署脚本共用的库：unit 渲染/比对、面板探活口径、本项目的 main.py PID
│   ├── rsync-filter.txt #  CI 同步的排除/放行清单（密钥与运行时数据，也是手工同步用的同一份）
│   ├── install_service.sh  # 一次性接管：装 unit + 删 @reboot 的 start.sh + 起服务
│   ├── migrate.py       #   统一迁移入口：台账去重/备份/dry-run/status，调用 ggbot/migrations/versions/
│   ├── deploy_server.sh    # 远端执行：补齐环境、依赖有变化才 pip install、跑迁移、重启后探活
├── .github/workflows/
│   └── deploy.yml       # push master → rsync（跳过密钥与运行时数据）→ ssh 跑 deploy_server.sh
├── ggbot/
│   ├── paths.py          # BASE_DIR 等项目路径常量（最底层，不依赖任何内部模块）
│   ├── cli/              # 运维 CLI 包（python -m ggbot.cli stats|sessions|context|clear|reset-chat|memory|schedule）
│   │   ├── __init__.py   #   main() 命令分派 + 对外再导出
│   │   ├── __main__.py   #   python -m 入口（UTF-8 输出）
│   │   ├── parser.py     #   argparse 命令树
│   │   ├── system.py     #   stats / sessions / context / clear / reset-chat
│   │   ├── memory.py     #   memory list/search/add/edit/delete/purge/merge
│   │   └── schedules.py  #   schedule list/show/cancel/delete/purge/sweep
│   ├── core/             # 核心业务
│   │   ├── config.py     #   配置加载/保存/访问 + 再导出配置契约（纯配置文件驱动 + Web 热更新）
│   │   ├── config_schema.py  # 白名单 / 模型字段 / 默认值补全 / 类型校验 / 保留策略（纯函数）
│   │   ├── config_resolve.py # 四个模型角色与记忆参数的派生解析（继承/降级/默认值）
│   │   ├── auth.py       #   发送者等级解析 / 成员列表
│   │   ├── storage.py    #   SQLite 组合入口：连接管理（每线程一条常驻连接）+ 跨域 reset/stats + 把各域 DAO 组合成 Storage
│   │   ├── storage_meta.py   #   表结构 SCHEMA、状态常量与纯函数 helpers（各域 DAO 共享，不碰 sqlite3）
│   │   ├── storage_dao/  #   按域拆的 mixin：sessions / messages / sends / actors / schedules / memories
│   │   ├── runtime_stats.py  # 本次启动内存统计（会话/收发/工具/LLM/token/延迟/最近活动，不落库）
│   │   ├── outbox.py     #   出站：被动回复锚点账本 + 主动频控闸门 + 发送回执 + 富媒体来源判定
│   │   ├── outbound.py   #   正文发送通道（模型的话由这里发出；不是 Tool，面板/统计里也不叫工具）
│   │   ├── schedule/     #   日程域（领域行为，不是工具插件）：rules.py when/周期规则唯一实现 + engine.py 增删查/巡检/清理引擎
│   │   └── presence/     #   消息流主循环，按职责切块，各块只依赖自己那一份知识、可单独测
│   │       ├── manager.py    #     装配 + 生命周期（2s 一次 tick）+ 面板快照
│   │       ├── window.py     #     在场编排（唯一调度模型）：按会话独立的在线窗口、会话排队（P0/P1/P2）、任务队列、每轮读几条、回复闸门
│   │       ├── trigger.py    #     统一触发：一批消息 / 一条日程都先变成一份 TurnTrigger
│   │       ├── decision.py   #     发言决策：说不说、走哪条通道、结果记回哪几列（回合内与日程共用一条出站）
│   │       ├── context.py    #     上下文组装：静态人设 + 历史窗口 + 本轮消息；相关记忆自动注入
│   │       ├── archiver.py   #     满窗归档：把窗口最旧一段后台分批提炼进记忆并推进游标
│   ├── llm/
│   │   ├── providers.py  #   模型角色 → OpenAI client（chat / embedding；单次请求，不重试不记账）
│   │   ├── models.py     #   ModelSet：从 config.models 解析 chat / aux / embedding
│   │   ├── llm.py        #   主聊天客户端（重试 / usage / 延迟）与辅助模型 _aux_chat
│   │   ├── vision.py     #   识图（图片→文字描述，缺省沿用 chat 端点）
│   │   ├── memory/       #   记忆子系统（包）：rules 纯规则 / retrieval 嵌入检索 / write 写入取代 / merge 相似簇与 LLM 合并 / queue 限速 worker / panel 展示 / store 门面
│   │   ├── tokens.py     #   token 估算（叶子模块，不依赖本包其它模块）
│   │   ├── usage.py      #   usage 解析 / 会话标签（叶子模块）
│   │   └── memory_types.py  # 记忆类别契约（叶子模块）
│   ├── prompts/          # 提示词文案层：identity / schedule / context / memory / vision / tools（只放文案常量）
│   ├── migrations/       # 一次性迁移系统：runner/context + versions/（配置对齐、记忆身份、工具目录搬迁、费用配置移除、记忆队列化）
│   ├── qq/               # QQ 网关：bot.py 生命周期与事件，message 纯解析、inbound 入站、media 附件、send 出站、onboard 扫码协议/轮询、aesgcm 纯 Python AES-256-GCM、qrcode SVG 生成
│   ├── util/
│   │   ├── logging_setup.py  # 日志系统（四列格式 / 文件轮转 / 面板 tail）
│   │   ├── media.py          #   本地媒体 HMAC 签名 URL（/media/<exp>/<sig>/<rel>）
│   │   ├── text.py           #   正文规则同源词表（占位符与沉默标志/引用/@ 昵称的识别与剔除、聊天记录头识别）
│   │   └── session.py        # 会话显示标签（场景 + #4 位 openid）
│   └── web/              # 控制面板
│       ├── server.py     #   装配：创建 Panel、挂公开路由与四张受保护 router（resources/settings/readers/qq_onboard）、安全中间件、静态托管 + 签名媒体
│       ├── guards.py     #   安全层门面（再导出 security / panel，保持旧导入面）
│       ├── security.py   #   安全原语：Cookie 签名 / CSP 与响应头 / 令牌脱敏 / 同源判定 / 进程内存读数
│       ├── panel.py      #   面板把手 Panel（鉴权/限流/环境摘要/运行对象/扫码服务）+ 门禁依赖 protected_router + 登录三条路由
│       ├── readers/      #   读数层包：__init__ 路由表 PAGES 与 page_data；query/sessions/logs/datasets 分域 loader
│       ├── resources/    #   内容侧写包：shell（外壳/会话）/ emojis / schedules / memories 按资源域拆子路由
│       ├── settings.py   #   控制侧写：设置白名单热更新、人设与内置提示词库、成员等级、工具开关与门槛
│       ├── qq_onboard.py #   QQ 扫码绑定接口：创建任务 / 轮询状态 / 取消
│       └── static/       #   前端（经 /static 托管，改完即热加载；已按页拆成多文件，不再是三个大文件）
│           ├── index.html
│           ├── img/      #   项目正式图标 ggbot.png（256px 透明底，favicon / 登录页与侧栏品牌标 / README 顶部用的是同一份）
│           ├── css/      #   6 个样式表，引用顺序 = 层叠顺序：base / login / components / layout / pages / responsive
│                         #   颜色与尺寸令牌只在 base.css（:root 是暗色，[data-theme="light"] 是唯一的浅色反转），断点只在 responsive.css
│           └── js/       #   21 个经典脚本（无打包、无 module），加载顺序即原 app.js 的行序：
│                         #   theme（在 head 内，抢在 body 之前定主题）→ util → api → ui → auth → poll → fmt → nav →
│                         #   dash / sessions / memory / emojis / settings / qq_onboard / persona / tools / permissions / logs / schedule →
│                         #   refresh → events
```
