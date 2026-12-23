# GGBot 项目记忆

README 讲「怎么用、怎么装、字段是什么意思」；这里只记**已经定过的设计与原因**——
为什么这样切、踩过什么坑、改这类东西时要守住什么。新决策往这里加一条，别把理由写进 README。

条目格式：结论 → 为什么 → 改动时注意。

## 说话与回合

- **模型只有一条说话通道：回复正文。** 发正文的不是工具，住在 `ggbot/core/outbound.py`：不进 registry、不进 schema、
  不进提示词、面板工具页也看不到，由运行时按行拆成一条条消息代发。→ 早期它叫 `send_text` 工具，模型既能调它又写正文，同回合发两遍；
  先改成 `llm_visible=False` 的内部工具，后来索性整个搬出工具层——工具基座里不再保留这个开关（没有用户的能力域不该留在基座上）。
  工具与正文同轮时，先执行工具、再把正文发出去（"发张表情再补一句"是一个动作）。
  改动时注意：别让任何新工具再承担"说话"职责；正文里的 `@昵称`、`[引用 关键词]` 由 `Outbound.send` 负责；
  面板「工具调用」计数与 `工具 …` 日志行都不含发正文这件事。
- **不接话是一个动作**：调 `silence`（可选 `reason`，只进日志）。→ 早期用"不调工具=不回复"，模型为了填回合硬凑一句。
  调用它就在**当轮立即收轮**：工具结果写完就 `return`，既不再追加一次请求，也不发同轮的正文（`tool/__init__.py` 里 `ctx["silence"]` 那一支）。
  改动时注意：新增"这轮不该说"的情形，加工具让它显式调用，不要靠沉默的缺席；也别在收轮后再补一次 LLM 调用"问个说法"。
  现状要说实话：本地 `temp/logs/ggbot.log` 里 `silence` 一次都没出现过（模型至今没用过这个动作），所以这条只验了代码路径，没验真实使用率。
- **写在正文里的"不说话"标志与调用说明都按沉默处理，不是按一句话处理**：模型常把不接话写成正文里的 `[SILENCE]` / `[沉默]`，或写成 `[调用 silence 工具]` 这类工具调用说明，
  运行时代它收轮（`ctx["silence"]`，与调 `silence` 同等），一个字符都不发、也不再追问一次；夹在真话里的调用文字由发送通道剔除。
  → 线上真的把 `[SILENCE]`、`[调用 silence 工具]` 原样发进了群：群友跟着打这几个字，这些又作为历史记录喂回下一轮，
  模型越发确信"这里的规矩就是这样"。所以标志词必须进那份唯一词表，拦截要发生在发送之前。
  改动时注意：同轮既有工具产物又有沉默标志时，工具照发、标志不发；夹在真话里的字样按占位符/调用文字剔除，余文照发。`SILENCE_RE` 同时覆盖括号标志与「调用/使用/执行 + silence + 工具」形状。
- **模型正文的分句靠提示词约束，不在出站做空格转标点补丁（2026-12-22 起）**：内置人设的「说话」段明确要求分句用中文标点、想多说几条就换行、单条一两句整轮一两条；旧的 `normalize_reply_spacing()`（中文+空白+中文→「，」）整套删除，`outbound.py` 不再调。出站只 `re.sub(r"[ \t　]{2,}", " ", content).strip()` 收敛剥离占位/沉默标志/上下文标签后留下的多余空格——这是剥离后清理，不是空格转标点。英文/数字两侧空格、`@昵称` 后空格与换行分段原样保留（拆行仍按换行分段）。
- **模型正文一律照发**，哪怕本轮已经发过东西（工具往返之后的补充话同样是要说的话）。
  改动时注意：不要重新引入 `sent_any` 之类的"已经发过就吞掉"判定，也不要加去重。

## 配置生效边界

- **不持续兼容旧版，升级只做一次性迁移（统一迁移系统）**：运行期代码只认当前配置/数据/文件格式，不留双格式读取、旧字段回退或兼容 shim；破坏性变更放 `ggbot/migrations/versions/`（模块声明 `ID`/`DESCRIPTION`/`apply(ctx)`），统一用 `python deploy/migrate.py` 执行，线上由 `deploy_server.sh` 重启前自动跑。执行器：ID 顺序、`db/migrations.json` 台账去重并校验已执行模块 checksum、执行前备份配置与 SQLite 到 `db/backups/migrate-时间/`（留最近 5 份）、互斥锁、`--dry-run`/`status`、JSON 延迟原子落盘。改表结构同时把 `DB_SCHEMA_VERSION` +1；全部迁移跑完后写 `PRAGMA user_version`，`Storage` 启动版本不符直接拒绝并提示 `deploy/migrate.py`。→ 历史兼容分支会一直占着启动路径与心智负担；迁移统一后每次升级可预演、可回退、可审计。改动时注意：不要改已发布迁移（新增下一个 ID）；旧迁移模块在所有环境执行完成后可随版本删除；台账/锁/备份在 `.gitignore` 与 `deploy/rsync-filter.txt` 都排除。规范见 `docs/development.md「版本迭代与兼容」`。
- **配置生效边界**：面板改配置=热生效，靠的是常驻对象"每次现读" `cfg`（消息流各模块把配置项挂成 property：作息与上限在
  `pm.inbound.p/r/backlog_limit/online_limit`、上下文在 `pm.context.history_limit/budget_tokens/system_prompt`、
  归档在 `pm.archiver.batch/overflow/enabled`，`VisionClient` 的 model/prompt/max_chars/max_tokens/enabled 现读）。→ 以前在 `__init__` 里抓快照，面板保存了也不动。
  改动时注意：新增配置项想热生效，就在读取处现读，别加 `refresh()`/缓存/监听这类机制。
- **只有建连参数需要重启**：`models.vision.timeout_sec`（以及四个模型角色的 `api_key`/`base_url`/`provider`、chat 连接参数）。面板对需重启的字段挂「需重启」徽标，
  列表来自后端 `RESTART_SETTINGS`；`POST /api/config` 会把改不动的路径放进 `rejected` 回给前端，绝不静默丢弃。
  → 「哪些键能改 + 类型怎么校验」是配置的契约，不是面板的规则：名单、默认值与类型校验在 `ggbot/core/config_schema.py`，`Config.apply_setting`（白名单 → 类型 → 落库三道）在 `ggbot/core/config.py`，CLI 与测试问的是同一份，面板只是使用者之一。→ 以前白名单抄在 `web/server.py` 里，等于第二个地方定义「config.json 谁能改」。（路径更新：2026-12-19 架构拆分后契约移到 `config_schema.py`，`config.py` 再导出，旧结论不变。）
- **识图可以在运行中打开**：启动时 `enabled=false` 不建连接，面板打开后第一次调用补建（失败就记一条 warning 并跳过）。
- **识图的 thinking 不跟随对话，未填固定 `disabled`**：对话开思考（2026-11-03 面板把当时的 `llm.request.thinking`、现 `models.chat.request.thinking` 存成 `enabled`）曾把识图一起拖坏——
  flash 把 `max_tokens`（识图默认只有 200）全花在推理上、正文返空，`describe` 拿到空串就当失败，标记原样留着，于是「机器人看不见图」。
  线上 144 次识图：输出顶满 200 的 49 次里 44 次是空的，输出没顶满的 95 次全部有描述；同一张图 `enabled` 返空、`disabled` 返 42 字。
  规则改成：同厂商且未显式填写就固定 `disabled`，显式写 `enabled` 仍照发，别家识图服务商依然不发这个扩展字段。

## 模型层与提示词（解耦）

- **一个模型角色一个 provider，客户端只管重试与记账**：`ggbot/llm/providers.py` 的 `ChatProvider` / `EmbeddingProvider` 只负责把一次请求发出去（单次调用，不重试、不记 usage），`llm.py` / `vision.py` / `memory.py` 保留旧的类名与构造签名，内部改成调用 provider；重试、usage 解析与用量日志仍在客户端层。→ 以前 `LLMClient`、`VisionClient`、`MemoryStore` 各自建 `OpenAI(...)`、各自拼 kwargs，多一处改动就得三处同步。改动时注意：provider 不吞异常、也不加退避，否则客户端那层会重试两次；识图的模型名每轮经 `overrides["model"]` 现传，别让 provider 在构造时抓死（否则面板改 `models.vision.model` 不生效）。
- **配置统一到 `models` 段**：`chat` / `aux` / `vision` / `embedding` 各一块，`Config` 提供 `cfg.llm` / `cfg.vision` / `cfg.embedding` 读取属性；`aux` 空字段继承 chat、`request` 浅合并。→ 键散在四个顶层段时，面板和测试都得各写一套。改动时注意：配置只认当前 `models` 结构，旧顶层段不再在启动时迁移；`Config._ensure_defaults` 只在当前结构上补缺失键与默认值。
- **aux 只跑记忆提炼与合并，不做主模型备用**：`_aux_chat` 使用 `aux_provider` 与 aux request，`extract_memories` / `reconcile_memories` 是唯一入口。→ 用户明确要「辅助任务专用」；主模型故障时继续重试主模型，不静默降级到别的小模型（回复质量会突然变差且难以察觉）。改动时注意：新增后台任务先想清楚该走 chat 还是 aux，别顺手复用到聊天回合。
- **提示词独立成 `ggbot/prompts/` 包**：identity / schedule / context / memory / vision / tools 每域一个模块，只放文案常量，业务代码从包根导入（不再保留 `presence/defaults.py` 兼容层）。context 模块收新消息头、日程状态头与相关记忆头（`LIFE_STATE_PREFIX` 2026-12-21 从 presence/context.py 挪进来；`tail_bridge` 随按会话独立改造删除，历史不再跨会话衔接）。→ 文案以前散在 `defaults.py`、`llm.py`、`vision.py`、`tool/__init__.py`，改一句人设要翻多个文件。改动时注意：prompts 不许 import 业务模块（保持叶子）；拼接格式（`extract_prompt`）也留在 prompts，调用方只传值。
- **模型卡片走专用写接口，api_key 只写不读**：面板四个角色用 `data-model-role` / `data-model-field` 标字段，保存走 `POST /api/models`；`api_key` 传 `""` / `"***"` 表示保持原值、`clear_api_key=true` 才清空，响应只给脱敏配置。→ 连接字段不进 `ALLOWED_SETTINGS`（通用热更新白名单），否则密钥会出现在批量设置回执与日志里。改动时注意：新增模型角色要同时补 `MODEL_FIELDS`、模板、面板卡片与漂移测试四处。

## 消息流（拆模块与状态模型）

- **一条链按职责切成七块，不再有一千行的 `presence.py`**：`ggbot/core/presence/` 包里 `manager`（组装 + 2 秒 tick + 面板读的 `status()`）、
  `state`（这个会话此刻的作息，只有作息）、`inbound`（权限闸门 → 入库 → 按此刻作息分流 → 在线抖动窗口聚一批）、
  `decision`（一批消息要不要说话：拼上下文 → 模型自己说或调 `silence`；定时任务到点跑的那一轮也在这里）、
  `context`（本会话历史窗口 + 本轮消息怎么拼，记忆自动注入）、`archiver`（满窗按会话消化）、`defaults`（内置人设与任务触发文案）；出站单独一份 `ggbot/core/outbox.py`。
  → 之前那 887 行里四件事共用一堆局部变量：改作息要通读入站、改上下文要通读决策，回归测试只能造假对象整块喂，
    任何一段出错都得先搞清楚它在哪一段。切开后每块只认自己的输入，测试直接 `import ggbot.core.presence.decision` 替那一段。
  改动时注意：`PresenceManager` 只留"装配 + 心跳 + 面板口径"，别往它身上加业务方法；要发言只有一个入口——回合内是模型把话写在回复正文里，
  回合外（定时任务）是 `pm.run_task` → `TurnDecider.run_task` 开一个真回合让模型说话。v3.4 起 `speak`（"替别人念一句写好的话"）已经整条删掉：
  它绕过了模型，也就绕过了"要不要说、说到什么程度"的判断，而任务现在要的就是这个判断。不要在工具里直接调 bot API 另开第二条出站（那条不过锚点、不过频控、不记回执）。

- **一条消息两条时间线，各一列**：`messages.read_state`（`unread`/`read`）与 `messages.reply_state`
  （`waiting`/`answered`/`failed`/`skipped`/`none`）。「到达」不占列——行存在 + `ts` 就是到达，`role` 就是方向。
  → v2 那阵只有一列 `status`，混了四件事：`pending` 同时说"没读"和"没回"，`seen` 把"读过了"和"不用回"糊在一起。
    于是"上线把积压只读不回"只能把 `pending` 改成 `seen`，改完就再也分不出这条是**看过了不打算回**还是**看过了还没回**，
    面板的「待处理」和下一轮的上下文过滤都只能猜；助手自己发出去的话也得靠"别把 assistant 当待处理"这种补丁绕。
  改动时注意：`status` 这一列现在只存在于 v2 的旧库里——v3 开库只 `executescript(SCHEMA)`，不再就地迁移，
  要把老数据带过来只能另写一次性脚本，别把迁移代码放回开库路径。`sessions.archived_upto` 认的是 `messages.id`（自增主键），
  任何改动都不能重排已有行的 id，那等于把所有会话的归档位置作废。
  `mark_backlog_read` / `finish_backlog` 的 `WHERE` 都带 `reply_state='waiting'`：已经记过结果的行不能被后到的"再读一遍"抹掉。
  组装上下文时排除 `waiting`（那条本来就在本轮的 `你收到了一条新消息` 里），面板与 CLI 的「待处理」数读的都是 `reply_state=waiting`。

- **出站两本账落库，不在进程里**：`reply_anchors(session_id, msg_id)` 记「这个锚点下次 `msg_seq` 排到几、窗口什么时候过」，
  `sends` 记每一次发送尝试（实际走的路 `passive`/`proactive`/`fallback`、送达与否、被拒原因）。
  → 序号原来放在消息流里的一个进程内 dict（`_anchor_seq`），**重启就归零**：发版必然重启，重启后第一条被动回复就撞上
    平台拒绝的重复 `msg_id`+`msg_seq`，只能靠降级主动发送兜住送达，白烧一份主动额度。回执原来只有日志，
    日志按行拼、会轮转、发版即丢，"这条到底发出去了没"在面板上读不到。
  改动时注意：`expires_at` 只在锚点第一次插入时写，过期那一格重开、序号回到 1，别拿它当"这条回复用了几次"的计数器往外暴露；
  `sends` 只留最近 2000 条（`commit_turn` 时剪），它是账本不是消息正文，别往 `messages` 里塞发送状态；
  面板会话详情「最近出站」与 `cli context` 末尾那几行读的都是 `sends` 表，**不是日志**；
  清空单个会话（`clear_session_context`）和 `--reset-chat` 连这两本账一起删——留着锚点，下一条新消息会接着旧序号往下排。

## 上下文、历史与记忆

- **历史里只存"看得见的消息"**：文本按段存、媒体存 `[表情]`/`[图片 …]` 这类标记；工具动作（搜索、写记忆、清上下文）不进历史。
  → 好处是下一回合读到的是聊天记录本身，不是执行日志。已知代价：模型看不到自己上回合搜过什么，可能重复检索。
- **窗口满才归档，归档只写记忆、不再产摘要**：历史按会话独立，每个会话只装该会话归档游标（`sessions.archived_upto`）之后的最近
  `max_history_messages`（默认 1024）条；装满那一轮把**该会话窗口里最旧的** `archive_overflow_messages`（默认 512）条按每批
  `archive_batch_messages`（默认 64）交给后台 LLM 提炼，逐批 `memory.commit()` 写入，该会话游标一推进，窗口就从 1024/1024 回到 512/1024，
  再由新消息一条条攒满（512 ÷ 64 = 8 批）。某批写失败就停在这批，游标不推进，下轮重来。归档在后台任务里跑，不阻塞本轮回复，同一会话同时只跑一个。
  → 为什么缩窗而不是让窗口一直滚：顶格 1024 时每条新消息都把窗口往后挪一格，缓存前缀每轮全废，那些旧消息还从没进过记忆；
  锯齿留着最新那一半不动，前缀只在消化那一次整体失效，旧对话也真的沉淀成了记忆。
  → 以前的「会话摘要」层整个删掉了（连 `sessions.summary` 的读写一起）：128k 上下文装得下 1024 条历史，摘要不再省 token，
  反而每轮都在变，等于在缓存前缀里塞一个每次都不同的块；摘要说过的话和历史里的原话也会同时出现，模型分不清哪个算数。
  改动时注意：SCHEMA 里没有 `summary` 列，读写都别加回来；`archive_overflow_messages` 先夹 4096、再夹到「窗口减一批」，
  这样缩窗后至少还剩一批历史（一批就能装满窗口时等于不归档）；游标远落在窗口之前时（归档关过一阵，或连续几批没落地）
  先从库里最旧的一条批批往记忆补，追上窗口才恢复锯齿——这是有意的，别让归档跳过没进过记忆的历史。
  → 2026-12-21 线上排查：写入队列虽限速（每 60s 一条），但**提炼** `extract_memories` 在归档循环里不限速，启动追平积压时
  一批批紧贴连发（约 15s 内二十次辅助模型调用），把免费档打到 429。现给 `_drain_session` / `_archive_session` 加批间 `_pace()`：
  按 `archive_interval_sec`（生产默认 60s，由 `_ensure_defaults` 填充；代码兜底 0=不限速，测试与手工 cfg 直接构造 context 不走填充）歇一下再消化下一批，
  与写入队列同节奏。游标「成功才推进」语义不变，限速只插在批与批之间。
  → 2026-12-21 回退全局时间线：弱模型扛不住跨会话合并的历史（串群、把别群的话当本群），改回**按会话独立**——
  `history_window` 按 `sid` 取该会话游标之后最近 N 条（`get_recent_messages_after`），assemble 去掉跨会话过滤与 `tail_bridge` 衔接；
  归档 `schedule_session(sid,…)`/`_to_memory_session` 按 `sessions.archived_upto` 推进，单会话不再切段；面板「并入记忆」`archive_all_global`
  遍历各会话（`ALL_KEY` 总任务键，与按会话自动归档互斥）；`trim_messages` 改按各会话 `archived_upto` 判定可清理。
  全局时间线专用件已删（`get/set_global_cursor`、`get_recent_messages_global`、`get_archive_batch_global`、`last_message_id_global`）；
  面板消息浏览的 `recent_messages_global*`/`_global_where` 是另一套监控功能，保留。长期记忆随后（2026-12-22 第三阶段）也退回按会话隔离，见下条与「记忆」段。
  → 2026-12-22 按会话独立后的展示/文案对齐（整体规划，用户授权「随便改」）：① **上下文页改按会话检视器**——
  `live_snapshot(tools, sid=None)` 显式 sid 优先、没给才自动挑队首/最近活跃，`readers/context.py` 接 `?session_id=`，
  `PAGES["context"]=[_ds_session_options, _ds_context]` 回 `{sessions, context}`；前端 `#page-context` 顶部加静态 `.ctx-picker`
  会话选择器（`#context-session`，空=自动），`PAGE_PARAMS.context` 带 `session_id`、`populateSessionSelects` 同时填日程/上下文两个下拉、
  change 重拉；删 `context.js` 的「衔接段」死徽章（`tail_bridge` 已删不再有 system 衔接消息）。② **人设清残留**：`identity.py` 输入说明删【便于衔接】、点明历史都是本会话。
  ③ **日程页只对齐展示不动引擎**：「今天的时间线」改标「今天的生活 · 只记录状态，不触发回复」，与到点真跑的 task 区分；schedule 引擎与 day_script 自洽，不重写。（同日后续已把预写生活整套移除，见下条。）
  ④ **记忆先维持全局（方案 A），同日第三阶段推翻**：用户要「全部」按会话（kvdb / 记忆 / 在线窗口都隔离、清全局残留），记忆改方案 B——
  `retrieval.search` 加 `session_id` 过滤（全局条目处处可见、会话条目只在来源会话可见，`session_id=None` 才浏览整本台账供 CLI/面板）；
  `rules.default_scope` 改成有来源会话就 SESSION（profile 与 event 一视同仁，撤销 profile 恒 GLOBAL）；`write` 的 scope 赋值、`_nearest`/`_text_near` 去重、`_candidates` 候选池都按会话过滤（profile 不再跨群归并）；
  `merge._merge_scope` 的 profile 分支按 scope 细分会话；`context` 把 sid 穿过 `memory_block`/`_memory_submit`/`_memory_job`，assemble 与 live_snapshot 都传本会话 sid；
  `memory_search`/`memory_add` 工具按 `ctx.session_id` 检索/写入、文案改本会话；新增迁移 `0006_memory_session_scope` 把存量带来源会话的 global 记忆重归属为 session（无来源的留 global）。
  CLI/面板记忆页仍浏览整本台账（管理视图，不传 sid）。守卫：`test_cross_session`（A 群记的 B 群搜不到、同 subject 跨群不合并）、`test_memory_inject`（注入传本会话 sid）、`test_migrations`（0006 注册/重归属）。
  ⑤ **在线窗口/在场按会话（评估后不重做状态机）**：在线窗口是「一个进程一个全局调度时钟 + 会话排队轮流处理」，每批只装被挑中会话自己的历史，处理层面本就按会话隔离、不产生跨会话串扰；逐会话各自倒计时的状态机 v5.6 已删（曾导致混乱），不重新引入。真正的残留是 `panel_rows` 把全局 `state/reason/remaining_sec` 复制进每个会话行——改成只报本会话真实活动（`pending/priority/last_served_ago_sec`）；全局窗口态收进编排器属性 `window_reason/window_next_event/window_remaining_sec`，`status()` 顶层带 `reason`，仪表盘 `dash.js` 改用 `s.reason`（不再读 `sessions[0].reason`），`_live_sessions` 的 `live` 默认值同步改活动字段。守卫：`test_presence_behavior`（panel_rows 不含全局态、status 顶层带全局窗口读数）。
  ⑥ **清全局残留与旧文案**：删死常量 `GLOBAL_LABEL` 与 `fmt.js` 的 `global:timeline→全局会话` 死映射；`GLOBAL_SESSION_ID` 保留作把旧库遗留行挡在面板外的防御过滤（测试钉住），注释改「退役的全局时间线 id」；`server.py`/`shell.py`/`util/session.py`/`messages.py` 的「全局时间线/跨会话」过时注释改口径（面板跨会话消息浏览 `recent_messages_global*` 是保留的独立监控，不是会话）；`schedule-module-design.md` 旧「全局会话」描述同步。
  守卫同步：`test_web_page`（?session_id= 隔离 + 选择器接线）、`test_session_admin`（context 回 `{sessions,context}`）、`test_web_dom_contract`（放行 `.ctx-picker`、禁旧请求列表）、e2e（`#context-session` 存在）。全量 PASS=78 SKIP=1 FAIL=0，E2E ALL PASS。
- **2026-12-22 移除 AI 每日日程自我编排（预写生活整套），保留用户任务/提醒**：用户明确「移出 AI 的每日日程自我编排」。删 `presence/day_script.py`（按日期种子 `random.Random(day)` 模板生成 24h 生活时间线，**不调 LLM**，`ai_nightly` 只是 origin 标签）、`tool/life/`（`diary_at`/`diary_write`）、`prompts/context.py` 的 `LIFE_STATE_PREFIX`、config 的 `life` 段与 `life.enabled`/`life.role` 白名单、storage 的 `list_day_plans`/`current_plan`/`sync_day_plans`。`context.py` 不再注入【当前状态】、`window.py` 不再按睡眠 gating（只剩整点 wake）、`engine.render_record` 统一回「日程任务」。面板：日程页去「今天的生活」时间线、上下文页去「当前状态与日程」段、仪表盘去生活块、设置页去「生活日记」卡（九组→八组）、工具分类去 life（22→20 schema）。新增迁移 `0007_remove_life_plan` 删 `kind='plan'` 行 + 清 `life` 配置段。→ 弱模型扛不住「按日期种子虚构一天生活再注入上下文」这套自我编排，徒增噪声与睡眠误判；用户-facing 的任务/提醒（`kind='task'`，到点真跑完整一轮）才是有用部分。改动时注意：`schedules.kind` 列保留通用但代码只产 task；别把 plan 生成/睡眠判断/【当前状态】注入加回来；`schedule_self`（AI 给自己排稍后做的事）保留，它不属于每日生活编排。守卫：`test_migrations`（0007 注册/清 life）、`test_schedule_trigger`（只剩 task 记录与幂等）、`test_tool_layout`/`test_module_refs`（21 工具、无 life 分类）、`test_web_page`（context 无 life 键、PAGE_RENDER 覆盖 dash）。全量 PASS=76 SKIP=1 FAIL=0。
- **2026-12-22 整体改造五件（用户授权「随便改」，提示词约束优先于代码补丁）**：① **回复限长**——`identity.py` 说话段加硬上限（单条一两句、整轮一两条最多三四条），不再靠出站补丁截。② **移除空格换逗号补丁**——删 `util/text.normalize_reply_spacing` 及 `_CJK*`/`_space_to_comma`/`_norm_gap` 整套，`outbound.py` 不再调；分句用中文标点改由人设约束，出站只 `re.sub(r"[ \t　]{2,}", " ", …).strip()` 收敛剥离占位/沉默标志/上下文标签后留下的多余空格（定性为剥离后清理，不是空格转标点）；`QUOTE_RE`（兼容逗号分隔）与 `AT_NAME_RE`（可选 #tag）保留。③ **聊天记录去 #代号**——`fmt_pipe_message` 改 `昵称|消息`（彻底去会话字段与 #id，历史按会话独立故会话字段冗余），新增 `sender_name`（纯昵称）、删 `session_tag`；`sender_label`（带 #id）仅 `fmt_archive` 内部锚定 subject 用。@ 仍走 `find_sender_openid(name,sid)`（本会话发言者→全库→actors，唯一昵称命中、同名歧义返回 None 回退原文）；`send_to` 重名消歧新增 `storage.sender_candidates(name)`（GROUP BY sender + MAX(id) 取最近会话，回退 actors），歧义时回候选（session_label + 完整 openid）让模型用 `c2c:<openid>` 精确指定——代号只在按需的工具结果里出现，不铺在每条历史。④ **记忆去过期、写入即永久**——删 `rules.normalize_expires/is_expired/_as_ts/_parse_ts`、`memories.expires_at` 列、`memory_add`/`extract_memories`/CLI/面板的 `expires_in_days` 与到期编辑/显示；`memory.merge` 默认改 true，worker 启动扫一次 + 每次写入后 `enqueue_similar_merges`，靠不断 LLM 综合模糊化（reconcile 仍默认关）。新增迁移 `0008_memory_permanent`（`ALTER TABLE memories DROP COLUMN expires_at` + 置 config `memory.merge=true`，`DB_SCHEMA_VERSION` 维持 2）。⑤ **Web 去上下文侧栏页**——删 index.html 上下文导航/section/script、util/refresh/nav/readers 的 context 项、`context.js` 与 `readers/context.py`；侧栏 11→10 页（对话组只剩会话/日程）；归档 API（`/api/context/archive*`）与 `live_snapshot` 保留（后端功能 / 被 `test_memory_inject` 用）。版本升 `12.23`。→ 弱模型场景下「补丁式纠错」不如「提示词约束 + 去冗余」优雅；记忆不需要短期/到期，写入即永久、靠合并模糊化更省心。守卫：`test_sender_quote`（昵称|消息、同名 plain）、`test_cross_session`/`test_agent_fallback`/`test_vision_runtime`（空格原样保留）、`test_memory_commit/storage/inject/queue/identity`（永久 / 合并默认开）、`test_web_nav/page/dom_contract/emojis/schedule`（10 页）、`test_migrations`（0008）、e2e。全量 PASS=76 SKIP=1 FAIL=0，E2E ALL PASS。
- **提炼出的是结构化事实，不是一句话**：`extract_memories` 每条返回 `{content, kind, subject}`，
  模型退回旧形状（纯字符串数组）也收。→ 只有一句正文的记忆没法分组、没法取代，"谁"必须在写的时候问出来，
  事后靠正则猜人名只会猜错。（2026-12-22 起去掉 `expires_in_days`：记忆写入即永久，靠合并模糊化，不再问"什么时候作废"。）
