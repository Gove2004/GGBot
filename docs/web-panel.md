# Web 面板

> 返回 [文档中心](index.md)。面板的布局、十一个页面、登录与安全、HTTP API、前端文件结构与加页约定。
> 面板是 FastAPI + 原生 HTML/CSS/JS（无打包、无框架），静态文件改完刷新即生效。

---

## 打开与登录

- 启动机器人后访问 `http://127.0.0.1:11028`（`web.host` / `web.port` 可改）。
- 首次访问输入 `db/config.json → web.token`。登录成功写入 `ggbot_panel` Cookie：`HttpOnly`、`SameSite=Strict`、有效期 7 天；`web.cookie_secure=true` 时带 `Secure`。浏览器不保存原始令牌，Cookie 里是令牌的 HMAC。
- `web.token` 留空时面板不鉴权，且只允许监听回环地址（`127.0.0.1` / `localhost` / `::1`）。绑定 `0.0.0.0` 等对外地址会直接拒绝启动，日志给出原因。
- 页面没有登录前只渲染登录卡；登录后才请求 `/api/*` 与 `/api/shell`。

---

## 布局：桌面三栏，手机三级钻取

### 桌面（> 900px）

侧栏 + 中栏列表 + 右栏详情，三块同时在场：

```
┌──────────┬──────────────────┬────────────────────────────┐
│ 侧栏导航  │ .list-pane 列表   │ .detail-pane 详情           │
│ 分组 + 页 │ 条目 / 筛选 / 操作 │ 选中条目的完整内容           │
└──────────┴──────────────────┴────────────────────────────┘
```

- 全部页面使用 `.master-detail[data-ws="<页名>"]` 工作区（`.list-pane` + `.detail-pane`）。
- 桌面比例按页面职责分：日志 / 记忆 / 日程 / 表情 / 用户 / 工具这些数据页以**列表为主视图**，列表吃剩余宽度，右栏只做固定宽的检视器（`--detail-w`）；会话页左侧是窄栏真实会话列表，右侧是该会话原始消息；上下文页左侧是窄栏最近请求列表，右侧是完整请求上下文；仪表盘 / 设置 / 人设也仍以详情为主体。
- 选中列表项后给工作区加 `.show-detail`，右栏换成对应面板（`[data-panel]`）。
- 侧栏可收起成窄栏（`rail`），选择记在 `localStorage`；侧栏分组固定为 **现场 / 对话 / 知识 / 配置**。
- 深色/浅色双主题：没选过就跟随系统；选择记在 `localStorage`，`<head>` 里的 `theme.js` 抢在首帧前定主题，避免浅色用户先看到黑底闪一下。

### 手机（≤ 900px）

三块不再同时出现，改成三级钻取，由 `#app` 上的 `m-nav` / `m-list` / `m-detail` 三个类控制：

```
第一级 m-nav    整屏侧栏（导航）
   ↓ 点某一页
第二级 m-list   整屏列表（含筛选与操作）
   ↓ 点某一条
第三级 m-detail 整屏详情
   ↑ 顶栏返回 #m-back
```

- `nav.js` 的 `setMobileLevel(level)` 切类；`switchPage()` 进页时强制回到 `m-list`，所以从侧栏进「会话」或「上下文」一定先看到列表。
- 列表与详情互斥：`.master-detail.show-detail .list-pane { display: none }`，详情占满顶栏以下整屏。
- 设置页这类“右栏本身要滚”的页面，详情层单独给滚动容器。
- 顶部 `#m-back` 只在列表/详情层出现；返回时先收起详情，再调页面自己的 `WS_BACK` 钩子清选中。

> 这套布局由 `layout.css` 与 `responsive.css` 承担；断点只在 `responsive.css`，颜色与尺寸令牌只在 `base.css`。

---

## 十一个页面

