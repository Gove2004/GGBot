"use strict";

/* ================= 记忆 ================= */
/* 记忆就是一本平铺的台账：不分类别、不按人归属。 */

/* 合并相似：相似关系由后端自动识别（向量/关键词 + 同人同会话范围），面板只负责预览与确认。 */

/* 记忆页一次拿到 {items,total,queue,searched}。
   searched 是后端说的「这批按相关度检索」，只影响表头文案，列表始终平铺。 */
function renderMemories(d) {
  state.memQueue = d.queue || null;
  paintMemories(d.items || [], d.total, d.searched);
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
  const current = state.memSel != null && String(m.id) === String(state.memSel)
    ? ' aria-current="true"' : "";
  return `<li class="mem-item" data-id="${esc(m.id)}">
    <div class="mem-score"><div class="score">${esc(day)}</div>${rel}</div>
    <div class="mem-main">
      <button class="mem-open" data-action="memory-view" data-id="${esc(m.id)}"${current}>${esc(m.content)}</button>
      <div class="mem-meta muted small">写入 ${esc(ts || "—")} · ${expire}</div>
    </div>
  </li>`;
}

/* 一律平铺：检索结果保持相关度顺序，普通列表保持写入时间倒序。 */
function paintMemories(items, total, isSearch) {
  state.memItems = items || [];
  state.memTotal = total;
  state.memIsSearch = !!isSearch;
  // 筛选后原来选中的条目可能已经不在这批结果里：清掉选中，别让详情和列表各说各的
  if (state.memSel && !state.memItems.some((x) => String(x.id) === String(state.memSel))) {
    state.memSel = null;
  }
  memHead(total, isSearch);
  const body = qs("#mem-body");
  body.innerHTML = state.memItems.length
    ? state.memItems.map(memRow).join("")
    : `<li class="empty">${isSearch ? "没有匹配的记忆" : "暂无记忆"}</li>`;
  renderMemoryDetail();
}

/* 选中一条记忆：高亮列表行，右栏铺开详情；手机再推到详情层 */
function openMemoryDetail(id) {
  // 列表 data-id 和 SQLite 主键不一定是同一种类型：统一成字符串再比，否则详情永远找不到
  id = String(id);
  state.memSel = id;
  qsa("#mem-body .mem-item").forEach((el) => {
    const on = el.dataset.id === id;
    el.classList.toggle("active", on);
    const btn = el.querySelector(".mem-open");
    if (btn) {
      if (on) btn.setAttribute("aria-current", "true");
      else btn.removeAttribute("aria-current");
    }
  });
  renderMemoryDetail();
  wsShow("memory");
}

function renderMemoryDetail() {
  const pane = qs("#memory-detail");
  if (!pane) return;
  const m = (state.memItems || []).find((x) => String(x.id) === String(state.memSel));
  if (!m) {
    pane.innerHTML = '<div class="detail-empty"><p>选择一条记忆查看详情</p></div>';
    return;
  }
  const rel = m.score != null ? `<span class="stat-chip">相关 <b>${Number(m.score).toFixed(3)}</b></span>` : "";
  const expire = m.expires_at
    ? `到期 ${esc(String(m.expires_at).slice(0, 10))}${m.expired ? ' <span class="badge fail">已过</span>' : ""}`
    : "不过期";
  pane.innerHTML = `<div class="detail-inner">
    <div class="detail-head">
      <div>
        <div class="detail-title">记忆详情</div>
        <div class="sid-line">${esc(m.id || "")}</div>
      </div>
      <div class="row-actions">
        <button class="btn ghost small mobile-only" data-action="ws-back">返回列表</button>
        <button class="btn ghost small" data-action="memory-edit" data-id="${esc(m.id)}">编辑</button>
        <button class="btn danger small" data-action="memory-delete" data-id="${esc(m.id)}">删除</button>
      </div>
    </div>
    <div class="detail-stats">
      <span class="stat-chip">写入 <b>${esc(String(m.ts || "—"))}</b></span>
      ${rel}
    </div>
    <div class="detail-scroll">
      <div class="summary-box mem-content">${esc(m.content)}</div>
      <p class="muted small">${expire}</p>
    </div>
  </div>`;
}

if (typeof WS_BACK === "object") {
  WS_BACK.memory = () => {
    state.memSel = null;
    qsa("#mem-body .mem-item").forEach((el) => {
      el.classList.remove("active");
      const btn = el.querySelector(".mem-open");
      if (btn) btn.removeAttribute("aria-current");
    });
    renderMemoryDetail();
  };
}

/* 写入收进弹窗：中栏只留检索与列表，不再摆一整排输入框 */
function openMemoryNew() {
  openModal(
    "写入记忆",
    `<label class="field"><span>内容</span><textarea id="mem-add" rows="3" placeholder="例如：小明周五前要交稿"></textarea></label>
     <label class="field"><span>到期日</span><input id="mem-add-expires" class="input" type="date"><span class="muted small">留空表示不过期</span></label>`,
    `<button class="btn ghost" data-action="modal-close">取消</button>
     <button class="btn primary" data-action="memory-add">写入</button>`
  );
  qs("#mem-add")?.focus();
}

async function addMemory() {
  const input = qs("#mem-add");
  const content = (input?.value || "").trim();
  if (!content) { toast("内容不能为空", "error"); return; }
  const body = { content };
  const expires = qs("#mem-add-expires")?.value;
  if (expires) body.expires_at = expires;
  try {
    const r = await api("/api/memories", { method: "POST", body });
    closeModal();
    toast("已记入整理队列，后台每分钟处理一条", "success");
    reloadPage();
    refreshShell();
  } catch (err) { toast(err.message, "error"); }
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
     <label class="field"><span>到期日</span><input id="mem-edit-expires" class="input" type="date" value="${esc((item.expires_at || "").slice(0, 10))}"><span class="muted small">留空表示不过期</span></label>`,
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
      `<p class="card-sub">自动识别到 ${groups.length} 组相似记忆（阈值 ${r.threshold ?? "自动"}）。确认后每组交给模型综合成一条，保留最新写入的条目载体，其余条目删除；后台每分钟最多处理一组。</p>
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