- **一次请求按缓存顺序拼**：全量 tools 数组 → 静态人设 → 最近历史（每条为 `昵称|消息`，按会话独立、不带会话字段与 #id，不注入时间前缀）→ 本轮消息。
  → 前两段字节级跨会话不变，厂商前缀缓存才命中得了；本轮消息每次都变，只能放尾巴上。
  → 长期记忆按本轮内容自动注入（2026-12-21 恢复，`memory.inject` 默认开）：弱模型不会主动调 `memory_search`，每轮按本轮消息正文检索 top-3 拼进尾巴的【相关记忆】段；2026-11-30 曾整条删除（嫌每轮塞无关旧条目 + `touch` 喂噪声），现恢复但**不再 touch**（检索只读），且 reconcile 默认关、写入只追加+去重；merge 2026-12-22 起默认开（不断综合模糊化），噪声源头已断。
  改动时注意：想把任何"每次都不同"的东西（动态人设、按等级裁剪的 schema、摘要）往前挪，先想清楚它会不会劈开前缀；记忆段拼在最后一条 user 里（不进前缀），别挪到历史前。
- **人设在配置里，代码只留兜底**：整段 system prompt = `models.chat.system_prompt`，留空（或全空白）就用 `ggbot/prompts/identity.py` 的 `SYSTEM_TEMPLATE`；
  面板侧栏「提示词」页（原「人设」页）是人设编辑器 + 只读内置提示词库，读在 `GET /api/page/persona`（`system_prompt` + `prompts` 两份）、写走独立的 `POST /api/system-prompt`，刻意不进 `POST /api/config` 的白名单。
  → 为什么能改：调语气是日常动作，以前每改一句都要动代码重启。为什么单独一条路由：这段是缓存前缀，存一次就失效一次，
  不该被设置页那套批量保存顺带碰到；一个键只留一条写入路径。
  → 2026-11-05 内置默认只写「你是个真人」这一层：v3 早期那段【你的底子】（叫 GGBot、由 Gove 研发、当前版本、成本由谁赞助、
    扮演一位女生）整段删掉，换成「群里就是一个普通女生，来历不用交代」。→ 那几句是给模型看的自我标签，实际效果是它一有机会就
    往"我是一个还在开发的机器人"上靠，语气、断句、不肯认自己不知道的事这些真人特征反而被这套设定压过；用户要的就是扮演真人。
    被追问是不是机器人仍然打个哈哈岔开、不编身世——这条不改，它是防"顺着设定往下编"的闸门，不是身份声明。
    说话方式/断句/语气/防注入那几段原样保留。面板标题与日志仍叫 GGBot：那是给操作者看的标识，不进模型上下文。
  → 2026-11-08（v3.4）随工具改版把这段重收了一遍，只删重复不删规则：@ 与引用、"占位词不等于媒体"、"别先说做不到"原来各在两段说一次，
    现在各留一处；【怎么行动：一切皆工具】改叫【怎么行动】，补上「到点的事排 task、要比变化就把读数存进带日期的 kv 键」。
    → 为什么挑这时候改：这段是缓存前缀，改一次线上前缀就整体失效一次，平时没正当理由不动它；v3.4 本来就换了工具、前缀一定要变，
      等于免掉了这一刀。为什么重复要留一份就够：同一个意思说两遍不加分，只让每轮多烧 token，还留两处口径以后改一处漏一处。
  → 2026-11-09 给她起了名字：**童心然**。第一段现在是「你叫童心然，群里就是这么叫你的」，来历只留一句「名字是当年爸爸追短剧时看中的，他自己挺得意」。
    → 为什么以前不给名字：没有好名可给，宁可让群里已有的叫法兜着（「问怎么称呼照大家平时的叫法应」），也不敢让模型现编——现编必然前后不一致，
      今天说叫这个明天说叫那个。名字现在是人定的，就写死进静态前缀：每轮都一样，不影响缓存命中。
    → 只换掉那两条，闸门原样留着：不自我介绍、不编年龄住处、被追问是不是机器人打个哈哈岔开、没经历过的不说成经历过。「来历不用交代」这句被名字取代。
  → 2026-11-27 删掉名字由来那一句（「爸爸追短剧时看中的」），问怎么称呼只应名、来历一句不留；同时从主人一封真实信件里提炼说话风格进【感觉】与【怎么说话】：心软念旧、敏感、自嘲「矫情」、冲动又打退堂鼓的底子，口癖是「呀/啊/吧」收尾、「可是可是/但是但是」叠转折、「好像」试探、欲言又止拖省略号、纠结时自问自答。
    → 为什么删由来：它是人设里最后一处「来历」残留，留着模型就有机会往身世上编；名字本身够用。为什么从信里取风格：真人口癖有来源才稳定，凭空写的「语气词随手用」模型执行得很泛；但**只取口气不取经历**——信里的抑郁、休学、朋友名字一个都不进人设，「没经历过的不说成经历过」那道闸门原样。群聊仍是短句：自问自答一两句就打住，不铺成长篇（信是长文体，群聊不是）。
    → 改动时注意：这是缓存前缀，本次改动线上前缀整体失效一次；`test_context_limits` 只钉「无占位符、无来历标识（GGBot/Gove/鹿LwL/v3）」，不锁具体措辞，改口气不用动测试。
      面板标题、日志、项目与包名照旧叫 GGBot——那是给操作者看的标识，不是她眼里的自己。
  → 2026-12-21 全部内置提示词优化一轮并在面板展示：人设补回「正经问题给能落地的答案，仍是你的口气」「不知道就说不知道」「没经历过的不说成经历过」，其余闸门原样（773 字，仍 ≤1200）；记忆提炼/取代/合并、日程到点、占位纠正、识图默认只收紧措辞不改语义（识图补「没有文字就不提、不猜图里没有的东西」）。侧栏「人设」改名「提示词」，页内人设编辑器之下新增内置提示词库：`prompts_payload()`（web/settings.py）按「对话上下文 / 记忆后台 / 识图」分组给全文，原生 details 折叠只读展示，没有写入口；识图那条显示生效值（设置页 `models.vision.prompt` 可覆盖），与内置默认不同挂「自定义」徽标。改动时注意：提示词文案唯一来源仍是 `ggbot/prompts/`，库里不加第二份；人设这段是缓存前缀，本次改动线上前缀整体失效一次。
  → 2026-12-23 用户要求把默认人设扩成「超级详细」的整套角色档案（批准方案后直接实施）：`ggbot/prompts/identity.py` 的 `SYSTEM_TEMPLATE` 从 6 段约 860 字重写为约三千字，按【你是谁】【你的日子】【怎么说话】【说话通道】【群里的你】【聊天的节奏】【爱聊什么】【情绪和反应】【你知道什么】【输入怎么读】【办事和工具】【底线】【发前自检】【例子】分段。档案定死：童心然 20 岁、在南昌读大二、学数字媒体、住校，熟人叫然然/心然；齐肩黑发、卫衣 T 恤帆布鞋、细框眼镜、素颜；慢热、嘴硬心软、好面子、记性好、社交电量低；一点多睡、早八困难、周末睡到中午；冰美式、奶茶三分糖、能吃辣不吃苦瓜、拌粉瓦罐汤；阴雨天、云吸猫、华语流行与独立乐队、剧情向游戏、纪录片、随手拍照；讨厌说教催睡虫子「你好无聊」；口头禅「啊这、确实、行吧、救命、笑死、不是、懂了、咋了、好家伙」，一条 10–40 字、最多四条；情绪反应按被夸/被调侃/被问年龄住址对象照片/被问是不是机器人/有人难受/被拜托/被冒犯/冷场/深夜逐项写死；示例 8 组。口径变化：原「不编年龄住处」改为「档案内可答、档案外不现编」，仍不报具体校名住址、不发照片、被问机器人继续岔开。`self_names` 默认同步改「童心然,然然」（config_schema 默认、presence/window 兜底、config.example.json、reference 文档）。守卫：`test_v54_features` 字数上限 1200→5000；`test_context_limits` 增下界 1500 与五个核心【】段存在断言，禁词/花括号检查原样通过。→ 旧人设只有名字与性别，模型只能自由发挥、前后容易漂；把外形、起居、喜好、反应写死进静态前缀，既保住缓存逐字节不变，又给行为一个可依据的底子。改人设注意：这段是缓存前缀，改一次线上前缀失效一次；档案里没写「昨天去了哪」「以前养过狗」这类经历，仍不许现编。版本升 12.25。
  → 2026-12-23 拦截「昵称 23:38：」聊天记录头（线上弱模型故障）：线上群聊#8825 里模型在 12-19~23 共 9 次把串台的聊天记录头当单独一条消息发出来（`鹿LwL. 18:47:`、`鹿LwL. 19:12:`、`鹿LwL. 19:13：`、`耳听怒 16:32:`、`小鹿 18:06：`、`耳听怒 22:51:`、`小x 23:59:`、`耳听怒 23:38：`、`Gove 23:41:`；首例前面还带着被剥掉的 `[图片]` 占位符，之后模型还自己编出「把私聊时间戳带进群里」的解释），群友（Gove/鹿LwL./童心然的父亲童建国）跟着玩梗复刻，这些行落库后又经 1024 条历史原样喂回模型、自我强化；12.25 详细人设 01:01 上线后暂未再发，但毒历史与玩梗都在窗口内。修法三层：①`util/text.CHAT_HEAD_RE` 只认「整行只有名字 + HH:MM + 冒号」的壳（`开会 14:30：三楼` 这类有正文的不碰）；②`Outbound.send` 拆行后剔除记录头——整条只有它返回 ok=False 拦下不发不入库，夹在多行正文里只剔那几行并打 WARNING「正文夹带聊天记录头已剔除」；③`presence/context._is_junk_history` 拼历史时跳过库里已有的同类空壳行（含群友复刻，只跳过不动库），`assemble` 与 `live_snapshot` 共用。人设【怎么说话】【发前自检】同步加「不编钟点、不写某某 23:38：这种记录头」。守卫：`test_chat_head_guard`（形状正反例、整条拦截/夹带剔除/占位符先剥、历史过滤）。版本升 12.26。
  → 2026-12-24 会话详情右上角补回第三个按钮「归入记忆」（用户要的，之前随上下文页删掉的「并入记忆」回到会话详情）：旧整库版 `archive_all_global`/`POST /api/context/archive*` 原样保留给接口/CLI，新增单会话版——`HistoryArchiver.start_archive_session(sid)` / `_archive_session_job` / `session_archive_status(sid)`（复用 `_archive_session(sid, before, None, out)`，`before = last_message_id(sid)+1`，后台任务 key 仍是 sid，与全局任务/该会话自动归档经同一个 `_busy(sid)` 互斥，自己已在跑返回 `already_running`，进度按会话存 `_single_progress[sid]`）；路由 `POST /api/sessions/{sid}/archive/start`（409 带原因）与 `GET /api/sessions/{sid}/archive/status`（隐藏/未知会话 404、未登录 401、archiver 未装配 503）。前端 `sessions.js`：按钮排在「清空消息」前面，样式 `btn small`，点后先确认 → POST start → 每 1.5s 轮询 status，轮询只改按钮文案「归入中 N 条…」（`paintSessionArchiveBtn`，不整块重画详情，保留载入的更早消息和滚动位置），完成后 toast「已归入 N 条消息 → 入队 M 条记忆」并 `refreshShell()`；进度状态 `state.sessionArchiving` 只记最近点的那个会话（换会话归档上一份轮询下一轮自退），删会话时按需掐定时器清状态；`events.js` 加 `case "session-archive"`（不走 `busy()`，因为它 finally 会把按钮 disabled 复位，和轮询禁用态打架）。`test_web_page` 的 GET 路由白名单加入 `/api/sessions/{sid}/archive/status`；`test_session_admin` 补 6c（只动该会话游标、空游标成功、在跑 409、失败 ok=False 游标不动重试补完、404/401）；E2E 补会话详情三个按钮断言。版本升 12.27。
  → 改动时注意：`pm.context.system_prompt` 每轮现读，保存即生效不用重启；老配置没这个键要靠 `Config._ensure_defaults` 补空串
  （`set_by_path` 拒绝创建新键，不补就永远存不进去）；20000 字上限前端和后端各挡一道；这页不进 `PAGE_LIVE`，
  编辑器有未保存改动时切页回来也不被后端值覆盖（要丢弃得点「重载」），别把它接进 `PAGE_LIVE`。
- **不做工具提示词注入**：`prompt_hint` 与 system 里的【工具提示】段删了。→ 好的工具描述写在 schema 的 `description` 里，
  下发列表本来就有；提示词里再复述一遍等于每个可能用到的工具都花一份 token，还和 `description` 有两处口径。
  代价是表情/语音这类靠暗示拉触发率的调用变少，实测由 `tests/regression/test_tool_usage.py` 观察。
  → 人设【怎么行动】里留的那几条不算复述：正文=唯一的说话通道、占位词不等于媒体、到点的事要排 task 并把读数存进 kv——
    这些是系统怎么拼它回复的回合语义，写在任何一个工具的 `description` 里都不对位（说的是整轮，不是这个工具）。
- **长期记忆只有两类：`profile`（人物档案）与 `event`（事件流水）**，各按各的活法。
  → 以前 `fact`/`episode`/`preference` 一堆词混着一张表，"小明喜欢美式"和"周五要交稿"用同一套规则处理，
  结果是档案越攒越厚、约定过期了还在提示，谁也分不清哪条该作废旧的哪条该留。profile 只认最新说法；
  event 按时间追加，靠条目自己的 `expires_at` 到期（过期不自动删，但检索/合并都跳过）。v2 用过的 `fact`/`episode`/`preference` 这些旧词在 v3 不再归一，旧库直接不用（口径见「存储与进程资源」）。
  改动时注意：`kind` 只有这两个值，任何写入路径（工具/面板/CLI/归档）都归一到它，非法值按 profile 处理，别加第三类。
- **写入与相似合并都走持久化限速队列（2026-12-19）**：`commit` 只把整理好的事实写入 `memory_jobs`，不在调用线程同步嵌入/调模型；`main.py` 启动后台 worker（`MemoryStore.start_worker`），**每 60 秒最多处理一条**，写入与合并共用限速；上次处理时间存 `meta.memory_worker_last_ts`，重启不重置节奏。`memory_jobs` 字段 `kind(write|merge)/key/payload/status/attempts/error/...`；合并任务按 `key`（簇内 id+正文摘要）去重；失败最多重试 3 次后记 `failed`，模型判定不合并记 `skipped`。
  → 为什么：用户明确提到 RPM 限制，写入和合并都不能爆发式发生；先记录再每分钟做一条，比在归档/工具调用里同步打一串 embedding + LLM 请求稳。
  改动时注意：`archiver`、`memory_add`、面板/CLI 新增回执是 `queued`（入队条数），不要假设调用返回时已落库；测试用 `run_due(now=...)` 单调假时钟推进，覆盖 `test_memory_queue` / `test_memory_commit`。
- **取代判定在 worker 处理 `write` 任务时发生（`memory.reconcile` 默认 false，2026-12-21 起弱模型只追加+去重）**：开着时每条新事实找相关旧条目（整库向量近邻 ≥0.55 取前 5 ∪ 同 `subject_id` 按时间倒序最近 8；没 id 才退回同名），交给 LLM 判 `new`/`update`/`drop` + `retire`（只在"状态已变/约定已完成/说法矛盾"时给）。关着时不算候选池、不调模型，直接去重+追加。判定失败（没 LLM、`reconcile=false`、模型乱答、嵌入挂了）退回直写 + 0.95 去重，绝不因为判不了就不记；`retire`/`target` 身份不匹配会被拒绝（同名不同 id / 别群同名不能改写或作废）。一次处理一条任务，所以每条写事实最多一次判定请求。
- **取代判定埋点（只观测、不改门控）**：触发留两条 DEBUG——`记忆取代判定触发（累计第 N 次）: 新事实 X 条 · 候选旧条目 Y 条` 与 `记忆取代判定分布: …（覆盖 m/n 条）`；进程内累计 `_reconcile_runs`（重启归零）。测试用 `object.__new__(MemoryStore)` 造实例，计数用 `getattr` 兜底；关掉 reconcile 或没有候选时零条；`test_memory_commit` 第 13 节钉住。
- **记忆无容量上限、无命中强化、无遗忘扫描（2026-12-19）**：`max_memories` / `forget_after_days` / `sweep_every_writes` 配置、`memories.hit_count/last_hit_at` 列、`sweep` / `usage` / `retention` / `quiet_days` / `HIT_LONGEN`、面板上限提示与「遗忘扫描」按钮、CLI `memory sweep`、`POST /api/memories/sweep` 全部移除；一次性迁移 `0005_memory_queue` 负责清旧配置/旧列并建队列表（`DB_SCHEMA_VERSION=2`）。
  → 用户要求：记忆条目越多不应被上限/遗忘记分；到期只认条目自己的 `expires_at`，过期的只在检索/合并里跳过，不自动删。检索始终只读，不再有 `touch=True`。
- **相似合并阈值随条数放宽（对 profile/event 一视同仁）**：0.95 起，每多 50 条降 0.01，最低 0.80（`TIDY_BASE/TIDY_MIN/TIDY_PER`）；旧实现给 profile 夹了 0.95 下限，已去掉，阈值真正生效。向量余弦、未配向量按 bigram 包含度；CLI `--threshold` 显式给值时照用。合并范围：profile 按稳定 `subject_id`（可跨会话，没 id 按行隔离），session 事件按来源会话+同一人，同名不同 id 不碰。
- **相似合并是一次 LLM 综合，不是正文拼接（`memory.merge` 默认 true，2026-12-22 起不断综合模糊化）**：关着时 `enqueue_similar_merges` 直接返回 `disabled`、不登记任务（面板预览 `similar_groups` 仍可读）。开着时 `merge_similar` / `enqueue_similar_merges` 只识别相似簇并入队（同簇 key 去重）；worker 每分钟最多处理一条 `merge` 任务，调辅助模型 `merge_memories(items)`，prompt 在 `ggbot/prompts/memory.py` 的 `MERGE_SYSTEM`/`merge_prompt`，模型返回合并后正文或 `NO_MERGE`（不合并则任务 `skipped`、原条目保留）。成功时保留簇内最新写入的条目作载体，写回综合正文并重新向量化，删除其余条目。启动时扫一次，每次写入成功后也扫一次入队（立即合并不在写入路径做）。回归 `test_memory_queue`（含显式关掉 merge 用例）、`test_memory_commit`。
- **记忆没有重要度/星级/保留分**：写入、提炼、工具 schema、CLI、面板都不带分档；`panel_rows` 不再输出保留分/命中/安静天。前端列表左列只显示写入日期（检索态附相关度），表头显示「共 N 条 · 整理队列 N 条 · 失败 N 条 · 上次处理 HH:MM:SS」；没有 `mem-cap` 与 `memory-sweep`。
- **面板的「记忆」页只是平铺台账**：不显示类别/归属，也不按人分组；2026-12-19 起面板不再提供「新增」按钮与写入弹窗，只可编辑已有条目的内容（2026-12-22 起去掉到期日编辑），合并相似确认后只登记到队列并 toast 提示待后台处理（不再当场落库/合并）。
  → 用户要「记忆就是记忆」：面板不再提供类别筛选、归属输入和整组清理，行内只留编辑/删除；新增只能走模型 `memory_add`、归档提炼、CLI 或接口 `POST /api/memories`。
  编辑不收 kind/subject，库里的旧字段仍兼容检索、CLI 与 `memory_add`，但不再出现在页面上。
  整组清理仍由 `delete_memories_by(subject/kind/session)` 提供，归 CLI/运维使用；
  **条件全空就一条不删**，清空整库只有 `main.py --reset-db`。
- **图片先描述再入库**：入站图片走识图，正文落成 `[图片]（描述）`；这个形状就是历史里的形状，模型学到的是"我看过了"。
- **聊天历史只写昵称，归档提炼内部才带稳定 id（2026-12-22 起）**：历史和本轮消息每行写成 `昵称|消息`（`context.sender_name`，没有昵称用 openid 前 4 位兜底），不再带 `#id` 尾巴——历史按会话独立、读起来干净。
  没有昵称时只剩这 4 位，不会写成 `id#id`。
  → QQ 昵称既会改又会撞车：只写昵称时，同一个人换了昵称被当成两个人、两个人撞了昵称被当成一个人，
  模型分不清这句话在回谁（「分不清人」）。这 4 位是唯一不会变的。
  → 入库的展示名**先认 `actors` 表**（面板/`admin_manage` 给这个人定的叫法），没登记过才退回这次事件带过来的昵称。
  改动时注意：**2026-11-30 起归档提炼必须带 `[时:分] [群聊/私聊] [昵称#id]`**——稳定 id 是记忆 `subject_id` 的来源，
  只给裸昵称会让同名的人并档；旧的 `sender_label_plain` 已删除。`@` 的解析仍走不带 `#` 的 `@昵称`，人设里也点明了这标记只给模型看、别照抄进正文；
  取名只在入站那一次查 `actors`，别在上下文拼装的热路径上加查库。

- **固定记忆注入：删除后又恢复（2026-11-30 删 → 2026-12-21 恢复）**：`ContextBuilder.memory_block` / `_memory_lines` / `MEMORY_BLOCK` 曾整条移除，现因接入模型架构较弱、不会主动调 `memory_search` 而恢复。
  `assemble` 与 `live_snapshot` 按本轮内容（群友的话或日程指令）检索 top-3 拼进最后一条 user 的【相关记忆】段，排在新消息头之前。
  → 当年删除的理由：短句（"在吗"）也捞回一批无关旧条目；注入行只到日期、不带来源会话；命中用 `touch=True` 回写让噪声越活越久，形成"越记越混"的正反馈。
  → 恢复时把噪声源头断了：**检索只读、不再 touch**（命中强化/淡出早已整体移除）；`memory.reconcile`/`merge` 默认关，写入只追加+去重，不再让弱模型做取代/合并判定；注入行带归属/类别/时间或到期，正文截到 160 字。
  → 检索走独立限流通道（`ThreadPoolExecutor(max_workers=2)` + `BoundedSemaphore(2)`，5 秒超时，槽满/超时/无命中跳过），不占默认线程池（LLM 请求也在用）、不拖垮本轮回复。`memory.inject=false` 可关。
  改动时注意：记忆段拼在最后一条 user（不进缓存前缀）；`memory_search` 仍是 L1 全量下发，供针对性回忆；`test_memory_inject` / `test_context_limits` / `test_presence_behavior` 钉住注入与开关。
- **每条消息进上下文不注入时间（2026-12-21）**：历史行、本轮实时消息统一成 `会话|用户|消息`
  （`群聊#a1b2|小明#5401|正文`，系统行 `系统#0000|日程状态|内容`）；自己的历史回复只放纯正文。
  → 为什么：每行前缀 `HH:MM|` 既占 token，又让模型误把时间当消息内容照抄；需要时间时模型自己调 `time` 工具。
  改动时注意：聊天上下文不注入时间；归档用的 `fmt_archive` 仍保留 `[时:分] [群聊/私聊] [昵称#id]`，
  因为记忆提炼要靠时间判断相对日期与到期。`util/text.strip_context_tags` 保留剥除旧 `[时:分]` / `[--:--]` 标签的规则，兼容模型照抄旧格式。

- **记混治理（2026-11-30）**：从「名字即身份」改成「稳定 id 才是身份」，并给记忆补来源与作用域。
  → 数据：`memories` 新增 `subject_id`（稳定 openid）、`source_session`、`source_msg_id`、`scope`（global/session）。
    `subject` 只存展示名；`昵称#id` 由 `Storage.resolve_subject` 按「id 前缀 → 本会话唯一同名 → actors 唯一 → 全局消息唯一」解析，任何一步多候选都不猜。
    **同名不同 id 永不自动合并**：去重/合并只在 `subject_id` 相等时进行；没 id 的旧条目按行隔离，宁可多一条也不把两个人并档。
  → 作用域（同日稍后已取消）：曾让 profile 全局、event 按来源会话隔离；现在记忆只有一本台账，`memory_search` 不分会话、没有 `scope` 参数。
    `scope` 列留在库里兼容旧数据，检索不再读它。`search` 结果带 `subject_id/source_session/source_msg_id`；profile 读时按 `subject_id` 只返回最新一条（没有 id 的不收敛）。
  → 归档：`fmt_archive` 带 `[时:分] [群聊/私聊] [昵称#id]`；提炼 prompt 要求 subject 抄完整标签；归档按会话独立，每批把来源会话写进 `session_id/source_session`，不再跨会话切段。
  → 检索：向量 + 关键词混合召回，没有 embedding 的行不再被 `with_vec` 分支静默跳过；向量接口失败退回关键词。
  → 上下文分层：历史保持时间顺序、只滤掉其它会话的助手消息；当前会话被别群消息挤离尾部时，尾部重复最近 12 条并加一句衔接提示，不重排整条时间线。
  → 迁移：统一迁移 `0002_memory_identity` 一次性执行（先 SQLite backup、再补列/索引、反查 id、只合并确定同一 id 的完全重复；歧义、冲突档案、近似重复只出 JSON 报告），已并入 `python deploy/migrate.py`，不接启动路径。
  → 回归：`test_memory_identity`（同名不同 id/profile 收敛/混合召回）、`test_context_layering`、`test_memory_migration`（旧表迁移、歧义清单、幂等、备份）。
- **记忆不再分个人/全局（2026-11-30 同日）**：用户要求「记忆就是记忆」——`memory_search` 去掉 `scope` 参数、查整本台账；
  CLI 去掉 `--global`；检索与候选池都不再按 `session/scope` 过滤，`_scope` 方法删除。
  → 作用域区分让模型先判断"这条记忆归哪个群"再查，反而增加心智负担；`subject_id` 防同名、`source_session` 留来源已够定位。
  改动时注意：别再给 `search` 加会话过滤；`scope` 列只作历史兼容，检索不读它。

