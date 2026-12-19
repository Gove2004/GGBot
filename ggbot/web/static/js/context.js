"use strict";

/* 上下文页画的是「发给模型的这次请求」：系统提示词 + 工具 + 日程/状态注入 + messages，
   不是所有历史消息（消息记录在会话页，跨会话归档走 CLI / 接口）。 */

function contextKindBadge(kind) {
  return kind === "schedule"
    ? '<span class="badge warn">日程驱动</span>'
    : '<span class="badge gray">消息驱动</span>';
}

function contextListPreview(text) {
  return String(text || "").replace(/\s+/g, " ").trim() || "（空白）";
}

function renderContextList() {
  const body = qs("#context-list");
  if (!body) return;
  const d = state.context || {};
  const rows = d.requests || [];
  const sub = qs("#context-sub");
  if (sub) sub.textContent = rows.length ? `最近 ${d.total || rows.length} 次真实请求` : "每次发给模型的完整请求";
  body.innerHTML = rows.length ? rows.map((r) => `<button class="ws-item${r.id === state.contextSel ? " active" : ""}" data-action="context-view" data-id="${esc(r.id)}">
    <span class="ws-item-title">${sessChip(r.session_id, "tiny")}${contextKindBadge(r.kind)}</span>
    <span class="ws-item-sub">${esc(r.ts)} · ${esc(r.session || r.session_id)}</span>
    <span class="ws-item-sub">${Number(r.message_count) || 0} 条消息 · ${Number(r.tool_count) || 0} 个工具 · ~${Number(r.tokens) || 0} tokens</span>
    <span class="ws-item-sub ctx-list-preview">${esc(contextListPreview(r.preview))}</span>
  </button>`).join("") : '<div class="empty">还没有发过模型请求，下一次对话或日程触发后会出现在这里</div>';
}

function contextMessageHtml(m, idx, total) {
  const role = String(m.role || "");
  const tags = [];
  if (idx === 0 && role === "system") tags.push('<span class="badge gray">系统提示词</span>');
  if (idx === total - 1 && role === "user") tags.push('<span class="badge on">本轮输入</span>');
  let body = String(m.content || "");
  if (m.tool_calls) body += (body ? "\n" : "") + JSON.stringify(m.tool_calls, null, 2);
  const toolId = m.tool_call_id ? `<span class="ctx-tool-id">${esc(m.tool_call_id)}</span>` : "";
  return `<div class="ctx-msg ctx-role-${esc(role)}">
    <div class="ctx-msg-head"><span class="ctx-role">#${idx + 1} ${esc(role)}</span>${tags.join("")}${toolId}</div>
    <pre class="ctx-pre">${esc(body)}</pre>
  </div>`;
}

function renderContextDetail() {
  const pane = qs("#context-detail");
  if (!pane) return;
  const d = state.context || {};
  const req = d.selected;
  if (!req) {
    const empty = (d.requests || []).length ? "选择一次请求查看发给模型的上下文"
      : "还没有发过模型请求，等待下一次对话或日程触发";
    pane.innerHTML = `<div class="detail-empty"><p>${esc(empty)}</p></div>`;
    return;
  }
  const tools = req.tools || [];
  const messages = req.messages || [];
  const schedule = req.schedule;
  const baseLen = Math.max(0, Number(req.base_len) || 0);
  const history = Math.max(0, baseLen - 1);
  const toolHtml = tools.length ? tools.map((t) => `<details class="ctx-tool">
      <summary><code>${esc(t.name)}</code><span>${esc(contextListPreview(t.description))}</span></summary>
      <pre class="ctx-pre">${esc(JSON.stringify(t.parameters || {}, null, 2))}</pre>
    </details>`).join("") : '<p class="ctx-empty-inline">本次请求没有下发工具</p>';
  const scheduleParts = [];
  if (schedule) {
    scheduleParts.push(`<div class="ctx-kv"><span>日程</span><b>#${esc(schedule.id)} · ${esc(schedule.due || "—")}</b></div>
      <div class="ctx-kv"><span>正文</span><b>${esc(schedule.content || "—")}</b></div>
      ${schedule.action && schedule.action !== schedule.content
        ? `<div class="ctx-kv"><span>要做的事</span><b>${esc(schedule.action)}</b></div>` : ""}`);
  }
  if (req.life) {
    scheduleParts.push(`<div class="ctx-subhead">当前状态（日程块注入）</div><pre class="ctx-pre">${esc(req.life)}</pre>`);
  }
  const scheduleHtml = scheduleParts.length ? scheduleParts.join("")
    : '<p class="ctx-empty-inline">本次请求没有注入日程或当前状态块</p>';
  pane.innerHTML = `<div class="detail-inner">
    <div class="detail-head">
      <div>
        <div class="detail-title">请求上下文 ${contextKindBadge(req.kind)}</div>
        <div class="sid-line">${esc(req.ts)} · ${sessChip(req.session_id, "tiny")} ${esc(req.session || req.session_id)}</div>
      </div>
      <div class="row-actions">
        <button class="btn ghost small mobile-only" data-action="ws-back">返回列表</button>
      </div>
    </div>
    <div class="detail-stats">
      <span class="stat-chip">消息 <b>${messages.length}</b></span>
      <span class="stat-chip">历史 <b>${history}</b></span>
      <span class="stat-chip">本轮 <b>1</b></span>
      <span class="stat-chip">工具 <b>${tools.length}</b></span>
      <span class="stat-chip">估算 <b>${Number(req.tokens) || 0}</b> tokens</span>
    </div>
    <div class="detail-scroll">
      <div class="modal-section">
        <h3>系统提示词 · ${String(req.system_prompt || "").length} 字</h3>
        <pre class="ctx-pre ctx-prompt">${esc(req.system_prompt || "（无系统提示词）")}</pre>
      </div>
      <div class="modal-section">
        <h3>工具 · ${tools.length} 个</h3>
        <div class="ctx-tools">${toolHtml}</div>
      </div>
      <div class="modal-section">
        <h3>日程与状态</h3>
        ${scheduleHtml}
      </div>
      <div class="modal-section">
        <h3>Messages · ${messages.length} 条（发给模型的原样顺序）</h3>
        <div class="ctx-messages">${messages.map((m, i) => contextMessageHtml(m, i, messages.length)).join("") || '<div class="empty">无消息</div>'}</div>
      </div>
    </div>
  </div>`;
  const scroll = qs(".detail-scroll", pane);
  if (scroll) scroll.scrollTop = 0;
}

function renderContextPage(data) {
  state.context = data || {};
  state.contextSel = data && data.selected ? data.selected.id : null;
  renderContextList();
  renderContextDetail();
}

async function contextView(id) {
  state.contextSel = Number(id) || id;
  await reloadPage("context", { rid: id });
  wsShow("context");
}

if (typeof WS_BACK === "object") {
  WS_BACK.context = () => {
    state.contextSel = null;
    renderContextList();
  };
}