# 日程模块详细设计稿

> **本文是设计稿，不是当前实现的说明。** 已落地部分以 [参考手册](reference.md) 的「日程（schedule）」与代码为准。
> **2026-12-22 更新：预写日记（AI 每日日程自我编排）已整体移除。** 下文「把预写日记合并进日程」「`kind='plan'` / `origin='ai_nightly'` / `day_script` 生成 plan」「面板今天的时间线」等设计均已作废——现在 `schedules` 只保留用户-facing 的 `kind='task'` 任务/提醒，`plan` 行与 `life` 配置由迁移 `0007_remove_life_plan` 清理。本文保留作设计来源 archive。
> 注：文中提到的「系统会话」「全局会话」面板视图已于 2026-12-19 调整——会话页只列真实聊天会话，系统/全局聚合不再作为会话暴露；「上下文」页改为按会话现算的实时读数（系统提示词 / 工具 / messages），不再是跨会话历史时间线。
>
> 目标：把「预写日记」和「定时任务」合并成一套日程系统。
> 日程既可以由别人安排，也可以由 AI 根据最近事件编撰新一天的日程，或临时自己安排；
> 这里的「梦」只是内部说法，指的是 AI 编排日程，不是朦胧梦境或散文。
> 到点不再只有「跑一个任务回合」这一种结果，而是先变成一条记录，再决定要不要唤醒 AI。

---

## 1. 背景

现在系统里有两条并行但相似的时间线：

| 模块 | 存储 | 形态 | 到点行为 |
|---|---|---|---|
| 预写日记 | `schedules`（`kind=plan`） | 一天十来个连续时间块 | start 时把当前块注入上下文，不做事 |
| 定时任务 | `schedules`（`kind=task`） | 单点或周期触发 | 到点先记录，`wake=1` 才开完整回合 |

两者都在回答「什么时候、做什么」，但：

- 数据结构不同，面板要维护「生活」和「任务」两个页面；
- 触发语义不同，日记是注入，任务是跑回合；
- 日记不能带动作，任务没有白天时间线；
- 任务到点一定跑模型，哪怕只需要留一条记录；
- AI 不能自然地「根据最近事件编撰下一天日程」或「临时给自己排一件事」。

合并后的核心原则：

> **记录是事实，唤醒是策略。**

到点先写一条记录；只有明确需要 AI 行动时才唤醒回合。

---

## 2. 目标与非目标

### 2.1 目标

1. 一张 `schedules` 表统一承载计划与任务；AI 编撰的日程也是 plan。
2. 到点统一先落一条系统会话记录，格式为三段式：
   `系统#0000|日程状态|内容`（不再带时间前缀）。
3. `wake=true` 或带 `action` 的日程才开回合；其余只记录。
4. 支持来源区分：别人安排、AI 夜间编排、AI 临时自排。
5. 预写日记变成「AI 编撰的当天 plan 日程」，当前块仍注入上下文。
6. 旧 `tasks` 和 `life_days` 一次性迁进 schedules，随后删表（26.12.3 已完成）。
7. 面板合并为「日程」页；系统会话成为所有触发的记录落点。

### 2.2 非目标

- 不做自然语言时间解析；时间仍由 `when` 固定写法或面板绝对时间写入。
- 不做复杂日历 RRULE；只保留现有 `daily / weekdays / weekly / monthly / every:Nm`。
- 不做多时区；沿用服务器本地时间。
- 不在第一阶段做「AI 自主修改别人日程」；只允许取消自己创建的。

---

## 3. 核心概念

### 3.1 两种 kind

| kind | 用途 | 时间形态 | 默认 wake | 记录标签 |
|---|---|---|---|---|
| `plan` | 预写日记、白天时间块、AI 编撰的整日日程 | 区间 `start_ts`–`end_ts` | false | 日程状态 |
| `task` | 别人或 AI 安排的待办/提醒 | 单点或周期 | true | 日程任务 |

`kind` 只决定默认值和展示，不决定能不能带 `action`。
一个 `plan` 理论上也可以带 action，但第一阶段不做。

**没有 `dream` 类型。** 所谓「做梦」是内部叫法：AI 在夜间或日切时，根据最近事件和记忆编撰下一天的 `plan` 日程。它产出的是具体时间块，不是朦胧梦境，也不是散文。

