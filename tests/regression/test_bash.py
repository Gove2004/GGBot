"""bash 工具的回归：归属等级闸门、真跑命令、超时杀进程、输出截断与密钥脱敏（离线，不碰 QQ）。

这是一条能在宿主机上执行命令的路，所以盯的重点是边界而不是功能：
- L5 才放行，L2/L4 在执行期被拒（schema 照样下发，和 admin_manage 同一口径）；
- 超时不会把调用方挂住，也不会留下野进程；
- 输出里的真实密钥值变成 ***（输出会进上下文、可能进正文与日志）；
- 截断不去空白：命令输出的缩进与换行本身可能就是要看的东西。
"""

import asyncio
import atexit
import json
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.auth import LEVEL_MAX
from ggbot.core.config import BASE_DIR
from ggbot.core.storage import Storage
from tool import ToolExecutor
from tool.core import bash as bash_mod

ROOT = Path(__file__).resolve().parent / "_bash_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)

SECRET = "sk-unit-test-secret-value"
TOOL_SECRET = "smtp-unit-test-auth-code"

storage = Storage(ROOT / "ggbot.db")
cfg = SimpleNamespace(
    db_path=ROOT / "ggbot.db",
    temp_dir=ROOT / "temp",
    tool_dir=ROOT / "tool",
    reply={},
    data={"llm": {"api_key": SECRET}, "permissions": {"default_level": 2, "owners": []}},
)
ex = ToolExecutor(cfg, storage, None, None)
tool = ex.registry.tools["bash"]
SID = storage.get_or_create_session("group:G_bash", "group")

# 一个 toolset 配置里也放一个密钥：脱敏要同时覆盖主配置与各 tool/config.json
(TOOL_DIR := ROOT / "tool" / "email").mkdir(parents=True, exist_ok=True)
(TOOL_DIR / "config.json").write_text(json.dumps({"auth_code": TOOL_SECRET}), encoding="utf-8")


def ctx(level=LEVEL_MAX):
    return {"session_id": SID, "actor": {"openid": "u_owner", "name": "主人", "level": level}}


def configure(**over):
    ex.rt.save_config("core", {**bash_mod.DEFAULT_CONFIG, **over})


async def run(command, level=LEVEL_MAX):
    return await tool.run({"command": command}, ctx(level))


async def test_level_gate():
    assert tool.name == "bash" and tool.category == "core", (tool.name, tool.category)
    assert tool.min_level == LEVEL_MAX == 5 and tool.required_level() == LEVEL_MAX
    assert "bash" in [s["function"]["name"] for s in ex.schemas()], "门槛不裁剪下发列表"
    for level in (0, 1, 2, 3, 4):
        r = await ex.execute("bash", {"command": "echo 不该跑"}, ctx(level))
        assert not r["ok"] and "权限不足" in r["error"], (level, r)
    r = await ex.execute("bash", {"command": "echo 归属等级放行"}, ctx(LEVEL_MAX))
    assert r["ok"] and "归属等级放行" in r["stdout"], r
    print("OK: 只有归属等级（L5）跑得动，别人在执行期被拒")


async def test_runs_and_exit_code():
    r = await run("echo hello")
    assert r["ok"] and r["exit_code"] == 0 and r["stdout"] == "hello\n", r
    assert r["cwd"] == str(BASE_DIR), r
    # 默认工作目录就是项目根：看得到 main.py
    assert (await run("ls main.py"))["ok"], "默认 cwd 应是项目根目录"
    r = await run("echo oops >&2; exit 3")
    assert not r["ok"] and r["exit_code"] == 3 and "oops" in r["stderr"], r
    # 空白不许被吃掉
    r = await run("printf '  a\\n\\n'")
    assert r["stdout"] == "  a\n\n", repr(r["stdout"])
    assert not (await run(""))["ok"]
    assert not (await run("   "))["ok"]
    print("OK: 退出码、stderr、工作目录与输出空白都如实带回")


async def test_work_dir():
    wd = ROOT / "wd"
    wd.mkdir()
    (wd / "marker.txt").write_text("在指定目录里", encoding="utf-8")
    configure(work_dir=str(wd))
    r = await run("cat marker.txt")
    assert r["ok"] and r["stdout"] == "在指定目录里" and r["cwd"] == str(wd), r
    configure(work_dir=str(ROOT / "不存在"))
    r = await run("pwd")
    assert not r["ok"] and "工作目录不存在" in r["error"], r
    configure()
    print("OK: work_dir 可配，配错了明确报错")


async def test_timeout():
    configure(timeout_sec=1)
    t0 = time.monotonic()
    r = await run("sleep 30")
    elapsed = time.monotonic() - t0
    assert r["timed_out"] and not r["ok"], r
    assert "超时" in r["error"] and "进程树" in r["error"], r
    assert elapsed < 10, f"超时应立刻收手，实际等了 {elapsed:.1f}s"
    configure()
    print("OK: 超时杀掉进程并按时返回")


async def test_output_cap():
    configure(max_output_chars=200)
    r = await run("printf 'x%.0s' $(seq 1 1000)")
    assert r["ok"] and len(r["stdout"]) <= 200 and r["stdout"].endswith("…"), (len(r["stdout"]), r)
    configure()
    print("OK: 输出超上限就截断并显式补省略号")


async def test_secret_masking():
    r = await run(f"echo {SECRET} {TOOL_SECRET}")
    assert r["ok"], r
    assert SECRET not in r["stdout"] and TOOL_SECRET not in r["stdout"], r
    assert r["stdout"].count("***") == 2, r
    # 主配置与 toolset 配置之外还有嵌套结构（列表里的字典也要走到）
    cfg.data["memory"] = {"items": [{"password": "nested-secret-value"}]}
    r = await run("echo nested-secret-value")
    assert "nested-secret-value" not in r["stdout"] and "***" in r["stdout"], r
    cfg.data["memory"] = {}
    # 短值不当密钥：否则正常输出会被打得面目全非
    cfg.data["web"] = {"token": "ab"}
    r = await run("echo ab")
    assert r["stdout"].strip() == "ab", r
    cfg.data["web"] = {}
    print("OK: 输出里的真实密钥值替换成 ***，短值不误伤")


async def test_no_bash():
    # 现在 bash 的解析会绕开 PATH 里的 WSL、直接找 Git for Windows，
    # 只把 shutil.which 打空已经模拟不了「这台机器没有 bash」；直接换掉解析函数。
    real = bash_mod._find_bash
    bash_mod._find_bash = lambda: (None, "这台机器上找不到 bash")
    try:
        r = await run("echo hi")
        assert not r["ok"] and "找不到 bash" in r["error"], r
    finally:
        bash_mod._find_bash = real
    print("OK: 机器上没有 bash 时明确报错")


async def test_schema_and_config():
    assert tool.data_name == "core" and tool.default_config == bash_mod.DEFAULT_CONFIG
    assert tool.config["enabled"] is True
    params = tool.parameters["properties"]
    assert set(params) == {"command"} and tool.parameters["required"] == ["command"]
    assert (ROOT / "tool" / "core" / "config.json").is_file(), "配置落在 tool/core/，与分类目录同住"
    print("OK: schema 与配置目录口径")


asyncio.run(test_level_gate())
asyncio.run(test_runs_and_exit_code())
asyncio.run(test_work_dir())
asyncio.run(test_timeout())
asyncio.run(test_output_cap())
asyncio.run(test_secret_masking())
asyncio.run(test_no_bash())
asyncio.run(test_schema_and_config())
storage.close()
print("ALL PASS")