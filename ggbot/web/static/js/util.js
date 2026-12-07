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
  dash: ["仪表盘", "在线状态与运行读数"],
  logs: ["日志", "按等级筛选日志"],
  sessions: ["会话", "跨会话时间线"],
  schedule: ["日程", "今天的时间线与待触发日程"],
  memory: ["记忆", "长期记忆台账"],
  emojis: ["表情包", "本地素材库"],
  persona: ["人设", "所有会话共用的系统提示词"],
  settings: ["设置", "热更新并写回 config.json"],
  permissions: ["用户", "成员等级与门槛"],
  tools: ["工具", "启停、门槛与模型可见性"],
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
  status: null,
  stats: null,
  sessions: [],
  selectedSession: null,
  timeline: null,
  timelineFilter: { q: "", session_id: "", role: "" },
  timelineSeq: 0,
  sessionSeq: 0,
  sessionMeta: null,
  sessionMsgs: [],
  sessionTotal: 0,
  sessionHasMore: false,
  memItems: [],
  memSel: null,
  memLimits: {},
  memUsage: null,
  memoryQuery: "",
  memoryUseSearch: false,
  emojiItems: [],
  emojiSel: null,
  emojiMode: "",
  emojiMax: 0,
  emojiMaxBytes: 0,
  loading: {},
  pending: {},
  timers: [],
  confirmResolve: null,
  tools: [],
  toolCat: "",
  toolSel: null,
  actors: [],
  actorSel: null,
  /* 这些数一律由后端给（等级契约、记忆契约、人设字数上限），前端不留第二份手写的值：
     改了后端口径而面板没跟上，只会是「这里显示空/0」这种看得见的问题，不会静默错。 */
  levelNames: {},
  defaultLevel: null,
  maxLevel: null,
  lockedLevel: null,
  lockedName: "",
  logsRendered: false,
  logItems: [],
  logSelKey: null,
  logDetailKey: "",
  personaMax: 0,
  memImpMin: 0,
  memImpMax: 0,
  scheduleItems: [],
  scheduleSel: null,
  scheduleTotal: 0,
  scheduleStats: {},
  scheduleLimits: {},
  scheduleLimit: 0,
};

