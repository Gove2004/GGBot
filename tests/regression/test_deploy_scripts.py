"""回归：部署脚本（unit 渲染 / 探活口径 / rsync 同步清单 / 依赖探测一致性）。

跑法：python tests/run_regression.py 或 PYTHONPATH=. .venv/Scripts/python.exe tests/regression/test_deploy_scripts.py
"""
import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from ggbot.util.shell import find_bash  # noqa: E402

# 用项目同一套解析：Windows 上 PATH 里的 bash 常是 WSL，它看不懂 D:/ 这样的项目路径
BASH = find_bash()[0] or shutil.which("bash")
if not BASH:
    print("[FAIL] 找不到 bash，无法校验部署脚本")
    raise SystemExit(1)


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        raise SystemExit(1)


def sh(code, cwd=ROOT, env=None):
    return subprocess.run([BASH, "-c", code], cwd=str(cwd), env=env,
                          capture_output=True, text=True, encoding="utf-8")


# ---------- 1. 语法 ----------
shell_files = sorted((ROOT / "deploy").glob("*.sh")) + [ROOT / "start_linux.sh", ROOT / "start_mac.command"]
for p in shell_files:
    r = sh(f'bash -n "{p.as_posix()}"')
    check(f"bash -n {p.relative_to(ROOT)}", r.returncode == 0, r.stderr.strip())

# 换行：CRLF 会让服务器上的 shell 把 \r 当命令的一部分，同步清单里会让每条规则都匹配不上
for rel in ["deploy/service.sh", "deploy/deploy_server.sh", "deploy/install_service.sh",
            "deploy/rsync-filter.txt", "start_linux.sh", "start_mac.command"]:
    check(f"LF {rel}", b"\r" not in (ROOT / rel).read_bytes())

# ---------- 2. render_unit：把模板里写死的项目目录换成本机的 ----------
UNIT_DEFAULT_ROOT = "/root/GGBot"
with tempfile.TemporaryDirectory() as td:
    fake_root = Path(td) / "opt" / "GGBot"
    fake_root.mkdir(parents=True)
    r = sh(f'source deploy/service.sh && render_unit "{fake_root.as_posix()}"')
    rendered = r.stdout
    check("render_unit 退出码", r.returncode == 0, r.stderr.strip())
    wd_line = next((ln for ln in rendered.splitlines() if ln.startswith("WorkingDirectory=")), "")
    check("render_unit 换掉 WorkingDirectory", f"WorkingDirectory={fake_root.as_posix()}" in rendered, wd_line)
    check("render_unit 换掉 ExecStart", f"ExecStart={fake_root.as_posix()}/.venv/bin/python main.py" in rendered)
    check("render_unit 不留旧目录", UNIT_DEFAULT_ROOT not in rendered)
    check("render_unit 保留 LimitNOFILE", "LimitNOFILE=65535" in rendered)
    # 模板里必须真的有那个写死的目录，否则 render 是个空壳
    unit_src = (ROOT / "deploy" / "ggbot.service").read_text(encoding="utf-8")
    check("unit 模板确实写死默认目录", UNIT_DEFAULT_ROOT in unit_src)
    # 不带参数时按当前目录渲染（deploy_server.sh 先 cd 到项目根）
    r2 = sh(f'cd "{fake_root.as_posix()}" && source "{(ROOT / "deploy" / "service.sh").as_posix()}" && render_unit')
    check("render_unit 默认取当前目录", UNIT_DEFAULT_ROOT not in r2.stdout and r2.returncode == 0, r2.stderr.strip())

    # ---------- 3. apply_unit：一致就不写、不 daemon-reload ----------
    dest = Path(td) / "ggbot.service"
    stub = f'systemctl() {{ echo "STUB $*" >> "{(Path(td) / "ctl.log").as_posix()}"; }}; '
    code = (f'cd "{fake_root.as_posix()}" && source "{(ROOT / "deploy" / "service.sh").as_posix()}" '
            f'&& {stub} export UNIT_DEST="{dest.as_posix()}" && apply_unit && apply_unit')
    r3 = sh(code)
    ctl = (Path(td) / "ctl.log").read_text(encoding="utf-8").splitlines() if (Path(td) / "ctl.log").exists() else []
    check("apply_unit 写入了目标", dest.exists() and UNIT_DEFAULT_ROOT not in dest.read_text(encoding="utf-8"))
    check("apply_unit 第二次判定已是最新", "已是最新" in r3.stdout, r3.stdout)
    check("apply_unit 只在第一次 daemon-reload", ctl == ["STUB daemon-reload"], str(ctl))

