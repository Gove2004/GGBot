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
    4 位短 id（`[语音 6ce7]`）、冒号后的表情名（入站 `[表情:偷笑]`）、空格后的文件名（`[图片 cat]`）。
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

# 模型会把“调用工具”写成正文里的说明文字（如 `[调用 silence 工具]`）：
# 空格和“调用/工具”前后缀让它躲过了上面的占位符形状，单独收一份完整形状。
_SILENCE_CALL_CORE = (
    rf"(?:调用|使用|执行|call|invoke)\s*(?:工具\s*)?[:：]?\s*"
    rf"(?:{_SILENCE_WORDS})\s*(?:工具|tool)?"
)
# 弱模型常在括号里再补一句理由（`[调用 silence 工具：没话接]`）：连理由一起吞，
# 否则只匹配到「工具」就收尾，剩下「：没话接]」半截脏括号照样发给用户。
_SILENCE_REASON = r"(?:\s*[:：][^\]】)）\n]{0,60})?"
_SILENCE_CALL_BRACKETED = rf"[\[【(（]\s*{_SILENCE_CALL_CORE}{_SILENCE_REASON}\s*[\]】)）]"
_SILENCE_CALL_BARE = _SILENCE_CALL_CORE
# 整条正文只是沉默标志或沉默调用字样（可夹标点、可带一句理由）——意图是这一轮不接话，按 silence 同等处理
SILENCE_RE = re.compile(
    rf"^(?:\s*(?:{_token(_SILENCE_WORDS)}|{_SILENCE_CALL_BRACKETED}"
    rf"|{_SILENCE_CALL_CORE}{_SILENCE_REASON})"
    rf"\s*[。.!！?？~～…]*\s*)+$",
    re.IGNORECASE,
)
# 夹在正常正文里的沉默调用文字同样剔除，绝不发给用户（括号形连理由一起剥；裸形只剥调用字样，不贪吃正文）
SILENCE_CALL_INLINE_RE = re.compile(
    rf"{_SILENCE_CALL_BRACKETED}|{_SILENCE_CALL_BARE}", re.IGNORECASE
)

# 模型偶尔用空格分隔中文短句（“行吧 那我认了 你说…”），读起来没有停顿。
# 只处理「中文字符 + 水平空白 + 中文字符」：不动英文/数字两侧的空格，也不动换行分段。
_CJK = r"\u3400-\u4dbf\u4e00-\u9fff"
_CJK_GAP_RE = re.compile(rf"(?<=[{_CJK}])[ \t\u3000]+(?=[{_CJK}])")
_CJK_PUNCT_GAP_RE = re.compile(
    rf"(?<=[{_CJK}])[ \t\u3000]+(?=[，。！？；：、])|(?<=[，。！？；：、])[ \t\u3000]+(?=[{_CJK}])"
)
_AT_SPAN_RE = re.compile(
    r"(?<![\w@])@[\w\u4e00-\u9fff·._-]{1,32}(?:#[0-9A-Fa-f]{4,8})?"
)
# 引用标记 [引用 关键词] 里的空格是标签语法的一部分，不能被「中文空格→逗号」改掉：
# 否则 [引用 耳听是谁] 会变成 [引用，耳听是谁]，关键词带上领逗号回查不到、引用失效。
_QUOTE_SPAN_RE = re.compile(r"[\[【]\s*引用[^\]】\n]*[\]】]")
_PROTECTED_SPAN_RE = re.compile(f"{_AT_SPAN_RE.pattern}|{_QUOTE_SPAN_RE.pattern}")


def _space_to_comma(s: str) -> str:
    return _CJK_GAP_RE.sub("，", s)


def _norm_gap(s: str) -> str:
    return _CJK_PUNCT_GAP_RE.sub("", _space_to_comma(s))


