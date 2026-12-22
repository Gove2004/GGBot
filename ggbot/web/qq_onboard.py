"""QQ 机器人扫码绑定接口：创建任务、轮询状态、取消。

真正的协议与状态机在 ggbot/qq/onboard.py 的 QrOnboardService，由 main 装配后通过
Panel.onboard 传进来；Web 层不直接 import ggbot.qq（架构守卫要求单向依赖）。
"""

from __future__ import annotations

import logging

from fastapi import HTTPException, Request

from ggbot.web.guards import panel_of, protected_router

logger = logging.getLogger("ggbot.web")
router = protected_router()


def _service(request: Request):
    svc = getattr(panel_of(request), "onboard", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="扫码绑定服务未就绪")
    return svc


@router.post("/api/qq/onboard/start")
async def onboard_start(request: Request):
    svc = _service(request)
    try:
        return await svc.start()
    except Exception as exc:  # noqa: BLE001
        # 异常细节只进服务端日志，502 响应不回原始异常文本，避免向面板泄露内部路径/堆栈信息
        logger.exception("创建 QQ 扫码任务失败")
        raise HTTPException(status_code=502, detail="创建扫码任务失败，请稍后重试") from exc


@router.get("/api/qq/onboard/status")
async def onboard_status(request: Request):
    return _service(request).snapshot()


@router.post("/api/qq/onboard/cancel")
async def onboard_cancel(request: Request):
    await _service(request).cancel()
    return {"ok": True}