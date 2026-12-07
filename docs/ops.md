# 运维与部署

> 返回 [文档中心](index.md) · [README](../README.md)。云服务器自动部署、日志与 Web 面板、CLI、回归验证与已知限制。
> 本机开发环境与测试契约见 [开发指南](development.md)；出问题按 [故障排除](troubleshooting.md) 查。

---

## 部署到云服务器（push 后自动更新）

`git push origin master` 之后，GitHub Actions 把代码同步到服务器、重启并做一次健康检查；密钥与运行时数据不在这条链路上。

**一次性准备（服务器上）**

```bash
sudo bash deploy/install_service.sh
```

**服务器上单独设权限**：成员等级只存在服务器的 SQLite `actors` 表里，没有配置侧引导。首次部署后要在面板「权限」页把自己置成 L5（归属），否则 `admin_manage`、`bash` 这些高门槛工具谁都不可达；不要从本机拷 `db/`——openid 是平台侧身份，拷过去可能对不上。`default_level` 默认 1，陌生人在未提级前拿不到 search / fetch / emoji / memory 这些 L2 工具。

这一步按本机项目目录渲染 `deploy/ggbot.service` 后写进 systemd（`Restart=on-failure`，掉线自动拉起）、enable（开机自启）、停掉仍在跑的 `main.py`（只停工作目录在本项目下的那些，同机别的同名进程不碰），并**删除 crontab 里的 `@reboot ... start.sh`**——两条启动路径并存时会抢 `db/.bot.lock` 单实例锁，谁后起谁进不去。此后日常只管 `systemctl status|restart ggbot`。项目不在 `/root/GGBot` 也不用手改 unit：两个部署脚本都先把模板里写死的 `/root/GGBot` 换成脚本自己 `cd` 出来的项目根，因此 `/etc` 里那份是**模板渲染后的结果**，`DEPLOY_SSH_PATH` 指的目录和 unit 里的目录天然一致。

unit 里有 `LimitNOFILE=65535`：systemd 拉起的服务 soft nofile 默认只有 1024，一个 SQLite 连接要占 `ggbot.db` + `-wal` 两个 fd，会话一多就顶满（面板 accept 报 `Errno 24`）。unit 归仓库管，`deploy_server.sh` 每次部署都会把渲染结果与 `/etc/systemd/system/ggbot.service` 比对，不一致才覆盖 + `daemon-reload`（一致就一句「已是最新」，不多余 reload），改完 push 即可，不用重跑 `install_service.sh`。

**仓库 Secrets**（Settings → Secrets and variables → Actions）

| Secret | 必填 | 说明 |
|---|---|---|
| `DEPLOY_SSH_KEY` | 是 | 部署专用 SSH **私钥**（只存 GitHub；公钥写进服务器 `authorized_keys`，建议单独生成、不要复用日常登录密钥） |
| `DEPLOY_SSH_HOST` | 是 | 服务器地址 |
| `DEPLOY_SSH_USER` | 否 | 登录用户，默认 `root` |
| `DEPLOY_SSH_PATH` | 否 | 项目目录，默认 `/root/GGBot`；unit 里的路径按服务器上代码实际落地的目录渲染，两边不用分别改 |
| `DEPLOY_SSH_PORT` | 否 | SSH 端口，默认 `22` |

**每次 push 做的事**（`.github/workflows/deploy.yml`，也可在 Actions 页手动触发）

1. `rsync -az --delete --filter="merge deploy/rsync-filter.txt"` 同步代码，同步清单只有**一份**：`deploy/rsync-filter.txt`（CI 与手工同步共用同一份；写的是 rsync 的 filter 规则语法，每行一条规则，`- 模式` 排除、`+ 模式` 放行；这份保持纯规则、不写注释，条目的理由写在下面而不是塞进清单）。排除项：`.git/ .github/ .venv/ __pycache__/ *.pyc config.json *.db *.db-wal *.db-shm *.db.bak-* *.bak-models-* .bot.lock temp/ tests/ tool/media/emoji/ tool/media/audio/ tool/web/search_usage.json`；表情目录那三条是「先放行两行、再排掉其余」。为什么必须排除：CI 的 checkout 里没有这些文件（`.gitignore` 挡掉了），而 `--delete` 会把"服务器有、源没有"的东西删掉——不排除就等于每次部署清一遍密钥、数据库和 `--reset-db` 生成的库备份。被排除的条目同时受 `--delete` 保护，所以服务器上的 `db/config.json`、数据库与备份、表情素材、日志都不受影响；默认参考音频 `tool/media/audio/voice_ref.wav` 由清单单独放行，会随代码一起更新，其它个人录音仍被 `- tool/media/audio/` 护住；当天的搜索计数（`tool/web/search_usage.json`）也不被本地那份覆盖——SearchPro 按次计费，"今天用了多少次"只有跑着它的那台机器知道。`tests/` 是离线回归套件，只在开发机跑，不上生产：它原来住在 `temp/` 里顺带被排除，搬出来之后要单独列一条，否则每次部署都把几十个测试脚本推上服务器。服务器原来手工放的 `start.sh` 会被删（systemd 接管后不再需要）。表情目录现在代码和素材同住一层，所以清单里 `+ tool/emoji/*.py`、`+ tool/emoji/config.example.json` 两行排在 `- tool/emoji/**` 之前，图片与 `index.json`、`vectors.json`、`usage.json`、那一份 `config.json` 全是这台机器的本地状态，仓库里的空索引对服务器没有意义（新机器首次扫描会自动建）。**这条顺序和这份清单的读法都只能照 rsync 自己的口径写，不能照 `.gitignore` 的直觉**：一是 rsync 取**首个**匹配生效（`.gitignore` 是最后一条说了算），`+` 写在 `- tool/emoji/**` 之后等于没写；二是这份不能用 `--exclude-from` 读——那种文件里 `!` 开头的放行行实测一条都不生效（rsync 3.2.7 的线上结果就是 `tool/emoji/` 同步成空壳、注册表从 16 个掉到 13 个）。这两点由 `tests/regression/test_deploy_scripts.py` 盯着：它按「首个匹配生效」把清单跑一遍，逐个核对表情目录的代码到不到得了服务器。`tool/media/emoji/` 是旧的素材目录，仍要排在清单里：分类重构后它不再是代码路径，但服务器上的图还在那里，迁移脚本跑之前一旦被 `--delete` 抹掉就真没了。手工同步（从本地推）用同一份清单：`rsync -az --delete --filter="merge deploy/rsync-filter.txt" ./ user@host:/path/GGBot/`。
2. （例外）换过工具分类目录或工具名时，先 SSH 跑一次 `bash deploy/migrate_tool_dirs.sh` 再重启：数据目录不在同步范围内，旧路径上的素材与配置不会自己搬到新分类下，漏跑一次对应工具就"未启用"。脚本按文件逐项搬、目标已存在只跳过不覆盖，可以重复跑，也会把 `config.json → levels` 里的旧工具名键改成新名字（旧键不改就是静默回到代码默认门槛）。
3. SSH 执行 `deploy/deploy_server.sh`（同一份逻辑也能手动在服务器上跑，systemd 托管时要 `sudo`）：先补 `.venv`（新服务器第一次部署、或系统升级掉 Python 导致旧 venv 软链接失效时 `python3 -m venv .venv`）→ `requirements.txt` 的 sha1 变了才 `pip install`（平时几毫秒跳过）→ 按项目目录渲染 unit 并与 `/etc/systemd/system/ggbot.service` 比对，不一致才覆盖 + `daemon-reload` → `systemctl restart ggbot`；这台机器没有 systemd 时退回 `start_linux.sh` 后台启动并提醒该接管（此时以普通用户跑也能干活，不会死在写不了 `/etc` 上）。
4. 探活看的是配置，不是固定端口：读 `db/config.json → web.enable / web.port`（配置还没生成或读不懂就按代码默认「面板开、11028」算），最多探测 30 秒。面板开着就 `curl` 它的首页，响应即打「面板端口 11028 响应正常，重启成功」；`web.enable=false` 是故意关的，那就改看服务还活着（systemd 用 `systemctl is-active`，nohup 用「工作目录等于本项目根的 `main.py` 进程」，不认领同机上别的同名进程）——以前一律探端口，关掉面板的部署每次都被判成失败。起不来就以非零退出（Actions 里直接红叉），并把现场打全：`systemctl status` + `journalctl -u ggbot.service -n 40`（systemd 下控制台输出在 journal 里，`temp/logs/stdout.log` 只是上一次 nohup 留下的旧文件，别再当现场）+ `tail -40 temp/logs/ggbot.log`。

