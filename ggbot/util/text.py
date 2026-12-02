"""消息文本规则：占位符词表、引用标记、@昵称。

入站清洗、出站拦截与正文发送共用同一份词表——多写一份就会漏，漏一个括号就等于把脏文本发给用户。
"""

from __future__ import annotations

import json
import re
from functools import lru_cache

# 模型偶尔把媒体写成方括号占位符进正文；这些不是媒体，发送前拦截。
# 词表要覆盖模型自己编出来的叫法（[语音克隆] / [表情包] …）：漏一个就等于把方括号发给用户，
# 而且这条脏文本会入库，被后续历史喂回模型，越用越像"这里的规矩就是这样"
_MEDIA_WORDS = (
    r"表情|表情包|语音|语音克隆|语音条|克隆语音|图片|视频|文件|邮件"
    r"|emoji|emoticon|sticker|voice|audio|image|photo|video|file|mail"
)
# 不接话也是一个动作（调 silence），但模型会把它写成正文里的标志（[SILENCE] / [沉默]）：
# 一起收进同一份词表，才不会发出去、也不会入库喂回历史
_SILENCE_WORDS = r"沉默|不说话|不接话|无话可说|silence|silent"
_PLACEHOLDER_WORDS = rf"{_MEDIA_WORDS}|{_SILENCE_WORDS}"


def _token(words: str) -> str:
    """占位标志的形状：中英方/圆括号 + 词 + 括号里那一小段标识 + 可选紧跟的（描述）。

    括号里的标识有三种来路，都得一起吞，否则模型照抄入站形状时剩下脏括号：
    8 位短 id（`[语音 6ce72460]`）、冒号后的表情名（入站 `[表情:偷笑]`）、空格后的文件名（`[图片 cat]`）。
    """
    return (
        rf"[\[【(（]\s*(?:{words})(?:\s*[:：]?\s*[^\s\[\]【】()（）]{{1,24}})?\s*[\]】)）]"
        r"(?:\s*[（(][^）)]{0,120}[）)])?"
    )


# 入站富媒体在上下文里就长成 `[图片]（描述）` / `[语音 6ce72460]` / `[表情:偷笑]` 这样，
# 模型照抄的是整套形状：括号里的标识与紧跟的（描述）一起吞掉，
# 否则余下一截孤立括号更像"这里允许写"
_MEDIA_TOKEN = _token(_PLACEHOLDER_WORDS)
PLACEHOLDER_RE = re.compile(
    rf"^(?:\s*{_MEDIA_TOKEN}\s*[。.!！?？~～…]*\s*)+$",
    re.IGNORECASE,
)
# 同一类占位符夹在正常文字里（“哈哈[表情]”）时直接剔除，避免用户看到方括号
PLACEHOLDER_INLINE_RE = re.compile(_MEDIA_TOKEN, re.IGNORECASE)
# 整条正文只是沉默标志（可夹标点）——意图是这一轮不接话，按 silence 同等处理
SILENCE_RE = re.compile(
    rf"^(?:\s*{_token(_SILENCE_WORDS)}\s*[。.!！?？~～…]*\s*)+$",
    re.IGNORECASE,
)


@lru_cache(maxsize=8)
def tool_placeholder_res(names: tuple[str, ...]) -> tuple[re.Pattern, re.Pattern]:
    """工具名被写成正文（`[memory_add] …` / `[send_emoji]`）时的拦截形状。

    名字从注册表真值传进来，不在这里手写第二份名单——新增工具自动被覆盖。
    返回（整条匹配, 夹带匹配）：整条都是工具名占位就拦下不发送，夹在正常文字里就剔除。
    形状与媒体占位符同一套（方/圆括号 + 名 + 可选标识 + 可选紧跟的描述），模型照抄哪种都吞得掉。
    """
    if not names:
        never = re.compile(r"(?!)")
        return never, never
    words = "|".join(re.escape(n) for n in sorted(set(names), key=len, reverse=True))
    token = _token(words)
    full = re.compile(rf"^(?:\s*{token}\s*[。.!！?？~～…]*\s*)+$", re.IGNORECASE)
    return full, re.compile(token, re.IGNORECASE)
# 正文开头的引用标记：[引用 关键词] / 【引用】；允许前面先写 @昵称（head 保留，不参与正文剥离）
# 昵称后面可跟 `#8位短 id`：同名的人不止一个时，这个短 id 才是能被准确还原的依据。
QUOTE_RE = re.compile(
    r"^\s*(?P<head>(?:@[\w\u4e00-\u9fff·._-]{1,32}(?:#[0-9A-Fa-f]{8})?\s*)*)"
    r"[\[【]\s*引用(?:\s*[:：]?\s*([^\]】\n]*?))?\s*[\]】]\s*"
)
# @昵称：允许中文、字母数字、下划线与常见连接符，避免把邮箱/代码里的 @ 当成人。
# 上下文里的昵称带 `#8位短 id`（`@小明#54019C24`），出站还原时按它精确定位，不被同名误导。
AT_NAME_RE = re.compile(
    r"(?<![\w@])@(?P<name>[\w\u4e00-\u9fff·._-]{1,32})(?:#(?P<tag>[0-9A-Fa-f]{8}))?"
)