| 分组 | 导航名 | 页面键 | 页面内容 |
|---|---|---|---|
| 现场 | 仪表盘 | `dash` | 在场状态（在线窗口、倒计时、值班带）、本次启动（调用、模型用量、延迟、活动时间、进程内存）、运行环境（模型与接入、辅助模型模式、操作系统 / Python / 进程 / 项目目录 / Web 监听、日志与数据规模、工具与存储版本） |
| 现场 | 日志 | `logs` | 最近 400 行日志的控制台视图（筛选中最多回溯 2MB）：等级门槛、会话筛选、内容搜索、逐条详情；自动刷新可关（带等级/会话/内容筛选时 5 秒一轮） |
| 对话 | 会话 | `sessions` | 只列真实聊天会话（不含系统会话、全局聚合视图）；点会话查看原始消息、附件、最近出站；可清空该会话上下文、删除会话 |
| 对话 | 上下文 | `context` | 每次真实发给模型的请求上下文（不是所有历史消息）：左侧最近 20 次请求列表（消息驱动 / 日程驱动、会话、时间、消息数、工具数、估算 tokens），右侧完整展示系统提示词、工具清单与参数 schema、日程与当前状态注入、原样 messages；内存快照不落库，重启后从下一次请求重新积累 |
| 对话 | 日程 | `schedule` | 今天的时间线（`plan` 块，当前时段高亮）+ 待触发 / 周期日程（`task`）；按状态、会话、关键词筛选，可改时间与正文、取消、删除、清理历史 |
| 知识 | 记忆 | `memory` | 长期记忆平铺台账：浏览、检索、编辑已有条目的内容与到期日、删除、合并相似、限速整理队列状态（不提供新增入口） |
| 知识 | 表情包 | `emojis` | 本地素材库浏览、按描述搜索、查看大图、改描述、删除；显示发过几次与当前检索方式（不提供上传图，新增图片直接放进素材目录） |
| 知识 | 人设 | `persona` | 编辑 `models.chat.system_prompt`（所有会话共用），可一键填入内置默认、重载、保存；只读查看内置默认 |
| 配置 | 设置 | `settings` | 八组配置：LLM 请求、QQ 绑定、模型接入、识图、在场与窗口、回复节奏、上下文与积压、生活日记 |
| 配置 | 用户 | `permissions` | 成员等级列表：成员从会话发言自动汇总，只能调整等级 0–5；等级决定能触发哪些工具（不提供手动添加） |
| 配置 | 工具 | `tools` | 分类下拉过滤的工具卡：说明、启停、门槛下拉 1–6；`ai_facing=false` 的工具标“仅运维” |

> 导航标签是 **用户** 与 **工具** 两页，不再合并成“工具与权限”一页。

### 交互细节（从运维文档迁入）

> 这一节是面板交互的完整口径，`docs/ops.md` 只保留入口，不再抄第二份。

