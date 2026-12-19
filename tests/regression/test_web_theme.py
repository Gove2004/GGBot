"""面板双主题的令牌契约（离线可查，不需要浏览器）。

主题重做后，颜色只剩一个来源：`base.css` 的 `:root` 定暗色，`[data-theme="light"]` 覆盖同一批令牌。
这条线一旦被破坏，浅色就会「半深半浅」——有些元素跟着覆盖走、有些还吃暗色字面量。所以钉死五件事：

1. base.css 之外不许有硬编码颜色（mask-image 的 #000 是遮罩形状，不是颜色，放行）；
2. 每个 `var(--x)` 都在 base.css 里声明过，不许有拼错名的令牌；
3. 暗色里定义的颜色令牌，浅色必须覆盖——除非它的值只由信号通道派生（`rgba(var(--*-ch), a)`，通道一变它自己就变）；
4. 浅色的信号通道必须比暗色更暗，且满足 4.5:1（做字色）+ 白色字 4.5:1（做主按钮实底）；
5. 小字压在同色淡底和日志暗格上时也要 4.5:1——通道那批值只够当底，字必须走 `--ink-*`。

另外钉住主题的加载位置：theme.js 必须在 `<head>` 里、样式表之后——CSP 不许内联脚本，
而正文画完再翻色就是每次刷新先黑一下。
"""

import io
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CSS = ROOT / "ggbot" / "web" / "static" / "css"
JS = ROOT / "ggbot" / "web" / "static" / "js"
INDEX = ROOT / "ggbot" / "web" / "static" / "index.html"

CHANNELS = ("live", "info", "violet", "amber", "rose", "idle", "teal")


def read(p):
    return io.open(p, encoding="utf-8").read()


def block(css, head):
    i = css.index(head)
    j = css.index("\n}", i)
    return css[i:j]


def tokens(b):
    return {m.group(1): m.group(2).strip()
            for m in re.finditer(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", b)}


def srgb(v):
    v /= 255.0
    return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4


def lum(rgb):
    r, g, b = rgb
    return 0.2126 * srgb(r) + 0.7152 * srgb(g) + 0.0722 * srgb(b)


def ratio(a, b):
    la, lb = lum(a), lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def hexrgb(v):
    v = v.strip().lstrip("#")
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))


def chrgb(v):
    return tuple(int(x) for x in v.split(","))


base = read(CSS / "base.css")
dark = tokens(block(base, ":root {"))
light = tokens(block(base, ':root[data-theme="light"] {'))

# 0) 字号：界面不设小字档，最小字号 14px，正文 15px
fs = [int(dark[f"--fs-{i}"].rstrip("px")) for i in range(1, 10)]
assert min(fs) >= 14, f"字号阶梯里还有小字：{fs}"
assert not re.search(r"^\.small\s*\{", base, re.M), "base.css 还在定义缩小字号的 .small 工具类"
print(f"字号：最小 {min(fs)}px，最大 {max(fs)}px")