### 3.2 三个独立维度

- **来源 `source`**：`user` / `ai` / `system`，回答「谁安排的」。
- **生成方式 `origin`**：`user` / `ai_nightly` / `ai_inline` / `system`。
  - `ai_nightly`：AI 根据最近事件编撰新一天日程。
  - `ai_inline`：AI 在对话或空闲时临时给自己排一条。
- **可见性 `visibility`**：`public` / `private`，回答「这条记录给谁看」。
  - `private` 的日程仍进系统会话，但不主动发到聊天。

### 3.3 记录与唤醒

- `record`：到点写一条系统会话消息，永远发生。
- `wake`：到点是否开一个模型回合。
- `action`：唤醒后要做什么；为空时即使 wake=true 也只做记录和一次轻量判断。

推荐默认：

| kind | record | wake |
|---|---|---|
| plan | true | false |
| task | true | true |

AI 编撰的整日日程是 `plan`，因此默认只记录、不唤醒；如果某一条确实需要到点行动，再单独把 `wake` 打开。

---

## 4. 数据模型

### 4.1 `schedules`

```sql
CREATE TABLE IF NOT EXISTS schedules(
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL,              -- plan / task
    source        TEXT NOT NULL,              -- user / ai / system
    origin        TEXT NOT NULL DEFAULT '',   -- user / ai_nightly / ai_inline / system
    scope         TEXT NOT NULL DEFAULT 'session',  -- global / session
    session_id    TEXT,                       -- scope=session 时的目标会话
    owner         TEXT,
    owner_name    TEXT,
    content       TEXT NOT NULL,              -- 记录正文 / 日程内容
    action        TEXT,                       -- 到点要做的事；空=只记录
    start_ts      INTEGER NOT NULL,           -- 首次开始 / 当天开始
    end_ts        INTEGER,                    -- plan 的结束
    due_ts        INTEGER NOT NULL,           -- 下一次触发
    repeat        TEXT NOT NULL DEFAULT '',   -- ''/daily/weekdays/weekly/monthly:N/every:30m
    times         INTEGER NOT NULL DEFAULT 1, -- 0=不限
    fired_count   INTEGER NOT NULL DEFAULT 0,
    wake          INTEGER NOT NULL DEFAULT 0,
    visibility    TEXT NOT NULL DEFAULT 'public', -- public / private
    status        TEXT NOT NULL DEFAULT 'pending', -- pending/running/done/cancelled/failed/expired
    lease_token   TEXT,                       -- running 的本次领取令牌
    lease_until   INTEGER,                    -- running 的租约，防并发/崩溃重复触发
    last_fired_at TEXT,
    fail_count    INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    created_at    TEXT,
    updated_at    TEXT
);

CREATE INDEX IF NOT EXISTS idx_schedules_due
    ON schedules(status, due_ts);
CREATE INDEX IF NOT EXISTS idx_schedules_session
    ON schedules(session_id, status);
CREATE INDEX IF NOT EXISTS idx_schedules_kind
    ON schedules(kind, status, start_ts);
CREATE INDEX IF NOT EXISTS idx_schedules_origin
    ON schedules(origin, start_ts);
```

字段说明：

| 字段 | 说明 |
|---|---|
| `content` | 人看的日程正文；plan 例：`8点-10点, 晨起跑步`；task 例：`提醒交稿` |
| `action` | 给模型的动作指令；为空表示只记录 |
| `start_ts/end_ts` | 日程覆盖的真实时间；task 可以只填 start_ts |
| `due_ts` | 调度器下一次该处理的时刻；plan 等于 start_ts，周期 task 会推进 |
| `origin` | 怎么来的：用户、AI 夜间编排、AI 临时自排、系统 |
| `repeat/times` | 沿用 `core/schedule/rules.py` 的规则串与场次语义 |
| `wake` | 到点是否开回合 |
| `visibility` | `private` 的记录不主动发聊天 |
| `status` | `pending` 待触发；`running` 已被巡检领取；终态见下 |
| `lease_token` | 本次领取的令牌，结算时校验，避免误结别人的行 |
| `lease_until` | running 的租约到期时间；进程崩溃后过期可回收 |

### 4.2 记录不另建表

触发记录直接写现有 `messages` 表：

