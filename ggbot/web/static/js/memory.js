"use strict";

/* ================= 记忆 ================= */
/* 记忆就是一本平铺的台账：不分类别、不按人归属。
   重要度的 ★ 区间由后端 importance_min|max 决定，面板不留第二份手写的数。 */
function importanceOptions(selected) {
  const lo = state.memImpMin ?? 1, hi = state.memImpMax ?? 5;
  const out = [];
  for (let i = lo; i <= hi; i++) {
    out.push(`<option value="${i}"${i === Number(selected) ? " selected" : ""}>${"★".repeat(i)}</option>`);
  }
  return out.join("");
}
function clampImportance(value) {
  const lo = state.memImpMin ?? 1, hi = state.memImpMax ?? 5;
  const n = Number(value) || lo;
  return Math.max(lo, Math.min(hi, n));
}

/* 合并相似：相似关系由后端自动识别（向量/关键词 + 同人同会话范围），面板只负责预览与确认。 */

/* 记忆页一次拿到 {items,total,limits,importance_min/max,usage,searched}。
   searched 是后端说的「这批按相关度检索」，只影响表头文案，列表始终平铺。 */
function renderMemories(d) {
  state.memLimits = d.limits || {};
  state.memUsage = d.usage || null;
  state.memImpMin = d.importance_min;
  state.memImpMax = d.importance_max;
  paintMemories(d.items || [], d.total, d.searched);
}

/* 临界提示只在记忆页出现：容量只有一条整库上限。
   读数用的是遗忘扫描的口径（countable 已经扣掉到期与淡出），
   所以这里说的「快到顶」就是扫描之前真的快到顶，不会是个假警报。 */
function memCap() {
  const el = qs("#mem-cap");
  const u = state.memUsage;
  const hide = () => { el.className = "mem-cap hidden"; el.innerHTML = ""; };
  if (!u || !u.max_memories) return hide();
  const used = Number(u.countable || 0);
  const cap = Number(u.max_memories || 0);
  const overCap = Number(u.over_cap || 0);
  const rate = cap ? used / cap : 0;
  const full = rate >= 1;
  const pending = overCap > 0;
  const over = full || pending;
  if (!over && rate < 0.8) return hide();
  const parts = [`上限用量 <strong>${used} / ${cap}</strong>（${Math.round(rate * 100)}%）`];
  const resting = Number(u.expired || 0) + Number(u.faded || 0);
  if (resting) parts.push(`另有 ${resting} 条到期或淡出，扫描时先腾掉`);
  if (overCap) parts.push(`超限 ${overCap} 条待清理`);
  if (over) parts.push("再写就要按保留分腾最弱的那批");
  el.className = "mem-cap " + (full ? "over" : "warn");
  const title = full ? "记忆已到上限 · " : pending ? "记忆有待清理 · " : "记忆接近上限 · ";
  el.innerHTML = `<span>${title + parts.join(" · ")}</span>
    <button class="btn ghost small" data-action="memory-sweep">立即遗忘扫描</button>`;
}

function memHead(total, isSearch) {
  const l = state.memLimits || {};
  const base = isSearch
    ? `检索 “${state.memoryQuery}” · ${state.memItems.length} 条结果`
    : `共 ${total == null ? state.memItems.length : total} 条`;
  const limits = l.max_memories ? ` · 上限 ${l.max_memories}` : "";
  qs("#mem-total").textContent = base + limits;
}

function memRow(m) {
  const imp = clampImportance(m.importance);
  const ret = Number(m.retention || 0).toFixed(2);
  const rel = m.score != null ? `<div class="score">相关 ${Number(m.score).toFixed(3)}</div>` : "";
  const expire = m.expires_at
    ? `到期 ${esc(String(m.expires_at).slice(0, 10))}${m.expired ? ' <span class="badge fail">已过</span>' : ""}`
    : "不过期";
  const current = state.memSel != null && String(m.id) === String(state.memSel)
    ? ' aria-current="true"' : "";
  return `<li class="mem-item" data-id="${esc(m.id)}">
    <div class="mem-stars"><span class="stars">${"★".repeat(imp)}</span><div class="score">${ret}</div>${rel}</div>
    <div class="mem-main">
      <button class="mem-open" data-action="memory-view" data-id="${esc(m.id)}"${current}>${esc(m.content)}</button>
      <div class="mem-meta muted small">命中 ${Number(m.hit_count) || 0} 次 · 安静 ${Number(m.quiet_days) || 0} 天 · ${expire}</div>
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
  memCap();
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
  const imp = clampImportance(m.importance);
  const ret = Number(m.retention || 0).toFixed(2);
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
      <span class="stat-chip">重要度 <b>${"★".repeat(imp)}</b></span>
      <span class="stat-chip">保留分 <b>${ret}</b></span>
      <span class="stat-chip">命中 <b>${Number(m.hit_count) || 0}</b></span>
      <span class="stat-chip">安静 <b>${Number(m.quiet_days) || 0}</b> 天</span>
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
  const lo = state.memImpMin == null ? 1 : state.memImpMin;
  // 旧版中栏表单默认选最低档；这里不另造一个默认值，保持手写记忆的寿命不变
  const picked = lo;
  openModal(
    "写入记忆",
    `<label class="field"><span>内容</span><textarea id="mem-add" rows="3" placeholder="例如：小明周五前要交稿"></textarea></label>
     <label class="field"><span>重要度</span><select id="mem-importance" class="sel">${importanceOptions(picked)}</select>
       <span class="muted small">越高越不容易在遗忘扫描里被腾掉</span></label>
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
  const body = {
    content,
    importance: Number(qs("#mem-importance")?.value || state.memImpMin || 1),
  };
  const expires = qs("#mem-add-expires")?.value;
  if (expires) body.expires_at = expires;
  try {
    const r = await api("/api/memories", { method: "POST", body });
    closeModal();
    const note = r.updated
      ? `已改写 ${r.updated} 条旧记忆`
      : r.dropped
        ? "已有同样的记忆，未重复写入"
        : "已写入";
    toast(`记忆${note}`, "success");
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
     <label class="field"><span>重要度</span><select id="mem-edit-importance" class="sel">${importanceOptions(clampImportance(item.importance))}</select></label>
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
        importance: Number(qs("#mem-edit-importance").value),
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

async function sweepMemory() {
  const ok = await confirmAction("立即遗忘扫描",
    "依次清掉：已到期的、很久没被想起的、超出上限的与整库最弱的条目，并合并近似重复的记忆。",
    "开始扫描");
  if (!ok) return;
  try {
    const r = await api("/api/memories/sweep", { method: "POST" });
    toast(`到期 ${r.expired || 0} · 淡出 ${r.faded || 0} · 超限 ${r.over_cap || 0} · 合并 ${r.merged || 0}（剩 ${r.total || 0} 条）`, "success");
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
      `<p class="card-sub">自动识别到 ${groups.length} 组相似记忆（阈值 ${r.threshold ?? "自动"}）。确认后每组保留保留分最高的一条，其余正文去重拼接进去，其它条目删除。</p>
       <div class="mem-similar-groups">${rows}</div>`,
      `<button class="btn ghost" data-action="modal-close">取消</button>
       <button class="btn primary" data-action="memory-merge-similar-save">合并 ${groups.length} 组</button>`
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
    toast(`已合并 ${r.groups || 0} 组 · 减少 ${r.merged || 0} 条（剩 ${r.total || 0} 条）`, "success");
    reloadPage();
    refreshShell();
  } catch (err) {
    toast(err.message, "error");
  }
}
