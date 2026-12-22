"""工具执行器参数形状/类型校验 + runner 非法 JSON 参数兜底。"""

import asyncio
import atexit
import json
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage  # noqa: E402
from tool import ToolExecutor  # noqa: E402
from tool._engine.executor import _validate_args  # noqa: E402
from tool._engine.runner import agent_loop  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="ggbot_tool_validation_"))
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
FAIL = []


def check(name, got, want):
    ok = got == want
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {got!r} (期望 {want!r})")
    if not ok:
        FAIL.append(name)


SCHEMA = {
    "type": "object",
    "properties": {
        "to": {"type": "string"},
        "n": {"type": "integer"},
        "score": {"type": "number"},
        "flag": {"type": "boolean"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "mode": {"type": "string", "enum": ["a", "b"]},
        "obj": {"type": "object", "properties": {"x": {"type": "integer"}}},
    },
    "required": ["to"],
}

check("valid_ok", _validate_args(SCHEMA, {"to": "x", "n": 1, "score": 1.5,
                                         "flag": True, "tags": ["a", "b"], "mode": "a",
                                         "obj": {"x": 2}}), "")
check("not_dict", "必须是对象" in _validate_args(SCHEMA, ["x"]), True)
check("missing_required", "缺少必填参数 to" in _validate_args(SCHEMA, {"n": 1}), True)
check("none_required", "缺少必填参数 to" in _validate_args(SCHEMA, {"to": None}), True)
check("string_type", "to 需要 string" in _validate_args(SCHEMA, {"to": 123}), True)
check("integer_rejects_float", "n 需要 integer" in _validate_args(SCHEMA, {"to": "x", "n": 1.5}), True)
check("integer_rejects_bool", "n 需要 integer" in _validate_args(SCHEMA, {"to": "x", "n": True}), True)
check("number_ok_int", _validate_args(SCHEMA, {"to": "x", "score": 2}), "")
check("number_rejects_str", "score 需要 number" in _validate_args(SCHEMA, {"to": "x", "score": "2"}), True)
check("bool_rejects_int", "flag 需要 boolean" in _validate_args(SCHEMA, {"to": "x", "flag": 1}), True)
check("array_rejects_str", "tags 需要 array" in _validate_args(SCHEMA, {"to": "x", "tags": "a"}), True)
check("array_item_type", "tags[1] 需要 string" in
      _validate_args(SCHEMA, {"to": "x", "tags": ["a", 2]}), True)
check("enum_invalid", "mode 只能是 a / b" in
      _validate_args(SCHEMA, {"to": "x", "mode": "c"}), True)
check("nested_obj_type", "obj.x 需要 integer" in
      _validate_args(SCHEMA, {"to": "x", "obj": {"x": "bad"}}), True)
check("optional_none_ok", _validate_args(SCHEMA, {"to": "x", "n": None}), "")


# 执行器入口：真实工具 send_to（需要 L3）
class FakeBot:
    def __init__(self):
        self.calls = []

    async def send_text(self, target, content, scene, msg_id=None, msg_seq=1,
                        event_id=None, **kw):
        self.calls.append((target, content))
        return {"id": "x"}


db = TMP / "bot.db"
storage = Storage(db)
cfg = SimpleNamespace(db_path=db, temp_dir=TMP / "temp", tool_dir=TMP / "tool",
                      reply={}, data={"permissions": {"default_level": 5}})
bot = FakeBot()
ex = ToolExecutor(cfg, storage, None, bot)
ctx = {"session_id": "group:G1", "actor": {"openid": "u1", "name": "小明", "level": 5}}


async def main():
    r1 = await ex.execute("send_to", {"to": 123, "text": "hi"}, ctx)
    check("exec_wrong_type", (r1.get("ok"), "参数不合法" in (r1.get("error") or "")), (False, True))
    r2 = await ex.execute("send_to", {"to": "小明"}, ctx)
    check("exec_missing_required", (r2.get("ok"), "缺少必填参数 text" in (r2.get("error") or "")),
          (False, True))
    r3 = await ex.execute("send_to", ["x"], ctx)
    check("exec_non_dict", (r3.get("ok"), "必须是对象" in (r3.get("error") or "")), (False, True))
    check("invalid_never_runs_tool", bot.calls, [])

    # runner：模型给出非法 JSON 参数 → 记日志并按 {} 进执行器（缺必填 → 参数不合法，不崩）
    seen = []

    class StubExecutor:
        def schemas(self):
            return [{"type": "function", "function": {"name": "send_to"}}]

        async def execute(self, name, args, ctx):
            seen.append((name, args))
            return {"ok": False, "error": "stop"}

        async def send_text(self, ctx, content):
            return {"ok": True}

    class ScriptLLM:
        def __init__(self):
            self.n = 0

        def chat(self, history, tools, base_len=0, session=None):
            self.n += 1
            if self.n == 1:
                tc = SimpleNamespace(id="c1", function=SimpleNamespace(
                    name="send_to", arguments='{"to": "小明", 坏 JSON'))
                msg = SimpleNamespace(content="", tool_calls=[tc])
            elif self.n == 2:
                tc = SimpleNamespace(id="c2", function=SimpleNamespace(
                    name="send_to", arguments='["not", "object"]'))
                msg = SimpleNamespace(content="", tool_calls=[tc])
            else:
                msg = SimpleNamespace(content="好了", tool_calls=[])
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    await agent_loop(ScriptLLM(), StubExecutor(), [{"role": "user", "content": "hi"}],
                     {"session_id": "group:G1"})
    check("runner_invalid_json_to_empty_dict", seen, [("send_to", {}), ("send_to", {})])


asyncio.run(main())
storage.close()
print("FAIL" if FAIL else "ALL PASS", FAIL or "")
sys.exit(1 if FAIL else 0)