"use strict";

/* 会话详情一次拉多少条；「载入更早」按 before_id 往前翻，不重拉最新那段 */
const SESSION_MSG_PAGE = 100;

const SESSION_EMPTY = `<div class="detail-empty">
  <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16v11H8l-4 4V5Z"/></svg>
  <p>选择会话查看消息</p>
</div>`;

/* 附件视图：后端只给 kind/url/filename/size/asr_text，local_path 不出服务端。
 * 图片/语音/视频直接嵌播放器，其余是下载链接；文件过期（url 为空）退成纯文本占位。 */
function attachHtml(m) {
  const list = Array.isArray(m.attachments) ? m.attachments : [];
  if (!list.length) return "";
  const items = list.map((a) => {
    const kind = a.kind || "文件";
    const name = esc(a.filename || kind);
    const url = a.url ? esc(a.url) : "";
    const size = a.size ? ` · ${fmtBytes(a.size)}` : "";
    if (!url) return `<span class="attach-chip muted">${esc(kind)} · ${name}${size}（已过期）</span>`;
    if (kind === "图片") {
      return `<a class="attach-image" href="${url}" target="_blank" rel="noopener" title="${name}">
        <img src="${url}" alt="${name}" loading="lazy">
        <span class="attach-chip">图片 · ${name}${size}</span></a>`;
    }
    if (kind === "语音") {
      return `<div class="attach-audio"><audio controls preload="none" src="${url}"></audio>
        ${a.asr_text ? `<span class="muted">${esc(a.asr_text)}</span>` : ""}</div>`;
    }
    if (kind === "视频") {
      return `<video class="attach-video" controls preload="none" src="${url}"></video>`;
    }
    return `<a class="attach-chip" href="${url}" target="_blank" rel="noopener">${esc(kind)} · ${name}${size}</a>`;
  }).join("");
  return `<div class="msg-attachments">${items}</div>`;
}

function msgText(m) {
  if (m.content) return esc(m.content);
  return (Array.isArray(m.attachments) && m.attachments.length) ? "" : "（无文本）";
}

/* 手机上列表与详情互斥：选中会话时给 .master-detail 挂 show-detail（样式只在窄屏生效） */
function sessionsPane() {
  return qs("#page-sessions .master-detail");
}

function showSessionDetail(on) {
  const pane = sessionsPane();
  if (pane) pane.classList.toggle("show-detail", !!on);
  if (on) setMobileLevel("detail");
}

function msgMoreHtml(action, shown, total) {
  return `<div class="msg-more">
    <button class="btn ghost small" data-action="${action}">载入更早</button>
    <span class="muted">已载入 ${shown}${total ? ` / ${total}` : ""} 条</span>
  </div>`;
}

/* ================= 会话 ================= */
/* 会话清单是会话、上下文、日程等页共用的一份数据：写进 state 后，列表与下拉都从它画 */
function setSessionOptions(rows) {
  state.sessions = Array.isArray(rows) ? rows : [];
  populateSessionSelects();
}
function setSessions(rows, total) {
  setSessionOptions(rows);
  state.sessionsTotal = Number(total) || 0;
  renderSessionsPage();
}

function resetSessionDetail() {
  const pane = qs("#session-detail");
  if (pane) pane.innerHTML = SESSION_EMPTY;
}

/* 「会话」页只列真实会话：选中的会话还在就保持不动，被删了则回到空详情。 */
function renderSessionsPage() {
  renderSessions();
  if (state.selectedSession && state.sessions.some((s) => s.id === state.selectedSession)) {
    showSessionDetail(true);
    openSessionDetail(state.selectedSession);
    return;
  }
  state.selectedSession = null;
  state.sessionMeta = null;
  state.sessionMsgs = [];
  state.sessionTotal = 0;
  state.sessionHasMore = false;
  showSessionDetail(false);
  resetSessionDetail();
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
    const preview = s.last_message || "—";
    const active = s.id === state.selectedSession;
    return `<button class="session-item${active ? " active" : ""}" data-action="session-view" data-sid="${esc(s.id)}">
      <span class="session-top">${sessChip(s.id)}</span>
      <span class="session-preview">${esc(preview)}</span>
      <span class="session-meta">
        <span>${s.message_count || 0} 条</span>
        ${s.waiting_count ? `<span class="warn">${s.waiting_count} 待处理</span>` : ""}
        <span>${esc(fmtTs(s.last_ts || s.updated_at))}</span>
      </span>
    </button>`;
  }).join("");
  if (!rows.length) list.innerHTML = `<div class="empty">${q ? "没有匹配的会话" : "暂无会话"}</div>`;
  const note = qs("#sessions-total");
  if (note) {
    const total = Number(state.sessionsTotal || state.sessions.length || 0);
    const shown = state.sessions.length;
    note.textContent = total > shown ? `仅显示最近 ${shown} 个会话，共 ${total} 个` : "";
  }
  list.scrollTop = top;
}