**公网访问**：`web.host` 保持 `127.0.0.1` 时用 SSH 隧道看面板最省事；确实要公网直连，改 `web.host=0.0.0.0`、`web.token` 换强随机串，前面加 HTTPS 反向代理并设 `web.cookie_secure=true`（需要按 `X-Forwarded-For` 限流再置 `web.trust_proxy=true`）。QQ 侧只要求机器人能连上开放平台的 WebSocket，服务器不需要公网入站端口。

**换大版本、清空线上数据（"从零部署"）**：同步的排除清单既不会把运行产物推上去，也不会替你删掉它们，所以清空只能手工做（新版数据模型不做旧版迁移，旧库顶上新代码只会缺列报错）。顺序：`systemctl stop ggbot` → 整目录快照到**项目目录之外**（`tar czf /root/ggbot_backup_$(date +%Y%m%d-%H%M%S).tar.gz -C /root GGBot && chmod 600 ...`，里面有密钥，放在项目目录外才躲得过 `--delete` 与 temp 的 TTL）→ 删 `db/*.db*`、`db/config.json`、`db/.bot.lock`、`temp/`、`tool/kvdb/kv.db`（键值库是运行数据，跟主库同级，不在 `db/` 的通配里）、`tool/media/audio/`、`tool/media/generate/`、`tool/web/search_usage.json`、表情库里的运行产物（`tool/emoji/` 下的图片与 `index.json`/`vectors.json`/`usage.json`——这个目录现在代码和素材同级，只删素材，别整目录删掉）以及各 `tool/*/config.json` 与已删工具留下的目录壳 → 只把初始化配置推回去（`db/config.json` 与各 `tool/*/config.json`，**外加 `tool/media/audio/voice_ref.wav`**——参考音色属于初始化素材而不是运行产物，`send_voice` 的启用判定要同时看到 `api_key` 和这个文件真的存在，缺文件就整条工具在面板上显示"未启用"；表情素材、记忆、日志这些运行产物不推，表情库首次扫描自动建索引）→ `systemctl enable ggbot` 恢复开机自启 → push 触发 CI。起来以后核对：日志第一条是 `GGBot v<版本号> 启动`（版本号取自 `ggbot/__init__.py` 的 `__version__`，别照文档里的数字对），`工具就绪` 的各分类计数与代码一致，面板「工具」页没有"未启用"的条目（有就说明该工具的素材或配置没推全），`db/ggbot.db` 是刚建出来的空表，面板 `/api/*` 全 200。

> 密钥不进仓库、不进日志、不进本文：SSH 私钥只在 GitHub Secrets 与服务器上，服务器地址与凭据也不要写进任何被提交的文件。

---

## 日志与 Web 运维

