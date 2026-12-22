"""QQ 富媒体附件落地与临时文件清理（只做下载与分类，不解析业务语义）。"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

from ggbot.util.logging_setup import clip  # noqa: F401  (re-export for legacy imports)
from ggbot.util.media import attach_marker, human_size, media_id, media_kind_label
from ggbot.util.session import session_label

MAX_ATTACHMENT_BYTES = 64 * 1024 * 1024
"""单个附件下载硬上限：异常大文件或恶意 URL 不能把内存/磁盘拖垮。"""

logger = logging.getLogger("ggbot.bot")


class MediaMixin:
    async def _download_attachments(self, attachments, key: str | None = None,
                                    raw: list | None = None) -> list[dict]:
        """富媒体落地：按类型下载到 temp/<子目录>（emoji/voice/video/other），不平铺。

        - storage.download_video=false 时，视频附件不下载不处理，仅保留 url/元信息供上下文引用
        - temp 文件由 cleanup_temp() 按 storage.temp_ttl_hours 定期清理
        - raw 是事件的原始附件 dict 列表：botpy 的附件模型会丢掉 asr_refer_text，
          平台的语音转写只能从这里取（按 url 对齐）
        """
        sid = session_label(key)
        download_video = bool((self.cfg.storage_cfg or {}).get("download_video", False))
        asr_by_url = {(r.get("url") or ""): str(r.get("asr_refer_text") or "").strip()
                      for r in (raw or []) if isinstance(r, dict)}
        out = []
        for a in attachments:
            ctype = a.content_type or ""
            rec = {
                "content_type": ctype,
                "filename": a.filename,
                "url": a.url,
                "size": a.size,
                "local_path": None,
                "asr_text": asr_by_url.get(a.url or "", ""),
            }
            is_video = "video" in ctype.lower()
            if a.url and not (is_video and not download_video):
                try:
                    sub = self._media_kind(ctype)
                    # 落地名 = 毫秒 + 附件短标识：与正文占位符 [图片 xxxx] 同一段，肉眼可对齐
                    stem = media_id(a.filename) or Path(a.filename or "file").stem or "file"
                    fname = f"{int(time.time() * 1000)}_{stem}{Path(a.filename or 'file').suffix}"
                    p = self.cfg.media_dir(sub) / fname
                    # 流式落盘：不再先 r.read() 整包进内存，写盘也不阻塞事件循环
                    total = await self._download_to(a.url, p, MAX_ATTACHMENT_BYTES)
                    rec["local_path"] = str(p)
                    note = ""
                    if sub == "voice" and not rec["asr_text"]:
                        note = "（平台未给转写，正文只保留标记）"
                    logger.info("富媒体落地 %s/%s %s%s", sub, p.name, human_size(total), note,
                                extra={"session": sid})
                except Exception as e:  # noqa: BLE001
                    logger.warning("富媒体下载失败 %s: %s", a.filename, e, extra={"session": sid})
            elif is_video and not download_video:
                logger.debug("视频不下载（storage.download_video=false），保留 URL: %s",
                             media_id(a.filename) or a.filename, extra={"session": sid})
            out.append(rec)
        return out

    @staticmethod
    def _media_kind(ctype: str) -> str:
        """按 content_type 归类：表情包/图片→emoji，语音→voice，视频→video，其余→other。"""
        c = (ctype or "").lower()
        if any(k in c for k in ("voice", "audio", "silk")):
            return "voice"
        if any(k in c for k in ("video",)):
            return "video"
        if any(k in c for k in ("image", "emoji", "face", "gif", "png", "jpeg", "jpg", "webp")):
            return "emoji"
        return "other"

    def cleanup_temp(self) -> int:
        """清理 temp/ 下超过 storage.temp_ttl_hours 小时的文件（递归，保留 logs/），返回移除数。"""
        ttl_hours = float((self.cfg.storage_cfg or {}).get("temp_ttl_hours", 24))
        cutoff = time.time() - ttl_hours * 3600
        removed = 0
        if not self.temp_dir.exists():
            return 0
        for p in self.temp_dir.rglob("*"):
            if not p.is_file():
                continue
            if "logs" in p.parts:
                continue  # 日志不属于媒体 TTL 清理
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except OSError:
                continue
        if removed:
            logger.info("Temp清理: 移除 %d 个过期文件（>%.0fh）", removed, ttl_hours)
        return removed

    def _get_media_session(self) -> aiohttp.ClientSession:
        """附件下载复用同一 ClientSession，避免每个附件都新建连接池/SSL 上下文。"""
        session = getattr(self, "_media_session", None)
        if session is None or session.closed:
            session = aiohttp.ClientSession()
            self._media_session = session
        return session

    async def _download_to(self, url: str, path: Path, max_bytes: int) -> int:
        """流式下载到 path，超过 max_bytes 直接中止并清理半截文件。只接受 http(s) 链接。"""
        parsed = urlparse(str(url or ""))
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("附件下载仅支持 http(s) 链接")
        total = 0
        s = self._get_media_session()
        async with s.get(url, timeout=aiohttp.ClientTimeout(total=60)) as r:
            r.raise_for_status()
            try:
                declared = int(r.headers.get("Content-Length") or 0)
            except ValueError:
                declared = 0
            if declared and declared > max_bytes:
                raise RuntimeError(
                    f"附件超过 {max_bytes // 1048576}MB 上限（{declared} bytes）")
            f = await asyncio.to_thread(path.open, "wb")
            try:
                async for chunk in r.content.iter_chunked(64 * 1024):
                    total += len(chunk)
                    if total > max_bytes:
                        raise RuntimeError(f"附件超过 {max_bytes // 1048576}MB 上限")
                    await asyncio.to_thread(f.write, chunk)
            except Exception:
                await asyncio.to_thread(f.close)
                await asyncio.to_thread(path.unlink, missing_ok=True)
                raise
            await asyncio.to_thread(f.close)
        return total