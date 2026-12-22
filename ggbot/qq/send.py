"""QQ 出站发送：文本（被动回复/markdown @ 降级）与富媒体上传。"""

from __future__ import annotations

import asyncio
import base64
import logging
from pathlib import Path

from botpy.http import Route

from ggbot.core.outbox import resolve_media_source
from ggbot.core.runtime_stats import runtime
from ggbot.util.session import session_label

from .message import AT_TAG_RE

logger = logging.getLogger("ggbot.bot")


def _encode_file(path: Path) -> str:
    """同步读取并 base64 编码；由 to_thread 调用，避免大附件阻塞事件循环。"""
    return base64.b64encode(path.read_bytes()).decode()


class SendMixin:
    async def send_text(self, target: str, content: str, scene: str, msg_id: str | None = None,
                        msg_seq: int = 1, event_id: str | None = None,
                        message_reference: dict | None = None, display: str | None = None):
        """发送文本。携带 msg_id 为被动回复（msg_seq 递增支持同一消息多次回复，event_id 为前置事件 ID）。

        群聊里的 @成员 标记（<qqbot-at-user id="member_openid" />）官方只在 markdown 消息生效，
        塞进普通文本消息会被原样显示成标签文字，所以含 at 标记时改发 msg_type=2；
        markdown 被平台拒绝（审核/权限）就退回普通文本，用 display 的 @昵称 纯文字，
        保证消息一定发得出去、也只是少个高亮。
        """
        has_at = "qqbot-at-user" in content
        if scene == "group" and has_at:
            try:
                resp = await self.api.post_group_message(
                    group_openid=target, msg_type=2,
                    markdown={"content": content},
                    msg_id=msg_id, msg_seq=msg_seq, event_id=event_id,
                    message_reference=message_reference,
                )
                runtime.outbound()
                return resp
            except Exception as e:  # noqa: BLE001
                logger.warning("群 markdown @ 消息被拒，退回普通文本: %s", e,
                               extra={"session": session_label(f"group:{target}")})
                content = display or AT_TAG_RE.sub("", content).strip()
        try:
            if scene == "group":
                resp = await self.api.post_group_message(
                    group_openid=target, msg_type=0, content=content,
                    msg_id=msg_id, msg_seq=msg_seq, event_id=event_id,
                    message_reference=message_reference,
                )
            else:
                resp = await self.api.post_c2c_message(
                    openid=target, msg_type=0, content=content,
                    msg_id=msg_id, msg_seq=msg_seq, event_id=event_id,
                    message_reference=message_reference,
                )
        except Exception:
            runtime.send_failed()
            raise
        runtime.outbound()
        return resp

    async def upload_and_send_media(
        self, target: str, scene: str, file_type: int, source: str,
        msg_id: str | None = None, msg_seq: int = 1,
    ) -> tuple[bool, str]:
        """富媒体上传并发送。file_type: 1 图片 / 2 视频 / 3 语音(silk) / 4 文件。

        「这条 source 到底是什么、允不允许发、走直传还是签名链接」的判定在 ggbot.core.outbox，
        这里只管按它给的结论去调 QQ 的上传与发送接口。
        返回 (ok, detail)，detail 只含安全的展示名，不含签名 URL。
        """
        local, url, display, error = resolve_media_source(self.cfg, source)
        if error:
            return False, error
        try:
            media = await self._upload_media(target, scene, file_type, url=url,
                                             local=local, name=display)
            if not media.get("file_info"):
                return False, f"上传未返回 file_info: {media}"
            if scene == "group":
                await self.api.post_group_message(
                    group_openid=target, msg_type=7, media=media, msg_id=msg_id, msg_seq=msg_seq
                )
            else:
                await self.api.post_c2c_message(
                    openid=target, msg_type=7, media=media, msg_id=msg_id, msg_seq=msg_seq
                )
            logger.debug("富媒体发送成功 file_type=%d %s", file_type, display,
                         extra={"session": session_label(f"{scene}:{target}")})
            runtime.outbound()
            return True, display
        except Exception as e:  # noqa: BLE001
            runtime.send_failed()
            logger.exception("富媒体发送失败", extra={"session": session_label(f"{scene}:{target}")})
            return False, f"富媒体发送失败: {e}"

    async def _upload_media(self, target: str, scene: str, file_type: int, *,
                            url: str | None, local: Path | None, name: str) -> dict:
        """上传富媒体到 QQ，返回 media 对象（file_uuid/file_info/ttl）。"""
        payload: dict = {"file_type": file_type, "srv_send_msg": False}
        if local is not None:
            payload["file_data"] = await asyncio.to_thread(_encode_file, local)
            payload["file_name"] = name
        else:
            payload["url"] = url
        if scene == "group":
            payload["group_openid"] = target
            route = Route("POST", "/v2/groups/{group_openid}/files", group_openid=target)
        else:
            payload["openid"] = target
            route = Route("POST", "/v2/users/{openid}/files", openid=target)
        result = await self.api._http.request(route, json=payload)
        if not isinstance(result, dict):
            raise RuntimeError(f"上传接口返回异常: {result}")
        return {
            "file_uuid": result.get("file_uuid", ""),
            "file_info": result.get("file_info"),
            "ttl": result.get("ttl", 0),
        }