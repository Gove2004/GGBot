"""工具执行器：按会话上下文校验权限、记日志、执行调用并跑正文通道。"""

from __future__ import annotations

import logging
import re

from ggbot.core.auth import LEVEL_LOCKED, LEVEL_LOCKED_NAME
from ggbot.core.outbound import Outbound
from ggbot.core.runtime_stats import runtime
from ggbot.util.logging_setup import clip
from ggbot.util.session import oid4, session_label
from ggbot.util.text import to_str
from tool.base import ToolRegistry, ToolRuntime

logger = logging.getLogger("ggbot.tools")


def _actor_label(actor: dict) -> str:
    name = (actor.get("name") or "").strip()
    oid = oid4(actor.get("openid"))
    return f"{name}/{oid}" if name and oid else (name or oid or "unknown")


ARG_TOTAL_LIMIT = 200
ARG_VALUE_LIMIT = 120

_JSON_TYPES = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


def _type_ok(value, expected: str) -> bool:
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    py = _JSON_TYPES.get(expected)
    return True if py is None else isinstance(value, py)


def _validate_value(path: str, value, schema: dict) -> str:
    """按工具声明的 JSON Schema 子集校验值：type / enum / array items / object properties。"""
    if not isinstance(schema, dict):
        return ""
    if value is None:
        return ""
    expected = str(schema.get("type") or "")
    if expected and not _type_ok(value, expected):
        return f"{path} 需要 {expected}，收到 {type(value).__name__}"
    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        return f"{path} 只能是 {' / '.join(map(str, enum))}"
    if expected == "array" and isinstance(value, list) and isinstance(schema.get("items"), dict):
        item_schema = schema["items"]
        for i, item in enumerate(value):
            err = _validate_value(f"{path}[{i}]", item, item_schema)
            if err:
                return err
    if expected == "object" and isinstance(value, dict) and isinstance(schema.get("properties"), dict):
        for k, sub in schema["properties"].items():
            if k in value:
                err = _validate_value(f"{path}.{k}", value[k], sub)
                if err:
                    return err
    return ""


def _validate_args(schema: dict, args) -> str:
    """工具调用参数的形状/类型校验：先挡下非对象、必填缺失与类型不符，别留给工具内部炸。"""
    if not isinstance(args, dict):
        return f"工具参数必须是对象，收到 {type(args).__name__}"
    if not isinstance(schema, dict):
        return ""
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    for key in schema.get("required") or []:
        if key not in args or args.get(key) is None:
            return f"缺少必填参数 {key}"
    for key, value in args.items():
        sub = props.get(key)
        if sub is None:
            continue
        err = _validate_value(key, value, sub)
        if err:
            return err
    return ""


def _args_brief(args: dict) -> str:
    """工具参数一行展示：k=v 逗号分隔，长值与总长度截断（含密钥的参数不应出现在 schema 里）。"""
    parts = []
    for k, v in (args or {}).items():
        flat = re.sub(r"\s+", " ", to_str(v))
        parts.append(f"{k}={clip(flat, ARG_VALUE_LIMIT)}")
    return clip(", ".join(parts), ARG_TOTAL_LIMIT)


class ToolExecutor:
    """执行 function calling 调用。ctx 提供回复目标、会话上下文与发送者权限。"""

    def __init__(self, cfg, storage, memory, bot):
        self.rt = ToolRuntime(cfg, storage, memory, bot)
        # 一份出站账本：回合内回复、媒体工具、回合外发言共用同一个频控闸门与锚点序号
        self.outbox = self.rt.outbox
        self.outbound = Outbound(cfg, storage, bot, outbox=self.outbox)
        self.registry = ToolRegistry(self.rt)
        # 注册表建好后把工具名真值交给正文通道：[memory_add] 这类写进正文的占位要硬拦
        self.outbound.tool_names = tuple(self.registry.tools)
        counts: dict[str, int] = {}
        for t in self.registry.tools.values():
            counts[t.category] = counts.get(t.category, 0) + 1
        summary = " / ".join(f"{k} {v}" for k, v in sorted(counts.items()))
        logger.info("工具就绪: %d 个（%s）", len(self.registry.tools), summary or "无")

    async def send_text(self, ctx: dict, content) -> dict:
        """正文通道：不是工具调用，模型的话由这里发出去。"""
        sid = session_label(ctx.get("session_id"))
        try:
            result = await self.outbound.send(ctx, content)
        except Exception as e:  # noqa: BLE001
            logger.exception("发送正文异常", extra={"session": sid})
            ctx["tool_error"] = f"send_text: {e}"
            return {"ok": False, "error": str(e)}
        if isinstance(result, dict) and not result.get("ok", True):
            logger.warning("发送未成功: %s", clip(str(result.get("error") or result), 120),
                           extra={"session": sid})
        return result

    def schemas(self) -> list[dict]:
        return self.registry.schemas()

    def list_tools(self) -> list[dict]:
        return self.registry.list_info()

    def toggle(self, name: str, enabled: bool) -> dict | None:
        return self.registry.toggle(name, enabled)

    def set_level(self, name: str, level: int) -> dict | None:
        return self.registry.set_level(name, level)

    async def run_turn(self, llm, messages: list, ctx: dict, base_len: int | None = None) -> str:
        """执行一整场 agent 循环；核心层只依赖这个入口，不直接导入 tool 包。"""
        from tool._engine.runner import agent_loop

        return await agent_loop(llm, self, messages, ctx, base_len=base_len)

    async def execute(self, name: str, args: dict, ctx: dict) -> dict:
        tool = self.registry.tools.get(name)
        if tool is None:
            logger.warning("工具 %s 不存在（模型编造的工具名）", name,
                           extra={"session": session_label(ctx.get("session_id"))})
            return {"ok": False, "error": f"未知工具 {name}"}
        runtime.tool()
        sid = session_label(ctx.get("session_id"))
        if not tool.is_enabled():
            logger.warning("工具 %s 未启用，调用被忽略", name, extra={"session": sid})
            return {"ok": False, "error": f"工具 {name} 未启用"}
        actor = ctx.get("actor") or {}
        level = int(actor.get("level") or 0)
        need = tool.required_level()
        if need >= LEVEL_LOCKED or level < need:
            need_label = LEVEL_LOCKED_NAME if need >= LEVEL_LOCKED else f"L{need}"
            logger.warning("工具 %s 拒绝: 需要 %s，当前 %s(L%d)", name, need_label,
                           _actor_label(actor), level, extra={"session": sid})
            return {"ok": False, "error": f"权限不足：{name} 需要 {need_label}，当前 L{level}"}
        bad = _validate_args(getattr(tool, "parameters", {}) or {}, args)
        if bad:
            logger.warning("工具 %s 参数不合法: %s", name, bad, extra={"session": sid})
            return {"ok": False, "error": f"参数不合法：{bad}"}
        brief = _args_brief(args)
        call = f"工具 {name}（admin={_actor_label(actor)}(L{level})"
        call += f", {brief}）" if brief else "）"
        # 特权工具（L3+）在 INFO 留痕，普通工具只在 DEBUG 展开参数
        (logger.info if need >= 3 else logger.debug)(call, extra={"session": sid})
        try:
            result = await tool.run(args, ctx)
        except Exception as e:  # noqa: BLE001
            logger.exception("工具 %s 执行异常", name, extra={"session": sid})
            ctx["tool_error"] = f"{name}: {e}"
            return {"ok": False, "error": str(e)}
        if isinstance(result, dict) and not result.get("ok", True):
            logger.warning("工具 %s 未成功: %s", name, clip(str(result.get("error") or result), 120),
                           extra={"session": sid})
        return result