- **日志文件**：只写 `temp/logs/ggbot.log`（RotatingFileHandler，5MB × 5 轮转；**追加写，跨重启保留**——`maxBytes > 0` 时标准库会把 `mode="w"` 强制改成 `"a"`，"每次启动清空"这个写法在这条路径上从来没有生效过，体积由轮转封顶在 5MB × 6 份；目录随 `storage.temp_dir` 自动创建；stderr 同时输出）。项目根目录不再产生 `botpy.log` / `logs/`——botpy 的文件 handler 已关闭（`bot_log=None, ext_handlers=False`）。格式 `时间 | 等级 | 会话 | 内容`——会话列统一为 `群聊#8825` / `私聊#5401` / `系统#0000`（`#` + openid 前 4 位），控制台、文件、Web 面板三处一致；DEBUG 只输出业务状态（入站 / 上下文 / LLM 请求 / 识图 / 工具 / 上下线），**同一信息只打一行**——正文、工具参数、图片描述各只在一条里出现，发出的正文只有一条 `发送: ` 行；第三方库（botpy / openai / httpx / httpcore2 / uvicorn 等）固定 WARNING，不打印连接与报文细节
- **身份标签**：`群聊#8825` / `私聊#5401` / `小明#5401` / `系统#0000`，`#` 后是 openid 前 4 位；只用于展示与按前缀定位，库里仍存完整 openid，旧 8 位标签与历史日志继续兼容，不需要迁移数据
- **一轮对话的日志形状**（前缀固定，扫一眼就能对齐）：
  - 启动先一条版本行（形如 `GGBot v3.3 启动`，版本号只在 `ggbot/__init__.py` 的 `__version__` 一处，面板与标签页同源注入，文档里的数字只是示例），随后八条就绪信息——`日志就绪`（相对路径 + 等级）/ `存储就绪`（相对路径）/ `记忆就绪`（模型 + 地址；未配置 embedding 时为 `关键词模式`）/ `LLM 就绪`（模型 + 地址）/ `识图就绪`（模型 + 地址；配置不全时为 `识图未启用`）/ `工具就绪`（数量 + 各分类计数）/ `Web 就绪`（地址）/ `Bot 就绪`（gateway）
  - 入站一条：`收到 [小明/5401] @=1: 哈哈 [图片 6ce72460]`（`@` 是这条有没有 @ 到本机器人，只用 `1` / `0`；无昵称时只剩 4 位 id；引用为 `[引用 被引内容] 正文`；富媒体标记用 8 位短标识，与 temp 落地文件 `1760000000000_6ce72460.png`（毫秒 + 同一段短标识）互相对上；同一条消息被 @事件与全量事件重复推送时只记一条；走被动还是主动由发送侧按当时还有没有可用的锚点决定，这里不重复）
  - 落地一条：`富媒体落地 image/1760000000000_6ce72460.png 168.7 KB`（语音带平台转写时另记一条 `语音已转写 8ebd2219: 帮我加两个表情`，正文同步替换为 `[语音]（…）`；平台没给转写才在落地行追加「平台未给转写，正文只保留标记」，此时不打转写行）
  - 识图两条、各司其职：`识图 deepseek-flash 请求 1402 | 输出 26 | 命中 - | 费用 ¥0.0032`（只有数字）+ `图片已识别 6ce72460: 一只橘猫趴在窗台上…`（描述全文只在这一行出现，超长显式补省略号）
  - 上下文一条：`上下文预算: 历史 40 / 1024 条 · 估算 5951 / 128000 tokens`（「历史」是本轮注入的历史消息条数，「估算」是整次请求的 tokens；预算只做观测，窗口按条数截断，不再按它压缩历史）
  - LLM 两条：`LLM 请求 5951 tokens (工具 329 | 历史 456 | 新增 215)` / `LLM 响应 11 tokens (命中 5504/5951 (92%) | 费用 ¥0.0045)`。请求总数取服务商返回的 `usage.prompt_tokens`，响应数是 `completion_tokens`；请求行括号里的工具/历史/新增三段来自本地估算，按比例缩放到服务商总数（三段之和 = 总数），便于看本轮新增占比；不再标第几次调用；服务商没返回 usage 时总数与三段一起加 `≈` 明确是估算；同一回合出现两条是工具往返的追加请求；命中率与费用按 `models.chat.pricing` 估算，未配单价显示 `-`
  - 工具一条（模型调用的工具，唯一形态）：`工具 send_emoji（admin=小明/5401(L2), query=笑死）`——只有**模型调用的工具**走这个形状：调用者（`admin=`）、等级与全部参数只出现在这一行（单值 120 字、整行 200 字截断；密钥都不是工具参数，不会进日志）。L3 及以上特权工具升 INFO，普通工具留在 DEBUG。异常各一条：`工具 admin_manage 拒绝: 需要 L5，当前 小明/5401(L2)` / `工具 xxx 不存在（模型编造的工具名）` / `工具 fetch 未成功: <错误>`；模型凭空调用一个注册表里没有的名字（例如旧的 `send_text`）也只留这一条 `不存在`，不会被执行
  - 发出正文一条：`发送: 在忙 稍后找你`——正文通道不是工具（住在 `ggbot/core/outbound.py`，也不暴露给模型），所以**不套工具格式**：实际发出的每条消息一行（正文带换行拆成多条时也是一条一行），INFO 级，不带 `admin=`（谁在说话看「收到」行与会话列就够了）。同一轮模型既调了工具又写了正文 → 先一条 `工具 …`、再一条 `发送: …`
  - 生图一条（只报数字，口径同识图行）：`生图 2K/16:9 1.4 MB（12.3s）`——档位、画幅、成品大小与等待时间都只在这一行，提示词看上一条工具调用行；成品送达另有一条 `发送图片: gen_….png`，失败只留 `生图失败: …`
  - 正文只出现一次：正常发出就是那条 `发送: ` 行，不再补"发送成功"确认行。只有出问题才另留痕——占位符拦截只报标记：`正文夹带占位符已剔除: [表情]（余文照常发送）` / `正文只有占位符，已拦截不发送: [表情]` / `发送未成功: <原因>`；模型把不接话写进正文时是一条普通 INFO：`正文只有沉默标志，按不接话结束本轮: [SILENCE]`（同轮带工具时改为 `正文只有沉默标志，本轮只发工具产物: …`，一次 LLM 请求里两条互斥、最多出现一条）；被动回复过期降级主动发送记一条 `被动回复失败，降级主动发送: …`；群聊 @ 成员若被平台拒收 markdown 会有一条 `群 markdown @ 消息被拒，退回普通文本: …`；富媒体仍是 `发送语音: …` 一条
  - 作息与归档：`在线窗口聚合 3 条，开始决策` / `离线积压 12 / 256 条（@或喊名可立刻唤醒）` / `离线积压已读 12 条（只读不回）` / `在线窗口超出上限 16，最旧 2 条只读不回` / `启动上线 预计在线 53s, 积压消息 0 / 256 条` / `自然上线 预计在线 53s, 积压消息 0 / 256 条` / `喊名上线 预计在线 60s, 积压消息 3 / 256 条` / `上线带上最后一条积压，交给在线窗口回复` / `下线 预计离线 438s（本周期收 4 条）`——**一个在线周期没收到任何消息时上下线都降到 DEBUG**（空转不占行），有过消息才留 INFO；`历史归档 64 条消息 → 记忆 新增 2 · 改写 1 · 作废 0`（每批一条，写入走取代判定所以三个数分开报）；遗忘扫描只在真删了东西时打一行 `记忆遗忘 到期 1 · 淡出 0 · 超限 0 · 合并 0（共 0 条）`
  - 任务一条（到点跑的是完整回合，所以这行是**巡检**记的账；模型那一轮里的 LLM / 工具 / `发送: ` 行照常各自成行）：一次性项写 `任务到期跑完 #12（已汇报）`，没汇报就是 `…，没什么可说`；周期项每跑一场带上场次与下一场 `任务到期跑完 #12 第 3 场（每天，下一场 2026-11-01 08:00 星期日，已汇报）`，排满场次收尾时补一句 `，已排满`（INFO，会话列就是该任务所在会话）；停机期间错过的一次性项记 `任务过期未跑（错过 3600s，宽限 300s）#4: 迟到的指令`（WARNING，连模型都不问），周期项改成 `任务跳过 6 场未跑（错过 432000s，宽限 300s）#8: 每周体检`（只跳过没赶上的那几场，整条继续往后排、不消耗场数）；回合开不起来（频控拦住）降到 DEBUG `任务 #12 被拦（主动消息每分钟上限），下一轮再试`，这一条留在库里不记失败；跑崩了按次数记 `任务 #12 失败 1/5 次（模型请求或工具报错（详情见日志）），下一轮再试`，到上限换 `任务 #12 连着失败 5 次，已停（…）`（创建者被降为禁止时原因是「创建者权限已降为禁止」，这条同样停掉）；巡检本身出错只留 `任务巡检失败: …`，循环不停；历史清理一条 `任务清理 保留 30 天 · 到期删 2 · 超限删 0（共 8 条）`（启动跑一次，之后每 `sweep_interval_sec` 一次，没删东西也打这一行）
  - 会话列跟到调用方：LLM 请求/响应、识图、工具、发送、决策、作息与任务巡检都显式带 `session=`，所以同一轮的所有行都落在 `群聊#8825` / `私聊#5401` 上；只有纯进程事件（入群、消息审核、Temp 清理）留在 `系统#0000`