- 会话：`system:0000`；
- `role`：`user`；
- `sender`：空字符串；
- `sender_name`：按 kind 映射 `日程状态` / `日程任务`；
- `content`：`content` 字段；
- `ts`：`due_ts` 对应的本地时间；
- `msg_id`：`sched:<id>:<due_ts>`，用于幂等；
- `read_state='read'`，`reply_state='none'`，避免被当成待回消息。

上下文里 `fmt_pipe_message` 会还原成：

```text
8:00|系统#0000|日程状态|8点-10点, 晨起跑步
18:30|系统#0000|日程任务|提醒交稿
```

### 4.3 状态机

```text
pending ──claim──> running ──settle──> pending（周期下一场）
   │                  │
   │                  ├──> done（一次性/排满）
   │                  ├──> failed（连续失败到上限）
   │                  └──> expired（错过宽限且无周期）
   ├──cancel─────────> cancelled
   └──过期回收────────> pending（lease 过期，fail_count+1）
```

---

## 5. 触发管线

### 5.1 总流程

```text
Scheduler.tick(now)
  rows = claim_due(now, limit)          # 事务领取，置 running + lease
  for row in rows:
      record = render_record(row)
      write_record_once(row, record)    # 先落记录，幂等
      if row.wake or row.action:
          state = presence.run_schedule(row)
      else:
          state = "recorded"
      settle(row, state)                # 推进下一场或终态
```

### 5.2 领取与幂等

`claim_due` 必须在一个事务里完成：

```sql
UPDATE schedules
SET status='running', lease_token=:token, lease_until=:now+lease_sec, updated_at=:now_text
WHERE id IN (
    SELECT id FROM schedules
    WHERE status='pending' AND due_ts<=:now
    ORDER BY due_ts ASC
    LIMIT :limit
)
AND status='pending';
```

然后按 `lease_token=:token` 取回本次领取的行。
这样多进程/多协程不会重复跑同一场；结算时也校验令牌，避免误结别人的行。

`write_record_once` 先查 `storage.message_exists(msg_id)`，没有才插入。
即使 `settle` 失败，记录也已经落下，下一次重试不会重复写。

### 5.3 唤醒回合

`presence.run_schedule(row)` 与现有 `run_task` 类似，但输入换成统一日程：

- 权限主体仍是 `owner`；
- 上下文尾部不再是 `TASK_BLOCK + fmt_task`，而是 `SCHEDULE_BLOCK + fmt_schedule`；
- `SCHEDULE_BLOCK` 说明：这是到点的日程，不是群友消息；可执行 action，也可以 silence；
- `kind=task` 默认 wake=true；`plan` 默认不唤醒。

### 5.4 结算

| 结果 | 一次性 | 周期 |
|---|---|---|
| `sent` / `silence` / `recorded` | `done` | 推进 `due_ts`，回 `pending` |
| `blocked` | 保持 `pending`，下一轮重试 | 保持 `pending`，下一轮重试 |
| `error` / `denied` | `fail_count+1`，到上限 `failed` | 同上；成功则继续 |
| 错过宽限 | `expired` | 跳到下一场，`pending` |

周期推进继续使用 `core/schedule/rules.py` 的 `advance(due_ts, repeat)`，从原本那一格往后推，不从 now 推。

---

## 6. 预写日记的合并

### 6.1 生成

`day_script.generate(day, seeds)` 从「返回 blocks」改为「写入 plan 日程」。
输入不再只是固定模板：最近事件摘要、长期记忆、前一天日程和未完成任务都可以作为 seeds。

```text
generate_day(day, seeds):
  blocks = 现有 _template(day, seeds)
  for b in blocks:
      schedules.insert(
          kind='plan',
          source='ai',
          origin='ai_nightly',
          scope='global',
          content=b.event,
          start_ts=day+b.start,
          end_ts=day+b.end,
          due_ts=day+b.start,
          repeat='',
          times=1,
          wake=0,
          visibility='public',
          status='pending',
      )
```

`content` 只存事件正文；展示时由 `start_ts/end_ts` + `content` 拼成
`8点-10点, 晨起跑步`。这样面板改时间不改正文。

### 6.2 当前块

`ContextBuilder` 不再读 `life_days`，改为：

