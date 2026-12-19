"""QQ 官方「扫码连接」协议：创建绑定任务、轮询结果、解密并校验机器人凭据。

流程（2026-12 官方 q.qq.com 接口）：
1. POST https://q.qq.com/lite/create_bind_task，body {"key": base64(32 字节随机数)}
2. 把 https://q.qq.com/qqbot/openclaw/connect.html?task_id=<id>&_wv=2 画成二维码
3. 每 2 秒 POST https://q.qq.com/lite/poll_bind_result；status 3 过期自动换新码，
   status 2 拿 bot_appid + AES-256-GCM 加密的 AppSecret
4. 用 bots.qq.com/app/getAppAccessToken 验一次凭据，再写入 config

本模块只依赖 core/config 与 httpx；Web 层通过 Panel.onboard 拿到 QrOnboardService，
不直接 import ggbot.qq（架构守卫）。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import time
from urllib.parse import quote

import httpx

from ggbot import __version__
from ggbot.qq import qrcode
from ggbot.qq.aesgcm import aes_gcm_decrypt

logger = logging.getLogger("ggbot.bot")

CREATE_URL = "https://q.qq.com/lite/create_bind_task"
POLL_URL = "https://q.qq.com/lite/poll_bind_result"
TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
CONNECT_URL = "https://q.qq.com/qqbot/openclaw/connect.html"

POLL_INTERVAL_SEC = 2.0
POLL_TIMEOUT_SEC = 300.0

# status：0 空闲 / 1 等待扫码 / 2 成功 / 3 过期换码中 / -1 失败
IDLE, WAITING, SUCCESS, REFRESHING, ERROR = 0, 1, 2, 3, -1


def _headers() -> dict[str, str]:
    # Accept: application/json 必带，否则 q.qq.com 返回 JS 反爬挑战页
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": f"GGBot/{__version__}",
    }


async def _post_json(url: str, payload: dict) -> dict:
    async with httpx.AsyncClient(timeout=10.0, headers=_headers()) as client:
        resp = await client.post(url, json=payload)
    # q.qq.com 偶发非 200 但 JSON 仍可读：先尝试解析，再看 retcode
    try:
        data = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"上游返回非 JSON（HTTP {resp.status_code}）") from exc
    if not isinstance(data, dict):
        raise RuntimeError("上游响应格式异常")
    return data


def _api_data(url: str, data: dict) -> dict:
    if data.get("retcode") not in (0, "0"):
        msg = data.get("msg") or data.get("message") or "未知错误"
        raise RuntimeError(f"接口错误 [{data.get('retcode')}] {msg}")
    out = data.get("data")
    if not isinstance(out, dict):
        raise RuntimeError("上游响应缺少 data")
    return out


def _connect_url(task_id: str, source: str = "") -> str:
    url = f"{CONNECT_URL}?task_id={quote(task_id)}&_wv=2"
    return f"{url}&source={quote(source)}" if source else url


async def create_bind_task(source: str = "") -> tuple[str, str, str]:
    """创建绑定任务，返回 (task_id, 本地 AES key 的 base64, 二维码 URL)。"""
    key = base64.b64encode(os.urandom(32)).decode("ascii")
    data = _api_data(CREATE_URL, await _post_json(CREATE_URL, {"key": key}))
    task_id = str(data.get("task_id") or "").strip()
    if not task_id:
        raise RuntimeError("绑定任务缺少 task_id")
    return task_id, key, _connect_url(task_id, source)


async def poll_bind_result(task_id: str) -> dict:
    data = _api_data(POLL_URL, await _post_json(POLL_URL, {"task_id": task_id}))
    return data


def decrypt_secret(encrypted_b64: str, key_b64: str) -> str:
    """解密 bot_encrypt_secret：base64(IV 12 | ciphertext | tag 16)，无 AAD。"""
    try:
        raw = base64.b64decode(encrypted_b64)
        key = base64.b64decode(key_b64)
    except (ValueError, TypeError) as exc:
        raise RuntimeError("AppSecret 密文格式异常") from exc
    if len(raw) < 28:
        raise RuntimeError("AppSecret 密文长度异常")
    try:
        plain = aes_gcm_decrypt(key, raw[:12], raw[12:-16], raw[-16:])
        return plain.decode("utf-8").strip()
    except (ValueError, UnicodeDecodeError) as exc:
        raise RuntimeError("AppSecret 解密失败") from exc


async def validate_credentials(appid: str, secret: str) -> None:
    """用官方 access_token 接口验证 AppID / AppSecret 可用；不记录 secret。"""
    data = await _post_json(TOKEN_URL, {"appId": appid, "clientSecret": secret})
    if data.get("access_token"):
        return
    msg = data.get("msg") or data.get("message") or data.get("code") or "凭据校验失败"
    raise RuntimeError(str(msg))


class QrOnboardService:
    """一次面板进程内只保留一个活跃扫码任务，后台轮询并把成功凭据写进 config。"""

    def __init__(self, cfg, *, source: str = "",
                 poll_interval: float = POLL_INTERVAL_SEC,
                 poll_timeout: float = POLL_TIMEOUT_SEC):
        self.cfg = cfg
        self.source = source
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self._task_id = ""
        self._key = ""
        self._task: asyncio.Task | None = None
        self._state: dict = self._idle()

    @staticmethod
    def _idle() -> dict:
        return {"status": IDLE, "qr_url": "", "qr_image": "", "appid": "",
                "error": "", "refreshed": False, "updated_at": time.time()}

    def snapshot(self) -> dict:
        # 只暴露 appid；secret / key / task_id 一律不出后端
        out = {k: self._state.get(k, "") for k in
               ("status", "qr_url", "qr_image", "appid", "error", "refreshed", "updated_at")}
        return out

    async def start(self) -> dict:
        await self._stop_task()
        self._state = {**self._idle(), "status": WAITING}
        try:
            await self._new_task()
        except Exception as exc:  # noqa: BLE001
            self._fail(str(exc))
            raise
        self._task = asyncio.create_task(self._poll_loop())
        return self.snapshot()

    async def cancel(self) -> None:
        await self._stop_task()
        self._state = self._idle()
        self._task_id = self._key = ""

    async def _stop_task(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _new_task(self) -> None:
        task_id, key, url = await create_bind_task(self.source)
        self._task_id, self._key = task_id, key
        self._state.update({
            "qr_url": url,
            "qr_image": qrcode.data_url(url),
            "error": "",
            "status": WAITING,
            "updated_at": time.time(),
        })

    def _fail(self, message: str) -> None:
        self._state.update({"status": ERROR, "error": message, "updated_at": time.time()})
        logger.warning("QQ 扫码绑定失败: %s", message)

    async def _poll_loop(self) -> None:
        deadline = time.monotonic() + self.poll_timeout
        try:
            while True:
                data = await poll_bind_result(self._task_id)
                try:
                    status = int(data.get("status", -1))
                except (TypeError, ValueError):
                    status = -1
                if status in (0, 1):
                    if self._state.get("status") != WAITING:
                        self._state.update({"status": WAITING, "updated_at": time.time()})
                elif status == 3:
                    self._state.update({"status": REFRESHING, "refreshed": True,
                                        "updated_at": time.time()})
                    await self._new_task()
                    deadline = time.monotonic() + self.poll_timeout
                    await asyncio.sleep(self.poll_interval)
                    continue
                elif status == 2:
                    await self._complete(data)
                    return
                else:
                    msg = data.get("msg") or data.get("errmsg") or "绑定状态异常"
                    self._fail(str(msg))
                    return
                if time.monotonic() >= deadline:
                    self._fail("等待扫码超时，请重新获取二维码")
                    return
                await asyncio.sleep(self.poll_interval)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 后台轮询任何异常都要落到可见状态
            self._fail(str(exc) or exc.__class__.__name__)

    async def _complete(self, data: dict) -> None:
        appid = str(data.get("bot_appid") or "").strip()
        encrypted = str(data.get("bot_encrypt_secret") or "").strip()
        if not appid or appid == "0" or not encrypted:
            raise RuntimeError("绑定结果缺少凭据")
        secret = decrypt_secret(encrypted, self._key)
        await validate_credentials(appid, secret)
        changed = self.cfg.apply_qq_credentials(appid, secret)
        self._state.update({
            "status": SUCCESS,
            "appid": appid,
            "qr_url": "",
            "qr_image": "",
            "error": "",
            "refreshed": False,
            "updated_at": time.time(),
        })
        # 只记 AppID 前四位，绝不记 AppSecret / task_id / 二维码链接
        logger.info("QQ 扫码绑定成功 AppID=%s…%s", appid[:4],
                    "（已切换机器人，bot_openid 已清空）" if changed else "")