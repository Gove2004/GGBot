# Web 面板

> 返回 [文档中心](index.md)。面板的布局、十个页面、登录与安全、HTTP API、前端文件结构与加页约定。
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

- 每个页面都有一个 `.master-detail[data-ws="<页名>"]` 工作区，里面固定是 `.list-pane` 与 `.detail-pane`。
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

- `nav.js` 的 `setMobileLevel(level)` 切类；`switchPage()` 进页时强制回到 `m-list`，所以从侧栏进“会话”一定先看到列表。
- 列表与详情互斥：`.master-detail.show-detail .list-pane { display: none }`，详情占满顶栏以下整屏。
- 设置页这类“右栏本身要滚”的页面，详情层单独给滚动容器。
- 顶部 `#m-back` 只在列表/详情层出现；返回时先收起详情，再调页面自己的 `WS_BACK` 钩子清选中。

> 这套布局由 `layout.css` 与 `responsive.css` 承担；断点只在 `responsive.css`，颜色与尺寸令牌只在 `base.css`。

---

## 十个页面

| 分组 | 导航名 | 页面键 | 页面内容 |
|---|---|---|---|
| 现场 | 仪表盘 | `dash` | 在场状态（在线窗口、倒计时、值班带）、本次启动调用与费用、运行环境（模型 / 路径 / 日志等级 / 数据规模） |
| 现场 | 日志 | `logs` | 最近 2MB 日志的控制台视图：等级门槛、会话筛选、内容搜索、逐条详情；自动刷新可关 |
| 对话 | 会话 | `sessions` | 全局跨会话时间线 + 会话列表；点会话看清原始消息、附件、最近出站；可清空该会话上下文、删除会话、把全局历史整理进记忆 |
| 对话 | 日程 | `schedule` | 今天的时间线（`plan` 块，当前时段高亮）+ 待触发 / 周期日程（`task`）；按状态、会话、关键词筛选，可改时间与正文、取消、删除、清理历史 |
| 知识 | 记忆 | `memory` | 长期记忆平铺台账：保留分、检索、写入、编辑、删除、合并相似、遗忘扫描、接近上限提示 |
| 知识 | 表情包 | `emojis` | 本地素材库浏览、按描述搜索、查看大图、改描述、删除、上传；显示发过几次与当前检索方式 |
| 知识 | 人设 | `persona` | 编辑 `models.chat.system_prompt`（所有会话共用），可一键填入内置默认、重载、保存；只读查看内置默认 |
| 配置 | 设置 | `settings` | 八组配置：LLM 请求、模型接入、识图、费用单价、在场与窗口、回复节奏、上下文与积压、生活日记 |
| 配置 | 用户 | `permissions` | 成员等级列表与新建：openid、备注名、等级 0–5；等级决定能触发哪些工具 |
| 配置 | 工具 | `tools` | 按分类 chips 过滤的工具卡：说明、启停、门槛下拉 1–6；`ai_facing=false` 的工具标“仅运维” |

> 导航标签是 **用户** 与 **工具** 两页，不再合并成“工具与权限”一页。

### 设置页的八个分组

| 分组 | 主要字段 |
|---|---|
| LLM 请求 | `models.chat.request.temperature` / `top_p` / `max_tokens` / `thinking` |
| 模型接入 | chat / aux / vision / embedding 四个角色的服务商、`base_url`、模型、`api_key`（只写不读）；连接参数需重启 |
| 识图 | `models.vision.enabled` / `thinking` / `max_chars` / `max_tokens` / `timeout_sec` / `prompt`；`timeout_sec` 标“需重启” |
| 费用单价 | `models.chat.pricing.*`（每百万 tokens 单价、高峰时段、闲时倍率） |
| 在场与窗口 | `behavior.presence.mode`（window / legacy）、唤醒间隔、默认在线、每轮续期、单次上限、会话间隔、每轮读几条、过期阈值、名字、各类立即开窗开关、回复闸门、允许主动发送 |
| 回复节奏 | `behavior.reply.segment_gap_sec` / `debounce_sec` / `debounce_max_sec` |
| 上下文与积压 | `models.chat.context.*`（历史窗口、tokens 预算、归档、消息格式）、`behavior.backlog.*`、`web.log_level` |
| 生活日记 | `life.enabled` / `life.max_writes_per_day` |

保存走 `POST /api/config`：只接受 `ggbot/core/config.py → ALLOWED_SETTINGS` 白名单里的键，逐项校验类型与范围，返回 `updated` / `rejected`；`models.*` 的连接字段走 `POST /api/models` 专用入口。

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
| 密钥 | 所有回执经 `mask_secrets` 递归脱敏，密钥字段显示 `***`；`api_key` 只写不读 |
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
| GET | `/api/page/{name}` | 一次拉齐某一页：`dash` / `logs` / `sessions` / `schedule` / `memory` / `emojis` / `persona` / `settings` / `permissions` / `tools` |
| GET | `/api/sessions/{sid}/messages` | 会话消息分页（`limit`、`before_id`）；全局会话是聚合视图 |
| GET | `/emoji/{rel:path}` | 表情缩略图 / 原图（Cookie 鉴权，限定素材根目录与图片扩展名） |

### 写

