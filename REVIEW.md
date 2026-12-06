# GGBot 深度代码审查

> **维护说明（2026-12-07）**：本文是 2026-11-18 对提交 `a2137ec` 的历史审查快照，不是当前缺陷清单。
> 下表 P1 项与部分 P2 项已在后续版本修复，再审查前请先跑 `python tests/run_regression.py`，
> 不要直接从旧表重复排查。已复核修复：P1-1（记忆跨人/跨会话合并）、P1-2（`HH:MM` 到期）、
> P1-3（被动锚点校验消息时间）、P1-6（messages 索引 + 每秒计数缓存）、P2-6（同名 @ 认错人）、
> P2-10（记忆改写不更新归属/到期）；对应证据见 `tests/regression/` 的相关用例。
> 其余条目仍以当前代码为准复核后再引用。

- 审查对象：`D:\Data\Projects\GGBot`，`ggbot.__version__ = "3.5"`，提交 `a2137ec`（工作区干净）
- 审查日期：2026-11-18
- 方法：逐文件读代码 + 用项目自身的 venv 复现可疑路径 + 跑完 `temp/test_*.py` 全部 49 个脚本
- 结论口径：只写代码能证明、或已复现的问题；未逐行读过的模块在文末单列，不对其下断言

---

## 1. 结构与本轮审查的主链路

```mermaid
flowchart LR
  Q[QQ 网关<br/>GROUP_AT / GROUP_MESSAGE / C2C] --> R[_route<br/>去重 · 归一化 · 附件落地 / 识图 / ASR]
  R --> P[InboundOrchestrator<br/>权限闸门 · 入库 · 作息状态机 · 5–10s 聚合窗口]
  P --> D[TurnDecider<br/>open_turn 选被动锚点 / 过主动闸门]
  D --> C[ContextBuilder<br/>静态人设 + 历史窗口 + 相关记忆 + 本轮]
  C --> A[agent_loop<br/>≤6 轮 function calling]
  A --> O[Outbound<br/>拆行 · @ / 引用 · 被动失败降级主动]
  O --> S[(messages / reply_anchors / sends)]
  P --> T[Tasks 巡检<br/>每 15s 扫表]
  T --> D
  C --> M[MemoryStore<br/>embedding · 取代判定 · sweep]
  P --> H[HistoryArchiver<br/>窗口满时后台提炼]
  H --> M
  W[Web 面板<br/>/api/shell 每 1s] --> P
  O --> Q
```

这套分层是成立的：入站、决策、上下文、出站各有单一入口；发送只有一条通道；权限在 schema 裁剪之外还有执行期二次校验；锚点与发送回执落库，重启后不会从 `msg_seq=1` 重排。下面列的是这条链路里实际会出错的地方。

### 缺陷一览

| 编号 | 缺陷 | 触发条件 |
| --- | --- | --- |
| P1-1 | 记忆合并跨人、跨会话删除 | 两人/两群有近似条目，启动或手动 sweep |
| P1-2 | `HH:MM` 到期时间永不生效 | 写入时只给到分钟 |
| P1-3 | 被动锚点不校验消息时间 | 离线超过 5 分钟后上线回积压 |
| P1-4 | 降级主动绕过频控闸门 | 被动发送被平台拒 |
| P1-5 | 任务串行 + 单回合无总时限 | 多任务同点到期或 LLM 卡住 |
| P1-6 | `messages` 缺索引 + 每秒全表计数 | 消息表随运行时间增长 |
| P1-7 | 日志页每秒全量读 5MB | 打开日志页并勾选自动刷新 |
| P1-8 | 事件循环上的同步 DB I/O | 后台持锁或历史窗口较大 |
| P1-9 | 部署无 L5 owner | 当前配置即成立 |
| P2-1 | `bot_openid` 学不进当前进程 | 配置为空且收到 @ 事件 |
| P2-2 | embedding 超时不取消线程 | 向量服务慢/不可用 |
| P2-3 | 表情库固定 `.tmp` 并发写 | 面板刷新与发送同时发生 |
| P2-4 | SSRF 校验与连接两次解析 | 抓取恶意域名 |
| P2-5 | Windows 上 Bash 落到 WSL | 本机即成立 |
| P2-6 | `@昵称` 同名认错人 | 群内重名 |
| P2-7 | `_seen` 随机半区裁剪 | 消息量大、平台重推 |
| P2-8 | `config.json` 非原子写 | 保存途中崩溃/断电 |
| P2-9 | `_catch_up` 写回过期时间 | 规则串异常或超长停机 |
| P2-10 | 记忆改写不更新归属/到期 | LLM 判定为 update |
| P3-1 | 任务批量清理按 `due_ts` 过滤 | 面板/CLI 按时间清理 |
| P3-2 | 上下文组装里的同步 token 估算 | 历史窗口接近上限 |

