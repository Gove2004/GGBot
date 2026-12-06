"use strict";

/* ================= API ================= */
async function api(path, options) {
  const opts = Object.assign({ credentials: "same-origin" }, options || {});
  const headers = Object.assign({}, opts.headers || {});
  // FormData / Blob 是原样送出去的（表情图上传走的就是 Blob），不能套 JSON 外壳
  if (opts.body && !(opts.body instanceof FormData) && !(opts.body instanceof Blob)) {
    headers["Content-Type"] = "application/json";
    if (typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
  }
  opts.headers = headers;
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
        return guarded(name, next);
      }
    });
}

