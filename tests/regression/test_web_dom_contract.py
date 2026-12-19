"""面板 DOM 契约：JS 里点名的每个 #id，页面上都得真的画得出来（离线静态检查）。

线上那句 `Cannot set properties of null (setting 'textContent')` 只有一个来源——
`qs("#x").textContent = ...` 里的 `#x` 在这个页面上不存在。这类错漏 Python 侧看不见，
只有打开浏览器才会炸，而且炸之前一切正常，所以把契约钉死在测试里：

1. 收集 index.html 里的全部 id；
2. JS 里每个 `#id` 选择器必须落在 ① index.html，或 ② 同一个文件自己产出的模板串里
   （模态框是运行时拼的，节点只存在于那个文件的模版字符串中）；
3. 拼出来的选择器（`#page-${name}`）不是契约，跳过；
4. `.textContent =` 的写入目标单独再查一遍——这正是线上报错对应的写法；
5. v4.0 删掉的 `#mem-session` 不许在任何 JS 里复活。
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "ggbot" / "web" / "static"
JS_DIR = STATIC / "js"

# 会返回节点、参数是选择器的那几个入口
SELECTOR_CALL = re.compile(
    r"""(?:qs|qsa|querySelector|querySelectorAll|closest)\(\s*(["'`])([^"'`]*)\1"""
)
# 模板串里凭空造出来的节点
TEMPLATE_ID = re.compile(r"""id=["']([A-Za-z][\w-]*)["']""")
# 直接对着 qs("#x") 写 textContent 的语句：线上报错就是这一行
TEXT_WRITE = re.compile(
    r"""qs\(\s*(["'])(#[^"']+)\1\s*\)\s*\.\s*textContent\s*="""
)


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


html = read(STATIC / "index.html")
html_ids = set(TEMPLATE_ID.findall(html))
assert html_ids, "index.html 里一个 id 都没解析出来，正则或文件结构变了"

js_files = sorted(JS_DIR.glob("*.js"))
assert js_files, "没找到前端脚本"

problems: list[str] = []
text_writes = 0
for f in js_files:
    src = read(f)
    # 这个文件自己会渲染出来的动态节点
    local_ids = set(TEMPLATE_ID.findall(src))

    for m in SELECTOR_CALL.finditer(src):
        sel = m.group(2).strip()
        if not sel.startswith("#"):
            continue  # .page / [data-path] 这类不是 id
        if "${" in sel:
            continue  # `#page-${name}`：拼出来的，不在契约里
        target = sel[1:].split()[0].split(",")[0]
        if target in html_ids or target in local_ids:
            continue
        problems.append(f"{f.name}:{line_of(src, m.start())} 引用了不存在的 #{target}")
        if target.endswith("-"):
            problems.append(f"    ↑ 看上去是没写完的模板选择器：{sel}")

    for m in TEXT_WRITE.finditer(src):
        text_writes += 1
        target = m.group(2)[1:].split()[0]
        if target in html_ids or target in local_ids:
            continue
        problems.append(
            f"{f.name}:{line_of(src, m.start())} 对不存在的 #{target} 写 textContent "
            f"（线上会抛 Cannot set properties of null）"
        )

assert not problems, "DOM 契约被破坏：\n" + "\n".join(problems)
print(f"index.html {len(html_ids)} 个静态 id · {len(js_files)} 个脚本 · "
      f"{text_writes} 处 qs(\"#x\").textContent 全部命中")

# v4.0 的全局台账：会话作用域筛选已删，别再有人把它加回来
assert "mem-session" not in html, "index.html 里又出现了 #mem-session"
for f in js_files:
    assert "mem-session" not in read(f), f"{f.name} 还在引用 v4.0 已删除的 #mem-session"
print("v4.0 删除的 #mem-session 无残留")

# 每个页面容器都在，且各页的渲染入口有对应节点（防止切页时对空节点写属性）
NAV_PAGES = ("dash", "sessions", "memory", "emojis", "settings",
             "persona", "permissions", "tools", "logs", "schedule")
for page in NAV_PAGES:
    assert f'id="page-{page}"' in html, f"缺少页面容器 #page-{page}"
assert 'id="page-context"' not in html, "上下文已并入记忆页，不能再留独立页面容器"

# 上下文是记忆页的第二个子视图
assert 'data-action="memory-tab" data-tab="context"' in html, "缺少「请求上下文」子视图按钮"
assert 'id="context-pane"' in html and 'data-ws="context"' in html, "缺少上下文子视图容器"
print("[PASS] page containers + memory subview")

# 视图模式契约：只有会话 / 日程 / 记忆里的上下文保留分栏；其余页面都是单页铺开
import re as _re  # noqa: E402

SPLIT_PAGES = {"sessions", "schedule"}
FLAT_PAGES = ("dash", "logs", "emojis", "persona", "settings", "permissions", "tools")
for page in FLAT_PAGES:
    m = _re.search(rf'<section id="page-{page}".*?</section>', html, _re.S)
    assert m, f"找不到 #page-{page}"
    assert "master-detail" not in m.group(0), f"{page} 仍是分栏工作区，应该单页铺开"
for page in SPLIT_PAGES:
    m = _re.search(rf'<section id="page-{page}".*?</section>', html, _re.S)
    assert f'data-ws="{page}"' in m.group(0), f"{page} 应保留列表 + 详情分栏"
mem = _re.search(r'<section id="page-memory".*?</section>', html, _re.S).group(0)
mem_pane = mem[mem.index('id="memory-pane"'):mem.index('id="context-pane"')]
assert "master-detail" not in mem_pane, "长期记忆应是单页台账，不再分栏"
assert 'class="master-detail" data-ws="context"' in mem, "请求上下文应保留列表 + 详情分栏"
for gone in ("dash-index", "settings-index", "persona-index", "memory-detail",
             "emoji-detail", "actor-detail", "tool-detail", "log-detail"):
    assert f'id="{gone}"' not in html, f"旧详情面板 #{gone} 还在页面里"
print("[PASS] per-page view modes: flat pages + split pages")
print("[PASS] web_dom_contract")
