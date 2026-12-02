"""上下文组装：一次请求 = 全量工具列表 + 静态人设 + 全局合并历史（带时间/群/用户标签）+ 新消息。

前两段所有会话逐字节相同，是厂商上下文缓存的前缀；历史是一条跨会话追加式时间线（同样保前缀），
新消息每轮都换，排在最后。最后一段有两种：群友发来的新消息，或定时任务到点的指令。
长期记忆不在这里自动注入——模型要回忆时自己调 `memory_search`，上下文里只留对话本身。
这里只负责"拼出发给模型的 messages"，不决定发不发消息、也不动数据库里的状态。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass
from datetime import datetime

from ggbot.core.storage_meta import READ_READ, REPLY_NONE
from ggbot.util.media import media_kind_label
from ggbot.util.session import SYSTEM_SESSION_ID, oid8, session_label

from ggbot.core.presence import day_script
from ggbot.core.presence.defaults import SCHEDULE_BLOCK, SYSTEM_TEMPLATE

logger = logging.getLogger("ggbot.presence")

# 当前会话被别群消息挤到时间线中间时，尾部重复最近多少条做衔接
TAIL_REPEAT_LIMIT = 12


def sender_label(m: dict) -> str:
    """发送者展示名 + 稳定的 8 位 id 尾巴：`小明#54019C24`。

    昵称是别人随时能改、也能撞车的字符串，只靠它会把两个人认成一个人、把同一个人认成两个人；
    openid 的前 8 位不变，所以同一个人前后几轮始终是同一个标签。没有昵称时只留 id，不写成 `id#id`。
    """
    name = (m.get("sender_name") or "").strip()
    tag = oid8(m.get("sender"))
    if not name:
        return tag or "unknown"
    return f"{name}#{tag}" if tag else name


def fmt_time(ts) -> str:
    """消息时间 → 上下文里的 `[时:分]`。

    `messages.ts` 一律是 `YYYY-MM-DD HH:MM:SS`；历史行与实时入站都带着它。
    没有可用时间时写 `--:--`：不拿当前时刻冒充旧消息的时间，宁可显式未知。
    """
    s = str(ts or "").strip().replace("T", " ")
    if len(s) >= 16 and s[4] == "-" and s[7] == "-" and s[10] == " ":
        return s[11:16]
    return "--:--"


def session_tag(sid: str | None) -> str:
    """四段式历史的会话字段：群聊#abcd / 私聊#abcd。"""
    label = session_label(sid)
    if label.startswith("群聊"):
        return "群聊#" + label[2:]
    if label.startswith("私聊"):
        return "私聊#" + label[2:]
    return label


def _date_of(ts) -> str:
    s = str(ts or "").strip().replace("T", " ")
    return s[:10] if len(s) >= 10 and s[4] == "-" and s[7] == "-" else ""


def _pipe_stamp(ts, prev_date: str) -> tuple[str, str]:
    """跨天第一条带 MM-DD，其余只带 HH:MM。返回（时间字段, 本条日期）。"""
    day = _date_of(ts)
    stamp = fmt_time(ts)
    if day and day != prev_date:
        stamp = day[5:] + " " + stamp
    return stamp, day or prev_date


def _one_line(text: str) -> str:
    return " ".join(str(text or "").replace("|", "｜").split())


def fmt_pipe_message(m: dict, prev_date: str = "") -> tuple[str, str]:
    """一条历史/实时消息 → `时间|会话|用户|消息`，返回（行, 本条日期）。"""
    stamp, day = _pipe_stamp(m.get("ts"), prev_date)
    who = "我" if m.get("role") == "assistant" else sender_label(m)
    parts = [_one_line(m.get("content"))]
    if m.get("is_at"):
        parts.append("@你")
    for a in m.get("attachments", []) or []:
        ct = (a.get("content_type") or "").lower()
        local = a.get("local_path") or ""
        label = media_kind_label(ct)
        parts.append(f"[{label}{' local=' + local if local else ''}]")
    body = " ".join(x for x in parts if x).strip() or "（无文本）"
    return f"{stamp}|{session_tag(m.get('session_id'))}|{who}|{body}", day