## 富媒体与占位符

- **占位词只有一份词表**（`ggbot/util/text.py` 的 `_PLACEHOLDER_WORDS`，由同一个 `_token()` 拼出形状，入站标记、出站拦截、日志清洗共用 PLACEHOLDER_RE / PLACEHOLDER_INLINE_RE；沉默类词也在这一份里，另配一个只认它的 SILENCE_RE 用来判"整条正文都是标志"）。
  提示词里不举带括号的例子，否则模型照着写。纯占位符拦下不发，混排的剔除占位符后余文照发。
  → 形状必须连着**括号里那一小段标识**一起吞：8 位短 id（`[语音 6ce72460]`）、冒号后的表情名（入站 `[表情:偷笑]`）、空格后的文件名（`[图片 cat]`）。
  入站标记长什么样，模型就照抄什么样——旧形状只吞 id，模型把 `[表情:偷笑]` 写进正文时那串脏括号会原样发进群，又作为历史记录喂回下一轮，越用越像"这里允许写"。
  改动时注意：这套正则只用于出站正文与日志清洗，**入站内容不剥**（`[表情:偷笑]` 是"有人发了个表情"的唯一记录，剥了就等于删数据）。
  → 已知缺口（2026-11-08 真实 LLM 抽测撞见）：词表里只有媒体与沉默那几类词，模型把**工具名**写成正文方括号时不拦——
    `tests/regression/test_tool_usage.py` 里它没真调工具，而是把 `[memory_add] content: … subject: …` 当正文吐出来，这一串会原样发进群。
    **2026-11-28 已硬挡**：`text.tool_placeholder_res(names)` 按注册表真值构建拦截形状（名字由 `ToolExecutor` 建好注册表后注入 `outbound.tool_names`，不手写第二份名单，新增工具自动覆盖）；
    整条都是工具名占位 → 拦下回错让模型直接调工具，夹在真话里 → 剔除余文照发，与媒体占位符同一套处理。断言在 `test_agent_fallback.py` 3.7。
    人设【怎么行动】那句「工具名是你自己看的，别把它说进群」留着当软约束，硬挡兜底。
- **QQ 官方自带表情发不出去，是平台限制、不是实现缺口**：发送侧只有 `msg_type=0` 文本 / `2` Markdown / `7` 富媒体，
  内嵌表情语法 `<emoji:id>` 官方写明「仅频道可用」（且只支持 type=1 系统表情），表情表态也只有频道支持（口径见 2026-11 官方《消息类型》《文本交互》）。
  → 群里/私聊收得到小黄人（`<faceType=1,…>` 还原成 `[表情:偷笑]`），发回去只能是表情包里的图片（`emoji_*` 三件套）
  或正文里的 Unicode 表情字符（不走这套拦截，按普通文本发出）。
  改动时注意：**别为 `<emoji:id>` 加发送分支**——群/私聊里它只会原样显示成标签文字，等于把脏文本发给用户；
  要扩"表情"能力只有往表情包加图片这一条路（挑图靠向量，见下条）。
- **富媒体用 6–8 位短标识**（`[图片 6ce72460]`），和 `temp/` 落地文件对得上，能 `@`/引用回发。
- **表情挑图靠向量，不建情绪标签表**：Qwen3 嵌入要 Instruct/Query 前缀、`min_score≈0.50`；没配 embedding 时按字面（bigram）兜底，
  此时不分档也不给邻近项。→ 情绪表要人维护且永远漏，描述一句自然语言既给人读也给向量用。
- **表情库三层各管一段**：`emoji.py`（`EmojiLibrary` 编排）/ `_emoji_store.py`（`EmojiStore`：素材目录 + 三份 JSON 读写）/
  `_emoji_match.py`（`EmojiMatcher`：嵌入、排序、同档里选哪张）。→ 原来一个文件里混着"文件在哪、字节怎么写、图怎么挑"，改一处要读全篇。
  改动时注意：下划线开头 = 不是工具，基座扫模块时跳过；别把内部层写成第 4 个工具，也别把挑图逻辑塞回 `emoji.py`。
- **目录是唯一真相，三份 JSON 全是它的缓存**：`index.json` v4（`{file, desc, added_at}`，进版本库，描述是人写的）、
  `vectors.json`（描述向量，派生，gitignored，删了能重算）、`usage.json`（发过几次/上次何时，派生，gitignored）。
  → 分开是因为重写代价不同：整包重算向量要几秒，只改一句描述不该连带把别的描述嵌一遍（批量 64 条一次）。
  改动时注意：写入按脏标记只落改动的那一份；索引格式升版由迁移系统一次性完成，运行期只认 v4，不在读路径兼容旧版；不要为索引加启动迁移脚本。
- **浏览是只读路径**：面板列表一行不写盘、一次不嵌入（3000 张实测冷读 141ms、热读 1.1ms）。→ 打开页面不等于改库，
  也不该因为有人看了一眼就重算向量。向量只在真的挑图那一轮补齐。
- **扫目录缓存 = 3 秒 TTL + 素材根目录 mtime**：目录动过（增删文件）立刻重扫；子目录里塞图仍可能晚 3 秒，所以面板「刷新」走 `?force=1`。
  改动时注意：任何写入都要把扫描缓存作废，否则"写入后列表里看不见"。
- **同档里先躲开刚发过的、再挑用得最少的**；整库没一张够像时把邻近几张（带分数）如实回给模型（`near`），由它决定退一步发还是改口说话。
  → 每次都给同一张最配的，群友看着像坏掉的点唱机；硬凑一个"最接近"发出去，等于替模型做了一个它本来能做的判断。
- **入库只有一条路**（`save_emoji` 与 `POST /api/emojis/import` 接口共用同一个函数）：按内容摘要（sha1 前 12 位）命名并去重——同一张图换扩展名再传也算重复；单张上限 8MB。
- **表情库是一个统一目录，不分「内置/收藏」**：图片放 `tool/emoji/` 就算入库，索引 v4 的条目只有 `{file, desc, added_at}`。
  → 旧 `source` 字段只是文件所在子目录的前缀（`stickers/`→builtin、`user/`→user），而内置表情早在清空素材那次就没了，
    「内置」变成一个永远为真的假类别；`save_emoji` 收的图和人手工放的图对模型是同一件事——都是"库里有这张"。
    两边的 `desc` 也都是同一套（识图写或文件名兜底），按来源筛选没有任何信息量。
  改动时注意：`_scan()` 是**整个素材目录递归**，老机器上 `stickers/`、`user/` 里的图会被一并收进库，不用搬文件；
  上限按整库算（`max_stickers`，默认 200）；这个目录现在代码和素材同住一层，所以素材图不进版本库要靠白名单挑出来
  （`.gitignore` 整目录忽略 `tool/emoji/**`，再用 `!` 只放回 `__init__.py`、`emoji.py`、`_emoji_store.py`、`_emoji_match.py`、
  `index.json`、`config.example.json` 与初始表情包 `stickers/`）。仓库当前自带 64 张初始表情（文件名即描述兜底），
  文件名就是描述兜底，新机器一启动就有图可挑，不必先把库留空。部署侧只同步代码、配置模板与 `stickers/`
  （`deploy/rsync-filter.txt` 里 `- tool/emoji/**` 排在几个 `+` 之后）——用户后来丢进目录的素材是服务器本地状态，
  仓库里那份空索引对它没有意义，而 `--delete` 清掉服务器上的图就是清掉用户素材。
  **这份清单在 2026-11-05 炸过一次线上**：以前它用 `--exclude-from` 读，放行行写成 `!`，服务器上表情代码同步成空壳、
  注册表从 16 个掉到 13 个，而本地 47 项回归全绿（回归读的是本地目录，看不见 rsync 干了什么）。实测 rsync 3.2.7 的
  `--exclude-from` **根本不认 `!`**（放行一条都不生效），所以清单改成 filter 规则语法（`- 模式` / `+ 模式`），CI 用
  `--filter="merge deploy/rsync-filter.txt"` 读它。规则本身仍有两个和 `.gitignore` 相反的口径：取**首个**匹配生效
  （`.gitignore` 是最后一条说了算），所以 `+` 必须排在 `- tool/emoji/**` 前面。这两条现在由 `tests/regression/test_deploy_scripts.py`
  按 rsync 的口径把清单跑一遍盯住——它不装 rsync 也能验，逐个文件算出「到不到得了服务器」。

## 生成媒体（media/generate）

- **生成完就走既有发送通道**：`generate_image` 把产物写到 `temp/tool/media/generate/`，
  再交给 `ToolRuntime.send_media`（file_type 1），入库标记仍是 `[图片]`，不新增占位词、不新增发送形态。
  → 生成与普通转发对模型是同一件事"这里出现了一张图"；再加一套标记就要动词表、日志和测试三处。
- **参数只留 prompt / refs / ratio**：`image_size` 放配置里由部署方定，
  模型不该在一次聊天里挑分辨率。→ 少一个参数就少一种失败与一段 token；生图已经慢，别把回合浪费在调参上。
- **生图 L4（心腹）**：一次要等几十秒，也是真花钱——"替群里做一件有成本的事"该单独一档，
  而不是跟发语音、写记忆这类 L2 的"说一句话"同档。`config.levels` 可按群放开。
- **生视频（`generate_video`）在 v3 下线**：异步任务、轮询到 `completed` 再下载，一段几十秒到一分多钟，
  失败面（队列满、超时、递归找 `.mp4` 地址）比生图宽一倍，群里几乎没人真等得起。
  → 代码、配置键、README/MEMORY 同批删；转发现成视频的工具也一并删了（见「工具与权限」），群里没人用它。
- **参考图（`refs`）只收 `temp/` 与 `tool/emoji/` 下的本地路径，工具自己不抓外部 URL**
  → 群友发的图本来就落地在 temp/，接口对两种输入都收（公网 URL 或 base64），去拉网图等于白加一处 SSRF 面。
  改动时注意：`tool/emoji/` 现在代码和素材同级，所以这条白名单必须再按图片扩展名过滤——和出站本地媒体
  （`ggbot/core/outbox.py`）共用 `ggbot/util/media.py` 的 `EMOJI_IMAGE_EXTS`，另外两边都排除 temp 里的 logs、拒 `config.json`/`.key`/`.pem`，两处要同进同退。
- **凭据与固定素材缺失 = 未启用**（`api_key` 为空、或 `send_voice` 缺 `tool/media/audio/voice_ref.wav`，配置里 `enabled=true` 也不进下发列表）
  → 这些都是部署时就定好、运行中基本不变的东西，判定一次就够，没凭据/没素材就别让模型调，省一轮必然失败的往返。
  **会随聊天长大的素材不套这条口径**：表情库为空时 `send_emoji` 照样下发，调用时才如实失败（详见「工具与权限」的空表情库那条）。
- **接口的字段口径以当期文档为准，别照旧脚本抄**：Agnes 视频 7 月那版吃 `width`/`height`/`num_frames`/`frame_rate`，
  2.5 版把这些列为禁止字段（传了 400），改成 `mode` + `seconds`（字符串 4–12 秒）+ `size` 档位 + `aspect_ratio`，
  轮询也要多带 `model_name`；`agnes-video-v2.0` 直接从分组下架（404）。→ 这类第三方生成接口会整版换参数，
  所以只锁"能跑通的那一种形状"，参数收在配置里，实测报错就写进注释。
- 视频只走 `text` / `keyframe`（首帧、首尾帧），不做 `reference`：参考模式要求素材公网可达，本地图没法直链。
- 提交任务遇 `503 video_queue_full` 是队列满，不是参数错：按 `max_retries` 退避重试，别把 503 甩给模型。

## 日志口径

- 只写 `temp/logs/ggbot.log`（轮转）+ `stdout.log`（兜底），不再有 `botpy.log`，根目录不落日志。
- **日志跨重启追加，不是每次启动清空**：`RotatingFileHandler` 只要 `maxBytes > 0` 就把 `mode="w"` 换成 `"a"`，
  所以以前那个 `mode="w"` 是个从未生效的写法。→ 保留历史是有用的：线上出问题往往是几小时后反馈、中间可能已经推过一次版，
  上次进程的报错行还在文件里才查得到（`[SILENCE]` 那次就是靠重启前的日志定位的）；体积不用怕，轮转封顶 5MB × 6 份。
  改动时注意：`setup_logging` 里显式写 `mode="a"`，别改回 `"w"`——它不改行为，只会让代码和文档又开始说谎。
- **一条信息只打一行**：入站 `收到 [小明/5401] @=1: …`；模型调用的工具唯一形态 `工具 X（admin=昵称/4位id(L2), k=v）`；
  代发正文不是工具，记 `发送: <正文>`（每条消息一行、INFO，不带 admin）；@ 成员、图片描述、语音转写都只出现一次。
- **发正文不暴露给模型，日志里就不该长得像工具调用**——它是"系统替模型说了一句话"，
  所以按发出结果记，失败只说 `发送未成功: …`，不再出现 `工具 send_text（admin=…, content=…）`。
- 每行都带调用方会话列（工具/LLM/识图/作息都是），特权工具（L3+）INFO、空转上下线降 DEBUG。
- **默认等级是 DEBUG**（代码兜底、`config.example.json`、本地与线上的 `db/config.json` 四处一致），要 quieter 就在面板「日志等级」里切，保存即热生效。
  → 用户两次报「看不到 DEBUG」，原因有叠加的两层，改一层没用：**文件里没写**（以前默认 INFO，且 `deploy/ggbot.service` 曾钉死 `--log-level INFO`——启动参数盖掉配置，unit 里现在不带这个参数）；**界面又默认筛掉**（日志页下拉和 `page/logs` 的 `level` 都曾默认 `INFO 及以上`）。现在两处默认都是 DEBUG。
  改动时注意：手工起 `start_*.sh` 才用 `--log-level DEBUG` 这个参数，别把它抄进 unit；DEBUG 只放业务行，第三方库固定 WARNING，体积靠 5MB × 5 轮转封顶。
- 改动时注意：措辞被 `tests/regression/test_log_format.py` 锁住，改文案要同步改测试。

## 工具与权限

- **一切皆 Tool**，按能力域放在根目录 `tool/{core,memory,media,emoji,task,kvdb,web,email,admin}/`，每个目录自包含代码 + `config.json` + 数据；
  拷走文件夹就能迁移。`silence` 单独成 `core`（回合控制，同目录还有归属专属的 `bash`），`schedule`→`remind`→`task`、`mail`→`email` 按能力域直命名，
  富媒体（语音克隆 / 生图）合在 `media`，表情从 `media` 底下升到顶层 `emoji`（它有自己的目录契约与素材目录，不该寄在"媒体"下），
  记忆与上下文合在 `memory`，联网（搜索 / 抓取 / 当前时间）单独成类，`kvdb` 只干"存一小段带名字的值"这一件事，`admin` 只有权限管理一个工具。
- **工具提示词的权重按决策复杂度配，不追求等长**：2026-11-27 把 21 个工具的 `description` 与 `run()` 逐条对了一遍，没有事实性错配（说的边界代码都真在执行）。
  2026-11-28 又与人设一起简化一轮：description 只留触发场景、边界与返回值语义（old/found=false/截断/失败回执这类 schema 装不下的），删复述与形容词；人设侧把 kv 键名细节、工具点名交回 description 与 TASK_BLOCK，避免同一口径两处各写一遍。人设 2133→1883 字、description 合计 2496→2147 字。
  字数分布：`task_add` 646 / `admin_manage` 412 最重，是因为它们把 `WHEN_HELP`/`REPEAT_HELP`、`LEVEL_ROSTER` 这些模型必须照着填的对照表注入进了描述，砍了就不会排任务/换算等级，重得有理由；
  `time` 54 / `kv_del` 63 最轻，是因为它们没有决策点，垫长反而是噪声。
  → 唯一真失衡的是配对工具 `fetch`（90）对 `search`（235）：search 写了失败处置（不沾边换词、额度用完别搜）与 read 交叉引用，fetch 什么都没有。已把 fetch 补到同一量级——不占搜索每日次数、search 开过 read 就别再 fetch 同几条、抓不到就直说别凭标题硬编。
  另把两处硬上限提前写进参数说明（生图 prompt≤800 字 / refs≤3 张、语音 text>60 字会被拒），省得模型撞一次拒绝才知道边界。
  改动时注意：描述是请求前缀的一部分，改一次线上前缀失效一次；别为了"看起来整齐"给简单工具垫话、也别把对照表从复杂工具里抽走。触发率只由 `test_tool_usage` 真实 LLM 观察（不执行、不硬断言），改描述后跑一遍看分布。
- **`send_image` / `send_video`（转发现成的图或视频）与 `clear_context`（清空本会话上下文）已整体删除**：
  → 前两个是"把群里已有的东西原样再发一遍"，QQ 侧本来就允许用户自己转发，工具位与等级面白占着；要一张**新**图靠 `generate_image`。
  `clear_context` 是模型能自己动手抹掉一段对话历史的能力，这类"改机器状态"的动作只留在面板「会话」页与 `ggbot.cli clear`——
  跟当初删掉 `tool/fs` 是同一条判断：机器人只做"在群里说话 + 联网查 + 发媒体"，Agent 方向不做。
  改动时注意：删工具要连 schema、`config.example.json`、等级表、面板分类映射（`static/js/tools.js` 的 `TOOL_CATS`/`TOOL_CAT_ORDER`）、
  README 与本地测试一起删净；`tests/regression/test_tool_layout.py` 断言注册表里不再出现这三个名字，也不留旧目录壳。
- **文件读写分类（`tool/fs`）已整体删除**：机器人只做"在群里说话 + 联网查 + 发媒体"，不再替人操作服务器上的文件，Agent 方向暂时不做。
  → 留着就等于一份带密钥读取面、一套沙箱拒绝清单和两个特权工具位（L3/L4），而这些代码长期没人用；删的时候连 `fs` 的
  schema、`config.example.json`、等级说明与本地测试一起删净，`tests/regression/test_tool_layout.py` 断言仓库里不再残留 `tool/fs` 目录。
  改动时注意：面板分类映射（`static/js/tools.js` 的 `TOOL_CATS`/`TOOL_CAT_ORDER`）、`admin_manage` 的六级能力文案、
  README 的等级表都要跟着分类表走；线上那台 `tool/fs/config.json` 被 rsync 的 `config.json` 排除项护着，`--delete` 清不掉，
  目录壳要手动删（没有 `__init__.py` 就不会被注册表发现，只是留个空壳）。
- **目录名、数据目录名、工具名是三套外部契约**：分类目录决定 `category`（面板分组与排序），`data_name` 决定配置与素材落点
  （`.gitignore`、deploy 的 rsync 排除项都按它写），工具名出现在人设提示词、`config.levels` 键与测试断言里。
  → 本轮 `chat/knowledge` 拆成 `core/media/memory/web`，数据目录 `chat/gen`→`media/generate`、`knowledge/web`→`web`，
  `memory_write`/`memory_search` 改名 `memory_save`/`memory_fetch`，表情三件套跟着所在数据目录改名
  `send_sticker`/`sticker_list`/`sticker_save` → `send_emoji`/`emoji_list`/`emoji_save`（模块 `tool/media/sticker.py`→`emoji.py`）。
  2026-11-05 又收了一次：分类目录 `schedule`→`remind`、`mail`→`email`，表情从 `media/emoji` 升到顶层 `emoji`（代码和素材同级），
  `time` 从 `core` 挪进 `web`（它是"现在几点"这类联网问事实的入口，跟搜索/抓网页一条能力域），
  工具名去掉重复的分类前缀：`memory_save`→`memory_add`、`memory_fetch`→`memory_search`、`web_search`→`search`、`web_fetch`→`fetch`、
  `send_voice_clone`→`send_voice`、`remind_cancel`→`remind_del`（语义没变，只是名字里那个"取消"和别的工具不一致）、
  `manage_permission`→`admin_manage`、`emoji_list`→`list_emoji`、`emoji_save`→`save_emoji`。
  2026-11-08（v3.4）再来一次：`remind` 重做成 `task`（到点不再是念一句写好的话，是跑一个完整回合），
  目录 `tool/remind`→`tool/task`、工具 `remind_add`/`remind_list`/`remind_del`→`task_add`/`task_list`/`task_del`，
  面板页与 CLI 子命令跟着从 `schedule` 改成 `task`（这一次不再保留两个名字——那一页管的已经不是"提醒"）；
  同一版新增 `kvdb`（`kv_set`/`kv_get`/`kv_list`/`kv_del`，L2）和 `core` 里的 `bash`（L5）。
  → 名字前缀在分类已经存在时是纯噪声（`web.web_search`），面板与日志里读到的应该是能力，不是路径复述。
  改动时注意：换目录要在**每台机器各搬一次**已有数据（素材、参考音频、含密钥的 `config.json`），搬漏一次等于工具"未启用"；
  换工具名会让 `config.levels` 里的旧键静默失效（回到代码默认门槛），统一迁移 `0003_tool_dirs` 一起做目录搬迁与 levels 改名——
  它按文件搬、目标已存在只跳过不覆盖，可以重复跑，本地和服务器各跑一次。
  只换工具名时数据契约别顺手改：`data_name` 与素材目录留着——它们对应磁盘上真实存在的东西和服务器上已写好的配置，改名等于要搬文件。
  **表情目录现在代码和素材同级**（`tool/emoji/` 里同时有 `emoji.py`、`config.json` 和图片），所以凡是"只准读这个目录"的地方
  都必须再按图片扩展名过滤——出站 `ggbot/core/outbox.py` 的本地媒体白名单与生图的 `refs` 都这么做，扩展名清单只有
  `ggbot/util/media.py` 的 `EMOJI_IMAGE_EXTS` 一份。以前它嵌在 `tool/media/emoji/` 时整目录都是素材，不用这层判断。
  真要改契约时走"读时兼容、不搬文件"这条路：表情库并成一个统一目录后，扫描改成递归整目录，
  老机器上的 `stickers/`、`user/` 里的图照样进库、只是不再当分类；配置键 `max_user_stickers`→`max_stickers`
  不用迁移，`load_config` 按 defaults 补齐新键并回写，老键留在文件里变成死字段。
- **门槛只在执行期生效**：发送者等级 0–5（`permissions`），工具 `min_level` 1–6（6=永久锁）。启用的工具**一律全量下发**，
  不按等级裁剪 schema，按 (门槛, 分类, 名称) 固定排序，好让所有会话拿到同一份列表；越权调用由执行器直接失败返回
  「权限不足：{name} 需要 L4，当前 L2」，未知工具名返回「未知工具 {name}」。
  → 以前按等级裁剪，等于把缓存前缀按人群切成几份，等级不同的会话互相挤不掉前缀；而"低等级看不到"也没真挡住什么——
  模型照样能凭记忆编出工具名，最后仍要靠执行期那一次校验。6 级是唯一的列表例外：谁都不下发，面板也当它是锁。
  改动时注意：`config.levels` 覆盖的是门槛值而不是可见性，别把它当开关用（`enabled=false` 才是不进列表的理由）。
- **没有 owners 引导，L5 只在面板手动设**（2026-11-19 删）：`permissions` 只剩 `default_level`，`Permissions` 构造不写 `actors` 表、不发 WARN。
  → 以前 `permissions.owners` 列表会在首次启动把未登记的 openid 补成 L5，为空再打一条 WARN 提醒去填；但 openid 是平台侧身份，
  本机配置拷不到服务器，这个键两头实际都空着，只剩一条没人照着做的启动告警。提级本来就是面板「用户」页的一次性手动动作，不值得为它留一条配置引导路径。
  改动时注意：`--reset-db` 会清掉全部等级（没有键能重新引导回来），README 部署段提醒首次部署先在面板把自己置 L5。
- **管理动作要能被口语调用**：`admin_manage` 支持昵称/4 位 id/openid、等级词、重名给候选、越级与同级保护，
  并有 `list`/`help`——不要让管理员猜参数。
- **空表情库照样下发 `send_emoji`**：调用时才如实返回「表情库为空（图片放 `tool/emoji/`…）」，模型改用说话就行。
  → 早期是"没素材就不给看 schema"，但那要每次请求扫一遍目录才能让列表稳定；素材会长会删，把它当下发条件等于每轮重算列表、
    正好劈开缓存前缀。凭据（Agnes/MiMo key）不一样，它只在部署时变，所以仍按 `enabled` 决定进不进列表。

## 定时任务（task：到点跑一个完整回合）

- **一句话定位：`task` 不是"到点念一句写好的话"，是"到点开一个真回合"**：巡检把到期行交给 `PresenceManager.run_task` → `TurnDecider.run_task`，
  拼上下文、下发全量工具，让模型自己去查（`fetch`/`search`）、自己去比（`kv_get`/`kv_set`）、自己决定说不说，说完按普通回合落库。
  → 上一版 `remind` 只会"到点把当初那句原文 @ 给某人"，所以"每天 18 点看一眼网站有没有变化再汇报"这种要求根本做不到——要它做就得跑模型。
    代价是每一场一次请求，所以门槛从 L2 抬到 L4、间隔有 `min_interval_sec` 下限，这两处都是为这条代价服务的。
  改动时注意：**不要给任务加"廉价直发"分支**（哪怕 instruction 看起来只是一句话）。两条路就是两套校验和两套措辞，而"要不要说、说到什么程度"本来就该模型判断；
    也不要另开第二条出站（`speak` 这类"替别人念一句写好的话"的方法已整条删掉），出站只有正文通道那一条。
- **五种落定状态**（`run_task` 的返回值，日志和 `tasks.status` 都按它走）：`sent`（写了正文、回合已提交）/ `silence`（模型调了 silence，什么都没发）/
  `blocked`（出站被本地频控拦住）/ `error`（模型请求或工具报错）/ `denied`（创建者权限已降为禁止）。
  → `blocked` 与 `error` 必须分开：前者是平台节奏问题（`continue`，留在 `pending` 下一轮重试，不计失败），后者是真坏了。把频控算进失败会让一次深夜限流把整条任务打死。
  改动时注意：`denied` 在开回合之前就判掉；`error` 看 `ctx["tool_error"]`、`sent` 看 `ctx["sent_any"]`——这两个键就是"这一轮发生了什么"的唯一信号，别再立标志位。
- **权限的主体是"当初排下这条任务的人"**：`perms.resolve(task["owner"], task["owner_name"])` 还原 actor，等级 ≤ 0 直接 `denied`（连回合都不开）；
  到点那一轮的工具门槛按这个人裁。
  → 让触发时的在场者（可能是群友 B）的等级决定别人排的任务能调什么，等于借一条排好的任务越权；创建者被降到禁止，那条就该停住，而不是换个主人继续跑。
