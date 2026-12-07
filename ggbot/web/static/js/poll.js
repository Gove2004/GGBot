"use strict";

/* ================= 轮询 ================= */
/* 两条定时器：外壳每秒一次（倒计时要走着看），当前页按 PAGE_LIVE 自己的节奏。
   不在 PAGE_LIVE 里的页面一个请求都不发——以前不管停在哪一页，每秒都要打 status / stats / sessions 三卡。 */

let pageTimer = null;

function startPolling() {
  stopPolling();
  state.timers.push(setInterval(() => {
    if (!document.hidden) refreshShell();
  }, 1000));
  armPageTimer();
}

/* 切页时重新挂：只有会自己变的那几页有定时器，间隔写在 PAGE_LIVE 里 */
function armPageTimer() {
  if (pageTimer) clearInterval(pageTimer);
  pageTimer = null;
  const every = PAGE_LIVE[state.page];
  if (!every) return;
  let tick = 0;
  pageTimer = setInterval(() => {
    if (document.hidden) return;
    tick += 1;
    if (state.page === "logs") {
      if (!qs("#log-auto").checked) return;
      // 带会话/关键词筛选时，后端要回溯最多 2MB 才能先筛后截；降到 5 秒一轮，
      // 不把「挂着看历史」变成每秒扫一遍日志。清掉筛选就回到 1 秒。
      const filtered = qs("#log-session").value.trim() || qs("#log-q").value.trim();
      if (filtered && tick % 5 !== 0) return;
    }
    reloadPage(state.page);
  }, every);
}

function stopPolling() {
  state.timers.forEach((t) => clearInterval(t));
  state.timers = [];
  if (pageTimer) clearInterval(pageTimer);
  pageTimer = null;
}