- **等级控制**：`db/config.json → web.log_level`（**默认 DEBUG**——代码兜底、`config.example.json` 与两份实际配置都是 DEBUG；面板保存设置即时热切换）。日志页的等级下拉与 `page/logs` 的 `level` 默认同为 `DEBUG`（=全部）：文件里写了、界面又默认筛掉，等于还是看不到。`start_windows.bat` / `start_linux.sh` / `start_mac.command` 仍带 `--log-level DEBUG`（启动参数会盖掉配置，只在手工起脚本时生效），直接 `python main.py` 与 systemd 服务都不带这个参数，等级只按 `web.log_level` 走——**线上想改成 INFO 就在面板「日志等级」里切，保存即生效**，别往 unit 的 `ExecStart` 里加参数（unit 一旦钉死 `--log-level`，面板选了也没用，日志页筛不出来看起来就像筛选坏了）；DEBUG 只放业务行，第三方库（botpy / openai / httpx / uvicorn 等）固定 WARNING；项目不使用环境变量（Web 面板开关：`web.enable`）
- **Web 面板**：「值班中控台」基调——主色就是机器人的在线色，**平面低饱和**（表面一律实底 + 1px 描边，不用渐变、点阵背板、辉光与持续动画）+ 响应式，**深浅两套主题可切**（顶栏右侧那颗按钮，没手动按过时跟随系统、按过就以选的为准，存 localStorage；手机地址栏底色跟着 `--bg` 现读）；离线时仪表盘值班带左侧那根状态条转成中性灰，不用读文字就知道它不在岗。桌面端侧栏可折叠为图标栏（78px，状态记忆在 localStorage；≤900px 改为抽屉），侧栏品牌位显示版本号、底部只留状态点与当前对话模型（在线会话 / 待处理这两个读数只在顶栏胶囊与仪表盘出现，侧栏不再抄第三遍）；单卡页（记忆 / 表情包 / 日志 / 日程）的卡头不再重复页名，那一行读数就是它的头；仪表盘顶部是一条通栏「值班带」：左边状态（信号点 + 在线/离线 + 下一次事件），中间画这一轮名义窗口走到哪（标注写窗口长度，续期推后的时长只进标注不进轨道），右边大字号倒计时（不足 1 分钟报秒、1 小时内 `分:秒`、更长 `时:分`），下方 5 格指标是一条分栏读数带（flex 回流，末行拉伸填满、不留空轨道；每格只有标签 + 数字，不再挂「当前活跃 / 离线消息」这类把标签复述一遍的小注；不挂信号色——信号色只说「在线」这一件事，而这些读数既不是在线也不是失败，以前那根按顺序轮流上色的彩条说的全是假话），下方「本次启动」分「调用」（收发消息、工具 / LLM / 识图）与「开销」（Tokens 合计、输入/输出合一格、缓存命中率、按 `models.chat.pricing` 估算的费用）两组，进程内累计、重启归零，并排「运行环境」卡（对话与识图模型 + 服务商域名、记忆检索模式（向量 / 关键词）与向量模型、日志等级与日志路径、db / temp 相对路径；只读摘要，不含密钥）；会话状态表把上线事件折进状态格、新增「待处理」列，长表偶数行压一层极淡底色（几十行的表能横向扫读、不串行）；会话改为左右分栏（左列表支持筛选与待处理角标、滚动位置保持；右侧默认是**全局时间线**——跨会话合并的历史 + 全局游标读数（游标 / 游标之后条数 / 历史窗口 / 消息总量），顶部「整理进记忆」把游标之后的全部历史提炼进长期记忆、消息本身保留（走满窗归档同一条路径，但不受一次消化量上限约束，`archive_enabled=false` 也照做），中途某批失败就返回 409、游标停在失败处；点某个会话切到它的原始记录，详情含消息 / 待处理 / 当前作息与消息气泡，另有「最近出站」列出该会话最近 10 次发送尝试——被动回复 / 主动发送 / 降级主动 + 「已送达」或被拒原因，读的是 `sends` 表而不是日志；「清空消息」只删该会话的消息、锚点与出站记录，全局时间线里的其它会话不受影响；「删除会话」删掉会话行、消息、锚点、出站回执与**它的日程**，长期记忆保留，下次来消息会重新建立会话）；表情包页为素材网格（缩略图 + 描述，可改描述、删除、直接把图片文件传进库；未配 embedding 时按文件名与描述的字面重合度匹配）；日志为等宽控制台（吸顶表头 + 斑马纹，等级 / 会话 / 内容四列，警告与错误行带底色，自动跟随最新日志；手机端表头隐藏、时间/等级/会话一行、内容另起一行），筛选口径见下条；**日程（`schedules` 表的卡片列表：上半是今天的时间线（`plan` 块，只记录不唤醒；当前时段整行暖色高亮，不挂「此刻」小标签），下半在排的按「已经过点 / 今天触发 / 这周之内 / 以后」分堆，已完成的收进「历史」一堆；标题下面一行写全局口径（在排 N · 今天 · 逾期 · 周期 · 历史条数），可按状态（含「已失败」）/会话筛、搜正文与谁排的，一次载 50 条、「载入更多」是把窗口撑大而不是翻页（偏移量翻页在每秒轮询里会把同一行重复画两遍）；每行给钟点 + 「还有多久 / 过点多久」、周期徽标（`每天 已跑 3` / `每周 2/8`）、会话徽标、谁排的、编号与状态，停掉的（`failed`）补一行失败次数与原因，落定的补一行「落定 <时间>」；每行只留「删除」，工具栏另有「清理历史」（按状态/会话/时间批量删，只碰终态）与「按保留期清理」；**不给新建**：排日程仍然只在对话里，面板再长一套时间输入就是第二个 `when` 解析）**；**记忆（工具栏分「查」「写」两条带，行首标出用途；列表是一张平铺台账：每行重要度★ + 保留分 + 相关度、命中次数与安静天数、到期日（已过打徽标），不显示类别/归属也不按人分组，检索模式下按分数平铺；顶部两条口径直接写在标题里——整库上限 / 事件多少天不用就淡出；**用到 80% 起在标题下挂一条临界提示**：`上限用量 used / cap（百分比）`，有到期或淡出的补一句「另有 N 条到期或淡出，扫描时先腾掉」，有超限的补「超限 N 条待清理」，行尾直接给「立即遗忘扫描」按钮，工具栏另有「合并相似」（先预览自动识别的相似组，确认后合并）；读数走的是遗忘扫描的同一条口径（`countable` 已扣掉到期与淡出），所以这里说的「快到顶」不会是个假警报——**只出现在记忆页**，仪表盘那个数字没有上下文，说「快满了」没人知道在说什么；写入一行带「关于谁 / 类别 / 到期日 / 重要度」，编辑弹窗改同样这几项（到期日留空 = 不过期）；「立即遗忘扫描」按钮二次确认后返回「到期 a · 淡出 b · 超限 c · 合并 d（剩 N 条）」；面板的浏览与检索都不记命中——看一眼不该算想起来过）**、**权限（最近发言者与已登记成员的等级下拉、全部 Tool 的调用门槛下拉；档位名与上下限读的是后端那份 `levels`，最高一档显示成契约里的 `locked_name`（当前叫「永久锁」），另有「默认 L n」调整标记）**、工具（按分类列出全部 Tool 与门槛，可启停，门槛徽标显示等级名（如 `L4 心腹`）、标记与代码默认不一致的门槛；发正文的通道不是 Tool，不在这一页）、**人设（整页一块编辑器，读写 `models.chat.system_prompt`：打开时显示当前生效的那份——没自定义就是内置默认，徽标写「内置默认」，改了徽标变「自定义」；「填入内置默认」把代码里那段灌进编辑框，清空保存同样回到内置默认；字数实时统计、超过这一页带来的 `max_chars`（后端 `SYSTEM_PROMPT_MAX_CHARS`，当前 2 万字）变红并拒绝保存，页脚提示这段是缓存前缀、改一次会让前缀失效一次；这页不吃每秒轮询，编辑框里有未保存的改动时切走再回来也不会被后端值冲掉，想丢弃改动点「重载」）**、设置分组（模型接入 / chat 请求 / 识图行为 / 费用单价 / 在线作息 / 回复节奏 / 上下文与积压 / 日志；「模型接入」卡片分别编辑 chat / aux / vision / embedding 四个角色的 provider、base_url、model 与 api_key，api_key 走专用写接口、只写不读，保存后只回 `***`，连接参数需重启；其余字段是白名单热更新并写回 config.json——这份名单在 `ggbot/core/config.py → ALLOWED_SETTINGS`，面板与 CLI 问的是同一份，校验/转换走 `Config.apply_setting`；常驻对象都是每次现读配置，保存即生效；仍需重启的 `models.vision.timeout_sec` 在字段标签后挂了「需重启」徽标；`api_key` / `base_url` / `web.token` 等凭据路径不在通用白名单（模型连接字段只走 `POST /api/models`）；同行卡片等高，短卡不再留一块页面底色）；侧栏共 10 页分四组：**现场**（仪表盘 / 日志，看它现在在干什么）、**对话**（会话 / 日程，跟人打交道的事）、**知识**（记忆 / 表情 / 人设，它脑子里的东西）、**配置**（设置 / 权限 / 工具，改行为的开关）——分组名靠 `role="group"` 念给读屏，当前页挂 `aria-current="page"`；刷新只剩两种节奏：外壳读数每秒一次（倒计时要走着看），当前页按自己的节奏（仪表盘与日程 5 秒、日志 1 秒且要勾着日志页的「自动」，其余页面进出才拉一次），不再不管停在哪一页都每秒打三个请求；标签页隐藏时两条定时器都不跑。**前端没有打包步骤**：`static/index.html` 逐个引用 `css/` 6 个样式表与 `js/` 20 个经典脚本（项目图标只有一份 `img/ggbot.png`，favicon、登录页品牌标、侧栏品牌标共用，白底已抠掉，深浅两套主题上都不带一块方底），加载顺序就是原来单个 `app.js` / `style.css` 的行序（`js/events.js` 必须最后、`css/responsive.css` 必须最后；`js/theme.js` 只能排在样式表之后、`</head>` 之前——CSP 是 `script-src 'self'`，内联脚本进不来，想让首帧就是对的色只能靠一个外链文件抢在 body 之前跑，放进 body 就是每次刷新先黑一下），改哪一页只碰哪一个文件。**样式只有两套尺子**：`base.css` 的九档字号 `--fs-1..9`（11/12/13/14/15/17/22/28/40px）与七档间距 `--s-1..7`（4 的倍数），新规则从阶梯里取值，别再写 13.5px、10.5px 这种「差半档」的字面值——以前 111 条字号声明冒出 21 个值，六档挤在 2.5px 里，整页看着哪儿都没对齐；唯一保留的字面字号是手机输入框的 16px（低于它 iOS 一聚焦就放大页面），控件高度（36/30/44px）也不进阶梯，那是点击区不是节奏。**颜色只有一个来源**：`base.css` 的 `:root` 定暗色，`:root[data-theme="light"]` 是唯一的反转（表面压白、墨色压暗、七条信号通道整体变深），另外五张样式表里一个十六进制都不许出现；信号色是 `--*-ch` 通道 + alpha，淡底与描边全从同一个值算——但**通道只当底用**，压在同色 .07~.1 淡底上的小字必须走比它深一档的 `--ink-*`（`#2ee6a8` 那种荧光值落在白底上只有 1.6:1，当正文色根本读不出来）。整套契约由 `tests/regression/test_web_theme.py` 离线钉住：令牌有没有漏名或拼错、暗色定义的颜色浅色是否全部覆盖、两主题的墨色与淡底读数是否都过 4.5:1
- **面板不留第二份手写数**：页面上凡是「后端说了算」的量，都由那一页的回包带下来，前端只渲染不算第二遍——类别有哪几种、叫什么（`kinds`）、重要度几星到几星（`importance_min/max`）、等级每档叫什么、上限到哪一档、最高档叫什么（`levels`）、人设最长多少字（`max_chars`）、日志一次读几行（后端默认，前端不传 `lines`）。主人是 Python 侧那一份：`ggbot/llm/memory.py`（kind/importance）、`ggbot/core/auth.py`（等级）、`ggbot/core/config.py`（字数上限与白名单）、`ggbot/web/readers.py`（各页窗口）。这样后端改了口径而面板没跟上，表现是**下拉空了、徽标空了**这种一眼可见的问题，而不是界面继续显示一份过期的数。反向也一样：面板不许把这些值写回 options（`index.html` 里的类别/★下拉是空的），`tests/regression/test_single_source.py` 会扫 `index.html` + `js/*.js`（去注释）里是否重新出现手写的类别叫法、等级名、字数上限、★ 串或页面窗口行数
- **日志筛选口径**（面板与 `tail_log` 一致）：等级下拉是**门槛**不是等值——选 `INFO 及以上` 得到 INFO / WARNING / ERROR / CRITICAL，选 `DEBUG` 得到全部（含没有等级列的堆栈续行，续行继承上一条的等级，否则选了 WARNING 就只剩报错第一行）；会话与内容筛选**先筛后截**——先按等级扫整份日志、再按关键词/会话筛，最后才取最近 N 行，所以 3000 行 DEBUG 噪声之前的那条 WARNING 也搜得到（旧实现是先截 400 行再筛，等于只能在很窄的窗口里搜，看起来就像筛选失效）；匹配忽略大小写；回执 `total` 是命中总数、`logs` 只回最近 N 行，面板据此显示「命中 X 条，显示最近 N 条」
- **运维 CLI**：`python -m ggbot.cli stats|sessions|context|clear|reset-chat|memory|schedule ...`，可直接查看统计、导出会话上下文（消息按 `reply_state` 标出 `[待处理]` / `[回复失败]` / `[没接话]`，末尾附最近 5 条出站回执）、清空单个会话（含该会话的锚点与出站记录）、看/检索/写入/编辑/删除记忆、整组清理（`memory purge`）与遗忘扫描（`memory sweep`）（`--yes` 跳过确认）；日程一组：`schedule list [--status all] [--session 群1A2B3C4D] [--q 交稿] [--limit 50]`（含周期、已跑场次、距今多久、失败次数与原因）、`schedule show 12`（全部字段）、`schedule cancel 12`（周期项是整条停下）、`schedule delete 12`（物理删一行）、`schedule purge --status done|--session X|--before-days 30`（只碰终态，`--status pending` 直接拒绝）、`schedule sweep`（按保留天数与整表上限清历史）。**CLI 也不排新日程，也没有改期**：`when`/`repeat` 的解析只有 `tool/schedule/_rule.py` 一份，新建只在对话里、改期只在面板，不在运维侧再写第三套
- **API**：**读只剩两条路**（面板按页面重排过一次，一个控件一份接口那套已删）。
  - `GET /api/shell` → `{status, stats}`：顶栏、侧栏、仪表盘的实时读数。在线态在这里**只算一次**——以前 `/api/status` 与 `/api/stats` 各自跑一遍 `presence.status()`，面板每秒打两次卡，两份读数还可能对不上；`stats` 里带着 `runtime`（进程内累计）与 `env`（模型 / 检索模式 / 日志等级 / db 与 temp 相对路径摘要，不含任何密钥）。
  - `GET /api/page/{name}` → 后端 `PAGES` 表决定这一页要读哪几份数据，一次往返聚成一份回包；`name` ∈ `dash` / `logs` / `sessions` / `schedule` / `memory` / `emojis` / `persona` / `settings` / `permissions` / `tools`，回包键名就是前端渲染入口的键名（`sessions` / `timeline` / `recent` / `logs` / `schedules` / `memories` / `emojis` / `system_prompt` / `settings` / `permissions` / `tools`），会话清单与工具清单是几页共用的具名数据集，`timeline` 是「会话」页右侧的全局时间线快照（items / cursor / unarchived / total / window），表里没有的名字返回 404。**页面上的筛选控件就是这一页请求的 query**（日志 `level&session&q`、记忆 `q`、日程 `status&session_id&q&limit&offset`；记忆的 `subject` / `kind` / `k` 仍留在接口上给 CLI 与 curl 用），轮询、切页、刷新按钮读的是同一份参数，不存在两套筛法。窗口大小不由前端报数：日志一次几行、记忆一次几条都听后端默认（`LOG_LINES_DEFAULT` = 400、记忆 200），`lines` / `limit` 这个 query 还在接口上，但面板不发它——留着是给直接用 curl 查的人的。细节：`logs` 的 `level` 是门槛、`session`/`q` 在全量日志里先筛后截（见上条口径），回执 `logs`（最多 `lines` 行，上限 2000）+ `total`（命中总数）；`tasks` 默认只列 `pending` 且按到期时间从近到远，回执 `items`（每行带后端算好的 `rule_label`）+ `total`（与 `items` **同一份筛选条件**的行数）+ `offset` + `stats`（**全会话**口径：各状态条数（含 `failed`）+ 待触发里的逾期/今天/周期，不跟着筛选变）+ `limits`（把 `tool/schedule/config.json` 的上限透给面板写口径）；`memories` 回执 `items`（每条带保留分/安静天数/是否已过）+ `total` + `limits`（整库上限/淡出天数）+ `kinds` / `importance_min` / `importance_max`（记忆这一层的契约，面板的徽章与 ★ 数从它生成）+ `usage`（整库容量读数，口径同遗忘扫描、已扣掉到期与淡出）+ `searched`（带 `q` 时走语义检索且**不记命中**，前端据此改成按分数平铺）；`settings` 就是原来的 `config`：密钥脱敏 + `allowed`（白名单）+ `restart`（仍需重启的键，面板据此挂徽标）；`tools` 的 `config` 同样脱敏，工具页与权限页共用这一份，并且**两页都带同一份 `levels`**（等级名字表 + 上下限 + 最高档的叫法，工具页可能先于权限页打开，所以谁都得自己带）。
  - 详情类读：`GET /api/sessions/{sid}/messages`（该会话消息 + 最近 10 条 `sends` 出站回执；`DELETE /api/sessions/{sid}/context` 清空时连该会话的锚点与出站记录一起删）。全局时间线：`POST /api/context/archive` 把全局游标之后的全部历史转记忆（回 `batches/messages/written/updated/retired/cursor`；消息保留、只推进游标，失败 409 且游标停在失败处）；`DELETE /api/sessions/{sid}` 删会话（回 `messages/schedules`，记忆保留；先 `presence.forget_session` 丢弃运行态，未知会话 404）。
  - **写（连同登录那一组）一律按资源走**，改完前端 `reloadPage()` 把这一页重新拉回来，不在前端自己拼「该刷哪几块」：登录 `POST /api/login`（HttpOnly Cookie，失败限流 8 次/60s）、`GET /api/auth`、`POST /api/logout`；`POST /api/config`（`[{"path": "a.b.c", "value": x}]` 批量，白名单 + 类型校验；越权、类型不符、config.json 里没有该键的都算拒绝，回执里给 `updated` / `rejected`，不静默丢弃）、`POST /api/models`（`{"chat": {"base_url": …, "model": …, "api_key": …}, "aux": {…}, "vision": {…}, "embedding": {…}}`；只认 `MODEL_FIELDS` 里的连接字段，未知字段进 `rejected`；`api_key` 传 `""` / `"***"` 表示保持原值、`clear_api_key=true` 才清空，回执只给脱敏后的 config 与 `restart_required`）、`POST /api/system-prompt`（写 `models.chat.system_prompt`，读在 `page/persona`，回执同时给代码里的内置默认与当前生效那份；超过 20000 字返回 400，存空串 = 回到内置默认。这个键刻意**不**在 `POST /api/config` 的白名单里——人设只有一条写入路径，也不会被设置页的批量保存顺带改掉）、`POST /api/actors`（成员等级 0–5）、`POST /api/tools/{name}/level`（门槛 1–6）、`POST /api/tools/{name}/toggle`（共享配置的 Tool 返回 400）；任务 `POST /api/schedules/{id}/cancel`（把 `pending` 行置 `cancelled`，非 pending 返回 400、查不到 404）、`PUT /api/schedules/{id}`（改 `due_ts` / `content`：正文非空且不超 `max_content_chars`、时间得是将来且不超 `max_days`，`pending` 与 `failed` 改得了——失败停掉的改一次就是重新排上，`fail_count` 清零；其余终态返回 400；校验通过后落库前那行刚好被巡检跑掉 → 409）、`DELETE /api/schedules/{id}`（物理删一行，404）、`DELETE /api/schedules?status&session_id&before_days`（批量清历史，SQL 里就只碰终态：条件全空或 `status=pending` 返回 400）、`POST /api/schedules/sweep`（按保留天数与整表上限清历史，回执 `aged` / `over` / `total` / `keep_days`；日程工具没挂载时改与清理返回 503，列表照样能看）；记忆 `POST /api/memories`（走取代判定写入，回执 written/updated/dropped/retired）、`POST /api/memories/similar`（自动识别相似分组，只预览不写库）、`POST /api/memories/merge-similar`（按同样口径合并正文并删掉其余条目）、`PUT /api/memories/{id}`（改内容会重新向量化；`kind` 只认 profile/event，空 body 400，条目不存在 404）、`POST /api/memories/sweep`（遗忘扫描，含合并）、`DELETE /api/memories?subject&kind&session_id`（整组删，三条件全空 400；面板不发这个接口，`subject/kind` 留给 CLI，`session_id` 留给调试）、`DELETE /api/memories/{id}`；表情素材 `POST /api/emojis/import`、`PUT /emoji/{rel}`、`DELETE /emoji/{rel}`（列表在 `page/emojis`，`force=1` 是「刷新」按钮要立刻看到刚丢进目录的图）。
  - 其它：`GET /` 返回 `index.html` 并把 `{{VERSION}}` 换成 `ggbot.__version__`（前端仍可独立热改，版本号不留第二份）；`GET /media/{exp}/{sig}/{rel}` 为 QQ 提供签名媒体，不参与 Cookie 鉴权。旧的 `/ws` 推送已删——面板只走 `/api/shell`，留着一条没人连的推送等于留着第二套在线态算法