```text
current_plan(now):
  SELECT * FROM schedules
  WHERE kind='plan' AND start_ts<=now AND end_ts>now
    AND status IN ('pending','running')
  ORDER BY start_ts DESC LIMIT 1
```

当前块仍作为独立 system 消息注入上下文，格式不变。

### 6.3 手动改写

`diary_write` 改为操作 plan 日程：

- 同一 `start_ts`：更新该行；
- 落在已有块内：切开该块，生成前后两段；
- 每天写入次数不设上限，由模型自己决定写多少；
- 已触发的记录是历史事实，不回头改；当前块注入以 plan 最新内容为准。

### 6.4 睡眠判断

`is_sleeping` 改为读当前 plan 的 `content`，含「睡」即睡。
逻辑不变，只换数据源。

---

## 7. 定时任务的合并

### 7.1 工具映射

| 旧工具 | 新工具 | 说明 |
|---|---|---|
| `task_add` | `schedule_add` | 默认 `kind=task`，`source=user`，`wake=true` |
| `task_list` | `schedule_list` | 默认列 `status=pending`，可按 kind 过滤 |
| `task_del` | `schedule_del` | 取消整条日程 |

第一阶段保留 `task_*` 作为别名，内部转调 `schedule_*`，避免模型和旧提示词失效。

### 7.2 `schedule_add` 参数

```json
{
  "when": "+30m / 18:30 / 10-30 18:30 / 2026-10-30 18:30",
  "what": "记录正文，例如：提醒交稿",
  "action": "可选：到点具体要做什么；不填就只记录",
  "repeat": "可选：daily / weekdays / weekly / monthly / every:30m",
  "times": "可选：排几场，0=不限",
  "wake": "可选：是否唤醒，默认按 kind"
}
```

`kind` 不暴露给普通用户；`task_add` 固定 task。
AI 临时自排走内部接口或 `schedule_self_add`；夜间编撰整日 plan 走 `schedule_generate_day`，见第 8 节。

### 7.3 迁移旧 `tasks`

字段映射：

| tasks | schedules |
|---|---|
| `due_ts` | `start_ts` / `due_ts` |
| `instruction` | `content`（截断展示）+ `action`（原文） |
| `status=pending` | `status=pending` |
| `status=fired` | `status=done` |
| `status=cancelled/expired/failed` | 同名终态 |
| `rule/times/fired_count` | 同名 |
| `owner/owner_name/session_id` | 同名 |
| — | `kind=task`, `source=user`, `wake=1` |

迁移方式：由统一迁移系统（`ggbot/migrations/versions/`，`python deploy/migrate.py`）一次性执行，启动路径不留旧格式兼容：

- 迁移模块幂等、支持 dry-run，执行前自动备份；
- 迁完写 `PRAGMA user_version`，代码只读写当前结构。

---

## 8. AI 编撰日程与自排

### 8.1 来源区分

- 用户在对话里让 AI 排的事：`source=user`，`owner=当前发言人`。
- AI 夜间/日切编撰下一天日程：`source=ai`，`origin=ai_nightly`，`kind=plan`。
- AI 临时给自己排一条：`source=ai`，`origin=ai_inline`，`kind=task` 或 `plan`。
- 系统生成的日程：`source=system`，例如首次启动时补当天 plan。

### 8.2 编撰新一天日程

这里的「梦」不是朦胧梦境，也不是让模型写一段散文。它是一次具体的排班：

- 输入：最近 N 天的会话摘要、长期记忆、前一天日程、未完成任务。
- 输出：下一天的若干条具体 `plan`，每条都有明确 `start_ts`、`end_ts` 和 `content`。
- 生成时机：日切前或当天第一个空闲窗口；每天最多一次。
- 已有手工 `plan`：不覆盖用户改过的时间块；只补空缺，或整日完全没生成时才生成。
- 全部 `origin=ai_nightly`、`wake=0`、默认 `public`，面板标「AI 编排」，用户可改。
- 生成失败不阻塞聊天，也不影响旧 plan。

### 8.3 防失控

