"use strict";

/* ================= 权限 ================= */
/* 级别名字表与上下限只有一份来源：后端 _level_contract。工具与权限页带这份契约，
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
/* 工具与权限页一次拿到三份读数：成员等级列表 + 工具清单（门槛在每张工具卡里改）+ 等级契约。 */
function renderPermissions(perms, tools, levels) {
  state.actors = perms.members || [];
  applyLevelContract(levels);
  state.defaultLevel = perms.default_level;
  const sub = qs("#perm-sub");
  if (sub) {
    sub.textContent = `发送者等级决定它能触发哪些工具 · 未登记成员默认 ${levelLabel(state.defaultLevel)}`;
  }
  const addSel = qs("#actor-level");
  if (addSel) addSel.innerHTML = levelOptions(state.defaultLevel, 0, state.maxLevel);
  setTools(tools);
  renderActors();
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
  body.innerHTML = rows.join("") || '<div class="empty">还没有发言记录，可在上方直接填 openid 添加</div>';
}
async function addActor() {
  const openid = qs("#actor-openid").value.trim();
  const name = qs("#actor-name").value.trim();
  const level = Number(qs("#actor-level").value);
  if (!openid) { toast("请填写 openid", "error"); return; }
  try {
    await api("/api/actors", { method: "POST", body: { openid, level, name: name || null } });
    qs("#actor-openid").value = "";
    qs("#actor-name").value = "";
    toast(`已设为 ${levelLabel(level)}`, "success");
  } catch (err) { toast(err.message, "error"); }
  reloadPage("tools");
}
async function saveActorLevel(openid, level) {
  try {
    await api("/api/actors", { method: "POST", body: { openid, level: Number(level) } });
    toast(`已把 ${openid.slice(0, 8)} 设为 ${levelLabel(level)}`, "success");
  } catch (err) { toast(err.message, "error"); }
  reloadPage("tools");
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
