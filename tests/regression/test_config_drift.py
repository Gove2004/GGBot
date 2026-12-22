"""配置三处键集合的漂移检查：模板 / 可编辑白名单 / 设置页。

`config.example.json`、`ALLOWED_SETTINGS`、`index.html` 的 data-path 是三份各自维护的
名单，全靠人同步；新增一个配置字段时漏掉任何一处，运行时都只是「界面上没有」或
「改了不生效」这种静默问题。这里把三者的关系钉死：

1. 白名单里的每个路径都能在模板里找到（否则热更新写进一个模板没有的键）；
2. 模板里凡是落在「可编辑前缀」下的键，都必须进白名单（否则新字段改不了）；
3. 设置页的每个 data-path 都在白名单与模板里（UI 不能指向改不了的键）；
4. Config 以模板为输入加载后不丢键，且白名单里的当前值都能通过 coerce_setting。
"""

import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.config import (  # noqa: E402
    ALLOWED_SETTINGS, Config, MODEL_FIELDS, SECRET_KEYS, coerce_setting,
)

EXAMPLE = ROOT / "db" / "config.example.json"
INDEX = ROOT / "ggbot" / "web" / "static" / "index.html"


def leaves(node, prefix=""):
    """展开 dict 的所有叶子路径；列表按叶子处理（stop 是列表值）。"""
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            yield from leaves(value, path)
        else:
            yield path


def get_path(data, path):
    node = data
    for key in path.split("."):
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
allowed = set(ALLOWED_SETTINGS)
template = set(leaves(example))

# memory.merge 定案为默认开：模板值、fill_defaults 缺省值两处必须同口径
from ggbot.core.config_schema import fill_defaults  # noqa: E402

assert example["memory"]["merge"] is True, "模板里 memory.merge 应为 true"
bare = {"appid": "x", "appsecret": "y"}
fill_defaults(bare)
assert bare["memory"]["merge"] is True and bare["memory"]["reconcile"] is False, bare["memory"]
print("[PASS] memory.merge 默认为开（模板 = fill_defaults）")

# 1) 白名单 ⊆ 模板
missing = sorted(allowed - template)
assert not missing, f"白名单路径不在 config.example.json: {missing}"
print(f"[PASS] {len(allowed)} 个白名单路径都在模板里")

# 2) 可编辑 section 下的模板键 ⊆ 白名单
# 按 section 枚举，vision 的行为字段整段可编辑（凭据除外）。
EDITABLE_SECTIONS = {
    "models.chat.request", "models.chat.context",
    "behavior.presence", "behavior.reply", "behavior.backlog",
}
# 识图只有行为字段还在通用设置里；provider/base_url/api_key/model 归模型卡片（专用接口）
VISION_BEHAVIOR = {
    "models.vision.enabled", "models.vision.thinking", "models.vision.prompt",
    "models.vision.max_chars", "models.vision.max_tokens", "models.vision.timeout_sec",
}


def editable(path: str) -> bool:
    parts = path.split(".")
    if path in VISION_BEHAVIOR:
        return True
    if ".".join(parts[:2]) in EDITABLE_SECTIONS:
        return True
    return ".".join(parts[:3]) in EDITABLE_SECTIONS


covered = {p for p in template if editable(p)}
missing = sorted(covered - allowed)
assert not missing, f"模板里有、白名单里没有的可编辑键: {missing}"
# 反例：新增两段式键必须被覆盖，凭据/非可编辑段不能被误伤
assert editable("models.vision.prompt")
assert not editable("models.vision.new_field") and not editable("models.vision.api_key")
assert not editable("models.chat.base_url") and not editable("models.aux.model")
print(f"[PASS] 模板可编辑键 {len(covered)} 个都在白名单里")

# 3) 设置页 ⊆ 白名单 ⊆ 模板
html = INDEX.read_text(encoding="utf-8")
ui_paths = set(re.findall(r'data-path="([^"]+)"', html))
assert ui_paths <= allowed, f"设置页路径不在白名单: {sorted(ui_paths - allowed)}"
assert ui_paths <= template, f"设置页路径不在模板: {sorted(ui_paths - template)}"
assert not any(p.split(".")[-1] in SECRET_KEYS for p in allowed), "白名单里有凭据路径"
print(f"[PASS] 设置页 {len(ui_paths)} 个路径在白名单与模板里")

# 3b) 模型卡片字段 ⊆ MODEL_FIELDS ⊆ 模板（api_key 走专用接口，不进通用白名单）
model_ui = re.findall(r'data-model-role="([^"]+)"\s+data-model-field="([^"]+)"', html)
assert model_ui, "设置页没有模型卡片字段"
for role, field in model_ui:
    assert role in MODEL_FIELDS, f"模型卡片出现未知角色: {role}"
    assert field in MODEL_FIELDS[role], f"模型卡片出现未声明字段: {role}.{field}"
    assert f"models.{role}.{field}" in template, f"模型字段不在模板: models.{role}.{field}"
print(f"[PASS] 模型卡片 {len(model_ui)} 个字段与 MODEL_FIELDS/模板一致")

# 4) Config 以模板为输入：不丢键，白名单当前值可被 coerce_setting 接受
with tempfile.TemporaryDirectory() as td:
    path = Path(td) / "config.json"
    path.write_text(json.dumps(example, ensure_ascii=False), encoding="utf-8")
    cfg = Config(path)
    after = set(leaves(cfg.data))
    lost = sorted(template - after)
    assert not lost, f"Config 加载后丢了模板键: {lost}"
    bad = []
    for p in allowed:
        cur = get_path(cfg.data, p)
        if cur is None and get_path(example, p) is None:
            bad.append(p)
            continue
        if coerce_setting(cur, cur) != cur:
            bad.append(p)
    assert not bad, f"白名单路径加载后不可用/类型不稳定: {bad}"
    # 列表型键只接受字符串列表：字符串/数字必须被拒绝，避免消费方逐字符迭代
    assert cfg.apply_setting("models.chat.request.stop", 5) is False
    assert cfg.apply_setting("models.chat.request.stop", "09:00-12:00") is False
    assert cfg.apply_setting("models.chat.request.stop", ["\n\n"]) is True
    assert cfg.data["storage"]["message_retention_days"] == 0
    assert cfg.data["storage"]["max_messages"] == 0
print("[PASS] Config 加载模板不丢键，白名单值可热更新")

print("\nconfig_drift: all checks passed")
