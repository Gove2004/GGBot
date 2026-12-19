# Tool 开发

> 返回 [文档中心](index.md)。写一个能被模型调用的 Tool：基座、字段、发现机制、配置、权限、`ctx`、发送与检查清单。
> 现有工具的业务说明见 [参考手册](reference.md) 的「Tool 管理」。

---

## 基座在哪

`tool/base.py` 有三层：

| 类 | 职责 |
|---|---|
| `ToolRuntime` | 公共依赖：配置读写、数据目录、临时目录、富媒体发送、出站账本 |
| `Tool` | 一个能力：schema + 执行器 + 自己的默认配置与门槛 |
| `ToolRegistry` | 启动时扫描 `tool/<分类>/`，自动发现模块并注册；负责下发列表、启停、门槛 |

`tool/__init__.py` 是对外门面，再导出 `ToolExecutor`（执行期鉴权与异常兜底）和 `agent_loop`（function calling 循环）；两者实现分别住在 `tool/_engine/executor.py` 与 `tool/_engine/runner.py`（`_engine` 下划线开头，插件发现会跳过）。

---

## 目录与发现

```
tool/
├── base.py             基座
├── __init__.py         对外门面（再导出执行器与 agent 循环）
├── _engine/            内部实现：executor.py / runner.py（下划线开头，不被发现）
└── <分类>/             一个能力域
    ├── __init__.py     必须有，否则会被当成素材/数据目录跳过
    ├── <模块>.py       每个模块暴露 get_tools(rt)
    ├── config.json     运行时生成（含密钥，gitignored）
    ├── config.example.json  入库模板（可选）
    └── ...             该 toolset 的持久化数据（索引、素材、参考音频、kv.db…）
```

发现规则：

- 只扫描 `tool/` 下**包**（有 `__init__.py`）里的模块；跳过 `_` 开头模块与 `base`。
- 子目录如果是包但**没有** `__init__.py`，会被跳过——素材目录（`tool/media/audio/`）就靠这条不当插件加载。
- 分类名（`category`）由所在子包自动填充；一般不用在类里手写。
- 每个模块必须导出 `get_tools(rt)`，返回 `Tool` 实例列表；返回空列表合法（例如功能开关关闭时）。

新建分类 = 新建一个含 `__init__.py` 与插件模块的子包。不需要改注册表或提示词模板。

---

## Tool 字段

在 `Tool` 子类上声明：

| 字段 | 默认 | 说明 |
|---|---|---|
| `name` | `""` | 函数名，必须全局唯一；模型看到的就是它 |
| `description` | `""` | 一句话说明触发场景与返回值语义，直接进 tools 列表 |
| `parameters` | 空 object | JSON Schema；`required` 按需写 |
| `category` | 自动 | 所在子包名；一般不用写 |
| `data_name` | `""` | 配置/数据目录名，缺省用 `name`；共享配置时用（如 `send_email → email`、`send_voice → media/audio`） |
| `default_config` | `{}` | 首次读取时落盘并自动补齐新增键 |
| `enabled_by_default` | `True` | 没有 `enabled` 键时的默认开关 |
| `config_owner` | `True` | 共享配置目录时，只让一个工具展示/承担配置 |
| `toggleable` | `True` | 共享配置的工具设为 `False`，不单独启停 |
| `min_level` | `1` | 调用门槛；0–5 是发送者等级，6 = 永久锁；可被 `config.json → levels` 覆盖 |

`Tool` 还提供：

- `self.rt`：`ToolRuntime`，取配置、目录、发送。
- `self.config`：读取并合并默认值后的配置（按 mtime 缓存）。
- `self.is_enabled()` / `self.required_level()` / `self.schema()`。
- `key`：`data_name or name`，对应 `tool/<key>/` 目录。

---

## `get_tools(rt)` 与配置

```python
from tool.base import Tool


class Ping(Tool):
    name = "ping"
    description = "确认机器人还在。"
    parameters = {"type": "object", "properties": {}}
    default_config = {"enabled": True, "prefix": "pong"}
    min_level = 1

    async def run(self, args: dict, ctx: dict) -> dict:
        prefix = str(self.config.get("prefix") or "pong")
        return {"ok": True, "reply": prefix}


def get_tools(rt):
    return [Ping(rt)]
```

- 配置在 `tool/<key>/config.json`：首次读取时用 `default_config` 建文件；新增字段自动补齐；未知字段保留。
- **无默认配置的工具**（如 `time`）只在首次被停用/改门槛时才落盘，不产生空目录。
- 共享配置组：多个 Tool 用同一个 `data_name`，其中 `config_owner=True` 的那个展示配置，其余 `toggleable=False, config_owner=False`。现有例子：表情三件套共用 `tool/emoji/`，日程三件套共用 `tool/schedule/`，键值四件套共用 `tool/kvdb/`。
- 数据目录用 `self.rt.data_dir(self.key)`；临时产物用 `self.rt.temp_dir(self.key)`（在 `temp/tool/<key>/`，随 TTL 清理）。
- 含密钥的 `config.json` 不入库；模板放同目录 `config.example.json`。

---

## 权限与门槛

- `min_level` 是默认门槛；`config.json → levels.<tool>` 可单独覆盖（与默认相同则不落盘）。
- 所有**启用的**工具都会下发给模型，不按发送者等级裁剪——这份列表和静态人设一起构成缓存前缀，必须逐字节稳定。
- 门槛只在执行期校验：`ToolExecutor.execute` 读到真实发送者等级，不够就返回「权限不足：xxx 需要 L4，当前 L2」。
- `6 = 永久锁`：不出现在任何人的列表里，执行期也拒绝。
- `AI_HIDDEN = {"admin_manage"}`：**保留在代码与面板**，但不下发给模型。新增这类“只给运维用”的能力时，把它加进 `tool/base.py` 的 `AI_HIDDEN`。
- 下发排序固定为 `(门槛, 分类, 名称)`，不要依赖注册顺序。