- 不设「每天最多唤醒多少次」「每天最多自排几条」这类额度：日程是机器人自己的作息，按真人来，不该有每天次数上限。
- 防失控靠结构而不是计数上限：单场有 `max_runtime_sec`（默认 900s）超时中止、`max_failures` 连着失败就停、`min_interval_sec` 卡 `every:` 最短间隔（默认 60s）、`max_pending` 卡每个会话的在飞条数（默认 50）。
- 每天夜间编撰最多一次；单日 plan 块数设上限（建议 24）。
- `plan` 永不主动 wake；只有显式改成 `wake=1` 的条目才会唤醒。
- 同一天同 kind + 同 start_ts 去重。
- 自排日程只能取消/修改自己创建的；别人的日程需要等级 5。

---

## 9. 上下文体裁

### 9.1 当前 plan

仍作为独立 system 消息注入在历史之前：

```text
8:00|系统#0000|日程状态|8点-10点, 晨起跑步
```

### 9.2 到点 task

`wake=true` 时，本轮尾部从 `TASK_BLOCK` 改为：

```text
【日程到点】这是你之前排下的一件事，不是群友发来的消息。
日程：18:30 提醒交稿
要做的事：去群里提醒大家交稿
做了就按平常说话；没什么可说就 silence。
```

### 9.3 系统记录是否进模型历史

建议：**不进**。

- 系统会话记录是面板/审计用的；
- 模型上下文只保留当前 plan 注入和本轮到点事件；
- 否则同一个 plan 会既出现在历史里，又出现在 start 注入里，重复且干扰缓存。

实现上在 `history_window`/`assemble` 里排除 `session_id=system:0000`，
面板另有跨会话消息浏览（`recent_messages_global*`）作独立监控，不再以「全局会话」形式列进会话页。

---

## 10. 面板

### 10.1 新「日程」页

合并现有「生活」和「任务」：

- 顶部：今天的时间线（plan，可编辑，AI 编撰的块有标记）；
- 中部：待触发列表（plan/task，按时间排序）；
- 底部：历史（done/cancelled/failed/expired）；
- 筛选：kind、source、status、日期；
- 操作：新增、编辑、取消、手动触发一次。

### 10.2 会话页

保持当前改动：

- 跨会话消息浏览：所有消息（独立监控视图，不作为会话列出）；
- 系统会话：所有 `system:0000` 记录；
- 日程记录以 `日程状态 / 日程任务` 显示。

### 10.3 API 草案

```text
GET    /api/schedules?from=&to=&kind=&status=
POST   /api/schedules                  # 绝对时间，面板不做自然语言解析
PUT    /api/schedules/{id}
DELETE /api/schedules/{id}             # 取消
POST   /api/schedules/{id}/run         # 手动触发一次
GET    /api/schedules/day?day=YYYY-MM-DD
```

旧 `/api/tasks` 已删除；面板与脚本统一走 `/api/schedules`。

---

## 11. 配置

建议新增 `tool/schedule/config.json`：

```json
{
  "enabled": true,
  "scan_interval_sec": 15,
  "miss_grace_sec": 300,
  "lease_sec": 120,
  "max_pending": 50,
  "max_days": 30,
  "min_interval_sec": 60,
  "max_concurrent": 2,
  "max_runtime_sec": 900,
  "max_failures": 5,
  "keep_history_days": 30,
  "max_rows": 1000
}
```

旧 `tool/task/config.json` 的值在迁移时读入并覆盖默认值。
`life.*` 只保留 `enabled`（不再有写入次数上限），生成参数迁到 schedule 配置。

---

## 12. 迁移与上线阶段

### 阶段 0：设计冻结

- 确认本稿的默认值：plan 不 wake，task wake。
- 确认系统记录不进模型历史。
- 确认旧工具名保留一个版本。

### 阶段 1：表与 DAO

- 新增 `schedules` 表、`ScheduleDAO`、索引。
- 新增 `claim_due / settle / cancel / list / count`。
- 单测：领取并发、租约回收、周期推进、幂等记录。

### 阶段 2：生成与上下文

- `day_script` 改为生成 plan 日程。
- `ContextBuilder` 改读 `current_plan`。
- 面板暂不动，先保证聊天上下文不变。
- 单测：当前块注入、睡眠判断、手动改写。

### 阶段 3：任务迁移与统一触发

- `Tasks` 改为 `Schedules` 兼容层；`task_*` 转调 `schedule_*`。
- `TurnDecider.run_task` 改为 `run_schedule`。
- 旧 tasks 回填脚本 + 双读校验。
- 单测：task 到点记录 + 唤醒；blocked/error 重试；迁移幂等。