- **安全**：Cookie 鉴权（常量时间比较）、按 IP 的 API 限流（240 次/10s，超限 429 + Retry-After）、登录失败 8 次/60s 后 429、跨站写请求拦截、CSP / X-Frame-Options DENY / nosniff / no-store，FastAPI 文档端点关闭；**门禁挂在 router 上而不是每个接口里**——除登录那一组之外，`readers` / `resources` / `settings` 三张都是 `guards.protected_router()` 带的依赖，新写一个接口不用再自己调一次鉴权也就没法漏调（副作用是没登录的畸形请求先被 401 拦下，不再先报 422）；缓存口径分开——`/` 与 `/api/*` 一律 `no-store`，`/static/*` 用 `no-cache` 带 ETag 回源校验（前端是「改完刷新就生效」的设计，不能让浏览器抱着旧 JS 跑新页面，没改动照样 304）；公网部署建议再加 HTTPS 反向代理、设 `web.cookie_secure=true`，反代后置 `web.trust_proxy=true` 以按 `X-Forwarded-For` 首地址限流

---

## 运维 CLI

```powershell
.\.venv\Scripts\python.exe -m ggbot.cli stats            # 会话/消息/待处理/记忆统计
.\.venv\Scripts\python.exe -m ggbot.cli sessions         # 会话列表（标签 / 消息数 / 最后活动）
.\.venv\Scripts\python.exe -m ggbot.cli context 群聊#8825 --limit 50  # 导出某会话上下文
.\.venv\Scripts\python.exe -m ggbot.cli clear 群聊#8825 --yes          # 只清该会话消息
.\.venv\Scripts\python.exe -m ggbot.cli memory list --subject 小明      # 列出记忆（含类别、归属、重要度、保留分、命中、安静天数、到期）
.\.venv\Scripts\python.exe -m ggbot.cli memory search "谁喜欢喝咖啡" --k 5  # 整本台账，不分会话
.\.venv\Scripts\python.exe -m ggbot.cli memory add "小明周五前要交稿" --kind event --subject "小明#5401" --expires-days 5
.\.venv\Scripts\python.exe -m ggbot.cli memory edit <id> --kind profile --expires 2026-11-20   # --expires 传空串取消到期
.\.venv\Scripts\python.exe -m ggbot.cli memory delete <id> --yes
.\.venv\Scripts\python.exe -m ggbot.cli memory purge --subject 小明 --yes                     # 整组删（--subject / --kind / --session 至少给一个）
.\.venv\Scripts\python.exe -m ggbot.cli memory sweep                                          # 遗忘扫描；合并阈值默认按条数自动放宽，--threshold 可覆盖
```

