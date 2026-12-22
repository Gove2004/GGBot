"""AI 请求装置：OpenAI 兼容的 Chat Completions（openai SDK）。

- base_url / model / api_key 全部取自 config.json 的 llm 段，不绑定具体厂商
- request 子对象按服务商支持取舍（temperature/top_p/max_tokens/stop 原样透传；
  thinking 按厂商映射：Agnes 用 chat_template_kwargs.enable_thinking，其余走 extra_body.thinking）
- 内置重试（网络抖动退避）
"""

from __future__ import annotations

import json
import logging
import re
import time

from ggbot.core.runtime_stats import runtime
from ggbot.core.storage_meta import split_subject_label
from ggbot.llm.memory_types import kind_of
from ggbot.prompts.memory import (
    EXTRACT_SYSTEM, MERGE_SYSTEM, RECONCILE_SYSTEM, extract_prompt, merge_prompt,
    reconcile_prompt,
)
# 旧调用方仍从本模块取这些名字（识图等）；实现已下沉到 usage/tokens 两个叶子模块
from ggbot.llm.tokens import estimate_messages_tokens, estimate_tokens
from ggbot.llm.usage import read_usage, session_extra

logger = logging.getLogger("ggbot.llm")


class LLMError(RuntimeError):
    pass


class LLMParseError(LLMError):
    """模型返回了无法解析的结构化内容（与「合法但为空」区分开）。"""