---

## 2. 缺陷清单

### P1-1 记忆合并会跨人、跨会话删条目

**证据**：`ggbot/llm/memory.py:528-555`。`_merge` 直接对全库所有带向量的条目做两两余弦比较，没有按 `subject` / `session_id` / `type` 分组；命中阈值 `_tidy_threshold` 随库容量从 0.95 一路放宽到 0.86（`memory.py:42-48`）。

复现（用项目代码构造两条不同人的档案，向量相同）：

```
cross-subject merge -> ['a']
```

输入是 `小明 / 喜欢猫` 与 `小红 / 喜欢猫` 两条 profile，`sweep` 后只剩一条。这不是理论风险：两个不同的人说同一句短事实，embedding 余弦通常就在 0.95 以上；库越大阈值越低，越容易误合。

**影响**：结构化记忆被删且归属错乱。原始聊天记录还在 `messages` 里（归档不删消息），但被合并掉的那条不会再被检索/注入，要恢复只能从历史里重新提炼；如果两条属于不同人，留下的一条会把另一个人的事实算到当前 subject 上。

**修复方向**：合并前按 `(type, subject, session_id)` 分组；`subject` 非空时只允许同 subject 合并，`subject` 为空时要求同 `session_id`。跨组只做“提示重复”，不自动删。

---

### P1-2 到期时间写成 `YYYY-MM-DD HH:MM` 会静默变成“永不过期”

**证据**：`ggbot/llm/memory.py:83-92` 的 `normalize_expires` 只在长度恰好为 10 时补 ` 23:59:59`；16 字符的 `2026-11-20 10:00` 原样返回。`_as_ts`（`memory.py:72-80`）用 `%Y-%m-%d %H:%M:%S` 严格解析，16 字符解析失败返回 `None`；`is_expired` 见到 `None` 直接判 `False`。

复现：

```
normalize_expires('2026-11-20 10:00') -> '2026-11-20 10:00'
_as_ts('2026-11-20 10:00') -> None
is_expired(same) -> False
normalize_expires('2026-11-20') -> '2026-11-20 23:59:59'
```

**触发面**：当前唯一现实入口是 CLI 的 `--expires`（`ggbot/cli.py:416`，帮助写的是 `YYYY-MM-DD`，但传 `YYYY-MM-DD HH:MM` 不会被拒）；`commit`/`add`/`update` 的任何代码调用方只要传带时分、不带秒的字符串也会中。面板的记忆到期日是 `type="date"`（`static/js/memory.js:184`、`index.html:310`），只产生 10 字符；模型侧与归档只产出 `expires_in_days`（`llm.py:294-333`），由代码格式化到秒，都不触发。所以这是“低频但静默”的数据错误，不是高频路径。

**影响**：约定“到这天就作废”的近况/事件永久留在库里，持续被检索、持续占容量；用户看不到任何报错。

**修复方向**：归一化改成多格式解析（`%Y-%m-%d`、`%Y-%m-%d %H:%M`、`%Y-%m-%d %H:%M:%S`、ISO `T`），落库前统一输出到秒；解析失败不要静默放行，写入侧直接拒绝并回显原因。

---

### P1-3 被动锚点不校验消息时间，离线唤醒会用过期 `msg_id` 先撞一次平台

**证据**：`ggbot/core/outbox.py:84-93` 的 `pick` 只判断 `passive_ok` 与 `msg_id`，不判断消息 `ts` 是否还在 `PASSIVE_WINDOWS` 内；`_next_seq`（95-99）在锚点 `expires_at` 过期时把序号重置为 1，仍复用同一个 `msg_id`。