# 1) 颜色只准写在 base.css
LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\(\s*[0-9.]|hsla?\(")
stray = []
for f in sorted(CSS.glob("*.css")):
    if f.name == "base.css":
        continue
    for n, line in enumerate(io.open(f, encoding="utf-8"), 1):
        for m in LITERAL.finditer(line):
            if "mask-image" in line:      # 遮罩形状用的 #000，不是颜色
                continue
            stray.append(f"{f.name}:{n} {m.group(0)}")
assert not stray, "base.css 之外还有硬编码颜色：\n" + "\n".join(stray)
print("颜色字面量：只在 base.css")

# 2) 令牌名全部有声明（`--cat` 这类按分类赋值的局部变量也算声明过）
used, declared = set(), set()
for f in sorted(CSS.glob("*.css")):
    t = read(f)
    used |= set(re.findall(r"var\((--[a-z0-9-]+)", t))
    declared |= set(re.findall(r"(--[a-z0-9-]+)\s*:", t))
undeclared = sorted(used - declared)
assert not undeclared, f"用了没声明的令牌：{undeclared}"
dangling = sorted(used - set(dark) - {"--cat"})
assert not dangling, f"引用了 :root 里没有的令牌（漏了浅色覆盖也一样）：{dangling}"
print(f"令牌：{len(dark)} 个 :root 声明 / {len(used)} 个引用，无悬空")

# 3) 浅色覆盖：只由信号通道派生的可以豁免（通道一变，淡底和主色自己跟着变）
COLORISH = re.compile(r"#[0-9a-fA-F]{3}|\brgba?\(|gradient\(|url\(")
by_channel = re.compile(r"rgba?\(\s*var\(--[a-z-]+-ch\)[^)]*\)")
missing = []
for name, val in dark.items():
    if not COLORISH.search(val):
        continue
    if "#" not in val and not COLORISH.search(by_channel.sub("", val)):
        continue
    if name not in light:
        missing.append(name)
assert not missing, f"浅色主题漏了这些令牌：{missing}"
print(f"浅色覆盖：{len([n for n, v in dark.items() if COLORISH.search(v)])} 个颜色令牌全部就位")

# 4) 浅色的信号色更暗，并且过对比度线
for ch in CHANNELS:
    d, l = dark[f"--{ch}-ch"], light[f"--{ch}-ch"]
    dv = tuple(int(x) for x in d.split(","))
    lv = tuple(int(x) for x in l.split(","))
    assert lum(lv) < lum(dv), f"--{ch}-ch：浅色比暗色还亮（{d} → {l}）"
print("信号通道：浅色七条全部比暗色更暗")

# 浅色的底色和实底：主色当字色要 4.5:1，主按钮上的白字也要 4.5:1
lbg = hexrgb(light["--bg"])
llp = hexrgb(light["--panel-2"])
live = chrgb(light["--live-ch"])
for name, bg in (("--bg", lbg), ("--panel-2", llp)):
    r = ratio(live, bg)
    assert r >= 4.5, f"浅色 --live 落在 {name} 只有 {r:.2f}:1"
    wr = ratio((255, 255, 255), live)
    assert wr >= 4.5, f"白字落在浅色 --live 实底只有 {wr:.2f}:1"
print(f"浅色对比度：--live 当字色 {ratio(live, lbg):.2f}:1，白字压其实底 {ratio((255, 255, 255), live):.2f}:1")

for tok in ("--faint", "--muted", "--ink-off", "--ink-live", "--ink-info", "--ink-amber", "--ink-rose"):
    r = min(ratio(hexrgb(light[tok]), lbg), ratio(hexrgb(light[tok]), llp))
    assert r >= 4.5, f"浅色 {tok} 最低只有 {r:.2f}:1"
print("浅色墨色阶梯：faint / muted / ink-* 全部 ≥4.5:1")


# 5) 上面只测了「字压在平面上」。真正出错的是字压在同色淡底上：级别小牌、群聊标签、
#    危险按钮、日志时间戳都多了一层 rgba(通道, .1) 或 --console-bg，底一变字就掉一档。
#    所以这批线按实际表面算——卡片、页面底、日志暗格（暗格按 panel-solid / panel-2 两种底各铺一次），
#    两个主题都要过 4.5:1。这条是浏览器里逐页量出来的那批 miss 的离线替身。
def color(v):
    v = v.strip()
    if v.startswith("#"):
        return hexrgb(v), 1.0
    n = [float(x) for x in re.findall(r"[\d.]+", v)]
    return tuple(int(n[i]) for i in range(3)), (n[3] if len(n) > 3 else 1.0)


def over(fg, bg, a):
    return tuple(round(f * a + b * (1 - a)) for f, b in zip(fg, bg))


def surfaces(th):
    """这批小字实际会压到的表面：页面底、卡片、面板，以及铺在两种底色上的日志暗格。"""
    solid, p2, bg = hexrgb(th["--panel-solid"]), hexrgb(th["--panel-2"]), hexrgb(th["--bg"])
    con, alpha = color(th["--console-bg"])
    return [("bg", bg), ("panel-solid", solid), ("panel-2", p2),
            ("console/solid", over(con, solid, alpha)), ("console/p2", over(con, p2, alpha))]


TINT = 0.10                     # 淡底最厚的一档：小牌 .09~.1、标签 .08、危险按钮 .07
CHIPS = (("live", "--ink-live"), ("info", "--ink-info"), ("violet", "--ink-violet"),
         ("amber", "--ink-amber"), ("rose", "--ink-rose"), ("idle", "--ink-off"))
worst = None
for th, label in ((dark, "暗色"), (light, "浅色")):
    srf = surfaces(th)
    for ch, tok in CHIPS:
        ink, _ = color(th[tok])
        tint = chrgb(th[f"--{ch}-ch"])
        for sname, s in srf:
            cand = (f"{label} {tok} 压在 --{ch}-ch 淡底 / {sname}", ratio(ink, over(tint, s, TINT)))
            worst = cand if worst is None or cand[1] < worst[1] else worst
    for tok in ("--faint", "--muted"):     # 时间戳这类小字直接压在暗格上，没有淡底垫
        ink, _ = color(th[tok])
        for sname, s in srf:
            cand = (f"{label} {tok} 直接压在 {sname}", ratio(ink, s))
            worst = cand if worst is None or cand[1] < worst[1] else worst
assert worst[1] >= 4.5, f"淡底/暗格上的小字最低只剩 {worst[1]:.2f}:1（{worst[0]}）——通道当底时，字必须走 --ink-*"
print(f"淡底与暗格上的小字：两主题最差 {worst[1]:.2f}:1（{worst[0]}）")

# 主题脚本的位置：head 内、样式表之后、body 之前；body 那批脚本里不能再出现一次
html = read(INDEX)
head = html[:html.index("</head>")]
assert '<meta name="color-scheme" content="dark light">' in head, head
first_css = head.index('<link rel="stylesheet"')
theme_at = head.index('src="/static/js/theme.js"')
assert theme_at > first_css, "theme.js 排在样式表之前，翻色时读不到令牌"
assert 'src="/static/js/theme.js"' not in html[html.index("</head>"):], "theme.js 被挪进了 body，会先闪一帧"
theme_js = read(JS / "theme.js")
assert not re.search(r"#[0-9a-fA-F]{3,6}\b", theme_js), "theme.js 里不该再抄一份颜色"
assert "prefers-color-scheme" in theme_js and "ggbot.theme" in theme_js
assert 'data-action="toggle-theme"' in html and 'case "toggle-theme"' in read(JS / "events.js")
print("主题脚本：head 内抢先执行，切换按钮已接线")
print("[PASS] web_theme")