---

## `ctx` 里有什么

`run(args, ctx)` 的 `ctx` 由出站账本在开回合时创建，常用键：

| 键 | 说明 |
|---|---|
| `session_id` | 当前会话 id（`group:…` / `c2c:…` / `system:…`） |
| `target` | 发送目标 openid / 群 id |
| `scene` | `group` / `c2c` / `system` |
| `passive` | 本轮是否还有可用的被动回复锚点 |
| `msg_id` / `event_id` | 被动回复锚点；没有锚点时为空 |
| `msg_seq` | 被动回复序号，每成功发一条递增 |
| `actor` | 本轮触发者：`openid` / `name` / `level`，由服务端解析，模型无法伪造 |
| `source_msg_id` | 触发本轮的消息 id |
| `silence` | 工具置 `True` 表示本轮不接话 |
| `tool_error` | 工具失败时写一句，回合按失败记账 |
| `on_sent` / `on_request` | 发送成功 / 又请求模型时的作息钩子（工具一般不用碰） |

- 身份只从消息里来；**不要在参数里接受 openid 当“谁在调用”**。
- 会话隔离按 `session_id`；需要全局数据就自己在数据目录里落库（如 `kvdb`）。

---

## 返回值与发送

### 返回约定

`run` 返回 `dict`：

- 成功：`{"ok": True, ...}`，其余字段原样交给模型。
- 失败：`{"ok": False, "error": "给人看的原因"}`；`ToolExecutor` 会打警告日志，模型能读到原因。
- 抛异常也会被兜住成 `{"ok": False, "error": ...}`，但能预见的失败优先显式返回，日志更干净。

### 发正文字

模型把话写在回复正文里，由 `ggbot/core/outbound.py` 代发；**不要写一个“发消息”工具**，否则会出现“调完工具又说一遍”。

### 发富媒体

用 `ToolRuntime.send_media`：

```python
return await self.rt.send_media(ctx, file_type=1, source=str(path), label="图片")
```

- `file_type`：1 图片 / 2 视频 / 3 语音 / 4 文件。
- 本地图片来源仅限 `temp/` 与 `tool/emoji/` 的图片（语音等其它媒体由对应工具在 `temp/` 生成后发送）；超 10MB 会退回签名链接（需要 `storage.public_base_url`）。
- 被动发送失败会自动降级主动；被频控拦下时返回失败原因。
- 工具自己不要直接调 `bot` 发消息，除非你确认要绕开锚点与回执（正常情况下不需要）。

### 日志

```python
from ggbot.util.session import session_label

logger.info("做了某事: %s", detail, extra={"session": session_label(ctx.get("session_id"))})
```

- 日志格式是「时间 | 等级 | 会话 | 内容」；`extra={"session": ...}` 让会话列对齐。
- 不要把密钥、完整工具参数、用户隐私原样打进 INFO。

---

## 示例：一个带配置的 Tool

```
tool/example/
├── __init__.py
├── config.example.json
└── note.py
```

```python
# tool/example/note.py
from __future__ import annotations

import json

from tool.base import Tool


class NoteSave(Tool):
    name = "note_save"
    description = "把一句话记到本机便签。"
    parameters = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "要记的内容"},
        },
        "required": ["text"],
    }
    default_config = {"enabled": True, "max_chars": 200}
    min_level = 1

    async def run(self, args: dict, ctx: dict) -> dict:
        text = str(args.get("text") or "").strip()
        if not text:
            return {"ok": False, "error": "text 不能为空"}
        cap = int(self.config.get("max_chars") or 200)
        if len(text) > cap:
            return {"ok": False, "error": f"最多 {cap} 字"}
        path = self.rt.data_dir(self.key) / "notes.jsonl"
        row = {"session": ctx.get("session_id"), "text": text}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return {"ok": True, "saved": True}


def get_tools(rt):
    return [NoteSave(rt)]
```

`config.example.json`（入库模板，不含密钥）：

```json
{
  "enabled": true,
  "max_chars": 200
}
```

要点：

- 数据写在工具自己的目录（`tool/example/notes.jsonl`），整个目录可复制迁移。
- 配置键与 `default_config` 对齐；模板只放非密钥默认值。
- 返回 `ok=False` 时给模型一句可行动的原因。

---

## 检查清单

- [ ] `name` 全局唯一；`description` 一句话说清“什么时候用、返回什么”。
- [ ] `parameters` 是合法 JSON Schema，必填项写进 `required`。
- [ ] 模块在 `tool/<分类>/` 下，分类有 `__init__.py`；模块导出 `get_tools(rt)`。
- [ ] 需要配置就声明 `default_config`，并补 `config.example.json`；密钥字段不要进示例。
- [ ] 共享配置目录时设 `data_name`，非 owner 设 `config_owner=False, toggleable=False`。
- [ ] `min_level` 合理：花钱/越权/宿主机能力不要给低等级；只给运维用的加进 `AI_HIDDEN`。
- [ ] 用 `ctx["session_id"]` 做会话隔离；不信任模型传来的身份字段。
- [ ] 发送媒体走 `rt.send_media`，不自己拼底层请求，除非有明确理由。
- [ ] 失败返回 `{"ok": False, "error": ...}`；异常路径也能被 `ToolExecutor` 兜住。
- [ ] 日志带 `extra={"session": ...}`，不打印密钥。
- [ ] 加一条回归用例：至少覆盖注册、schema、成功与失败返回；改分类目录时同步跑 `test_tool_layout.py`。
- [ ] 同步更新 [参考手册](reference.md) 的工具表与 [README](../README.md) 的模块说明。
