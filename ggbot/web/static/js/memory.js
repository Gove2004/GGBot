"use strict";

/* ================= 记忆 ================= */
/* 记忆就是一本平铺的台账：不分类别、不按人归属。
   重要度的 ★ 区间由后端 importance_min|max 决定，面板不留第二份手写的数。 */
function importanceOptions(selected) {
  const out = [];
  for (let i = state.memImpMin; i <= state.memImpMax; i++) {
    out.push(`<option value="${i}"${i === Number(selected) ? " selected" : ""}>${"★".repeat(i)}</option>`);
  }
  return out.join("");
}
/* 只在选项集合真变了的时候重建：一次页面刷新不该把用户刚挑好的 ★ 数打回默认 */
function syncOptions(sel, html, want) {
  if (!sel || sel.options.length === want) return;
  sel.innerHTML = html;
}
function clampImportance(value) {
  const n = Number(value) || state.memImpMin;
  return Math.max(state.memImpMin, Math.min(state.memImpMax, n));
}

/* 多选合并：选中集合按字符串存 id，刷新列表时把已经不在当前结果里的 id 剔掉 */
function memSelection() {
  if (!(state.memSelected instanceof Set)) state.memSelected = new Set();
  return state.memSelected;
}

function syncMemSelection() {
  const sel = memSelection();
  const ids = new Set((state.memItems || []).map((m) => String(m.id)));
  for (const id of [...sel]) if (!ids.has(id)) sel.delete(id);
  const all = qs("#mem-check-all");
  if (all) {
    all.checked = ids.size > 0 && sel.size === ids.size;
    all.indeterminate = sel.size > 0 && sel.size < ids.size;
  }
  const btn = qs("#mem-merge");
  if (btn) {
    btn.disabled = sel.size < 2;
    btn.textContent = sel.size ? `合并所选 (${sel.size})` : "合并所选";
  }
}

/* 记忆页一次拿到 {items,total,limits,importance_min/max,usage,searched}。
   searched 是后端说的「这批按相关度检索」，只影响表头文案，列表始终平铺。 */
function renderMemories(d) {
  state.memLimits = d.limits || {};
  state.memUsage = d.usage || null;
  state.memImpMin = d.importance_min;
  state.memImpMax = d.importance_max;
  syncOptions(qs("#mem-importance"), importanceOptions(state.memImpMin),
              state.memImpMax - state.memImpMin + 1);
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
    ? `检索 “${esc(state.memoryQuery)}” · ${state.memItems.length} 条结果`
    : `长期记忆 · 共 ${total == null ? state.memItems.length : total} 条`;
  const limits = l.max_memories ? ` · 整库上限 ${l.max_memories}` : "";
  qs("#mem-total").innerHTML = base + limits;
}

function memRow(m) {
  const imp = clampImportance(m.importance);
  const ret = Number(m.retention || 0).toFixed(2);
  const rel = m.score != null ? `<div class="score">相关 ${Number(m.score).toFixed(3)}</div>` : "";
  const expire = m.expires_at
    ? `到期 ${esc(String(m.expires_at).slice(0, 10))}${m.expired ? ' <span class="badge fail">已过</span>' : ""}`
    : "不过期";
  const checked = memSelection().has(String(m.id)) ? " checked" : "";
  return `<tr>
    <td class="col-select"><input class="chk" type="checkbox" data-action="memory-select" data-id="${esc(m.id)}"${checked} title="选中以合并"></td>
    <td><span class="stars">${"★".repeat(imp)}</span><div class="score">${ret}</div>${rel}</td>
    <td>
      <div class="mem-content">${esc(m.content)}</div>
      <div class="mem-meta muted small">命中 ${Number(m.hit_count) || 0} 次 · 安静 ${Number(m.quiet_days) || 0} 天 · ${expire}</div>
    </td>
    <td class="col-actions"><div class="row-actions">
      <button class="btn ghost small" data-action="memory-edit" data-id="${esc(m.id)}">编辑</button>
      <button class="btn danger small" data-action="memory-delete" data-id="${esc(m.id)}">删除</button>
    </div></td>
  </tr>`;
}

/* 一律平铺：检索结果保持相关度顺序，普通列表保持写入时间倒序。 */
function paintMemories(items, total, isSearch) {
  state.memItems = items || [];
  state.memTotal = total;
  state.memIsSearch = !!isSearch;
  memHead(total, isSearch);
  memCap();
  syncMemSelection();
  const body = qs("#mem-body");
  if (!state.memItems.length) {
    body.innerHTML = '<tr><td colspan="4" class="empty">暂无记忆</td></tr>';
    return;
  }
  body.innerHTML = state.memItems.map(memRow).join("");
}

async function addMemory() {
  const input = qs("#mem-add");
  const content = input.value.trim();
  if (!content) return;
  const body = {
    content,
    importance: Number(qs("#mem-importance").value),
  };
  const expires = qs("#mem-add-expires").value;
  if (expires) body.expires_at = expires;
  try {
    const r = await api("/api/memories", { method: "POST", body });
    input.value = "";
    qs("#mem-add-expires").value = "";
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
  const item = state.memItems.find((x) => x.id === id);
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

/* ---------- 多选合并 ---------- */

function toggleMemorySelect(id, checked) {
  const sel = memSelection();
  if (checked) sel.add(String(id)); else sel.delete(String(id));
  syncMemSelection();
}

function toggleAllMemories(checked) {
  const sel = memSelection();
  (state.memItems || []).forEach((m) => {
    if (checked) sel.add(String(m.id)); else sel.delete(String(m.id));
  });
  paintMemories(state.memItems, state.memTotal, state.memIsSearch);
}

function openMemoryMerge() {
  const sel = memSelection();
  const items = (state.memItems || []).filter((m) => sel.has(String(m.id)));
  if (items.length < 2) { toast("至少选两条记忆", "error"); return; }
  if (items.length > 20) { toast("一次最多合并 20 条", "error"); return; }
  state.mergeIds = items.map((m) => String(m.id));
  const content = items.map((m) => String(m.content || "").trim()).filter(Boolean).join("；");
  const imp = Math.max(...items.map((m) => clampImportance(m.importance)));
  openModal(
    "合并记忆",
    `<label class="field"><span>合并后的内容</span>
       <textarea id="mem-merge-content" rows="4">${esc(content)}</textarea>
       <span class="muted small">默认按顺序拼接，可以先改成一句通顺的总结。</span></label>
     <label class="field"><span>重要度</span><select id="mem-merge-importance" class="sel">${importanceOptions(imp)}</select></label>
     <p class="card-sub">保存后会写入一条新记忆，并删除选中的 ${items.length} 条原记忆；若新内容与其它记忆重复，会改写那一条。</p>`,
    `<button class="btn ghost" data-action="modal-close">取消</button>
     <button class="btn primary" data-action="memory-merge-save">合并</button>`
  );
}

async function saveMemoryMerge() {
  const ids = state.mergeIds || [];
  const content = qs("#mem-merge-content").value.trim();
  if (ids.length < 2) { toast("选中的记忆已变化，请重新选择", "error"); return; }
  if (!content) { toast("合并后的内容不能为空", "error"); return; }
  try {
    const r = await api("/api/memories/merge", {
      method: "POST",
      body: {
        ids,
        content,
        importance: Number(qs("#mem-merge-importance").value),
      },
    });
    memSelection().clear();
    state.mergeIds = [];
    closeModal();
    toast(`已合并 ${ids.length} 条记忆`, "success");
    reloadPage();
    refreshShell();
  } catch (err) { toast(err.message, "error"); }
}