def fmt_user_messages(msgs: list[dict], *, pipe: bool = False,
                      prev_date: str = "") -> str:
    """本轮新消息：旧格式（兼容）或四段式（v5.4）。"""
    if pipe:
        lines = []
        for m in msgs:
            line, prev_date = fmt_pipe_message(m, prev_date)
            lines.append(line)
        return "\n".join(lines)
    lines = []
    for m in msgs:
        parts = [f"[{fmt_time(m.get('ts'))}]",
                 f"[{session_label(m.get('session_id'))}]", f"[{sender_label(m)}]"]
        if m.get("is_at"):
            parts.append("(艾特了你)")
        content = m.get("content") or ""
        attachments = m.get("attachments", []) or []
        if content:
            parts.append(content)
        elif not attachments:
            parts.append("（无文本）")
        for a in attachments:
            ct = (a.get("content_type") or "").lower()
            url = a.get("url") or ""
            local = a.get("local_path") or ""
            ref = f" url={url}" if url else ""
            if local:
                ref += f" local={local}"
            if not ref:
                continue
            parts.append(f"[{media_kind_label(ct)}{ref}]")
        lines.append(" ".join(parts))
    return "\n".join(lines)


def fmt_schedule(row: dict) -> str:
    """日程到点的本轮输入：编号、触发时刻与要记录/执行的正文。

    触发时刻直接给出来，模型存带日期的键（kv_set）时不必再为「今天几号」多跑一次 time。
    没有「通知对象」这一栏：到点就是在这个会话里说话，要点名谁写在 action 里。
    """
    due = datetime.fromtimestamp(int(row["due_ts"])) if row.get("due_ts") else datetime.now()
    content = str(row.get("content") or row.get("instruction") or "").strip()
    action = str(row.get("action") or "").strip()
    lines = [f"日程 #{row.get('id')} · {due:%Y-%m-%d %H:%M}", f"日程：{content}"]
    if action and action != content:
        lines.append(f"要做的事：{action}")
    return "\n".join(lines)


# 旧名保留一个版本，阶段 5 删
def fmt_task(task: dict) -> str:
    return fmt_schedule(task)


def fmt_archive(msgs: list[dict]) -> str:
    """归档提炼用的纯文本记录：带时间、会话与稳定 id，助手消息标为「我」。

    以前只给裸昵称，跨群同名的人会被提炼成同一份档案；现在把 `[时:分] [群聊/私聊] [昵称#id]`
    一起交给模型，subject 能按 id 锚定，事件也知道发生在哪个会话。
    """
    lines = []
    for m in msgs:
        content = (m.get("content") or "").strip()
        if not content:
            continue
        stamp = fmt_time(m.get("ts"))
        where = session_label(m.get("session_id"))
        if m.get("role") == "assistant":
            lines.append(f"[{stamp}] [{where}] [我] {content}")
        else:
            lines.append(f"[{stamp}] [{where}] [{sender_label(m)}] {content}")
    return "\n".join(lines)


@dataclass
class Assembled:
    """拼好的一次请求。"""

    messages: list[dict]
    base_len: int  # 属于「静态前缀 + 历史」的条数，其余算本轮新增（LLM 侧按它算缓存增量）
    window: list[dict]
    overflow_before_id: int | None = None  # 窗口满：这一段最旧的历史该交给归档了


