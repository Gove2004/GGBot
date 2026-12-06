"use strict";

const GLOBAL_SID = "global:timeline";
const SYSTEM_SID = "system:0000";

/* 会话详情与全局时间线一次各拉多少条；「载入更早」按 before_id 往前翻，不重拉最新那段 */
const SESSION_MSG_PAGE = 100;
const TIMELINE_MSG_PAGE = 200;

/* 手机上列表与详情互斥：选中会话时给 .master-detail 挂 show-detail（样式只在窄屏生效） */
function sessionsPane() {
  return qs("#page-sessions .master-detail");
}

function showSessionDetail(on) {
  const pane = sessionsPane();
  if (pane) pane.classList.toggle("show-detail", !!on);
}

function msgMoreHtml(action, shown, total) {
  return `<div class="msg-more">
    <button class="btn ghost small" data-action="${action}">载入更早</button>
    <span class="muted small">已载入 ${shown}${total ? ` / ${total}` : ""} 条</span>
  </div>`;
}

/* ================= 会话 ================= */
/* 会话清单是会话、日程等页共用的一份数据：写进 state 后，列表和日程下拉都从它画 */
function setSessions(rows) {
  state.sessions = Array.isArray(rows) ? rows : [];
  populateSessionSelects();
  renderSessions();
}

/* 「会话」页：默认画全局时间线，点某个会话才切换到它的原始记录。
   选中项还在就保持不动，会话被删了则退回全局时间线。 */
function renderSessionsPage(timeline) {
  if (timeline) state.timeline = timeline;
  if (state.selectedSession === GLOBAL_SID) state.selectedSession = null;
  if (state.selectedSession && state.sessions.some((s) => s.id === state.selectedSession)) {
    showSessionDetail(true);
    openSessionDetail(state.selectedSession);
    return;
  }
  state.selectedSession = null;
  showSessionDetail(false);
  renderGlobalTimeline();
}

function renderSessions() {
  const list = qs("#sessions-list");
  if (!list) return;
  const q = (qs("#sess-q").value || "").trim().toLowerCase();
  const rows = state.sessions.filter((s) => {
    if (!q) return true;
    return [s.label, s.id, s.last_message].some((v) => String(v || "").toLowerCase().includes(q));
  });
  const top = list.scrollTop;
  list.innerHTML = rows.map((s) => {
    const l = s.live || { state: "offline", reason: "idle", remaining_sec: 0, idle_sec: null };
    const preview = s.last_message || "—";
    const active = s.virtual ? !state.selectedSession : s.id === state.selectedSession;
    const badge = s.virtual
      ? '<span class="badge gray">聚合</span>'
      : s.id === SYSTEM_SID
        ? '<span class="badge gray">记录</span>'
        : stateBadge(l.state);
    return `<button class="session-item${active ? " active" : ""}" data-action="session-view" data-sid="${esc(s.id)}">
      <div class="session-top">${sessChip(s.id)}${badge}</div>
      <div class="session-preview">${esc(preview)}</div>
      <div class="session-meta">
        <span>${s.message_count || 0} 条</span>
        <span class="${s.waiting_count ? "warn" : ""}">${s.waiting_count || 0} 待处理</span>
        <span>${esc(fmtTs(s.last_ts || s.updated_at))}</span>
      </div>
    </button>`;
  }).join("");
  if (!rows.length) list.innerHTML = '<div class="empty">暂无会话</div>';
  list.scrollTop = top;
}

function populateSessionSelects() {
  const opts = state.sessions.filter((s) => !s.virtual && s.id !== SYSTEM_SID).map((s) =>
    `<option value="${esc(s.id)}">${esc(s.label || labelFromKey(s.id))} · ${esc(String(s.id).split(":")[1] || "").slice(0, 4)}</option>`
  ).join("");
  const el = qs("#schedule-session");
  if (!el) return;
  const cur = el.value;
  el.innerHTML = `<option value="">全部会话</option>${opts}`;
  if (cur && Array.from(el.options).some((o) => o.value === cur)) el.value = cur;
}

