"""模块引用不许指向已经不存在的 tool 路径。

改分类目录或工具名时，最容易漏的就是"只在一处出现的懒导入"——main.py 起日程巡检循环
那行就是这种：本地全量测试没有一个用例真跑 main.py，所以线上 systemd 直接崩溃循环。
这里静态扫全部 Python 源文件，把每条 tool.* 导入落到磁盘上核一遍。
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

ROOT = Path(__file__).resolve().parents[2]
CATEGORIES = {"core", "memory", "media", "emoji", "life", "schedule", "kvdb", "web", "email",
              "admin", "base", "__init__", "_engine"}
RETIRED = ("tool.remind", "tool.remind.remind", "tool.mail", "tool.fs", "tool.media.emoji", "tool.media.sticker",
           "tool.memory.context", "tool.chat", "tool.knowledge", "tool.send_text",
           "tool.task", "tool.task.task", "tool.task._rule",
           "tool.schedule._engine", "tool.schedule._rule")
IMPORT_RE = re.compile(r"^\s*(?:from\s+(tool(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s+import|"
                       r"import\s+(tool(?:\.[A-Za-z_][A-Za-z0-9_]*)*))", re.MULTILINE)


def py_sources():
    for base in (ROOT / "ggbot", ROOT / "tool"):
        for p in sorted(base.rglob("*.py")):
            if "__pycache__" not in p.parts:
                yield p
    for name in ("main.py", "ggbot_cli.py"):
        p = ROOT / name
        if p.is_file():
            yield p


def module_file(dotted: str) -> Path:
    parts = dotted.split(".")
    return ROOT.joinpath(*parts)


def main():
    hits = 0
    for f in py_sources():
        text = f.read_text(encoding="utf-8")
        for m in IMPORT_RE.finditer(text):
            dotted = m.group(1) or m.group(2)
            hits += 1
            path = module_file(dotted)
            assert path.with_suffix(".py").is_file() or (path / "__init__.py").is_file(), \
                f"{f.relative_to(ROOT)} 导入了不存在的模块: {dotted}"
            head = dotted.split(".")[1] if "." in dotted else ""
            if head:  # `from tool import base` 这种只到包一层的，分类名在下一段
                assert head in CATEGORIES, f"{f.relative_to(ROOT)} 引用的分类已不存在: {dotted}"
        for dead in RETIRED:
            assert dead not in text, f"{f.relative_to(ROOT)} 还在引用已下线的 {dead}"
    assert hits >= 8, hits  # 一条都没扫到说明正则或文件清单坏了
    print("[PASS] module_refs", f"检查 {hits} 条 tool.* 导入，全部落得到文件")

    # 数据目录跟着分类走：凡声明了 data_name 的，tool/ 下必须真有一层（搬目录时漏了对应工具就"未启用"）。
    # 没声明的用工具名自己当键（silence/time/memory_*），这类是 config-less 的，磁盘上本来就没有目录。
    from types import SimpleNamespace
    from ggbot.core.storage import Storage
    from tool.base import ToolRegistry, ToolRuntime

    st = Storage(":memory:")
    cfg = SimpleNamespace(db_path=ROOT / "db" / "config.json", temp_dir=ROOT / "temp",
                          tool_dir=ROOT / "tool", reply={},
                          life={"enabled": True})
    reg = ToolRegistry(ToolRuntime(cfg, st, memory=None, bot=None))
    tools = list(reg.tools.values())
    assert len(tools) == 23, [t.name for t in tools]
    for t in tools:
        assert t.category in CATEGORIES - {"base", "__init__"}, (t.name, t.category)
        if t.data_name:
            assert (ROOT / "tool" / t.data_name).is_dir(), f"{t.name} 的数据目录不存在: tool/{t.data_name}"
    print("[PASS] tool_data_dirs", f"{len(tools)} 个工具的分类与数据目录都在位")

    st.close()


if __name__ == "__main__":
    main()