触发路径是确定存在的：`inbound.go_online_with_backlog`（`inbound.py:138-153`）把离线积压的最后一条塞进在线窗口，紧接着 `_schedule_flush` 跑回合。机器人离线超过 5 分钟（群）或 60 分钟（单聊）后自然上线，这条消息的被动窗口已经结束。

**影响**：每个“离线很久后上线”的会话，第一轮先发一次注定被拒的被动回复，再降级主动：多一次平台 API、多一条 `sends` 失败回执、多一条 warning；同时把 `msg_seq=1` 写回同一个 `msg_id` 的锚点，后续若再被选中还会重复撞。

**修复方向**：`pick` 对批次里的候选加 `ts >= now - window` 过滤；`_next_seq` 过期时不要复用旧 `msg_id`，直接判为无锚点。补一条测试：窗口外消息 `pick` 必须返回 `(None, 1)`。

---

### P1-4 被动失败降级主动绕过了本地频控闸门，也不计主动配额

**证据**：`ggbot/core/outbound.py:99-107` 被动发送异常后直接 `send_text(target, wire, scene, None, seq, ...)`，没有调用 `outbox.gate.block_reason`，成功后也没有 `gate.note`。`ctx["passive"]` 仍是 `True`，所以 `Outbox.commit_turn`（`outbox.py:185-190`）里的 `if not ctx.get("passive")` 不会执行，主动计数保持原值。

README 第 593 行的表述是“有还能用的锚点就被动回复，没有才问过主动频控闸门”；降级路径不在这个约束里。

**影响**：被动被拒越多的会话，越容易在本地配额之外继续发主动消息；平台侧仍可能拦，但本地账本失去意义，面板上的主动频控读数也不再可信。

**修复方向**：降级前走一次 `gate.block_reason`，成功降级后 `gate.note` 并把 `ctx["passive"]` 置 `False`（或单独记一个 `fallback` 计数）；配额满时直接放弃本条并记 `failed`，不要硬发。

---

### P1-5 任务巡检串行 + 单回合无总时限，慢任务会拖到后面的任务过期

**证据**：`tool/task/task.py:232-256`，`for row in await due_tasks(...)` 里逐条 `await self.run_task(...)`；`late` 在轮到时才用固定的 `now` 计算。`run_task` 内部是一整轮 `agent_loop`：最多 6 轮（`tool/__init__.py:133,157`），每轮 `llm.chat` 最多 3 次重试（`ggbot/llm/llm.py:123,134`），单次 HTTP 超时 120s（`llm.py:99-103`）。一轮最坏约 36 分钟；`due_tasks` 一次最多取 20 条（`storage.py:748-756`）。

**影响**：
- 多个群同一时刻到期（例如都排 18:00 daily），第一条慢回合会把后面的全部推迟；下一轮 tick 用新的 `now` 重算，超过 `miss_grace_sec=300` 的一次性任务转 expired、周期任务跳过这一场，即使它本可以正常跑。
- 一条卡死的 LLM 请求能让整个任务表停摆，所有会话的定时任务一起延迟。

**修复方向**：巡检改成有界并发（`asyncio.gather` + `Semaphore(2~3)`），每条任务开始时重算 `late`；给单场任务加总 deadline（例如 `agent_loop` 传入 `deadline_sec` 或 `asyncio.wait_for`），超时按 `error` 落账而不是无限等。

---

### P1-6 `messages` 只有 `msg_id` 索引，而 `/api/shell` 每秒触发至少四次全表计数

**证据**：
- `storage.py:101-103` 的索引只有 `idx_messages_msg_id`、两个 tasks 索引；`messages.session_id`、`messages.reply_state` 都没有索引。
- `count_backlog`（`storage.py:526-535`）是 `SELECT COUNT(*) ... WHERE reply_state=?`，全表扫。
- `stats()`（`storage.py:1039-1051`）里 `COUNT(*) FROM messages`、`messages_today`、`waiting` 三条都要扫全表。
- `/api/shell`（`ggbot/web/resources.py:61-72`）每秒调用 `presence.status()` 与 `storage.stats()`；`PresenceManager.status()`（`manager.py:106`）里还有一次 `count_backlog`。
- `messages` 没有任何保留策略：全项目只有两处 `DELETE FROM messages`（`storage.py:327` 清单个会话、`544` 清整库），没有按时间或条数退场。