def normalize_reply_spacing(s: str) -> str:
    """把模型用空格硬隔开的中文短句改成中文标点；@昵称、引用标记、英文和换行保持原样。"""
    if not s:
        return s
    # @昵称 与 [引用 …] 是受保护片段：内部空格是称呼分界/标签语法，两步规整只作用于片段之间的正文，
    # 避免把「@小明 你好」改成怪标点、把「[引用 耳听是谁]」改成回查不到的逗号标签。
    out = []
    last = 0
    for m in _PROTECTED_SPAN_RE.finditer(s):
        out.append(_norm_gap(s[last:m.start()]))
        out.append(m.group(0))
        last = m.end()
    out.append(_norm_gap(s[last:]))
    return "".join(out)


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
# 昵称后面可跟 `#4位短 id`：同名的人不止一个时，这个短 id 才是能被准确还原的依据。
# 分隔符兼容空格/冒号/逗号：弱模型受「不用空格隔句」影响会写成 [引用，关键词]，照样接住。
QUOTE_RE = re.compile(
    r"^\s*(?P<head>(?:@[\w\u4e00-\u9fff·._-]{1,32}(?:#[0-9A-Fa-f]{4,8})?\s*)*)"
    r"[\[【]\s*引用(?:\s*[:：，,]?\s*([^\]】\n]*?))?\s*[\]】]\s*"
)
# @昵称：允许中文、字母数字、下划线与常见连接符，避免把邮箱/代码里的 @ 当成人。
# 上下文里的昵称带 `#4位短 id`（`@小明#5401`），出站还原时按它精确定位，不被同名误导。
AT_NAME_RE = re.compile(
    r"(?<![\w@])@(?P<name>[\w\u4e00-\u9fff·._-]{1,32})(?:#(?P<tag>[0-9A-Fa-f]{4,8}))?"
)


def to_str(v) -> str:
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False)


# 上下文标签只该出现在输入里：历史每条带 [群聊#xxxx]/[私聊#xxxx] + [我]/[昵称#id]。
# 模型会照抄这个格式进回话（可能换成全角括号、标签后再跟个冒号），出站前把这类标签剥掉。
# 旧的 [时:分] 时间标签仍保留在剥除规则里，防模型照抄旧格式。
# 发送者短 id 要求至少含一个字母：`[版本#2024]` 这种纯数字正文不会被误剥
# （QQ openid 是十六进制串，纯数字短 id 极少；用字母作判据换掉正文被吃掉的更大风险）。
_INNER = r"[ \t]*"
# 4 位短 id 可能正好全是数字（十六进制前缀的概率约 15%），所以额外放行「恰好 4 位纯数字」；
# 8 位纯数字仍不认，保住 `[版本#20241129]` 这类正文。
_TAG_BODY = rf"(?:(?=[0-9A-Fa-f]{{0,7}}[A-Fa-f])[0-9A-Fa-f]{{4,8}}|[0-9]{{4}})(?![0-9A-Fa-f])"
_HEX_TAG = rf"[^\]#\n【】|]{{1,32}}#{_INNER}{_TAG_BODY}"
_TAG_WORD = (
    # 会话标签：群聊#1A2B / 私聊#3C4D / 系统#0000
    rf"(?:群聊|私聊|系统)#{_INNER}[0-9A-Fa-f]{{4,8}}"
    r"|我"
    rf"|\d{{1,2}}:\d{{2}}"
    r"|--:--"
    rf"|{_HEX_TAG}"
)
_BRACKETED_TAG = rf"[\[【]{_INNER}(?:{_TAG_WORD}){_INNER}[\]】]"
# 句中的时间可能是正文（"我[00:14]才睡"），只剥行首的时间标签；群/人标签句中照剥
_TAG_WORD_NO_TIME = (
    rf"(?:群聊|私聊|系统)#{_INNER}[0-9A-Fa-f]{{4,8}}"
    r"|我"
    rf"|{_HEX_TAG}"
)
_BRACKETED_TAG_NO_TIME = rf"[\[【]{_INNER}(?:{_TAG_WORD_NO_TIME}){_INNER}[\]】]"
# 行首：可叠多层（`[群聊x] [我] 正文`），标签后允许跟一个冒号
CONTEXT_TAG_RE = re.compile(rf"^\s*{_BRACKETED_TAG}{_INNER}[：:]?{_INNER}")
# 句中照抄：同样的标签夹在正文里也剔除，替换成一个空格避免两侧文字粘住
INLINE_CONTEXT_TAG_RE = re.compile(
    rf"{_INNER}{_BRACKETED_TAG_NO_TIME}{_INNER}[：:]?{_INNER}")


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
    return s
