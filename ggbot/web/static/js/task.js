"use strict";

/* ================= 定时任务 =================
 * 真相只在 tasks 表里（巡检循环读同一张表），所以这一页只做「看 + 删 + 清理」，
 * 不给新建：排任务靠对话里的 when/repeat，面板再长一套时间输入就是第二个解析实现。
 */
const TASK_STATUS = {
  pending: ["在排", "warn"],
  fired: ["已跑完", "ok"],
  cancelled: ["已取消", "gray"],
  expired: ["已过期", "fail"],
  failed: ["已失败", "fail"],
};

function taskBadge(status) {
  const m = TASK_STATUS[status] || [status || "—", "gray"];
  return `<span class="badge ${m[1]}">${esc(m[0])}</span>`;
}

function taskSpan(sec) {
  const n = Math.abs(Math.floor(Number(sec) || 0));
  if (n < 60) return `${n}秒`;
  if (n < 3600) return `${Math.floor(n / 60)}分`;
  if (n < 86400) return `${Math.floor(n / 3600)}小时${Math.floor((n % 3600) / 60)}分`;
  return `${Math.floor(n / 86400)}天${Math.floor((n % 86400) / 3600)}小时`;
}

function taskDue(ts) {
  const d = new Date(Number(ts) * 1000);
  if (!isFinite(d.getTime())) return "—";
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/* 待触发的分四堆：已经过点的、今天剩下的、这周之内的、更远的 */
function taskBucket(r, now) {
  if (r.status !== "pending") return "history";
  if (r.due_ts < now) return "overdue";
  const day = new Date(now * 1000);
  day.setHours(24, 0, 0, 0);
  if (r.due_ts < day.getTime() / 1000) return "today";
  if (r.due_ts < day.getTime() / 1000 + 6 * 86400) return "week";
  return "later";
}

const TASK_GROUP_LABEL = {
  overdue: ["已经过点", "fail"],
  today: ["今天要跑", "warn"],
  week: ["这周之内", "ok"],
  later: ["以后", "gray"],
  history: ["历史", "gray"],
};

function taskMeta(r) {
  const bits = [];
  if (r.rule) {
    const times = Number(r.times) || 0;
    const fired = Number(r.fired_count) || 0;
    bits.push(`<span class="badge on">${esc(r.rule_label)}${times > 0 ? ` ${fired}/${times}` : ` 已跑 ${fired}`}</span>`);
  }
  bits.push(sessChip(r.session_id, "tiny"));
  bits.push(`<span class="muted">谁排的 ${esc(r.owner_name || "—")}</span>`);
  bits.push(`<span class="muted mono">#${esc(r.id)}</span>`);
  if (Number(r.fail_count) > 0) {
    bits.push(`<span class="badge fail">失败 ${esc(r.fail_count)}${r.last_error ? ` · ${esc(r.last_error)}` : ""}</span>`);
  }
  if (r.status === "pending" && !r.rule) bits.push(taskBadge("pending"));
  if (r.status !== "pending") bits.push(taskBadge(r.status));
  if (r.fired_at) bits.push(`<span class="muted small">落定 ${esc(r.fired_at)}</span>`);
  return bits.join("");
}

function taskItem(r, now) {
  const gap = Number(r.due_ts) - now;
  const left = r.status === "pending"
    ? (gap >= 0 ? `${taskSpan(gap)}后` : `过点 ${taskSpan(gap)}`)
    : `${taskSpan(gap)}${gap >= 0 ? "后" : "前"}`;
  const ops = [
    `<button class="btn ghost small" data-action="task-delete" data-id="${esc(r.id)}">删除</button>`,
  ];
  return `<div class="task-item ${taskBucket(r, now)}">
    <div class="task-when">
      <div class="task-clock mono">${esc(taskDue(r.due_ts))}</div>
      <div class="task-gap muted">${esc(left)}</div>
    </div>
    <div class="task-main">
      <div class="task-text">${esc(r.instruction)}</div>
      <div class="task-meta">${taskMeta(r)}</div>
    </div>
    <div class="task-ops">${ops.join("")}</div>
  </div>`;
}

const TASK_PAGE = 50;      // 一次拉 50 条；「载入更多」是把窗口撑大，不是翻页
const TASK_WINDOW = 500;   // 后端单次最多给 500 条，再要靠筛选缩小范围

const TASK_ORIGIN = {
  ai_nightly: "AI 编排",
  ai_inline: "AI 自排",
  user: "用户",
  system: "系统",
};

/* 今天的时间线：plan 块只记录、不唤醒；「此刻」由后端算好，前端只负责画 */
function taskTimelineHtml() {
  const rows = state.taskTimeline || [];
  if (!rows.length) return "";
  const items = rows.map((b) => `<div class="life-row">
      <span class="life-time mono">${esc(b.start)}-${esc(b.end)}</span>
      <span class="life-event">${esc(b.event)}
        <span class="badge ${b.now ? "on" : "gray"}">${b.now ? "此刻" : esc(TASK_ORIGIN[b.origin] || b.origin || "计划")}</span>
      </span>
    </div>`).join("");
  return `<div class="task-group">
    <div class="task-group-head"><span class="badge ok">今天 ${esc(state.taskDay || "")}</span>
      <span class="muted">${rows.length} 块</span></div>
    ${items}
  </div>`;
}

/* 任务页一次拿到 {items,total,offset,stats,limits,day,timeline}；筛选参数由 refresh.js 从这几个控件读。 */
function renderTaskPage(d) {
  state.taskItems = d.items || [];
  state.taskTotal = Number(d.total) || 0;
  state.taskStats = d.stats || {};
  state.taskLimits = d.limits || {};
  state.taskDay = d.day || "";
  state.taskTimeline = d.timeline || [];
  paintTasks();
}

function paintTasks() {
  const now = Date.now() / 1000;
  const items = state.taskItems;
  const body = qs("#task-body");
  const groups = {};
  items.forEach((r) => {
    const k = taskBucket(r, now);
    (groups[k] = groups[k] || []).push(r);
  });
  // 「全部」视图里后端是按落定时间排历史的，混进待触发的行就没有方向了——每一堆自己按到期时间排
  ["overdue", "today", "week", "later"].forEach((k) =>
    groups[k] && groups[k].sort((a, b) => a.due_ts - b.due_ts));
  const order = ["overdue", "today", "week", "later", "history"].filter((k) => groups[k] && groups[k].length);
  const html = order.map((k) => {
    const [label, tone] = TASK_GROUP_LABEL[k];
    return `<div class="task-group">
      <div class="task-group-head"><span class="badge ${tone}">${label}</span>
        <span class="muted">${groups[k].length} 条</span></div>
      ${groups[k].map((r) => taskItem(r, now)).join("")}
    </div>`;
  }).join("");
  const timeline = taskTimelineHtml();
  const bodyHtml = timeline + (html || (timeline ? "" : `<div class="empty">${
    qs("#task-session").value || qs("#task-q").value.trim()
      ? "这个筛选下没有日程"
      : "还没有日程（对机器人说「五分钟后提醒我…」或「每天 18 点看看这个网站有没有变化」就会挂上）"
  }</div>`));
  // 每秒轮询都会重画这张列表：不记一下滚动位置，读到一半就被弹回顶部
  const top = body.scrollTop;
  body.innerHTML = bodyHtml;
  body.scrollTop = top;

  const s = state.taskStats;
  const more = state.taskTotal > items.length;
  qs("#task-count").textContent = ` · 在排 ${s.pending || 0}（今天 ${s.today || 0} · 逾期 ${s.overdue || 0} · 周期 ${s.periodic || 0}）· 历史 ${
    (s.fired || 0) + (s.cancelled || 0) + (s.expired || 0) + (s.failed || 0)} 条`;
  qs("#task-more").classList.toggle("hidden", !more || items.length >= TASK_WINDOW);
  qs("#task-more-note").textContent = more
    ? items.length >= TASK_WINDOW
      ? `已显示 ${items.length} / ${state.taskTotal} 条 · 一次最多载 ${TASK_WINDOW} 条，用筛选缩小范围`
      : `已显示 ${items.length} / ${state.taskTotal} 条`
    : `共 ${state.taskTotal} 条`;
  const keep = state.taskLimits.keep_history_days, cap = state.taskLimits.max_rows;
  qs("#task-tip").textContent = (keep || cap)
    ? `已跑完/已取消/已过期/已失败的行保留 ${keep || "—"} 天，整表上限 ${cap || "—"} 行，超了从最旧的删起；在排的不参与清理，不想要了就逐条删除。`
    : "任务工具未挂载，历史清理入口暂时不可用。";
}

function loadMoreTasks() {
  state.taskLimit = Math.min((state.taskLimit || TASK_PAGE) + TASK_PAGE, TASK_WINDOW);
  reloadPage("task");
}

async function deleteTask(id) {
  const it = state.taskItems.find((x) => Number(x.id) === Number(id));
  const pending = it && it.status === "pending";
  const ok = await confirmAction("删除任务",
    `把 #${id} 这条记录从表里删掉，删了查不回来。${pending ? "删除后到点也不会跑。" : ""}`, "删除");
  if (!ok) return;
  try {
    await api(`/api/tasks/${encodeURIComponent(id)}`, { method: "DELETE" });
    toast(`已删除 #${id}`, "success");
    reloadPage("task");
  } catch (err) { toast(err.message, "error"); }
}

function openTaskPurge() {
  const s = state.taskStats;
  const sess = state.sessions.filter((x) => !x.virtual && x.id !== "system:0000").map((x) =>
    `<option value="${esc(x.id)}">${esc(x.label || labelFromKey(x.id))}</option>`).join("");
  openModal(
    "清理历史任务",
    `<label class="field"><span>删掉哪些</span><select id="task-purge-status" class="sel">
       <option value="">全部已结束（已跑完 ${s.fired || 0} · 已取消 ${s.cancelled || 0} · 已过期 ${s.expired || 0} · 已失败 ${s.failed || 0}）</option>
       <option value="fired">只删已跑完</option>
       <option value="cancelled">只删已取消</option>
       <option value="expired">只删已过期</option>
       <option value="failed">只删已失败</option>
     </select></label>
     <label class="field"><span>哪个会话</span><select id="task-purge-session" class="sel">
       <option value="">全部会话</option>${sess}</select></label>
     <label class="field"><span>再限定</span><select id="task-purge-days" class="sel">
       <option value="">不看时间</option>
       <option value="7">落定时间在 7 天以前</option>
       <option value="30">落定时间在 30 天以前</option>
       <option value="90">落定时间在 90 天以前</option>
     </select></label>
     <p class="card-sub">在排的任务不在清理范围里——不想让它跑，就在任务行上逐条删除。时间按落定（跑完/取消/过期/失败）那一刻算，不是到期时间。</p>`,
    `<button class="btn ghost" data-action="modal-close">取消</button>
     <button class="btn danger" data-action="task-purge-run">删除</button>`
  );
}

async function purgeTasks() {
  const params = new URLSearchParams();
  const st = qs("#task-purge-status").value;
  const sid = qs("#task-purge-session").value;
  const days = qs("#task-purge-days").value;
  if (st) params.set("status", st);
  if (sid) params.set("session_id", sid);
  if (days) params.set("before_days", days);
  if (!params.toString()) { toast("至少选一个条件", "error"); return; }
  try {
    const r = await api(`/api/tasks?${params}`, { method: "DELETE" });
    closeModal();
    toast(`已删掉 ${r.removed || 0} 条历史任务`, "success");
    state.taskLimit = TASK_PAGE;
    reloadPage("task");
  } catch (err) { toast(err.message, "error"); }
}

async function sweepTasks() {
  const keep = state.taskLimits.keep_history_days || "—";
  const cap = state.taskLimits.max_rows || "—";
  const ok = await confirmAction("按保留期清理",
    `删掉落定超过 ${keep} 天的已结束任务，整表还超 ${cap} 行就再从最旧的删起；在排的不动。`,
    "开始清理");
  if (!ok) return;
  try {
    const r = await api("/api/tasks/sweep", { method: "POST" });
    toast(`到期删 ${r.aged || 0} · 超限删 ${r.over || 0}（剩 ${r.total || 0} 条）`, "success");
    state.taskLimit = TASK_PAGE;
    reloadPage("task");
  } catch (err) { toast(err.message, "error"); }
}