# ---------- 4. web_probe：面板该不该探 ----------
def web_probe(cfg_text=None, cfg_name="config.json"):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / cfg_name
        if cfg_text is not None:
            p.write_text(cfg_text, encoding="utf-8")
        r = sh(f'source deploy/service.sh && web_probe "{p.as_posix()}" "{sys.executable}"')
        return r.stdout.strip()

missing = web_probe()
check("web_probe 配置缺失按默认（开+11028）", missing == "on 11028", missing)
check("web_probe enable=false → off", web_probe('{"web":{"enable":false}}') == "off 11028")
check("web_probe 自定义端口", web_probe('{"web":{"enable":true,"port":11029}}') == "on 11029")
check("web_probe 没有 web 段按默认", web_probe('{"qq":{"appid":"x"}}') == "on 11028")
check("web_probe 坏 JSON 不炸", web_probe('{not json') == "on 11028")

# ---------- 5. bot_pids：认不出来的进程不能算 ----------
r = sh('source deploy/service.sh && bot_pids "/definitely/not/a/project"')
check("bot_pids 无匹配时为空且退出 0", r.returncode == 0 and r.stdout.strip() == "", r.stdout + r.stderr)

# ---------- 6. rsync 同步清单 ----------
filter_path = ROOT / "deploy" / "rsync-filter.txt"
filter_raw = filter_path.read_bytes().decode("utf-8")
rules = [ln for ln in filter_raw.splitlines() if ln.strip()]
check("清单每行都是 filter 规则（理由写在 README，不写注释）",
      all(ln.startswith(("- ", "+ ")) for ln in rules),
      [ln for ln in rules if not ln.startswith(("- ", "+ "))])
must = [".git/", ".github/", ".venv/", "__pycache__/", "*.pyc", "config.json",
        "*.db", "*.db-wal", "*.db-shm", "*.db.bak-*", ".bot.lock", "temp/", "tests/",
        "tool/media/emoji/", "tool/media/audio/", "tool/web/search_usage.json"]
for m in must:
    check(f"清单排掉 {m}", f"- {m}" in rules)
# 表情目录现在代码和素材同级：整目录排掉，再逐行放行代码与初始表情包；
# 旧的 tool/media/emoji/ 留在清单里，否则 --delete 会在服务器跑搬迁脚本之前把线上素材删掉
check("整目录排掉 tool/emoji/**", "- tool/emoji/**" in rules)
inc = [ln[2:] for ln in rules if ln.startswith("+ ")]
check("只放行表情目录的代码/模板/初始表情与默认参考音频",
      sorted(inc) == sorted(["tool/emoji/*.py", "tool/emoji/config.example.json",
                             "tool/emoji/stickers/", "tool/emoji/stickers/**",
                             "tool/media/audio/voice_ref.wav"]), inc)
check("表情放行行排在 - tool/emoji/** 之前（rsync 首个匹配生效，与 .gitignore 的最后匹配相反）",
      min(rules.index(f"+ {p}") for p in inc if p.startswith("tool/emoji/"))
      < rules.index("- tool/emoji/**"))


