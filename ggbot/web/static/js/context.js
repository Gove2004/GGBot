"use strict";

/* 上下文时间线一次拉多少条；「载入更早」按 before_id 往前翻 */
const CONTEXT_MSG_PAGE = 200;

/* 时间线筛选：关键词 / 会话 / 角色。条件保存在 state，控件在每次重画后按 state 回填，
 * 所以翻页、刷新都不会丢掉当前筛选。 */
function contextFilterHtml() {
  const f = state.contextFilter || {};
  const opts = state.sessions.map((s) =>
    `<option value="${esc(s.id)}"${s.id === f.session_id ? " selected" : ""}>${esc(s.label || labelFromKey(s.id))}</option>`
  ).join("");
  const roleOpt = (v, label) =>
    `<option value="${v}"${(f.role || "") === v ? " selected" : ""}>${label}</option>`;
  return `<div class="timeline-filter">
    <input id="context-q" class="input search-input" placeholder="搜索消息 / 昵称…" value="${esc(f.q || "")}">
    <select id="context-session" class="sel small-input"><option value="">全部会话</option>${opts}</select>
    <select id="context-role" class="sel small-input">${roleOpt("", "全部角色")}${roleOpt("user", "用户")}${roleOpt("assistant", "机器人")}</select>
  </div>`;
}

function contextQuery(extra) {
  const f = state.contextFilter || {};
  const p = new URLSearchParams(extra || {});
  if (f.q) p.set("q", f.q);
  if (f.session_id) p.set("session_id", f.session_id);
  if (f.role) p.set("role", f.role);
  return p.toString();
}

function setContextFilter(patch) {
  state.contextFilter = Object.assign({}, state.contextFilter, patch);
  state.contextSeq += 1;  // 作废还在路上的「载入更早」，别把旧口径拼进来
  reloadPage("context");
}

/* 上下文：跨会话合并的时间线，这里画的就是模型真正看到的那份历史。
   游标之后的条数就是还没提炼进记忆的那一段；「整理进记忆」只推游标，不删消息。 */
function renderContextPage(timeline) {
  state.context = timeline || {};
  renderContextTimeline();
}

/* keep 不为空时按「新增内容在顶部」保持视口：scrollTop 跟着长出来的高度往下挪 */
function renderContextTimeline(keep) {
  const pane = qs("#context-detail");
  if (!pane) return;
  // 筛选输入框在重画范围内：先记住焦点与光标，画完再放回去
  const active = document.activeElement;
  const focusId = active && pane.contains(active) ? active.id : "";
  const selStart = active && active.selectionStart;
  const selEnd = active && active.selectionEnd;
  const t = state.context || {};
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
        <div class="mini-text timeline-text">${msgText(m)}${attachHtml(m)}</div>
      </div>
    </div>`).join("");
  pane.innerHTML = `<div class="detail-inner">
    <div class="detail-head">
      <div>
        <div class="detail-title">上下文 <span class="badge gray">全局时间线</span></div>
        <div class="sid-line">历史按全局游标合并，所有会话共用这一条</div>
      </div>
      <div class="row-actions">
        <button class="btn ghost small" data-action="context-archive">整理进记忆</button>
      </div>
    </div>
    ${contextFilterHtml()}
    <div class="detail-stats">
      <span class="stat-chip">游标 <b>#${cursor}</b></span>
      <span class="stat-chip">游标之后 <b>${unarchived}</b></span>
      <span class="stat-chip">历史窗口 <b>${windowSize}</b></span>
      <span class="stat-chip">消息总数 <b>${total}</b></span>
    </div>
    <div class="detail-scroll">
      <div class="modal-section"><h3>${hasMore ? "已载入" : "最近"} ${items.length} 条（共 ${total} 条）</h3>
        ${hasMore ? msgMoreHtml("context-more", items.length, total) : ""}
        <div class="timeline-list">${rows || '<div class="empty">暂无消息</div>'}</div>
      </div>
    </div>
  </div>`;
  const scroll = qs(".detail-scroll", pane);
  if (scroll) {
    if (keep) scroll.scrollTop = keep.top + (scroll.scrollHeight - keep.height);
    else scroll.scrollTop = scroll.scrollHeight;
  }
  if (focusId) {
    const back = document.getElementById(focusId);
    if (back) {
      back.focus();
      if (selStart != null && back.setSelectionRange) back.setSelectionRange(selStart, selEnd);
    }
  }
}

/* 上下文往更早翻一页：只把更早的那段拼到已有 items 前面。
   发请求前领一个序号；回来时序号变了（筛选/重载/另一次翻页）就丢弃，避免重复拼接。 */
async function loadOlderContext() {
  const t = state.context || {};
  const items = t.items || [];
  if (!items.length) return;
  const seq = ++state.contextSeq;
  const btn = qs('[data-action="context-more"]');
  if (btn) { btn.disabled = true; btn.textContent = "载入中…"; }
  try {
    const d = await api(`/api/page/context?${contextQuery({
      before_id: items[0].id, limit: CONTEXT_MSG_PAGE })}`);
    if (seq !== state.contextSeq) return;
    const tl = d.timeline || {};
    const older = tl.items || [];
    const pane = qs("#context-detail");
    const scroll = pane ? qs(".detail-scroll", pane) : null;
    const keep = scroll ? { top: scroll.scrollTop, height: scroll.scrollHeight } : null;
    if (older.length) {
      t.items = older.concat(items);
      t.total = Number(tl.total || t.total) || t.total;
    }
    t.has_more = older.length ? !!tl.has_more : false;
    renderContextTimeline(keep);
  } catch (err) {
    if (seq !== state.contextSeq) return;
    toast(err.message, "error");
    if (btn) { btn.disabled = false; btn.textContent = "载入更早"; }
  }
}

/* 整理进记忆：把游标之后的全部历史提炼进长期记忆。
   消息保留（上下文照常看得到），推进的只有全局游标；条数多时要跑几十秒。 */
async function archiveContext() {
  const ok = await confirmAction("整理进记忆",
    "把全局游标之后的全部历史提炼进长期记忆，消息本身保留。条数多时要等一会儿，中途失败会停在失败处。",
    "开始整理");
  if (!ok) return;
  const btn = qs('[data-action="context-archive"]');
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "整理中…"; }
  try {
    const r = await api("/api/context/archive", { method: "POST", timeout: 5 * 60 * 1000 });
    toast(`${r.messages || 0} 条消息 → 记忆队列入队 ${r.queued || 0} 条，游标 #${r.cursor || 0}`, "success");
    await reloadPage("context");
    refreshShell();
  } catch (err) {
    toast(err.message, "error");
    if (btn) { btn.disabled = false; btn.textContent = label; }
  }
}