/* 一条用户消息的三种待人看的结果；已回过的和助手自己的话不标 */
const REPLY_FLAG = { waiting: "待处理", failed: "回复失败", skipped: "没接话" };

function msgFlag(m) {
  if (m.role === "assistant") return "";
  const label = REPLY_FLAG[m.reply_state];
  return label ? ` · ${esc(label)}` : "";
}

/* 全局时间线：上下文现在是一条跨会话合并的时间线，这里画的就是模型真正看到的那份历史。
   游标之后的条数就是还没提炼进记忆的那一段；「整理进记忆」只推游标，不删消息。 */
/* keep 不为空时按「新增内容在顶部」保持视口：scrollTop 跟着长出来的高度往下挪 */
function renderGlobalTimeline(keep) {
  const pane = qs("#session-detail");
  if (!pane) return;
  const t = state.timeline || {};
  const items = t.items || [];
  const cursor = Number(t.cursor || 0);
  const unarchived = Number(t.unarchived || 0);
  const total = Number(t.total || 0);
  const windowSize = Number(t.window || 0);
  const hasMore = !!t.has_more;
  const rows = items.map((m) => `<div class="mini-item timeline-item">
      <span class="mini-role ${m.role === "assistant" ? "assistant" : ""}"></span>
      <div class="mini-main">
        <div class="mini-meta">
          <span>${sessChip(m.session_id, "tiny")}</span>
          <span>${senderCell(m)}</span>
          <span>${esc(fmtTs(m.ts))}</span>${msgFlag(m)}
        </div>
        <div class="mini-text timeline-text">${esc(m.content || "（无文本）")}</div>
      </div>
    </div>`).join("");
  pane.innerHTML = `<div class="detail-inner">
    <div class="detail-head">
      <div>
        <div class="detail-title">全局会话 <span class="badge gray">时间线</span></div>
        <div class="sid-line">历史按全局游标合并，所有会话共用这一条</div>
      </div>
      <div class="row-actions">
        <button class="btn ghost small mobile-only" data-action="timeline-back">返回列表</button>
        <button class="btn ghost small" data-action="timeline-archive">整理进记忆</button>
      </div>
    </div>
    <div class="detail-stats">
      <span class="stat-chip">游标 <b>#${cursor}</b></span>
      <span class="stat-chip">游标之后 <b>${unarchived}</b></span>
      <span class="stat-chip">历史窗口 <b>${windowSize}</b></span>
      <span class="stat-chip">消息总数 <b>${total}</b></span>
    </div>
    <div class="detail-scroll">
      <div class="modal-section"><h3>${hasMore ? "已载入" : "最近"} ${items.length} 条（共 ${total} 条）</h3>
        ${hasMore ? msgMoreHtml("timeline-more", items.length, total) : ""}
        <div class="timeline-list">${rows || '<div class="empty">暂无消息</div>'}</div>
      </div>
    </div>
  </div>`;
  const scroll = qs(".detail-scroll", pane);
  if (scroll) {
    if (keep) scroll.scrollTop = keep.top + (scroll.scrollHeight - keep.height);
    else scroll.scrollTop = scroll.scrollHeight;
  }
}

/* 全局时间线往更早翻一页：只把更早的那段拼到已有 items 前面 */
async function loadOlderTimeline() {
  const t = state.timeline || {};
  const items = t.items || [];
  if (!items.length) return;
  const btn = qs('[data-action="timeline-more"]');
  if (btn) btn.disabled = true;
  try {
    const d = await api(`/api/page/sessions?before_id=${items[0].id}&limit=${TIMELINE_MSG_PAGE}`);
    const tl = d.timeline || {};
    const older = tl.items || [];
    const scroll = qs(".detail-scroll");
    const keep = scroll ? { top: scroll.scrollTop, height: scroll.scrollHeight } : null;
    if (older.length) {
      t.items = older.concat(items);
      t.total = Number(tl.total || t.total) || t.total;
    }
    t.has_more = older.length ? !!tl.has_more : false;
    renderGlobalTimeline(keep);
  } catch (err) {
    toast(err.message, "error");
    if (btn) btn.disabled = false;
  }
}