「值班中控台」基调——主色就是机器人的在线色，**平面低饱和**（表面一律实底 + 1px 描边，不用渐变、点阵背板、辉光与持续动画）+ 响应式，**深浅两套主题可切**（顶栏右侧那颗按钮，没手动按过时跟随系统、按过就以选的为准，存 localStorage；手机地址栏底色跟着 `--bg` 现读）；离线时仪表盘值班带左侧那根状态条转成中性灰，不用读文字就知道它不在岗。桌面端侧栏可折叠为图标栏（78px，状态记忆在 localStorage；≤900px 改为抽屉），界面默认不显示当前对话模型，侧栏底部只显示版本号（在线状态与当前对话模型只在顶栏胶囊与仪表盘出现，侧栏不再抄第三遍）；单卡页（记忆 / 表情包 / 日志 / 日程）的卡头不再重复页名，那一行读数就是它的头；仪表盘顶部是一条通栏「值班带」：左边状态（信号点 + 在线/离线 + 下一次事件），中间画这一轮名义窗口走到哪（标注写窗口长度，续期推后的时长只进标注不进轨道），右边大字号倒计时（不足 1 分钟报秒、1 小时内 `分:秒`、更长 `时:分`），下方 5 格指标是一条分栏读数带（flex 回流，末行拉伸填满、不留空轨道；每格只有标签 + 数字，不再挂「当前活跃 / 离线消息」这类把标签复述一遍的小注；不挂信号色——信号色只说「在线」这一件事，而这些读数既不是在线也不是失败，以前那根按顺序轮流上色的彩条说的全是假话），下方「本次启动」分「调用」（收发消息、工具 / LLM / 识图）、「模型用量」（Tokens 合计、输入/输出合一格、缓存命中率、LLM 平均与最大延迟）与「活动」（启动时间、最近活动、活跃会话）三组，进程内累计、重启归零；并排「运行环境」卡分「模型与行为」（对话 / 辅助 / 识图模型与服务域名、记忆检索模式与向量模型、在场模式与预写生活开关）、「运行主机」（操作系统与 CPU 核数 / 负载、Python 与 PID / 主机名、进程常驻内存 / 线程数 / 磁盘可用空间、项目目录与配置文件、Web 监听地址与鉴权 / 反代状态）与「日志与数据」（日志等级 / 路径 / 体积、数据规模与最早消息、工具启用数 / 总数与库结构版本、db / temp 路径）三组；每项主值下方直接显示补充说明（不再是只在 hover 里可见的 title），只读摘要，不含密钥；会话状态表把上线事件折进状态格、新增「待处理」列，长表偶数行压一层极淡底色（几十行的表能横向扫读、不串行）；会话页只列真实会话（系统会话与全局聚合视图不再出现在列表，也不能通过 `/api/sessions/{sid}` 读取或删除）：会话列表支持筛选与待处理角标、滚动位置保持，左右分栏；右侧默认是空详情提示，点某个会话显示它的原始记录（消息 / 待处理 / 当前作息与消息气泡），另有「最近出站」列出该会话最近 10 次发送尝试——被动回复 / 主动发送 / 降级主动 + 「已送达」或被拒原因，读的是 `sends` 表而不是日志；「清空消息」只删该会话的消息、锚点与出站记录，其它会话的上下文不受影响；「删除会话」删掉会话行、消息、锚点、出站回执与**它的日程**，长期记忆保留，下次来消息会重新建立会话；**上下文页**是请求上下文检查器：左栏列出最近 20 次真实模型请求，右栏按「系统提示词 → 工具 → 日程与状态 → Messages」展示这次请求原样下发的全部内容，列表与详情都标出「消息驱动 / 日程驱动」；**它不是所有历史消息的时间线**（消息记录在会话页看）；表情包页为素材网格（缩略图 + 描述，可改描述、删除，面板不提供上传入口，新增图片直接放进 `tool/emoji` 目录；未配 embedding 时按文件名与描述的字面重合度匹配）；日志为等宽控制台（吸顶表头 + 斑马纹，时间 / 等级 / 内容三列，会话只在筛选与详情里，警告与错误行带底色，自动跟随最新日志；手机端表头隐藏、时间/等级/会话一行、内容另起一行），日志筛选口径见 `ops.md` 的「日志筛选口径」；

**日程（`schedules` 表的卡片列表：上半是今天的时间线（`plan` 块，只记录不唤醒；当前时段整行暖色高亮，不挂「此刻」小标签），下半在排的按「已经过点 / 今天触发 / 这周之内 / 以后」分堆，已完成的收进「历史」一堆；标题下面一行写全局口径（在排 N · 今天 · 逾期），可按状态（含「已失败」）/会话筛、搜正文与谁排的，一次载 50 条、「载入更多」是把窗口撑大而不是翻页（偏移量翻页在每秒轮询里会把同一行重复画两遍）；每行给钟点 + 「还有多久 / 过点多久」、周期徽标（`每天 已跑 3` / `每周 2/8`）、会话徽标、谁排的、编号与状态，停掉的（`failed`）补一行失败次数与原因，落定的补一行「落定 <时间>」；每行是 `role="button"`（Tab 可到、Enter/Space 打开详情，选中挂 `aria-current`），行内不再放删除按钮，删除统一在右栏详情；列表轮询按「分组 + ID」对齐后只替换变化的行，结构不变时不重画整棵 DOM，翻历史不会被弹回顶部；工具栏另有「清理历史」（按状态/会话/时间批量删，只碰终态）与「按保留期清理」；**不给新建**：排日程仍然只在对话里，面板再长一套时间输入就是第二个 `when` 解析）**；

