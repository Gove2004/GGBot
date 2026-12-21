"use strict";

/* ================= 工具 ================= */
const qs = (sel, root) => (root || document).querySelector(sel);
const qsa = (sel, root) => Array.from((root || document).querySelectorAll(sel));
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

/* 侧栏与顶栏共用的页面名：顺序跟侧栏的四组一致：现场 → 对话 → 知识 → 配置。 */
const PAGE_META = {
  dash: "仪表盘",
  logs: "日志",
  sessions: "会话",
  schedule: "日程",
  context: "上下文",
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
  selectedSession: null,
  context: null,
  contextKey: null,
  sessionSeq: 0,
  sessionMeta: null,
  sessionMsgs: [],
  sessionTotal: 0,
  sessionHasMore: false,
  memItems: [],
  memQueue: null,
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
  contextArchiving: false,
  contextArchiveDone: 0,
};

