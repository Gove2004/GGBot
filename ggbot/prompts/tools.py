"""工具回合里的固定提示文案。"""

from __future__ import annotations

PLACEHOLDER_HINT = (
    "正文里写媒体占位词是无效的：方括号也好、圆括号也好，写出来只是文字，不会变成图片/语音/表情。"
    "要发媒体就直接调用对应工具（send_emoji / send_voice / generate_image），"
    "只说一句人话即可。"
)