### 阶段 4：面板合并

- 新「日程」页；生活/任务页先保留入口或重定向。
- 系统会话只作内部记录；跨会话消息浏览独立提供，不再列「全局会话」。
- 前端测试：时间线、待触发、历史、筛选。

### 阶段 5：清理（26.12.3 已完成）

- 已停写 `life_days` / `tasks`，启动迁移后直接删表。
- 已删除旧表、旧工具别名、旧页面与旧 `/api/tasks`、`/api/life`。

---

## 13. 风险与对策

| 风险 | 对策 |
|---|---|
| 双写期间数据不一致 | 以 `schedules` 为主读；旧表只做回滚；每日对账脚本 |
| 触发重复 | `claim_due` 事务 + `lease_until` + `msg_id` 幂等 |
| 进程崩溃留下 running | 启动时回收 `lease_until < now` 的行，`fail_count+1` |
| 系统记录污染模型上下文 | `history_window` 排除 `system:0000`；只注入当前 plan |
| AI 编排/自排失控 | 每日上限、plan 不唤醒、夜间编撰每天一次、同 kind 同 start_ts 去重 |
| 周期规则算不出下一场 | 复用 `_catch_up`，算不出置 `failed` 并记错误 |
| 面板时间线跨天 | 统一用 `start_ts/end_ts` unix 秒，展示层按本地时区切日 |
| 旧任务权限丢失 | 迁移保留 `owner/owner_name`，触发时仍按 owner 校验 |

---

## 14. 验收标准

1. 预写日记仍能在 start 时注入当前块，格式不变。
2. 每个 plan 块开始写一条 `日程状态` 记录，系统会话可见。
3. 旧 `task_add` 创建的任务能在新表触发；到点先有记录，再按 wake 决定是否跑回合。
4. 同一条日程重复 tick/重启不会重复记录、不会重复唤醒。
5. AI 编撰的 `plan` 只记录、不唤醒，内容必须是具体时间块，不是散文或朦胧意象。
6. 日程页能完成：看今天、看待触发、编辑 plan、取消 task。
7. 旧数据迁移可重复执行，回滚后旧功能仍可用。
8. 全量回归通过；新增测试覆盖管线、幂等、迁移和面板。

---

## 15. 待确认

1. `plan` 每个块开始都写记录，还是只写当前块？建议：每个块开始都写，形成一天的生活日志。
2. 系统会话记录是否进模型历史？建议：不进，避免与当前 plan 注入重复。
3. `task` 默认 wake=true 是否保留？建议：保留，和现在的行为一致。
4. 旧 `task_*` 工具名保留多久？建议：至少一个版本。
5. AI 夜间编撰是否调用模型？建议第一阶段复用 `day_script` 的模板 + 记忆种子，稳定后再让模型改写。

---

## 附录 A：一条 plan 的完整生命周期

```text
00:00 AI 根据最近事件编撰当天 plan 行（10 块）
07:50 调度器领取 07:50 块
07:50 写记录：7:50|系统#0000|日程状态|7点50分-8点30分, 起床，洗漱
07:50 wake=0，不开回合
08:00 用户发消息，ContextBuilder 注入当前块
08:30 调度器领取下一块，重复
24:00 当天最后一块结束
```

## 附录 B：一条 task 的完整生命周期

```text
18:00 用户在群里说「18:30 提醒交稿」
18:00 schedule_add(kind=task, wake=1, action=提醒大家交稿)
18:30 调度器领取
18:30 写记录：18:30|系统#0000|日程任务|提醒交稿
18:30 run_schedule：上下文尾部带日程事件
18:30 模型发「记得交稿」→ sent
18:30 settle：一次性 → done
```

## 附录 C：迁移字段速查

```text
life_days.blocks[i].start   -> schedules.start_ts
life_days.blocks[i].end     -> schedules.end_ts
life_days.blocks[i].event   -> schedules.content
life_days.blocks[i]         -> schedules.origin = 'ai_nightly'
tasks.due_ts               -> schedules.due_ts / start_ts
tasks.instruction          -> schedules.action
tasks.rule                 -> schedules.repeat
tasks.times                -> schedules.times
tasks.fired_count          -> schedules.fired_count
tasks                      -> schedules.origin = 'user'
```