**记忆（中栏只有一条检索行与列表，面板不再提供「新增」；列表是一张平铺台账：每行左列是写入日期（检索态附相关度）、正文与「写入时间 · 到期日（已过打徽标）」，不显示类别/归属/命中/保留分，也不按人分组，检索模式下按分数平铺；表头读数写「共 N 条」，有整理队列时追加「整理队列 N 条 / 失败 N 条 / 上次处理 HH:MM:SS」；编辑弹窗只有内容、到期日两项（到期日留空 = 不过期）；新增仍可通过模型 `memory_add`、归档提炼或 `POST /api/memories` 入限速队列，由后台每 60 秒最多处理一条（写入或 LLM 合并），不是当场落库；抬头「合并相似」先预览自动识别的相似组，确认后登记合并任务，由 worker 每分钟调一次辅助模型把每组综合成一条并删除其余条目；记忆没有上限、没有遗忘扫描、检索与浏览都不写命中计数）**、

**用户（成员等级列表：成员由会话发言自动汇总，面板不再提供「添加成员」；下拉改 0–5；档位名与上下限读后端那份 `levels`，最高一档显示成契约里的 `locked_name`（当前叫「永久锁」），另有「默认 L n」调整标记）**、工具（按分类列出全部 Tool 与启停、门槛下拉；门槛徽标显示等级名（如 `L4 心腹`），`AI_HIDDEN` 的工具标「仅运维」；发正文的通道不是 Tool，不在这一页）、

**人设（整页一块编辑器，读写 `models.chat.system_prompt`：打开时显示当前生效的那份——没自定义就是内置默认，徽标写「内置默认」，改了徽标变「自定义」；「填入内置默认」把代码里那段灌进编辑框，清空保存同样回到内置默认；页脚只留字数、行数、未保存状态与「保存后下一轮生效」，超过这一页带来的 `max_chars`（后端 `SYSTEM_PROMPT_MAX_CHARS`，当前 2 万字）变红并拒绝保存；这页不吃每秒轮询，编辑框里有未保存的改动时切走再回来也不会被后端值冲掉，想丢弃改动点「重载」）**、设置分组（左栏只列八个分组名：LLM 请求 / QQ 绑定 / 模型接入 / 识图 / 在场与窗口 / 回复节奏 / 上下文与积压 / 生活日记；「QQ 绑定」卡片点「扫码绑定」弹出二维码，手机 QQ 扫码确认后自动写入 `appid` / `appsecret` 并热重连，`appsecret` 只写不读；「模型接入」卡片分别编辑 chat / aux / vision / embedding 四个角色的 provider、base_url、model 与 api_key，api_key 走专用写接口、只写不读，保存后只回 `***`，连接参数需重启；其余字段是白名单热更新并写回 config.json——这份名单在 `ggbot/core/config_schema.py → ALLOWED_SETTINGS`（`ggbot/core/config.py` 再导出），面板与 CLI 问的是同一份，校验/转换走 `Config.apply_setting`；常驻对象都是每次现读配置，保存即生效；仍需重启的 `models.vision.timeout_sec` 在字段标签后挂了「需重启」徽标；`api_key` / `base_url` / `web.token` 等凭据路径不在通用白名单（模型连接字段只走 `POST /api/models`，QQ 凭据只走扫码写入 `Config.apply_qq_credentials`）；同行卡片等高，短卡不再留一块页面底色）；侧栏共 11 页分四组：**现场**（仪表盘 / 日志，看它现在在干什么）、**对话**（会话 / 上下文 / 日程，跟人打交道的事）、**知识**（记忆 / 表情 / 人设，它脑子里的东西）、**配置**（设置 / 用户 / 工具，改行为的开关）——分组名靠 `role="group"` 念给读屏，当前页挂 `aria-current="page"`；刷新只剩两种节奏：外壳读数每秒一次（倒计时要走着看），当前页按自己的节奏（仪表盘与日程 5 秒、日志 1 秒（带等级/会话/关键词筛选时 5 秒）且要勾着日志页的「自动」，其余页面进出才拉一次），不再不管停在哪一页都每秒打三个请求；标签页隐藏时两条定时器都不跑。

**前端没有打包步骤**：`static/index.html` 逐个引用 `css/` 6 个样式表与 `js/` 22 个经典脚本（项目图标只有一份 `img/ggbot.png`，favicon、登录页品牌标、侧栏品牌标共用，白底已抠掉，深浅两套主题上都不带一块方底），加载顺序就是原来单个 `app.js` / `style.css` 的行序（`js/events.js` 必须最后、`css/responsive.css` 必须最后；`js/theme.js` 只能排在样式表之后、`</head>` 之前——CSP 是 `script-src 'self'`，内联脚本进不来，想让首帧就是对的色只能靠一个外链文件抢在 body 之前跑，放进 body 就是每次刷新先黑一下），改哪一页只碰哪一个文件。

