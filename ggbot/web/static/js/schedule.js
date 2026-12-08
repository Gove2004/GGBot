"use strict";

/* ================= 日程 =================
 * 真相只在 schedules 表里（巡检循环读同一张表），所以这一页只做「看 + 删 + 清理」，
 * 不给新建：排日程靠对话里的 when/repeat，面板再长一套时间输入就是第二个解析实现。
 */
const SCHEDULE_STATUS = {
  pending: ["在排", "warn"],
  running: ["执行中", "on"],
  done: ["已完成", "ok"],
  cancelled: ["已取消", "gray"],
  expired: ["已过期", "fail"],
  failed: ["已失败", "fail"],
};

function scheduleBadge(status) {
  const m = SCHEDULE_STATUS[status] || [status || "—", "gray"];
  return `<span class="badge ${m[1]}">${esc(m[0])}</span>`;
}

function scheduleSpan(sec) {
  const n = Math.abs(Math.floor(Number(sec) || 0));
  if (n < 60) return `${n}秒`;
  if (n < 3600) return `${Math.floor(n / 60)}分`;
  if (n < 86400) return `${Math.floor(n / 3600)}小时${Math.floor((n % 3600) / 60)}分`;
  return `${Math.floor(n / 86400)}天${Math.floor((n % 86400) / 3600)}小时`;
}