重置数据库（非 CLI，属启动参数）：`.\.venv\Scripts\python.exe main.py --reset-db` 先备份再清空全部业务数据；`--reset-chat` 只清聊天数据、保留记忆。

> **启动不做迁移**：开库只做一件事——`executescript(SCHEMA)` 建缺失的表/索引。除了下面这条一次性迁移，别把 v2 的库直接指给 v3：要么用 `--reset-db` 重建，要么让它继续留在 v2。
>
> **记忆身份迁移（一次性）**：v4.0 起 `memories` 多了 `subject_id/source_session/source_msg_id/scope`。旧线上库先停服务，再跑
> `python deploy/migrate_memory_identity.py --db db/ggbot.db`：它会用 SQLite backup API 备份、补列/索引、把 `昵称#id` 反查成唯一 openid；有歧义的不合并并写 JSON 清单。脚本带 meta 标记，默认只跑一次，不接启动路径。

会话参数支持完整 id（`group:xxx` / `c2c:xxx`）、4 位标签（`群聊#8825` / `私聊#5401`）或 openid 前缀。

---

## 验证

离线回归跑 `.\.venv\Scripts\python.exe tests\run_regression.py`（Linux/macOS 用 `.venv/bin/python`；自动发现 `tests/regression/test_*.py`，全绿时末尾打 `PASS=<n> FAIL=0`，数字就是脚本数，不用跟文档对表）。用例契约（单例 120 秒超时、只认退出码与 `[FAIL]`）见 [开发指南](development.md)。