**当前状态**：库里只有 56 条消息，所以现在测不出卡顿。但群全量消息是常开的，历史只增不减；到十万级时，每秒至少四次全表 `COUNT` 会变成固定的 CPU 与 I/O 开销，而且这些查询都跑在事件循环线程上。

**修复方向**：先加 `(session_id, id)` 与 `(reply_state)` 索引；`/api/shell` 的计数改缓存（例如 5s TTL）或增量维护；给 `messages` 定保留策略（按会话保留最近 N 条或 N 天，归档游标之前的老消息可以退场）。

---

### P1-7 日志页每秒全量读 5MB 日志，且在事件循环里同步解析

**证据**：
- 前端日志页 1 秒轮询一次：`static/js/refresh.js:12` 的 `PAGE_LIVE = { dash: 5000, task: 5000, logs: 1000 }`，`poll.js:23-27` 按这个间隔重载；外壳本身还有 1 秒一次的 `/api/shell`（`poll.js:11-13`）。
- `_ds_logs`（`readers.py:100-130`）在筛选时调用 `tail_log(log_file, None, level)`，`lines=None` 表示不截断；`tail_log`（`logging_setup.py:119-144`）每次 `open` 后用 `[ln for ln in f]` 读完整文件。
- 日志轮转上限 `maxBytes=5MB, backupCount=5`（`logging_setup.py:90`），单文件最大 5MB。
- `_ds_logs` 是 `async def`，但 `tail_log` 是同步调用，没有 `to_thread`。

**影响**：每打开一个日志页，每秒一次 5MB 读盘 + 逐行解析 + 正则匹配；多开几个面板成倍放大。DEBUG 级别下日志增长快，这个开销会直接表现为消息处理延迟抖动。

**修复方向**：按字节从文件尾部读固定窗口（例如 256KB），或维护增量 offset 只读新增行；把解析放到 `to_thread`；筛选时先在尾部窗口内筛，再按需扩大。

---

### P1-8 事件循环上还有一批同步 SQLite / 文件 I/O

**证据**（都在 `async` 调用链里直接执行同步存储操作）：
- `outbound.py:73-74`：每发一条正文 `storage.add_message`。
- `decision.py:135,138,148,150`：回合结束 `finish_backlog`。
- `inbound.py:251`：窗口溢出时 `mark_backlog_read`，逐条 UPDATE。
- `context.py:141-142`：`history_window` 同步 `get_recent_messages`，`limit` 到 1024+；由 `assemble` 在 `context.py:187` 同步调用。
- `resources.py:66-67`：`/api/shell` 的 `presence.status()` + `storage.stats()`。
- `readers.py:142`：`_ds_tasks` 的 `count_tasks`；`readers.py:185`：`_ds_memories` 的 `count_memories`。
- `manager.py:106`：`status()` 里的 `count_backlog`。

存储层每个操作新建连接（`storage.py:200-216`），`timeout=30`，并且所有操作共用一把 `threading.RLock`。一旦后台归档/记忆扫描/面板大查询持锁，事件循环上的下一个 `add_message` 或 `status()` 要排队等锁；等待超过 30s 就是 `database is locked`。

**修复方向**：读路径统一包 `asyncio.to_thread`；或换 `aiosqlite`，把连接与锁限制在单一 DB 线程。面板的只读查询用独立只读连接，避免和写路径抢同一把锁。

---

### P1-9 当前部署没有任何 L5，聊天侧的管理/运维工具全部不可用

**证据**：
- `db/config.json`：`permissions.owners = []`，`permissions.default_level = 2`。
- `db/ggbot.db` 的 `actors` 只有一行：`('54019C24', None, 2, None)`。
- `Permissions._bootstrap`（`auth.py:37-45`）只把 `owners` 补成 L5；`resolve`（47-66）对未登记用户返回 `default_level`。
- 各工具门槛：`bash = 5`（`tool/core/bash.py:95`），管理员工具 L5，任务类 L4，`send_email` L3；搜索/抓取/存表情 L2。

**影响**：当前实例里没有主体能达到 L3，`/reset`、任务管理、邮件、bash 在聊天侧全部被拒；同时所有陌生群成员默认 L2，可以调用 search/fetch/send_emoji/kv 这类工具。面板仍由 token 保护，不受此影响。

这不是代码 bug，是部署状态与默认策略的组合；但它决定了“谁能用机器人做什么”，应作为配置项显式确认，而不是留空。

