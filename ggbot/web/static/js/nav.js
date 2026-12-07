"use strict";

/* ================= 页面切换 ================= */
function switchPage(name) {
  if (!PAGE_META[name]) name = "dash";
  state.page = name;
  if (location.hash.slice(1) !== name) history.replaceState(null, "", "#" + name);
  qsa(".page").forEach((p) => p.classList.add("hidden"));
  const page = qs(`#page-${name}`);
  if (page) page.classList.remove("hidden");
  // 切页回到「列表」层：详情只在选中某一条之后才展开
  const ws = page && qs(".master-detail", page);
  if (ws) ws.classList.remove("show-detail");
  // 手机上从侧栏进会话页必须先看到列表，不能沿用上次的详情选中
  if (name === "sessions" && isMobile()) state.selectedSession = null;
  setMobileLevel("list");
  qsa(".nav-item").forEach((n) => {
    const on = n.dataset.page === name;
    n.classList.toggle("active", on);
    // 分组重排后组名靠 role=group 念出来，当前页要靠 aria-current，不然读屏只听得见一串同名按钮
    if (on) n.setAttribute("aria-current", "page");
    else n.removeAttribute("aria-current");
  });
  const meta = PAGE_META[name];
  qs("#page-title").textContent = meta[0];
  qs("#page-sub").textContent = meta[1];
  closeSidebar();
  if (name === "logs") state.logsRendered = false;
  // 进页面只发一次请求：这一页要画的数据后端一次给齐（见 refresh.js）
  armPageTimer();
  reloadPage(name);
}

function closeSidebar() {
  qs("#sidebar").classList.remove("open");
  qs("#side-overlay").classList.add("hidden");
}

function setRail(on) {
  qs("#app").classList.toggle("rail", !!on);
  qsa(".nav-item").forEach((n) => {
    const t = n.querySelector("span");
    if (t) n.title = t.textContent;
  });
  try { localStorage.setItem("ggbot.rail", on ? "1" : "0"); } catch (_) { /* ignore */ }
}

/* ================= 三栏工作区 =================
 * 桌面：侧栏 | 中栏列表 | 右栏详情，三块同时在场。
 * 手机：侧栏独立成一屏（m-nav）→ 列表（m-list）→ 详情（m-detail），逐级返回。
 * 每页的 .master-detail 就是工作区；列表项带 data-action="ws-select" data-id，
 * 详情面板带 data-panel。没有天然列表的页（设置 / 仪表盘等）也按这一套拆。 */
const MOBILE_QUERY = "(max-width: 900px)";

function isMobile() {
  return window.matchMedia(MOBILE_QUERY).matches;
}

function setMobileLevel(level) {
  const app = qs("#app");
  if (!app) return;
  app.classList.toggle("m-nav", level === "nav");
  app.classList.toggle("m-list", level === "list");
  app.classList.toggle("m-detail", level === "detail");
  const back = qs("#m-back");
  if (back) back.classList.toggle("hidden", level === "nav");
}

/* 页面自己的「选中项 → 详情内容」钩子，由各页脚本在加载时挂上 */
const WS_SELECT = {};
const WS_BACK = {};

function wsRoot(page) {
  const el = qs(`#page-${page || state.page}`);
  return el ? qs(".master-detail", el) : null;
}

/* 通用选中：高亮列表项、切面板，然后把手机推到详情层。
   动态详情页在 WS_SELECT 里自己重画右栏。 */
function wsSelect(id) {
  const page = state.page;
  const pageEl = qs(`#page-${page}`);
  const ws = pageEl && qs(".master-detail", pageEl);
  if (!ws) return;
  qsa(".ws-item", pageEl).forEach((b) => b.classList.toggle("active", b.dataset.id === id));
  qsa("[data-panel]", pageEl).forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== id));
  ws.classList.add("show-detail");
  ws.dataset.sel = id;
  setMobileLevel("detail");
  if (WS_SELECT[page]) WS_SELECT[page](id);
}

/* 动态详情页自己找到了条目：只负责把右栏铺开 */
function wsShow(page) {
  const ws = wsRoot(page);
  if (ws) ws.classList.add("show-detail");
  setMobileLevel("detail");
}

/* 返回上一级：先收起详情，再让页面清掉自己的选中项 */
function wsBack() {
  const page = state.page;
  const ws = wsRoot(page);
  if (ws) ws.classList.remove("show-detail");
  if (WS_BACK[page]) WS_BACK[page]();
  setMobileLevel("list");
}
