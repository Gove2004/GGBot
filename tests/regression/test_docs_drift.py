"""文档漂移守卫：现状文档不得再出现已移除页面/旧版本号/旧默认值的残留。

写作时的版本号必须等于 `ggbot.__version__`；已下线的「上下文」页、旧频控默认值、
旧记忆措辞等关键词只允许留在设计稿（ai-system-v5 / schedule-module-design）或
历史台账（MEMORY/REVIEW）里，现状文档出现即失败。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot import __version__  # noqa: E402

CURRENT_DOCS = [
    ROOT / "README.md",
    ROOT / "docs" / "index.md",
    ROOT / "docs" / "architecture.md",
    ROOT / "docs" / "web-panel.md",
    ROOT / "docs" / "development.md",
    ROOT / "docs" / "ops.md",
    ROOT / "docs" / "reference.md",
    ROOT / "docs" / "quickstart.md",
    ROOT / "docs" / "troubleshooting.md",
    ROOT / "docs" / "tool-development.md",
]

FORBIDDEN = [
    "/api/page/context",
    "context.js",
    "十一个",
    "十一页",
    "11 页",
    "实时上下文",
    "22 个经典",
    "6 次/分钟",
    "6 轮/分钟",
    "不再按来源会话隔离",
    "遗忘合并",
    "或到期",
    "`tasks` 默认",
]

failures = []
for doc in CURRENT_DOCS:
    text = doc.read_text(encoding="utf-8")
    rel = doc.relative_to(ROOT).as_posix()
    for word in FORBIDDEN:
        if word in text:
            failures.append(f"{rel} 仍残留已移除口径: {word!r}")
    if "12." in text:
        # 只在出现「写作时为 **12.x**」这类版本声明时核对，不误伤启动示例 v12.24
        for m in re.finditer(r"写作时为 \*{0,2}(\d+\.\d+)\*{0,2}", text):
            if m.group(1) != __version__:
                failures.append(f"{rel} 写作时版本 {m.group(1)} != __version__ {__version__}")
    if doc.name == "README.md" and f"**{__version__}**" not in text:
        failures.append(f"README 当前版本未同步为 {__version__}")

# 页数与脚本数与磁盘/页面表一致
html = (ROOT / "ggbot" / "web" / "static" / "index.html").read_text(encoding="utf-8")
sections = len(re.findall(r'<section id="page-', html))
scripts = len(re.findall(r'<script src="/static/js/', html))
panel_doc = (ROOT / "docs" / "web-panel.md").read_text(encoding="utf-8")
assert sections == 10, f"侧栏 section 数应为 10，实际 {sections}"
assert scripts == 21, f"前端脚本数应为 21，实际 {scripts}"
assert "十个侧栏页面" in panel_doc and "js/` 21 个经典脚本" in panel_doc

if failures:
    for f in failures:
        print("[FAIL]", f)
    raise SystemExit(1)
print(f"[PASS] 现状文档无残留口径，版本 {__version__}，{sections} 页 / {scripts} 脚本")