**修复方向**：至少把主人 openid 填进 `permissions.owners`；评估 `default_level` 是否应为 1（受限），把 L2 留给明确登记的人。

---

### P2-1 `bot_openid` 自动学习写不进当前进程

**证据**：`qq/bot.py:405-418` 的 `_learn_bot_openid` 调用 `self.cfg.set_by_path("bot_openid", mid)` 并 `save()`；`Config.__init__` 在 `config.py:137-141` 把 `qq` 建成一个新 dict（`self.qq = {...}`），不是 `self.data` 的引用；`_mentioned_self` 在 `qq/bot.py:393` 读的是 `self.cfg.qq`。复现：

```
set_by_path -> True | data: CAFEBABE... | cfg.qq: ''
```

另外 `bot.py:412` 要求 `mid.lower().startswith("robot")`，而当前配置里的 `bot_openid` 是 32 位 hex（`ef8259...`），两者不是同一个命名空间。README:215/335 把“只认 robot 开头”写成了既定行为，但真实事件里的 id 形式需要以日志核实。

**影响**：`bot_openid` 为空、且开放平台订阅了 `GROUP_AT_MESSAGE_CREATE` 的部署，第一条 @ 事件学到的 id 只写进文件，本进程仍然认不出全量消息里的 @；必须重启一次才生效。若平台给的不是 `robot` 前缀，则连文件都写不进去。当前配置已有 `bot_openid`，所以这个缺陷在本机是潜伏状态。

**修复方向**：`Config.qq` 改成每次从 `self.data` 现读的属性，或 `set_by_path` 后同步刷新快照；学习条件改为“与内容里 `<@...>` 的实际格式一致”，并在学习后立即用 `_mentioned_self` 回验一次。

---

### P2-2 记忆检索 5 秒超时不取消线程，线程池会被慢 embedding 占满

**证据**：`context.py:160-164` 用 `asyncio.wait_for(asyncio.to_thread(self.memory.search, ...), 5.0)`；超时只是放弃等待，线程继续跑。`MemoryStore` 的客户端 `timeout=60`、`max_retries=0`（`memory.py:136-138`），`_request` 自己再重试 3 次并 `sleep`（`memory.py:159-173`），单次检索最坏约 3 分钟。

**影响**：默认线程池容量有限；多个会话同时命中慢 embedding 时，线程被这些已经超时的检索占住，后面排队的 `to_thread`（归档、面板 DB 读、邮件）一起延迟。表现是“机器没死，但所有异步任务都变慢”。

**修复方向**：给 embedding 用独立的有界线程池/信号量；HTTP 客户端超时降到 5–10s，重试次数与聊天回合解耦；或改成原生 async 客户端，让 `wait_for` 真正取消请求。

---

### P2-3 表情库 JSON 写入使用固定临时名，并发 flush 会互相覆盖

**证据**：`tool/emoji/_emoji_store.py:385-393` 的 `_write_json` 用 `path.with_suffix(path.suffix + ".tmp")`，两个并发 `flush` 会写同一个临时文件，随后 `tmp.replace(path)` 可能一个成功、一个 `FileNotFoundError`，或者后写的内容覆盖先写的更新。`flush` 的调用点本身就混了两条执行路径：`emoji.py:90`、`242` 是 `await asyncio.to_thread(self.store.flush)`，`emoji.py:140`、`183` 是事件循环上的直接 `self.store.flush()`。

**影响**：表情描述、使用计数、向量索引偶发丢失；错误只在日志里出现一次，不影响主流程，所以很难被发现。

**修复方向**：临时名带 uuid/pid；用一把进程内锁串行化写；或改成 SQLite（已经有 kv.db 的先例）。

---

### P2-4 SSRF 防护存在 DNS 重绑定 TOCTOU

**证据**：`tool/web/web.py:66-91` 用 `socket.getaddrinfo` 解析并校验公网 IP，随后 `urllib` 在 `_open`（104-114）里重新解析并连接；重定向 handler 每一跳都重新校验（94-101），但校验与真正连接仍是两次解析。Playwright 侧 `_guard_route`（240-253）同样是“先解析校验，再 `route.continue_()` 让浏览器自己解析”。

