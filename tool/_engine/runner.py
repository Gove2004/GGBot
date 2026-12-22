"""Agent 循环：LLM 决策 → 执行工具 → 结果回传，直到模型给出回复或沉默。"""

from __future__ import annotations

import asyncio
import json
import logging

from ggbot.core.outbox import note_request
from ggbot.prompts.tools import PLACEHOLDER_HINT
from ggbot.util.logging_setup import clip
from ggbot.util.session import session_label
from ggbot.util.text import PLACEHOLDER_RE, SILENCE_RE

logger = logging.getLogger("ggbot.tools")

NO_REPLY = "__NO_REPLY__"


async def agent_loop(llm, executor, messages: list, ctx: dict, max_rounds: int = 16,
                     base_len: int | None = None) -> str:
    """function calling 循环：LLM 决策 → 执行工具 → 结果回传 → 继续，直到结束回合。

    工具列表是全部启用工具（对所有会话一致），权限只在实际调用时校验，不够就是失败返回。
    base_len 由调用方给出：messages 里属于「稳定前缀 + 历史」的条数，其余算本轮新增。

    模型唯一的说话通道是回复正文（正文经 outbound 通道发出，不在工具列表里，避免"调一次工具又说一遍"）：
    回合结束条件（返回 NO_REPLY，调用方不会把文本当回复发送）：
    - LLM 未调用工具：有文本一律按正文发出（本轮调用过工具也照发，
      工具往返之后的补充文本同样是要说的话），无文本直接结束；
    - LLM 同时给了工具和正文：先执行工具，再把正文发出去（"发张表情再补一句"是同一个动作）；
    - 某次工具调用是 silence → 立即结束，不再追加请求（沉默不该紧接着一句话）；
    - 正文整条只是沉默标志（模型把「不接话」写成了字样）→ 按 silence 同等处理，绝不发出去；
    - 达到 max_rounds。
    """
    sid = session_label(ctx.get("session_id"))
    tools = executor.schemas()
    if not tools:
        logger.warning("没有启用的工具，跳过本轮", extra={"session": sid})
        return NO_REPLY
    history = list(messages)
    base_len = (len(history) - 1) if base_len is None else max(0, min(int(base_len), len(history)))
    retried_placeholder = False
    for round_no in range(max_rounds):
        note_request(ctx)  # 又要问一次模型：本轮还没结束，别让作息在等回复时判离线
        resp = await asyncio.to_thread(
            llm.chat, history, tools, base_len=base_len, session=sid
        )
        msg = resp.choices[0].message
        calls = msg.tool_calls or []
        if not calls:
            content = (msg.content or "").strip()
            if content and SILENCE_RE.match(content):
                # 意图就是不接话，和调 silence 同等处理：不发正文、也不再问一次
                # （追问只会换来一句硬凑的收尾话，正是要避免的）
                logger.info("正文只有沉默标志，按不接话结束本轮: %s", clip(content, 40),
                            extra={"session": sid})
                ctx["silence"] = True
                return NO_REPLY
            if content and PLACEHOLDER_RE.match(content):
                logger.warning("模型用占位符代替工具调用: %s", content[:40], extra={"session": sid})
                if not retried_placeholder and round_no + 1 < max_rounds:
                    retried_placeholder = True
                    history.append({"role": "assistant", "content": content})
                    history.append({"role": "system", "content": PLACEHOLDER_HINT})
                    continue
                return NO_REPLY
            # 模型直接回文本一律照发：工具往返之后的补充文本同样是要说的话
            # （不另打一行说明——发出去的「发送: 」行本身就是记录）
            if content:
                await executor.send_text(ctx, content)
            else:
                logger.debug("模型未调用工具，结束本轮", extra={"session": sid})
            return NO_REPLY
        history.append({"role": "assistant", "content": msg.content or "", "tool_calls": [
            {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
            for tc in calls
        ]})
        for tc in calls:
            raw_args = tc.function.arguments or "{}"
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                logger.warning("工具 %s 参数不是合法 JSON，按空参数处理: %s",
                               tc.function.name, clip(str(raw_args), 80), extra={"session": sid})
                args = {}
            if not isinstance(args, dict):
                logger.warning("工具 %s 参数不是 JSON 对象，按空参数处理: %s",
                               tc.function.name, type(args).__name__, extra={"session": sid})
                args = {}
            result = await executor.execute(tc.function.name, args, ctx)
            history.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": json.dumps(result, ensure_ascii=False),
            })
            if ctx.get("silence"):
                # 选了沉默就到此为止：再问一次只会换来一句收尾话，正是要避免的
                return NO_REPLY
        # 工具和正文同轮出现时，正文同样是要说的话：媒体先落地，这句话跟在后面
        companion = (msg.content or "").strip()
        if companion and SILENCE_RE.match(companion):
            logger.info("正文只有沉默标志，本轮只发工具产物: %s", clip(companion, 40),
                        extra={"session": sid})
        elif companion:
            await executor.send_text(ctx, companion)
    # 工具循环超限：兜底结束（不回复）。留一行日志，别让"跑了 16 轮还没说完"看起来像她不想说话
    logger.warning("工具循环 %d 轮用尽，本轮按不回复收尾", max_rounds, extra={"session": sid})
    return NO_REPLY