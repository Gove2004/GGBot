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
function livePageKey() {
  return state.page === "memory" && state.memoryTab === "context" ? "context" : state.page;
}

function armPageTimer() {
  if (pageTimer) clearInterval(pageTimer);
  pageTimer = null;
  const key = livePageKey();
  const every = PAGE_LIVE[key];
  if (!every) return;
  let tick = 0;
  pageTimer = setInterval(() => {
    if (document.hidden) return;
    tick += 1;
    const live = livePageKey();
    if (!PAGE_LIVE[live]) return;
    if (live === "logs") {
      if (!qs("#log-auto").checked) return;
      // 带会话/关键词筛选时，后端要回溯最多 2MB 才能先筛后截；等级门槛同样要走
      // 先筛后截，不能按「每秒一轮」扫。降到 5 秒一轮，清掉筛选就回到 1 秒。
      const filtered = qs("#log-session").value.trim() || qs("#log-q").value.trim()
        || qs("#log-level").value !== "DEBUG";
      if (filtered && tick % 5 !== 0) return;
    }
    reloadPage(live);
  }, every);
}

function stopPolling() {
  state.timers.forEach((t) => clearInterval(t));
  state.timers = [];
  if (pageTimer) clearInterval(pageTimer);
  pageTimer = null;
}
