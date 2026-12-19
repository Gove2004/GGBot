"use strict";

/* 上下文页：按此刻的库与配置现算的一份实时上下文（系统提示词 + 工具 + 当前状态 +
   messages），不是历史请求列表。只挂在侧栏「上下文」页。 */

function contextMessageHtml(m, idx, total, d) {
  const role = String(m.role || "");
  const tags = [];
  if (idx === 0 && role === "system") tags.push('<span class="badge gray">系统提示词</span>');
  else if (idx > 0 && role === "system") tags.push('<span class="badge gray">衔接段</span>');
  if (idx === total - 1 && role === "user") {
    if (Number(d.pending_count) > 0) tags.push('<span class="badge on">本轮输入</span>');
    else if (d.life) tags.push('<span class="badge gray">当前状态</span>');
  }
  let body = String(m.content || "");
  if (m.tool_calls) body += (body ? "\n" : "") + JSON.stringify(m.tool_calls, null, 2);
  const toolId = m.tool_call_id ? `<span class="ctx-tool-id">${esc(m.tool_call_id)}</span>` : "";
  return `<div class="ctx-msg ctx-role-${esc(role)}">
    <div class="ctx-msg-head"><span class="ctx-role">#${idx + 1} ${esc(role)}</span>${tags.join("")}${toolId}</div>
    <pre class="ctx-pre">${esc(body)}</pre>
  </div>`;
}

function contextHtml(d) {
  const messages = d.messages || [];
  const tools = d.tools || [];
  const history = Number(d.history_count) || 0;
  const pending = Number(d.pending_count) || 0;
  const waiting = Number(d.waiting_total) || pending;
  const limit = Number(d.history_limit) || 0;
  const toolHtml = tools.length ? tools.map((t) => `<details class="ctx-tool">
      <summary><code>${esc(t.name)}</code><span>${esc(String(t.description || "").replace(/\s+/g, " ").trim())}</span></summary>
      <pre class="ctx-pre">${esc(JSON.stringify(t.parameters || {}, null, 2))}</pre>
    </details>`).join("") : '<p class="ctx-empty-inline">当前没有下发工具</p>';
  const lifeHtml = d.life
    ? `<pre class="ctx-pre">${esc(d.life)}</pre>`
    : '<p class="ctx-empty-inline">当前没有日程或状态注入</p>';
  const session = d.session_id ? sessChip(d.session_id, "tiny") : '<span class="badge gray">暂无会话</span>';
  return `<div class="card ctx-page">
    <div class="pane-head">
      <div>
        <h2>上下文 <span class="badge on">实时</span></h2>
        <div class="sid-line">${esc(d.ts || "—")} · ${session}</div>
      </div>
      <div class="head-ops">
        <button class="btn ghost small" data-action="context-archive">并入记忆</button>
        <button class="btn ghost small" data-action="refresh-context">刷新</button>
      </div>
    </div>
    <div class="ctx-live-body">
      <div class="detail-stats">
        <span class="stat-chip">消息 <b>${messages.length}</b></span>
        <span class="stat-chip">历史 <b>${history}${limit ? `/${limit}` : ""}</b></span>
        <span class="stat-chip">待处理 <b>${pending}${waiting > pending ? ` / 全局 ${waiting}` : ""}</b></span>
        <span class="stat-chip">工具 <b>${tools.length}</b></span>
        <span class="stat-chip">估算 <b>${Number(d.tokens) || 0}</b> tokens</span>
      </div>
      <div class="modal-section">
        <h3>系统提示词 · ${String(d.system_prompt || "").length} 字</h3>
        <pre class="ctx-pre ctx-prompt">${esc(d.system_prompt || "（无系统提示词）")}</pre>
      </div>
      <div class="modal-section">
        <h3>工具 · ${tools.length} 个</h3>
        <div class="ctx-tools">${toolHtml}</div>
      </div>
      <div class="modal-section">
        <h3>当前状态与日程</h3>
        ${lifeHtml}
      </div>
      <div class="modal-section">
        <h3>Messages · ${messages.length} 条</h3>
        <div class="ctx-messages">${messages.map((m, i) => contextMessageHtml(m, i, messages.length, d)).join("") || '<div class="empty">无消息</div>'}</div>
      </div>
    </div>
  </div>`;
}

/* 并入记忆：把全局游标之后的聊天记录分批提炼进长期记忆。
   消息本身保留，推进的只有全局游标；条数多时要跑一会儿，中途失败会停在失败处。 */
async function archiveContextHistory() {
  const ok = await confirmAction("并入记忆",
    "把全局游标之后的聊天记录提炼进长期记忆，消息本身保留。条数多时要等一会儿，中途失败会停在失败处。",
    "开始并入");
  if (!ok) return;
  const btn = qs('[data-action="context-archive"]');
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "并入中…"; }
  try {
    const r = await api("/api/context/archive", { method: "POST", timeout: 5 * 60 * 1000 });
    toast(`已并入 ${r.messages || 0} 条消息 → 入队 ${r.queued || 0} 条记忆，游标 #${r.cursor || 0}`, "success");
    await reloadPage("context");
    refreshShell();
  } catch (err) {
    toast(err.message, "error");
    if (btn) { btn.disabled = false; btn.textContent = label; }
  }
}

function renderContextPage(data) {
  state.context = data || {};
  const key = JSON.stringify(state.context);
  if (state.contextKey === key) return;
  state.contextKey = key;
  const html = contextHtml(state.context);
  qsa("[data-context-live]").forEach((box) => { box.innerHTML = html; });
}