# 本机没有 rsync，就用一份照 rsync 口径的最小匹配器把清单跑一遍：`*` 不跨 /、`**` 跨 /，
# 不含 / 的模式按文件名匹配，第一条命中的规则说了算（放行行写回排除行后面，这里会立刻红）
def _pattern_re(pat):
    # 目录模式结尾的 / 不进字面量：排掉目录=排掉里面全部，统一成「目录名 + 可选的 /后续路径」
    pat = pat.rstrip("/")
    out, i = [], 0
    while i < len(pat):
        if pat[i:i + 2] == "**":
            out.append(".*")
            i += 2
        elif pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pat[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    return "^(?:" + "".join(out) + r")(?:/.*)?$"


def is_sent(rel):
    for line in rules:
        kind, pat = line[0], line[2:]
        # 模式里没有斜杠 → 只比文件名（rsync 口径）；有斜杠（含结尾的目录斜杠）→ 比完整相对路径。
        # 结尾带 / 的是目录模式，rstrip 掉再判"有没有斜杠"会把 temp/、tests/ 误当成文件名
        target = rel.rsplit("/", 1)[-1] if "/" not in pat.rstrip("/") and not pat.endswith("/") else rel
        if re.match(_pattern_re(pat), target):
            return kind == "+"
    return True


# 表情目录里的代码与配置模板必须真的能同步过去（服务器上少这一层就是三个工具消失）
for name in sorted(p.name for p in (ROOT / "tool" / "emoji").glob("*.py")) + ["config.example.json"]:
    check(f"清单放行 tool/emoji/{name}", is_sent(f"tool/emoji/{name}"))
for name in ["index.json", "config.json", "vectors.json", "usage.json", "sticker.png"]:
    check(f"清单排掉 tool/emoji/{name}", not is_sent(f"tool/emoji/{name}"))
check("初始表情包跟着代码一起同步", is_sent("tool/emoji/stickers/happy.png"))
check("默认参考音频跟着代码一起同步", is_sent("tool/media/audio/voice_ref.wav"))
check("其它个人语音素材仍留在服务器", not is_sent("tool/media/audio/other.wav"))
check("清单排掉 tests/ 整个目录", not is_sent("tests/run_regression.py")
      and not is_sent("tests/regression/test_bash.py"))
check("清单排掉 temp/ 整个目录", not is_sent("temp/logs/ggbot.log"))
# 素材挪进表情目录后新加的代码文件也要跟着过去：磁盘上每个 .py 都得被某条 + 命中
check("表情目录没有漏放行的 .py",
      all(is_sent(f"tool/emoji/{p.name}") for p in (ROOT / "tool" / "emoji").glob("*.py")),
      [p.name for p in (ROOT / "tool" / "emoji").glob("*.py")])
check("排除规则不碰 config.example.json",
      not any("example" in ln for ln in rules if ln.startswith("- ")))
check("清单没有多余项", len(rules) == len(set(rules)), rules)

# CI 必须引用这一份，且不能反过来把排除项从服务器上删掉
wf = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
check("workflow 用 --filter=merge 引用清单", '--filter="merge deploy/rsync-filter.txt"' in wf)
check("workflow 仍有 --delete", " --delete " in wf)
check("workflow 不用 --delete-excluded", "--delete-excluded" not in wf)
check("workflow 不再内联 heredoc 清单", "/tmp/exclude.txt" not in wf)
check("workflow 远端仍跑 deploy_server.sh", "deploy/deploy_server.sh" in wf)

# ---------- 7. 三个启动脚本的依赖探测 = requirements.txt ----------
# ---------- 7. 三个启动脚本的依赖探测 = requirements.txt ----------
# 只认逗号分隔的那一行（脚本注释里也有 "import the bot needs"，不能当探测）
PROBE_RE = re.compile(r"import ((?:[a-z_]+,\s*)+[a-z_]+)")
found = {}
for rel in ["start_windows.bat", "start_linux.sh", "start_mac.command"]:
    text = (ROOT / rel).read_text(encoding="utf-8")
    m = PROBE_RE.search(text)
    check(f"{rel} 有依赖探测", m is not None)
    found[rel] = {n.strip() for n in m.group(1).split(",")}
sets = list(found.values())
check("三处探测的模块名一致", all(s == sets[0] for s in sets), found)
probed = sets[0]

IMPORT_ALIAS = {"qq-botpy": "botpy", "pysilk-mod": "pysilk", "aiohttp": "aiohttp"}
declared = set()
for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
    name = re.split(r"[<>=!;\[ ]", line.strip())[0]
    if name and not name.startswith("#"):
        declared.add(IMPORT_ALIAS.get(name, name.lower()))
check("探测覆盖 requirements 里每个包", declared == probed, f"requirements={sorted(declared)} probe={sorted(probed)}")

# 直接 import 的第三方模块都要在探测里（pydantic 由 fastapi 带着装，不进清单）
LOCAL = {"ggbot", "tool", "temp", "deploy", "main", "conftest", "tests"}


def optional_mods(py):
    """被 try/except ImportError 护住的第三方 import = 可选增强，没装就当场降级，不该进依赖探测。"""
    tree = ast.parse(py.read_text(encoding="utf-8"))
    out = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        if not any(isinstance(h.type, ast.Name)
                   and h.type.id in ("ImportError", "ModuleNotFoundError")
                   for h in node.handlers):
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Import):
                out.update(a.name.split(".")[0] for a in sub.names)
            elif isinstance(sub, ast.ImportFrom) and sub.level == 0 and sub.module:
                out.add(sub.module.split(".")[0])
    return out