class LLMClient:
    def __init__(self, cfg, models=None):
        self.cfg = cfg
        # 延迟 import：models 会反向引用 providers，避免包初始化时的循环
        from ggbot.llm.models import ModelSet

        self.models = models or ModelSet.from_config(cfg)
        self.chat_provider = self.models.chat
        self.aux_provider = self.models.aux or self.models.chat
        self.model = self.chat_provider.model
        self.request = self.chat_provider.request

    @property
    def client(self):
        """兼容旧调用方：主聊天模型的底层 OpenAI client。"""
        return self.chat_provider.client

    @staticmethod
    def _http_status(err) -> int:
        for obj in (err, getattr(err, "response", None)):
            code = getattr(obj, "status_code", None)
            if code:
                try:
                    return int(code)
                except (TypeError, ValueError):
                    pass
        return 0

    @classmethod
    def _non_retryable(cls, err) -> bool:
        """4xx（429 除外）是配置/参数错误，重试只会白白拉长回合。"""
        status = cls._http_status(err)
        return 400 <= status < 500 and status != 429

    @classmethod
    def _rate_limit_wait(cls, err, attempt: int, *, patient: bool) -> float | None:
        """429 时优先按服务端 Retry-After 等，没有就按次数退避。
        免费档的限流窗口通常是分钟级：1.5s 的短重试只会把三次机会一次烧光。"""
        if cls._http_status(err) != 429:
            return None
        header = None
        headers = getattr(getattr(err, "response", None), "headers", None)
        if headers is not None:
            try:
                header = headers.get("retry-after") or headers.get("Retry-After")
            except Exception:  # noqa: BLE001
                header = None
        if header is not None:
            try:
                return max(0.2, min(300.0, float(str(header).strip())))
            except (TypeError, ValueError):
                pass
        if patient:
            return min(120.0, 15.0 * (attempt + 1))
        return min(10.0, 2.0 * (attempt + 1))

    def chat(self, messages: list, tools=None, tool_choice=None, retries: int = 3,
             base_len: int | None = None, session: str | None = None):
        """单次补全调用。返回 openai response 对象。

        base_len：messages 中属于「历史」的前缀长度，其余视为「新增」
        （本轮消息与工具往返），用于请求行的三段拆解；
        session 是会话标签（`群聊#1A2B`），让 tokens 行归到同一会话。
        """
        parts = self._request_parts(messages, tools, base_len)
        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                t0 = time.perf_counter()
                resp = self.chat_provider.complete(
                    messages, tools=tools, tool_choice=tool_choice
                )
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                self._log_usage(getattr(resp, "usage", None), parts, session,
                                elapsed_ms=elapsed_ms)
                return resp
            except Exception as e:  # noqa: BLE001
                last_err = e
                if self._non_retryable(e):
                    logger.warning("LLM 调用失败（HTTP %d，不可重试）: %s",
                                   self._http_status(e), e, extra=session_extra(session))
                    runtime.llm_failed()
                    raise LLMError(
                        f"LLM 调用失败（HTTP {self._http_status(e)}，不可重试）: {e}") from e
                logger.warning("LLM 调用失败（第 %d 次）: %s", attempt + 1, e,
                               extra=session_extra(session))
                if attempt < retries - 1:
                    wait = self._rate_limit_wait(e, attempt, patient=False)
                    time.sleep(wait if wait is not None else 1.5 * (attempt + 1))
        runtime.llm_failed()
        raise LLMError(f"LLM 调用重试耗尽: {last_err}")

    def _aux_chat(self, messages: list, session: str | None = None, retries: int = 6):
        """后台记忆任务走辅助模型；未配置 aux 时 aux_provider 就是主模型。

        后台任务可以等：遇到 429 限流时按 Retry-After / 长退避重试，不和主聊天抢那三次短重试。
        """
        parts = self._request_parts(messages, None, 0)
        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                t0 = time.perf_counter()
                resp = self.aux_provider.complete(messages)
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                self._log_usage(getattr(resp, "usage", None), parts, session,
                                elapsed_ms=elapsed_ms)
                return resp
            except Exception as e:  # noqa: BLE001
                last_err = e
                if self._non_retryable(e):
                    logger.warning("辅助模型调用失败（HTTP %d，不可重试）: %s",
                                   self._http_status(e), e, extra=session_extra(session))
                    runtime.llm_failed()
                    raise LLMError(
                        f"辅助模型调用失败（HTTP {self._http_status(e)}，不可重试）: {e}") from e
                wait = self._rate_limit_wait(e, attempt, patient=True)
                logger.warning("辅助模型调用失败（第 %d 次）: %s%s", attempt + 1, e,
                               f" · {wait:.0f}s 后重试" if wait is not None else "",
                               extra=session_extra(session))
                if attempt < retries - 1:
                    time.sleep(wait if wait is not None else 1.5 * (attempt + 1))
        runtime.llm_failed()
        raise LLMError(f"辅助模型调用重试耗尽: {last_err}")

    def _request_parts(self, messages: list, tools, base_len: int | None) -> tuple[int, int, int]:
        """把一次请求拆成 工具 schema / 上下文 / 新增 三部分（估算口径）。"""
        cut = (len(messages) - 1) if base_len is None else int(base_len)
        cut = max(0, min(cut, len(messages)))
        tool_tokens = 0
        if tools:
            try:
                tool_tokens = self.estimate_tokens(json.dumps(tools, ensure_ascii=False))
            except (TypeError, ValueError):
                tool_tokens = 0
        ctx_tokens = self.estimate_messages_tokens(messages[:cut])
        new_tokens = self.estimate_messages_tokens(messages[cut:])
        return tool_tokens, ctx_tokens, new_tokens

    def _log_usage(self, usage, parts: tuple[int, int, int] = (0, 0, 0),
                   session: str | None = None, elapsed_ms: int | None = None) -> None:
        """请求量以服务商 usage 为准，三段按估算比例缩放、和等于实际。

        口径：请求行 = 服务商输入 tokens + 工具/历史/新增，响应行 = 输出 tokens + 缓存命中。
        """
        extra = session_extra(session)
        if usage is None:
            runtime.llm(None, None, None, elapsed_ms=elapsed_ms)
            self._log_request_estimate(*parts, session=session)
            return
        prompt, done, cached = read_usage(usage)
        if done is None:
            runtime.llm(prompt, None, None, elapsed_ms=elapsed_ms)
            return
        done = int(done)
        runtime.llm(int(prompt) if prompt is not None else None, done, cached,
                    elapsed_ms=elapsed_ms)
        if prompt is None:
            self._log_request_estimate(*parts, session=session)
        else:
            prompt = int(prompt)
            tool_t, ctx_t, new_t = self._scale_parts(parts, prompt)
            logger.debug("LLM 请求 %d tokens (工具 %d | 历史 %d | 新增 %d)",
                         prompt, tool_t, ctx_t, new_t, extra=extra)
        hit = f"{cached}/{prompt} ({cached * 100 // prompt}%)" if cached is not None and prompt else "-"
        logger.debug("LLM 响应 %d tokens (命中 %s)", done, hit, extra=extra)

    def _log_request_estimate(self, tool_tokens: int, ctx_tokens: int, new_tokens: int,
                              session: str | None = None) -> None:
        """服务商未返回 usage 时的估算行，总量明确标注 ≈。"""
        logger.debug("LLM 请求 ≈%d tokens (工具 %d | 历史 %d | 新增 %d)",
                     tool_tokens + ctx_tokens + new_tokens, tool_tokens, ctx_tokens, new_tokens,
                     extra=session_extra(session))

    @staticmethod
    def _scale_parts(parts: tuple[int, int, int], total: int) -> tuple[int, int, int]:
        """把本地估算的三段缩放到服务商实际总数上，保证拆开看时和是对得上的。"""
        tool_t, ctx_t, new_t = max(0, parts[0]), max(0, parts[1]), max(0, parts[2])
        estimate = tool_t + ctx_t + new_t
        if total <= 0 or estimate <= 0:
            return tool_t, ctx_t, new_t
        scale = total / estimate
        out_tool = int(round(tool_t * scale))
        out_ctx = int(round(ctx_t * scale))
        out_new = total - out_tool - out_ctx
        if out_new < 0:
            out_ctx = max(0, out_ctx + out_new)
            out_new = 0
        return out_tool, out_ctx, out_new

    def estimate_tokens(self, text: str) -> int:
        """粗略 token 估算：中文约 1 字 ≈ 1 token，英文约 4 字符 ≈ 1 token。"""
        return estimate_tokens(text)

    def estimate_messages_tokens(self, messages: list) -> int:
        """按消息正文估算请求 tokens；上下文预算与请求日志共用同一口径。"""
        return estimate_messages_tokens(messages)

    @staticmethod
    def _json_array(raw: str, *, strict: bool = False) -> list:
        """模型输出 → JSON 数组：剥掉代码块围栏，再退一步截取首尾方括号。

        strict=True 时解析失败抛 `LLMParseError`（归档/取代判定据此区分「没有事实」与「输出坏了」）；
        非严格模式保留旧口径返回空数组。
        """
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.I | re.M).strip()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            start, end = raw.find("["), raw.rfind("]")
            if start < 0 or end <= start:
                if strict:
                    raise LLMParseError(f"模型输出不是合法 JSON 数组: {raw[:80]!r}")
                return []
            try:
                data = json.loads(raw[start : end + 1])
            except json.JSONDecodeError as e:
                if strict:
                    raise LLMParseError(f"模型输出不是合法 JSON 数组: {raw[:80]!r}") from e
                return []
        if isinstance(data, dict):
            picked = next((data.get(k) for k in ("memories", "items", "results")
                           if isinstance(data.get(k), list)), None)
            if picked is None:
                if strict:
                    raise LLMParseError(f"模型输出对象里没有数组字段: {raw[:80]!r}")
                picked = []
            data = picked
        if not isinstance(data, list):
            if strict:
                raise LLMParseError(f"模型输出不是 JSON 数组: {type(data).__name__}")
            return []
        return data

    def extract_memories(self, text: str, max_items: int = 3,
                         session: str | None = None) -> list[dict]:
        """从一段历史对话中提炼值得长期记住的事实，用于窗口溢出时自动归档。

        返回结构化条目 {content, kind, subject}：
        kind 分 profile（某个人的当前状态）与 event（发生过的一件事），subject 是"关于谁"。
        宁缺毋滥：一段聊天通常只有一两条值得记，提多了库会被琐碎事实淹掉。
        """
        resp = self._aux_chat(
            [
                {"role": "system", "content": EXTRACT_SYSTEM},
                {"role": "user", "content": extract_prompt(text, max_items)},
            ],
            session=session,
        )
        out: list[dict] = []
        for item in self._json_array(resp.choices[0].message.content or "", strict=True):
            if isinstance(item, str):
                item = {"content": item}  # 模型退回旧形状（纯字符串数组）也收
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            raw_subject = str(item.get("subject") or "").strip()
            display, tag = split_subject_label(raw_subject)
            if tag:
                subject = f"{(display or '')[:max(1, 39 - len(tag))]}#{tag}"
            else:
                subject = (display or "")[:40]
            out.append({
                "content": content[:500],
                # 类别取值归记忆那一层管，这里只负责把模型的输出落到同一份口径上
                "kind": kind_of(str(item.get("kind") or "").strip().lower()),
                "subject": subject,
            })
            if len(out) >= max_items:
                break
        return out

    def reconcile_memories(self, items: list[dict], known: list[dict],
                           session: str | None = None) -> list[dict]:
        """新记忆连同库里相关的旧条目交给模型，判每条该怎么办（写入前的取代判定）。

        返回 [{"i":序号,"action":"new|update|drop","target":旧编号,"content":最终说法,"retire":[旧编号]}]
        """
        resp = self._aux_chat(
            [
                {"role": "system", "content": RECONCILE_SYSTEM},
                {"role": "user", "content": reconcile_prompt(items, known)},
            ],
            session=session,
        )
        return [v for v in self._json_array(resp.choices[0].message.content or "", strict=True)
                if isinstance(v, dict)]

    def merge_memories(self, items: list[dict], session: str | None = None) -> str | None:
        """把一组相似记忆交给模型合成一条；模型判断不能合并时返回 None。"""
        resp = self._aux_chat(
            [
                {"role": "system", "content": MERGE_SYSTEM},
                {"role": "user", "content": merge_prompt(items)},
            ],
            session=session,
        )
        raw = (resp.choices[0].message.content or "").strip()
        if not raw:
            return None
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if not lines:
            return None
        first = next((ln for ln in lines if not ln.startswith("```")), lines[0])
        first = first.strip().strip('"“”').strip()
        if not first or first.upper().startswith("NO_MERGE"):
            return None
        return first[:500]
