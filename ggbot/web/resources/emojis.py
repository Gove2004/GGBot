"""表情包资源：导入、改描述、删除与缩略图。"""

from __future__ import annotations

from fastapi import HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ggbot.web.guards import panel_of, protected_router

router = protected_router()


class EmojiDescIn(BaseModel):
    desc: str = ""


@router.post("/api/emojis/import")
async def emoji_import(request: Request, name: str = Query(default=""), desc: str = Query(default="")):
    lib = panel_of(request).emoji_lib_or_503()
    data = await request.body()
    out = await lib.import_image(name, data, desc)
    if not out.get("ok"):
        raise HTTPException(400, out.get("error") or "导入失败")
    return out


@router.put("/emoji/{rel:path}")
async def emoji_desc(rel: str, body: EmojiDescIn, request: Request):
    lib = panel_of(request).emoji_lib_or_503()
    out = await lib.set_desc(rel, body.desc or "")
    if out is None:
        raise HTTPException(404, "素材不在库里")
    if not out.get("ok"):
        raise HTTPException(400, out.get("error") or "描述没存下")
    return out


@router.delete("/emoji/{rel:path}")
async def emoji_delete(rel: str, request: Request):
    lib = panel_of(request).emoji_lib_or_503()
    if not await lib.remove(rel):
        raise HTTPException(404, "素材不在库里")
    return {"ok": True, "removed": rel}


# 缩略图不放 /api 下：一屏几十张图会被 API 的 IP 限流（240 次/10s）误伤
@router.get("/emoji/{rel:path}", response_class=FileResponse)
async def emoji_image(rel: str, request: Request):
    lib = panel_of(request).emoji_lib()
    path = lib.image_path(rel) if lib is not None else None
    if path is None:
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(
        path,
        headers={"Cache-Control": "private, max-age=3600", "Content-Disposition": "inline"},
    )