"use strict";

/* ================= 权限 ================= */
/* 级别名字表与上下限只有一份来源：后端 _level_contract。用户页与工具页都带这份契约，
   落到 state 上——前端不留兜底名字，也不留兜底数字。 */
function applyLevelContract(env) {
  if (!env) return;
  state.levelNames = env.level_names || {};
  state.maxLevel = env.max_level;
  state.lockedLevel = env.locked_level;
  state.lockedName = env.locked_name || "";
}
function levelLabel(n) {
  const num = Number(n);
  if (num >= state.lockedLevel) return state.lockedName;
  return `L${num} ${state.levelNames[num] || ""}`.trim();
}
function levelOptions(selected, lo, hi) {
  const out = [];
  for (let i = lo; i <= hi; i++) {
    out.push(`<option value="${i}"${Number(selected) === i ? " selected" : ""}>${esc(levelLabel(i))}</option>`);
  }
  return out.join("");
}
/* 用户页拿到两份读数：成员等级列表 + 等级契约。工具门槛在工具页各自的卡片里改。 */
function renderPermissions(perms, levels) {
  state.actors = perms.members || [];
  applyLevelContract(levels);
  state.defaultLevel = perms.default_level;
  const sub = qs("#perm-sub");
  if (sub) {
    sub.textContent = `发送者等级决定它能触发哪些工具 · 未登记成员默认 ${levelLabel(state.defaultLevel)}`;
  }
  renderActorForm();
  renderActors();
}
function renderActorForm() {
  const sel = qs("#actor-level");
  if (!sel || state.maxLevel == null) return;
  const want = sel.value || state.defaultLevel;
  sel.innerHTML = levelOptions(want, 0, state.maxLevel);
}
function renderActors() {
  const body = qs("#actor-body");
  if (!body) return;
  const rows = (state.actors || []).map((a) => `<div class="actor-row">
    <div class="actor-main">
      <div class="actor-name">${esc(a.name || "—")}${a.explicit ? ' <span class="badge gray">已设置</span>' : ""}</div>
      <div class="actor-id mono small muted" title="${esc(a.openid)}">${esc(a.openid)}</div>
    </div>
    <select class="sel small-input" data-actor-level data-openid="${esc(a.openid)}">${levelOptions(a.level, 0, state.maxLevel)}</select>
    <div class="actor-meta">${a.messages || 0} 条消息 · 最近 ${esc(a.last_ts || "—")}</div>
  </div>`);
  body.innerHTML = rows.join("") || '<div class="empty">还没有人发言，成员会在会话里自动出现</div>';
}
async function addActor() {
  const openid = (qs("#actor-openid")?.value || "").trim();
  const name = (qs("#actor-name")?.value || "").trim();
  const level = Number(qs("#actor-level")?.value || state.defaultLevel || 0);
  if (!openid) {
    toast("先填 openid", "error");
    return;
  }
  try {
    await api("/api/actors", { method: "POST", body: { openid, name, level } });
    toast(`已保存 ${name || openid.slice(0, 4)}：${levelLabel(level)}`, "success");
    qs("#actor-openid").value = "";
    qs("#actor-name").value = "";
  } catch (err) { toast(err.message, "error"); }
  reloadPage("permissions");
}
async function saveActorLevel(openid, level) {
  try {
    await api("/api/actors", { method: "POST", body: { openid, level: Number(level) } });
    toast(`已把 ${openid.slice(0, 4)} 设为 ${levelLabel(level)}`, "success");
  } catch (err) { toast(err.message, "error"); }
  reloadPage("permissions");
}
async function saveToolLevel(name, level) {
  try {
    const d = await api(`/api/tools/${encodeURIComponent(name)}/level`, {
      method: "POST", body: { level: Number(level) },
    });
    toast(`已把 ${name} 门槛设为 ${levelLabel(d.level)}`, "success");
  } catch (err) { toast(err.message, "error"); }
  reloadPage("tools");
}
