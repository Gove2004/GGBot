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

function _modalFocusables() {
  const root = qs("#modal-root");
  if (!root || root.classList.contains("hidden")) return [];
  return Array.from(root.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), ' +
    'select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
  )).filter((el) => el.getClientRects().length > 0);
}

/* Tab 只在弹窗内循环；关闭后仍由 closeModal 把焦点还给触发控件 */
function trapModalFocus(event) {
  if (event.key !== "Tab") return false;
  const items = _modalFocusables();
  if (!items.length) return false;
  const root = qs("#modal-root");
  const active = document.activeElement;
  const first = items[0];
  const last = items[items.length - 1];
  if (event.shiftKey && (active === first || !root.contains(active))) {
    event.preventDefault();
    last.focus();
    return true;
  }
  if (!event.shiftKey && (active === last || !root.contains(active))) {
    event.preventDefault();
    first.focus();
    return true;
  }
  return false;
}

function openModal(title, body, foot) {
  // 记住触发弹窗的控件，关闭后把焦点还回去；弹窗内优先落到第一个输入控件。
  // 没有输入控件时，确认弹窗先落「取消」——初始焦点不该落在右上角关闭按钮或危险操作上。
  if (qs("#modal-root").classList.contains("hidden")) _modalReturnFocus = document.activeElement;
  qs("#modal-title").textContent = title;
  qs("#modal-body").innerHTML = body || "";
  qs("#modal-foot").innerHTML = foot || "";
  qs("#modal-root").classList.remove("hidden");
  const fields = qs("#modal-body").querySelector("input, textarea, select");
  const footEl = qs("#modal-foot");
  const safe = footEl.querySelector('[data-action="confirm-no"]');
  const primary = footEl.querySelector(".btn:not(.ghost)") || footEl.querySelector(".btn");
  const first = fields || safe || primary || _modalFocusables()[0];
  if (first) first.focus();
}

function closeModal(resolveValue = false) {
  qs("#modal-root").classList.add("hidden");
  const back = _modalReturnFocus;
  _modalReturnFocus = null;
  if (back && document.contains(back) && typeof back.focus === "function") back.focus();
  const r = state.confirmResolve;
  state.confirmResolve = null;
  if (r) r(resolveValue);
  if (typeof onModalClosed === "function") onModalClosed();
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

