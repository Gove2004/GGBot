"use strict";

/* ================= 设置 ================= */
function getPath(obj, path) {
  return path.split(".").reduce((node, key) => (node && typeof node === "object" ? node[key] : undefined), obj);
}

function setConfigDirty(dirty) {
  const bar = qs(".save-bar");
  if (!bar) return;
  bar.classList.toggle("dirty", !!dirty);
  if (dirty) qs("#cfg-msg").textContent = "有未保存的修改，点击右侧保存";
}

function markRestartFields(paths) {
  qsa(".field .restart-hint").forEach((el) => el.remove());
  new Set(paths || []).forEach((path) => {
    const label = qs(`[data-path="${path}"]`)?.closest(".field")?.querySelector("span");
    if (!label) return;
    const hint = document.createElement("i");
    hint.className = "badge warn restart-hint";
    hint.textContent = "需重启";
    label.appendChild(hint);
  });
}

function fillConfigFields(config) {
  qsa("[data-path]").forEach((el) => {
    const v = getPath(config, el.dataset.path);
    if (el.type === "checkbox") el.checked = !!v;
    else if (el.tagName === "SELECT") { if (v !== undefined && v !== null) el.value = v; }
    else el.value = v === undefined || v === null ? "" : v;
  });
}

/* ================= 模型接入（四角色） ================= */
function setModelsDirty(dirty) {
  const bar = qs(".models-bar");
  if (!bar) return;
  bar.classList.toggle("dirty", !!dirty);
  if (dirty) qs("#models-msg").textContent = "有未保存的模型配置，点击右侧保存";
}

function modelFields() {
  return qsa("[data-model-role][data-model-field]");
}

function fillModelFields(config) {
  modelFields().forEach((el) => {
    const role = el.dataset.modelRole;
    const field = el.dataset.modelField;
    const v = getPath(config, `models.${role}.${field}`);
    if (el.type === "checkbox") {
      el.checked = !!v;
    } else if (field === "api_key") {
      const masked = v === "***";
      el.value = "";
      el.placeholder = masked ? "已保存，留空不变" : "未配置";
    } else if (el.tagName === "SELECT" && field === "provider") {
      el.value = (!v || v === "openai-compatible") ? "openai" : v;
    } else if (v !== undefined && v !== null) {
      el.value = v;
    }
  });
  qsa("[data-model-clear]").forEach((el) => { el.checked = false; });
  setModelsDirty(false);
}

async function saveModels() {
  const out = {};
  let bad = "";
  modelFields().forEach((el) => {
    const role = el.dataset.modelRole;
    const field = el.dataset.modelField;
    out[role] = out[role] || {};
    if (el.type === "checkbox") {
      if (field === "enabled") out[role][field] = el.checked;
      return;
    }
    if (field === "api_key") {
      if (el.value.trim()) out[role][field] = el.value.trim();
      return;
    }
    if (field === "batch_size") {
      if (el.value.trim() === "") return;
      const n = parseInt(el.value, 10);
      if (!isFinite(n) || n < 1 || n > 1024) bad = bad || "批大小需在 1-1024 之间";
      else out[role][field] = n;
      return;
    }
    if (role === "chat" && (field === "base_url" || field === "model") && !el.value.trim()) {
      bad = bad || "主聊天的 base_url / 模型不能为空";
    }
    out[role][field] = el.value.trim();
  });
  if (bad) { toast(bad, "error"); return; }
  qsa("[data-model-clear]").forEach((el) => {
    if (!el.checked) return;
    const role = el.dataset.modelRole;
    out[role] = out[role] || {};
    out[role].clear_api_key = true;
  });
  Object.keys(out).forEach((role) => {
    if (!Object.keys(out[role]).length) delete out[role];
  });
  if (!Object.keys(out).length) { toast("没有要保存的模型配置", "info"); return; }
  try {
    const r = await api("/api/models", { method: "POST", body: out });
    const updated = Object.keys(r.updated || {});
    const rejected = (r.rejected || []).length;
    if (r.config) { fillConfigFields(r.config); fillModelFields(r.config); }
    const msg = updated.length
      ? `已保存：${updated.join(" / ")}${r.restart_required ? "（重启后生效）" : ""}`
      : "没有改动";
    qs("#models-msg").textContent = msg + (rejected ? `；拒绝 ${rejected} 项` : "");
    toast(msg, updated.length ? "success" : "info");
  } catch (err) {
    toast(err.message, "error");
    setModelsDirty(true);
  }
}

/* 设置页一次拿到 {config,allowed,restart}：config 是脱敏后的整份配置，
   restart 是后端点名的「改这几项得重启」，前端只负责把标记挂到对应字段上。 */
function renderSettings(d) {
  fillConfigFields(d.config);
  fillModelFields(d.config);
  markRestartFields(d.restart);
  if (typeof renderQqBinding === "function") renderQqBinding(d.config);
  setConfigDirty(false);
  qs("#cfg-msg").textContent = "修改后点击保存，写回 config.json";
}

async function saveConfig() {
  const items = [];
  let bad = null;
  qsa("[data-path]").forEach((el) => {
    let value;
    const numeric = el.dataset.kind === "int" || el.dataset.kind === "float";
    if (el.type === "checkbox") value = el.checked;
    else if (numeric && el.value.trim() === "") return; // 留空表示不修改
    else if (el.dataset.kind === "int") value = parseInt(el.value, 10);
    else if (el.dataset.kind === "float") value = parseFloat(el.value);
    else value = el.value;
    if (numeric && !isFinite(value)) {
      // firstChild：徽标（需重启）是后加的节点，别把它拼进提示文案
      bad = el.closest(".field")?.querySelector("span")?.firstChild?.textContent?.trim() || el.dataset.path;
    }
    items.push({ path: el.dataset.path, value });
  });
  if (bad) { toast(`「${bad}」不是有效数字`, "error"); return; }
  try {
    const r = await api("/api/config", { method: "POST", body: items });
    const rejected = (r.rejected || []).length;
    setConfigDirty(false);
    qs("#cfg-msg").textContent = `已保存 ${(r.updated || []).length} 项${rejected ? `，拒绝 ${rejected} 项` : ""}`;
    toast(`设置已保存${rejected ? `（${rejected} 项无效）` : ""}`, rejected ? "info" : "success");
    if (r.config) fillConfigFields(r.config);
  } catch (err) {
    toast(err.message, "error");
    setConfigDirty(true);
  }
}

