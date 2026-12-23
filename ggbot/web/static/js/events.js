"use strict";

/* ================= 事件 ================= */
document.addEventListener("click", async (event) => {
  const pageBtn = event.target.closest("[data-page]");
  if (pageBtn) { switchPage(pageBtn.dataset.page); return; }

  const el = event.target.closest("[data-action]");
  if (!el) return;
  const action = el.dataset.action;
  const id = el.dataset.id;
  const sid = el.dataset.sid;

  switch (action) {
    case "toggle-sidebar":
      qs("#sidebar").classList.toggle("open");
      qs("#side-overlay").classList.toggle("hidden", !qs("#sidebar").classList.contains("open"));
      break;
    case "close-sidebar":
      closeSidebar();
      break;
    case "close-mobile-nav":
      setMobileLevel("list");
      break;
    case "mobile-back":
      if (qs("#app").classList.contains("m-detail")) wsBack();
      else setMobileLevel("nav");
      break;
    case "toggle-rail":
      setRail(!qs("#app").classList.contains("rail"));
      break;
    case "toggle-theme":
      // 切换本身由 theme.js 负责（写 localStorage + 翻 data-theme），这里只挂事件
      toggleTheme();
      break;
    case "refresh":
      toast("正在刷新…", "info");
      refreshShell();
      reloadPage();
      break;
    case "logout":
      doLogout();
      break;
    case "refresh-sessions":
      reloadPage("sessions");
      break;
    case "refresh-emojis":
      // 手动刷新就是要立刻重扫目录（子目录里刚丢的图，扫目录缓存可能还没跟上）
      reloadPage("emojis", { force: "1" });
      break;
    case "refresh-logs":
      reloadPage("logs");
      break;
    case "refresh-schedule":
      reloadPage("schedule");
      break;
    case "refresh-permissions":
      reloadPage("permissions");
      break;
    case "refresh-tools":
      reloadPage("tools");
      break;
    case "tool-toggle": {
      const name = el.dataset.tool;
      const enabled = el.dataset.enabled === "1";
      await busy(el, async () => {
        try {
          await api(`/api/tools/${encodeURIComponent(name)}/toggle`, {
            method: "POST", body: { enabled: !enabled },
          });
          toast(`已${enabled ? "停用" : "启用"} ${name}`, "success");
          reloadPage();
        } catch (err) { toast(err.message, "error"); }
      });
      break;
    }
    case "session-view":
      openSessionDetail(sid);
      break;
    case "log-view":
      openLogDetail(el.dataset.key);
      break;
    case "schedule-view":
      openScheduleDetail(id);
      break;
    case "session-archive":
      await archiveSession(sid);
      break;
    case "session-clear":
      await busy(el, () => clearSession(sid));
      break;
    case "session-more":
      loadOlderSessionMessages();
      break;
    case "session-delete":
      await busy(el, () => deleteSession(sid));
      break;
    case "memory-search":
      searchMemories();
      break;
    case "memory-edit":
      openMemoryEdit(id);
      break;
    case "memory-save":
      await busy(el, () => saveMemory(id));
      break;
    case "memory-delete":
      await busy(el, () => deleteMemory(id));
      break;
    case "memory-merge-similar":
      await busy(el, () => openMemoryMergeSimilar());
      break;
    case "memory-retry-failed":
      await busy(el, () => retryFailedMemories());
      break;
    case "memory-merge-similar-save":
      await busy(el, () => saveMemoryMergeSimilar());
      break;
    case "memory-more":
      loadMoreMemories();
      break;
    case "schedule-delete":
      await busy(el, () => deleteSchedule(id));
      break;
    case "schedule-purge":
      openSchedulePurge();
      break;
    case "schedule-purge-run":
      await busy(el, () => purgeSchedules());
      break;
    case "schedule-sweep":
      await busy(el, () => sweepSchedules());
      break;
    case "schedule-more":
      loadMoreSchedules();
      break;
    case "emoji-view":
      openEmoji(el.dataset.file);
      break;
    case "emoji-save-desc":
      await busy(el, () => saveEmojiDesc(el.dataset.file));
      break;
    case "emoji-delete":
      await busy(el, () => deleteEmoji(el.dataset.file));
      break;
    case "save-config":
      await busy(el, () => saveConfig());
      break;
    case "save-models":
      await busy(el, () => saveModels());
      break;
    case "qq-onboard-start":
      await busy(el, () => startQqOnboard());
      break;
    case "refresh-persona":
      // 带参数就是「明确要拉」：正在编辑时靠这个绕过 PAGE_HOLD（见 refresh.js）
      reloadPage("persona", { force: "1" });
      break;
    case "persona-show-default":
      showPersonaDefault();
      break;
    case "persona-default":
      fillPersonaDefault();
      if (!qs("#modal-root").classList.contains("hidden")) closeModal();
      break;
    case "persona-save":
      await busy(el, () => savePersona());
      break;
    case "modal-close":
      closeModal();
      break;
    case "confirm-yes": {
      const r = state.confirmResolve;
      state.confirmResolve = null;
      closeModal();
      if (r) r(true);
      break;
    }
    case "confirm-no":
      closeModal(false);
      break;
    default:
      break;
  }
});