def to_str(v) -> str:
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False)


# 上下文标签只该出现在输入里：历史每条带 [时:分] + [群聊xxxxxxxx]/[私聊xxxxxxxx] + [我]/[昵称#id]。
# 模型会照抄这个格式进回话（可能换成全角括号、标签后再跟个冒号），出站前把这类标签剥掉。
# 发送者短 id 要求 8 位十六进制且至少含一个字母：`[版本#20241129]` 这种纯数字正文不会被误剥
# （QQ openid 是十六进制串，纯数字前缀极少；用字母作判据换掉正文被吃掉的更大风险）。
_INNER = r"[ \t]*"
_TAG_WORD = (
    rf"(?:群聊|私聊|系统){_INNER}[0-9A-Za-z]{{1,12}}"
    r"|我"
    rf"|\d{{1,2}}:\d{{2}}"
    r"|--:--"
    rf"|[^\]#\n【】]{{1,32}}#{_INNER}(?=[0-9A-Fa-f]{{0,7}}[A-Fa-f])[0-9A-Fa-f]{{8}}"
)
_BRACKETED_TAG = rf"[\[【]{_INNER}(?:{_TAG_WORD}){_INNER}[\]】]"
# 句中的时间可能是正文（"我[00:14]才睡"），只剥行首的时间标签；群/人标签句中照剥
_TAG_WORD_NO_TIME = (
    rf"(?:群聊|私聊|系统){_INNER}[0-9A-Za-z]{{1,12}}"
    r"|我"
    rf"|[^\]#\n【】]{{1,32}}#{_INNER}(?=[0-9A-Fa-f]{{0,7}}[A-Fa-f])[0-9A-Fa-f]{{8}}"
)
_BRACKETED_TAG_NO_TIME = rf"[\[【]{_INNER}(?:{_TAG_WORD_NO_TIME}){_INNER}[\]】]"
# 行首：可叠多层（`[群聊x] [我] 正文`），标签后允许跟一个冒号
CONTEXT_TAG_RE = re.compile(rf"^\s*{_BRACKETED_TAG}{_INNER}[：:]?{_INNER}")
# 句中照抄：同样的标签夹在正文里也剔除，替换成一个空格避免两侧文字粘住
INLINE_CONTEXT_TAG_RE = re.compile(
    rf"{_INNER}{_BRACKETED_TAG_NO_TIME}{_INNER}[：:]?{_INNER}")


# v5.4 四段式 `时间|会话|用户|消息`：模型会照抄整行，行首前缀在出站前剥掉。
# 跨天第一条带 `MM-DD `，其余只有 `HH:MM`；只剥行首，正文里正常出现的竖线不动。
_PIPE_PREFIX_RE = re.compile(
    r"^\s*(?:\d{2}-\d{2}\s+)?\d{1,2}:\d{2}\s*\|[^|\n]*\|[^|\n]*\|\s*"
)

# 任务到点偶尔把「我已完成…的内容」当成结果发出来；只认这种交差话，不误删真实结果。
_TASK_DONE_RE = re.compile(
    r"^\s*(?:我)?(?:已经|已)?完成(?:了)?.{0,30}?(?:的内容|的任务|任务)[。！!]?\s*$"
)


def strip_task_done_lines(s: str) -> str:
    """任务回合按行剔除「我已完成…的内容」；其余正文原样保留。"""
    lines = [line for line in str(s or "").splitlines() if not _TASK_DONE_RE.match(line)]
    return "\n".join(lines).strip()


def strip_context_tags(s: str) -> str:
    """剥掉照抄进正文的上下文标签：行首可叠多层，句中出现也剔除，其余正文原样保留。"""
    while True:
        m = CONTEXT_TAG_RE.match(s)
        if not m:
            break
        s = s[m.end():]
    if INLINE_CONTEXT_TAG_RE.search(s):
        out = []
        for line in s.split("\n"):
            if INLINE_CONTEXT_TAG_RE.search(line):
                line = INLINE_CONTEXT_TAG_RE.sub(" ", line)
                line = re.sub(r"[ \t]{2,}", " ", line).strip()
            out.append(line)
        s = "\n".join(out)
    if _PIPE_PREFIX_RE.search(s):
        s = "\n".join(_PIPE_PREFIX_RE.sub("", line) for line in s.split("\n"))
    return s
