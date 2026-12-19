"use strict";

/* ================= QQ 扫码绑定 =================
 * 弹窗展示二维码，后台的 QrOnboardService 负责 2 秒一次的轮询与过期换码；
 * 这里只按 2 秒串行查状态，关弹窗时调 cancel，成功后后端写 config、main 热连网关。 */
let _qqTimer = null;
let _qqActive = false;
let _qqDone = false;
let _qqLastQr = "";
let _qqRefreshed = false;

function renderQqBinding(config) {
  const appid = String(getPath(config || {}, "appid") || "").trim();
  const configured = /^[A-Za-z0-9]+$/.test(appid) && appid !== "0";
  const secretSet = getPath(config || {}, "appsecret") === "***";
  const appidEl = qs("#qq-appid");
  const secretEl = qs("#qq-secret-state");
  const btn = qs("#qq-bind-btn");
  if (appidEl) appidEl.textContent = configured ? appid : "未绑定";
  if (secretEl) secretEl.textContent = secretSet ? "已配置" : "未配置";
  if (btn) btn.textContent = configured ? "扫码换绑" : "扫码绑定";
}

function clearQqTimer() {
  if (_qqTimer) {
    clearTimeout(_qqTimer);
    _qqTimer = null;
  }
}

function stopQqOnboard(cancel) {
  clearQqTimer();
  const active = _qqActive;
  const done = _qqDone;
  _qqActive = false;
  if (cancel && active && !done) {
    api("/api/qq/onboard/cancel", { method: "POST" }).catch(() => {});
  }
  _qqDone = false;
  _qqLastQr = "";
  _qqRefreshed = false;
}

/* ui.js 的 closeModal 会在关闭任何弹窗时调用它 */
function onModalClosed() {
  stopQqOnboard(true);
}

function qqModalBody(st) {
  return `<div class="qq-onboard">
    <div class="qq-qr-wrap">
      <img id="qq-qr-img" class="qq-qr" alt="QQ 机器人绑定二维码" src="${esc(st.qr_image || "")}">
    </div>
    <div class="qq-onboard-side">
      <p class="qq-status" id="qq-status">用手机 QQ 扫描二维码</p>
      <ol class="qq-tips">
        <li>扫码后在页面上选择「创建新机器人」，推荐走新机器人。</li>
        <li>选择已有机器人会重新下发 AppSecret，原有部署可能因此失效。</li>
        <li>确认连接后凭据自动写入，GGBot 会重连 QQ 网关，无需重启。</li>
      </ol>
      <a class="qq-link" id="qq-open-link" href="${esc(st.qr_url || "#")}" target="_blank" rel="noopener">在浏览器中打开绑定页面</a>
    </div>
  </div>`;
}

function showQqModal(st) {
  _qqDone = false;
  _qqActive = true;
  _qqLastQr = st.qr_url || "";
  _qqRefreshed = false;
  openModal(
    "扫码绑定 QQ 机器人",
    qqModalBody(st),
    `<button class="btn ghost" data-action="modal-close">关闭</button>`
  );
}

function paintQqStatus(st) {
  const statusEl = qs("#qq-status");
  const img = qs("#qq-qr-img");
  const link = qs("#qq-open-link");
  if (!statusEl) return;
  statusEl.classList.toggle("error", st.status === -1);
  if (st.qr_image && img && st.qr_url !== _qqLastQr) {
    const hadQr = !!_qqLastQr;
    _qqLastQr = st.qr_url || "";
    img.src = st.qr_image;
    if (link && st.qr_url) link.href = st.qr_url;
    if (hadQr) _qqRefreshed = true;
  }
  if (st.status === -1) {
    statusEl.textContent = st.error ? `绑定失败：${st.error}` : "绑定失败，请关闭后重试";
  } else if (st.status === 0) {
    statusEl.classList.add("error");
    statusEl.textContent = "扫码任务已失效，请关闭后重新获取";
  } else if (st.status === 3 || _qqRefreshed) {
    statusEl.textContent = "二维码已过期并刷新，请重新扫码";
  } else {
    statusEl.textContent = "用手机 QQ 扫描二维码，并在手机上确认连接";
  }
}

function qqOnboardSuccess(st) {
  _qqDone = true;
  _qqActive = false;
  clearQqTimer();
  const appid = esc(st.appid || "");
  const body = `<div class="qq-success">
    <strong>绑定成功：AppID ${appid}</strong>
    <p>凭据已写入配置，GGBot 正在重连 QQ 网关，无需重启。若之前绑的是另一个机器人，旧的 bot_openid 已清空。</p>
    <p>还需要在 QQ 开放平台确认群 @ 事件订阅、群内全量消息与主动发言开关。</p>
  </div>`;
  qs("#modal-body").innerHTML = body;
  qs("#modal-foot").innerHTML = `<button class="btn primary" data-action="modal-close">完成</button>`;
  toast(`QQ 机器人已绑定：${st.appid || ""}`, "success");
  if (state.page === "settings") reloadPage("settings");
}

async function pollQqOnboard() {
  if (!_qqActive) return;
  try {
    const st = await api("/api/qq/onboard/status");
    if (!_qqActive) return;
    if (st.status === 2) {
      qqOnboardSuccess(st);
      return;
    }
    paintQqStatus(st);
    if (st.status === -1 || st.status === 0) {
      _qqActive = false;
      return;
    }
  } catch (err) {
    const statusEl = qs("#qq-status");
    if (statusEl) {
      statusEl.classList.add("error");
      statusEl.textContent = `状态查询失败：${err.message}`;
    }
    _qqActive = false;
    return;
  }
  _qqTimer = setTimeout(pollQqOnboard, 2000);
}

async function startQqOnboard() {
  clearQqTimer();
  _qqActive = false;
  _qqDone = false;
  _qqLastQr = "";
  _qqRefreshed = false;
  try {
    const st = await api("/api/qq/onboard/start", { method: "POST" });
    showQqModal(st);
    _qqTimer = setTimeout(pollQqOnboard, 2000);
  } catch (err) {
    toast(err.message, "error");
  }
}