- **真相在 `tasks` 表，进程里只有一个巡检循环**：`main.py` 起 `Tasks.run()`，每 `scan_interval_sec`（默认 15s）扫一次到期行；启动时另跑一次 `sweep()`。
  → 排好的任务必须活过重启，所以不能放内存堆；工具实例与巡检实例各持一个 `Tasks`，状态全在表里，两边看到的是同一张表。
  改动时注意：不要加"下次触发时间"堆、定时器句柄缓存之类第二套状态，扫表 + `status='pending'` 就是唯一真相。
- **旧 `reminders` 表的数据不迁移**：v3.4 起没有任何代码读它，`tasks` 从零开始，线上挂着的旧提醒不会自动变成任务。
  → v3 的政策本来就是"大版本不保运行数据"；真需要保留就在服务器上手动 `INSERT INTO tasks SELECT …` 一次，别在代码里养一套兼容两种表形状的读取路径。
- **连着失败 `max_failures`（默认 5）次才 `failed` 退场**：中间几次仍是 `pending`，由巡检下一轮重试；`failed` 的行重新排一次（对话里重排或后端 PUT）就回到 `pending`
  （`update_task` 顺手把 `fail_count` 清零），跑成一场则由 `reschedule_task`/`complete_task` 归零。失败原因只有 `_FAIL_REASONS` 那两类，面板行上直接显示「失败 2 · 模型请求或工具报错（详情见日志）」。
  → 不封顶就会在深夜为一条永远坏掉的任务反复烧请求；不计数直接退场又会被一次限流误杀。
- **周期项的下一场从「原本那一格」往后推，不从"现在"推**（`core/schedule/rules.py` 的 `advance(due_ts, rule)`），跑完一场只 `fired_count +1` 并把到期推到下一格，状态仍是 `pending`，
  排满 `times` 场（或算不出下一格）才置 `fired`；`times=0` 是不限场数，靠取消退场。
  `every:30m`/`every:2h`/`every:1d` 是 v3.4 为"每隔一阵看一眼有没有变化"新加的间隔规则，和 daily/weekly 共用 `rule_seconds` 一份算法，间隔下限由 `min_interval_sec` 拦。
  → 从"现在"推的话，8 点的打卡迟到两分钟发出就永久变成 8:02，一路漂下去；`monthly` 在解析时把几号钉进规则串（`monthly:31`），遇到没 31 号的月份 clamp 到当月最后一天、
    下个月又回到 31 号——不钉号就会一路漂到月末再也回不去。规则串本身自解释（`''`/`daily`/`weekdays`/`weekly`/`monthly:D`/`every:N{m,h,d}`），面板和日志都用 `rule_label` 说回人话。
- **错过宽限（`miss_grace_sec`，默认 300s）分两种处置**：一次性项直接 `expired` 不跑（`任务过期未跑（错过 …s，宽限 …s）#id: …`），
  周期项是 `_catch_up` 把到期推到第一场还没到的格子、跳过欠下的那几场，**不消耗已发场数**（`任务跳过 N 场未跑…`）。
  → 进程关了一小时才冒出来的「五分钟后把结果告诉我」只会让人莫名其妙，宁可作废；但停一周不该把一整年的日更清零，也不该在重启瞬间把欠下的场次一次灌完（每一场都要跑一次模型）。
- **清理只碰终态行**（`fired`/`cancelled`/`expired`/`failed`）：`purge_tasks`、`delete_terminal_before`、`delete_oldest_terminal` 的 SQL 里都写死 `status<>'pending'`，
  `purge_tasks` 还拒绝"没有任何筛选条件"的删除，面板和 CLI 同样显式挡掉 `status=pending`；`max_rows` 比的是**整表行数**不是待触发的条数。
  → 还在排的任务被一条 `DELETE` 悄悄删掉等于吞掉一次约定，比事故更糟的是没人知道发生过；上限若只看 pending，巡检一删历史就会让"是否超限"跟着抖动，删多删少说不清。
- **`when` 与 `repeat` 的解析全项目只有 `ggbot/core/schedule/rules.py` 一份**（日程域已下沉 core，`tool/schedule/schedule.py` 只剩四个工具 schema）：`when` 只认固定写法（`+30m` / `+2h` / `+1d` / `18:30` / `10-30 18:30` / `2026-10-30 18:30`），
  中文自然语言由模型先调 `time` 换算；`repeat` 只认 `daily`/`weekdays`/`weekly`/`monthly`/`every:N{m,h,d}`（含中文说法）。报错文案都带上合法写法（`WHEN_HELP` / `REPEAT_HELP`），模型看一次就能改对。
  → 自己养一套中文时间解析（"下周三下午"、"傍晚"）是无限期的边界修补，而模型本来就会查日期；面板要是再写一套 `when`，两边对"明天 8 点"的理解迟早分叉——所以面板改时间送的是日期选择器算出的**绝对 unix 秒**。
- **面板「任务」只删不建**：分组视图 + 统计 + 筛选 + 行内删除、批量清理历史与按保留期清理；**没有新建入口，也没有改期/取消按钮**，排任务与调整都回到对话里说。
  → 面板排任务要的是另一套时间输入，而 `when`/`repeat` 的解析只该有一份实现；再开一个 `task_update` 只得多养一套校验和一套措辞。
  改动时注意：后端 `PUT /api/tasks/{id}` 与 `POST /api/tasks/{id}/cancel` 仍保留（巡检与测试口径在用），只是面板不再暴露按钮；
  ① 改接口只把用户**真动过的那一格**发给后端（逾期项预填的就是已经过去的时间，改个错别字不该被「必须是将来」挡回来）；
  ② `pending` 与 `failed` 都改得了（后者改一次就是重新排上），其余终态 400，工具没挂载 503；面板与巡检抢同一行时 `update_task` 改不到就回 409，别改成重试覆盖。
- **三件套共享 `tool/task/config.json`**：`task_list`/`task_del` 标 `config_owner=false, toggleable=false`（表情三件套、kvdb 四件套同口径），
  门槛整组 = **L4 心腹**——到点要跑一次模型、还允许它调工具，是花钱 + 有动作的事，不再是"约定一句话"；取消只能撤自己设的那条（L5 例外），取消周期项等于整条停下。
- **任务没有「通知对象」这一栏**：到点那一轮就在排下它的那个会话里说话，要单独知会谁就把名字写进 `instruction`（`notify` / `notify_name` 与 `task_add` 的 `who` 一起删了，`find_sender_openid` 反查也从任务里退出）。
  → 排任务不等于 @ 人：@ 走的是正文通道 `outbound._apply_mentions`（拿 `find_sender_openid` 现算，跟任务无关），为它单开一列等于同一件事两份真相，还得由任务替模型判断"这个人查不查得到"。
  这两列不是代码删的：`CREATE TABLE IF NOT EXISTS` 不删列，所以线上与本地各手工跑过一次 `ALTER TABLE tasks DROP COLUMN`（2026-11-09，线上先停服务、`wal_checkpoint` 归并再动手）。备份命名 `db/ggbot.db.bak-*`——这个模式就在 `deploy/rsync-filter.txt` 里，`rsync --delete` 清不掉它。一次性删列不写迁移脚本。
  仍然不变的一条：**代码不在正文前自动补 `@昵称`**——@ 不 @、@ 谁由模型按指令决定，人设【定时任务触发】那段就是这么教它的；代码补 @ 等于替模型把话说完。



## 简单存储（kvdb）

- **它是给任务用的记事本，不是第二套记忆**：`kv_set`/`kv_get`/`kv_list`/`kv_del`，键和值都是模型自己写的字符串，数据落在 `tool/kvdb/kv.db`（单文件 SQLite，跟着目录走）。
  → "每天 18 点汇报增量"要的是"昨天那个数"。`memory` 那一层是按人/类别检索的自然语言条目，还要走限速队列写入、取代判定与 LLM 合并；把 `price:2026-11-08` 这种日期序列塞进去既检不准也活不长。
    kvdb 只保证一件事：**按前缀列出来就是按时间排好的**（键按字典序排序，日期前缀天然对齐），并且一次都不请求 LLM。
- **命名空间是 `ctx["session_id"]`，模型选不了**：它只能读写自己所在会话的键，参数里没有 namespace。
  → 让模型传命名空间等于开一个跨会话读写面；命名空间由服务端按 `ctx.session_id` 定。**2026-12-22 退回按会话隔离**（撤销 v3.7 的 GLOBAL_NS 全局台账）：弱模型扛不住跨会话串扰，各会话读写自己的 ns，别群同名键互不可见；v3.7 旧的全局行留在 `ns="global"` 作遗留、不再读写（来源无法归属，不自动迁移）。`_ns(ctx)` 无会话标识直接拒绝。
- **上限全在 `tool/kvdb/config.json`**（总条数、键长、值长、`kv_list` 条数与列表里每条给多少字），超了拒绝写入并如实报错；门槛 **L2**——写一条备忘不花钱、不出站，跟发语音、写记忆同档。
  → `list_value_chars` 把列表里的值截短，是因为整段贴回上下文比省下的那几个 token 贵；单条取值不截。
- **`kv_del` 幂等**：删不存在的键也返回成功。`kv_set` 回 `old` 与 `created`，让模型知道自己刚才是在覆盖还是新写。

## 宿主机命令（core/bash）

- **全项目唯一一条能在服务器上执行命令的路，门槛锁死 L5 归属**：住在 `tool/core/bash.py`、配置 `tool/core/config.json`（`timeout_sec`/`max_output_chars`/`work_dir`，留空 = 项目根目录）。
  → 和 `admin_manage` 同口径：schema 照样全量下发（缓存前缀要所有会话一份列表），拒绝发生在执行期、按本轮触发者的等级——别人叫模型跑命令，模型能调、调用被拒，所以描述里直接写清"只有归属能用，别替他们试"。
- **输出回给模型前先脱敏**：从主配置和每个 `tool/*/config.json` 递归收集 `SECRET_KEYS` 的真实值（长度 < 6 的跳过，否则把正常输出打得面目全非），逐个替换成 `***`，再按 `max_output_chars` 截断。
  → 「密钥不外发」是配置层既有的约束，不能因为多了个 shell 就破掉。**它只覆盖得到本项目配置里的密钥**，`~/.ssh`、环境变量那些管不到——这正是这个工具只给 L5、不给 L4 的理由，别把它往心腹档放。
- **超时连整个进程组一起收掉**：POSIX 用 `os.killpg`（子进程 `start_new_session=True` 自成进程组），Windows 用 `taskkill /F /T`。
  → bash 跑管道会 fork 孙进程，只杀 bash 的话孙进程还攥着输出管道，`communicate()` 会一直等到它自己跑完（Windows 上实测等满整条命令的时长）。
- 找不到 `bash` 时如实报错（Windows 需要 Git Bash 在 PATH 里），不退回 `cmd`/PowerShell。
  → 描述、脱敏、截断都按 bash 的输出口径写；换一种 shell 等于再养一套边界。


## 联网搜索

- **搜索只有元宝一个后端**（SearchPro，`POST https://api.wsa.cloud.tencent.com/SearchPro`，标准库直连、Bearer `api_key`）：`provider` 抽象与 Bing RSS / SearXNG / Tavily 三个引擎整体删掉，`api_key` 没填就 = 工具不下发，跟语音克隆、生图同口径。
  → 面板从来没能改 `provider`（工具页只有启停与门槛，逐工具参数不在面板里），三档引擎的代价全落在代码与文档上：三套解析分支、三套测试 fixture、README 一段讲"要更稳就切 searxng/tavily"。这活只剩一个人用，留多引擎等于长期为自己没人走的分支付维护费。
  改动时注意：`Cnt` 只认 10/20/30/40/50 五档（按 `k` 向上取档、本地再截），`Query` 官方上限是 **1500 字节**不是字符，按字节截要用 `errors="ignore"` 丢掉半个汉字。
- **`published` 只能"有就给"**：实测元宝大多数结果的 `date` 是空的，非空时是 `2026-09-29 00:00:00` 这种形状，归一成 `YYYY-MM-DD`；旧 Bing 那条坑（`pubDate` 是抓取时间，把 2024 年的页面标成昨天）随引擎一起删了。认不出格式就不给这个字段——空值会被模型读成"今天"。`site` 同理是站点名（"腾讯网"）而不是域名。
- **真实返回比官方文档多包两层**：整体在 `Response` 里，`Pages` 每条又是一段 JSON 字符串（要逐条 `json.loads`）。照文档直接读 `data["Pages"]` 会一条都拿不到，而且是 HTTP 200、看不出出错——踩过一次：线上"搜不到结果"其实是解析没对上。
- **HTTP 200 不等于成功**：鉴权失败、参数不合法都是 `Response.Error{Code,Message}`（实测无效 key 就是这个形状），不是 HTTP 错误码，必须报错而不是当成"0 条结果"。错误码只用来决定该不该重试，所以逐个翻成人话（key 无效 / 未开通 / 欠费 / 太频繁 / 参数不合法）。
- **每天最多 50 次搜索，计数落盘**（`tool/web/search_usage.json`，`{"day","count"}`）：SearchPro 按次计费，而每次发版都重启一次进程——放内存等于每天多放行一轮次数。额度在请求发出前就扣，拦住的那次根本不碰服务，回复里直接写"今天到头了，别再搜"，不跟模型打哑谜。填 0 = 不限：不读也不写计数文件。跨天由写入自然归零，旧日期的那份直接当 0。写不进文件（目录被删等）退化成"当天少计几次"，宁可多放行也不因落盘失败拒掉搜索。
- **没收录的词会退回单字匹配**（搜「瑟克斯遗纪」出"瑟"的百科）。工具对这种结果加 `note` 提示模型换词或直说不确定，
  并且不再为它抓正文。查询词写 2–6 个关键词、专有名词配类型词，比整句好。
- 抓正文受 SSRF 约束：只允许公网 http(s)，拒回环/内网/保留地址与 `file://`，限跳转/体积/超时/字符数。
- **抓取是两条道，浏览器只当兜底**：先纯 HTTP（零依赖），两种页才起 headless Chromium 重渲——回 401/403/405/412/429/503 这类拦截码的（`BLOCK_STATUSES`），和 HTTP 200 但正文薄过 `THIN_CONTENT_CHARS`=120 字的 HTML 空壳；一次调用最多补 3 页、共用一个浏览器。
  → 值不值这一层的实测：掘金首页纯 HTTP 只拿回 2397 字节反爬 JS、正文剩一句 `Please wait...`（这就是"薄空壳"也要走浏览器的原因，光看状态码会漏掉一整类站点），浏览器渲染出真正文。反过来**渲染完仍是 405 就算失败**：第一版线上跑出来 `ok: True` + 正文是「很抱歉，由于您访问的URL有可能对网站造成安全威胁…」，把 WAF 的公告当页面内容交给模型比报错更糟。
  `playwright` 故意不进 `requirements.txt`：浏览器二进制要另外 `install chromium`，pip 装了却没浏览器一样用不了，而没装时代码已经降级成一句带装法的错误；因此三个启动脚本的依赖探测也不该带它，`tests/regression/test_deploy_scripts.py` 改成按 AST 认「`try/except ImportError` 护住的 import = 可选增强」，不再靠手写例外名单（名单会随新工具过期）。
  → 现在这台服务器上的是**手工装的**（`pip install playwright` + `install chromium` + `install-deps`，浏览器落在 `/root/.cache/ms-playwright`，约 680MB，`rsync --delete` 不碰它）——重建机器就得再手动跑一遍，兜底才在。1.6G 内存、可用约 1G、swap 只有 2MB（等于没有），一次浏览器渲染够用（机器人本体常驻约 135MB），所以 `BROWSER_MAX_PAGES=3` 是护着这台机器的上限，别放开。
- **兜底救不了按 IP 段拦的 WAF，别去绕**：服务器上用真 headless Chromium 请求 TapTap 仍然 405 + 阿里云拦截页（`很抱歉，由于您访问的URL有可能对网站造成安全威胁…`），同一请求在住宅网络是 200——封的是机房 IP 段，跟客户端长相无关，UA/头部/换端点此前都实测过无效。这类站点要不要抓是出口 IP 的问题，不做指纹伪装那类绕过；要抓得换出口。
- **两条道都失败时必须把这层不确定性说破**：`read=true` 那条结果的 `content_error` 会补「正文没抓到，这条只有搜索引擎的旧快照，别当成现在的数据」——元宝的 `snippet` 不带爬取时间。线上真被骗过一次：`瑟克斯遗纪` 的 TapTap 热度报成「9」（引擎 2026-10-16 爬的快照），当时真实值 134，模型那句「9 有点低」就是这么来的。

## 发送与平台

- **一律先试可回，回满才主动**：被动回复不占主动额度，所以每条消息都先找一个"还能用的锚点"——本轮批次里有可回的消息用它，批次里一条都没有就回看库里窗口内最近一条（`storage.latest_replyable_message`，按 `messages.ts` 字符串比较＝时间序），同一个锚点的 `msg_seq` 由 `reply_anchors.next_seq` 接着上次排，回满次数或过窗口才降级主动发送。
  → 之前按事件来源一刀切：只有 @事件/私聊事件被动回复，群全量消息一律主动，白白烧主动额度。官方文档写明 `GROUP_MESSAGE_CREATE` 的 `id` 可用于被动回复，
  实测被平台拒（40034027）的是**跟着一起传的 `event_id`**，所以这条路径现在 `passive_ok=1` 而 `event_id` 为空（`use_event_id=False`）。
  改动时注意：窗口与次数是 `ggbot/core/outbox.py` 的 `PASSIVE_WINDOWS`（群 300s/5 次、私聊 3600s/4 次，2026-10 文档口径），别和平台真实配额脱节；
  这本序号账现在**在库里**（理由见上面「出站两本账落库」），别退回进程内的 dict；也不要把它当"已回复"计数往外暴露。
- **@ 只在 markdown 消息生效**：wire 走 markdown，被平台拒就退回纯文本原文；库里始终存 `@昵称`。
- **发送目标反查**：`sessions.key` 里才是完整 openid，内部主键 `session_id` 不等于它。
- **行为逻辑大改：单一在线窗口 + 日程域下沉 core（2026-12-21）**：① 删除 legacy 双模式——`presence/state.py`（逐会话状态机）与 `inbound.py`（入站抖动聚合）整文件删，`decision.reply_now` 删，`manager` 不再有 mode 分支、恒为 `WindowOrchestrator`；配置白名单移除 `mode`/`start_online`/`online_duration_sec`/`offline_interval_sec`/`wake_on_c2c`/`renew_on_reply`/`renew_per_reply_sec`/`renew_max_sec`（42 键），模板 presence 块只留窗口键，面板「调度模式」下拉删。② 唯一行为模型：普通消息只入库挂 waiting，@/私聊/喊名/任务到点/每 `wake_interval_min`(60) 才开全局窗口；窗口初始 `online_window_min`(1) 分钟、每完成一场会话回复 +`online_extend_per_turn_min`(1) 分钟、封顶 `online_max_min`(60)，续期由 `window._extend` 在 SENT 后处理；窗口内每 `session_turn_gap`(5–10s) 挑一个会话、读 ≤`max_unread_per_turn`(30) 条；任务触发与消息批次共用 `_task_queue` 串行。③ 日程域从 `tool/schedule/_rule.py`/`_engine.py` 下沉到 `ggbot/core/schedule/rules.py`/`engine.py`（core 不依赖 tool），`tool/schedule/schedule.py` 只剩四个工具 schema；main/panel/datasets/cli 导入面同步改 core。④ `online_max_messages` 退为面板展示值，真正每轮上限是 `max_unread_per_turn`。回归 `test_renew`/`test_startup_online`/`test_presence_behavior`/`test_backlog_reply`/`test_late_at`/`test_context_limits`/`test_log_format`/`test_trigger_unify`/`test_v54_features` 全部改到窗口语义，全量 PASS=77 SKIP=1 FAIL=0。
- **记忆系统适配弱模型（2026-12-21）**：接入模型架构较弱，做两件事——① 恢复相关记忆自动注入（`context.memory_block`/`_memory_lines`/`memory_block_sync` + `prompts/context.py` 的 `MEMORY_BLOCK`，`ContextBuilder` 加 `memory` 门面，`manager` 装配传入）：每轮按本轮消息正文检索 top-3 拼进最后一条 user 的【相关记忆】段，独立限流线程池（2 并发、5s 超时、槽满跳过），检索只读不 touch；`memory.inject` 默认开。② `memory.reconcile`/`memory.merge` 默认改 false（`config_resolve.resolve_memory` 三键 reconcile/merge/inject，`_ensure_defaults` 只补缺键），写入只追加+去重、不算候选池不调模型，后台不登记相似合并；两者面板设置页新增「记忆」卡可热改（白名单 42→45）。人设输入格式补【相关记忆】标注、办事段改「相关记忆自动带进上下文，直接用」；提示词页「对话上下文」组补「相关记忆头」（三组九条→十条）。回归新增 `test_memory_inject`，改 `test_context_limits`/`test_presence_behavior`/`test_memory_queue`/`test_web_memories`/`test_config_generic` 与 e2e 提示词条数；全量 PASS=78 SKIP=1 FAIL=0。
- **上下文页读数增强 + 12.21 发版（2026-12-21）**：① `live_snapshot` 增 `token_parts`（人设/历史/本轮三段，分别对 `messages[:1]`/`[1:base_len]`/`[base_len:]` 估算，和恒等于 `tokens`）与 `memory_hits`（本轮注入相关记忆条数，数 `- ` 行）；`EMPTY_CONTEXT` 同步补键。前端统计行：消息 N（前缀 base_len · 本轮新增）、注入记忆 N 条（为 0 不显示）、估算 X/预算 Y（Z%），底部 `.ctx-token-parts` 独占一行展示三段分段；全部读后端回包，不写第二份口径。② 版本号升 `12.21`（只改 `ggbot.__version__`，README/docs 示例同步）。③ 界面收装饰：日程「此刻」行去渐变底/外发光/左侧标记 2.2s 无限脉冲（全局面板唯一持续动画），改一档暖色实底+实边+实心左标记，与逾期/今天同套平面语言；吸顶分组头由渐变淡出改实底 `var(--bg)`。`test_web_page` 钉快照键集与分段和、`test_memory_inject` 钉 memory_hits；全量 PASS=78 SKIP=1 FAIL=0，E2E ALL PASS。
- **弱模型适配第二圈：接住模型实际会给的形状（2026-12-21）**：线上日志取证（近月 WARNING 统计）发现两类高频失败，都是弱模型把上下文里的形状照抄进工具/正文——① `send_to` 名字解析失败数百次（`鹿LwL.#A928`/`A928`/`c2c:…`/`group:c2c:…`）：`find_sender_openid` 现把「昵称#短id」拆成 name+tag（同名多人靠 tag 精确定位）、纯短 id 按 openid 前缀走 `_find_by_tag` 反查（命中多个不猜），`send_to` 另接 `c2c:`/`group:` 会话前缀（双层前缀以内层为准）；参数说明与报错都改成「可直接抄昵称#短id」。② 沉默调用字样泄漏成群消息（`发送: [调用 silence 工具：没话接]`）：模型在括号里补一句理由就躲过了原形状，`_SILENCE_CALL_BRACKETED` 增 `_SILENCE_REASON` 尾缀（ colon 后 ≤60 字、不吃闭括号），整条按 silence 收轮、夹在真话里连理由一起剥。`base_len` 那批报错是 12-19 重构前的旧现场，现行签名已一致、无需再改。回归 `test_sender_quote`/`test_cross_session`/`test_agent_fallback` 补弱模型形状用例。
- **主动闸门三键纳管**（2026-11-28）：`proactive_enabled / proactive_per_minute / proactive_per_day` 一直在 `outbox.py` 被读（带默认 True/6/1000），但模板与白名单曾缺项、面板改不了，只能手改 config.json。
  现已补进 `config.example.json` + `ALLOWED_SETTINGS` + 面板「在线作息」卡，`_migrate` 给存量配置自动补齐；白名单 36→39。模板是唯一真相，功能键不该脱管。
- **在场感行为批的取舍（2026-11-28，同日回退三项）**：先做了四项行为优化，用户复核后只留两项，其余回退——
  **保留**：① 喊名唤醒 `wake_on_name`（默认开）+ `self_names`（默认「童心然」，`[,，、;\s]+` split，空=关）：离线正文子串命中名字走与@同一条唤醒路径（reason `wake-on-name`、日志「喊名上线」）；② 当时的记忆注入带归属与时效（`context._memory_lines`）——2026-11-30 曾整条删除，2026-12-21 又恢复（弱模型不主动查），见本节的「固定记忆注入：删除后又恢复」条。
  **回退**：① 活动续期（`state.on_message` / `activity_extends_online`）——群友说话抬在线倒计时被认为没必要，续期仍只挂「自己发出去」；② 积压多话头（`go_online_with_backlog` 挑@/喊名+最后一条、`read_backlog(exclude_ids)`）——回到只回最后一条、其余只读；③ 空闲主动开口（`decision.run_initiative` / `inbound._maybe_initiative` / `INITIATIVE_BLOCK` / `context.initiative_digest` / `assemble(initiative=)`）——整条删除，她不开无触发者的回合。
  → 取舍理由：行为改动要能看出区别才留；活动续期与主动开口在真实群里体感不明显、还增加失控面，积压多话头会把离线旧问句翻出来重答。记忆元信息当时是纯增益（模型终于知道条目是谁的/过没过期），故保留并整合进唯一注入路径；后来发现"每轮固定注入"本身就是记混与噪声的源头，2026-11-30 连注入一起删掉。
  配置白名单 39→41（只加 `self_names` / `wake_on_name`），`_migrate` 回填、模板与面板「在线作息」卡同步。回归 `test_presence_behavior.py` 钉住「回退后不续期/只回最后一条/无主动入口」与保留的两项。
- **聚合窗口是固定窗口，不是真·debounce**（历史口径，legacy `inbound._schedule_flush` 已随 legacy 移除）：旧版窗口自批次**首条**起算 5–10s，窗口内新消息并入同批、不重新计时。
  现行窗口模型里「会话之间 5–10 秒轮转」由 `window` 的 `session_turn_gap_*` 承担，不再是入站抖动聚合。
- **在线状态机的时长是定值**（历史口径，legacy 逐会话作息已于 2026-12-21 整体移除）：旧版上线时长/离线间隔/续期是配置定值、续期挂「真发出去一条」、只向模型发请求只保命。
  现行唯一模型是全局在线窗口：开窗 `online_window_min` 分钟、每完成一场会话回复 +`online_extend_per_turn_min` 分钟、封顶 `online_max_min`，续期由 `window._extend` 在 `SENT` 后处理。
  → 2026-11-27 曾砍掉三处 ±抖动与首次上线随机错开（`util/human.py` 删）；2026-12-21 进一步删除 `state.py` / `inbound.py` / `reply_now` 与 `mode` / `start_online` / `online_duration_sec` / `offline_interval_sec` / `renew_*` / `wake_on_c2c` 配置键，只留窗口模型。
    → 改动时注意：`test_renew.py` 已重写为测 `window._extend`（每场 +60s、封顶 `started+online_max_min`、只抬不压）与 outbox `note_sent`/`note_request` 钩子，不再断言旧的固定 30s/保命 60s。
