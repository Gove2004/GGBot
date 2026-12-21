"""上下文组装：一次请求 = 全量工具列表 + 静态人设 + 全局合并历史（带时间/群/用户标签）+ 本轮输入。

请求顺序就是缓存顺序（参考 Prompt 缓存：稳定在前、变化在后）：
- 工具列表与首条 system（人设）所有会话逐字节相同，是跨请求复用的前缀；
- 历史是一条跨会话追加式时间线，不重写旧消息；
- 当前状态（预写日记）、相关记忆、日程到点、新消息、本轮时间都只落在最后一条 user 里，每轮只换尾巴。
长期记忆按本轮内容自动检索几条注入（弱模型不会主动调 `memory_search`，固定注入补上）；
模型仍可调 `memory_search` 做更针对性的回忆。注入只读，不改命中计数。
这里只负责"拼出发给模型的 messages"，不决定发不发消息、也不动数据库里的状态。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime

from ggbot.core.storage_meta import READ_READ, REPLY_NONE
from ggbot.util.media import media_kind_label
from ggbot.util.session import SYSTEM_SESSION_ID, oid4, session_label

from ggbot.core.presence import day_script
from ggbot.prompts.context import LIFE_STATE_PREFIX, MEMORY_BLOCK, NEW_MESSAGE_PREFIX, tail_bridge
from ggbot.prompts.identity import SYSTEM_TEMPLATE
from ggbot.prompts.schedule import SCHEDULE_BLOCK

logger = logging.getLogger("ggbot.presence")

# 当前会话被别群消息挤到时间线中间时，尾部重复最近多少条做衔接
TAIL_REPEAT_LIMIT = 12

# 一轮里检索几条相关记忆：再多就喧宾夺主，模型该看的是眼下这段对话
MEMORY_HITS = 3
MEMORY_MIN_SCORE = 0.35
MEMORY_TIMEOUT_SEC = 5.0
# 单条记忆正文截断：太短会把事实拦腰切断，模型拿到半句没法用
MEMORY_LINE_CHARS = 160


def sender_label(m: dict) -> str:
    """发送者展示名 + 稳定的 4 位 id 尾巴：`小明#5401`。

    昵称是别人随时能改、也能撞车的字符串，只靠它会把两个人认成一个人、把同一个人认成两个人；
    openid 的前 4 位不变，所以同一个人前后几轮始终是同一个标签。没有昵称时只留 id，不写成 `id#id`。
    """
    name = (m.get("sender_name") or "").strip()
    tag = oid4(m.get("sender"))
    if not name:
        return tag or "unknown"
    return f"{name}#{tag}" if tag else name


def fmt_time(ts) -> str:
    """消息时间 → 归档提炼用的 `[时:分]`。

    `messages.ts` 一律是 `YYYY-MM-DD HH:MM:SS`；只有归档提炼保留时间（判断相对日期/到期），
    聊天上下文里的每条消息不再注入时间前缀。
    没有可用时间时写 `--:--`：不拿当前时刻冒充旧消息的时间，宁可显式未知。
    """
    s = str(ts or "").strip().replace("T", " ")
    if len(s) >= 16 and s[4] == "-" and s[7] == "-" and s[10] == " ":
        return s[11:16]
    return "--:--"


def session_tag(sid: str | None) -> str:
    """三段式历史的会话字段：群聊#abcd / 私聊#abcd。"""
    return session_label(sid)


def _one_line(text: str) -> str:
    return " ".join(str(text or "").replace("|", "｜").split())


def fmt_pipe_message(m: dict) -> str:
    """一条历史/实时消息 → `会话|用户|消息`（不注入时间前缀）。"""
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
    return f"{session_tag(m.get('session_id'))}|{who}|{body}"


def fmt_user_messages(msgs: list[dict]) -> str:
    """本轮新消息：统一三段式 `会话|用户|消息`。"""
    return "\n".join(fmt_pipe_message(m) for m in msgs)


def fmt_schedule(row: dict) -> str:
    """日程到点的本轮输入：编号、触发时刻与要记录/执行的正文。

    触发时刻直接给出来，模型存带日期的键（kv_set）时不必再为「今天几号」多跑一次 time。
    没有「通知对象」这一栏：到点就是在这个会话里说话，要点名谁写在 action 里。
    """
    due = datetime.fromtimestamp(int(row["due_ts"])) if row.get("due_ts") else datetime.now()
    content = str(row.get("content") or "").strip()
    action = str(row.get("action") or "").strip()
    lines = [f"日程 #{row.get('id')} · {due:%Y-%m-%d %H:%M}", f"日程：{content}"]
    if action and action != content:
        lines.append(f"要做的事：{action}")
    return "\n".join(lines)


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
    tokens: int = 0
    life: str = ""  # 本轮实际注入的当前状态（日程块）文本；没有注入为空


