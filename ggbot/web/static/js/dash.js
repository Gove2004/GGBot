"use strict";

/* ================= 状态 / 统计 ================= */
/* 本轮窗口：倒计时的三种读数——秒、分:秒、时:分 */
function remainText(sec) {
  const n = Math.max(0, Math.round(Number(sec) || 0));
  const p = (x) => String(x).padStart(2, "0");
  if (n < 60) return [String(n), "s"];
  if (n < 3600) return [`${Math.floor(n / 60)}:${p(n % 60)}`, "分:秒"];
  return [`${Math.floor(n / 3600)}:${p(Math.floor((n % 3600) / 60))}`, "时:分"];
}

function fmtClockTs(ts) {
  const n = Number(ts);
  if (!n) return "—";
  const d = new Date(n * 1000);
  const p = (x) => String(x).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/* 值班带：轨道是「这一轮的名义窗口」，填充是走过的比例。
 * 回复续期把截止点往后推的时候面板拿不到窗口起点，所以续出来的那截只显示在右侧标签上。 */
function renderDuty(s, online) {
  const base = Math.max(1, Math.round(Number(online ? s.online_duration_sec : s.offline_interval_sec) || 0));
  const remain = Math.max(0, Math.round(Number(s.remaining_sec) || 0));
  const elapsed = Math.max(0, base - remain);
  const pct = Math.min(100, Math.round((elapsed / base) * 1000) / 10);
  const over = Math.max(0, remain - base);
  qs("#duty-label").textContent = online ? "本轮在线窗口" : "本轮离线窗口";
  qs("#duty-window").textContent = `${fmtAgo(base)}${over ? ` · 续期 +${fmtAgo(over)}` : ""}`;
  qs("#duty-fill").style.width = `${pct}%`;
  qs("#duty-now").style.left = `${pct}%`;
  qs("#duty-elapsed").textContent = `已走 ${fmtAgo(elapsed)}`;
  qs("#duty-left").textContent = remain > 0 ? `还剩 ${fmtAgo(remain)}` : "到点";
  const track = qs("#duty-track");
  if (track) track.title = `窗口 ${fmtAgo(base)}；续期推后的时间不进轨道`;
}

/* 外壳读数：顶栏胶囊、侧栏状态与仪表盘指标都从这一份画，一次请求一次渲染。
   每秒一次的轮询也走这个入口：服务端慢的时候不排队叠加，请求失败只提示一次。 */
function refreshShell() {
  return guarded("shell", loadShell);
}

async function loadShell() {
  const d = await api("/api/shell");
  renderStatus(d.status);
  renderStats(d.stats);
}

function renderStatus(s) {
  state.status = s;
  const online = s.state === "online";
  const conn = qs("#conn-pill");
  conn.className = `pill ${online ? "on" : "off"}`;
  conn.innerHTML = `<i></i>${online ? "在线" : "离线"}`;
  const waiting = s.waiting_count || 0;
  const pend = qs("#pending-pill");
  pend.className = `pill ${waiting > 0 ? "warn" : "ghost"}`;
  pend.textContent = `${waiting} 待处理`;

  // 离线态：侧栏发光边褪成中性（hero 那一侧靠下面摘掉 online 类转成结构蓝），一眼看着不在岗
  qs("#app").classList.toggle("offline", !online);
  qs("#side-dot").className = `dot${online ? "" : " off"}`;
  qs("#side-state").textContent = online ? "在线" : "离线";

  qs("#dash-hero").classList.toggle("online", online);
  qs("#dash-dot").className = `state-dot ${online ? "on" : "off"}`;
  qs("#dash-state").textContent = online ? "在线" : "离线";
  qs("#dash-event").textContent = s.next_event || "等待下一次上线";
  const [big, unit] = remainText(s.remaining_sec);
  qs("#dash-remain").textContent = s.remaining_sec != null ? big : "—";
  qs("#dash-remain-unit").textContent = unit;
  renderDuty(s, online);
  const live = (s.sessions && s.sessions[0]) || null;
  const windowMode = s.mode === "window";
  // 窗口模式下 online_sessions 是「窗口开没开」（0/1），不是在线会话数，
  // 指标名跟着换；会话数只在旧模式里才有意义。
  const label = qs("#m-online-label");
  if (label) label.textContent = windowMode ? "在场窗口" : "在线会话";
  qs("#dash-caption").textContent = windowMode
    ? `${reasonLabel(live ? live.reason : "idle")} · 窗口模式 · ${waiting} 条积压`
    : `${reasonLabel(live ? live.reason : "idle")} · ${s.online_sessions || 0} 个会话在线 · ${waiting} 条积压`;
  const idxState = qs("#dash-idx-state");
  if (idxState) idxState.textContent = `${online ? "在线" : "离线"} · ${s.next_event || "等待上线"}`;

  qs("#m-online").textContent = s.online_sessions != null ? s.online_sessions : "—";
  qs("#m-pending").textContent = s.waiting_count != null ? s.waiting_count : "—";
}

function renderStats(d) {
  state.stats = d;
  qs("#m-online").textContent = d.online_sessions != null ? d.online_sessions : "—";
  qs("#m-pending").textContent = d.waiting != null ? d.waiting : "—";
  qs("#m-memories").textContent = d.memories != null ? d.memories : "—";
  qs("#m-sessions").textContent = d.sessions != null ? d.sessions : "—";
  qs("#m-today").textContent = d.messages_today != null ? d.messages_today : "—";
  const rt = d.runtime || {};
  const uptime = qs("#rt-uptime");
  if (uptime) uptime.textContent = rt.uptime_sec != null ? `运行 ${fmtUptime(rt.uptime_sec)}` : "运行时长 —";
  qs("#rt-received").textContent = fmtNum(rt.received);
  qs("#rt-sent").textContent = fmtNum(rt.sent);
  qs("#rt-tools").textContent = fmtNum(rt.tool_calls);
  qs("#rt-llm").textContent = fmtNum(rt.llm_calls);
  qs("#rt-vision").textContent = fmtNum(rt.vision_calls);
  qs("#rt-tokens").textContent = fmtNum(rt.tokens);
  // 输入/输出合成一格：两个数分开摆只是把同一件事说了两遍，明细留在 title 里
  const io = qs("#rt-io");
  if (io) {
    io.textContent = `${fmtNum(rt.prompt_tokens)} / ${fmtNum(rt.completion_tokens)}`;
    io.title = `输入 ${fmtNum(rt.prompt_tokens)} · 输出 ${fmtNum(rt.completion_tokens)} tokens`;
  }
  const promptToks = Number(rt.prompt_tokens) || 0;
  const cachedToks = Number(rt.cached_tokens) || 0;
  const cache = qs("#rt-cache");
  if (cache) {
    cache.textContent = promptToks > 0 ? `${Math.round((cachedToks / promptToks) * 100)}%` : "—";
    cache.title = `缓存命中 ${fmtNum(cachedToks)} / 输入 ${fmtNum(promptToks)} tokens`;
  }
  const ms = (v) => (v == null ? "—" : `${fmtNum(v)} ms`);
  qs("#rt-llm-avg").textContent = ms(rt.llm_avg_ms);
  qs("#rt-llm-avg").title = `最近 ${ms(rt.llm_last_ms)} · 最大 ${ms(rt.llm_max_ms)}`;
  qs("#rt-llm-max").textContent = ms(rt.llm_max_ms);
  qs("#rt-started").textContent = fmtClockTs(rt.started_at);
  qs("#rt-last").textContent = fmtClockTs(rt.last_activity_ts);
  qs("#rt-sessions").textContent = fmtNum(rt.sessions);
  renderEnv(d.env);
  renderData(d);
}

/* 数据规模：库体积、消息条数、最早一条。消息长期只增不减时在这里先看出来，
 * 超过阈值才把「去配置保留策略」写进提示，正常规模不打扰。 */
function renderData(d) {
  const bytes = Number(d.db_bytes) || 0;
  const count = Number(d.messages) || 0;
  const oldest = String(d.oldest_ts || "").slice(0, 10);
  const value = qs("#env-data");
  const note = qs("#env-data-note");
  if (!value || !note) return;
  value.textContent = `${fmtBytes(bytes)} · ${fmtNum(count)} 条`;
  const heavy = count >= 50000 || bytes >= 512 * 1024 * 1024;
  note.textContent = heavy
    ? "消息偏多：可在 config.json 配 storage.message_retention_days / max_messages"
    : (oldest ? `最早 ${oldest}` : "还没有消息");
  note.title = note.textContent;
}

function renderEnv(env) {
  if (!env) return;
  const side = qs("#side-model");
  if (side) {
    side.textContent = env.chat_model || "配置文件驱动";
    side.title = `${env.chat_model} @ ${env.chat_host}`;
  }
  const set = (id, text, title) => {
    const el = qs(id);
    if (!el) return;
    el.textContent = text == null ? "—" : String(text);
    if (title !== undefined) el.title = title;
  };
  set("#env-chat", env.chat_model, `${env.chat_provider || "openai"} · ${env.chat_host}`);
  set("#env-chat-host", `${env.chat_provider || "openai"} · ${env.chat_host}`);
  const auxMode = env.aux_mode || "inherit";
  if (auxMode === "custom") {
    set("#env-aux", env.aux_model || "—", env.aux_host);
    set("#env-aux-host", env.aux_host || "独立辅助模型");
  } else if (auxMode === "disabled") {
    set("#env-aux", "已关闭", "models.aux.enabled=false");
    set("#env-aux-host", "models.aux.enabled=false");
  } else {
    set("#env-aux", "继承主模型", "models.aux 未单独配置");
    set("#env-aux-host", "models.aux 未单独配置");
  }
  set("#env-vision", env.vision_model || "未启用",
      env.vision_model ? env.vision_host : "vision.enabled=false 或未填模型");
  set("#env-vision-host", env.vision_model ? env.vision_host : "vision.enabled=false 或未填模型");
  const memNote = env.memory_model
    ? `${env.memory_model}${env.memory_limit ? ` · 上限 ${fmtNum(env.memory_limit)}` : ""}`
    : "未配置向量服务，记忆改用关键词检索";
  set("#env-memory", env.memory_mode === "向量" ? "向量检索" : "关键词检索", memNote);
  set("#env-memory-model", memNote);
  const windowMode = env.presence_mode === "window";
  set("#env-mode", windowMode ? "窗口模式" : "逐会话模式", "behavior.presence.mode");
  set("#env-mode-note", `${windowMode ? "上线驱动 · 平时只收消息" : "旧版按会话倒计时"} · 预写生活${env.life_enabled ? "已启用" : "未启用"}`);
  set("#env-os", `${env.os_name || "—"} ${env.os_release || ""}`.trim(), env.machine);
  set("#env-os-note", `${env.machine || "—"} · ${fmtNum(env.cpu_count)} 核${env.load_avg && env.load_avg.length ? ` · 负载 ${env.load_avg.map((x) => Number(x).toFixed(2)).join(" / ")}` : ""}`);
  set("#env-python", `${env.python_impl || "Python"} ${env.python_version || ""}`.trim(), env.python_version);
  set("#env-python-note", `PID ${env.pid != null ? env.pid : "—"} · ${env.hostname || "—"}`);
  set("#env-process", env.rss_bytes != null ? fmtBytes(env.rss_bytes) : "—", "进程常驻内存");
  set("#env-process-note", `线程 ${fmtNum(env.threads)} · 磁盘可用 ${env.disk_free_bytes != null ? fmtBytes(env.disk_free_bytes) : "—"} / ${env.disk_total_bytes != null ? fmtBytes(env.disk_total_bytes) : "—"}`);
  set("#env-root", env.root || "—", env.root);
  set("#env-config", env.config ? `配置 ${env.config}` : "配置文件路径未知");
  set("#env-web", env.web_bind || "—", env.web_bind);
  set("#env-web-note", `鉴权${env.web_auth ? "已启用" : "未启用"} · ${env.web_trust_proxy ? "信任反代" : "不信任反代"}`);
  set("#env-log", env.log_level, env.log_file);
  set("#env-log-file", `${env.log_file || "日志"}${env.log_bytes != null ? ` · ${fmtBytes(env.log_bytes)}` : ""}`);
  set("#env-tools", env.tools_total ? `${fmtNum(env.tools_enabled)} / ${fmtNum(env.tools_total)} 已启用` : "未加载", "工具注册表");
  set("#env-tools-note", env.tools_total ? `共 ${fmtNum(env.tools_total)} 个工具 · 数据库结构 v${env.db_schema != null ? env.db_schema : "—"}` : "工具执行器尚未就绪");
  set("#env-db", env.db, env.db);
  set("#env-temp", `临时目录 ${env.temp}`);
}

/* 仪表盘的日记读数：只在进入/刷新仪表盘时拉一次，不跟着每秒的 shell 轮询。 */
function renderDash(d) {
  if (!d) return;
  const line = d.plan_line || "";
  const el = qs("#env-schedule");
  if (el) {
    el.textContent = line || "—";
    el.title = line ? "当前预写日记块" : "今天还没有日记块";
  }
  const note = qs("#env-schedule-note");
  if (note) note.textContent = line ? "当前预写日记块" : "今天还没有日记块";
}