function populateSessionSelects() {
  const opts = state.sessions.map((s) =>
    `<option value="${esc(s.id)}">${esc(s.label || labelFromKey(s.id))} · ${esc(String(s.id).split(":")[1] || "").slice(0, 4)}</option>`
  ).join("");
  // 日程页：空 = 全部会话。保留当前选择。
  const fill = (sel, head) => {
    const el = qs(sel);
    if (!el) return;
    const cur = el.value;
    el.innerHTML = `<option value="">${head}</option>${opts}`;
    if (cur && Array.from(el.options).some((o) => o.value === cur)) el.value = cur;
  };
  fill("#schedule-session", "全部会话");
}

/* 一条用户消息的三种待人看的结果；已回过的和助手自己的话不标 */
const REPLY_FLAG = { waiting: "待处理", failed: "回复失败", skipped: "没接话" };

function msgFlag(m) {
  if (m.role === "assistant") return "";
  const label = REPLY_FLAG[m.reply_state];
  return label ? ` · ${esc(label)}` : "";
}

function chatRow(m) {
  const role = m.role === "assistant" ? "assistant" : "user";
  return `<div class="chat ${role}"><div class="chat-meta">${senderCell(m)} · ${esc(fmtTs(m.ts))}${msgFlag(m)}</div>${msgText(m)}${attachHtml(m)}</div>`;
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
  const archSid = s.id || sid;
  const arch = state.sessionArchiving;
  const archOn = !!(arch && arch.sid === archSid && arch.running);
  pane.innerHTML = `<div class="detail-inner">
    <div class="detail-head">
      <div>
        <div class="detail-title">${sessChip(s.id || sid)}</div>
        <div class="sid-line">${esc(s.id || sid)}</div>
      </div>
      <div class="row-actions">
        <button class="btn small" data-action="session-archive" data-sid="${esc(archSid)}"${archOn ? " disabled" : ""}>${archOn ? `归入中 ${arch.messages || 0} 条…` : "归入记忆"}</button>
        <button class="btn danger small" data-action="session-clear" data-sid="${esc(s.id || sid)}">清空消息</button>
        <button class="btn danger small" data-action="session-delete" data-sid="${esc(s.id || sid)}">删除会话</button>
      </div>
    </div>
    <div class="detail-stats">
      <span class="stat-chip">消息 <b>${total}</b></span>
      <span class="stat-chip">待处理 <b>${s.waiting_count || 0}</b></span>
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
  const seq = ++state.sessionSeq;
  state.selectedSession = sid;
  showSessionDetail(true);
  renderSessions();
  const pane = qs("#session-detail");
  if (!pane) return;
  pane.innerHTML = '<div class="empty detail-loading">加载中…</div>';
  try {
    const d = await api(`/api/sessions/${encodeURIComponent(sid)}/messages?limit=${SESSION_MSG_PAGE}`);
    if (state.selectedSession !== sid || seq !== state.sessionSeq) return;
    state.sessionMeta = d.session || {};
    state.sessionMsgs = d.messages || [];
    state.sessionTotal = Number(d.total || state.sessionMeta.message_count || 0);
    state.sessionHasMore = state.sessionMsgs.length < state.sessionTotal;
    paintSessionDetail();
  } catch (err) {
    if (state.selectedSession !== sid || seq !== state.sessionSeq) return;
    pane.innerHTML = `<div class="detail-empty"><p>${esc(err.message)}</p></div>`;
  }
}

/* 会话详情往更早翻一页，把结果拼到已有消息前面；同样用序号丢弃过期结果 */
async function loadOlderSessionMessages() {
  const sid = state.selectedSession;
  const msgs = state.sessionMsgs || [];
  if (!sid || !msgs.length) return;
  const seq = ++state.sessionSeq;
  const btn = qs('[data-action="session-more"]');
  if (btn) { btn.disabled = true; btn.textContent = "载入中…"; }
  try {
    const d = await api(`/api/sessions/${encodeURIComponent(sid)}/messages?before_id=${msgs[0].id}&limit=${SESSION_MSG_PAGE}`);
    if (state.selectedSession !== sid || seq !== state.sessionSeq) return;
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
    if (state.selectedSession !== sid || seq !== state.sessionSeq) return;
    toast(err.message, "error");
    if (btn) { btn.disabled = false; btn.textContent = "载入更早"; }
  }
}

function backToSessions() {
  state.sessionSeq += 1;  // 详情请求还在路上就作废，别让它回来覆盖空详情
  state.selectedSession = null;
  state.sessionMsgs = [];
  renderSessions();
  resetSessionDetail();
  showSessionDetail(false);
  setMobileLevel("list");
}

if (typeof WS_BACK === "object") WS_BACK.sessions = () => backToSessions();

/* 清空单个会话的消息：上下文里的其它会话不受影响，长期记忆也不动。 */
async function clearSession(sid) {
  const ok = await confirmAction("清空消息", `将删除该会话的全部消息与出站记录；其它会话的上下文和长期记忆不受影响。`, "清空");
  if (!ok) return;
  try {
    const r = await api(`/api/sessions/${encodeURIComponent(sid)}/context`, { method: "DELETE" });
    toast(`已清空 ${r.messages || 0} 条消息`, "success");
    if (state.page === "sessions") await reloadPage("sessions");
    refreshShell();
  } catch (err) { toast(err.message, "error"); }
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
    if (state.sessionArchiving && state.sessionArchiving.sid === sid) stopSessionArchive(true);
    state.selectedSession = null;
    if (state.page === "sessions") await reloadPage("sessions");
    refreshShell();
  } catch (err) { toast(err.message, "error"); }
}

/* 把该会话游标之后的全部历史提炼进长期记忆：消息本身保留，只推进该会话的归档游标。
 * 后台任务由后端起、每 1.5s 读一次状态；轮询只改按钮文案，不整块重画详情（保留翻过的更早消息与滚动位置）。 */
/* 状态里只记当前这一个归档（换会话再归档上一份轮询会在下一轮自行退出）；
 * 删会话时按需掐掉定时器并清状态，避免删完还去读一个不存在的会话 */
function stopSessionArchive(clearState) {
  if (clearState) {
    if (state.sessionArchiveTimer) { clearTimeout(state.sessionArchiveTimer); state.sessionArchiveTimer = 0; }
    state.sessionArchiving = null;
  }
}

function paintSessionArchiveBtn() {
  const btn = qs('#session-detail [data-action="session-archive"]');
  if (!btn) return;
  const cur = state.sessionArchiving;
  const on = !!(cur && cur.sid === btn.dataset.sid && cur.running);
  btn.disabled = on;
  btn.textContent = on ? `归入中 ${cur.messages || 0} 条…` : "归入记忆";
}

async function archiveSession(sid) {
  const ok = await confirmAction("归入记忆",
    "把这个会话归档游标之后的聊天记录提炼进长期记忆；消息本身保留，只推进该会话的归档游标。条数多或触发模型限流时会自动等待重试，可放着让它跑完。",
    "归入");
  if (!ok) return;
  const btn = qs('#session-detail [data-action="session-archive"]');
  if (btn) btn.disabled = true;
  let st;
  try {
    st = await api(`/api/sessions/${encodeURIComponent(sid)}/archive/start`, { method: "POST" });
  } catch (err) {
    toast(err.message, "error");
    paintSessionArchiveBtn();
    return;
  }
  state.sessionArchiving = {
    sid, running: true, messages: Number(st.messages || 0), queued: Number(st.queued || 0),
  };
  paintSessionArchiveBtn();
  const poll = async () => {
    const cur = state.sessionArchiving;
    if (!cur || cur.sid !== sid) return;
    let s;
    try {
      s = await api(`/api/sessions/${encodeURIComponent(sid)}/archive/status`);
    } catch (err) {
      if (state.sessionArchiving !== cur) return;  // 过期轮询别把后来会话的状态清掉
      stopSessionArchive(true);
      paintSessionArchiveBtn();
      toast(err.message, "error");
      return;
    }
    if (state.sessionArchiving !== cur) return;  // 轮询期间被删会话/重开，丢弃过期读数
    cur.messages = Number(s.messages || 0);
    cur.queued = Number(s.queued || 0);
    cur.running = !!s.running && !Number(s.finished_at || 0);
    if (cur.running) {
      paintSessionArchiveBtn();
      state.sessionArchiveTimer = setTimeout(poll, 1500);
      return;
    }
    stopSessionArchive(true);
    paintSessionArchiveBtn();
    if (s.ok) {
      toast(cur.messages ? `已归入 ${cur.messages} 条消息 → 入队 ${cur.queued} 条记忆` : "没有新消息需要归入",
        "success");
    } else {
      toast(s.error || "归入记忆失败", "error");
    }
    refreshShell();
  };
  state.sessionArchiveTimer = setTimeout(poll, 1500);
}