- **入站去重两级：内存 `_seen` + 查库兜底**（`_route` 里 `_seen` 未命中再 `storage.message_exists(msg_id)`）。
  → 内存那层拦得住@事件与群全量事件的重复推送，但扛不过重启——每次发版都会重启一次进程，`_seen` 清空，
  平台在重启窗口重推同一条就会回第二遍。查库这层补的正是这个缝；`messages.msg_id` 单独建索引，
  这段索引随 SCHEMA 每次启动 `executescript` 自动补。命中重复只打 DEBUG，不刷「收到」行。
  → **但 @ 事件晚到不是重复推送，是一条消息的第二种身份**：全量事件先到时认不出是@本机器人，那行按 `is_at=0` 入库；
  旧口径首写者赢，随后的 `GROUP_AT_MESSAGE_CREATE` 被当重复直接丢掉，那条@于是永远躺在积压里——离线时 @ 唤不醒，
  群里表现为「@了没反应」。现在晚到的 @ 只把标记补回那一行（`storage.mark_message_at`：`is_at/passive_ok` 置 1，
  `event_id` 为空才填、已有的不覆盖，`WHERE role='user'` 绝不动助手行），再拿这条去唤醒并回一轮；
  库里仍只有一行，会话已在线时它本来就在抖动窗口里，`already_stored` 直接放过、不回第二遍。
  改动时注意：**别把晚到的 @ 当新消息再 `add_message`**，那会让同一句话在历史里出现两遍、还多消耗一次回复；
  措辞是 DEBUG 的 `@ 事件晚到，补 @ 标记 id=…`，测试在 `tests/regression/test_late_at.py`。
- **`bot_openid` 只从 `GROUP_AT_MESSAGE_CREATE` 学**（`_learn_bot_openid`，还要 `robot` 开头才算），全量消息只做精确比对。
  → 以前 `bot_openid` 为空时把第一条 `<@>` 的 id 当成自己：一条 @ 别人的群消息带的也是 openid，猜错一次就把别人的 id 写进 config，
  之后真的 @ 本机器人反而永远比对不上，比没学还糟。没订阅 @ 事件又没手工填时，只是认不出 @，普通消息照收。
- 平台配额/规则会变，写这类注释前先查当期官方文档，别照旧笔记下结论。

## 存储与进程资源

- **SQLite 一次操作一个连接，用完必须 close**（`ggbot/core/storage.py` 的 `_conn()` 是 contextmanager，`finally` 里关）。
  → 云服务器崩过一次：旧写法把每个连接塞进 `_open_conns` 长期持有、从不关闭，一个连接吃掉 `ggbot.db` + `-wal` 两个 fd，
  跑到 505 个连接就顶满 systemd 默认的 soft nofile(1024)，面板 `accept()` 报 Errno 24，asyncio 失败即重试把 2 核 CPU 吃满；
  重启只是清空一轮 fd，几分钟后复发。
  改动时注意：`with conn:` 只管提交/回滚、**不关连接**，别把它当关闭用；也不要为"省一次 open"把连接缓存回一个长驻列表——
  真要复用就按线程缓存并给出明确的生命周期。这条由 `tests/regression/test_storage_fd.py` 锁住（450 轮读写后零长驻连接、fd/句柄不涨）。
- **`Storage.close()` 不释放连接**（连接已随操作关闭），只做 `PRAGMA wal_checkpoint(TRUNCATE)` 把 WAL 归并回主库，
  让退出与测试清理后的库目录干净。
- **storage 按域拆 mixin，调用面不变**（2026-11-28）：`storage.py` 只留连接管理（`__init__/_conn/close`）、
  跨域 `reset_chat_data/reset_all_data/stats` 与组合类 `Storage`；六个域 mixin 在 `storage_dao/`
  （sessions/messages/sends/actors/tasks/memories），共享 `SCHEMA`/状态常量/纯函数 helpers 在叶子模块 `storage_meta.py`。
  → 为什么这么切：`test_storage_fd` 会 monkeypatch `ggbot.core.storage` 模块的 `sqlite3` 全局来数句柄，
  所以 `import sqlite3` 与 `_conn` 必须留在 `storage.py` 这一处；mixin 只通过 `self._conn()/self._lock` 复用连接，
  自己不 import sqlite3。常量与 helpers 放叶子模块是为了让 mixin 与入口都能 import 而不循环。
  改动时注意：新增表方法放进对应域 mixin；跨多表的清理/统计放 `_StorageBase`；
  对外仍从 `ggbot.core.storage` 取 `Storage/subject_key/REPLY_*/READ_*`（入口再导出），别改调用方 import。
- **`memories` 身份/来源列（2026-11-30）**：`subject_id`（稳定 openid）、`source_session`、`source_msg_id`、`scope`（历史列，检索已不再按它过滤）
  与 `subject` 并列；`subject` 只做展示，唯一性靠 `subject_id`。旧线上库启动前必须手动跑一次
  `0002_memory_identity` 统一迁移版本（SQLite backup → ALTER TABLE → 索引 → 反查 id），**不接启动路径**；
  新库由 `SCHEMA` 直接建全。`CREATE TABLE IF NOT EXISTS` 不会给旧表补列，所以迁移脚本和索引必须同批上。
- **tool/web 按域拆模块，桩点跟着搬家**（2026-11-28）：`web.py` 只留 `WebSearch/WebFetch/get_tools/_with_content`，
  实现拆到 `_ssrf`（公网校验/TLS/USER_AGENT/BLOCK_STATUSES）、`_html`（HTML→纯文本）、`_fetch`（纯 HTTP 通道）、
  `_browser`（Chromium 兜底）、`_search`（元宝 SearchPro）、`_quota`（每日配额）；下划线开头不被工具发现扫到。
  → 为什么跨模块调用写成「模块.属性」：回归用 `mock.patch.object` 打桩，被桩函数（`_post_json/_fetch/_http_get/_render_pages/_assert_public_url`）
  若以 `from x import f` 的绑定被别模块调用，桩就落不到；所以 `_fetch._fetch_pages` 调 `_browser._render_pages`、
  `_browser._guard_route` 调 `_ssrf._assert_public_url` 都走模块属性。测试桩目标已改到各自域模块。
  改动时注意：`web.py` 再导出 `_search/_fetch` 等**函数名**会遮蔽同名模块绑定，入口内部引用模块要用别名
  （`_search_mod/_fetch_mod`）；新增被桩函数时同步改测试桩目标，别只改实现。
- **v3 起表结构只有 `SCHEMA` 一份，开库不迁移旧库**：`Storage.__init__` 就一行 `executescript(SCHEMA)`——建缺失的表/列/索引，
  仅此而已。以前那段「PRAGMA table_info 找缺列 → ALTER 补 → 把 `status` 折成两列重建表 → `UPDATE` 换 `fact`/`episode` 词」整体删掉。
  → 为什么删：这次升 v3 明确「不兼容线上数据」，服务器那份 v2 库本来就要清空重来；留着迁移分支等于为一份注定要删的数据
    维护两套口径，每次改表还得回答「老库这列叫什么」。迁移逻辑只在换版那一次有机会生效，之后再没人走它。
  改动时注意：改表就改 `SCHEMA`（`CREATE INDEX IF NOT EXISTS` 这类幂等语句可以随便加），别在开库路径上补 `ALTER`；
  旧数据要保就写一次性脚本手动搬，不要长驻在启动路径里。`main.py --reset-db` 才是"换版重来"的正路（先备份再清空）。
- **`LimitNOFILE=65535` 是兜底，不是修复**：unit 归仓库管，`deploy_server.sh` 每次部署把**按本机项目目录渲染后的** unit
  与 `/etc/systemd/system/ggbot.service` 比对，不一致才覆盖 + `daemon-reload`，所以改完 unit push 即生效，不必重跑 `install_service.sh`。

## 安全与部署边界

- `db/config.json` 与 `tool/**/config.json` 有密钥（AppSecret、LLM/Embedding/MiMo/SMTP/搜索 key、`web.token`），
  `.gitignore` 已忽略；日志、面板、提示词都不出现明文密钥（`page/settings` 与 `page/tools` 里的配置都过 `mask_secrets`）。
- 发送本地媒体只允许 `temp/` 与 `tool/emoji/` 里的图片（按扩展名过滤，见「生成媒体」的 `refs` 那条）；邮件收件人白名单、附件只走 temp 运行时文件。
- 面板：Cookie 登录（HttpOnly+SameSite）、每 IP 限流、CSP 无内联脚本、`trust_proxy` 默认关（防伪造 XFF 绕过限流）。
  `web.host=0.0.0.0` 时面板对整个公网可见，上云要么配 `web.token`，要么只绑 127.0.0.1 走反代。
- **部署走 GitHub Actions：push master → rsync → 远端 `deploy/deploy_server.sh` 重启 + 健康检查**（细节见 README「部署到云服务器」）。
  同步排除 `config.json`/`*.db`/`temp/`/`tests/`/素材目录，服务器上的密钥和对话库不会被覆盖。
  `tests/` 是回归套件搬到 `temp/` 之外后补的一条（2026-11-19）：开发用的测试脚本不该跟着每次部署上生产，清单测试里加了 `is_sent` 断言盯着。
  → 同一条排除规则有个反直觉的后果：**旧工具目录只要还剩一个 `config.json` 就删不掉**，
  `rsync --delete` 不会碰被排除的文件，代码早就没有的目录壳会一年年留在服务器上（本次就查到 `tool/chat`/`tool/knowledge`/`tool/send_text`）。
  改名/换分类目录后要顺手 SSH 核对 `ls tool/` 与代码是否一致，多出来的目录先确认配置与新路径逐键相同、再移进 `temp/_cleanup_<日期>/` 隔离（别直接 `rm`，temp 有 TTL 会自己清）。
  服务器进程统一交给 systemd（`deploy/install_service.sh`），装完要删掉 crontab 的 `@reboot start.sh` 行，否则抢单实例锁。
- **换大版本要"从零起"时，清数据这一步永远是手工的**：排除清单保住的正是库、配置与素材，所以 push 不会替你清空。
  → v3 的数据模型（`messages.read_state/reply_state`、`reply_anchors`、`sends`）只由 `SCHEMA` 新建，代码里没有任何 v2 迁移，
  旧库顶上新代码只会缺列报错，所以线上 v2 的库必须删掉重起。
  顺序：`systemctl stop` 再动库（SQLite 边写边打包得到一份坏快照）→ 整目录 tar 到**项目目录之外**（`--delete` 与 temp 的 TTL 都碰不到它，
  `chmod 600`：里面有密钥）→ 删 `db/*.db*`、`db/config.json`、`temp/`、表情素材与被删工具集的 `config.json`（素材现在和代码同住
  `tool/emoji/`，只删里面的图片与 `index.json`/`vectors.json`/`usage.json`，整目录删掉等于把工具代码一起删了；索引下次扫描会自己重建）→
  只把初始化配置推回去（`db/config.json` + 各 `tool/*/config.json`；表情素材、记忆、日志这些运行产物不推）→
  `systemctl enable` 恢复开机自启 → push 走 CI。核对起版看 `GGBot v<版本号> 启动`（版本号只认 `ggbot/__init__.py` 的
  `__version__`，别拿文档里的数字当预期）、`工具就绪` 的分类计数、空表的新库，
  再把面板「工具」页扫一遍：**有"未启用"就等于素材漏推**——工具的启用判定看的不只是 `config.json`，
  `send_voice` 还要求 `tool/media/audio/voice_ref.wav` 真的在磁盘上（参考音色属于初始化素材，
  跟着 `config.json` 一起推，不是运行产物），这次从零部署就漏了它一次，补上文件立刻恢复，不用重启（启用判定每次请求现算）。
- **部署脚本按"一件事只有一份"重排过**：unit 渲染、面板探活口径、"哪个进程才是本项目的机器人"三件事以前在
  `install_service.sh` 与 `deploy_server.sh` 里各写一遍，改一处就漏一处，现在集中在 `deploy/service.sh`（被两边 source，不单独执行）。
  → `ggbot.service` 从此是**模板**：里面写死的 `/root/GGBot` 装机/部署时换成脚本自己 `cd` 出来的项目根。
    以前是拿仓库原文直接覆盖 `/etc` 那份，项目不在 `/root/GGBot` 的机器一次部署就把服务指到不存在的路径上，
    还要人手改 unit 两行、并和 `DEPLOY_SSH_PATH` 对齐——路径有两个口径。现在比对的是渲染结果，
    项目在 `/root/GGBot` 的机器上渲染结果与模板逐字节一致，所以现网部署行为没变（`cmp` 仍判"已是最新"）。
- **rsync 同步清单也只有**一份**：`deploy/rsync-filter.txt`，CI 从内联 heredoc 改成 `--filter="merge ..."` 引用它**（手工同步同一份）。
  → 清单是"保命"用的：CI 的 checkout 里没有这些文件（`.gitignore` 挡的），而 `--delete` 删的正是"目标有、源没有"的东西。
    补上 `*.db.bak-*`——`--reset-db` 生成的库备份就躺在 `db/` 下，之前每次部署都会被 `--delete` 清掉。
    这份保持纯规则（一行一条，`- 模式` 排除 / `+ 模式` 放行，不写注释），条目的理由写在 README 与 workflow 注释里；
    `.gitattributes` 单独给它定了 `eol=lf`——这份是给服务器上的 rsync 读的，不该跟着本机 `core.autocrlf` 变。
    **它原来叫 `rsync-exclude.txt`、用 `--exclude-from` 读**：那种读法不认 `!` 放行行（在 rsync 3.2.7 上一条都不生效），
    表情代码同步不上去，线上注册表少了 3 个工具——细节与教训见「表情库（emoji）」一节。规则顺序也有讲究：rsync 取首个匹配
    生效（与 `.gitignore` 的最后匹配相反），`+` 必须排在 `- tool/emoji/**` 前面。
- **部署成功的判定看配置，不看固定端口**：`web.enable=false` 是用户故意关面板，以前一律探端口，
  这种机器的每次部署都被判成失败（CI 红叉但服务其实好好的）。现在面板开着才 `curl` 首页，关着就只看服务进程活着。
  失败时的现场也跟着改：systemd 下控制台输出在 journal 里，`temp/logs/stdout.log` 是 nohup 时代留下的旧文件，
  再 tail 它等于给用户看一份过期的"现场"（只有退回 `start_linux.sh` 的分支才继续 tail 它）。
- **杀进程只杀本项目的**：以前 `pgrep -f 'main\.py'` 会把同机任何同名进程一起 kill（`install_service.sh` 真这么干过），
  现在按 `/proc/<pid>/cwd` 是不是本项目根来认，且先 `systemctl stop` 再兜底 kill。
- **依赖探测与 `requirements.txt` 由测试对齐**（`tests/regression/test_deploy_scripts.py`）：`aiohttp` 被 `ggbot/qq/bot.py` 直接 import
  却没写进 requirements，一直靠 `qq-botpy` 的传递依赖带着——botpy 哪天换 HTTP 客户端，服务器 pip 缓存一失效就起不来。
  现在它进 requirements，三个启动脚本的探测也一起补上；`pydantic` 是唯一例外（由 fastapi 带装，不进探测）。
  `start_linux.sh` 同时补上了版本库里的可执行位——README 一直写着 `./start_linux.sh`，但文件是 644，新克隆直接 Permission denied。

## 面板（web）

- **后端按「门面 / 安全 / 读数 / 内容 / 控制」拆块，`server.py` 只剩装配。** `server.py`（建 app、挂 router、安全头中间件、静态托管与签名媒体）+ `guards.py`（门面，再导出 `security.py` 的响应头/脱敏/同源/Cookie 签名与 `panel.py` 的 `Panel` 把手、限流、登录三条路由）+ `readers/` 包（`__init__.py` 的 `GET /api/page/<name>` 与 `PAGES`；`query` / `sessions` / `logs` / `datasets` 分域 loader）+ `resources/` 包（`shell` / `emojis` / `schedules` / `memories` 子路由摊平汇总）+ `settings.py`（设置热更新、人设、成员等级、工具开关与门槛）。整体分层与拆分约定见 `docs/architecture.md`，`tests/regression/test_architecture.py` 守卫依赖方向与 500 行上限。
  → 拆之前 `create_app` 一个函数 807 行、28 个内嵌路由，是全仓最长函数的七倍；不是「文件大不好读」，是每加一个接口都要在同一个函数里找位置，而 24 个接口各自手写一次 `_auth(request, x_token)`——漏写这一行的接口不会报错，只会安静地对全世界开放。
  改动时注意：① **新接口别再自己调鉴权**，`readers`/`resources`/`settings`/`qq_onboard` 四张 router 由 `guards.protected_router()` 带了依赖，登录那三条挂在 `guards.open_router` 上；副作用是没登录的畸形请求现在先 401、不再先 422（依赖比 body 校验先跑）。② 限流阈值必须在**调用时**读 `guards` 的模块级常量（`API_RATE_LIMIT` / `LOGIN_MAX_FAILS`），别改成默认参数或局部常量绑死，`tests/regression/test_web_rate.py` 靠 monkeypatch 这两个名字测限流。③ FastAPI 0.162 的 `include_router` 存的是 `_IncludedRouter` 壳，`app.routes` 拿不到真 `APIRoute`；凡是要扫「面板有哪些路由」的测试都得走 `tests/regression/test_web_page.py` 里的 `route_list()` 拆壳，不然只看得见首页和媒体两条。④ `create_app(cfg, storage, memory, presence)` 与 `start_web` 的签名没动，`main.py` 和十三份 web 测试因此不用跟着改。

- **日志筛选：等级是门槛，不是等值匹配；先筛后截断。** `tail_log` 按 `LEVEL_ORDER` 取「该级及以上」，
  无等级列的堆栈续行继承上一条的等级（`Traceback`/`  File ...` 得跟自己的 ERROR 待在一起），
  会话/关键词筛选扫全文、只在最后一步截到 N 行，且忽略大小写。
  → 用户报「筛选失效」的四个原因全在这一条里：以前是先读尾部 400 行再筛（老日志根本进不了视野）、
  等级按字面相等（选 INFO 就看不到 ERROR）、解析不出格式的行直接绕过筛选（堆栈被单列为 INFO 之外）、
  会话 id 大小写敏感。改动时注意：`page/logs` 的 `total` 是命中总数、`logs` 是截断后的显示行，
  面板副标题靠这两个数说「命中 N 条，显示最近 M 条」，别只回一个数组让用户自己猜被截了多少。
- **面板的视觉主角是「在线/离线」，不是蓝色渐变。** 品牌色就是在线信号色 `--live`（`base.css` 的 `:root`）；
  旧别名 `--accent/--accent-2/--green/--red` 和没人用的 `--panel/--panel-3/--gap` 已删干净——铺完令牌后没有任何一条规则引用它们，
  留着只会让人以为新规则还可以那么写。新增语义色一律进 `:root`（`--ink-*` 是墨色、`--teal` 是第七类分类色），不要硬编码十六进制。
  离线态有两个由 `dash.js` 挂/摘的类：`#app.offline` 和 `#dash-hero.online`（值班带左侧那根 2px 状态条从中性灰翻成在线绿）。
  → 这是机器人的核心特征：不在的时候它什么都不做，用文字提示"离线"不如让面板一眼看着不在岗。
  改动时注意：**信号色只说在线这件事，别把 `--live` 在离线时整体改映射**——同一个令牌还兼着「成功/已送达」的徽章色，
  离线时把成功色一起拉灰就等于撒谎；新增组件想跟着状态变色，用 `.hero.online` 这一层的定向规则，不要动全局令牌。
- **面板改平面低饱和（2026-11-29，用户要「大幅优化简洁」，方向选的是信息精简 + 视觉统一、换平面风；2026-12-19 视图模式重构后为侧栏 11 页，上下文为独立侧栏页）。**
  视觉：表面全部实底（`--body-grad/--card-grad/--side-grad/--topbar-grad/--hero-mid/--hero-end/--float-grad/--btn-sheen*/--edge-top*/--grid-dot/--field-inset/--shadow-up/--live-deep`
  这批装饰令牌**整批删掉**，不是改值），层次只靠 1px 描边 + 一档底色差；圆角收到 10/8/6；投影只留给弹窗、toast、移动抽屉；
  呼吸灯与脉冲（`breathe`/`pulse`）删除，动画只剩 fade/rise/toast-in/toast-bar；信号通道整体去饱和一档，中性灰底替代原来的蓝黑底。
  信息：侧栏底部两个大读数删掉（在线胶囊 + 仪表盘已经有了，第三遍是噪声）；指标格去掉「当前活跃/离线消息」这类复述标签的小注；
  「本次启动」删活跃会话、输入/输出合成一格（明细进 title）；会话详情删「最近发言」chip（列表里就有时间）；
  单卡页（记忆/表情包/日志/任务）卡头不再重复页名，读数行升成 `h2.head-read`；各页 card-sub 与 PAGE_META 的长句压短。
  指标带从 grid 改 **flex**：`auto-fit` 在中等宽度会留空轨道，末行只剩一两个读数时旁边一块空洞，flex 让末行拉伸填满。
  → 对比度契约没放松：`test_web_theme` 仍全绿（浅色 `--live` 5.31:1、白字压主按钮 5.95:1、淡底/暗格小字两主题最差 4.72:1）。
  改样式后怎么看：需要本地预览可自建临时脚本起一个只有 Web 层 + 桩 Presence 的服务（假数据、不连 QQ），比起真起机器人安全；临时预览脚本不入库（已清理）。**不要用虚拟桌面/浏览器自动化去操作用户的界面**，用户明确拒绝。
- **面板去掉小字、精简文案（2026-12-19，用户要求「全面优化 Web，去掉小字，简化整理面板信息」）。** 侧栏/记忆入口与视图模式的后续调整见下方「按页选择视图模式」条。
  字号阶梯不再设小字档：`--fs-1..9` 改成 14/14/15/15/17/20/24/30/42px（最小 14、正文 15），`base.css` 删掉通用 `.small` 工具类；
  原先 12–13px 的 `.card-sub` / `.sid-line` / `.env-note` / `.emoji-usage` / `.schedule-gap` / `.chat-meta` / `.ctx-role` / `.tool-meta` / `.ws-item-sub.mono` 全部抬到 14–15px。
  信息层级只留「标题 + 一行摘要 + 状态读数」：顶栏删 `#page-sub` 与响应式隐藏规则，登录页删产品标语，侧栏删 `.side-sub`，仪表盘概览删索引副标题与「重启归零 / 使用口径 / 本进程」标注，
  运行环境删「此刻」的重复 note（主值 title 保留），各设置卡删解释性 `card-sub`，设置分组左栏只留标题，QQ 绑定合并成一条风险提示；
  人设页删两段说明与长缓存提示，页脚只留字数 / 行数 / 未保存 / 保存后生效；记忆详情删裸 ID 并把到期放进 stat chip；表情详情删长说明、文件名挪进 meta；
  用户页 `#perm-sub` 只留「未登记成员默认 …」；工具详情分类改成 stat chip、默认门槛说明进 select title；日志删「只读最近 2MB」；
  日程页删重复到期段、长空态与长清理说明；上下文列表压成标题行（含时间）+ 一行摘要，详情保留系统提示词 → 工具 → 日程与状态 → Messages 四段。
  `PAGE_META` 收成键 → 标题的单字符串映射，`nav.js` 只写 `#page-title`；`test_web_theme` 新增字号断言（最小 ≥14px、无 `.small` 缩小工具类）。
  → 面板是浏览监控与配置运维界面，不是说明书；能用控件名/title 表达的就别在页面上堆静态小字。
- **主题不是两套样式表，是同一批令牌读两次。** 颜色的字面量只准出现在 `base.css`：`:root` 定暗色，`:root[data-theme="light"]`
  是**唯一**一处反转（表面压白、墨色压暗、七条信号通道变深），另外五张样式表只写 `var(--x)`。
  → 只要浅色的覆盖漏一个令牌，页面就「半深半浅」——有些元素跟着翻转走、有些还吃暗色字面量，而这种错在暗色下永远看不出来。
  改动时注意三条：① **通道只当底用**（点、填充、淡底都从 `rgba(var(--*-ch), a)` 算），压在同色 .07~.1 淡底上的**小字必须走 `--ink-*`**——
  `#2ee6a8` 这类荧光值落在白底上只有 1.6:1，当正文色读不出来，所以浅色的语义墨色整体比通道深一档，暗色同理；元数据档（`--faint`/`--muted`）
  要经得起它实际压到的每一层表面（页面底 / 卡片 / 面板 / 日志暗格），暗色 `--faint` 因此从 `#617689` 抬到 `#7b90a3`；
  ② 浅色的信号通道**必须比暗色更暗**，不然白字压在主按钮实底上不过线；③ 下拉箭头和搜索图标是 data-URI，`--faint` 一改就得同步那两处里的十六进制，
  否则淡底跟着主题走了、图标还是上一版的灰。`tests/regression/test_web_theme.py` 离线钉死这五条（含 4.5:1 的实际反解），改令牌跑一遍就知道漏没漏。
- **`theme.js` 只能排在样式表之后、`</head>` 之前。** CSP 是 `script-src 'self'`，内联脚本进不来；外链脚本会被未加载完的样式表挡住，
  所以这个位置既能读到令牌、又抢在 body 画出来之前。
  → 放进 body 就是每次刷新先黑一下（暗色是 `:root` 默认值，浅色要等脚本挂 `data-theme`）。三档状态：没表过态=跟随系统，手动按过=以选的为准，
  只有按过才写 `ggbot.theme`；`theme-color` 那个 meta 从 `--bg` 现读，不在 HTML 里抄第二份十六进制。
- **项目图标只有一份：`ggbot/web/static/img/ggbot.png`（256px 透明底）**，favicon、登录页品牌标、侧栏品牌标、README 顶部全指它，不另出 16/32/128 的成套尺寸。
  → 原图是白底照片（红色毛绒壳 + 薄荷绿屏幕），以前品牌标是一颗 `--live` 绿底方块加一个字母 G：红压绿就是圣诞配色，所以把白底抠掉、只留主体，
    深色和浅色两套面板上都不带一块方底，也不用给两种主题各准备一张。2026-11-11 之前没有 favicon，浏览器每次开面板都白打一条 `/favicon.ico` 404。
  → 抠法在 `temp/make_icon.py`（换图标时跑一次，原图不进仓库）：洪水填充只抠**与画布连通**的近白区，眼睛那两块白被包在主体里不会误伤；
    容差取 60 而不是 28，因为机身下方那层粉影离纯白只差四十多，容差小了会留一条脏边；alpha 再往里收 2px，
    原图轮廓那圈发亮的过渡像素一起剪掉，不然深色底上等于给图标描了道白边。缩放走预乘（RGB 先乘 alpha 再缩、缩完除回来），
    直接 `resize` RGBA 会让透明区里的白底混进轮廓。
  改动时注意：① `<img>` 是替换元素，`::before/::after` 在它身上不生成——呼吸圈那层 `::after` 必须挂在外层 `.brand-mark`，别把 span 直接换成 img；
  ② `tests/regression/test_web_schedule.py` 的 asset_refs 会验 index.html 里每个 `/static/` 引用都真实存在，加素材得连引用一起加，反过来引用留着、文件删了会红；
  ③ CSP 是 `img-src 'self' data:`，同域图片不用改头，换成外链图床会被挡。
