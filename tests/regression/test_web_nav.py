"""侧栏分组的结构契约（离线可查，不需要浏览器）。

分组重排后「哪一页属于哪一组」只写在 index.html 一处，组名同时是 `.nav-label` 的可见文字和
`nav-group` 的 aria-label。这条线一松动，面板不会报错，只会悄悄变成一个说不清自己在哪的导航：
新页面漏挂组、组名和 aria-label 不一致、收起侧栏后连可访问名都没了。所以钉死五件事：

1. 四组、十项，组名与归属固定（现场 / 对话 / 知识 / 配置）；
2. 每个 `data-page` 都有对应的 section、PAGE_META 标题和 PAGE_RENDER 里的渲染入口；
3. 可见组名 == aria-label，两者不许各说各话；
4. 默认只有仪表盘高亮，且高亮项带 `aria-current="page"`（切换由 nav.js 同步）；
5. 收起态藏的是文字的形状，不是文字本身——`display:none` 会把按钮的可访问名一起删掉。
"""

import io
import re
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "ggbot" / "web" / "static"

GROUPS = {
    "现场": ["dash", "logs"],
    "对话": ["sessions", "schedule"],
    "知识": ["memory", "emojis", "persona"],
    "配置": ["settings", "permissions", "tools"],
}


def read(p):
    return io.open(p, encoding="utf-8").read()


