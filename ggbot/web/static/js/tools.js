"use strict";

/* ================= 工具 ================= */
const TOOL_CATS = { core: "控制", memory: "记忆", life: "生活", media: "富媒体", emoji: "表情", schedule: "日程", kvdb: "简单存储", web: "联网", email: "邮件", admin: "管理" };
const TOOL_CAT_ORDER = ["core", "memory", "life", "media", "emoji", "schedule", "kvdb", "web", "email", "admin"];
function toolCat(cat) { return TOOL_CATS[cat] || cat || "其他"; }
function toolOrder(cat) {
  const i = TOOL_CAT_ORDER.indexOf(cat);
  return i < 0 ? 99 : i;
}
function fmtCfgValue(v) {
  if (Array.isArray(v)) return v.length > 6 ? `[${v.length} 项]` : v.map(fmtCfgValue).join(",");
  if (v && typeof v === "object") return JSON.stringify(v);
  return String(v);
}
/* 工具清单由工具页一次拿全（配置已脱敏），启停与门槛都画在同一张卡片上。 */
function setTools(rows) {
  state.tools = (rows || []).slice().sort((a, b) =>
    toolOrder(a.category) - toolOrder(b.category) || a.name.localeCompare(b.name));
}
function renderToolsPage(rows) {
  setTools(rows);
  renderToolCats();
  renderTools();
}
function renderToolCats() {
  const tools = state.tools || [];
  const counts = {};
  tools.forEach((t) => { counts[t.category] = (counts[t.category] || 0) + 1; });
  const cats = Object.keys(counts).sort((a, b) => toolOrder(a) - toolOrder(b));
  const chips = [`<button class="chip ${state.toolCat ? "" : "active"}" data-action="tool-cat" data-cat="">全部<span>${tools.length}</span></button>`]
    .concat(cats.map((c) =>
      `<button class="chip ${state.toolCat === c ? "active" : ""}" data-action="tool-cat" data-cat="${esc(c)}">${esc(toolCat(c))}<span>${counts[c]}</span></button>`));
  qs("#tool-cats").innerHTML = chips.join("");
}
function renderTools() {
  const tools = (state.tools || []).filter((t) => !state.toolCat || t.category === state.toolCat);
  const rows = tools.map((t) => `<button class="ws-item tool-item${t.name === state.toolSel ? " active" : ""}" data-action="tool-view" data-id="${esc(t.name)}">
    <span class="ws-item-title"><span class="tool-state ${t.enabled ? "on" : ""}"></span>${esc(t.name)}</span>
    <span class="ws-item-sub">${esc(toolCat(t.category))} · ${esc(levelLabel(t.min_level))}${t.enabled ? "" : " · 已停用"}</span>
  </button>`).join("");
  qs("#tool-list").innerHTML = rows || `<p class="empty">${state.toolCat ? "该分类下暂无工具" : "（无工具）"}</p>`;
  renderToolDetail();
}

function openToolDetail(name) {
  state.toolSel = name;
  renderTools();
  wsShow("tools");
}

function renderToolDetail() {
  const pane = qs("#tool-detail");
  if (!pane) return;
  const t = (state.tools || []).find((x) => x.name === state.toolSel);
  if (!t) {
    pane.innerHTML = '<div class="detail-empty"><p>选择一个工具查看详情</p></div>';
    return;
  }
  const cfg = Object.entries(t.config || {})
    .filter(([k]) => k !== "enabled")
    .map(([k, v]) => `${k}=${fmtCfgValue(v)}`)
    .join(" · ");
  const lv = levelLabel(t.min_level);
  const adjusted = t.level_default != null && Number(t.min_level) !== Number(t.level_default);
  const hiddenBadge = t.ai_facing === false
    ? '<span class="badge warn" title="保留给运维/测试，不下发给模型">仅运维</span>'
    : "";
  pane.innerHTML = `<div class="detail-inner">
    <div class="detail-head">
      <div>
        <div class="detail-title"><span class="tool-state ${t.enabled ? "on" : ""}"></span>${esc(t.name)}</div>
        <div class="sid-line">${esc(toolCat(t.category))} · ${t.ai_facing === false ? "仅运维" : "下发给模型"}</div>
      </div>
      <div class="row-actions">
        <button class="btn ghost small mobile-only" data-action="ws-back">返回列表</button>
        <button class="btn ${t.enabled ? "ghost" : "primary"} small"
          data-action="tool-toggle" data-tool="${esc(t.name)}" data-enabled="${t.enabled ? 1 : 0}"
          ${t.toggleable === false ? "disabled title=\"随同组工具启停\"" : ""}>
          ${t.toggleable === false ? "同组" : t.enabled ? "停用" : "启用"}
        </button>
      </div>
    </div>
    <div class="detail-stats">
      <span class="stat-chip">状态 <b>${t.enabled ? "启用" : "停用"}</b></span>
      <span class="stat-chip">门槛 <b>${esc(lv)}</b></span>
      ${hiddenBadge}
    </div>
    <div class="detail-scroll">
      <div class="summary-box">${esc(t.description)}</div>
      ${cfg ? `<div class="modal-section"><h3>配置</h3><div class="tool-meta">${esc(cfg)}</div></div>` : ""}
      <label class="field"><span>门槛</span>
        <select class="sel" data-tool-level data-tool="${esc(t.name)}"
          title="低于门槛的成员调用直接失败；放到最高一档的工具不下发">${levelOptions(t.min_level, 1, state.lockedLevel)}</select>
        <span class="muted small">${adjusted ? `代码默认 L${t.level_default}，已在这里调整` : "与代码默认一致"}</span>
      </label>
    </div>
  </div>`;
}

if (typeof WS_BACK === "object") {
  WS_BACK.tools = () => {
    state.toolSel = null;
    renderToolDetail();
  };
}

