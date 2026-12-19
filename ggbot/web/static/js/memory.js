"use strict";

/* ================= 记忆 =================
 * 侧栏只有一个「记忆」按钮：顶部两个子视图——长期记忆台账（单页平铺）与请求上下文（左列表右详情）。
 * 台账不分类别、不按人归属；每行直接放内容、写入/到期与编辑/删除，不再为同一条内容再开一层详情。 */

/* 记忆页一次拿到 {items,total,queue,searched}。
   searched 是后端说的「这批按相关度检索」，只影响表头文案，列表始终平铺。 */
function renderMemories(d) {
  state.memQueue = d.queue || null;
  paintMemories(d.items || [], d.total, d.searched);
}

/* 切换「长期记忆 / 请求上下文」只动视图与轮询入口，两个子视图各自独立拉数据。 */
function applyMemoryTab(tab) {
  const t = tab === "context" ? "context" : "memory";
  state.memoryTab = t;
  if (state.page === "memory") state.wsPage = t === "context" ? "context" : "memory";
  const pane = qs("#memory-pane");
  const ctx = qs("#context-pane");
  if (!pane || !ctx) return;
  pane.classList.toggle("hidden", t !== "memory");
  ctx.classList.toggle("hidden", t !== "context");
  qsa('[data-action="memory-tab"]').forEach((b) => {
    const on = b.dataset.tab === t;
    b.classList.toggle("active", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
  });
  if (t === "context") {
    const ws = qs('.master-detail[data-ws="context"]');
    if (ws) ws.classList.remove("show-detail");
  }
}

function setMemoryTab(tab) {
  applyMemoryTab(tab);
  setMobileLevel("list");
  reloadPage(state.memoryTab === "context" ? "context" : "memory");
}

function memHead(total, isSearch) {
  const q = state.memQueue || {};
  const parts = [isSearch
    ? `检索 “${state.memoryQuery}” · ${state.memItems.length} 条结果`
    : `共 ${total == null ? state.memItems.length : total} 条`];
  if (Number(q.pending) > 0) parts.push(`整理队列 ${Number(q.pending)} 条`);
  if (Number(q.failed) > 0) parts.push(`失败 ${Number(q.failed)} 条`);
  if (q.last_at) {
    const t = new Date(Number(q.last_at) * 1000).toLocaleTimeString("zh-CN", { hour12: false });
    parts.push(`上次处理 ${t}`);
  }
  qs("#mem-total").textContent = parts.join(" · ");
}

function memRow(m) {
  const ts = String(m.ts || "");
  const day = ts ? ts.slice(5, 10) : "—";
  const rel = m.score != null ? `<div class="score">相关 ${Number(m.score).toFixed(3)}</div>` : "";
  const expire = m.expires_at
    ? `到期 ${esc(String(m.expires_at).slice(0, 10))}${m.expired ? ' <span class="badge fail">已过</span>' : ""}`
    : "不过期";
  return `<li class="mem-item" data-id="${esc(m.id)}">
    <div class="mem-score"><div class="score">${esc(day)}</div>${rel}</div>
    <div class="mem-main">
      <div class="mem-text">${esc(m.content)}</div>
      <div class="mem-meta muted">写入 ${esc(ts || "—")} · ${expire}</div>
    </div>
    <div class="row-actions mem-actions">
      <button class="btn ghost small" data-action="memory-edit" data-id="${esc(m.id)}">编辑</button>
      <button class="btn danger small" data-action="memory-delete" data-id="${esc(m.id)}">删除</button>
    </div>
  </li>`;
}

/* 一律平铺：检索结果保持相关度顺序，普通列表保持写入时间倒序。 */
function paintMemories(items, total, isSearch) {
  state.memItems = items || [];
  state.memTotal = total;
  state.memIsSearch = !!isSearch;
  memHead(total, isSearch);
  const body = qs("#mem-body");
  body.innerHTML = state.memItems.length
    ? state.memItems.map(memRow).join("")
    : `<li class="empty">${isSearch ? "没有匹配的记忆" : "暂无记忆"}</li>`;
}

async function searchMemories() {
  state.memoryQuery = qs("#mem-q").value.trim();
  state.memoryUseSearch = !!state.memoryQuery;
  await reloadPage("memory");
}

function openMemoryEdit(id) {
  const item = state.memItems.find((x) => String(x.id) === String(id));
  if (!item) return;
  openModal(
    "编辑记忆",
    `<label class="field"><span>内容</span><textarea id="mem-edit-content">${esc(item.content)}</textarea></label>
     <label class="field"><span>到期日</span><input id="mem-edit-expires" class="input" type="date" value="${esc((item.expires_at || "").slice(0, 10))}" title="留空表示不过期"></label>`,
    `<button class="btn ghost" data-action="modal-close">取消</button>
     <button class="btn primary" data-action="memory-save" data-id="${esc(id)}">保存</button>`
  );
}

async function saveMemory(id) {
  const content = qs("#mem-edit-content").value.trim();
  if (!content) { toast("内容不能为空", "error"); return; }
  try {
    await api(`/api/memories/${encodeURIComponent(id)}`, {
      method: "PUT",
      body: {
        content,
        expires_at: qs("#mem-edit-expires").value || "",
      },
    });
    closeModal();
    toast("记忆已更新", "success");
    reloadPage();
  } catch (err) { toast(err.message, "error"); }
}

async function deleteMemory(id) {
  const ok = await confirmAction("删除记忆", "删除后无法恢复，确定继续？", "删除");
  if (!ok) return;
  try {
    await api(`/api/memories/${encodeURIComponent(id)}`, { method: "DELETE" });
    toast("记忆已删除", "success");
    reloadPage();
    refreshShell();
  } catch (err) { toast(err.message, "error"); }
}

/* ---------- 合并相似 ---------- */

async function openMemoryMergeSimilar() {
  const btn = qs('[data-action="memory-merge-similar"]');
  if (btn) btn.disabled = true;
  try {
    const r = await api("/api/memories/similar", { method: "POST" });
    const groups = r.groups || [];
    if (!groups.length) {
      toast(`没有发现相似记忆（阈值 ${r.threshold ?? "自动"}）`, "success");
      return;
    }
    const rows = groups.map((g, i) => `<div class="modal-section">
      <h3>第 ${i + 1} 组 · ${g.ids.length} 条 · 相似 ${Number(g.score).toFixed(2)}${g.subject ? " · " + esc(g.subject) : ""}</h3>
      <ul class="mem-similar-list">${g.contents.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>
    </div>`).join("");
    openModal(
      "合并相似记忆",
      `<p class="card-sub">识别到 ${groups.length} 组相似记忆（阈值 ${r.threshold ?? "自动"}）。确认后交模型综合成一条，后台每分钟最多处理一组。</p>
       <div class="mem-similar-groups">${rows}</div>`,
      `<button class="btn ghost" data-action="modal-close">取消</button>
       <button class="btn primary" data-action="memory-merge-similar-save">登记 ${groups.length} 组</button>`
    );
  } catch (err) {
    toast(err.message, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function saveMemoryMergeSimilar() {
  try {
    const r = await api("/api/memories/merge-similar", { method: "POST" });
    closeModal();
    const q = Number(r.queued) || 0;
    const note = q
      ? `已登记 ${q} 组合并任务（待处理 ${Number(r.pending) || q} 条）`
      : `这些合并任务已在队列中（待处理 ${Number(r.pending) || 0} 条）`;
    toast(note, "success");
    reloadPage();
    refreshShell();
  } catch (err) {
    toast(err.message, "error");
  }
}
