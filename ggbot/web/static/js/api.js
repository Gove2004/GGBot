"use strict";

/* ================= API ================= */
const API_TIMEOUT_MS = 30000;
async function api(path, options) {
  const opts = Object.assign({ credentials: "same-origin" }, options || {});
  // 单次请求超时：长任务（整理进记忆）用 timeout: 0 或更大的值显式放宽
  const timeout = opts.timeout === undefined ? API_TIMEOUT_MS : Number(opts.timeout);
  delete opts.timeout;
  const headers = Object.assign({}, opts.headers || {});
  // FormData / Blob 是原样送出去的，不能套 JSON 外壳
  if (opts.body && !(opts.body instanceof FormData) && !(opts.body instanceof Blob)) {
    headers["Content-Type"] = "application/json";
    if (typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  }
  opts.headers = headers;
  let timer = null;
  if (timeout > 0 && !opts.signal) {
    const ctrl = new AbortController();
    opts.signal = ctrl.signal;
    timer = setTimeout(() => ctrl.abort(), timeout);
  }
  try {
    const resp = await fetch(path, opts);
    let data = null;
    try { data = await resp.json(); } catch (_) { /* 非 JSON */ }
    if (resp.status === 401 && path !== "/api/login") {
      showLogin();
      throw new Error("登录已失效");
    }
    if (!resp.ok) {
      const detail = data && data.detail;
      throw new Error(typeof detail === "string" ? detail : `请求失败（${resp.status}）`);
    }
    return data;
  } catch (err) {
    if (err && err.name === "AbortError") throw new Error("请求超时，请稍后重试");
    throw err;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

function guarded(name, fn) {
  if (state.loading[name]) {
    // 同名请求进行中：只记住最后一次，等当前请求结束后补跑。
    // 直接丢弃会让筛选条件与页面数据不一致（例如先改角色、再输入关键词）。
    state.pending[name] = fn;
    return Promise.resolve();
  }
  state.loading[name] = true;
  return Promise.resolve()
    .then(fn)
    .catch((err) => { if (err && err.message !== "登录已失效") toast(err.message, "error"); })
    .finally(() => {
      state.loading[name] = false;
      const next = state.pending[name];
      if (next) {
        delete state.pending[name];
        // 页面请求排队期间已经切走：不再替旧页面拉数据
        if (name.startsWith("page:") && state.page !== name.slice(5)) return;
        return guarded(name, next);
      }
    });
}

