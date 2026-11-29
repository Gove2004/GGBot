"use strict";

/* ================= 会话与时间线 ================= */
/* 会话清单是四页共用的一份数据：写进 state 后，列表、任务下拉和仪表盘表格都从它画 */
function setSessions(rows) {
  state.sessions = Array.isArray(rows) ? rows : [];
  populateSessionSelects();
  renderSessions();
  renderDashSessions();
}

/* 「会话与时间线」页：默认画全局时间线，点某个会话才切换到它的原始记录。
   选中项还在就保持不动，会话被删了则退回全局时间线。 */
function renderSessionsPage(timeline) {
  if (timeline) state.timeline = timeline;
  if (state.selectedSession && state.sessions.some((s) => s.id === state.selectedSession)) {
    openSessionDetail(state.selectedSession);
    return;
  }
  state.selectedSession = null;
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
    return `<button class="session-item${s.id === state.selectedSession ? " active" : ""}" data-action="session-view" data-sid="${esc(s.id)}">
      <div class="session-top">${sessChip(s.id)}${stateBadge(l.state)}</div>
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
  const opts = state.sessions.map((s) =>
    `<option value="${esc(s.id)}">${esc(s.label || labelFromKey(s.id))} · ${esc(String(s.id).split(":")[1] || "").slice(0, 8)}</option>`
  ).join("");
  const el = qs("#task-session");
  if (!el) return;
  const cur = el.value;
  el.innerHTML = `<option value="">全部会话</option>${opts}`;
  if (cur && Array.from(el.options).some((o) => o.value === cur)) el.value = cur;
}

/* 一条用户消息的三种待人看的结果；已回过的和助手自己的话不标 */
const REPLY_FLAG = { waiting: "待处理", failed: "回复失败", skipped: "没接话" };
const SEND_VIA = { passive: "被动回复", proactive: "主动发送", fallback: "降级主动" };

function msgFlag(m) {
  if (m.role === "assistant") return "";
  const label = REPLY_FLAG[m.reply_state];
  return label ? ` · ${esc(label)}` : "";
}

function sendList(items) {
  if (!items || !items.length) return '<div class="empty">这个会话还没有发送记录</div>';
  return items.map((s) => `<div class="mini-item"><i class="mini-role"></i><div class="mini-main">
      <div class="mini-meta">${esc(SEND_VIA[s.via] || s.via || "发送")} · ${esc(s.kind || "")} · ${esc(fmtTs(s.ts))}</div>
      <div class="mini-text">${s.ok ? "已送达" : `被拒：${esc(s.detail || "未知原因")}`}</div>
    </div></div>`).join("");
}

/* 全局时间线：上下文现在是一条跨会话合并的时间线，这里画的就是模型真正看到的那份历史。
   游标之后的条数就是还没提炼进记忆的那一段；「整理进记忆」只推游标，不删消息。 */
function renderGlobalTimeline() {
  const pane = qs("#session-detail");
  if (!pane) return;
  const t = state.timeline || {};
  const items = t.items || [];
  const cursor = Number(t.cursor || 0);
  const unarchived = Number(t.unarchived || 0);
  const total = Number(t.total || 0);
  const windowSize = Number(t.window || 0);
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
        <div class="detail-title">全局时间线 <span class="badge gray">跨会话</span></div>
        <div class="sid-line">历史按全局游标合并，所有会话共用这一条</div>
      </div>
      <div class="row-actions">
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
      <div class="modal-section"><h3>最近 ${items.length} 条（共 ${total} 条）</h3>
        <div class="timeline-list">${rows || '<div class="empty">暂无消息</div>'}</div>
      </div>
    </div>
  </div>`;
  const scroll = qs(".detail-scroll", pane);
  if (scroll) scroll.scrollTop = scroll.scrollHeight;
}

async function openSessionDetail(sid) {
  if (!sid) return;
  state.selectedSession = sid;
  renderSessions();
  const pane = qs("#session-detail");
  if (!pane) return;
  pane.innerHTML = '<div class="empty detail-loading">加载中…</div>';
  try {
    const d = await api(`/api/sessions/${encodeURIComponent(sid)}/messages`);
    if (state.selectedSession !== sid) return;
    const s = d.session || {};
    const chats = (d.messages || []).map((m) => {
      const role = m.role === "assistant" ? "assistant" : "user";
      return `<div class="chat ${role}"><div class="chat-meta">${senderCell(m)} · ${esc(fmtTs(m.ts))}${msgFlag(m)}</div>${esc(m.content || "（无文本）")}</div>`;
    }).join("");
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
          <button class="btn ghost small" data-action="timeline-back">返回时间线</button>
          <button class="btn danger small" data-action="session-clear" data-sid="${esc(s.id || sid)}">清空消息</button>
          <button class="btn danger small" data-action="session-delete" data-sid="${esc(s.id || sid)}">删除会话</button>
        </div>
      </div>
      <div class="detail-stats">
        <span class="stat-chip">消息 <b>${s.message_count || 0}</b></span>
        <span class="stat-chip">待处理 <b>${s.waiting_count || 0}</b></span>
        <span class="stat-chip">作息 ${stateCell}</span>
      </div>
      <div class="detail-scroll">
        <div class="modal-section"><h3>最近消息</h3><div class="chat-list">${chats || '<div class="empty">暂无消息</div>'}</div></div>
        <div class="modal-section"><h3>最近出站</h3><div class="mini-list">${sendList(d.sends)}</div></div>
      </div>
    </div>`;
  } catch (err) {
    if (state.selectedSession !== sid) return;
    pane.innerHTML = `<div class="detail-empty"><p>${esc(err.message)}</p></div>`;
  }
}

function backToTimeline() {
  state.selectedSession = null;
  renderSessions();
  renderGlobalTimeline();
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

/* 删会话连它的定时任务一起删：任务到点会照着会话 id 找目标，留着就是往删掉的会话里发话 */
async function deleteSession(sid) {
  const ok = await confirmAction("删除会话",
    "将删除这条会话的消息、出站记录与它的定时任务，长期记忆保留。下次来消息会重新建立会话。",
    "删除");
  if (!ok) return;
  try {
    const r = await api(`/api/sessions/${encodeURIComponent(sid)}`, { method: "DELETE" });
    toast(`已删除会话：${r.messages || 0} 条消息 · ${r.tasks || 0} 个任务`, "success");
    state.selectedSession = null;
    await reloadPage("sessions");
    refreshShell();
  } catch (err) { toast(err.message, "error"); }
}
