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
/* 用户页拿到两份读数：成员等级列表 + 等级契约。单页平铺，等级直接行内改，不再开右栏详情。 */
function renderPermissions(perms, levels) {
  state.actors = perms.members || [];
  applyLevelContract(levels);
  state.defaultLevel = perms.default_level;
  const sub = qs("#perm-sub");
  if (sub) sub.textContent = `未登记成员默认 ${levelLabel(state.defaultLevel)}`;
  renderActors();
}
function renderActors() {
  const body = qs("#actor-body");
  if (!body) return;
  const rows = (state.actors || []).map((a) => `<div class="actor-row">
    <div class="actor-main">
      <div class="actor-name">${esc(a.name || "—")}</div>
      <div class="actor-id">${esc(a.openid)}</div>
      <div class="actor-meta">${Number(a.messages) > 0
        ? `${Number(a.messages)} 条消息 · 最近 ${esc(a.last_ts || "—")}`
        : "还没有发言"}</div>
    </div>
    <select class="sel" data-actor-level data-openid="${esc(a.openid)}" title="低于门槛的工具调用会直接失败">${levelOptions(a.level, 0, state.maxLevel)}</select>
  </div>`);
  body.innerHTML = rows.join("") || '<div class="empty">还没有人发言，成员会在会话里自动出现</div>';
}
/* 成员由会话发言自动汇总，面板只改已有成员的等级，不提供手动添加 */
async function saveActorLevel(openid, level) {
  try {
    await api("/api/actors", { method: "POST", body: { openid, level: Number(level) } });
    toast(`已把 ${openid.slice(0, 4)} 设为 ${levelLabel(level)}`, "success");
  } catch (err) { toast(err.message, "error"); }
  if (state.page === "permissions") reloadPage("permissions");
}
async function saveToolLevel(name, level) {
  try {
    const d = await api(`/api/tools/${encodeURIComponent(name)}/level`, {
      method: "POST", body: { level: Number(level) },
    });
    toast(`已把 ${name} 门槛设为 ${levelLabel(d.level)}`, "success");
  } catch (err) { toast(err.message, "error"); }
  if (state.page === "tools") reloadPage("tools");
}