浏览器冒烟需要先装 Playwright 与 Chromium（脚本自己起临时库和本机 uvicorn，不碰线上数据）：

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe tests\e2e\test_web_smoke.py
```

覆盖登录 → 全局时间线首屏与「载入更早」→ 关键词筛选 → 附件图片解码 → 390px 手机断点下侧栏 / 列表 / 详情三级钻取（列表与详情互斥、返回列表）→ 会话详情翻页 → 无页面 JS 报错。CI 的 `test.yml` 会单独跑这一项。

---

## 已知限制

- qq-botpy 1.2.1（2024-03 停更）但内置新鉴权（appId+clientSecret → access_token 自动缓存刷新），实测可用
- `send_voice` 产出 wav 后由 `pysilk` 转成 24kHz silk 再发送；QQ 语音富媒体只接受 silk
- 表情包以图片富媒体发送（非 QQ 商城表情）；本地素材走 base64 直传，不需要公网地址
- 工具目录 `tool/*/config.json` 含第三方密钥/授权码，已在 `.gitignore` 中排除；首次运行会按 `config.example.json`/代码默认值自动生成，无需手工创建
- 联网搜索特化为腾讯元宝搜索（SearchPro，`POST https://api.wsa.cloud.tencent.com/SearchPro`，标准库直连、无 SDK）：`api_key` 没填 = `search` 不下发（口径同语音克隆/生图），`fetch` 不受影响。按次计费，所以 `max_search_per_day`（默认 50）在请求发出前就拦下，计数写在 `tool/web/search_usage.json` 里、跨天归零、发版重启不清零。搜索质量仍受收录情况限制：结果与关键词字面重合度过低时挂 `note` 提醒模型换词或直说不确定，代码不能替它保证搜得到
- 抓不到只回拦截页的站点：按 IP 段拦的 WAF（实测阿里云 WAF 对机房 IP 的 TapTap 一律回 405）不是客户端能解决的，HTTP 和 headless 浏览器都进不去，长相无关，只有换出口 IP，代码不做绕过。这种情况下 `search` 的摘录还能用，但引擎什么时候爬的没人说，所以抓正文失败时会把「只有旧快照，别当成现在的数据」写进 `content_error`
- 一轮里的工具动作不进下一轮历史：`messages` 表只存发出去的消息（含代发的正文）与用户消息，`search` / `memory_search` 这类中间结果只在当轮请求里存在，下一轮模型看不到自己查过什么；要跨轮记住就让它写进正文或主动 `memory_add`
- 日程的触发精度就是 `scan_interval_sec`（默认 15s）；停机期间错过的按 `miss_grace_sec` 处置——一次性项作废不补跑，周期项只跳过没赶上的那几场、整条继续往后排。日程行存在 `schedules` 表里，`--reset-chat` 只清 messages + sessions + 出站记账（已排好的日程**仍在**，要停得在对话里 `schedule_del` 或在面板点「删除」），`--reset-db` 删整个库文件时才一起没了；面板「日程」页能看、能删除与清理历史，但**排新日程与设周期仍然只能在对话里说**
- 自动部署只在 Linux + systemd 这条路上验证过：unit 模板里写死的 `/root/GGBot` 会在装/部署时换成本机项目根，所以换目录不用改 unit，但 `DEPLOY_SSH_PATH` 得指对（渲染取的就是代码实际落地的那个目录）；`rsync --delete` 只保住在 `deploy/rsync-filter.txt` 里的运行时数据，服务器上手工放的其他文件会被清掉
- 部署脚本没有真实的服务器可测：`tests/regression/test_deploy_scripts.py` 只验到语法、unit 渲染与比对、探活口径、排除清单和探测一致性这些离线可用的部分；`systemctl`/`journalctl`/`crontab` 的行为要真机跑一次才算
- Web 面板为单令牌 + HttpOnly Cookie 鉴权，并带登录失败与每 IP API 限流；适合本机/内网。公网暴露请加 HTTPS 反向代理、设 `web.cookie_secure=true`，置 `web.trust_proxy=true` 后才能按 `X-Forwarded-For` 识别真实客户端 IP

---

## 相关文档

- 字段与行为：[参考手册](reference.md)
- 本机开发与测试契约：[开发指南](development.md)
- 面板页面与 API：[Web 面板](web-panel.md)
- 症状排查：[故障排除](troubleshooting.md)
- 文档总入口：[文档中心](index.md)