imported, optional = set(), set()
for py in list((ROOT / "ggbot").rglob("*.py")) + list((ROOT / "tool").rglob("*.py")) + [ROOT / "main.py"]:
    for m in re.finditer(r"^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_]*)", py.read_text(encoding="utf-8"), re.M):
        top = m.group(1)
        if top not in LOCAL and top not in sys.stdlib_module_names:
            imported.add(top)
    optional |= optional_mods(py)
missing = imported - probed - {"pydantic"} - optional
check("直接 import 的第三方都在探测里", not missing, f"缺探测：{sorted(missing)}")

# ---------- 8. unit 的口径 ----------
service_text = (ROOT / "deploy" / "ggbot.service").read_text(encoding="utf-8")
deploy_sh = (ROOT / "deploy" / "deploy_server.sh").read_text(encoding="utf-8")
exec_start = next((ln for ln in service_text.splitlines() if ln.startswith("ExecStart=")), "")
check("ExecStart 不带 --log-level（等级只由配置决定）", "--log-level" not in exec_start, exec_start)
check("unit 是 Restart=on-failure", "Restart=on-failure" in service_text)
# 专用非 root 用户 + systemd 加固项
check("unit 用专用非 root 用户", "User=ggbot" in service_text and "Group=ggbot" in service_text)
check("unit 加固：禁止提权/独立 tmp/系统只读",
      "NoNewPrivileges=true" in service_text and "PrivateTmp=true" in service_text
      and "ProtectSystem=full" in service_text)
check("unit ReadWritePaths 随项目目录渲染",
      "ReadWritePaths=/root/GGBot/db /root/GGBot/temp /root/GGBot/tool" in service_text)
service_sh_text = (ROOT / "deploy" / "service.sh").read_text(encoding="utf-8")
install_sh_text = (ROOT / "deploy" / "install_service.sh").read_text(encoding="utf-8")
check("service.sh 负责创建服务用户并授权运行时目录",
      "ensure_service_user" in service_sh_text and "useradd --system" in service_sh_text
      and "chown -R" in service_sh_text)
check("install_service.sh 安装前创建服务用户", "ensure_service_user" in install_sh_text)
check("deploy_server.sh 重启前创建服务用户", "ensure_service_user" in deploy_sh)
check("deploy_server.sh 部署成功保存上一版快照", "snapshot_release" in deploy_sh
      and ".deploy_prev" in deploy_sh and "code.tar.gz" in deploy_sh)
check("deploy_server.sh 探活失败自动回滚并重启上一版",
      "rollback_prev" in deploy_sh and "回滚到上一版" in deploy_sh)
check("rsync 清单保护 .deploy_prev 快照目录", "- .deploy_prev/" in rules
      and "- .deploy_prev.tmp/" in rules and not is_sent(".deploy_prev/code.tar.gz"))
# deploy_server.sh 探活失败时不能再去 tail nohup 时代的旧文件当 systemd 的现场
check("systemd 分支看 journal 不是 stdout.log", "journalctl -u ggbot.service" in deploy_sh)
m = re.search(r"else\n(.*?)tail -40 temp/logs/stdout\.log", deploy_sh, re.S)
check("nohup 分支才 tail stdout.log", m is not None)
check("探活按配置决定端口", "web_probe db/config.json" in deploy_sh)
check("新机器没有 .venv 也能部署", "python3 -m venv .venv" in deploy_sh)

