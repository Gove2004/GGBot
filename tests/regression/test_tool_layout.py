"""验证：分类目录自动发现、数据目录命名、config-less 工具可启停。"""

import atexit
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.storage import Storage
from tool.base import ToolRegistry, ToolRuntime

ROOT = Path(__file__).resolve().parent / "_layout_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))  # 运行后不留临时目录
ROOT.mkdir(parents=True)

storage = Storage(ROOT / "ggbot.db")
cfg = SimpleNamespace(db_path=ROOT / "ggbot.db", temp_dir=ROOT / "temp", tool_dir=ROOT / "tool", reply={},
                      life={"enabled": True})
rt = ToolRuntime(cfg, storage, memory=None, bot=None)
reg = ToolRegistry(rt)

rows = reg.list_info()
by_cat = {}
for r in rows:
    by_cat.setdefault(r["category"], []).append(r["name"])
by_cat = {k: sorted(v) for k, v in by_cat.items()}
print(by_cat)
assert by_cat == {
    "core": ["send_to", "silence"],
    "admin": ["admin_manage"],
    "memory": ["memory_add", "memory_search"],
    "media": ["send_voice"],
    "emoji": ["list_emoji", "save_emoji", "send_emoji"],
    "schedule": ["schedule_add", "schedule_del", "schedule_list", "schedule_self"],
    "kvdb": ["kv_del", "kv_get", "kv_list", "kv_set"],
    "web": ["fetch", "search", "time"],
    "email": ["send_email"],
}, by_cat
# 正文通道不是 Tool（住在 ggbot/core/outbound.py），旧的 chat/knowledge 分类已解散；
# 直接转发现成图片/视频的 send_image/send_video 与 clear_context 一起下线；
# 生图与宿主机 shell（generate_image / bash）已整条移除，代码与配置都不再保留
assert "send_text" not in reg.tools, sorted(reg.tools)
for gone in ("send_image", "send_video", "clear_context", "generate_image", "bash"):
    assert gone not in reg.tools, gone
PROJECT = Path(__file__).resolve().parents[2] / "tool"
for gone in ("chat", "knowledge", "mail", "remind"):
    assert not (PROJECT / gone).exists(), gone
assert not (PROJECT / "media" / "gen.py").exists(), "生图工具已移除"
assert not (PROJECT / "core" / "bash.py").exists(), "bash 工具已移除"
for stale in ("core/config.json", "media/generate/config.json"):
    assert not (PROJECT / stale).exists(), f"已下线工具不应留下孤立配置: {stale}"

# 工具 default_config 与同目录 config.example.json 的键集合必须一致（密钥字段写法除外）
import json
for tool in reg.tools.values():
    if not tool.config_owner or not tool.default_config:
        continue
    example_path = PROJECT / tool.key / "config.example.json"
    if not example_path.exists():
        continue
    example_keys = set(json.loads(example_path.read_text(encoding="utf-8")))
    assert example_keys == set(tool.default_config), (
        f"{tool.key} 的 config.example.json 与 default_config 键不一致: "
        f"模板多 {sorted(example_keys - set(tool.default_config))}，"
        f"代码多 {sorted(set(tool.default_config) - example_keys)}")

# 数据目录：分类目录自己就是数据目录（配置、素材、参考音频同目录）
for name in ("emoji/config.json", "media/audio/config.json",
             "schedule/config.json", "kvdb/config.json",
             "web/config.json", "email/config.json"):
    assert (ROOT / "tool" / name).exists(), name
assert not (ROOT / "tool" / "sticker").exists()
assert not (ROOT / "tool" / "media" / "emoji").exists(), "表情素材已升到顶层 tool/emoji/，不再嵌在 media 下"
assert not (PROJECT / "fs").exists() and not (ROOT / "tool" / "fs").exists(), "文件读写工具已下线，不保留目录"

# config-less 工具：默认启用且不落盘，toggle 后真正生效
silence_dir = ROOT / "tool" / "silence"
assert not silence_dir.exists(), "config-less tool should not write config on discovery"
assert reg.get("silence") is not None
reg.toggle("silence", False)
assert reg.get("silence") is None
assert (silence_dir / "config.json").exists()
reg.toggle("silence", True)
assert reg.get("silence") is not None

# 共享配置：表情三件套同一份 emoji 配置，附属工具不可单独启停
emoji = reg.tools["send_emoji"]
assert emoji.key == "emoji"
assert reg.tools["list_emoji"].key == "emoji" and not reg.tools["list_emoji"].toggleable
assert reg.toggle("list_emoji", False) is None
# 日程三件套同理：一份 schedule 配置，附属工具不单独启停
assert reg.tools["schedule_add"].key == "schedule"
assert reg.tools["schedule_list"].key == "schedule" and not reg.tools["schedule_list"].toggleable
assert reg.toggle("schedule_list", False) is None
# 简单存储四件套同理
assert reg.tools["kv_set"].key == "kvdb"
assert reg.tools["kv_get"].key == "kvdb" and not reg.tools["kv_get"].toggleable
assert reg.toggle("kv_get", False) is None

print("OK: categories, data dirs, config-less toggle")
storage.close()