**样式只有两套尺子**：`base.css` 的九档字号 `--fs-1..9`（14/14/15/15/17/20/24/30/42px）与七档间距 `--s-1..7`（4 的倍数），新规则从阶梯里取值，别再写 13.5px、10.5px 这种「差半档」的字面值——不设小字档，最小 14px、正文 15px，角标与辅助读数不再靠 11/12px 区分层级。面板只保留功能与状态读数：顶栏不再挂页面副标题，登录页不写产品标语，各页去掉解释性说明与重复的字段注释，列表项只留标题与一行关键摘要，详情里的说明搬进字段 `title` 或直接删掉；`base.css` 不再定义通用的 `.small` 缩小工具类。唯一保留的字面字号是手机输入框的 16px（低于它 iOS 一聚焦就放大页面），控件高度（36/30/44px）也不进阶梯，那是点击区不是节奏；`test_web_theme` 会检查最小字号 ≥ 14px 且 `.small` 工具类没有回来。

**颜色只有一个来源**：`base.css` 的 `:root` 定暗色，`:root[data-theme="light"]` 是唯一的反转（表面压白、墨色压暗、七条信号通道整体变深），另外五张样式表里一个十六进制都不许出现；信号色是 `--*-ch` 通道 + alpha，淡底与描边全从同一个值算——但**通道只当底用**，压在同色 .07~.1 淡底上的小字必须走比它深一档的 `--ink-*`（`#2ee6a8` 那种荧光值落在白底上只有 1.6:1，当正文色根本读不出来）。整套契约由 `tests/regression/test_web_theme.py` 离线钉住：令牌有没有漏名或拼错、暗色定义的颜色浅色是否全部覆盖、两主题的墨色与淡底读数是否都过 4.5:1

### 设置页的八个分组

| 分组 | 主要字段 |
|---|---|
| LLM 请求 | `models.chat.request.temperature` / `top_p` / `max_tokens` / `thinking` |
| QQ 绑定 | 官方扫码连接：弹二维码 → 手机 QQ 确认 → 写入 `appid` / `appsecret`、清空旧 `bot_openid` 并热重连；`appsecret` 只写不读 |
| 模型接入 | chat / aux / vision / embedding 四个角色的服务商、`base_url`、模型、`api_key`（只写不读）；连接参数需重启 |
| 识图 | `models.vision.enabled` / `thinking` / `max_chars` / `max_tokens` / `timeout_sec` / `prompt`；`timeout_sec` 标“需重启” |
| 在场与窗口 | `behavior.presence.mode`（window / legacy）、唤醒间隔、默认在线、每轮续期、单次上限、会话间隔、每轮读几条、过期阈值、名字、各类立即开窗开关、回复闸门、允许主动发送 |
| 回复节奏 | `behavior.reply.segment_gap_sec` / `debounce_sec` / `debounce_max_sec` |
| 上下文与积压 | `models.chat.context.*`（历史窗口、tokens 预算、归档、消息格式）、`behavior.backlog.*`、`web.log_level` |
| 生活日记 | `life.enabled` |

保存走 `POST /api/config`：只接受 `ggbot/core/config_schema.py → ALLOWED_SETTINGS`（`ggbot/core/config.py` 再导出）白名单里的键，逐项校验类型与范围，返回 `updated` / `rejected`；`models.*` 的连接字段走 `POST /api/models` 专用入口，QQ 凭据只走扫码接口写入。

---

## 登录与安全

