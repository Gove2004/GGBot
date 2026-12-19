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
  if (state.toolCat && !cats.includes(state.toolCat)) state.toolCat = "";
  const options = [`<option value="">全部工具（${tools.length}）</option>`]
    .concat(cats.map((c) =>
      `<option value="${esc(c)}"${state.toolCat === c ? " selected" : ""}>${esc(toolCat(c))}（${counts[c]}）</option>`));
  qs("#tool-cats").innerHTML = options.join("");
}
/* 每张工具卡自带描述、配置、启停按钮与门槛选择，筛选分类后直接铺成多列。 */
function toolCard(t) {
  const cfg = Object.entries(t.config || {})
    .filter(([k]) => k !== "enabled")
    .map(([k, v]) => `${k}=${fmtCfgValue(v)}`)
    .join(" · ");
  const adjusted = t.level_default != null && Number(t.min_level) !== Number(t.level_default);
  const hiddenBadge = t.ai_facing === false
    ? '<span class="badge warn" title="保留给运维/测试，不下发给模型">仅运维</span>'
    : "";
  return `<article class="tool-card${t.enabled ? "" : " off"}" data-cat="${esc(t.category)}">
    <div class="tool-head">
      <div class="tool-name"><span class="tool-state ${t.enabled ? "on" : ""}"></span>${esc(t.name)}</div>
      <button class="btn ${t.enabled ? "ghost" : "primary"} small"
        data-action="tool-toggle" data-tool="${esc(t.name)}" data-enabled="${t.enabled ? 1 : 0}"
        ${t.toggleable === false ? 'disabled title="随同组工具启停"' : ""}>
        ${t.toggleable === false ? "同组" : t.enabled ? "停用" : "启用"}
      </button>
    </div>
    <p class="tool-desc">${esc(t.description)}</p>
    ${cfg ? `<div class="tool-meta">${esc(cfg)}</div>` : ""}
    <div class="tool-foot">
      <span class="badge gray">${esc(toolCat(t.category))}</span>
      ${hiddenBadge}
      <label class="tool-lv-label" title="低于门槛的成员调用直接失败；${adjusted ? `代码默认 L${t.level_default}，当前已调整` : "与代码默认一致"}">门槛
        <select class="sel" data-tool-level data-tool="${esc(t.name)}">${levelOptions(t.min_level, 1, state.lockedLevel)}</select>
      </label>
      ${adjusted ? `<span class="muted" title="代码默认 L${t.level_default}">已调整</span>` : ""}
    </div>
  </article>`;
}

function renderTools() {
  const tools = (state.tools || []).filter((t) => !state.toolCat || t.category === state.toolCat);
  qs("#tool-list").innerHTML = tools.length
    ? tools.map(toolCard).join("")
    : `<p class="empty">${state.toolCat ? "该分类下暂无工具" : "（无工具）"}</p>`;
}