/* 图片加载失败（媒体过期/签名失效）降级成文字链接。
   CSP 禁止内联 onerror，所以用捕获阶段的 error 监听；error 不冒泡，必须在捕获里接。 */
document.addEventListener("error", (event) => {
  const img = event.target;
  if (!img || img.tagName !== "IMG") return;
  const box = img.closest(".attach-image");
  if (box) box.classList.add("broken");
}, true);

document.addEventListener("change", (event) => {
  if (event.target.id === "tool-cats") {
    state.toolCat = event.target.value;
    renderTools();
    return;
  }
  const actorSel = event.target.closest("select[data-actor-level]");
  if (actorSel) {
    busy(actorSel, () => saveActorLevel(actorSel.dataset.openid, actorSel.value));
    return;
  }
  const toolSel = event.target.closest("select[data-tool-level]");
  if (toolSel) busy(toolSel, () => saveToolLevel(toolSel.dataset.tool, toolSel.value));
});

document.addEventListener("keydown", (event) => {
  if (trapModalFocus(event)) return;
  if (event.key === "Escape") {
    if (!qs("#modal-root").classList.contains("hidden")) closeModal(false);
    else closeSidebar();
    return;
  }
  // 日志行是 role=button 的 div：键盘 Enter/Space 要和鼠标点击走同一条动作
  if ((event.key === "Enter" || event.key === " ") &&
      !event.target.closest("button, a, input, select, textarea")) {
    const row = event.target.closest('[role="button"][data-action]');
    if (row) {
      event.preventDefault();
      row.click();
    }
  }
});

window.addEventListener("hashchange", () => {
  const name = location.hash.slice(1);
  if (PAGE_META[name] && name !== state.page) switchPage(name);
});

document.addEventListener("DOMContentLoaded", () => {
  qs("#login-form").addEventListener("submit", doLogin);

  let rail = false;
  try { rail = localStorage.getItem("ggbot.rail") === "1"; } catch (_) { /* ignore */ }
  setRail(rail);

  // 主题色在 <head> 的 theme.js 里就翻好了，这里只补一次按钮的提示文字——那时 body 还不存在
  applyTheme(currentTheme());

  qs("#sess-q").addEventListener("input", renderSessions);
  qs("#emoji-q").addEventListener("input", paintEmojiGrid);
  qs("#persona-text").addEventListener("input", renderPersonaMeta);
  // 换筛选条件时把载入窗口收回默认，否则会带着上一次「载入更多」的偏移量
  ["#schedule-session", "#schedule-status"].forEach((sel) =>
    qs(sel).addEventListener("change", () => {
      state.scheduleLimit = 0;
      reloadPage("schedule");
    }));
  let scheduleTimer = null;
  qs("#schedule-q").addEventListener("input", () => {
    clearTimeout(scheduleTimer);
    scheduleTimer = setTimeout(() => {
      state.scheduleLimit = 0;
      reloadPage("schedule");
    }, 350);
  });

  qs("#mem-q").addEventListener("keydown", (e) => { if (e.key === "Enter") searchMemories(); });

  qs("#log-level").addEventListener("change", () => reloadPage("logs"));
  qs("#log-auto").addEventListener("change", (e) => {
    if (!e.target.checked) return;
    const wrap = qs(".log-wrap");
    if (wrap) wrap.scrollTop = wrap.scrollHeight;
    reloadPage("logs");
  });
  qsa("[data-path]").forEach((el) => {
    el.addEventListener("input", () => setConfigDirty(true));
    el.addEventListener("change", () => setConfigDirty(true));
  });
  qsa("[data-model-role]").forEach((el) => {
    el.addEventListener("input", () => setModelsDirty(true));
    el.addEventListener("change", () => setModelsDirty(true));
  });
  let logTimer = null;
  ["#log-session", "#log-q"].forEach((sel) => {
    qs(sel).addEventListener("input", () => {
      clearTimeout(logTimer);
      logTimer = setTimeout(() => reloadPage("logs"), 350);
    });
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !qs("#app").classList.contains("hidden")) refreshShell();
  });

  boot();
});