class NavParser(HTMLParser):
    """只收 side-nav 这一棵子树：组（可见名 + aria-label）和组里的按钮（页面 + 文字 + aria-current）。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_nav = False
        self.nav_label = None
        self.groups = []
        self.items = []
        self.slot = None          # ('label', group) | ('text', item)
        self._buf = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if tag == "nav":
            if "side-nav" in cls:
                self.in_nav = True
                self.nav_label = a.get("aria-label")
            return
        if not self.in_nav:
            return
        if tag == "div" and "nav-label" in cls:
            self.slot, self._buf = "label", []
        elif tag == "div" and "nav-group" in cls:
            self.groups.append({"aria": a.get("aria-label"), "role": a.get("role"), "label": None})
        elif tag == "button" and "nav-item" in cls:
            self.items.append({"page": a.get("data-page"), "text": None,
                               "aria_current": a.get("aria-current"),
                               "active": "active" in cls})
            self.slot, self._buf = "text", []

    def handle_data(self, data):
        if self.slot:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if not self.in_nav:
            return
        if tag == "nav":
            self.in_nav = False
        elif tag == "div" and self.slot == "label":
            self.groups[-1]["label"] = "".join(self._buf).strip()
            self.slot = None
        elif tag == "button" and self.slot == "text":
            self.items[-1]["text"] = "".join(self._buf).strip()
            self.slot = None


html = read(STATIC / "index.html")
nav = NavParser()
nav.feed(html)

items = nav.items
assert len(items) == 10, f"侧栏应有 10 项（上下文并入记忆），实得 {len(items)}"
assert len(nav.groups) == 4, f"侧栏应有 4 组，实得 {len(nav.groups)}"
assert nav.nav_label, "side-nav 没有 aria-label，读屏听不出这坨按钮是导航"

# 1) 组名与归属
names = [g["label"] for g in nav.groups]
assert names == list(GROUPS), f"分组顺序或组名变了：{names} ≠ {list(GROUPS)}"
for g in nav.groups:
    assert g["role"] == "group", f"组「{g['label']}」没有 role=group，读屏不会念组名"
    assert g["aria"] == g["label"], f"组「{g['label']}」的 aria-label 是 {g['aria']}，和可见文字不一致"

# 组与项在文档里是嵌套的，按出现顺序切：每组的大小就是它该装的页数
group_pages = []
idx = 0
for g in nav.groups:
    n = len(GROUPS[g["label"]])
    group_pages.append([i["page"] for i in items[idx:idx + n]])
    idx += n
assert idx == 10, "组里数出来的项和对不上，导航结构被改坏了"
for g, pages in zip(nav.groups, group_pages):
    assert pages == GROUPS[g["label"]], f"组「{g['label']}」装的是 {pages}，应为 {GROUPS[g['label']]}"
print(f"分组：{len(nav.groups)} 组 {len(items)} 项 → " +
      " / ".join(f"{g['label']}({len(p)})" for g, p in zip(nav.groups, group_pages)))

# 每项要有可读文字，且整份 HTML 只出现一次这一页
for it in items:
    assert it["text"], f"{it['page']} 的按钮没有文字"
    assert f'data-page="{it["page"]}"' in html
assert html.count('class="nav-item') == 10, "nav-item 计数和解析结果对不上"
pages = [i["page"] for i in items]
assert len(set(pages)) == 10, f"有页面挂了两处：{pages}"
for p in pages:
    assert f'id="page-{p}"' in html, f"{p} 有按钮但没有 #page-{p} 容器"

# 2) PAGE_META 与 switchPage
util = read(STATIC / "js" / "util.js")
meta_block = util[util.index("const PAGE_META"):util.index("};", util.index("const PAGE_META"))]
meta = re.findall(r'^\s{2}(\w+): "', meta_block, re.M)
assert sorted(meta) == sorted(pages), f"PAGE_META 和侧栏不是同一批页面：{set(meta) ^ set(pages)}"
assert meta == pages, f"PAGE_META 的顺序没跟着侧栏走：{meta}"

navjs = read(STATIC / "js" / "nav.js")
assert "reloadPage(name)" in navjs, "switchPage 不取数，切过去就是一张空页"
# 取数不再分支：每页的渲染入口都在 refresh.js 的 PAGE_RENDER 里，侧栏有的页必须都画得出来
refresh = read(STATIC / "js" / "refresh.js")
render_block = refresh[refresh.index("const PAGE_RENDER"):refresh.index("};", refresh.index("const PAGE_RENDER"))]
rendered = re.findall(r"^\s{2}(\w+): \(d\)", render_block, re.M)
assert sorted(rendered) == sorted(pages + ["context"]), \
    f"PAGE_RENDER 应覆盖侧栏页面 + 记忆里的上下文子视图：{set(rendered) ^ set(pages + ['context'])}"

# 3) 默认高亮
actives = [i for i in items if i["active"]]
assert len(actives) == 1 and actives[0]["page"] == "dash", "默认高亮应当只有仪表盘"
assert actives[0]["aria_current"] == "page", "高亮项没带 aria-current，读屏不知道自己在哪一页"
assert 'n.setAttribute("aria-current", "page")' in navjs and 'n.removeAttribute("aria-current")' in navjs, \
    "switchPage 没有同步 aria-current"
assert sum(1 for i in items if i["aria_current"]) == 1, "只该有一项初始带 aria-current"

# 4) 收起态：藏形状，不藏名字
resp = read(STATIC / "css" / "responsive.css")
rail_head = "@media (min-width: 901px) {"
assert rail_head in resp, "桌面收起态的媒体查询不见了"
rail = resp[resp.index(rail_head):resp.index("\n}", resp.index(rail_head))]
assert ".app.rail .nav-item > span" in rail, "收起态没有处理导航文字"
span_rule = rail[rail.index(".app.rail .nav-item > span"):]
span_rule = span_rule[:span_rule.index("}") + 1]
assert "display: none" not in span_rule, "收起态用 display:none 藏文字，按钮的可访问名会一起消失"
assert "clip-path" in span_rule and "position: absolute" in span_rule, "收起态的文字不是 sr-only 写法"
assert ".app.rail .nav-label { display: none; }" in rail, "收起态应当藏住组名（组名靠 aria-label 保住）"
print("收起态：组名靠 aria-label 保住，文字走 sr-only 不丢可访问名")

# 5) 主题切换按钮在侧栏之外，不受分组重排影响
assert 'data-action="toggle-theme"' in html
print("[PASS] web_nav")