| 方法 | 路径 | 作用 |
|---|---|---|
| DELETE | `/api/sessions/{sid}/context` | 清空该会话消息与出站记录（不动长期记忆与全局游标） |
| DELETE | `/api/sessions/{sid}` | 删除会话（连它的日程一起删，记忆保留） |
| POST | `/api/context/archive` | 把全局游标之后的全部历史提炼进长期记忆；消息保留、只推游标；某批失败返回 409 |
| POST | `/api/emojis/import` | 上传表情素材（原始字节，`?name=…`） |
| PUT / DELETE | `/emoji/{rel:path}` | 改描述 / 删除素材（连图片文件一起删） |
| POST | `/api/schedules/{rid}/cancel` | 取消日程 |
| PUT | `/api/schedules/{rid}` | 改下一次到期时间与正文 |
| DELETE | `/api/schedules/{rid}` | 删除单条日程 |
| DELETE | `/api/schedules` | 批量清理历史（拒绝没有筛选条件的删除） |
| POST | `/api/schedules/sweep` | 按保留期清理历史 |
| POST | `/api/memories` | 写入记忆 |
| PUT / DELETE | `/api/memories/{memory_id}` | 编辑 / 删除一条记忆 |
| POST | `/api/memories/similar` | 预览相似分组（不落库） |
| POST | `/api/memories/merge-similar` | 合并相似分组 |
| POST | `/api/memories/sweep` | 遗忘扫描 |
| DELETE | `/api/memories` | 按条件整组删除（可带筛选） |
| POST | `/api/tools/{name}/toggle` | 启停工具（共享配置的工具不允许单独启停） |
| POST | `/api/tools/{name}/level` | 改工具门槛 1–6 |
| POST | `/api/actors` | 新建 / 更新成员等级 |
| POST | `/api/config` | 白名单配置热更新 |
| POST | `/api/models` | 模型连接字段专用写入（含 `api_key`，只写不读） |
| POST | `/api/system-prompt` | 保存人设 |

> 受保护路由统一挂 `Depends(authenticated)`，新增接口只要用 `protected_router()` 就自动带鉴权。

---

## 前端文件结构

```
ggbot/web/static/
├── index.html          # 登录屏 + 应用外壳 + 十个 <section id="page-*"> + 通用弹窗
├── img/ggbot.png       # favicon / 登录卡 / 侧栏品牌标 / README 同一份
├── css/                # 6 个样式表，引用顺序 = 层叠顺序
│   ├── base.css        #   颜色与尺寸令牌（:root 暗色，[data-theme="light"] 浅色）
│   ├── login.css
│   ├── components.css
│   ├── layout.css      #   外壳、侧栏、顶栏、三栏工作区
│   ├── pages.css
│   └── responsive.css  #   唯一断点文件（900px 等）
└── js/                 # 20 个经典脚本（无打包、无 module），加载顺序即执行顺序
    ├── theme.js        #   在 <head> 内，抢在首帧前定主题
    ├── util.js         #   PAGE_META、选择器与转义
    ├── api.js          #   fetch 封装、401 处理
    ├── ui.js           #   toast / modal / 表单控件
    ├── auth.js poll.js fmt.js
    ├── nav.js          #   页面切换 + 三级钻取 + wsSelect/wsBack
    ├── dash.js sessions.js memory.js emojis.js settings.js
    ├── persona.js tools.js permissions.js logs.js schedule.js
    ├── refresh.js      #   /api/page 调度、PAGE_LIVE、reloadPage
    └── events.js       #   事件绑定、hashchange、DOMContentLoaded
```

- 每页脚本负责把 `[data-page]` 的 DOM 画出来，写操作走 `api.js`，完成后调 `reloadPage()` 重新拉这一页。
- 只有 `schedule`（5 秒）与 `logs`（1 秒）挂自动刷新定时器（`PAGE_LIVE`）；其余页面进出才拉，避免把用户正在编辑的内容冲掉。
- `util.js` 的 `PAGE_META` 是页面键、标题、副标题的唯一来源；`nav.js` 用 `#page-<键>` 找页面。

---

## 加一页 / 改一页的约定

新增页面按下面顺序改，缺一处就会“点了没反应”或“页面空白”：

1. **`index.html`**：在对应导航分组加 `<button class="nav-item" data-page="xxx">`；在 `<main class="content">` 加 `<section id="page-xxx" class="page hidden">`，内部按三栏放 `.master-detail[data-ws="xxx"]` → `.list-pane` + `.detail-pane`。
2. **`util.js`**：在 `PAGE_META` 加 `xxx: ["导航名", "副标题"]`。
3. **后端 `ggbot/web/readers.py`**：在 `PAGES` 注册 `xxx: [_ds_xxx]`，实现 `_ds_xxx(p, q)` 返回这一页的整份数据。没有注册会 404「没有这一页」。
4. **新增 JS**：写 `static/js/xxx.js`，渲染逻辑挂在 `PAGE_RENDER.xxx`，必要时在 `WS_SELECT.xxx` / `WS_BACK.xxx` 里处理列表选中与返回；在 `index.html` 的脚本区按顺序引入。
5. **`refresh.js`**：如果这一页的数据会自己变，在 `PAGE_LIVE` 加刷新间隔；否则不要加。
6. **样式**：新组件放 `components.css` / `pages.css`；断点只进 `responsive.css`；不要在 `<style>` 或 `style=` 里写内联样式（CSP 会拦）。
7. **测试**：`tests/regression/test_web_dom_contract.py` 与 `test_web_nav.py` 盯着页面骨架和导航；新页至少要能从导航进入、能在手机上从列表进详情再返回。

> 不要直接往 `index.html` 里塞大段脚本：CSP 只允许 `/static` 下的外链脚本，内联脚本与内联事件属性都会被浏览器拒绝。
