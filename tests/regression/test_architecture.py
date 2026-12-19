"""架构守卫：分层依赖方向、禁止反向引用、模块行数上限。

分层约定（详见 docs/architecture.md）：
- util / paths：最底层纯工具，不依赖任何业务层
- core：领域与基础设施（配置、存储、权限、出站、presence），只依赖 core/util/prompts/paths
- llm：模型客户端、prompts、记忆子系统，可依赖 core 的纯数据与 util，不依赖 web/qq/tool/presence
- qq / web：入口适配层，可依赖 core/llm/util，不反向依赖 tool（日程通过 Panel 拿）或彼此
- tool：插件层，只通过 tool.base 与注入的 runtime 访问 core/llm

运行本测试可同时发现：谁偷偷从 core 导入 tool、谁把 util 拖进 core、哪个文件又长成上帝类（>500 行）。
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

MAX_LINES = 500

FORBIDDEN = {
    "ggbot.core": ("tool", "ggbot.web", "ggbot.qq", "ggbot.llm"),
    "ggbot.llm": ("tool", "ggbot.web", "ggbot.qq", "ggbot.core.presence"),
    "ggbot.util": ("ggbot.core", "ggbot.llm", "ggbot.web", "ggbot.qq", "tool"),
    "ggbot.qq": ("tool", "ggbot.web"),
    "ggbot.web": ("ggbot.qq",),
}


def production_files() -> list[Path]:
    files = []
    for base in (ROOT / "ggbot", ROOT / "tool"):
        for p in sorted(base.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            files.append(p)
    files.append(ROOT / "main.py")
    return files


def module_name(path: Path) -> str:
    rel = path.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
        elif isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
    return {name for name in out if name.startswith(("ggbot", "tool"))}


def main():
    files = production_files()
    violations = []
    longest = (0, "")
    for path in files:
        lines = len(path.read_text(encoding="utf-8").splitlines())
        if lines > longest[0]:
            longest = (lines, str(path.relative_to(ROOT)))
        assert lines <= MAX_LINES, (
            f"{path.relative_to(ROOT)} 有 {lines} 行，超过 {MAX_LINES} 行上限；按职责拆模块，别再堆上帝类")
        mod = module_name(path)
        for layer, banned in FORBIDDEN.items():
            if mod.startswith(layer):
                hits = sorted(d for d in imports_of(path) if d.startswith(banned))
                if hits:
                    violations.append(f"{path.relative_to(ROOT)} -> {hits}")
    assert not violations, "分层依赖越界:\n  " + "\n  ".join(violations)
    print(f"[PASS] 分层依赖无越界（{len(files)} 个模块，方向清晰）")
    print(f"[PASS] 单文件行数上限 {MAX_LINES}，当前最长 {longest[1]}（{longest[0]} 行）")


if __name__ == "__main__":
    main()