**影响**：攻击者控制的域名可以在两次解析之间把记录切成 `127.0.0.1`，绕过校验访问本机服务。这是加固缺口，不是已经可利用的漏洞；需要模型主动抓取恶意域名才会触发。

**修复方向**：解析一次后把 IP 固定下来连接（自定义 opener / `http.client` 指定 IP + Host 头），或走带出口策略的代理；Playwright 侧用 `route.fulfill` 代理请求，或限制到独立网络命名空间。

---

### P2-5 Bash 工具在 Windows 上会落到 WSL，不是代码注释里说的 Git Bash

**证据**：
- `tool/core/bash.py:140-142` 只做 `shutil.which("bash")`，错误提示写的是“Windows 需要装 Git Bash”。
- 本机解析到 `C:\Windows\system32\bash.exe`，`bash --version` 是 `GNU bash 5.2.21 (x86_64-pc-linux-gnu)`，即 WSL。
- 测试结果：`test_bash.py` 在 `test_output_cap`（`temp/test_bash.py:121`）失败，整脚本 72.7s（60s 超时）；`test_deploy_scripts.py` 的 `bash -n deploy\deploy_server.sh` 报 `No such file or directory`，因为 WSL 看不到 `D:\` 这种 Windows 路径。
- `_kill_tree`（`bash.py:57-70`）在 Windows 用 `taskkill /F /T /PID` 收进程树；WSL 里的 Linux 子进程不一定在这棵 Windows 进程树里，超时后可能留下 `sleep` 之类的残留（未实测，属风险提示）。

**影响**：同一个工具在不同 Windows 机器上行为不一致（Git Bash vs WSL）：路径语义、命令可用性、编码都不同；中文输出经 `encoding="utf-8"` 解码可能乱码。运维类工具给出错误结果比报错更危险。

**修复方向**：显式区分并拒绝 WSL（`bash -c 'uname -s'` 探测或看 `bash.exe` 路径），要求 Git Bash 并写死路径；或在 Windows 上改用 PowerShell 工具，Bash 只保留给 Linux/macOS。

---

### P2-6 `@昵称` 反查按“最近一条同名消息”取 openid，同名会 @ 错人

**证据**：`storage.find_sender_openid`（`storage.py:446-472`）先按 `sender_name` 在本会话找最近一条 user 消息，找不到再全库找，最后查 `actors.name`；`Outbound._apply_mentions`（`outbound.py:126-140`）把命中的昵称直接换成 `<qqbot-at-user id="...">`。

**影响**：群里两个“小王”时，机器人可能 @ 到最近发言的那个；如果目标不在群，markdown 发送可能被平台拒，退回普通文本后 @ 丢失（README 第 146 行有这条回退日志）。

**修复建议**：上下文里的发送者标签已经带了 `#4位id`（`context.py:29-39`），@ 语法也应优先接受 `@昵称#4位id` 或 openid 后缀；纯昵称命中多条时让模型澄清，不要猜。

---

### P2-7 `_seen` 去重集合按“随机半区”裁剪

**证据**：`qq/bot.py:244-245`，`self._seen = set(list(self._seen)[-self._max_seen // 2:])`。set 无序，切片出来的不是最近一半。

**影响**：被丢掉的多是仍在活跃的消息 id；平台重推时内存未命中，转去 `message_exists` 查库（`bot.py:241`）。正确性有 DB 兜底，代价是每条重复消息多一次 SQLite 查询，且 `_seen` 的“最近 5000 条”语义不成立。

**修复方向**：用 `collections.OrderedDict` / `deque + set` 做 LRU；或直接只依赖 DB 唯一索引，删掉内存集合。

---

### P2-8 `config.json` 非原子写入，崩溃会留下半截文件

**证据**：`config.py:376-380` 直接 `open(path, "w")` 后 `json.dump`；写一半崩溃就是截断的 JSON。写入点有两个：面板 `POST /api/config`（`web/settings.py:100-114`，`async def`，跑在事件循环）与 `_learn_bot_openid`（网关协程），正常运行时同线程、不会并行。

**影响**：进程在 `json.dump` 中途崩溃/断电，下次启动读到的就是半个文件；`set_by_path` 对缺失键返回 `False`，面板会表现为“保存没生效”，但没有明确指出是键不存在。当前两处写入都在事件循环上，并发写不是现实风险；一旦以后把面板保存挪进线程池，就需要补锁。

