"use strict";

/* ================= 提示 / 弹窗 ================= */
let lastErrorToast = { msg: "", at: 0 };
function toast(msg, type) {
  if (type === "error") {
    const now = Date.now();
    if (lastErrorToast.msg === msg && now - lastErrorToast.at < 4000) return;
    lastErrorToast = { msg, at: now };
  }
  const stack = qs("#toast-stack");
  const el = document.createElement("div");
  el.className = `toast ${type || "info"}`;
  el.innerHTML = `<span class="toast-ico">${type === "success" ? "✓" : type === "error" ? "!" : "i"}</span>
    <div class="toast-body">${esc(msg)}</div>
    <button class="toast-x" type="button" aria-label="关闭">×</button>
    <span class="toast-bar"></span>`;
  el.querySelector(".toast-x").addEventListener("click", () => el.remove());
  stack.appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

let _modalReturnFocus = null;

function openModal(title, body, foot) {
  // 记住触发弹窗的控件，关闭后把焦点还回去；弹窗内优先落到第一个输入控件
  if (qs("#modal-root").classList.contains("hidden")) _modalReturnFocus = document.activeElement;
  qs("#modal-title").textContent = title;
  qs("#modal-body").innerHTML = body || "";
  qs("#modal-foot").innerHTML = foot || "";
  qs("#modal-root").classList.remove("hidden");
  const first = qs("#modal-body").querySelector("input, textarea, select");
  if (first) first.focus();
}

function closeModal(resolveValue) {
  qs("#modal-root").classList.add("hidden");
  const back = _modalReturnFocus;
  _modalReturnFocus = null;
  if (back && document.contains(back) && typeof back.focus === "function") back.focus();
  const r = state.confirmResolve;
  state.confirmResolve = null;
  if (r && resolveValue !== undefined) r(resolveValue);
}

function confirmAction(title, text, okLabel) {
  return new Promise((resolve) => {
    state.confirmResolve = resolve;
    openModal(
      title,
      `<p class="muted">${esc(text)}</p>`,
      `<button class="btn ghost" data-action="confirm-no">取消</button>
       <button class="btn danger" data-action="confirm-yes">${esc(okLabel || "确定")}</button>`
    );
  });
}