class ContextBuilder:
    def __init__(self, cfg, storage, llm):
        self.cfg = cfg
        self.storage = storage
        self.llm = llm
        # 日程块只在第一次注入时落一条系统会话记录，之后的请求直接跳过。
        self._life_seen: set[str] = set()
        self._life_lock = threading.Lock()

    # ---------- 配置现读 ----------

    @property
    def system_prompt(self) -> str:
        """人设整段：现读 `llm.system_prompt`，留空或全空白就用代码里的内置默认。"""
        return (self.cfg.llm.get("system_prompt") or "").strip() or SYSTEM_TEMPLATE

    @property
    def history_limit(self) -> int:
        return int(self.cfg.context.get("max_history_messages", 1024))

    @property
    def budget_tokens(self) -> int:
        """上下文 tokens 预算，只做校验口径记日志；窗口按条数截断，不再按它压缩历史。"""
        return int(self.cfg.context.get("token_budget", 128000))

    @property
    def pipe_format(self) -> bool:
        """v5.4 四段式历史：`时间|会话|用户|消息`；旧配置缺省走原格式。"""
        return str(self.cfg.context.get("message_format") or "legacy").lower() == "pipe"

    @property
    def life_enabled(self) -> bool:
        return bool((getattr(self.cfg, "life", {}) or {}).get("enabled"))

    def life_snapshot(self) -> tuple[dict | None, str]:
        """当前时间块与它的四段式注入消息；日记未生成/未启用时为空。"""
        if not self.life_enabled or not hasattr(self.storage, "get_life_day"):
            return None, ""
        try:
            block = day_script.current(self.storage)
            return block, day_script.entry_text(block) if block else ""
        except Exception:  # noqa: BLE001 - 日记坏了不能拖垮聊天
            logger.warning("读取当前日记块失败", exc_info=True)
            return None, ""

    def _record_life(self, block: dict, line: str) -> None:
        """把注入的日程记进系统会话；同一块（天 + 开始时间）只记一次。

        plan 日程有行 id 时用 `sched:<id>:<due_ts>` 作幂等键，和调度器到点写的记录是同一个键，
        聊天先注入过、后来巡检再触发也不会写第二条。
        """
        key = f"life:{block.get('day')}:{block.get('start')}"
        if block.get("schedule_id"):
            key = f"sched:{int(block['schedule_id'])}:{int(block.get('due_ts') or 0)}"
        with self._life_lock:
            if key in self._life_seen:
                return
            if not self.storage.message_exists(key):
                sid = self.storage.get_or_create_session(SYSTEM_SESSION_ID, "system")
                self.storage.add_message(
                    sid, "user", "", line.split("|", 3)[-1], msg_id=key,
                    sender_name="日程状态", ts=f"{block.get('day')} {block.get('start')}:00",
                    read_state=READ_READ, reply_state=REPLY_NONE)
            self._life_seen.add(key)

    # ---------- 各段 ----------

    def history_window(self, sid: str, turn_count: int, overflow: int) -> tuple[list[dict], int | None]:
        """v3.7 全局合并时间线：全局游标之后的最近 history_limit 条（跨会话、带标签由调用方加）。

        锚在全局游标上追加式增长，游标只在归档消化时前移，所以缓存前缀稳定；
        满窗时给出要消化的全局位置。本轮 pending 不进历史——它就在今次的新消息里。
        sid 保留只为兼容调用签名，窗口不再按会话切。
        """
        fetch_n = self.history_limit + max(10, turn_count)
        cursor = self.storage.get_global_cursor()
        history = self.storage.get_recent_messages_global(fetch_n, cursor)
        window = history[-self.history_limit:] if self.history_limit > 0 else []
        keep_from = len(window) - overflow
        before_id = window[keep_from]["id"] if (len(window) >= self.history_limit and keep_from > 0) else None
        return window, before_id

    # ---------- 组装 ----------

    async def assemble(self, sid: str, msgs: list[dict], *, overflow: int,
                       task: dict | None = None) -> Assembled:
        """请求顺序就是缓存顺序：人设在前、历史次之，本轮消息放最后。

        每轮只换尾巴，前缀才命中得了；窗口装满时把要消化的最旧一段一并报给调用方
        （这里不碰归档，只负责"该消化了"这个判断）。
        task 给了就是定时任务到点：本轮没有群友消息，尾巴换成那条任务的指令。
        长期记忆不注入：需要回忆时由模型自己调 `memory_search`。
        """
        # SQLite 读放线程里：历史窗口每次都要查消息表和全局游标，别卡住事件循环的收发。
        # v3.7：一条跨会话合并、锚在全局游标上的时间线（每条带群/用户标签）。
        window, before_id = await asyncio.to_thread(
            self.history_window, sid, len(msgs), overflow)
        # 短期分层：保留时间顺序（缓存前缀才稳定），只去掉别的会话的助手消息——
        # 它们在上下文里同样标着 [我]，最容易被误当成本会话说过的话。
        # 当前会话若已经被后面的别群消息挤到中间，就在尾部重复最近一小段做衔接，
        # 既不重排时间线，也不用把整条线按会话重切。
        display = [h for h in window
                   if h.get("session_id") != SYSTEM_SESSION_ID
                   and (h.get("session_id") == sid or h.get("role") == "user")]
        messages = [{"role": "system", "content": self.system_prompt}]
        prev_date = ""

        def add_line(h: dict) -> None:
            nonlocal prev_date
            if self.pipe_format:
                if h.get("role") == "assistant":
                    # 自己的历史回复只放正文：带 `时间|会话|我|` 会让模型把输入格式当输出格式
                    messages.append({"role": "assistant", "content": _one_line(h.get("content"))})
                    return
                line, prev_date = fmt_pipe_message(h, prev_date)
                messages.append({"role": h["role"], "content": line})
                return
            where = session_label(h.get("session_id"))
            stamp = fmt_time(h.get("ts"))
            if h["role"] == "user":
                messages.append({"role": "user",
                                 "content": f"[{stamp}] [{where}] [{sender_label(h)}] {h['content']}"})
            else:
                messages.append({"role": "assistant",
                                 "content": f"[{stamp}] [{where}] [我] {h['content']}"})

        # v5.5：每次组装上下文时，在 start 注入一条独立消息（不写入历史表、不占历史窗口），
        # 格式 `时间|系统0000|日程状态|事件`；同时把它记进系统会话，面板里可以回看。
        block, life = self.life_snapshot()
        if life:
            try:
                await asyncio.to_thread(self._record_life, block, life)
            except Exception:  # noqa: BLE001 - 记录失败不能拖垮本轮回复
                logger.warning("系统会话记录日程失败", exc_info=True)
            messages.append({"role": "system", "content": life})
        for h in display:
            add_line(h)
        if display and display[-1].get("session_id") != sid:
            recent = [h for h in display if h.get("session_id") == sid][-TAIL_REPEAT_LIMIT:]
            if recent:
                messages.append({"role": "system", "content": (
                    f"下面是当前会话（{session_label(sid)}）最近的对话，和上面的全局时间线是同一条记录，"
                    "只是放在这里便于衔接；不要当成新消息。")})
                for h in recent:
                    add_line(h)
        if task:
            tail = SCHEDULE_BLOCK + fmt_schedule(task)
        else:
            body = fmt_user_messages(msgs, pipe=self.pipe_format, prev_date=prev_date)
            tail = "你收到了一条新消息（只回应这里的内容）\n" + body
        messages.append({"role": "user", "content": tail})
        # 「历史」是本轮注入的历史消息条数，「估算」是整次请求的 tokens（口径见 LLM 请求行）。
        # 128k 预算装 1024 条历史足够，这里只留一行做观测，不再按它压缩历史。
        total = await asyncio.to_thread(self.llm.estimate_messages_tokens, messages)
        logger.debug("上下文预算: 历史 %d/%d 条 · 估算 %d/%d tokens",
                     len(display), self.history_limit, total, self.budget_tokens,
                     extra={"session": session_label(sid)})
        return Assembled(messages=messages, base_len=len(messages) - 1, window=display,
                         overflow_before_id=before_id)
