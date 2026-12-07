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
  renderActors();
  renderActorDetail();
}
function renderActors() {
  const body = qs("#actor-body");
  if (!body) return;
  const rows = (state.actors || []).map((a) => `<button class="ws-item actor-item${a.openid === state.actorSel ? " active" : ""}" data-action="actor-view" data-id="${esc(a.openid)}">
    <span class="ws-item-title">${esc(a.name || "—")}${a.explicit ? ' <span class="badge gray">已设置</span>' : ""}</span>
    <span class="ws-item-sub mono">${esc(a.openid)}</span>
    <span class="ws-item-sub">${esc(levelLabel(a.level))} · ${a.messages || 0} 条消息</span>
  </button>`);
  body.innerHTML = rows.join("") || '<div class="empty">还没有人发言，成员会在会话里自动出现</div>';
}

function openActorDetail(openid) {
  state.actorSel = openid;
  renderActors();
  renderActorDetail();
  wsShow("permissions");
}

function renderActorDetail() {
  const pane = qs("#actor-detail");
  if (!pane) return;
  const a = (state.actors || []).find((x) => x.openid === state.actorSel);
  if (!a) {
    pane.innerHTML = '<div class="detail-empty"><p>选择一位成员查看详情</p></div>';
    return;
  }
  pane.innerHTML = `<div class="detail-inner">
    <div class="detail-head">
      <div>
        <div class="detail-title">${esc(a.name || "—")}${a.explicit ? ' <span class="badge gray">已设置</span>' : ""}</div>
        <div class="sid-line">${esc(a.openid)}</div>
      </div>
      <div class="row-actions">
        <button class="btn ghost small mobile-only" data-action="ws-back">返回列表</button>
      </div>
    </div>
    <div class="detail-stats">
      <span class="stat-chip">等级 <b>${esc(levelLabel(a.level))}</b></span>
      <span class="stat-chip">消息 <b>${a.messages || 0}</b></span>
      <span class="stat-chip">最近 <b>${esc(a.last_ts || "—")}</b></span>
    </div>
    <div class="detail-scroll">
      <label class="field"><span>等级</span>
        <select class="sel" data-actor-level data-openid="${esc(a.openid)}">${levelOptions(a.level, 0, state.maxLevel)}</select>
        <span class="muted small">低于门槛的工具调用会直接失败；未登记成员默认 ${esc(levelLabel(state.defaultLevel))}。</span>
      </label>
    </div>
  </div>`;
}

if (typeof WS_BACK === "object") {
  WS_BACK.permissions = () => {
    state.actorSel = null;
    renderActorDetail();
  };
}
/* 添加收进弹窗：中栏只留成员列表，不再把四个控件竖着摞在列表上方 */
function openActorNew() {
  // 等级下拉的 0..max 来自后端契约；数据还没回来时打开会得到空选项
  if (state.maxLevel == null) { toast("成员数据还在加载", "error"); return; }
  openModal(
    "添加成员",
    `<label class="field"><span>openid</span><input id="actor-openid" class="input" placeholder="对方的 openid" autocomplete="off"></label>
     <label class="field"><span>备注名</span><input id="actor-name" class="input" placeholder="可选，方便自己在面板里认人" autocomplete="off"></label>
     <label class="field"><span>等级</span><select id="actor-level" class="sel">${levelOptions(state.defaultLevel, 0, state.maxLevel)}</select>
       <span class="muted small">决定对方能触发哪些工具；未登记成员默认 ${esc(levelLabel(state.defaultLevel))}。</span></label>`,
    `<button class="btn ghost" data-action="modal-close">取消</button>
     <button class="btn primary" data-action="actor-add">保存</button>`
  );
  qs("#actor-openid")?.focus();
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
    closeModal();
    toast(`已保存 ${name || openid.slice(0, 4)}：${levelLabel(level)}`, "success");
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
