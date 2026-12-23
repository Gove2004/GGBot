"use strict";

/* ================= 工具 ================= */
const qs = (sel, root) => (root || document).querySelector(sel);
const qsa = (sel, root) => Array.from((root || document).querySelectorAll(sel));
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

/* 写操作在途禁用：按钮/下拉在 await 期间置灰并挡住重复点击，结束后恢复。
   返回 fn 的 Promise；同一元素上重复触发直接忽略。 */
async function busy(el, fn) {
  if (!el) return fn();
  if (el.dataset && el.dataset.busy === "1") return undefined;
  if (el.dataset) el.dataset.busy = "1";
  const was = !!el.disabled;
  el.disabled = true;
  try {
    return await fn();
  } finally {
    if (el.dataset) delete el.dataset.busy;
    el.disabled = was;
  }
}

/* 侧栏与顶栏共用的页面名：顺序跟侧栏的四组一致：现场 → 对话 → 知识 → 配置。 */
const PAGE_META = {
  dash: "仪表盘",
  logs: "日志",
  sessions: "会话",
  schedule: "日程",
  memory: "记忆",
  emojis: "表情包",
  persona: "提示词",
  settings: "设置",
  permissions: "用户",
  tools: "工具",
};

const REASON = {
  initial: "刚启动",
  scheduled: "自然上线",
  "wake-on-at": "被@唤醒",
  "wake-on-name": "喊名唤醒",
  "wake-on-private": "私聊唤醒",
  schedule: "日程唤醒",
  timeout: "自然下线",
  "reply-renew": "聊天续期",
  idle: "静默",
};

const state = {
  page: "dash",
  wsPage: "dash",
  status: null,
  stats: null,
  sessions: [],
  sessionsTotal: 0,
  selectedSession: null,
  sessionSeq: 0,
  sessionMeta: null,
  sessionMsgs: [],
  sessionTotal: 0,
  sessionHasMore: false,
  sessionArchiving: null,   // 会话详情「归入记忆」在途进度：{ sid, running, messages, queued }
  sessionArchiveTimer: 0,
  memItems: [],
  memQueue: null,
  memOffset: 0,
  memTotal: 0,
  memoryQuery: "",
  memoryUseSearch: false,
  emojiItems: [],
  emojiMax: 0,
  loading: {},
  pending: {},
  timers: [],
  confirmResolve: null,
  tools: [],
  toolCat: "",
  actors: [],
  /* 这些数一律由后端给（等级契约、记忆契约、人设字数上限），前端不留第二份手写的值：
     改了后端口径而面板没跟上，只会是「这里显示空/0」这种看得见的问题，不会静默错。 */
  levelNames: {},
  defaultLevel: null,
  maxLevel: null,
  lockedLevel: null,
  lockedName: "",
  logsRendered: false,
  logItems: [],
  personaMax: 0,
  scheduleItems: [],
  scheduleSel: null,
  scheduleTotal: 0,
  scheduleStats: {},
  scheduleLimits: {},
  scheduleLimit: 0,
};