class ContextBuilder:
    def __init__(self, cfg, storage, llm, memory=None):
        self.cfg = cfg
        self.storage = storage
        self.llm = llm
        self.memory = memory
        # 日程块只在第一次注入时落一条系统会话记录，之后的请求直接跳过。
        self._life_seen: set[str] = set()
        self._life_lock = threading.Lock()
        # 记忆检索可能被嵌入接口的网络拖住：给一条独立且限流的通道（最多 2 条并发），
        # 占满就跳过本次注入，别把默认线程池（LLM 请求也在用）耗光。
        self._memory_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="memory")
        self._memory_slots = threading.BoundedSemaphore(2)

    # ---------- 配置现读 ----------

    @property
    def system_prompt(self) -> str:
        """人设整段：现读 `models.chat.system_prompt`，留空或全空白就用代码里的内置默认。"""
        return (self.cfg.llm.get("system_prompt") or "").strip() or SYSTEM_TEMPLATE

    @property
    def history_limit(self) -> int:
        return int(self.cfg.context.get("max_history_messages", 1024))

    @property
    def budget_tokens(self) -> int:
        """上下文 tokens 预算，只做校验口径记日志；窗口按条数截断，不再按它压缩历史。"""
        return int(self.cfg.context.get("token_budget", 128000))

    @property
    def life_enabled(self) -> bool:
        return bool((getattr(self.cfg, "life", {}) or {}).get("enabled"))

    def life_snapshot(self) -> tuple[dict | None, str]:
        """当前时间块与它的三段式注入消息；日记未生成/未启用时为空。"""
        if not self.life_enabled or not hasattr(self.storage, "current_plan"):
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
                    sid, "user", "", line.split("|", 2)[-1], msg_id=key,
                    sender_name="日程状态", ts=f"{block.get('day')} {block.get('start')}:00",
                    read_state=READ_READ, reply_state=REPLY_NONE)
            self._life_seen.add(key)

    # ---------- 相关记忆注入 ----------

    @property
    def inject_enabled(self) -> bool:
        """每轮自动注入相关记忆：默认开；memory.inject 显式关掉才不注入。"""
        return bool((getattr(self.cfg, "memory", {}) or {}).get("inject", True))

    def _memory_job(self, query: str) -> list[dict]:
        # 槽位在 worker 真正退出时释放：超时只是不等了，线程还在跑
        try:
            return self.memory.search(query, MEMORY_HITS, MEMORY_MIN_SCORE)
        finally:
            self._memory_slots.release()

    def _memory_submit(self, text: str):
        """占一个检索槽并把搜索丢进独立线程池；没内容/没记忆/槽满都返回 None。"""
        query = (text or "").strip()
        if not query or self.memory is None or not self.inject_enabled:
            return None
        if not self._memory_slots.acquire(blocking=False):
            logger.debug("记忆检索并发已满，跳过本次注入")
            return None
        try:
            return self._memory_pool.submit(self._memory_job, query)
        except Exception:  # noqa: BLE001 - 提交失败要把槽还回去
            self._memory_slots.release()
            raise

    @staticmethod
    def _memory_lines(hits: list[dict]) -> list[str]:
        """记忆条目 → 注入行：带归属/类别/时间或到期，正文放宽截断。

        方括号元信息让模型知道是谁的、什么时候的、有没有过期，能自然用上
        （叫谁、跟进哪件事、哪条已过期别信），而不是拿到半句没头没尾的事实。
        """
        lines = []
        for h in hits:
            content = (h.get("content") or "").strip()
            if not content:
                continue
            meta = []
            who = (h.get("subject") or "").strip()
            if who:
                meta.append(who)
            kind = h.get("kind") or h.get("type") or ""
            if kind:
                meta.append("档案" if kind == "profile" else "事件")
            exp = (h.get("expires_at") or "").strip()
            ts = (h.get("ts") or "").strip()
            if exp:
                meta.append(f"到期{exp[:10]}")
            elif ts:
                meta.append(ts[:10])
            head = f"[{'·'.join(meta)}] " if meta else ""
            lines.append(f"- {head}{content[:MEMORY_LINE_CHARS]}")
        return lines

    def _memory_text(self, hits: list[dict]) -> str:
        lines = self._memory_lines(hits)
        return (MEMORY_BLOCK + "\n".join(lines)) if lines else ""

    async def memory_block(self, text: str) -> str:
        """按本轮内容检索相关记忆，拼成注入段；没命中/超时/槽满都返回空串。"""
        future = self._memory_submit(text)
        if future is None:
            return ""
        try:
            hits = await asyncio.wait_for(asyncio.wrap_future(future),
                                          timeout=MEMORY_TIMEOUT_SEC)
        except Exception as e:  # noqa: BLE001 - 检索坏了只跳过注入，不拖垮本轮回复
            logger.debug("记忆检索失败/超时，跳过注入: %s: %s", type(e).__name__, e)
            return ""
        return self._memory_text(hits)

    def memory_block_sync(self, text: str) -> str:
        """面板实时上下文用的同步版：同一份检索/格式口径，超时即跳过。"""
        future = self._memory_submit(text)
        if future is None:
            return ""
        try:
            hits = future.result(timeout=MEMORY_TIMEOUT_SEC)
        except Exception as e:  # noqa: BLE001
            logger.debug("记忆检索失败/超时，跳过注入: %s: %s", type(e).__name__, e)
            return ""
        return self._memory_text(hits)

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
        before_id = window[keep_from]["id"] if (
            overflow > 0 and len(window) >= self.history_limit and 0 < keep_from < len(window)
        ) else None
        return window, before_id

    # ---------- 组装 ----------

    async def assemble(self, sid: str, msgs: list[dict], *, overflow: int,
                       schedule: dict | None = None) -> Assembled:
        """请求顺序就是缓存顺序：人设在前、历史次之，本轮消息放最后。

        每轮只换尾巴，前缀才命中得了；窗口装满时把要消化的最旧一段一并报给调用方
        （这里不碰归档，只负责"该消化了"这个判断）。
        schedule 给了就是日程到点：本轮没有群友消息，尾巴换成那条日程的指令。
        相关记忆按本轮内容（群友的话或日程指令）自动检索几条注入，弱模型不必主动调 memory_search。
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

        def add_line(h: dict) -> None:
            if h.get("role") == "assistant":
                # 自己的历史回复只放正文：带 `会话|我|` 会让模型把输入格式当输出格式
                messages.append({"role": "assistant", "content": _one_line(h.get("content"))})
                return
            messages.append({"role": h["role"], "content": fmt_pipe_message(h)})

        # v5.6：当前预写日记块是每轮会变的动态状态，不再插在历史前（会截断缓存前缀），
        # 改为和日程/新消息一起拼进最后一条 user；系统会话记录仍照写，面板可回看。
        block, life = self.life_snapshot()
        if life:
            try:
                await asyncio.to_thread(self._record_life, block, life)
            except Exception:  # noqa: BLE001 - 记录失败不能拖垮本轮回复
                logger.warning("系统会话记录日程失败", exc_info=True)
        for h in display:
            add_line(h)
        if display and display[-1].get("session_id") != sid:
            recent = [h for h in display if h.get("session_id") == sid][-TAIL_REPEAT_LIMIT:]
            if recent:
                messages.append({"role": "system", "content": tail_bridge(session_label(sid))})
                for h in recent:
                    add_line(h)
        tail_parts: list[str] = []
        if life:
            tail_parts.append(LIFE_STATE_PREFIX + life)
        if schedule:
            query = (schedule.get("action") or schedule.get("content") or "")
        else:
            query = " ".join(str(m.get("content") or "") for m in msgs)
        memory = await self.memory_block(query)
        if memory:
            tail_parts.append(memory)
        if schedule:
            tail_parts.append(SCHEDULE_BLOCK + fmt_schedule(schedule))
        else:
            body = fmt_user_messages(msgs)
            tail_parts.append(NEW_MESSAGE_PREFIX + body)
        messages.append({"role": "user", "content": "\n\n".join(tail_parts)})
        # 「历史」是本轮注入的历史消息条数，「估算」是整次请求的 tokens（口径见 LLM 请求行）。
        # 128k 预算装 1024 条历史足够，这里只留一行做观测，不再按它压缩历史。
        total = await asyncio.to_thread(self.llm.estimate_messages_tokens, messages)
        logger.debug("上下文预算: 历史 %d/%d 条 · 估算 %d/%d tokens",
                     len(display), self.history_limit, total, self.budget_tokens,
                     extra={"session": session_label(sid)})
        return Assembled(messages=messages, base_len=len(messages) - 1, window=display,
                         overflow_before_id=before_id, tokens=int(total or 0), life=life)

    # ---------- 面板实时上下文 ----------

    def live_snapshot(self, tools: list[dict] | None = None) -> dict:
        """按此刻的库与配置现算一份上下文，供面板「上下文」页展示。

        只读不写：不记系统会话、不动游标、不发请求。有等待回复的消息时以队首会话为本轮，
        否则以时间线上最近一条真实消息所属会话为本轮；历史窗口与正式 assemble 保持同一口径。
        """
        window, _ = self.history_window("", 0, 0)
        backlog = self.storage.backlog_sessions() if hasattr(self.storage, "backlog_sessions") else []
        waiting_total = sum(int(row.get("pending") or 0) for row in backlog)
        sid = ""
        pending: list[dict] = []
        if backlog:
            sid = str(backlog[0].get("session_id") or "")
            if sid:
                pending = self.storage.get_backlog_messages(sid, 1000)
        if not sid:
            recent = next((h for h in reversed(window)
                           if h.get("session_id") != SYSTEM_SESSION_ID), None)
            if recent:
                sid = str(recent.get("session_id") or "")

        display = [h for h in window
                   if h.get("session_id") != SYSTEM_SESSION_ID
                   and (not sid or h.get("session_id") == sid or h.get("role") == "user")]
        messages: list[dict] = [{"role": "system", "content": self.system_prompt}]

        def add_line(h: dict) -> None:
            if h.get("role") == "assistant":
                messages.append({"role": "assistant", "content": _one_line(h.get("content"))})
                return
            messages.append({"role": h["role"], "content": fmt_pipe_message(h)})

        for h in display:
            add_line(h)
        if sid and display and display[-1].get("session_id") != sid:
            recent = [h for h in display if h.get("session_id") == sid][-TAIL_REPEAT_LIMIT:]
            if recent:
                messages.append({"role": "system", "content": tail_bridge(session_label(sid))})
                for h in recent:
                    add_line(h)

        _block, life = self.life_snapshot()
        tail_parts: list[str] = []
        if life:
            tail_parts.append(LIFE_STATE_PREFIX + life)
        memory = self.memory_block_sync(
            " ".join(str(m.get("content") or "") for m in pending))
        if memory:
            tail_parts.append(memory)
        if pending:
            body = fmt_user_messages(pending)
            tail_parts.append(NEW_MESSAGE_PREFIX + body)
        if tail_parts:
            messages.append({"role": "user", "content": "\n\n".join(tail_parts)})

        tokens = 0
        base_len = len(messages) - (1 if tail_parts else 0)
        token_parts = {"prompt": 0, "history": 0, "tail": 0}
        estimate = getattr(self.llm, "estimate_messages_tokens", None)
        if callable(estimate):
            try:
                tokens = int(estimate(messages) or 0)
                # 分段口径与总量同一把尺：人设 / 历史（缓存前缀去掉首条人设）/ 本轮尾巴
                token_parts = {
                    "prompt": int(estimate(messages[:1]) or 0),
                    "history": int(estimate(messages[1:base_len]) or 0),
                    "tail": int(estimate(messages[base_len:]) or 0),
                }
            except Exception:  # noqa: BLE001 - 估算失败只影响读数
                tokens = 0
        memory_hits = sum(1 for ln in memory.splitlines() if ln.startswith("- "))
        return {
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "session_id": sid,
            "session": session_label(sid) if sid else "",
            "system_prompt": self.system_prompt,
            "messages": messages,
            "tools": _tool_rows(tools),
            "life": life or "",
            "base_len": base_len,
            "tokens": tokens,
            "token_parts": token_parts,
            "memory_hits": memory_hits,
            "history_limit": self.history_limit,
            "history_count": len(display),
            "pending_count": len(pending),
            "waiting_total": waiting_total,
            "budget_tokens": self.budget_tokens,
        }


def _tool_rows(tools: list[dict] | None) -> list[dict]:
    """工具 schema → 面板读数用的扁平结构。"""
    rows = []
    for schema in tools or []:
        fn = (schema or {}).get("function") or schema or {}
        rows.append({
            "name": str(fn.get("name") or ""),
            "description": str(fn.get("description") or ""),
            "parameters": fn.get("parameters") or {},
        })
    return rows