function scheduleDue(ts) {
  const d = new Date(Number(ts) * 1000);
  if (!isFinite(d.getTime())) return "—";
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/* 待触发的分四堆：已经过点的、今天剩下的、这周之内的、更远的 */
function scheduleBucket(r, now) {
  if (r.status !== "pending") return "history";
  if (r.due_ts < now) return "overdue";
  const day = new Date(now * 1000);
  day.setHours(24, 0, 0, 0);
  if (r.due_ts < day.getTime() / 1000) return "today";
  if (r.due_ts < day.getTime() / 1000 + 6 * 86400) return "week";
  return "later";
}

const SCHEDULE_GROUP_LABEL = {
  overdue: ["已经过点", "fail"],
  today: ["今天触发", "warn"],
  week: ["这周之内", "ok"],
  later: ["以后", "gray"],
  history: ["历史", "gray"],
};

function scheduleMeta(r) {
  const bits = [];
  bits.push(scheduleBadge(r.status));
  if (r.repeat) {
    const times = Number(r.times) || 0;
    const fired = Number(r.fired_count) || 0;
    bits.push(`<span class="badge on">${esc(r.rule_label)}${times > 0 ? ` ${fired}/${times}` : ` 已触发 ${fired}`}</span>`);
  }
  bits.push(sessChip(r.session_id, "tiny"));
  if (r.owner_name) bits.push(`<span class="muted">${esc(r.owner_name)}</span>`);
  if (Number(r.fail_count) > 0) {
    bits.push(`<span class="badge fail">失败 ${esc(r.fail_count)}${r.last_error ? ` · ${esc(r.last_error)}` : ""}</span>`);
  }
  return bits.join("");
}

function scheduleItem(r, now) {
  const gap = Number(r.due_ts) - now;
  const left = r.status === "pending"
    ? (gap >= 0 ? `${scheduleSpan(gap)}后` : `过点 ${scheduleSpan(gap)}`)
    : `${scheduleSpan(gap)}${gap >= 0 ? "后" : "前"}`;
  const active = String(r.id) === String(state.scheduleSel) ? " active" : "";
  const current = active ? ' aria-current="true"' : "";
  // 行本身只负责选中：role=button + tabindex，Enter/Space 走 events.js 的同一套键盘激活。
  // 删除收在右栏详情里，行内不再嵌按钮，避免 role=button 里面再套一个可聚焦控件。
  return `<div class="schedule-item ${scheduleBucket(r, now)}${active}" role="button" tabindex="0"${current} data-action="schedule-view" data-id="${esc(r.id)}">
    <div class="schedule-when">
      <div class="schedule-clock mono">${esc(scheduleDue(r.due_ts))}</div>
      <div class="schedule-gap muted">${esc(left)}</div>
    </div>
    <div class="schedule-main">
      <div class="schedule-text">${esc(r.content)}</div>
      <div class="schedule-meta">${scheduleMeta(r)}</div>
    </div>
  </div>`;
}

const SCHEDULE_PAGE = 50;      // 一次拉 50 条；「载入更多」是把窗口撑大，不是翻页
const SCHEDULE_WINDOW = 500;   // 后端单次最多给 500 条，再要靠筛选缩小范围

const SCHEDULE_ORIGIN = {
  ai_nightly: "AI 编排",
  ai_inline: "AI 自排",
  user: "用户",
  system: "系统",
};

/* 今天的时间线：plan 块只记录、不唤醒；「此刻」由后端算好，前端只负责画 */
function scheduleTimelineHtml() {
  const rows = state.scheduleTimeline || [];
  if (!rows.length) return "";
  // 「此刻」靠整行高亮表达，不再塞一个小标签；aria-current 保留给读屏。
  const items = rows.map((b) => `<div class="plan-row${b.now ? " now" : ""}"${
      b.now ? ' aria-current="time" title="此刻"' : ""}>
      <span class="plan-time mono"><strong>${esc(b.start)}</strong><i>→</i><span>${esc(b.end)}</span></span>
      <span class="plan-event">${esc(b.event)}
        <span class="badge gray">${esc(SCHEDULE_ORIGIN[b.origin] || b.origin || "计划")}</span>
      </span>
    </div>`).join("");
  return `<div class="schedule-group" data-schedule-timeline="1">
    <div class="schedule-group-head"><span class="badge gray">今天 · ${esc(state.scheduleDay || "")}</span>
      <span class="muted">${rows.length} 块 · 只记录不唤醒</span></div>
    <div class="plan-timeline">${items}</div>
  </div>`;
}

/* 日程页一次拿到 {items,total,offset,stats,limits,day,timeline}；筛选参数由 refresh.js 从这几个控件读。 */
function renderSchedulePage(d) {
  state.scheduleItems = d.items || [];
  state.scheduleTotal = Number(d.total) || 0;
  state.scheduleStats = d.stats || {};
  state.scheduleLimits = d.limits || {};
  state.scheduleBudget = d.budget || {};
  state.scheduleDay = d.day || "";
  state.scheduleTimeline = d.timeline || [];
  paintSchedules();
}

function scheduleGroups(items, now) {
  const groups = {};
  items.forEach((r) => {
    const k = scheduleBucket(r, now);
    (groups[k] = groups[k] || []).push(r);
  });
  // 「全部」视图里后端是按落定时间排历史的，混进待触发的行就没有方向了——每一堆自己按到期时间排
  ["overdue", "today", "week", "later"].forEach((k) =>
    groups[k] && groups[k].sort((a, b) => a.due_ts - b.due_ts));
  return ["overdue", "today", "week", "later", "history"]
    .filter((k) => groups[k] && groups[k].length)
    .map((k) => ({ key: k, label: SCHEDULE_GROUP_LABEL[k][0], tone: SCHEDULE_GROUP_LABEL[k][1],
                   rows: groups[k] }));
}

function scheduleGroupHtml(g, now) {
  return `<div class="schedule-group" data-bucket="${g.key}">
    <div class="schedule-group-head"><span class="badge ${g.tone}">${g.label}</span>
      <span class="muted">${g.rows.length} 条</span></div>
    ${g.rows.map((r) => scheduleItem(r, now)).join("")}
  </div>`;
}

function scheduleRenderedGroups(body) {
  return Array.from(body.children).filter((el) =>
    el.classList.contains("schedule-group") && el.dataset.bucket);
}

/* 轮询时结构没变就只换单行：分组、顺序、ID 全对齐才走增量，
   新增/删除/跨堆移动仍然整块重建，避免把已经换组的数据拼错。 */
function canPatchSchedule(groups, timeline) {
  const body = qs("#schedule-body");
  if (!body || !groups.length) return false;
  const timelineEl = body.querySelector("[data-schedule-timeline]");
  if ((timelineEl ? timelineEl.outerHTML : "") !== timeline) return false;
  const rendered = scheduleRenderedGroups(body);
  if (rendered.length !== groups.length) return false;
  return groups.every((g, i) => {
    const el = rendered[i];
    if (el.dataset.bucket !== g.key) return false;
    const rows = Array.from(el.children).filter((x) => x.classList.contains("schedule-item"));
    return rows.length === g.rows.length
      && rows.every((row, j) => String(row.dataset.id) === String(g.rows[j].id));
  });
}

function patchScheduleRows(groups, now) {
  const body = qs("#schedule-body");
  const focusRow = document.activeElement && document.activeElement.closest(".schedule-item");
  const focusId = focusRow ? focusRow.dataset.id : "";
  const rendered = scheduleRenderedGroups(body);
  groups.forEach((g, i) => {
    const rows = Array.from(rendered[i].children).filter((x) => x.classList.contains("schedule-item"));
    g.rows.forEach((r, j) => {
      const html = scheduleItem(r, now);
      if (rows[j].outerHTML !== html) rows[j].outerHTML = html;
    });
  });
  // 行内容变化（倒计时跨分钟、选中态）会换掉被聚焦的节点；把键盘焦点还回同一条。
  if (focusId && !isMobile()) {
    const next = Array.from(body.querySelectorAll(".schedule-item"))
      .find((el) => el.dataset.id === focusId);
    if (next) next.focus();
  }
}

function paintSchedules() {
  const now = Date.now() / 1000;
  const items = state.scheduleItems;
  const body = qs("#schedule-body");
  const groups = scheduleGroups(items, now);
  const timeline = scheduleTimelineHtml();
  // 每 5 秒轮询都会走这里：结构不变就只补变化的行，翻历史时不会被整棵 DOM 打断
  if (canPatchSchedule(groups, timeline)) {
    patchScheduleRows(groups, now);
  } else {
    const html = groups.map((g) => scheduleGroupHtml(g, now)).join("");
    const bodyHtml = timeline + (html || (timeline ? "" : `<div class="empty">${
      qs("#schedule-session").value || qs("#schedule-q").value.trim()
        ? "这个筛选下没有日程"
        : "还没有日程（对机器人说「五分钟后提醒我…」或「每天 18 点看看这个网站有没有变化」就会挂上）"
    }</div>`));
    const top = body.scrollTop;
    body.innerHTML = bodyHtml;
    body.scrollTop = top;
  }
  renderScheduleDetail();

  const s = state.scheduleStats;
  const more = state.scheduleTotal > items.length;
  qs("#schedule-count").textContent = `在排 ${s.pending || 0} · 今天 ${s.today || 0} · 逾期 ${s.overdue || 0}`;
  qs("#schedule-more").classList.toggle("hidden", !more || items.length >= SCHEDULE_WINDOW);
  qs("#schedule-more-note").textContent = more
    ? items.length >= SCHEDULE_WINDOW
      ? `已显示 ${items.length} / ${state.scheduleTotal} 条 · 一次最多载 ${SCHEDULE_WINDOW} 条，用筛选缩小范围`
      : `已显示 ${items.length} / ${state.scheduleTotal} 条`
    : `共 ${state.scheduleTotal} 条`;
  const keep = state.scheduleLimits.keep_history_days, cap = state.scheduleLimits.max_rows;
  const bud = state.scheduleBudget || {};
  const wake = bud.wake || {}, self = bud.self || {};
  const quota = (wake.cap || self.cap)
    ? ` 今天唤醒 ${Number(wake.used) || 0}/${wake.cap ?? "—"}，自排 ${Number(self.used) || 0}/${self.cap ?? "—"}。`
    : "";
  qs("#schedule-tip").textContent = (keep || cap)
    ? `终态记录保留 ${keep || "—"} 天，整表上限 ${cap || "—"} 行；在排的不参与清理。${quota}`
    : "日程工具未挂载，历史清理入口暂时不可用。";
}

/* 选中一条日程：列表高亮 + 右栏详情 */
function openScheduleDetail(id) {
  state.scheduleSel = id;
  paintSchedules();
  wsShow("schedule");
}

function renderScheduleDetail() {
  const pane = qs("#schedule-detail");
  if (!pane) return;
  const r = (state.scheduleItems || []).find((x) => String(x.id) === String(state.scheduleSel));
  if (!r) {
    const html = '<div class="detail-empty"><p>选择一条日程查看详情</p></div>';
    if (state.scheduleDetailHtml === html) return;
    state.scheduleDetailHtml = html;
    pane.innerHTML = html;
    return;
  }
  const now = Date.now() / 1000;
  const gap = Number(r.due_ts) - now;
  const left = r.status === "pending"
    ? (gap >= 0 ? `${scheduleSpan(gap)}后` : `过点 ${scheduleSpan(gap)}`)
    : `${scheduleSpan(gap)}${gap >= 0 ? "后" : "前"}`;
  const repeat = r.repeat
    ? `${esc(r.rule_label || "周期")} · 已触发 ${Number(r.fired_count) || 0}${Number(r.times) > 0 ? ` / ${Number(r.times)}` : ""}`
    : "不重复";
  const fail = Number(r.fail_count) > 0
    ? `<p class="badge fail">失败 ${esc(r.fail_count)} 次${r.last_error ? ` · ${esc(r.last_error)}` : ""}</p>` : "";
  const html = `<div class="detail-inner">
    <div class="detail-head">
      <div>
        <div class="detail-title">日程 #${esc(r.id)}</div>
        <div class="sid-line">${esc(scheduleDue(r.due_ts))} · ${esc(left)}</div>
      </div>
      <div class="row-actions">
        <button class="btn ghost small mobile-only" data-action="ws-back">返回列表</button>
        <button class="btn danger small" data-action="schedule-delete" data-id="${esc(r.id)}">删除</button>
      </div>
    </div>
    <div class="detail-stats">
      <span class="stat-chip">状态 ${scheduleBadge(r.status)}</span>
      <span class="stat-chip">会话 ${sessChip(r.session_id, "tiny")}</span>
      ${r.owner_name ? `<span class="stat-chip">发起 <b>${esc(r.owner_name)}</b></span>` : ""}
    </div>
    <div class="detail-scroll">
      <div class="summary-box">${esc(r.content)}</div>
      <div class="modal-section"><h3>节奏</h3><p>${repeat}</p></div>
      <div class="modal-section"><h3>到期</h3><p>${esc(scheduleDue(r.due_ts))} · ${esc(left)}</p></div>
      ${fail}
    </div>
  </div>`;
  if (state.scheduleDetailHtml === html) return;
  state.scheduleDetailHtml = html;
  // 轮询只改倒计时那一小段时，别把正在读的详情滚动位置和删除按钮焦点重置掉
  const oldScroll = pane.querySelector(".detail-scroll");
  const scrollTop = oldScroll ? oldScroll.scrollTop : 0;
  const focusAction = pane.contains(document.activeElement) && document.activeElement.dataset
    ? (document.activeElement.dataset.action || "") : "";
  pane.innerHTML = html;
  const nextScroll = pane.querySelector(".detail-scroll");
  if (nextScroll) nextScroll.scrollTop = scrollTop;
  if (focusAction) {
    const next = pane.querySelector(`[data-action="${focusAction}"]`);
    if (next) next.focus();
  }
}

if (typeof WS_BACK === "object") {
  WS_BACK.schedule = () => {
    state.scheduleSel = null;
    renderScheduleDetail();
  };
}

function loadMoreSchedules() {
  state.scheduleLimit = Math.min((state.scheduleLimit || SCHEDULE_PAGE) + SCHEDULE_PAGE, SCHEDULE_WINDOW);
  reloadPage("schedule");
}

async function deleteSchedule(id) {
  const it = state.scheduleItems.find((x) => Number(x.id) === Number(id));
  const pending = it && it.status === "pending";
  const ok = await confirmAction("删除日程",
    `把 #${id} 这条记录从表里删掉，删了查不回来。${pending ? "删除后到点也不会触发。" : ""}`, "删除");
  if (!ok) return;
  try {
    await api(`/api/schedules/${encodeURIComponent(id)}`, { method: "DELETE" });
    toast(`已删除 #${id}`, "success");
    reloadPage("schedule");
  } catch (err) { toast(err.message, "error"); }
}

function openSchedulePurge() {
  const s = state.scheduleStats;
  const sess = state.sessions.filter((x) => !x.virtual && x.id !== "system:0000").map((x) =>
    `<option value="${esc(x.id)}">${esc(x.label || labelFromKey(x.id))}</option>`).join("");
  openModal(
    "清理历史日程",
    `<label class="field"><span>删掉哪些</span><select id="schedule-purge-status" class="sel">
       <option value="">全部已结束（已完成 ${s.done || 0} · 已取消 ${s.cancelled || 0} · 已过期 ${s.expired || 0} · 已失败 ${s.failed || 0}）</option>
       <option value="done">只删已完成</option>
       <option value="cancelled">只删已取消</option>
       <option value="expired">只删已过期</option>
       <option value="failed">只删已失败</option>
     </select></label>
     <label class="field"><span>哪个会话</span><select id="schedule-purge-session" class="sel">
       <option value="">全部会话</option>${sess}</select></label>
     <label class="field"><span>再限定</span><select id="schedule-purge-days" class="sel">
       <option value="">不看时间</option>
       <option value="7">落定时间在 7 天以前</option>
       <option value="30">落定时间在 30 天以前</option>
       <option value="90">落定时间在 90 天以前</option>
     </select></label>
     <p class="card-sub">在排的日程不在清理范围里——不想让它触发，就在日程行上逐条删除。时间按落定（完成/取消/过期/失败）那一刻算，不是到期时间。</p>`,
    `<button class="btn ghost" data-action="modal-close">取消</button>
     <button class="btn danger" data-action="schedule-purge-run">删除</button>`
  );
}

async function purgeSchedules() {
  const params = new URLSearchParams();
  const st = qs("#schedule-purge-status").value;
  const sid = qs("#schedule-purge-session").value;
  const days = qs("#schedule-purge-days").value;
  if (st) params.set("status", st);
  if (sid) params.set("session_id", sid);
  if (days) params.set("before_days", days);
  if (!params.toString()) { toast("至少选一个条件", "error"); return; }
  try {
    const r = await api(`/api/schedules?${params}`, { method: "DELETE" });
    closeModal();
    toast(`已删掉 ${r.removed || 0} 条历史日程`, "success");
    state.scheduleLimit = SCHEDULE_PAGE;
    reloadPage("schedule");
  } catch (err) { toast(err.message, "error"); }
}

async function sweepSchedules() {
  const keep = state.scheduleLimits.keep_history_days || "—";
  const cap = state.scheduleLimits.max_rows || "—";
  const ok = await confirmAction("按保留期清理",
    `删掉落定超过 ${keep} 天的已结束日程，整表还超 ${cap} 行就再从最旧的删起；在排的不动。`,
    "开始清理");
  if (!ok) return;
  try {
    const r = await api("/api/schedules/sweep", { method: "POST" });
    toast(`到期删 ${r.aged || 0} · 超限删 ${r.over || 0}（剩 ${r.total || 0} 条）`, "success");
    state.scheduleLimit = SCHEDULE_PAGE;
    reloadPage("schedule");
  } catch (err) { toast(err.message, "error"); }
}