function chatRow(m) {
  const role = m.role === "assistant" ? "assistant" : "user";
  return `<div class="chat ${role}"><div class="chat-meta">${senderCell(m)} · ${esc(fmtTs(m.ts))}${msgFlag(m)}</div>${esc(m.content || "（无文本）")}</div>`;
}

/* 会话详情只重画自己这一块：翻页、清空后回读都走这里，不碰左侧列表 */
function paintSessionDetail(keep) {
  const pane = qs("#session-detail");
  if (!pane) return;
  const s = state.sessionMeta || {};
  const sid = state.selectedSession || s.id || "";
  const msgs = state.sessionMsgs || [];
  const total = Number(state.sessionTotal || 0);
  const hasMore = !!state.sessionHasMore;
  const liveS = ((state.status && state.status.sessions) || []).find((x) => x.sid === sid);
  // 作息胶囊保持单行：之前塞了个 block 的 .cell-note，两行内容把同排的单行胶囊拉成了椭圆
  const stateCell = liveS
    ? `${stateBadge(liveS.state)} ${esc(reasonLabel(liveS.reason))} · 剩 ${Math.max(0, Math.round(liveS.remaining_sec || 0))}s`
    : `${stateBadge("offline")} 静默`;
  pane.innerHTML = `<div class="detail-inner">
    <div class="detail-head">
      <div>
        <div class="detail-title">${sessChip(s.id || sid)}</div>
        <div class="sid-line">${esc(s.id || sid)}</div>
      </div>
      <div class="row-actions">
        <button class="btn ghost small mobile-only" data-action="timeline-back">返回列表</button>
        <button class="btn ghost small desktop-only" data-action="timeline-back">返回时间线</button>
        <button class="btn danger small" data-action="session-clear" data-sid="${esc(s.id || sid)}">清空消息</button>
        <button class="btn danger small" data-action="session-delete" data-sid="${esc(s.id || sid)}">删除会话</button>
      </div>
    </div>
    <div class="detail-stats">
      <span class="stat-chip">消息 <b>${total}</b></span>
      <span class="stat-chip">待处理 <b>${s.waiting_count || 0}</b></span>
      <span class="stat-chip">作息 ${stateCell}</span>
    </div>
    <div class="detail-scroll">
      <div class="modal-section">
        <h3>${hasMore ? "已载入" : "最近"} ${msgs.length} 条（共 ${total} 条）</h3>
        ${hasMore ? msgMoreHtml("session-more", msgs.length, total) : ""}
        <div class="chat-list">${msgs.map(chatRow).join("") || '<div class="empty">暂无消息</div>'}</div>
      </div>
    </div>
  </div>`;
  const scroll = qs(".detail-scroll", pane);
  if (scroll) {
    if (keep) scroll.scrollTop = keep.top + (scroll.scrollHeight - keep.height);
    else scroll.scrollTop = scroll.scrollHeight;  // 点开会话先看最新一条
  }
}

async function openSessionDetail(sid) {
  if (!sid) return;
  if (sid === GLOBAL_SID) { backToTimeline(true); return; }
  state.selectedSession = sid;
  showSessionDetail(true);
  renderSessions();
  const pane = qs("#session-detail");
  if (!pane) return;
  pane.innerHTML = '<div class="empty detail-loading">加载中…</div>';
  try {
    const d = await api(`/api/sessions/${encodeURIComponent(sid)}/messages?limit=${SESSION_MSG_PAGE}`);
    if (state.selectedSession !== sid) return;
    state.sessionMeta = d.session || {};
    state.sessionMsgs = d.messages || [];
    state.sessionTotal = Number(d.total || state.sessionMeta.message_count || 0);
    state.sessionHasMore = state.sessionMsgs.length < state.sessionTotal;
    paintSessionDetail();
  } catch (err) {
    if (state.selectedSession !== sid) return;
    pane.innerHTML = `<div class="detail-empty"><p>${esc(err.message)}</p></div>`;
  }
}

