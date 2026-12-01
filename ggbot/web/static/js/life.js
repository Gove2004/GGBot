"use strict";

/* ================= 生活日记 ================= */
/* 后端给一天的时间线，页面只负责画和把编辑送回 /api/life/blocks。 */

function renderLifePage(life) {
  const body = qs("#life-body");
  const day = qs("#life-day");
  if (!body || !life) return;
  if (!day.value) day.value = life.day || life.today || "";
  const blocks = life.blocks || [];
  if (!blocks.length) {
    body.innerHTML = '<div class="empty">这一天还没有日记</div>';
    return;
  }
  body.innerHTML = blocks.map((b) => `
    <div class="task-row" data-life-start="${esc(b.start)}" title="点一下填入上方编辑">
      <div class="task-main">
        <div class="task-instruction"><span class="mono">${esc(b.start)}-${esc(b.end)}</span> ${esc(b.event)}</div>
        <div class="task-meta">${esc(life.day || "")}${life.writes ? ` · 已写 ${life.writes} 次` : ""}</div>
      </div>
    </div>`).join("");
  body.querySelectorAll("[data-life-start]").forEach((row) => {
    row.addEventListener("click", () => {
      const b = blocks.find((x) => x.start === row.dataset.lifeStart);
      if (!b) return;
      qs("#life-start").value = b.start;
      qs("#life-end").value = b.end;
      qs("#life-event").value = b.event;
      qs("#life-event").focus();
    });
  });
}