- **侧栏的四组是按「我此刻来面板干什么」划分，不是后端的模块边界**：现场（仪表盘 / 日志）、对话（会话 / 日程 / 上下文）、知识（记忆 / 表情 / 提示词）、配置（设置 / 用户 / 工具）。侧栏底部只显示版本号；全局在线状态放在左上角 GGBot 右侧（收起态压成信号点），顶栏右侧仅在待处理 > 0 时显示计数，当前模型只在仪表盘出现；会话列表与会话详情不再挂逐会话在线标签。
  → 以前十项平铺，「日程」和「提醒」的词在面板里指同一件事，工具页和权限页隔着一屏却改的是同一批 Tool；重排只动分组与命名，页面和接口没动。v3.4 那一页跟着任务口径改叫「任务」（页键 `task`）；后来工具与权限合成一页（页键 `tools`），侧栏收敛到九项；2026-12-19 几经往返后定为上下文只放侧栏「对话」组，侧栏十一项：对话组是 会话 / 日程 / 上下文；记忆页只保留长期记忆平铺台账，不再有上下文子视图。
  改动时注意：组名同时是 `.nav-label` 的可见文字和 `nav-group` 的 `aria-label`，两处必须一致（`tests/regression/test_web_nav.py` 钉着）；
  收起态（`.rail`）藏的是文字的**形状**（`visibility: hidden` + 宽度收 0），不是文字本身——`display:none` 会把按钮的可访问名一起删掉，读屏就只剩一串没有名字的按钮。
- **按页选择视图模式，实时上下文只放独立侧栏页（2026-12-19 最终口径）**：用户要求「不是每个 Web 界面都适合三栏式，按页面内容选合适视图，尽可能一眼看全」，后又明确「上下文放在侧栏，记忆里面不要放」。定为：侧栏十一项，「对话」组为 会话 / 日程 / 上下文；实时上下文只在 `#page-context`，读取 `/api/page/context`；记忆页只保留长期记忆平铺台账，删除 `.subview-tabs`、`#memory-pane`、`#context-pane` 及 `memoryTab` 等前端状态与事件接线，页面中只有一份 `[data-context-live]`。
  → 实时上下文是**一份**单页读数而非 `.master-detail`：`ContextBuilder.live_snapshot(tools, sid=None)` 按选定会话（面板顶部会话选择器，空 = 自动队首/最近活跃）此刻的历史窗口与待处理消息现算，返回 `system_prompt / tools / messages / history_limit / history_count / pending_count / waiting_total / tokens`；前端按「系统提示词 → 工具 → Messages」平铺展示，每 5 秒刷新；不保存请求快照，不再有 `.ctx-pick` 请求列表、`rid` 选择器或 `record_request` / `requests_snapshot` 内存环（顶部 `.ctx-picker` 是会话选择器，选「看哪个会话」，不是请求快照）；`#context` 是真实侧栏页，深链直接进 `#page-context`。
  → 视图按页分工：仪表盘 `.dash-overview` 单页总览；记忆单页台账（行内编辑 / 删除，去详情栏）；表情包整页素材墙 + 弹窗；提示词页人设编辑器 + 「查看默认」弹窗 + 只读内置提示词库；设置八组卡片单页铺开（普通卡两列、大卡跨行）；用户单页成员清单（行内等级下拉）；工具多列卡片流（启停 / 门槛都在卡上）；日志全宽控制台 + 弹窗看全文。只有**会话、日程**保留 `.master-detail[data-ws=...]` 列表 + 详情分栏（手机端继续三级钻取；单页页面自然滚动）。
  → 旧的 `dash-index/detail`、`memory-detail`、`emoji-detail`、`persona-index/detail`、`settings-index/detail`、`actor-detail`、`tool-detail`、`log-detail` 与 `WS_SELECT`/`wsSelect` 全部删除；不再用的前端状态字段（`memSel/emojiSel/toolSel/actorSel/logSelKey` 等）一并清掉。`test_web_dom_contract` 固化每页视图模式契约：单页页面（含侧栏上下文页与记忆页）不得出现 `.master-detail`，分栏页必须带 `data-ws`。
  → 2026-12-19 细节巡检：手机顶栏 `#m-back` 在列表/单页层是三横线（打开整屏导航，侧栏品牌旁 `×` 关闭回到原页），详情层切 `‹` 返回；详情头不再重复放「返回列表」。顶栏待处理胶囊只在 >0 时出现（手机端 >0 也显示）；手机记忆筛选框与按钮、工具分类下拉与刷新同排；会话列表 0 待处理不再印出来，筛选无结果显示「没有匹配的会话」；用户页去掉「已设置」徽标，未发言写「还没有发言」；日志/工具空态统一为「暂无日志 / 暂无工具」；日程空态判断带上状态筛选；设置表单回填 undefined 时清空旧值。
- **面板的读只剩两条路：`GET /api/shell` 每秒一次，`GET /api/page/<name>` 按页拉。** 后端 `PAGES` 表决定这一页要读哪几份数据，
  一页一次往返画完整页；`/api/status|stats|sessions|messages|logs|memories|memories/search|reminders|tools|config|emojis|actors|system-prompt`
  这十三条按资源开的 GET 全删了（`reminders` 那条 v3.4 变成任务后同样没有 GET，这一页的数据跟着 `/api/page/task` 回来），只剩 `/api/shell`、`/api/page/<name>`、`/api/auth` 和会话详情那一条 `GET /api/sessions/{sid}/messages`。
  → 以前不管停在哪一页，每秒都要打三个请求，而一页的数据分四五次回来，中间态就是「表格画了、徽标还是上一轮的」。在线态也因此被算了两遍
  （`/api/status` 与 `/api/stats` 各跑一次 `presence.status()`），两份读数还可能对不上——现在 `/api/shell` 一次算完。
  改动时注意：① **页面上的筛选控件就是这一页请求的 query**（`PAGE_PARAMS`），轮询、切页、刷新按钮读同一份口径，别再在某个 js 里单开一次 fetch；
  ② 只有会自己变的页面挂定时器（`PAGE_LIVE`：日程 5s、上下文 5s、日志 1s，日志带筛选时降到 5s），其余进出才拉；③ 编辑器页不吃自动重载靠 `PAGE_HOLD`，
  带 params 的调用（刷新按钮、写完回读、人设页的「重载」）是明确要拉的，绕过这条限制；④ 写操作照旧按资源走，改完调 `reloadPage()`，
  不要在模块里自己拼「该刷哪几块」；⑤ **新增一页要同时动六处**（`index.html` 的 section、`index.html` 里挂进某一组的 nav 按钮、
  `util.js` 的 `PAGE_META`、`readers/datasets.py` 的 `_ds_*` 装载函数、`readers/__init__.py` 的 `PAGES`、`refresh.js` 的 `PAGE_RENDER`），少一处就是点了没反应或画成空白页；要自动刷新再补 `PAGE_LIVE`，页面上有筛选控件再补 `PAGE_PARAMS`。
- **面板不留第二份手写数：这些契约量只在 Python 一处，页面从回包里渲染。** 类别有哪几种、叫什么（`KIND_LABELS`）归 `ggbot/llm/memory_types.py`（`kind_of` 兜底，库里那一列仍叫 `type`；重要度/星级系统已移除，不再有 `importance_min/max`）；类别/归属不上屏；等级每档叫什么、上限到哪档、最高档叫什么归 `ggbot/core/auth.py`（`LEVEL_NAMES` / `LEVEL_MAX` / `LEVEL_LOCKED` / `LEVEL_LOCKED_NAME` / `DEFAULT_LEVEL`，`readers/query.py` 的 `level_contract()` 是唯一出口，挂在 `page/tools` 与 `page/permissions` 的 `levels` 上，两页必须逐字节相等——工具页可能先于权限页打开，所以谁都得自己带）；人设最长多少字与设置白名单归 `ggbot/core/config_schema.py`（`SYSTEM_PROMPT_MAX_CHARS` / `ALLOWED_SETTINGS`，`ggbot/core/config.py` 再导出并实现 `Config.apply_setting`）；`tool/admin/permissions.py` 的 `_default_level` 因为拿不到 `Permissions` 实例，自己读了同一条 `permissions.default_level`，但兜底数字只有 `DEFAULT_LEVEL` 一份；一页一次读多少行归 `ggbot/web/readers/logs.py`（`LOG_LINES_DEFAULT` 等，前端不再传 `lines`，记忆页不再传 `limit`）。
  → 前端原来抄了第二遍（`personaMax = 20000`、`L0..L5` 的名字、六个 `<option value="n">★</option>`、类别的中文叫法、`lines: "400"`）：后端改白名单或等级口径时面板不会报错，只会安静地显示一份过期的数——这类 bug 看不见；改成"从契约生成"之后退化成一屏空白，看得见才不会漏。`admin_manage` 的口语表与它发给模型的等级说明、`help` 的档位数与「6 为永久锁」那句、CLI 的 `--kind` choices、`memory_add` 的 schema enum、400 提示语也一起从同一份常量拼，不再各写一遍。
  改动时注意：① 加一类记忆或改档位只动那一处所有者，面板与 CLI 自然跟上；② `index.html` 的等级下拉必须是空的 `<select>`，选项由那一页的渲染函数生成（`levelOptions`）；③ 契约缺席时前端显示空而不是兜底值——`state.levelNames` 不留兜底名字，`levelLabel()` 拿不到名字就只画 `L几`；④ 新增手写的中文档位名会被 `tests/regression/test_single_source.py` 的静态扫描挡下（扫的是 `index.html` + `js/*.js` + `tool/admin/permissions.py`；注释里举例可以写，扫描先去注释）。
- **记忆页表头显示限速队列状态（不再有上限/临界提示，2026-12-19）**：`queue_stats()` 给 `pending / failed / last_at / interval_sec`；`memory.js` 在表头拼「共 N 条 · 整理队列 N 条 · 失败 N 条 · 上次处理 HH:MM:SS」。旧的 `limits` / `usage` / `mem-cap` / `memory-sweep` 已随上限与遗忘扫描一起删除（仪表盘 `env` 也不再下发 `memory_limit`）。
  → 同一份队列口径让用户知道新增/合并还没落库时在等什么；`memory.js` 只画后端给的数，别在前端按 `items.length` 自己估。
- **仪表盘的倒计时配一条「值班带」，不是 `<progress>`。** `.duty-track` 是这一轮的名义窗口，填充是走过的比例，
  `renderDuty()` 用 `/api/shell` 里 `status` 的 `online_duration_sec` / `offline_interval_sec` 当分母、`remaining_sec` 反推已走时长，
  续期推后的秒数只写进右侧标签（`duty-window`），不进轨道（±抖动标注已随时长抖动一起删）。
  → 续期把截止点往后推时面板拿不到窗口起点，轨道只能表达名义窗口；把续出来的时间画进轨道会显示"走过 120%"。
  改动时注意：轨道用 `<div>` + 内联 `width`/`left` 百分比，不用 `value/max`，所以 `prefers-reduced-motion` 下只需停动画不用换渲染路径；
  大数字读数超过 60s 就换 `分:秒`、超过 1h 换 `时:分`（`remainText()` 第二位给单位），别把三位数秒硬塞进等宽大字位。
- **日志行的类和徽章的类必须不同名。** 行是 `log-<级别>`，徽章是 `lv-<级别>`：以前都叫 `lv-*`，徽章那半透明底色
  按 `display:block` 铺满整行，看起来像随机给行涂了色。
  → 同类问题在别处以另一种形式出现过：靠"改样式"永远修不干净，因为选择器命中范围本身是错的。
  改动时注意：表情描述用 `.emoji-desc` 收行并把全文放进 `title`；工具说明在卡片流里完整展开，不再截行；
  用户页是单页成员清单 `.actor-row`（成员从会话自动汇总，不提供手工添加）；
  工具页是多列卡片流 `.tool-grid`（`column-count`，卡片 `break-inside: avoid`），门槛下拉在每张卡的 `.tool-foot` 里；断点只写在 `responsive.css`，列数随断点收缩。
- **面板只有两套尺子：九档字号 `--fs-1..9` 与七档间距 `--s-1..7`（都在 `base.css` 的 `:root`）。** 改之前 111 条字号声明里冒出 21 个值，
  10/10.5/11/11.5/12/12.5 六档挤在 2.5px 里——不是哪一处特别丑，是每一处都差半档，整页看着谁也没对齐。
  → 现行字号阶梯 14/14/15/15/17/20/24/30/42px：不设小字档，最小 14px、正文 15px；层级靠字重、颜色与间距区分，不靠 11–12px 小字。
  改动时注意：新字号从阶梯里挑一档，别再造 13.5px；块间距用 `--s-3/4/5`，卡片内缩进用 `--s-2/3`。两个刻意留在阶梯外的字面值：
  手机输入框的 `font-size: 16px`（低于它 iOS 一聚焦就放大页面）和控件高度 36/30/44（那是点击区，不是节奏）。
  阶梯升档会连带顶宽固定列，改的时候一起看：日志等级列跟着 `.lv` 字号加到 72px（不然 `WARNING` 被切），
  运行读数 `minmax` 从 88px 加到 104px（不然 `128,456` 在数字中间折行）。
- **仪表盘只有值班带在说「在线」，指标带退成次级读数。** 五格指标以前按 `nth-child` 轮流刷 info/amber/violet/live/rose，
  可「会话总数」既不是在线、「今日消息」也不是失败——信号色在这里说的全是假话，还把次级数据抬得和值班带一样响。
  → 现在 `.metrics` 是 `gap: 1px` 的分栏读数带，分隔线靠容器底色透出，读数压到 `--fs-7`，状态色只留在 `.hero.online` 那一层。
  改动时注意：给 `.metrics` 补 `gap` 等于把分隔线画丢；手机上只收列数（`repeat(2, minmax(0, 1fr))`），别再叠 `gap`/`padding`/字号覆盖。
- **控件只有一种高度语言**：常规控件 36px、胶囊/小按钮 30px、整块按钮 44px（`components.css`）。按钮标签至少两个字——
  单字那颗会被 `min-width` 撑成正方形，一排看着高低不齐（日程页的「改/删」已改成「改期/删除」）。
  → 以前乱的主要来源是同一排里混了三种来源的宽度（`width` 写死的 select、按内容收的 input、被 `min-width` 顶住的按钮）。
  改动时注意：断点只允许写在 `responsive.css`（1080/900/620），别的样式表里出现 `@media` 就是层叠顺序被打乱的前兆。
- **版本号只有一处：`ggbot.__version__`。** 页面标题、登录卡、侧栏徽标写的是 `{{VERSION}}`，`GET /` 返回前一次性替换；
  启动日志第一行也打它。→ 前端是可独立热改的静态文件，硬编码第二份版本号一定会过期，
  而面板显示的版本对不上部署版本，等于排查时多一个假线索。改动时注意：发版只改 `ggbot/__init__.py`。
- **前端按页拆在 `static/js/`（22 个）与 `static/css/`（6 个），没有打包步骤，靠 `index.html` 的引用顺序拼回来。**
  脚本仍是经典脚本（不是 module），全局 `const/function` 跨文件可见，所以顺序 = 原来单个 `app.js` 的行序，
  `events.js` 必须最后（它挂 DOMContentLoaded 并 `boot()`）；样式表 `responsive.css` 必须最后（层叠覆盖）；`theme.js` 见上面那条主题契约。
  → 用户要求「不要全堆在三个文件」，而拆分的唯一风险就是漏引/错序——`tests/regression/test_web_schedule.py` 里那半截
  就是守这个的：引用的文件必须存在、`js/` 与 `css/` 里不许有没被引用的文件、首尾顺序钉死（`schedule.js` 排在 `refresh.js` 之前，页面自己也要在 nav 里登记）。
  改动时注意：**新增一页要动的就是上面那条读模型列出的六处**（`index.html` 的 section 与 nav、`util.js` 的 `PAGE_META`、
  `readers/datasets.py` 的 `_ds_*` 与 `readers/__init__.py` 的 `PAGES`、`refresh.js` 的 `PAGE_RENDER`），少一处就是点了没反应或画成空白页；
  `nav.js` 的 `switchPage` 不再按页面分支取数（只管 `reloadPage(name)`），要自动刷新再补 `PAGE_LIVE`、有筛选控件再补 `PAGE_PARAMS`。
  例外是"编辑器页"：「提示词」（persona）不进 `PAGE_LIVE`，编辑中还由 `PAGE_HOLD` 暂缓自动重载，只有带 params 的调用（「重载」按钮 `{ force: "1" }`）绕得过——
  否则轮询会把用户正在敲的字冲掉；`tests/regression/test_web_persona.py` 把"poll.js 与 PAGE_LIVE 里不许出现 persona"钉成了断言。
- **面板「日程」页能看、能改、能删，但刻意没有新建入口。** 分组视图（已经过点 / 今天要跑 / 这周之内 / 以后 / 历史）+ 全局统计 + 三个筛选 + 逐行改时间或指令、取消、删除、批量清理历史与按保留期清理；排日程仍然只有对话里那三个工具。
  → 时间语法只在 `core/schedule/rules.py` 解析一次：面板上真要做"明天 8 点、每个工作日"就得多养一套输入与校验，两边对同一句话的理解迟早分叉。用户要的"看看挂着什么、点掉某条、改个时间"不需要理解规则。
  改动时注意三件事：① 列表是卡片行不是表格，手机端只需放开 `.schedule-body` 的 `max-height`；② `stats` 走**全表口径**、`total` 跟着筛选条件走，别拿其中一个当另一个用；
  ③ 这一页在 5 秒一轮的自动刷新里会整片重画，所以 `paintSchedules` 自己记下并还原 `#schedule-body` 的 `scrollTop`，写完请求统一调 `reloadPage("schedule")`——
  它内部是 `guarded("page:schedule", …)`，会丢掉并发调用，因此"点完没立刻变"是既有 house 行为，下一轮轮询自然追上，不要为它加乐观改本地状态。
- **会话详情多了一块「最近出站」，读的是 `sends` 表不是日志。** `GET /api/sessions/{sid}/messages` 一次回
  `{session, messages, sends}`（出站只给最近 10 条），前端把 `via` 翻成「被动回复 / 主动发送 / 降级主动」、把 `ok` 翻成
  「已送达 / 被拒：<原因>」，消息气泡上的「待处理 / 回复失败 / 没接话」来自 `reply_state`。
  → 以前判断"这条到底发出去了没"要开日志页搜关键词：日志会轮转、发版即丢、还混着别的会话，而这是运维最想看的一列。
  改动时注意：`cli context` 末尾那 5 行读的是同一张表，别在面板里再拼一套口径；「清空消息」
  （`DELETE /api/sessions/{sid}/context`）与 CLI `clear` 都走 `storage.clear_session_context`，连该会话的锚点与出站记录一起删，
  并把该会话归档游标 `archived_upto` 一起归零（别的会话游标不动）。
- **面板定位是浏览监控与配置运维，不是上传添加（2026-12-19）**：用户明确「Web 界面更多是浏览监控而不是上传添加」。已移除表情包「上传图」、用户页「添加成员」、记忆页「新增」；保留配置保存、已有条目编辑/删除、清理、合并相似、等级与工具门槛、QQ 扫码绑定等运维操作。后端导入/新增接口保留给模型、归档与 CLI/API，但面板界面不再提供对应录入入口。
- **实时上下文读数（2026-12-19，独立侧栏页）**：侧栏「对话」组含 会话 / 日程 / 上下文；记忆页只保留长期记忆台账，不再有上下文子视图或 `memoryTab` 状态。「会话」页只列真实会话，系统会话与全局聚合视图不再出现也不能通过会话接口读取；`sessions` 页只返回 `sessions`。拆分时 `renderSessionsPage()` 漏调 `renderSessions()` 导致会话列表停在「加载中…」，已补上并用 `test_web_page.py` 的 node 行为断言钉住。
  → 用户明确「不是每次请求的上下文，就是实时的上下文情况」：`ContextBuilder.live_snapshot(tools, sid=None)` 只读、不写系统会话、不发请求，按选定会话（给了 sid 看那个，没给才自动挑队首/最近活跃）的历史窗口（与正式 `assemble` 同口径、按会话独立）与它此刻的待处理消息现算系统提示词、工具 schema（loader 传 `executor.schemas()`）、完整 messages 与估算 tokens；`/api/page/context` 回 `{sessions, context}`（`_ds_session_options` 给会话下拉，`?session_id=` 选会话）。`record_request` / `requests_snapshot` 内存环已删除，`TurnDecider._agent_loop` 不再记请求快照。上下文页页头保留「并入记忆」按钮调用 `POST /api/context/archive` 遍历各会话把游标之后的聊天记录提炼进长期记忆（消息保留、只推各会话游标）。
  → 并入记忆与满窗归档**同一条**提炼/写入路径，只是不受 `archive_overflow_messages` 限制，遍历各会话、一直分批消化到
  各会话 `last_message_id` 为止；**消息保留、只推进各会话 `archived_upto`**（历史仍留在库里，会话页可以翻看）。
  失败必须停在原地并回 409、游标不动：游标飞了等于「记忆没写成、历史却不再进上下文」，比留下重复更糟。
  并入记忆接口 `POST /api/context/archive` 不看 `archive_enabled`（那是自动归档的开关），但会占住 `_tasks[ALL_KEY]`，与按会话的自动归档互斥；入口在侧栏「上下文」页页头「并入记忆」按钮（先确认，走 `POST /api/context/archive/start` 起后台任务 + `GET /api/context/archive/status` 每 1.5s 轮询进度，按钮全程禁用并显示已处理条数，完成后刷新上下文与外壳；同任务已跑时再点返回当前进度不重复开），接口/CLI 仍可同步调用。
   → 2026-12-19 线上排查：并入记忆曾因免费模型 429「免费用户 API 速率限制」总是失败——旧 `_aux_chat` 三次重试总间隔仅 4.5s，而限流窗口是分钟级，且面板长请求 5 分钟超时；现改为辅助模型遇 429 读 `Retry-After`、无头时按 patient 模式 15s 递增长退避最多 6 次（主 chat 429 仍短退避），`_to_memory_session` 记录 `_last_error` 并把具体失败原因带进 409/进度 error；上下文页折叠（系统提示词/工具整组 + 单工具）与轮询不重建 DOM（去掉 ts 后快照相等只改时间戳，保留 details open、`.ctx-live-body` scrollTop 与归档按钮禁用态）；日志页 `.log-wrap` 基础样式在旧重构中丢了 `overflow-y: auto`，已补回控制台滚动。
  会话详情现有三个按钮：「归入记忆」（单会话归档，见 2026-12-24 条目）、
  「清空消息」`DELETE /api/sessions/{sid}/context`（只删该会话，别的会话游标不动）与
  「删除会话」`DELETE /api/sessions/{sid}` → `storage.delete_session`：会话行 + 消息 + 锚点 + 出站 + **该会话的 tasks**，
  **长期记忆保留**（记忆是跨会话资产，要清走记忆页）。任务必须一起删——它到点照着 session_id 找目标，
  会话没了还留着就是往刚删掉的会话里发话，而下一条消息又会把会话建回来。
- **「消息流」页换成「表情包」浏览页，`/api/messages` 也一起删了。** 消息流和会话详情读的是同一张 `messages` 表，
  跨会话那份没人翻（要看实时上下文去侧栏「上下文」，要看聊天历史进「会话」点具体会话看原始记录）；仪表盘曾短暂用过 `PAGES["dash"]` 的 `recent`，
  后来这个模块也撤了，`PAGES["dash"]` 只留会话清单
  → 删页面却留接口，接口就成了没人认领的第二真相；`renderDashRecent()` 已经随「最近消息」模块一起删掉，
  仪表盘那张「查看全部」按钮也改成跳「会话」，别留一个指向不存在页面的 `data-page`。
- **表情包页能浏览也能管素材，图片路由刻意不在 `/api` 下。** 列表复用 `list_emoji` 那份 `EmojiLibrary.rows()`（目录仍是唯一真相），
  缩略图走 `GET /emoji/<rel>`，越界判定放在 `EmojiLibrary.image_path()` 里（限定素材根目录 + 只认图片扩展名），
  鉴权复用 `_auth`——Cookie 也能过，所以 `<img src>` 不需要带令牌。
  → 不放 `/api` 是因为中间件按 IP 限 240 次/10s，一屏几十张图会被自己的限流打回。
- **网页上的改描述、删除只复用工具层同一套落盘逻辑**（导入接口 `POST /api/emojis/import` 保留，但面板界面不提供上传入口）。
  → 以前定过"网页只浏览"，理由是写入只有"往目录放文件"和 `save_emoji` 两条路；实际管素材时改一句描述要跑终端，
    那条老规矩把便捷性换成了"少一个真相源"的执念。现在真相源仍然是目录，网页只是 `save_emoji` 之外的运维入口，
    走的是同一个入库/索引函数（摘要命名 + 去重 + 上限）。
  改动时注意：这页不进 `PAGE_LIVE`（进出才拉一次，其余靠手动刷新），删完之后要把扫目录缓存打掉，否则列表还留着刚删掉的那张；
  前端对 `/static/*` 用 `no-cache`（带 ETag 回源，没改照样 304），因为这套前端是"改了刷新一下就生效"的设计，
  抱着旧 JS 跑新页面比多一次 304 难查得多。

## 验证约定

- 离线回归：`python tests/run_regression.py`（`PYTHONPATH=.` + venv python），每个 `tests/regression/test_*.py` 自己打 `[PASS]/[FAIL]`，
  以退出码为准；需要联网/真实 LLM 的测试单独跑，别塞进套件。
- 部署脚本也在套件里（`tests/regression/test_deploy_scripts.py`）：用 `bash -n` 验语法、用临时目录 + `UNIT_DEST` 验渲染与比对、
  用 `systemctl` 桩函数挡住真实系统调用——`systemctl`/`journalctl`/`crontab` 的真行为测不到，只能真机跑一次。
- UI 改动用 `tests/e2e/test_web_smoke.py`（Playwright 无头浏览器）做真实交互与断点断言，不要凭代码断言"应该能渲染"。
- 消息流的回归只碰各模块的读取面（`pm.inbound.*` / `pm.context.*` / `pm.archiver.*` / `storage.*`），假对象只假在两处：
  网关（`FakeBot` 记账）和模型循环——后者靠 `presence.decision` 模块级的 `agent_loop` 名字换掉，跑的是真的入站 → 决策 → 出站；
  `TurnDecider._agent_loop` 就是为这个接缝留的（拼上下文 + 归档触发都在这儿，不经模型也能单测）。
  → 这次拆分的收益就在这儿：内部实现改名不该让测试报废，而测试一旦开始伸进别的私有步骤，说明那段职责又混回去了。
