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
  const baseLen = Number(d.base_len) || 0;
  const newCount = Math.max(0, messages.length - baseLen);
  const tokens = Number(d.tokens) || 0;
  const budget = Number(d.budget_tokens) || 0;
  const pct = budget > 0 ? Math.round((tokens / budget) * 100) : 0;
  const memHits = Number(d.memory_hits) || 0;
  const tp = d.token_parts || {};
  const tokenParts = `人设 <b>${Number(tp.prompt) || 0}</b> · 历史 <b>${Number(tp.history) || 0}</b> · 本轮 <b>${Number(tp.tail) || 0}</b> tokens`;
  const toolHtml = tools.length ? tools.map((t) => `<details class="ctx-tool" data-fold-key="tool:${esc(t.name)}">
      <summary><code>${esc(t.name)}</code><span>${esc(String(t.description || "").replace(/\s+/g, " ").trim())}</span></summary>
      <pre class="ctx-pre">${esc(JSON.stringify(t.parameters || {}, null, 2))}</pre>
    </details>`).join("") : '<p class="ctx-empty-inline">当前没有下发工具</p>';
  const lifeHtml = d.life
    ? `<pre class="ctx-pre">${esc(d.life)}</pre>`
    : '<p class="ctx-empty-inline">当前没有日程或状态注入</p>';
  const session = d.session_id ? sessChip(d.session_id, "tiny") : '<span class="badge gray">暂无会话</span>';
  const archiving = !!state.contextArchiving;
  const archiveLabel = archiving
    ? (state.contextArchiveDone ? `并入中 ${state.contextArchiveDone} 条…` : "并入中…")
    : "并入记忆";
  return `<div class="card ctx-page">
    <div class="pane-head">
      <div>
        <h2>上下文 <span class="badge on">实时</span></h2>
        <div class="sid-line"><span data-ctx-ts>${esc(d.ts || "—")}</span> · ${session}</div>
      </div>
      <div class="head-ops">
        <button class="btn ghost small" data-action="context-archive"${archiving ? " disabled" : ""}>${archiveLabel}</button>
        <button class="btn ghost small" data-action="refresh-context">刷新</button>
      </div>
    </div>
    <div class="ctx-live-body">
      <div class="detail-stats">
        <span class="stat-chip">消息 <b>${messages.length}</b>（前缀 ${baseLen} · 本轮 ${newCount}）</span>
        <span class="stat-chip">历史 <b>${history}${limit ? `/${limit}` : ""}</b></span>
        <span class="stat-chip">待处理 <b>${pending}${waiting > pending ? ` / 全局 ${waiting}` : ""}</b></span>
        <span class="stat-chip">工具 <b>${tools.length}</b></span>
        ${memHits > 0 ? `<span class="stat-chip">注入记忆 <b>${memHits}</b></span>` : ""}
        <span class="stat-chip">估算 <b>${tokens}</b>${budget ? ` / 预算 ${budget}（${pct}%）` : ""} tokens</span>
        <div class="ctx-token-parts">${tokenParts}</div>
      </div>
      <details class="ctx-fold" data-fold-key="prompt" open>
        <summary><h3>系统提示词 · ${String(d.system_prompt || "").length} 字</h3></summary>
        <pre class="ctx-pre ctx-prompt">${esc(d.system_prompt || "（无系统提示词）")}</pre>
      </details>
      <details class="ctx-fold" data-fold-key="tools" open>
        <summary><h3>工具 · ${tools.length} 个</h3></summary>
        <div class="ctx-tools">${toolHtml}</div>
      </details>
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

/* 并入记忆：后台遍历各会话归档并轮询进度；限流由后端按 Retry-After 长退避，不把 429 直接甩给用户。 */
function paintContextArchiveButton() {
  const archiving = !!state.contextArchiving;
  const label = archiving
    ? (state.contextArchiveDone ? `并入中 ${state.contextArchiveDone} 条…` : "并入中…")
    : "并入记忆";
  qsa('[data-action="context-archive"]').forEach((btn) => {
    btn.disabled = archiving;
    btn.textContent = label;
  });
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function archiveContextHistory() {
  if (state.contextArchiving) return;
  const ok = await confirmAction("并入记忆",
    "把各会话游标之后的聊天记录提炼进长期记忆，消息本身保留。条数多或触发模型限流时会自动等待重试，可放着让它跑完。",
    "开始并入");
  if (!ok) return;
  state.contextArchiving = true;
  state.contextArchiveDone = 0;
  paintContextArchiveButton();
  try {
    await api("/api/context/archive/start", { method: "POST" });
    let st = null;
    while (true) {
      st = await api("/api/context/archive/status");
      state.contextArchiveDone = Number(st && st.messages) || 0;
      if (!st || !st.running) break;
      paintContextArchiveButton();
      await sleep(1500);
    }
    if (st && st.ok) {
      toast(`已并入 ${st.messages || 0} 条消息 → 入队 ${st.queued || 0} 条记忆`, "success");
    } else {
      toast((st && st.error) || "并入失败", "error");
    }
  } catch (err) {
    toast(err.message, "error");
  } finally {
    state.contextArchiving = false;
    state.contextArchiveDone = 0;
    paintContextArchiveButton();
    reloadPage("context");
    refreshShell();
  }
}

/* 轮询只改时间戳时不重建 DOM：保留折叠状态、滚动位置与按钮禁用态。 */
function contextSnapshotKey(d) {
  const copy = Object.assign({}, d || {});
  delete copy.ts;
  return JSON.stringify(copy);
}

function renderContextPage(data) {
  const next = data || {};
  state.context = next;
  const boxes = qsa("[data-context-live]");
  const key = contextSnapshotKey(next);
  if (state.contextKey === key) {
    boxes.forEach((box) => {
      const ts = box.querySelector("[data-ctx-ts]");
      if (ts) ts.textContent = next.ts || "—";
    });
    paintContextArchiveButton();
    return;
  }
  state.contextKey = key;
  const folds = {};
  let scrollTop = 0;
  const first = boxes[0];
  if (first) {
    qsa("details[data-fold-key]", first).forEach((d) => {
      folds[d.dataset.foldKey] = d.open;
    });
    const body = first.querySelector(".ctx-live-body");
    if (body) scrollTop = body.scrollTop;
  }
  const html = contextHtml(next);
  boxes.forEach((box) => {
    box.innerHTML = html;
    qsa("details[data-fold-key]", box).forEach((d) => {
      const k = d.dataset.foldKey;
      if (Object.prototype.hasOwnProperty.call(folds, k)) d.open = folds[k];
    });
    const body = box.querySelector(".ctx-live-body");
    if (body && scrollTop) body.scrollTop = scrollTop;
  });
  paintContextArchiveButton();
}