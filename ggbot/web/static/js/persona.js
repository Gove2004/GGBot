"use strict";

/* ================= 人设（系统提示词） ================= */
let personaBaseline = ""; // 最近一次从后端读到的生效文本，用来判断有没有未保存的改动
let personaDefault = "";  // 代码里的内置默认，「填入内置默认」用这份

function personaBox() {
  return qs("#persona-text");
}

function personaDirty() {
  return personaBox().value !== personaBaseline;
}

function renderPersonaMeta() {
  const text = personaBox().value;
  const max = state.personaMax;
  const lines = text ? text.split("\n").length : 0;
  const bits = [`字数 ${text.length} / ${max}`, `行 ${lines}`];
  if (personaDirty()) bits.push("有未保存的修改");
  const el = qs("#persona-meta");
  el.textContent = text.trim()
    ? bits.join(" · ") + " · 保存后下一轮生效"
    : "留空保存会回到内置默认人设";
  el.classList.toggle("warn", text.length > max);
}

function applyPersona(d) {
  personaDefault = d.default || "";
  personaBaseline = d.effective || "";
  state.personaMax = d.max_chars;
  personaBox().value = personaBaseline;
  const scope = qs("#persona-scope");
  scope.textContent = d.is_custom ? "自定义" : "内置默认";
  scope.classList.toggle("gray", !d.is_custom);
  scope.classList.toggle("ok", !!d.is_custom);
  renderPersonaMeta();
}

async function savePersona() {
  const text = personaBox().value;
  // 字数上限由人设页的 max_chars 给（state.personaMax），前端不再自己写死一份
  if (text.length > state.personaMax) {
    toast(`系统提示词最长 ${state.personaMax} 字，现在 ${text.length} 字`, "error");
    return;
  }
  try {
    const d = await api("/api/system-prompt", { method: "POST", body: { prompt: text } });
    applyPersona(d);
    toast(d.is_custom ? "人设已保存，下一轮生效" : "已清空，回到内置默认", "success");
  } catch (err) {
    toast(err.message, "error");
  }
}

function fillPersonaDefault() {
  personaBox().value = personaDefault;
  renderPersonaMeta();
}

function showPersonaDefault() {
  openModal(
    "内置默认人设",
    `<pre class="summary-box persona-default">${esc(personaDefault)}</pre>`,
    `<button class="btn ghost" data-action="modal-close">关闭</button>
     <button class="btn primary" data-action="persona-default">填入编辑框</button>`
  );
}

/* ================= 内置提示词库（只读） ================= */
/* 人设之外的功能提示词：后端按用途分组给全文，这里只负责折叠展示，不提供编辑 */
function renderPromptLib(groups) {
  const box = qs("#prompt-lib");
  if (!Array.isArray(groups) || !groups.length) {
    box.textContent = "没有内置提示词";
    return;
  }
  box.innerHTML = groups.map((g) => `
    <div class="prompt-group">
      <div class="prompt-group-title">${esc(g.group)}</div>
      ${(g.items || []).map((it) => `
        <details class="prompt-item">
          <summary>
            <span class="prompt-name">${esc(it.title)}</span>
            <span class="prompt-where">${esc(it.where || "")}</span>
            ${it.is_custom ? '<span class="badge ok">自定义</span>' : ""}
          </summary>
          <pre class="prompt-text">${esc(it.text || "")}</pre>
        </details>`).join("")}
    </div>`).join("");
}