/* 会话详情往更早翻一页，把结果拼到已有消息前面 */
async function loadOlderSessionMessages() {
  const sid = state.selectedSession;
  const msgs = state.sessionMsgs || [];
  if (!sid || !msgs.length) return;
  const btn = qs('[data-action="session-more"]');
  if (btn) btn.disabled = true;
  try {
    const d = await api(`/api/sessions/${encodeURIComponent(sid)}/messages?before_id=${msgs[0].id}&limit=${SESSION_MSG_PAGE}`);
    if (state.selectedSession !== sid) return;
    const older = d.messages || [];
    const scroll = qs(".detail-scroll");
    const keep = scroll ? { top: scroll.scrollTop, height: scroll.scrollHeight } : null;
    if (older.length) {
      state.sessionMsgs = older.concat(msgs);
      state.sessionTotal = Number(d.total || state.sessionTotal) || state.sessionTotal;
      state.sessionHasMore = state.sessionMsgs.length < state.sessionTotal;
    } else {
      state.sessionHasMore = false;
    }
    paintSessionDetail(keep);
  } catch (err) {
    toast(err.message, "error");
    if (btn) btn.disabled = false;
  }
}

/* show 为真时手机上也把详情铺开（点「全局会话」就要看时间线）；返回按钮则收回列表 */
function backToTimeline(show) {
  state.selectedSession = null;
  state.sessionMsgs = [];
  renderSessions();
  renderGlobalTimeline();
  showSessionDetail(!!show);
}

/* 清空单个会话的消息：全局时间线里的其它会话不受影响，长期记忆也不动。 */
async function clearSession(sid) {
  const ok = await confirmAction("清空消息", `将删除该会话的全部消息与出站记录；全局时间线里的其它会话和长期记忆不受影响。`, "清空");
  if (!ok) return;
  try {
    const r = await api(`/api/sessions/${encodeURIComponent(sid)}/context`, { method: "DELETE" });
    toast(`已清空 ${r.messages || 0} 条消息`, "success");
    await reloadPage("sessions");
    refreshShell();
  } catch (err) { toast(err.message, "error"); }
}

/* 全局整理进记忆：把游标之后的全部历史提炼进长期记忆。
   消息保留（时间线照常看得到），推进的只有全局游标；条数多时要跑几十秒。 */
async function archiveTimeline() {
  const ok = await confirmAction("整理进记忆",
    "把全局游标之后的全部历史提炼进长期记忆，消息本身保留。条数多时要等一会儿，中途失败会停在失败处。",
    "开始整理");
  if (!ok) return;
  const btn = qs('[data-action="timeline-archive"]');
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "整理中…"; }
  try {
    const r = await api("/api/context/archive", { method: "POST" });
    toast(`${r.messages || 0} 条消息 → 记忆 新增 ${r.written || 0} · 改写 ${r.updated || 0}，游标 #${r.cursor || 0}`, "success");
    await reloadPage("sessions");
    refreshShell();
  } catch (err) {
    toast(err.message, "error");
    if (btn) { btn.disabled = false; btn.textContent = label; }
  }
}

/* 删会话连它的日程一起删：日程到点会照着会话 id 找目标，留着就是往删掉的会话里发话 */
async function deleteSession(sid) {
  const ok = await confirmAction("删除会话",
    "将删除这条会话的消息、出站记录与它的日程，长期记忆保留。下次来消息会重新建立会话。",
    "删除");
  if (!ok) return;
  try {
    const r = await api(`/api/sessions/${encodeURIComponent(sid)}`, { method: "DELETE" });
    toast(`已删除会话：${r.messages || 0} 条消息 · ${r.schedules || 0} 条日程`, "success");
    state.selectedSession = null;
    await reloadPage("sessions");
    refreshShell();
  } catch (err) { toast(err.message, "error"); }
}
