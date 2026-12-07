"use strict";

/* ================= 日志 ================= */
const LOG_BADGE = { DEBUG: "lv-debug", INFO: "lv-info", WARNING: "lv-warning", ERROR: "lv-error", CRITICAL: "lv-critical" };

/* 一条日志的稳定标识：轮询重画后按它把右栏详情对回同一行 */
function logKey(l) {
  return `${l.ts}|${l.level}|${l.session || ""}|${l.content || ""}`;
}

function logRowHtml(l) {
  // 行的类名是 log-<级别>，徽章才是 lv-<级别>：两者同名时徽章的半透明底色会涂满整行
  const key = String(l.level || "").toLowerCase();
  const lv = LOG_BADGE[l.level] || "";
  return `<div class="log-line${key ? ` log-${key}` : ""}${logKey(l) === state.logSelKey ? " active" : ""}" role="button" tabindex="0" data-action="log-view" data-key="${esc(logKey(l))}">
      <span class="log-ts">${esc(fmtLogTs(l.ts))}</span>
      <span class="log-lv"><span class="lv ${lv}">${esc(l.level)}</span></span>
      <span class="log-sess">${logSessChip(l.session)}</span>
      <span class="log-msg">${esc(l.content)}</span>
    </div>`;
}

function logEmptyHtml(sess, q) {
  return `<div class="empty">${
    sess || q ? "筛选后没有匹配（换个关键词，或清掉筛选条件）" : "（无日志）"
  }</div>`;
}

function renderLogs(d) {
  const sess = qs("#log-session").value.trim();
  const q = qs("#log-q").value.trim();
  if (d.file) {
    const name = String(d.file).split(/[\\/]/).pop();
    qs("#log-file").textContent = name;
    qs("#log-file").title = d.file;
  }
  const items = d.logs || [];
  const prev = state.logItems || [];
  const scope = `${d.level || ""}|${sess}|${q}`;
  const body = qs("#log-body");
  const wrap = qs(".log-wrap");
  const oldTop = wrap ? wrap.scrollTop : 0;
  const follow = qs("#log-auto").checked && (
    !state.logsRendered || !wrap || wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 48
  );

  // 轮询回来的仍是同一筛选、同一批行往后追加：只补尾部、只删头部，不重建整棵 DOM。
  // 日志是追加写的，尾部外的内容不变；筛到窗口上限时头部会掉行，按行高补回滚动位置。
  let overlap = 0;
  if (state.logsRendered && state.logScope === scope && prev.length && items.length
      && body && !body.querySelector(".empty")) {
    while (overlap < prev.length && overlap < items.length
           && logKey(prev[prev.length - 1 - overlap]) === logKey(items[items.length - 1 - overlap])) {
      overlap += 1;
    }
  }
  let removedHeight = 0;
  state.logItems = items;
  if (overlap) {
    const remove = prev.length - overlap;
    if (remove > 0) {
      Array.from(body.querySelectorAll(".log-line")).slice(0, remove).forEach((el) => {
        removedHeight += el.offsetHeight;
        el.remove();
      });
    }
    const add = items.length - overlap;
    if (add > 0) body.insertAdjacentHTML("beforeend", items.slice(-add).map(logRowHtml).join(""));
    if (!follow && wrap && removedHeight) {
      wrap.scrollTop = Math.max(0, wrap.scrollTop - removedHeight);
    }
  } else {
    body.innerHTML = items.length ? items.map(logRowHtml).join("") : logEmptyHtml(sess, q);
    if (wrap && !follow) wrap.scrollTop = oldTop;
  }

  const shown = items.length;
  const hit = d.total != null ? d.total : shown;
  const level = String(d.level || "").toUpperCase();
  // 等级门槛也是筛选：选了 INFO 及以上却 0 条时，同样不能显示成「最近 0 条」
  const filtered = !!sess || !!q || (level && level !== "DEBUG");
  qs("#log-count").textContent = filtered
    ? `命中 ${hit}，显示 ${shown}`
    : `最近 ${shown} 条`;
  state.logScope = scope;
  state.logsRendered = true;
  if (follow && wrap) wrap.scrollTop = wrap.scrollHeight;
  renderLogDetail();
}

/* 右栏详情：点一条日志看完整内容；轮询刷新时按 key 对回同一条，不打断阅读 */
function renderLogDetail(force) {
  const pane = qs("#log-detail");
  if (!pane) return;
  const key = state.logSelKey;
  if (!key) {
    if (force || !pane.querySelector(".detail-empty")) {
      pane.innerHTML = '<div class="detail-empty"><p>选择一条日志查看详情</p></div>';
      state.logDetailKey = "";
    }
    return;
  }
  const l = (state.logItems || []).find((x) => logKey(x) === key);
  if (!l) {
    state.logSelKey = null;
    state.logDetailKey = "";
    pane.innerHTML = '<div class="detail-empty"><p>这条日志已不在当前筛选里</p></div>';
    return;
  }
  if (!force && state.logDetailKey === key) return;
  state.logDetailKey = key;
  const lv = LOG_BADGE[l.level] || "";
  pane.innerHTML = `<div class="detail-inner">
    <div class="detail-head">
      <div>
        <div class="detail-title"><span class="lv ${lv}">${esc(l.level)}</span></div>
        <div class="sid-line">${esc(fmtLogTs(l.ts))}</div>
      </div>
      <div class="row-actions">
        <button class="btn ghost small mobile-only" data-action="ws-back">返回列表</button>
      </div>
    </div>
    <div class="detail-stats">
      <span class="stat-chip">会话 <b>${logSessChip(l.session)}</b></span>
    </div>
    <div class="detail-scroll">
      <pre class="log-detail-pre">${esc(l.content)}</pre>
    </div>
  </div>`;
}

function openLogDetail(key) {
  state.logSelKey = key;
  state.logDetailKey = "";
  qsa("#log-body .log-line").forEach((el) => el.classList.toggle("active", el.dataset.key === key));
  renderLogDetail(true);
  wsShow("logs");
}

if (typeof WS_BACK === "object") {
  WS_BACK.logs = () => {
    state.logSelKey = null;
    state.logDetailKey = "";
    qsa("#log-body .log-line").forEach((el) => el.classList.remove("active"));
    renderLogDetail(true);
  };
}