**修复方向**：临时文件 + `os.replace` 原子替换；`apply_setting` 对 `False` 区分“键不在白名单/键不存在/类型不对”；若保存移到线程，加进程内 `threading.Lock`。

---

### P2-9 `_catch_up` 在规则算不出下一场时会把同一个过期时间反复写回

**证据**：`tool/task/task.py:221-230`，`pushed = advance(nxt, rule)` 为假时 `break`，`nxt` 仍是原来的 `due_ts`；调用方 `tick`（246-247）把它交给 `skip_task`，写回的仍是过去时间。下一轮 tick 再次判 `late`、再次 skip。

**触发条件**：`advance` 对损坏/非法的 `rule` 串返回 `0/None`。正常创建路径有 `parse_rule` 校验，所以这是防御性缺口；但数据库是长期存在的，手工改库或旧版本写入的异常规则会命中。

另外 `skipped < _REPEAT_MAX_SCAN(5000)` 的上限意味着超长停机后（例如 `every:5m` 停机 17 天以上），一次 tick 补不完，会连续多轮 skip，期间该任务一直占着 due 队列。

**修复方向**：`pushed` 为空时直接把任务置 `failed`（附原因），不要写回原时间；`skip_task` 前断言 `nxt > due_ts`。

---

### P2-10 记忆“改写”路径不更新 `subject` / `expires_at`

**证据**：`memory.py:438-441`，`action == "update"` 时只调用 `self.update(target_id, content, f["importance"])`；`MemoryStore.update`（465-493）虽然支持 `subject` 与 `expires_at`，但这里没传。新事实带的归属与到期时间被丢掉，旧条目的到期时间继续生效。

**影响**：模型判定“这条是改写”的时候，原本要改成“关于另一个人”或“延长期限”的语义没有落地；可能出现改完内容却按旧到期日被清掉。

**修复方向**：`update` 调用补齐 `subject`、`expires_at`（空值语义要与 `update` 的“不动/清空”约定区分清楚）。

---

### P3-1 `purge_tasks(before_ts)` 用 `due_ts` 过滤，和文档说的“落定时间”不一致

**证据**：`storage.py:874-896` 的 docstring 与参数名暗示按落定时间清理，SQL 实际是 `due_ts<=?`。一条每天跑的任务，昨天的 `due_ts` 会被今天的清理命中，即使它刚刚才跑完。

**修复方向**：改用 `COALESCE(last_fired_at, fired_at, created_at)`，与 `delete_terminal_before` 保持同一口径。

---

### P3-2 上下文组装里还有两处同步 CPU 工作

**证据**：`context.py:187` 同步取历史，`context.py:201` 同步 `estimate_messages_tokens`。历史上限 1024 条时，每轮都在事件循环上做一次 JSON 反序列化（`attachments`）与逐字符 token 估算。

**影响**：单次几毫秒到几十毫秒；高频群聊时会叠加到回复延迟里。不是首要问题，但和 P1-8 是同一类。

---

## 3. 测试与工程化

49 个 `temp/test_*.py` 串行跑完（同一 venv、同一工作目录），结果：

```
46 个 exit=0
 3 个 exit=1

test_bash.py            72.7s  test_output_cap 断言失败（WSL bash 下 seq/printf 行为不同）
test_deploy_scripts.py   3.1s  bash -n deploy\deploy_server.sh -> No such file（WSL 看不到 D:\ 路径）
test_web_rate.py         1.1s  ModuleNotFoundError: ggbot（脚本自身没有 sys.path 引导）
```

慢测试：`test_bash` 72.7s、`test_storage_fd` 48.6s、`test_memory_archive` 29.2s。

结论：
- 没有功能性回归；3 个失败都能归因到环境（WSL）或测试脚本自身（路径/导入），不是产品代码在本机跑错。
- 但测试套件在目标 Windows 上不是绿色，且没有统一 runner（未安装 pytest，每个脚本自己插 `sys.path`）。CI 上应把“环境相关”的用例显式 skip 或改用平台断言，而不是让它们以失败形态存在。
- `test_bash` 的 60s 超时同时说明：一条不兼容的命令会占用一个完整超时窗口，工具调用侧没有更短的探测。

---

## 4. 已验证不成立的怀疑

这几条在阅读时像问题，核对后确认口径正确，不再列为缺陷：

