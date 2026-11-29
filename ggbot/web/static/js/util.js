"use strict";

/* ================= 工具 ================= */
const qs = (sel, root) => (root || document).querySelector(sel);
const qsa = (sel, root) => Array.from((root || document).querySelectorAll(sel));
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

/* 顺序跟侧栏的四组一致：现场 → 对话 → 知识 → 配置。
   查表用的是键，重排不影响行为，只是看代码时不用在两处来回跳。 */
const PAGE_META = {
  dash: ["仪表盘", "运行概览与实时状态"],
  logs: ["运行日志", "等级是门槛 · 会话与内容在全量日志里筛"],
  sessions: ["会话与时间线", "全局一条跨会话时间线 · 点会话看原始记录"],
  task: ["任务", "到点跑一个完整回合"],
  memory: ["记忆", "档案会被新事实取代 · 事件久了淡出"],
  emojis: ["表情包", "本地素材库"],
  persona: ["人设", "所有会话共用的系统提示词"],
  settings: ["设置", "热更新，写回 config.json"],
  permissions: ["权限", "发送者等级与工具门槛"],
  tools: ["工具", "一切皆 Tool · 可单独启停"],
};

const REASON = {
  initial: "刚启动",
  scheduled: "自然上线",
  "wake-on-at": "被@唤醒",
  timeout: "自然下线",
  "reply-renew": "聊天续期",
  idle: "静默",
};

const state = {
  page: "dash",
  status: null,
  stats: null,
  sessions: [],
  selectedSession: null,
  timeline: null,
  memItems: [],
  memLimits: {},
  memUsage: null,
  memoryQuery: "",
  memoryUseSearch: false,
  emojiItems: [],
  emojiMode: "",
  emojiMax: 0,
  emojiMaxBytes: 0,
  loading: {},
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
  personaMax: 0,
  memKinds: {},
  memImpMin: 0,
  memImpMax: 0,
  taskItems: [],
  taskTotal: 0,
  taskStats: {},
  taskLimits: {},
  taskLimit: 0,
};

