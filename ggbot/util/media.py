"""本地媒体的签名 URL：把 temp/ 与 tool/ 下的文件临时暴露到公网。

QQ 富媒体上传优先走 base64 file_data 直传，本地文件一般不需要公网地址；
只有超过 10MB 的本地文件才退回公网 URL（QQ 单请求体过大）。
这里生成带 HMAC 签名与有效期的路径，由 Web 面板的 /media/ 路由读取；
只允许媒体扩展名，绝不暴露 config.json、数据库或日志。
"""

from __future__ import annotations

import hashlib
import hmac
import time
from pathlib import Path
from urllib.parse import quote

MEDIA_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
    ".mp4", ".mov", ".m4v",
    ".wav", ".mp3", ".silk", ".flac", ".ogg", ".m4a", ".amr",
}
MAX_TTL = 7 * 24 * 3600
DEFAULT_TTL = 3600

MEDIA_KINDS = (
    (("voice", "audio", "silk"), "语音"),
    (("video",), "视频"),
    (("image", "emoji", "face", "gif", "png", "jpeg", "jpg", "webp"), "图片"),
)

# 表情素材允许的扩展名（tool/emoji/ 里同时放着代码，只放行图片）
EMOJI_IMAGE_EXTS = {".gif", ".jpg", ".jpeg", ".png", ".webp", ".bmp"}


def media_kind_label(content_type: str) -> str:
    """附件类型的中文标签（图片/语音/视频/文件）。"""
    c = (content_type or "").lower()
    for keys, label in MEDIA_KINDS:
        if any(k in c for k in keys):
            return label
    return "文件" if c else "富媒体"


MEDIA_ID_CHARS = 8
_HEX = set("0123456789abcdefABCDEF")


def media_id(filename: str | None) -> str:
    """附件短标识：QQ 的哈希文件名取 8 位（与 temp 落地文件同一套口径），
    真人文件名保留原词干（最多 24 字）。

    正文占位符、日志与 temp 落地文件名共用这一段，肉眼即可互相对上。
    """
    stem = Path(filename or "").stem.strip()
    if len(stem) >= 16 and all(ch in _HEX for ch in stem):
        return stem[:MEDIA_ID_CHARS]
    return stem[:24]


def attach_marker(content_type: str, filename: str | None) -> str:
    """入站附件在正文里的占位符：[图片 6ce72460]；无文件名时退化为 [图片]。"""
    label = media_kind_label(content_type)
    mid = media_id(filename)
    return f"[{label} {mid}]" if mid else f"[{label}]"


def human_size(n: int | None) -> str:
    """字节数转可读大小（日志用，避免一长串数字）。"""
    if not n:
        return "-"
    num = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return "-"


def _secret(cfg) -> str:
    return str((cfg.web_cfg or {}).get("token") or "") or str((cfg.qq or {}).get("secret") or "")


def _roots(cfg) -> tuple[Path, Path]:
    temp = Path(cfg.temp_dir).resolve()
    tools = Path(cfg.tool_dir).resolve()
    return temp, tools


def _encode(cfg, p: Path) -> str | None:
    temp, tools = _roots(cfg)
    if p.is_relative_to(temp):
        rel = p.relative_to(temp)
        if rel.parts and rel.parts[0] == "logs":
            return None
        return "t/" + rel.as_posix()
    if p.is_relative_to(tools):
        rel = p.relative_to(tools)
        if rel.parts[:1] != ("emoji",):
            return None  # 只放行表情素材目录，避免把别的工具配置/参考音频暴露到公网
        return "d/" + rel.as_posix()
    return None


def resolve_local(cfg, rel: str) -> Path | None:
    """把签名 URL 中的相对路径还原为受信任的本地文件。"""
    if not rel or ".." in Path(rel).parts or "\\" in rel:
        return None
    temp, tools = _roots(cfg)
    tag, _, rest = rel.partition("/")
    if not rest:
        return None
    root = temp if tag == "t" else tools if tag == "d" else None
    if root is None:
        return None
    if tag == "t" and Path(rest).parts and Path(rest).parts[0] == "logs":
        return None
    if tag == "d" and Path(rest).parts[:1] != ("emoji",):
        return None
    try:
        p = (root / rest).resolve()
    except OSError:
        return None
    if not p.is_relative_to(root) or not p.is_file():
        return None
    if p.suffix.lower() not in MEDIA_EXTS or p.name in {"config.json", ".env"}:
        return None
    return p


def sign_path(cfg, path: Path | str, ttl: int = DEFAULT_TTL) -> str | None:
    """返回 /media/<exp>/<sig>/<rel>；路径不在受信任目录/非媒体文件时返回 None。"""
    secret = _secret(cfg)
    if not secret:
        return None
    p = Path(path)
    if not p.is_absolute():
        from ggbot.core.config import BASE_DIR

        p = BASE_DIR / p
    try:
        p = p.resolve()
    except OSError:
        return None
    if not p.is_file() or p.suffix.lower() not in MEDIA_EXTS or p.name in {"config.json", ".env"}:
        return None
    rel = _encode(cfg, p)
    if rel is None:
        return None
    exp = int(time.time()) + max(60, min(int(ttl), MAX_TTL))
    sig = hmac.new(secret.encode("utf-8"), f"{exp}:{rel}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"/media/{exp}/{sig}/{quote(rel)}"


def verify_path(cfg, exp: int, sig: str, rel: str) -> Path | None:
    secret = _secret(cfg)
    if not secret or not rel:
        return None
    now = int(time.time())
    if exp < now or exp > now + MAX_TTL:
        return None
    want = hmac.new(secret.encode("utf-8"), f"{exp}:{rel}".encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, sig or ""):
        return None
    return resolve_local(cfg, rel)


def public_media_url(cfg, path: Path | str, ttl: int = DEFAULT_TTL) -> str | None:
    """把本地文件转成公网可下载的签名 URL（需配置 storage.public_base_url；仅大文件回退用）。"""
    base = str((cfg.storage_cfg or {}).get("public_base_url") or "").strip()
    if not base:
        return None
    signed = sign_path(cfg, path, ttl)
    if not signed:
        return None
    return base.rstrip("/") + signed


def attachments_view(cfg, attachments, ttl: int = 24 * 3600) -> list[dict]:
    """把库里的附件记录转成面板可渲染的安全视图（不暴露 local_path）。

    local_path 还在就签一个 /media/ 链接；文件已被 temp TTL 清掉时退回平台 URL；
    两者都没有就只留类型与文件名，前端渲染成不可点的占位。
    """
    out: list[dict] = []
    for a in attachments or []:
        if not isinstance(a, dict):
            continue
        ctype = str(a.get("content_type") or "")
        name = str(a.get("filename") or "")
        href = ""
        local = a.get("local_path")
        if local:
            href = sign_path(cfg, local, ttl) or ""
        if not href:
            url = str(a.get("url") or "")
            if url.startswith(("http://", "https://")):
                href = url
        try:
            size = int(a.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        out.append({
            "kind": media_kind_label(ctype or name),
            "content_type": ctype,
            "filename": name,
            "size": size,
            "url": href,
            "asr_text": str(a.get("asr_text") or ""),
        })
    return out