- `Tasks.add` 的 `max_pending`：`count_tasks` 默认 `status="pending"`（`storage.py:714`），历史行不会把配额吃掉。
- `Storage` 的连接泄漏：每次操作 `_conn()` 都 `close`（`storage.py:200-216`），`test_storage_fd` 通过。
- `reply_state` 五态与历史窗口：`waiting` 被排除在历史之外（`context.py:144-146`），与本轮消息不重复。
- 记忆容量读数：`usage.countable` 扣掉到期与淡出，和 `_to_delete` 的前两步同口径；`over_cap` 不扣是刻意的（还没扫描，条目仍在库里）。
- SQL 注入面：动态 SQL 只拼白名单条件片段与固定列名，值全部参数化；没有 `shell=True` / `eval` / `pickle`。
- 媒体来源限制：本地文件只允许 `temp/`（排除 `logs/`）与 `tool/emoji/` 图片扩展名，配置、数据库、日志发不出去（`outbox.py:206-245`、`tool/email/email.py:111-141`）。
- `bot_openid` 当前实例：配置里已有值，`_mentioned_self` 的精确比对可用；缺陷 2.1 是“空配置时自动学习不生效”，不是“现在完全认不出 @”。

---

## 5. 修复顺序

1. **数据不可逆**：合并分组（P1-1）+ 到期归一化（P1-2）。这两条改动小，收益是“不再悄悄丢记忆/留垃圾”。
2. **线上可用性**：任务并发与 deadline（P1-5）+ 锚点时间校验与降级闸门（P1-3、P1-4）。
3. **规模与延迟**：messages 索引与保留策略、`/api/shell` 计数缓存（P1-6）；日志增量读（P1-7）；同步 I/O 下线程（P1-8）。
4. **安全与部署**：补 L5 owner、复核 `default_level`（P1-9）；SSRF 固定 IP（P2-4）；Bash 探测/拒绝 WSL（P2-5）。
5. **一致性细节**：`config` 原子写（P2-8）、表情库写锁（P2-3）、`_seen` LRU（P2-7）、记忆改写字段（P2-10）、`purge` 时间口径（P3-1）。

验收建议（可直接落成测试）：
- `normalize_expires` 覆盖 `YYYY-MM-DD`、`YYYY-MM-DD HH:MM`、带秒、ISO `T` 四种输入，落库后 `is_expired` 结果与预期一致。
- `_merge` 在两个不同 `subject` 的相同文本上必须返回空列表；同 subject 近似条目才允许合并。
- `AnchorLedger.pick` 给一条 `ts` 在窗口外的消息，必须返回 `(None, 1)`。
- 被动发送抛异常时，`sends` 里出现 `fallback` 之前必须有一次 `gate.block_reason` 判定；配额满时不得发出。
- `Tasks.tick` 用两个 synthetic 慢任务验证并发上限与 `late` 重算；单任务超过 deadline 必须落 `error`。
- `EXPLAIN QUERY PLAN` 验证 `count_backlog` 与 `get_recent_messages` 走索引。
- `bash` 工具在 Windows 上对 WSL 的 `bash.exe` 返回明确错误，而不是执行出错误结果。

---

## 6. 覆盖边界

逐行读过：`main.py`、`ggbot/core/{config,storage,outbox,outbound,auth}.py`、`ggbot/core/presence/{inbound,decision,context,archiver,manager}.py`、`ggbot/qq/bot.py`（路由与去重段）、`ggbot/llm/{llm,memory}.py`、`tool/{__init__,task/task,task/_rule 的调用面,core/bash,kvdb/kvdb,email/email,web/web 的抓取与浏览器守卫}`、`ggbot/web/{resources,readers}.py`、`static/js/{poll,refresh}.js`。

抽读/未逐行：`tool/media/voice_clone.py`、`tool/media/gen.py` 的生成细节、`tool/emoji` 的匹配器与索引构建、`ggbot/web/{guards,server,settings}.py`、`ggbot/cli.py` 第 200 行以后、`deploy/` 脚本本身、其余前端渲染脚本。

因此本报告不对这些未读部分下结论；如果要做第二轮，优先看 `voice_clone` 的外部进程/文件边界、`gen.py` 的落盘路径，以及 `guards.py` 的会话与限流实现。