- 每次改动同步 README；**文档不写代码里没有的行为**。
- **用例清单**：README 只留「跑 `python tests/run_regression.py`」那一句，这里记每一条锁住了什么行为。标签是当时从输出抓下来的，和今天的脚本不是一对一——有的已并进别的脚本（`messages_state` 就在 `tests/regression/test_sender_quote.py` 第 5 节），有的是一次性的真实调用或浏览器实测（`llm_chat`、`voice_clone`、`email_tool`、`web_ui*`，脚本早删了，结论还值得留着）。改行为时按说明去找脚本，别按标签猜文件名。
  → 面板改成一页一次 `GET /api/page/<name>` 之后，早先那几条 `web_*` 记录里写的「`GET /api/memories` / `/api/logs` / `/api/emojis` …」都应读成 `page/<对应页>`（口径没变，只是并入快照）；本轮重写的 `web_page` / `web_nav` / `web_theme` 三条才是当前的读模型与主题契约。

```
[PASS] import_all        # 全部模块导入
[PASS] storage_crud      # SQLite 会话/消息/记忆 CRUD + 待处理查询（`reply_state=waiting`）
[PASS] messages_state    # 消息两条时间线（`tests/regression/test_sender_quote.py` 第 5 节）：`read_state`/`reply_state` 两列各自独立，新写入的用户消息默认「未读 + 待处理」、助手消息默认「已读 + 不需要回复」；只读不回只动还挂着 `waiting` 的行——已回过的「读一遍」抹不掉结果，未回过的才转成「已读 + 不需要回复」；`sender_name` 与状态列同一条读写
[PASS] fmt_tagged        # 给模型看的发送者标识（`tests/regression/test_sender_quote.py` 第 6/7 节）：历史与本轮每行 `[小明#AAAA] 你好`、无昵称只剩 4 位 `[CCCC] 无昵称`（不写成 `id#id`）、撞昵称的另一个人标签不同（`fmt_same_name_diff_id`）、归档那一路裸昵称不带 #（`archive_plain_no_tag`）；入库展示名 actors 表优先（`actors_name_wins` 登记过「阿星」就不再用事件里的「小星」）、没登记过才沿用 QQ 昵称（`unregistered_keeps_qq_name`）
[PASS] storage_fd        # 连接随操作关闭：450 轮混合读写后零长驻连接、fd（Windows 取进程句柄数）不随调用数增长；with 块里抛异常时未提交的内容丢弃（原 rollback 语义保留）；close() 把 WAL 归并回主库
[PASS] dedup             # 入站去重：msg_id 索引在位（随 SCHEMA 每次开库补）、重启后平台重推不再打「收到」行/不再入库/只留 DEBUG（库中命中带「库中已有」，内存命中不带），新消息与同进程重推口径不变，没接 storage 时退回纯内存去重不报错
[PASS] late_at           # @ 事件晚到不再被当重复丢掉：`mark_message_at` 只挪标记（一行不增、助手行不动、本来就是 @ 返回 False、已有 event_id 不被覆盖）；离线路径补标记后唤醒并只回一轮（被动锚点用的就是补上的 `event_id`）；在线路径那条不重复进窗口、批次里只出现一次、「收到」行只有全量那一条 @=0，@ 事件只留一行 `@ 事件晚到，补 @ 标记 id=…`
[PASS] memory_storage    # 记忆存储层口径：`subject_key` 折叠空白、掐长度、空串归 None；按会话/人/类别筛与计数同一套条件；空白 subject 落库就是 None；`delete_memories_by` 三条件全空时一条不删；`update_memory(expires_at="")` 是取消到期不是写空；检索只读（`hit_count/last_hit_at` 列已由 0005 迁移移除，重复检索不改任何状态）
[PASS] memory_queue      # 记忆限速队列 + LLM 合并（`test_memory_queue.py`）：阈值随条数放宽（0/49→0.95、50→0.94、450→0.86、750/1000→0.80），profile 同样吃动态阈值（不再夹 0.95）；合并范围 profile 按稳定 id、session 作用域再按来源会话细分（global 作用域才跨会话）、session 事件按来源会话、跨人不合并；`commit` 只入队，worker 每 60 秒最多处理一条（写入与合并共用限速），同簇 key 去重，worker 调一次 LLM 综合成一条并按最新条目作载体删其余；模型回 NO_MERGE 记 skipped 不再重复入队；失败重试 3 次后 failed；`sweep`/`usage`/命中列与保留分接口已移除；后台线程 start_worker/stop_worker 自动处理队首
[PASS] memory_commit     # 队列化写入前的取代判定（`test_memory_commit.py`）：`commit` 只入队，`run_due` 每分钟处理一条（限速间隔内返回 None）；没有 LLM / `reconcile=false` / 判定抛异常三种情况都退回直写、照样落库；`update` 改写旧条目不新增、`drop` 一个字不写、`retire` 作废被推翻的旧条目；模型给乱编号（target 越界/非数字）按「新增」处理不崩；同归属 ≥0.95 重复在没走判定时并成一条（未配向量按 bigram 包含度，reconcile 关着也去重）；改写把新归属带过去；取代判定埋点（触发频次/候选数/判定分布两条 DEBUG，关掉 reconcile 时零条，只观测不改门控）
[PASS] web_memories      # 记忆页接口（`test_web_memories.py`）：`GET /api/page/memory` 按 kind/subject 过滤、回执带 `queue`（pending/failed/last_at/interval_sec）不再有 limits/usage/保留分/命中字段；检索只读；`POST /api/memories` 只入队（回 `queued`），drain 后才落库，空内容/坏 kind 400；`PUT` 改 kind 非法 400、未知 id 404、空 body 400；`/api/memories/sweep` 已移除；`DELETE /api/memories` 无条件 400、全局组只删 `session_id IS NULL`；`similar` 预览不写库，`merge-similar` 只登记任务（回 groups/queued/merged=0/pending），drain 后 worker 调一次 LLM 合并成一条；未登录 401
[PASS] llm_chat          # LLM 真实调用（实测 DeepSeek deepseek-flash，thinking=disabled 生效）
[PASS] tool_layout       # 根目录 tool/ 按分类包自动发现（core/admin/memory/media/emoji/task/kvdb/web/email 九个分类、共 21 个工具）+ 嵌套数据目录（media/audio、media/generate）+ config-less 工具 toggle 生效 + 正文通道不在 registry 里 + task 三件套与 kvdb 四件套各共享一份 config（附属工具不可单独启停）+ 旧分类不残留目录（chat/knowledge/mail/schedule/remind/fs）
[PASS] module_refs       # 静态守住「改了名没人跟」：扫全仓每一条 `tool.*` 导入要求逐段落得到真实文件、且不含已下线的旧模块名（`tool.schedule._engine`/`tool.schedule._rule`/`tool.remind`/`tool.mail`/`tool.fs`/`tool.media.emoji`…；`tool.schedule` 本身仍在，只放四个 schema），再查注册表工具的 category 都在九个分类内、声明了 data_name 的都有对应数据目录。加这条是因为 `main.py` 里那句导入没人测——本地全绿的同时线上崩循环，`import main` 不在任何测试路径里
[PASS] architecture     # 分层依赖与模块行数守卫（`test_architecture.py`）：core ↛ tool/web/qq/llm、llm ↛ tool/web/qq/presence、util ↛ 业务层、qq ↛ web/tool、web ↛ qq；生产模块单文件 ≤500 行（见 `docs/architecture.md`）
[PASS] gen_tools         # Agnes 生图：无 api_key 时不进下发列表（L4 心腹，填上 key 才下发，不按发送者等级裁剪）、参数与比例校验、参考图只允许 temp/ 与 emoji/ 素材（配置/密钥/越界路径拒绝）、纯文生图不带 image 字段与单张参考图写成字符串两种载荷、只给 URL 的形态补一次下载、503 退避重试、产物落 temp/tool/media/generate 并按 file_type=1 发出、`生图 2K/4:3 …（…s）` 日志形状
[PASS] permissions       # 发送者等级解析（未登记→默认 1、空 id→0）、构造不写成员不发 WARN（owners 引导已整个删掉）、全量下发（每个等级拿到同一份列表、6 级永久锁不进列表、没有工具提示词注入）、门槛覆盖、执行期拒绝/放行/未知工具/永久锁；正文通道不是工具（不在 registry 里）
[PASS] media_paths       # 本地媒体只允许 temp/ 与 tool/emoji/ 里的图片，日志、其他工具目录、emoji 目录下的代码与配置/密钥拒绝发送
[PASS] web_permissions   # /api/actors 与 /api/tools/{name}/level 鉴权、成员 6/-1/空值校验、工具门槛写回 config、6 级后不再下发、未知工具 404
[PASS] assistant_persist # 发出去的话进得了历史：`Outbound` 每发一条落一行 assistant 消息（已读 + 不需要回复）加一行 `sends` 回执（被动/主动各记自己的 `via`）；回合结束把这批用户消息的 `reply_state` 记成已回，之后它只作为历史出现、不再算待办；本轮消息独立标注（防逐条重答旧消息）
[PASS] tool_plugin       # 插件配置隔离（send_email→tool/email）、共享配置同组不可单独启停、/api/tools 密钥脱敏
[PASS] media_signed      # 签名媒体 URL：有效链接可读、篡改/过期/目录穿越/config.json 均拒绝
[PASS] emoji_library     # 表情库（v4，一个统一目录）：向量挑图（含 min_score 拒发并把邻近三张的说法回给模型 / 同档内先躲刚发过的再挑用得最少的 / temp 投喂识图入库、换扩展名也按摘要去重）→ 未配 embedding 降级二元组关键词匹配 → v2 moods 自动迁移、v3 的 source 字段读时丢弃、手改 desc 后旧向量作废只重算那一条；浏览用的 rows() 不写盘不嵌向量、只有聊天动作才补索引；外加空库提示、max_per_turn 与 min_interval 限流、max_stickers 整库上限、usage.json 落盘后重启仍认、重启后复用 vectors 缓存不重复计费
[PASS] voice_clone       # MiMo 真实合成（mimo-v2.5-tts-voiceclone）产出 wav
[PASS] email_tool        # SMTP 真实自测发送 + 收件人白名单 + 附件仅限 temp/并拦截敏感文件
[PASS] text_split        # 正文通道把带换行的内容拆成多条依次发送（msg_seq 递增、每条单独入库）
[PASS] media_upload      # 本地媒体 base64 file_data 直传（群/私聊路由、file_name、msg_type=7）+ 公网 URL 上传
[PASS] voice_silk        # MiMo wav 24kHz/单声道 → pysilk 编码出 #!SILK_V3 头（207KB→9.5KB）
[PASS] qq_face_clean     # QQ 表情富文本还原为 [表情:文字] + @还原为 @昵称/4 位 id、自己的 @ 剔除
[PASS] tool_loop         # function calling 端到端：AI 调用 memory_add 真实入库
[PASS] tool_choice       # 真实 LLM 触发率（新提示词 + 全量下发，只观察不执行）：自我介绍→memory_add、回忆→memory_search 照旧命中；去掉工具提示词注入后，「哈哈哈哈哈」不再顺手调 send_emoji、「好难受」不再调 send_voice——本轮只发正文，靠 description 里的触发场景兜
[PASS] agent_fallback    # 回合只有一条说话通道：只有正文→运行时走正文通道发出；正文+工具同轮→两条都发且不重复（工具在前、正文在后）；模型自己调 send_text（注册表里根本没有）→ 按「未知工具 send_text」回一条、一次都不发；空正文/纯占位符→静默结束（占位符同回合纠正一次）；silence 调用后立即收轮，全程只有一次 LLM 请求；正文整条是沉默标志（`[SILENCE]`/`【沉默】`/`(silence)`/带标点/带短标识/连写两个）→ 同等按 silence 收轮，一次都不发、也不再追问；工具+沉默标志同轮→只发工具产物；真话里夹着沉默字样→那句人话照发
[PASS] config_read       # 纯配置文件驱动（无环境变量）+ temp/db 路径
[PASS] config_generic    # 旧 deepseek/llm/vision/embedding → models 自动迁移（写 .bak-models 备份）、缺失配置按模板生成、embedding 可选（关键词降级）、四个模型角色厂商无关且 chat 缺项明确报错、识图 thinking 不跟随对话（同厂商未填固定 disabled，对话改成 enabled 也不变，显式 enabled 照发，别家服务商不发）、`models.chat.*` 等 Web 设置路径均存在且在白名单（白名单不含 api_key/base_url/token 类凭据路径）
[PASS] config_hotapply   # 面板改配置免重启：同一个 PresenceManager 实例现读作息/回复/积压/上下文（作息与积压上限读在 `pm.inbound`、上下文读在 `pm.context`、归档读在 `pm.archiver`；archive_batch 现读夹 256、archive_overflow 现读先夹 4096 再夹到「窗口减一批」，无记忆或可消化量为 0 时归档恒关；落盘存的是面板填的原值，钳位只在读取时生效）与识图参数（含启动关着、面板打开后补建连接），set_by_path+save 落盘后重开一致；POST /api/config 回执 updated/rejected（凭据路径、类型不符、config.json 缺键各算一条拒绝），GET 带 restart 列表；旧键 summary_threshold_tokens 已从白名单去掉
[PASS] logging_system    # 多等级写文件 + tail 等级过滤 + set_level 热切换；根目录不产生 botpy.log
[PASS] placeholder_guard # 占位符不进正文：词表覆盖 表情/表情包/语音/语音克隆/语音条/图片/视频/文件/邮件 与 emoji/sticker/voice/audio/image/photo/video/file/mail，以及沉默类（沉默/不说话/不接话/无话可说/silence/silent）（方括号、中文括号、圆括号都拦），同回合纠正重试；正文通道拦截纯占位符、剔除混排占位符（`[SILENCE]` 单独一条发不出去，`行吧[SILENCE]` 只剩「行吧」）；入站富媒体标记的整套形状（`[图片]（描述）` / `[语音 6ce72460]`，括号里 6–8 位短标识 + 紧跟的（…））照抄进正文也一起吞掉——历史里存的就是这个形状，模型学的就是它
[PASS] vision_runtime    # 识图配置继承/覆盖/停用、data URL 请求与描述清洗、失败重试回退、[图片]（描述）入库、启动统计累加、正文通道 @昵称与 [引用 关键词]
[PASS] time_tool         # 当前日期/时间/星期/时区
[PASS] admin_tool        # admin_manage：口语等级映射、昵称/4 位 id/openid 定位、重名候选、越级与同级保护、list/help、默认 L2 也拿得到这个 schema（L5 才调得动）、6 级锁
[PASS] presence_backlog  # 离线攒下的积压上线只读：`waiting → none`（置已读并结束回复需求）、零 LLM 调用/零发送；唤醒先读旧积压再回本条；读入上限 256、在线批次上限 16
[PASS] context_limits    # 请求拼装顺序=缓存顺序：首段是逐字节静态人设（无占位符、无工具提示段、无摘要段）→ 历史按条数截到窗口 → 本轮消息（最后一条 user 里按本轮内容自动注入【相关记忆】top-3，排在新消息头之前，检索只读不记命中；无命中/无 memory 门面/inject 关就整段不注入）；默认 1024 条 / 128k 预算 / 满窗消化 512 / 每批 64；历史只取归档游标之后的最近那么多条；`base_len` = 人设 + 历史；会话摘要与 `storage.get_summary/save_summary` 已不存在；积压读入 256、在线批次 16
[PASS] memory_inject     # 相关记忆自动注入（`tests/regression/test_memory_inject.py`）：有命中时最后一条 user 出现【相关记忆】段且排在新消息头之前；注入行带归属/类别/时间元信息、正文按 `MEMORY_LINE_CHARS`(160) 截断；检索词就是本轮消息正文（日程到点用指令）；`memory.inject` 关 / 无 memory 门面 → 整段不注入；面板 `live_snapshot` 走同一份注入并回 `memory_hits` 与 `token_parts`（三段和等于 tokens）
[PASS] llm_usage         # 请求行报 usage.prompt_tokens + 工具/历史/新增三段（缩放后三段之和=总数）、响应行报 completion_tokens + 缓存命中率（缺字段显示 -，不再有费用估计）；不再有「估算拆分」字样与第 N 次；服务商无 usage 时请求行整行标 ≈；会话列跟随调用方传入的标签
[PASS] log_format        # 日志整洁度：入站唯一一行 `收到 [小明/5401] @=1: …`（@ 用 1/0，不再有 被动= 字段，通道由发送侧决定）；模型调用的工具唯一形态 `工具 X（admin=昵称/4位id(L2), k=v）`（长值 120 字、整行 200 字截断）；内部通道不套工具格式，每条发出的消息一行 `发送: 正文`（INFO，不带 admin，换行拆条时一条一行，@ 与引用行存的是可读原文）；正文只出现一次，只有拦截/未成功/降级/平台拒收才另留痕（纯占位符 → `发送未成功:` 且没有发送行）；夹带占位符时发送行是剔除后的干净正文，标记只出现在剔除行；[语音克隆]/【表情包】/(image) 等变体占位词一律剔除、余文照发；入站标记的整套形状一起吞（`[图片]（描述）`、`[语音 6ce72460]`、`[表情:偷笑]`、`[图片 cat]`）；图片描述只在「图片已识别」出现一次、识图行只有 tokens/命中；语音平台转写只在「语音已转写」出现一次（正文替换为 `[语音]（…）`，无转写时不打行）；@ 成员 wire 走 markdown、被拒退回纯文本原文，入库始终是 `@昵称`；一轮内无重复行（旧 agent 工具调用行已删）；工具/LLM/识图/作息每行都带调用方会话列；特权工具 INFO、空转上下线降 DEBUG；拒绝行 `需要 L4，当前 小明/5401(L2)`、编造工具名与未成功结果各留一条；日志文件跨重启**追加**（`setup_logging` 重开同一个轮转 handler，旧行仍在、新行接在后面，`handler.mode` 恒为 `a`）
[PASS] log_filter        # 面板日志筛选口径（`tests/regression/test_log_filter.py`：3005 行合成日志 + TestClient 打 `/api/logs`）：等级是门槛（INFO 及以上含 WARNING/ERROR/CRITICAL，DEBUG 为全部）、无等级列的堆栈续行继承上一条等级；先按等级筛、后截断，会话/内容筛选扫全量（3000 行 DEBUG 噪声之前的老 WARNING 也搜得到）且忽略大小写；回执 `logs`（最近 N 行）+ `total`（命中总数），解析不出格式的行同样走筛选、不再绕过
[PASS] startup_online    # 进程重启后按全局在线窗口接话（`tests/regression/test_startup_online.py`，兼作在场回归的公共桩件 Cap/StubLLM/StubExecutor/inbound/make_pm）：普通群消息（不@不喊名）只入库进积压、窗口保持离线等定时上线或唤醒；@/私聊/喊名立即开窗（reason=wake-on-*）、窗口内由消费者挑会话回一轮；定时上线 reason=scheduled，开没开只看 `window_online`，不再逐会话倒计时
[PASS] backlog_reply     # 自然上线带上积压（`tests/regression/test_backlog_reply.py`）：到点上线时除最后一条全部置「已读 + 不需要回复」，最后一条（storage 行，字段够出站用）仍挂待处理并投进在线窗口；回复那段跑真链路（决策层 → 上下文组装 → Outbox/Outbound → 假网关），续期、`reply_state=answered`、助手消息入库、`sends` 回执一次验齐；非@ 且窗口里没有可回的消息就走主动发送；空积压不往窗口塞东西（本用例积压不含@/名字，话头只有最后一条；多话头方案已回退，见 presence_behavior）
[PASS] presence_behavior # 在场感回退后的行为（`tests/regression/test_presence_behavior.py`）：群友说话不抬在线倒计时（活动续期已回退、`state.on_message` 不存在）；喊名唤醒保留（reason=wake-on-name、开关/空 `self_names` 可关）；自然上线只回最后一条、其余只读（多话头已回退）；相关记忆自动注入恢复（`memory_block` 存在，有命中拼进尾巴、无门面不注入），上下文消息不带时间前缀；主动回合入口与四个配置键均已移除、喊名两键仍在白名单
[PASS] cross_session    # 跨会话统一（`tests/regression/test_cross_session.py`）：A 群 commit 的档案只有 A 群 search 得到、B 群搜不到（记忆按会话隔离）；同 subject_id 跨群再写不合并、各留一条；同名不同 id 不合并；**历史按会话隔离**（assemble C 私聊只装 C 自己的历史，G 群消息一条不进，`session_history_isolated`/`own_session_history_kept`）；`send_to` 注册且门槛 L3，L3 指挥者调它把话真发到乙的单聊（主动无锚点）、助手消息落在目标会话，L1 被拒、查无此人失败返回；早已删除的「其它会话最近动态」不再出现；出站会剥掉模型照抄的 `[时:分]` 标签
[PASS] session_admin    # 会话管理接口（`tests/regression/test_session_admin.py`，临时库 + 桩 LLM/记忆）：`POST /api/context/archive` 遍历各会话、把 G 游标之后的 40 条按 16 一批消化成 3 批记忆（不受 overflow 限制、`archive_enabled=false` 也照做），回 batches/messages/queued/cursor，**消息保留、只推进该会话游标**、`_tasks` 不留占位；空库回 0 批也算成功；会话各自独立归档（G 40 走 3 批、H 30 走 2 批，互不相干，H 游标不动）；每批把来源会话写进 session_id/source_session；写入失败回 409 且游标与消息原样留着，修好后重试补完；游标已推进过时只消化剩下的 5 条；`POST /api/context/archive/start` + `GET /api/context/archive/status` 后台跑完并留最后结果（再点空任务成功返回 0 条）；`GET /api/page/sessions` 只回真实会话列表（不含系统），`GET /api/page/context` 回实时上下文 `{context:{...}}`；`DELETE /api/sessions/{sid}/context` 只清该会话、别的会话游标不动；`DELETE /api/sessions/{sid}` 删掉会话行/消息/锚点/出站/该会话任务（回 messages/tasks），长期记忆与别的会话任务不动，再删 404，下次来消息重新建会话；未登录 401、未知会话 404
[PASS] memory_archive    # 满窗后消化的是该会话窗口最旧的一段、窗口当场减半（按会话独立 + `sessions.archived_upto`，每段独立空库）：默认 1024 满窗一次 8 批 × 64 条写完后窗口回到 512/1024（1024 条库实测）、128 窗口配 16 批 64 消化量走完整锯齿（满 128→剩 64→攒满→再消化，缩窗后留下的正是原先最新的一半，逐字节不动）、消化量钳在「窗口-一批」以内（128/16→112，一批就装满窗口时视为不归档）、游标远落后于窗口时先从最旧的补进记忆追上才算；会话各自独立（A 64+B 32→6 批 96 条，B 游标不动）；每批提炼出的是结构化事实（kind=profile/event、subject、expires_in_days），逐批走 `memory.commit` 入队（带 source_session），日志一行 `会话历史归档 {sid} 64 条消息 → 记忆队列 入队 a 条（由后台每分钟处理）`；写入失败停在首批不推进游标、下一轮同一批重试补完；开关关闭时不消化也不缩窗；清空单个会话只把该会话游标归零（别的会话不动）；后台任务不阻塞回复；批间按 `archive_interval_sec` 限速（`archive_pace`：设 7s 时 4 批各歇一次、代码兜底 0 不限速）
[PASS] memory_identity   # 记忆身份/作用域/检索（`tests/regression/test_memory_identity.py`）：同名不同 id 不并档、标签/会话/actors/全局消息四级反查、歧义不猜；记忆按会话隔离（注入/检索只在本会话，CLI/面板浏览整本）；profile 读时只回最新一条；向量开启时没有 embedding 的旧条目仍参与关键词召回
[PASS] context_layering  # 短期上下文分层（`tests/regression/test_context_layering.py`）：历史保持时间顺序、其它会话的助手回复被丢掉；当前会话已在尾部时不重复，被别群消息挤离尾部时尾部重复最近 12 条并加衔接提示
[PASS] memory_migration  # 记忆一次性迁移（`tests/regression/test_memory_migration.py`）：旧表自动补 4 列/索引、`昵称#id` 反查唯一 openid、歧义 subject 不合并并进 JSON 清单、只删同 id 完全重复、跨会话 event 不误并、幂等/force/备份
[PASS] web_ui_memory     # 记忆页浏览器实测（历史记录；现口径已改为队列化）：列表不再按人分组/不显示类别与保留分、左列显示写入日期；表头「共 N 条 · 整理队列 N 条 · 失败 N 条 · 上次处理 HH:MM:SS」；新增/登记合并只入队，后台每 60 秒处理一条（写入取代判定 / LLM 综合合并）；到期日已过挂「已过」徽标；旧的「上限提示」与「立即遗忘扫描」已删除
[PASS] web_tools         # 元宝 SearchPro：`Response.Pages` 里每条 JSON 字符串 → 行（逐条再解一次；标题/摘录去 HTML 实体、`date` 归一成 `published`、没 `url` 的丢掉、`passage` 缺才退 `content`）、参数口径（`Cnt` 按 k 向上取 10/20/30/40/50 五档并封顶 50、`Mode`/`Site` 没配不传、`mode` 非 0/1/2 拒绝、`Query` 超 1500 字节按字节截且半个汉字丢掉、`Authorization: Bearer` 与端点地址）、错误码翻人话（key 无效/未开通/欠费/太频繁/参数不合法，含 `{Code}` 与 `{Response.Error.Code}` 两种错误体、HTTP 403 与连不上/非 JSON）、**HTTP 200 + `Response.Error` = 报错**（没有 Error 的空 Pages 才回 `[]`）、`api_key` 没填不下发且一个请求都不发、每日配额（3 次放行第 4 次拦住且拦住那次不占额度、跨天归零、坏文件当 0、写不回仍放行、填 0 不限也不写文件、`run()` 到顶时一个请求都不发且换了实例=重启仍认）；HTML 正文提取与编码识别、超时/体积/字符限制、SSRF 拒绝回环/内网/保留地址与 file://；published 归一函数各格式都认（ISO、中英文月名、`2026-09-29 00:00:00`，认不出回空）；关键词字面重合度 <0.3 判为不沾边→返回 note 且不去抓正文（`……` 这类拆不出词的不判、空结果不误标），相干结果不带 note；search read=true 并发抓前 3 条正文（单页失败只标 content_error）；fetch urls 批量最多 5 个并回 N/M 成功；浏览器兜底（只拦到 BLOCK_STATUSES 那批码才走 `_render_pages`，404 不走；一次调用最多补 BROWSER_MAX_PAGES 页；没装 playwright 时错误里既留原状态码又给出装法；`browser_render=false` 一个浏览器都不起；`_guard_route` 用真 `_assert_public_url` 掐掉内网/元数据/`file://` 并 abort 图片字体，逐跳重做校验）；两条道都没进去时 `content_error` 带「旧快照」那句 
[PASS] web_live          # 用本地 `tool/web/config.json` 里的元宝 key 真实调用两次（`王者荣耀 新英雄 2026` / `北京 天气 2026年11月4日`），各回 3 条且都对题；实测 `site` 是站点名、`date` 多为空、错误都在 `Response.Error`——解析口径与文档就是这么对不上，改这块前先看代码注释
[PASS] system_prompt     # 默认提示词六段（真人/感觉/说话/输入长什么样/在场与边界/行动），仅保留感觉与说话方式（无固定名字/经历），工具行动与主动记忆引导生效；输入标记六种集中解释、没描述/没转写不编（上下文行不注入时间前缀）；整段全静态、不含任何运行时占位符，跨会话逐字节一致
[PASS] presence_proactive # 发送通道一律先试可回：本轮批次有可回消息用它、没有就回看窗口内最近一条，同一个锚点的 msg_seq 接着上次排；锚点这本账落在 `reply_anchors` 表里，**进程重启也从上次接着排**、不会又从 1 开始撞上平台拒绝的重复 msg_id+msg_seq（`tests/regression/test_proactive.py` 的跨重启场景直接查表核对）；锚点回满 5 次（群）/过期 → 无锚点，这一轮改主动发送（不带 msg_id/event_id）并受 `proactive_enabled` 与每分钟/每日闸门约束；每条发送的实际路径（被动/主动/降级）都落在 `sends` 里；回合外发言只剩一条路——任务到点开的那一轮（`pm.run_task`）同样先找锚点、过同一个主动闸门，锚点回满且主动关闭时返回 `blocked`，一场都不发、下一轮再试
[PASS] schedule_rule     # 日程时间规则（`tests/regression/test_schedule_rule.py`，全离线不碰库，规则在 `ggbot/core/schedule/rules.py`）：`parse_when` 只认固定写法（+30m/+2h/+1d/18:30/10-30 18:30/2026-10-30 18:30），非法与看不懂的都把合法写法回给用户，只说 `18:30` 而今天已过就滚明天、`MM-DD` 滚下一年；`parse_rule` 认中英两种说法并把 `monthly` 归一成 `monthly:<几号>`、`every:30m`/`every:2h`/`every:1d` 认单位；`rule_seconds` 与 `rule_label` 同一份口径（间隔下限校验、日志、面板都靠它）；`advance` 从**原本那一格**往后推（迟到两分钟发出的 8 点打卡，下一场仍是明天 8:00，钟点不漂）、`weekdays` 跳过周六日、`monthly:31` 在没 31 号的月份 clamp 到当月最后一天而下个月又回到 31 号（不锯齿式漂移）；`fmt_due`/`span_text` 的中文显示
[PASS] schedule_tick     # 日程三件套与巡检循环（`tests/regression/test_schedule_tick.py`，全离线）：载荷是 `instruction`（到点交出去跑一个完整回合，不是念台词）；排与校验（空会话/空指令/超长/过去时间/超 `max_days`/超 `max_pending`、`repeat` 看不懂报错、间隔低于 `min_interval_sec` 被拒、`times` 只在填了 `repeat` 时生效且负数与超 `max_repeat_times` 被拒）、周期字段落库（`times=0`=一直排到被取消）、列表口径（待触发按到期从近到远、周期项带规则与「已跑/总场数」）、取消（按编号或唯一关键词，多条命中给候选，别人的除 L5 外撤不掉，**取消周期项一次停整条**）；状态流转：`sent`/`silence` 都算跑完并落定，`blocked` 不计失败、留 `pending` 下一轮重试，`error`/`denied` 各记一次失败、连着到 `max_failures` 才置 `failed`；周期逐场滚动、排满才退场、跑成一场就清零失败计数；错过宽限时一次性直接 `expired`、周期只跳过没赶上的场次（`fired_count` 不变）；统计与筛选/分页口径
[PASS] schedule_sweep    # 日程历史退场（`tests/regression/test_schedule_sweep.py`，真库离线）：各状态与逾期/今天/周期的统计；过了 `keep_history_days` 的终态行退场；整表超 `max_rows` 从最旧的历史行删起、不够删也绝不碰 `pending`；失败行的落定、面板改一次期就是重排（`fail_count` 清零）、再失败到上限才退场；单条删除与批量清理只认 `fired`/`cancelled`/`expired`/`failed`，条件全空（怕一句 `DELETE` 清了全表）拒绝执行；列表与计数共用同一份过滤条件（翻页数对不上就是这里）；面板与 CLI 用的「待跑任务」数同一口径
[PASS] schedule_send     # 日程端到端跑完整回合（`tests/regression/test_schedule_send.py`：真 Storage + 真出站 + 真 ToolExecutor，只把 QQ 网关换成记参数的假 bot、模型循环换成脚本）：到点真的开一个回合并执行指令里要的工具（`fetch`/`kv_get`/`kv_set` 都真调用）；正文走被动优先（带锚点 msg_id、同锚点第二条 seq 递增），回满才转主动；群聊里模型写的 `@昵称` 在 wire 上换成真 @；上一场存的值下一场读得到（「汇报增量」这条线）；`silence` 算跑完且一次出站都不发，`blocked`/`error`/`denied` 按各自失败口径落账；周期项在真链路上跑完一场并把自己的到期推到下一格（从原定格子推，不从"现在"推）
[PASS] kvdb              # 简单存储（`tests/regression/test_kvdb.py`，全离线）：存/取/列/删与 `kv_set` 回 `old`（算增量不用多一次 get）；会话之间互不可见（命名空间就是 `session_id`，模型选不了）；键带日期时 `kv_list` 取前缀即一条时间序、前缀里的 `%`/`_` 按字面量不当通配符、列表截断只截显示不改库；超上限明确报错，不静默截断也不挤掉旧数据；重启不丢、close 把 WAL 归并回主库；四件套共用一份 `tool/kvdb/config.json` 与数据目录
[PASS] bash              # 宿主机命令的边界（`tests/regression/test_bash.py`，离线）：只有归属等级 L5 放行，L2/L4 在执行期被拒（schema 照样全量下发，与 admin_manage 同口径）；退出码、stderr、工作目录、输出空白如实带回；`work_dir` 可配、配错明确报错；超时按时返回不把调用方挂住且不残留程；超 `max_output_chars` 截断并显式补省略号（截断不去空白——缩进与换行本身可能就是要看的东西）；本项目配置里的真实密钥值在输出里变成 `***`，长度 <6 的短值不误伤；机器上没有 bash 时明确报错；schema 与配置目录口径
[PASS] renew_flat        # 续期时机（`tests/regression/test_renew.py`）：**真发出去一条**才正式续期（`note_sent` → `st.renew()`，固定 30s，本轮累计 ≤ `renew_max_sec`，每轮 `begin_round` 重新计）；只向模型发一次请求算"保命"（`note_request` → `keep_alive()`，把倒计时抬到至少还有一份在线时长，不累加）——请求发出去不代表一会儿会说话；离线时两种调用都不把截止点往前推（`reason` 不能写成一个没发生的续期）
[PASS] presence_fail     # 发送失败隔离（失效会话把这批记成 `reply_state=failed`，不中断其余会话积压）
[PASS] target_derive     # 发送目标反查（session_id 内部主键 ≠ openid，从 sessions.key 取完整 openid；c2c/group 双场景）
[PASS] msg_seq           # 同一锚点的回复序号递增且不复用（下一格记在 `reply_anchors.next_seq` 里，回合内每发一段 +1），被动失败自动降级主动发送
[PASS] at_persist        # @标志/事件ID 持久化入库（积压读回恢复 is_at/event_id/msg_seq）
[PASS] audit            # 订阅 message_audit intent；审核通过/拦截事件均记日志（排查"平台受理但未展示"）
[PASS] singleton_lock    # 单实例锁（僵尸锁清理 / 存活 pid 探测，防双进程双写 db）
[PASS] web_security_api  # Cookie 登录/401/限流（登录失败 + 每 IP API 窗口）、HttpOnly+SameSite、密钥脱敏、配置类型校验、会话/记忆 API、跨站拦截、WS 鉴权、安全响应头
[PASS] web_ui            # 浏览器实测：登录/错误提示、bento 仪表盘、会话左右分栏（自动选中/切换/清空）、消息时间线、日志控制台（自动滚动到底部）、1s 刷新、侧栏折叠与 localStorage 记忆、记忆增改检索、设置保存、退出；1440px 与 390px 均无横向溢出。本轮外观/版本实测（1440×900 与 390×844，无 JS 报错、无横向溢出）：标签页标题、登录卡与侧栏的版本徽标都来自后端注入的 `{{VERSION}}`（与 `ggbot.__version__` 同值，改一处三处同步）；日志控制台表头吸顶（滚动时不穿透，≤620px 隐藏表头改由行内字段承担）、奇偶行斑马纹且 hover/等级底色仍压得过它；日志页输入「占位符」实搜命中 12 条、时间跨度 12:29→18:35，全在旧 400 行窗口之外，卡片副标题同时显示「命中 N 条，显示最近 M 条」；仪表盘末个指标补满整行、不再留下半宽孤儿卡；设置页同一行的卡片等高
[PASS] web_ui_env        # 仪表盘信息实测（533px 窄窗，命中 ≤620 移动端规则）：「本次启动」分调用 / 模型用量（含 LLM 平均与最大延迟）/ 活动（启动与最近活动时间、活跃会话）三组；「运行环境」分模型与行为 / 运行主机（系统与 CPU、Python 与 PID/主机名、进程内存/线程/磁盘、项目目录/配置、Web 监听与鉴权）/ 日志与数据（日志体积、数据规模、工具与库版本、db/temp 路径）三组，补充说明直接显示在主值下方；会话表「待处理」列 + 上线事件折进状态格（空闲列隐藏）、会话详情只看消息 / 待处理 / 最近发言 / 作息（摘要段已随会话摘要一起去掉）、工具页等级徽标（L2 普通…）、设置页 7 组卡片读写（费用单价页已随价格估计系统移除）、侧栏显示对话模型；无 JS 报错、无横向溢出；`POST /api/config` 拒绝 models.chat.api_key/models.vision.api_key/web.token，接受 models.vision.prompt 与 models.chat.context.archive_overflow_messages；「需重启」徽标只挂在 `models.vision.timeout_sec` 上（19px 高、不越出字段列宽，标签首个文本节点仍是「超时 (s)」，非法数字提示不带徽标字样）
[PASS] web_static        # web/ 前端拆分托管（/ + /static）、无内联脚本/样式（CSP）、手机端日志行重排与筛选控件自适应；`GET /` 返回前只把 `{{VERSION}}` 占位换成 `ggbot.__version__`，前端不留第二份版本号
[PASS] version_badge     # 发版口径：升 `__version__` 后 `GET /` 的 HTML 里三处版本位（标签页标题 / 登录卡 / 侧栏徽标）全是新版本号且不留 `{{VERSION}}` 占位；`index.html` 源文件仍是 3 个占位符、且不含 `v<版本号>` 之类写死的版本号（发版只改 `ggbot/__init__.py` 一处）
[PASS] web_task          # 任务页接口与前端拆分（`tests/regression/test_web_task.py`，TestClient + 临时库）：`GET /api/page/task` 默认只列在排且按到期时间从近到远（逾期那条排最前）、`limit` 夹在合法区间、`offset` 翻页时 `total` 与 `items` 用同一份筛选条件（`session_id`/`status`/`q` 三样都算进 total）、`status=all`/`failed` 出对应行、每行带后端算好的 `rule_label`（面板不再自己映射）、`stats` 是**全表口径**（不跟着筛选走，免得顶上数字和列表对不上）且「今天要跑」从"现在"起算不重复计逾期、`limits` 回显 `tool/task/config.json` 那几项；`POST /api/tasks/{id}/cancel` 只把 pending 置 cancelled（非 pending 400、无此 id 404）；`PUT /api/tasks/{id}` 改时间/指令（指令压掉连续空白、超 `max_instruction_chars` 与空指令 400、两个字段都不给 400、过去时间与超 `max_days` 400、终态 400、无此 id 404、行刚被巡检推走时 409），改时间只收浏览器算出的绝对 unix 秒；`failed` 行改一次期就回到 pending 且 `fail_count` 清零（重排）；`DELETE /api/tasks/{id}` 物理删一行；`DELETE /api/tasks` 批量清理必须带条件（无条件 400 且提示写清「条件」、`status=pending` 直接拒绝、按会话/状态/`before_days` 各删对号）；`POST /api/tasks/sweep` 回 `aged/over/total/keep_days` 且不碰 pending；任务工具未挂载时页面仍出数据（`limits` 全为 null）而改期/`sweep` 返回 503（直接走表的批量清理不依赖工具）；未登录仍然要挡（401/403）；前端拆分守护——`index.html` 引用的每个 `/static/` 文件都存在、`js/` 与 `css/` 里没有一个漏引或多余、顺序为 util 最先 / events 最后 / responsive 最后、`task.js` 在 `refresh.js` 之前，`data-page="task"` + `#page-task` + 三个筛选控件 + 列表容器 + 「载入更多」都在，任务页的每个动作在 HTML 里有出处、在 `events.js` 里有分支
[PASS] web_ui_task       # 任务页浏览器实测（本地预览服务 + 无头窗口截图核对，1440×900 / 1280×800 / 390×844、暗色与浅色两套，控制台无 JS 报错、无横向溢出）：待触发按「已经过点 / 今天要跑 / 这周之内 / 以后」四堆 + 「历史」一堆，每堆自己按到期时间排序（「全部」视图里后端按落定时间排的历史混进待触发就没有方向了）；顶栏一行统计与筛选（状态/会话/关键词）；周期行挂「每天 已跑 0」「每周 0/8」徽标，终态行挂状态徽标与「落定 <时间>」，失败行显示「失败 2 · 模型请求或工具报错（详情见日志）」并把按钮换成「重排」；行内「改期 / 取消 / 删除」——改弹窗预填 datetime-local 与指令且**只发人真动过的那一格**（逾期项的时间本来就是过去的，改个错别字不该被「必须是将来」挡回来），保存后 toast 报新时间；清理历史弹窗按状态实时给出条数再确认删除；「按保留期清理」确认后 toast「到期删 0 · 超限删 0（剩 N 条）」；首屏拉满后点「载入更多」把窗口撑大、按钮消失、计数跟着改；5 秒一轮的重画保持列表滚动位置（读到一半不被弹回顶部）；手机端列折进行内、操作按钮仍点得到

[PASS] web_emojis        # 表情包页（`tests/regression/test_web_emojis.py`）：`GET /api/emojis` 列的就是目录里的图（库目录与旧 stickers//user/ 子目录并列、手动丢进去的当场出现、删掉的条目失效），回 file/desc/added_at/url/use_count/last_used_at/has_vec 与 mode/上限，既不给向量也没有来源字段；浏览只读——不写索引、不建向量与使用统计文件；`PUT /emoji/<rel>` 改描述（清空退回文件名、超长 400、不在库里 404）、`DELETE /emoji/<rel>` 连图片文件一起删、`POST /api/emojis/import?name=` 收原始字节上传并按摘要去重（非图片 / 空文件 400），三个写动作都要登录；`GET /emoji/<rel>` 出图且 `Cache-Control: private`，非图片 / 不存在 / `%2e%2e%2f` 越界一律 404；扫目录缓存：库目录一变立刻重扫，没变时 TTL 内复用同一次结果，`?force=1` 强制重扫；面板不再有来源筛选与内置/收藏徽标（「内置默认」这个词现在提示词页也在用，所以这条只查表情页那一段 markup），表情页不进 1s 轮询；消息流整页下线（`js/messages.js` 删除、侧栏 11 项、util/nav/poll/refresh/events/sessions 里不再残留 `refreshMessages` 与 `#msg-` 接线），`/api/messages` 保留给仪表盘「最近消息」
[PASS] web_nav           # 侧栏分组的结构契约（`tests/regression/test_web_nav.py`，解析 index.html，不需要浏览器）：四组十项、组名与归属固定（现场=dash/logs、对话=sessions/schedule、知识=memory/emojis/persona、配置=settings/permissions/tools）、可见组名 == `aria-label` 且每组带 `role=group`、`data-page`/`#page-*`/`PAGE_META` 同一批十页且顺序一致、`PAGE_RENDER` 覆盖十页共 10 个渲染入口、默认只有 dash 高亮并带 `aria-current="page"`（nav.js 切换时同步增删）、收起态（`.app.rail`）藏文字靠 `clip-path` + `position:absolute` 的 sr-only 写法而不是 `display:none`（否则按钮的可访问名一起没了），组名才用 `display:none` 藏、主题按钮在侧栏之外；`test_web_dom_contract` 另钉每页视图模式（单页页面不得含 `.master-detail`，只有会话/日程保留分栏；记忆页无 `memory-tab` / `#context-pane`，上下文侧栏页已移除、无 `data-context-live`）
[PASS] web_page          # 按页面的读模型（`tests/regression/test_web_page.py`，TestClient + 临时库）：侧栏十页 == 后端 `PAGES` == 前端 `PAGE_META`，`PAGE_RENDER` 共 10 个入口（上下文侧栏页已移除）；每页快照的键正好是该页渲染函数从 `d` 上取的键（不多给也不少给，少给就是白屏）；`/api/page/<name>` 未登录 401、未知页 404；`/api/shell` 一次往返里 `presence.status()` 只算一次并带 `runtime`/`env`（env 含版本、系统、Python、PID/主机名、内存/线程、磁盘、Web 监听、工具数与库结构版本，且不含费用字段）；按资源开的旧 GET（status/stats/sessions/messages/logs/memories/memories-search/tasks/tools/config/emojis/actors/system-prompt）逐个断言已不存在；`PAGE_LIVE` 只留 schedule/logs 两页，`poll.js` 直接按 `state.page` 取间隔，其余页面进出才拉；`PAGE_PARAMS` 里日志/记忆/日程各自读自己的控件，`PAGE_HOLD.persona` 挡住未保存时的自动重载；会话页只列真实会话（系统/全局 404），`sessions.js` 的 `setSessions` 会真正画出会话列表；归档接口 `/api/context/archive*` 保留（后端功能，UI 触发器随上下文页移除）
[PASS] single_source     # 面板这些数只有一份来源（`tests/regression/test_single_source.py`，TestClient + 真 ToolExecutor）：`kind_of` 把脏值收进区间（空与不认识的类别落到 `KIND_LABELS` 第一类）；`POST /api/memories` 落库前归一（`kind=瞎写` 400、模型脏类别落库是 `profile`，行里不再有 `importance`）；`PUT` 与整组 `DELETE` 的 400 文案 == 用 `KIND_LABELS` 拼的那句；记忆页快照带 `kinds`、不再带 `importance_min/max`；工具页与权限页的 `levels` 逐字节相等且 == `readers.level_contract()`（名字表、`max_level`、`locked_level`、`locked_name`）；人设页带 `max_chars`；日志不传 `lines` 时正好回 `LOG_LINES_DEFAULT` 行（造 460 行只给 400，传 `lines=50` 才给 50）；`memory_add` 发给模型的 schema `enum` 就是 `list(KIND_LABELS)`、且不再有 `importance` 参数；`admin_manage` 发给模型的等级说明含 `0 禁止` 与 `5 归属` 这两端、`min_level` 就是 `LEVEL_MAX`、`help` 给 `LEVEL_MAX+1` 档且那句「6 为永久锁」由 `LEVEL_LOCKED` / `LEVEL_LOCKED_NAME` 拼；**静态扫描**：`index.html` + `js/*.js` + `tool/admin/permissions.py` 去掉注释后不许再出现类别叫法、`L\d 档位名`、`locked_name`、字数上限、`★`、`lines:` 或 `p.limit`（注释里举例可以，所以先剥注释；已用注入样本反证过扫描不是空跑）
[PASS] web_theme         # 双主题的令牌契约（`tests/regression/test_web_theme.py`，离线）：颜色字面量只准出现在 `base.css`（`mask-image` 的 `#000` 是遮罩形状，放行）；每个 `var(--x)` 都在 `:root` 声明过，没有拼错名也没漏浅色覆盖；暗色定义的颜色令牌浅色必须覆盖——只由 `rgba(var(--*-ch), a)` 派生的豁免（通道一变淡底自己跟着变）；浅色七条信号通道全部比暗色更暗；`--live` 当字色落在 `--bg`/`--panel-2` 上 ≥4.5:1、白字压主按钮实底 ≥4.5:1，浅色墨色阶梯（faint/muted/ink-*）每档 ≥4.5:1；**淡底（.10 alpha，覆盖小牌 .09~.1、标签 .08、危险按钮 .07 那批）与日志暗格上的小字逐个反解**——两主题最差 4.72:1（浅色 `--faint` 直接压在日志暗格 / panel-2；平面改版后重算），这就是「通道只当底、字走 `--ink-*`」那条规则的量化版本；主题脚本的位置钉死：`theme.js` 在 `</head>` 内、样式表之后、body 之前，body 里不许再出现一次，`theme.js` 里不许抄颜色，`<meta name="color-scheme" content="dark light">` 必须在 head；字号契约：最小 `--fs-1` ≥14px、`base.css` 不含 `.small` 缩小工具类
[PASS] web_persona       # 提示词页（`tests/regression/test_web_persona.py`）：老 config 没有 `models.chat.system_prompt` 时加载即补空串（`set_by_path` 才写得进去）；留空/全空白 = 用代码里的内置默认，写进去后常驻的 PresenceManager 下一轮就换新人设（无需重启），`cfg.save()` 落盘重开仍在；`GET/POST /api/system-prompt` 未登录 401、回执含 `custom/default/effective/is_custom/max_chars`、清空保存回到内置默认、超过 20000 字 400；`models.chat.system_prompt` 不在设置白名单里，走 `POST /api/config` 会被记 `rejected`（人设只有一条写入路径）；内置提示词库：`page/persona` 快照带 `prompts`，按「对话上下文 / 记忆后台 / 识图」三组给全文，九段文案与 `ggbot/prompts/` 逐字同源（新消息头/日程状态头/相关记忆头/日程到点/占位纠正/归档提炼/取代判定/相似合并/识图描述；`tail_bridge` 尾部衔接已随按会话独立删除），识图条带 `is_custom/default`，没有 `POST /api/prompts` 写入口；前端接线：导航项写「提示词」/ `page-persona` / `prompt-lib` / `persona.js` 引用 / `PAGE_META` / 三个按钮都在，编辑框不带 `data-path`（通用设置保存碰不到它），`poll.js` 与 `PAGE_LIVE` 都不碰它（正在打字不会被 1s 轮询冲掉），有未保存改动时切页回来仍是原样，`renderPromptLib(d.prompts)` 与 `applyPersona(d.system_prompt)` 同在一个渲染入口
[PASS] temp_video_policy # 视频附件不下载 + temp 过期文件清理
[PASS] deploy_scripts    # 部署脚本离线回归（`tests/regression/test_deploy_scripts.py`，只用 bash 与临时目录，不碰服务器）：`deploy/*.sh` 与两个 unix 启动脚本 `bash -n` 通过且都是 LF；`render_unit` 把模板里写死的 `/root/GGBot` 换成传入的/当前项目根（`WorkingDirectory`/`ExecStart` 两处都换、不留旧路径、`LimitNOFILE` 不动），`apply_unit` 对同一目标第二次判定「已是最新」且不再 `daemon-reload`；`web_probe` 五种配置（缺失/关面板/自定义端口/无 web 段/坏 JSON）都按代码默认口径给出 `on|off 端口`；`bot_pids` 对认不出的项目根返回空且退出 0；`deploy/rsync-filter.txt` 逐条盯住 17 条排除（含 `*.db.bak-*`，`--reset-db` 的库备份不能被 `--delete` 顺手清了）与 2 条放行、不含 `#`/`;` 注释行、不碰 `config.example.json`，两行 `+` 排在 `- tool/emoji/**` 之前，并按「首个匹配生效」的口径算出表情目录四个 `.py` 加 `config.example.json` 到得了服务器、`index.json`/图片/`config.json`/`usage.json` 到不了（本机没有 rsync，匹配器在测试里现写一份）；workflow 用 `--filter="merge deploy/rsync-filter.txt"` 引用这份、不再有内联 heredoc、没有 `--delete-excluded`；三个启动脚本的探测模块名一致、与 `requirements.txt` 一一对应，并覆盖代码里所有直接 import 的第三方（例外两类：`pydantic` 由 fastapi 带装；AST 认出被 `try/except ImportError` 护住的可选增强，如 `playwright`——故意不进清单也没进探测，没装就降级）；unit 的 `ExecStart` 不带 `--log-level`；`deploy_server.sh` systemd 分支的现场是 `journalctl` 而 `stdout.log` 只在 nohup 分支 tail
```

> 未覆盖：QQ 真实收发（需机器人上线 + 群内实测）；富媒体的实发——`send_voice` 的 SILK 上传、`generate_image` 的产物、`send_emoji` 的表情图（需真实群；本地文件走 base64 直传）；**群全量事件只用 `msg_id`（不带 `event_id`）的被动回复是否真被平台受理**——官方文档写明该事件的 `id` 可用于被动回复，本机没有实测条件，判断依据是之前带上 `event_id` 时被拒（40034027）。若线上仍被拒，日志会有 `被动回复失败，降级主动发送: …`，消息照发不丢，只是白耗一次请求；真出现这种情况就看那条警告的返回码，把 `on_group_message_create` 的 `passive_ok` 改回 False 即可退回旧行为。**2026-11-09 起了这条已经有现场证据**：翻这几天的线上日志，105 条 `40034005 回复消息msg_id已过期` 后面紧跟一条 `被动回复失败，降级主动发送`，消息照发不丢——说明带 msg_id 的被动回复**确实被平台受理过**（不是每次都被拒，只是锚点过期）。不是受控实验，只是线上现场。到点任务的实发（需真实群 + 等一个到期时间）同样没测——尤其**真模型拿到 `【定时任务触发】` 那一轮到底会不会真去调 `fetch`/`kv_get`、汇报得像不像人话**，离线用例只钉住了链路走得通与状态落得对，措辞质量要上线后看那行 `任务到期跑完 #id（已汇报）` 与它上下文里的 LLM 行；周期项「跑一场滚下一场」在线上跨天滚动、停机一晚后那行 `任务跳过 N 场未跑`、以及 `bash` 在真服务器上的超时与脱敏，都只做了离线验证。记忆的取代判定用假 LLM 固定了四种回执（new/update/drop/retire）与各种畸形回执，**真模型判得准不准、embedding 服务这一轮是否还通、LLM 合并的综合质量**都要看线上日志那行 `记忆队列写入：新增 a · 改写 b · 不写 c · 作废 d` 与 `记忆合并（LLM）N→1`；本轮没有再打真实的 `/embeddings` 调用（会实际计费），向量路径由注入假向量的本地用例覆盖。