# ---------- 9. 统一迁移入口：配置对齐由 deploy/migrate.py 跑，只换「仍停在旧默认」的键 ----------
MIGR = ROOT / "deploy" / "migrate.py"


def run_migrate(root_dir, *flags):
    return subprocess.run([sys.executable, str(MIGR), "up", "--root", str(root_dir), *flags],
                          capture_output=True, text=True, encoding="utf-8")


with tempfile.TemporaryDirectory() as td:
    proj = Path(td)
    (proj / "db").mkdir()
    (proj / "tool" / "schedule").mkdir(parents=True)
    cfg_path = proj / "db" / "config.json"
    cfg_path.write_text(json.dumps({
        "behavior": {"presence": {"proactive_per_minute": 6, "proactive_per_day": 1000,
                                  "max_unread_per_turn": 8},
                     "backlog": {"online_max_messages": 16}},
        "life": {"max_writes_per_day": 6},
        "models": {"chat": {"context": {"max_history_messages": 1024,
                                        "message_format": "pipe"}}},
        "memory": {"max_memories": 800, "max_per_subject": 12},
        "web": {"token": "本机令牌"},  # 非 ASCII 必须原样写回
    }, ensure_ascii=False), encoding="utf-8")
    sched_path = proj / "tool" / "schedule" / "config.json"
    sched_path.write_text(json.dumps({"max_pending": 20, "min_interval_sec": 300,
                                      "max_self_per_day": 5, "max_wake_per_day": 50},
                                     ensure_ascii=False), encoding="utf-8")

    # 表情配置不存在：跳过这个文件，不能因为少一份就失败
    r = run_migrate(proj, "--dry-run")
    check("迁移 --dry-run 退出码", r.returncode == 0, r.stderr.strip())
    check("迁移 dry-run 列出改动", "proactive_per_minute 6 -> 20" in r.stdout, r.stdout)
    check("迁移 --dry-run 不落盘", json.loads(cfg_path.read_text(encoding="utf-8"))
          ["behavior"]["presence"]["proactive_per_minute"] == 6)

    r = run_migrate(proj)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    sched = json.loads(sched_path.read_text(encoding="utf-8"))
    check("迁移实跑退出码", r.returncode == 0, r.stderr.strip())
    check("迁移主动频控与读条数", (cfg["behavior"]["presence"]["proactive_per_minute"] == 20
                                  and cfg["behavior"]["presence"]["proactive_per_day"] == 0
                                  and cfg["behavior"]["presence"]["max_unread_per_turn"] == 30),
          cfg["behavior"]["presence"])
    check("迁移在线积压", cfg["behavior"]["backlog"]["online_max_messages"] == 50)
    check("迁移日程间隔与在飞条数", sched["min_interval_sec"] == 60 and sched["max_pending"] == 50)
    check("迁移清掉废弃键", "max_self_per_day" not in sched and "max_wake_per_day" not in sched
          and "max_per_subject" not in cfg["memory"]
          and "life" not in cfg
          and "message_format" not in cfg["models"]["chat"]["context"]
          and cfg["models"]["chat"]["context"]["max_history_messages"] == 1024)
    check("迁移移除记忆上限配置", "max_memories" not in cfg["memory"]
          and "forget_after_days" not in cfg["memory"]
          and "sweep_every_writes" not in cfg["memory"], cfg["memory"])
    check("迁移保留非 ASCII 原值", cfg["web"]["token"] == "本机令牌", cfg["web"])

    # 主人自己收紧了主动频控：再部署一次不能把它改回 20
    cfg["behavior"]["presence"]["proactive_per_minute"] = 3
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    r = run_migrate(proj)
    again = json.loads(cfg_path.read_text(encoding="utf-8"))
    check("迁移跳过已调过的值", r.returncode == 0 and "没有待执行的迁移" in r.stdout
          and again["behavior"]["presence"]["proactive_per_minute"] == 3, r.stdout)
    check("迁移台账已落盘", (proj / "db" / "migrations.json").is_file())

check("deploy_server.sh 部署时执行统一迁移", "deploy/migrate.py" in deploy_sh)

print("[PASS] deploy_scripts")