| 项 | 现状 |
|---|---|
| 鉴权 | 单令牌。`POST /api/login` 校验后写 `ggbot_panel` Cookie；也接受 `X-Token` 请求头 |
| 登录失败 | 同一 IP 60 秒内失败 8 次后返回 429，带 `Retry-After` |
| API 限流 | 同一 IP 每 10 秒最多 240 次 API 请求，超限返回 429 与 `Retry-After` |
| 跨站写 | 非 GET/HEAD/OPTIONS 且 `Origin` 与 `Host` 不一致时返回 403 |
| 响应头 | CSP（无内联脚本/样式）、`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`Permissions-Policy` |
| 缓存 | `/api/*` 与首页 `no-store`；`/static/*` 是 `no-cache` + ETag，改文件刷新即生效 |
| 密钥 | 所有回执经 `mask_secrets` 递归脱敏，密钥字段显示 `***`；`api_key` 只写不读；扫码状态只回 AppID 与二维码，不回 `appsecret` |
| 公网 | 建议保持 `web.host=127.0.0.1` + SSH 隧道；确需公网时改 `0.0.0.0`、换强随机 `web.token`、前置 HTTPS 反代并设 `cookie_secure=true`；需要按 `X-Forwarded-For` 限流再设 `trust_proxy=true` |

> 表情缩略图走 `GET /emoji/<相对路径>`，与 `/api` 分开计限流（一屏几十张图会撞上 240 次/10 秒）；该路由仍要 Cookie，且只允许素材根目录内的图片扩展名。

---

## HTTP API 一览

### 公开（登录前可用）

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/api/auth` | 当前是否已登录、是否要求令牌 |
| POST | `/api/login` | 提交令牌，成功写 Cookie |
| POST | `/api/logout` | 清 Cookie |

### 读

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/api/shell` | 顶栏 / 侧栏 / 仪表盘的实时读数：在场状态、本次启动统计、运行环境 |
| GET | `/api/page/{name}` | 一次拉齐某一页：`dash` / `logs` / `sessions` / `context` / `schedule` / `memory` / `emojis` / `persona` / `settings` / `permissions` / `tools` |
| GET | `/api/qq/onboard/status` | QQ 扫码绑定状态（含二维码 SVG / 状态 / 已绑定 AppID，不含密钥） |
| GET | `/api/sessions/{sid}/messages` | 真实会话消息分页（`limit`、`before_id`）；系统会话与全局聚合不再作为会话暴露（404） |
| GET | `/emoji/{rel:path}` | 表情缩略图 / 原图（Cookie 鉴权，限定素材根目录与图片扩展名） |

### 写

| 方法 | 路径 | 作用 |
|---|---|---|
| DELETE | `/api/sessions/{sid}/context` | 清空该会话消息与出站记录（不动长期记忆与全局游标） |
| DELETE | `/api/sessions/{sid}` | 删除会话（连它的日程一起删，记忆保留） |
| POST | `/api/context/archive` | 把全局游标之后的全部历史提炼进长期记忆；消息保留、只推游标；某批失败返回 409；接口保留，面板界面不提供入口 |
| POST | `/api/emojis/import` | 上传表情素材（原始字节，`?name=…`）；接口保留，面板界面不提供入口 |
| PUT / DELETE | `/emoji/{rel:path}` | 改描述 / 删除素材（连图片文件一起删） |
| POST | `/api/schedules/{rid}/cancel` | 取消日程 |
| PUT | `/api/schedules/{rid}` | 改下一次到期时间与正文 |
| DELETE | `/api/schedules/{rid}` | 删除单条日程 |
| DELETE | `/api/schedules` | 批量清理历史（拒绝没有筛选条件的删除） |
| POST | `/api/schedules/sweep` | 按保留期清理历史 |
| POST | `/api/memories` | 写入记忆（进限速队列）；接口保留，面板界面不提供新增入口 |
| PUT / DELETE | `/api/memories/{memory_id}` | 编辑 / 删除一条记忆 |
| POST | `/api/memories/similar` | 预览相似分组（不落库） |
| POST | `/api/memories/merge-similar` | 把相似分组登记进 LLM 合并队列（worker 每分钟处理一条） |
| DELETE | `/api/memories` | 按条件整组删除（可带筛选） |
| POST | `/api/tools/{name}/toggle` | 启停工具（共享配置的工具不允许单独启停） |
| POST | `/api/tools/{name}/level` | 改工具门槛 1–6 |
| POST | `/api/actors` | 更新成员等级（接口仍按 openid 写入/更新，面板界面只用于改已有成员等级） |
| POST | `/api/config` | 白名单配置热更新 |
| POST | `/api/models` | 模型连接字段专用写入（含 `api_key`，只写不读） |
| POST | `/api/system-prompt` | 保存人设 |
| POST | `/api/qq/onboard/start` | 创建 QQ 扫码绑定任务并返回二维码 |
| POST | `/api/qq/onboard/cancel` | 取消当前扫码任务 |

> 受保护路由统一挂 `Depends(authenticated)`，新增接口只要用 `protected_router()` 就自动带鉴权。

---

## 前端文件结构

```
ggbot/web/static/
├── index.html          # 登录屏 + 应用外壳 + 十一个 <section id="page-*"> + 通用弹窗
├── img/ggbot.png       # favicon / 登录卡 / 侧栏品牌标 / README 同一份
├── css/                # 6 个样式表，引用顺序 = 层叠顺序
│   ├── base.css        #   颜色与尺寸令牌（:root 暗色，[data-theme="light"] 浅色）
│   ├── login.css
│   ├── components.css
│   ├── layout.css      #   外壳、侧栏、顶栏、三栏工作区
│   ├── pages.css
│   └── responsive.css  #   唯一断点文件（900px 等）
└── js/                 # 22 个经典脚本（无打包、无 module），加载顺序即执行顺序
    ├── theme.js        #   在 <head> 内，抢在首帧前定主题
    ├── util.js         #   PAGE_META、选择器与转义
    ├── api.js          #   fetch 封装、401 处理
    ├── ui.js           #   toast / modal / 表单控件
    ├── auth.js poll.js fmt.js
    ├── nav.js          #   页面切换 + 三级钻取 + wsSelect/wsBack
    ├── dash.js sessions.js context.js memory.js emojis.js settings.js qq_onboard.js
    ├── persona.js tools.js permissions.js logs.js schedule.js
    ├── refresh.js      #   /api/page 调度、PAGE_LIVE、reloadPage
    └── events.js       #   事件绑定、hashchange、DOMContentLoaded
```

- 每页脚本负责把 `[data-page]` 的 DOM 画出来，写操作走 `api.js`，完成后调 `reloadPage()` 重新拉这一页。
- 只有 `schedule`（5 秒）与 `logs`（1 秒）挂自动刷新定时器（`PAGE_LIVE`）；日志页带等级/会话/关键词筛选时降到 5 秒一轮，后端按 inode + 字节偏移增量解析，只读新追加的字节，不再每轮重扫 2MB；日程页轮询也按行增量更新，结构没变就不重画整张列表。其余页面进出才拉，避免把用户正在编辑的内容冲掉。
- `util.js` 的 `PAGE_META` 是页面键到标题的唯一来源（单字符串，不再带副标题）；`nav.js` 用 `#page-<键>` 找页面，只写 `#page-title`。

---

## 加一页 / 改一页的约定

新增页面按下面顺序改，缺一处就会“点了没反应”或“页面空白”：

1. **`index.html`**：在对应导航分组加 `<button class="nav-item" data-page="xxx">`；在 `<main class="content">` 加 `<section id="page-xxx" class="page hidden">`，内部按三栏放 `.master-detail[data-ws="xxx"]` → `.list-pane` + `.detail-pane`。
2. **`util.js`**：在 `PAGE_META` 加 `xxx: "导航名"`。
3. **后端 `ggbot/web/readers/`**：在 `datasets.py` 实现 `_ds_xxx(p, q)` 返回这一页的整份数据，并在 `__init__.py` 的 `PAGES` 注册 `xxx: [_ds_xxx]`。没有注册会 404「没有这一页」。
4. **新增 JS**：写 `static/js/xxx.js`，渲染逻辑挂在 `PAGE_RENDER.xxx`，必要时在 `WS_SELECT.xxx` / `WS_BACK.xxx` 里处理列表选中与返回；在 `index.html` 的脚本区按顺序引入。
5. **`refresh.js`**：如果这一页的数据会自己变，在 `PAGE_LIVE` 加刷新间隔；否则不要加。
6. **样式**：新组件放 `components.css` / `pages.css`；断点只进 `responsive.css`；不要在 `<style>` 或 `style=` 里写内联样式（CSP 会拦）。
7. **测试**：`tests/regression/test_web_dom_contract.py` 与 `test_web_nav.py` 盯着页面骨架和导航；新页至少要能从导航进入、能在手机上从列表进详情再返回。

> 不要直接往 `index.html` 里塞大段脚本：CSP 只允许 `/static` 下的外链脚本，内联脚本与内联事件属性都会被浏览器拒绝。
