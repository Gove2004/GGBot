"""headless Chromium 兜底：纯 HTTP 被 WAF 关在外面或只拿到空壳时再渲一遍。

每一跳都重做公网校验（`_ssrf._assert_public_url`，以模块属性引用，测试桩落得到）。
没装 playwright 就整批失败并附装法（BROWSER_HINT）。
"""

from __future__ import annotations

import asyncio
import logging
import os

from . import _ssrf
from ._html import _squash
from ._ssrf import BLOCK_STATUSES, USER_AGENT

logger = logging.getLogger("ggbot.tools.web")

BROWSER_HINT = "pip install playwright 后再跑一次 python -m playwright install chromium"
BROWSER_MAX_PAGES = 3   # 一次调用里最多渲染几页：Chromium 是几百 MB 的活，别为兜底把机器压死


def _launch_args() -> list[str]:
    """Chromium 的启动参数。

    `--no-sandbox` 只在 root 下加：以 root 跑时 Chromium 的自带沙箱起不来，服务是 systemd
    默认用户（root），不加就直接打不开页面；普通用户跑的时候不该关沙箱——它在跑的是
    别人写的网页，关掉等于把渲染进程的最后一层隔离也去掉。
    """
    args = ["--disable-dev-shm-usage"]
    if getattr(os, "geteuid", lambda: -1)() == 0:
        logger.warning("以 root 运行，Chromium 只能关沙箱启动（只加载已过公网校验的页面）")
        args.append("--no-sandbox")
    return args


async def _guard_route(route) -> None:
    """浏览器会自己跳去任何地方，所以每一跳都重新做一遍公网校验；图片字体直接掐。

    校验里带 DNS 解析，放到线程池去查，别把机器人主循环按在一跳的解析上；查不动就当内网掐掉。
    """
    if route.request.resource_type in ("image", "media", "font"):
        await route.abort()          # 只要文字，顺带省掉大半请求和它们的 DNS 解析
        return
    try:
        await asyncio.to_thread(_ssrf._assert_public_url, route.request.url)
    except Exception:  # noqa: BLE001  宁可错杀：解析不了/查不动的内网地址比少一页正文危险
        await route.abort()
        return
    await route.continue_()


async def _render_pages(urls: list[str], cfg: dict, chars: int) -> list[dict]:
    """起一个 headless Chromium 把这批链接渲染成正文，一次调用共用一个浏览器。

    没装 playwright 就整批失败（调用方退回原始拦截错误并附装法）；装了就只坏打不开的那一页。
    """
    try:
        from playwright.async_api import TimeoutError as PWTimeout
        from playwright.async_api import async_playwright
    except ImportError as e:
        raise RuntimeError(f"没装 playwright（装法：{BROWSER_HINT}）") from e

    timeout = min(60.0, max(5.0, float(cfg.get("browser_timeout_sec", 25) or 25)))
    pages: list[dict | None] = [None] * len(urls)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, args=_launch_args())
        try:
            ctx = await browser.new_context(user_agent=USER_AGENT, locale="zh-CN")
            await ctx.route("**/*", _guard_route)

            async def one(i: int, url: str) -> None:
                page = await ctx.new_page()
                try:
                    resp = await page.goto(url, wait_until="domcontentloaded",
                                           timeout=timeout * 1000)
                    if resp is not None and resp.status in BLOCK_STATUSES:
                        # 浏览器进去看到的还是那张拦截页；把状态码留着，别把 WAF 的公告当正文交出去
                        pages[i] = {"ok": False, "url": url, "blocked_status": resp.status,
                                    "error": f"网页返回 HTTP {resp.status}（浏览器渲染后仍是拦截页）"}
                        return
                    try:
                        # SPA 常有长连接，networkidle 等不到就用当前已经渲出来的部分
                        await page.wait_for_load_state("networkidle", timeout=8000)
                    except PWTimeout:
                        pass
                    text = await page.evaluate(
                        "() => document.body ? document.body.innerText : ''")
                    text = _squash(text or "")
                    cut = len(text) > chars
                    title = _squash(await page.title() or "")
                    pages[i] = {
                        "ok": True,
                        "url": page.url or url,
                        "title": title,
                        "content": (text[:chars] if cut else text) or "（页面没有可读正文）",
                        "truncated": cut,
                    }
                except Exception as e:  # noqa: BLE001
                    pages[i] = {"ok": False, "url": url, "error": f"浏览器也没打开: {e}"}
                finally:
                    await page.close()

            await asyncio.gather(*(one(i, u) for i, u in enumerate(urls)))
        finally:
            await browser.close()
    return pages