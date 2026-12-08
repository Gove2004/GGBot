"""表情库回归：统一素材目录、三份 JSON、向量挑图、使用轮动、识图入库与限流（本地临时）。

- 图片直接放库目录就算入库（旧机器的 stickers/、user/ 子目录里的图也一起算），描述取文件名、
  自动补向量，索引写 index.json（v4，无二进制、无来源字段），向量单独落 vectors.json，重启后复用不再重算；
- 浏览用的 `rows()` 是只读视图：不写盘、不嵌入、不补索引；面板刷新靠 force 越过扫目录的 TTL；
- send_emoji(query) 按余弦相似度挑图，够不着 min_score 就明确返回「库里没有」并附上几张相近素材的说法；
- 同档（分数贴着最高分）里先躲开本会话刚发过的，再挑 usage.json 里用得最少的；发出去一次记一笔；
- 未配 embedding 时降级成字面二元组匹配，照样能挑到；
- save_emoji / 面板上传走同一条入库路：识图写描述 + 补向量 + 按内容摘要去重（换扩展名也算重复）+ max_stickers 上限；
- v2 索引的 moods 词表会被折成 desc；手改 desc 后旧向量作废、只重算那一条；
- max_per_turn / min_interval_sec 拦截连发。
"""

import asyncio
import atexit
import gc
import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.core.storage import Storage
from tool.base import ToolRuntime
from tool.emoji.emoji import DEFAULT_CONFIG, SendEmoji, ListEmoji, SaveEmoji, EmojiLibrary

ROOT = Path(__file__).resolve().parent / "_sticker_test"
DB = ROOT / "ggbot.db"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
(ROOT / "tool").mkdir(parents=True)
(ROOT / "temp").mkdir()

DEFAULTS = dict(DEFAULT_CONFIG)

# 假向量：命中关键词的那几位置 1，正交即不相关，全零表示「这条描述跟谁都不像」
AXIS = {"无语": 0, "开心": 1, "晚安": 2, "捂脸": 3}


def vec_of(text: str) -> np.ndarray:
    v = np.zeros(4, dtype=np.float32)
    for word, i in AXIS.items():
        if word in text:
            v[i] = 1.0
    return v


class FakeMemory:
    def __init__(self):
        self.enabled = True
        self.calls = 0

    def embed_many(self, texts):
        self.calls += 1
        return [vec_of(t) for t in texts]


class FakeVision:
    def __init__(self, enabled=True, text="猫猫捂脸 很无语"):
        self.enabled = enabled
        self.text = text

    def describe(self, path, session=None):
        return self.text


class FakeBot:
    def __init__(self, vision=None):
        self.vision = vision
        self.sent = []

    async def upload_and_send_media(self, target, scene, file_type, source, msg_id, seq):
        self.sent.append((file_type, source))
        return True, Path(source).name


def make(vision=None, with_memory=True):
    """每段场景一套干净目录与库，避免上一段写回的索引/消息影响断言。"""
    for p in (ROOT / "tool", ROOT / "temp"):
        shutil.rmtree(p, ignore_errors=True)
        p.mkdir(parents=True)
    for suffix in ("", "-wal", "-shm"):
        Path(str(DB) + suffix).unlink(missing_ok=True)
    storage = Storage(DB)
    cfg = SimpleNamespace(db_path=DB, temp_dir=ROOT / "temp",
                          tool_dir=ROOT / "tool", reply={})
    rt = ToolRuntime(cfg, storage, memory=FakeMemory() if with_memory else None,
                     bot=FakeBot(vision))
    return storage, rt, EmojiLibrary(rt), rt.bot, rt.memory


def ctx_for(sid):
    return {"session_id": sid, "target": "t", "scene": "group",
            "msg_id": None, "msg_seq": 1}


def scenario_vector():
    storage, rt, lib, bot, mem = make(vision=FakeVision())
    send, listing, save = SendEmoji(rt, lib), ListEmoji(rt, lib), SaveEmoji(rt, lib)
    root = ROOT / "tool" / "emoji"

    # 空库：不炸，明确告诉模型没有素材
    out = asyncio.run(send.run({"query": "无语"}, ctx_for("v1")))
    assert out["ok"] is False and "表情库为空" in out["error"], out
    assert asyncio.run(listing.run({}, ctx_for("v1"))) == {"ok": True, "total": 0, "items": []}

    # 手动放素材：库目录里的图当场入库，旧的 stickers/ 子目录也算同一个库；
    # 描述取文件名，向量自动补齐，索引落成 v4（不再有 source 字段）
    root.mkdir(parents=True, exist_ok=True)
    (root / "无语_翻白眼.gif").write_bytes(b"GIF89a")
    (root / "开心_猫猫.gif").write_bytes(b"GIF89a")
    (root / "stickers").mkdir(parents=True, exist_ok=True)
    (root / "stickers" / "rock.png").write_bytes(b"\x89PNG")
    lib.store.files(force=True)  # 上面查空库时已扫过一次目录，3s TTL 内不 force 就看不到刚放的图
    items = asyncio.run(lib.items())
    by_name = {Path(it["file"]).name: it for it in items}
    assert set(by_name) == {"无语_翻白眼.gif", "开心_猫猫.gif", "rock.png"}, set(by_name)
    assert {it["file"] for it in items} == {"无语_翻白眼.gif", "开心_猫猫.gif",
                                            "stickers/rock.png"}, items
    assert all("source" not in it for it in items), items
    assert by_name["无语_翻白眼.gif"]["desc"] == "无语 翻白眼", by_name
    assert by_name["rock.png"]["vec"].sum() == 0.0, by_name["rock.png"]
    saved = (root / "index.json").read_text(encoding="utf-8")
    assert '"version": 4' in saved and "moods" not in saved and '"vec"' not in saved, saved
    assert '"source"' not in saved, saved
    vec_rows = json.loads((root / "vectors.json").read_text(encoding="utf-8"))["vectors"]
    assert set(vec_rows) == {"无语_翻白眼.gif", "开心_猫猫.gif",
                             "stickers/rock.png"}, set(vec_rows)
    assert vec_rows["无语_翻白眼.gif"]["desc"] == "无语 翻白眼", vec_rows
    # 重启（新建一个库对象）后向量仍从 vectors.json 复用，不必重算
    reloaded = asyncio.run(EmojiLibrary(rt).items())
    assert all(it["vec"] is not None for it in reloaded), reloaded
    assert mem.calls == 1, mem.calls  # 三条素材一次批量嵌入，重启不再调用

    # 手改描述：旧向量作废，只按新描述重算那一条
    idx = json.loads((root / "index.json").read_text(encoding="utf-8"))
    for row in idx["items"]:
        if row["file"] == "stickers/rock.png":
            row["desc"] = "晚安，月亮睡了"
    (root / "index.json").write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
    reloaded = asyncio.run(EmojiLibrary(rt).items())
    assert mem.calls == 2, mem.calls  # 只有改了描述的这一条重新嵌入
    rock = next(it for it in reloaded if Path(it["file"]).name == "rock.png")
    assert rock["desc"] == "晚安，月亮睡了" and rock["vec"].sum() == 1.0, rock

    # 挑图：语义命中并把发出去的那张回给模型；全零向量的素材不参与排序
    out = asyncio.run(send.run({"query": "无语翻白眼"}, ctx_for("v2")))
    assert out["ok"] and out["emoji"]["name"] == "无语_翻白眼.gif", out
    assert out["emoji"]["score"] == 1.0, out
    assert bot.sent[-1] == (1, str(root / "无语_翻白眼.gif")), bot.sent
    rows = storage.get_recent_messages("v2", 5)
    assert rows[0]["content"] == "[表情]" and rows[0]["role"] == "assistant", rows

    # 够不着 min_score：明说没有，不硬塞一张不相干的
    out = asyncio.run(send.run({"query": "刚睡醒"}, ctx_for("v3")))
    assert out["ok"] is False and "库里没有贴近" in out["error"], out

    # 浏览：带 query 给匹配分，不带就列全
    rows = asyncio.run(listing.run({"query": "开心"}, ctx_for("v3")))["items"]
    assert [r["name"] for r in rows] == ["开心_猫猫.gif"], rows
    assert rows[0]["score"] == 1.0, rows
    assert asyncio.run(listing.run({}, ctx_for("v3")))["total"] == 3

    # 限流：同回合第二张被拦；新回合但不足 min_interval_sec 也被拦
    # 默认值已放开（0/0，真人式不限），这两道闸本身还在，显式收紧后再测
    rt.save_config("emoji", {**DEFAULTS, "max_per_turn": 1, "min_interval_sec": 10})
    ctx = ctx_for("v4")
    assert asyncio.run(send.run({"query": "开心"}, ctx))["ok"]
    out = asyncio.run(send.run({"query": "开心"}, ctx))
    assert out["ok"] is False and "本轮已发过" in out["error"], out
    out = asyncio.run(send.run({"query": "开心"}, ctx_for("v4")))
    assert out["ok"] is False and "刚发过表情" in out["error"], out

    # 投喂入库：识图写描述 + 补向量 + 内容去重
    src = ROOT / "temp" / "in.gif"
    src.write_bytes(b"GIF89a")
    out = asyncio.run(save.run({"source": str(src)}, ctx_for("v5")))
    assert out["ok"] and out["desc"] == "猫猫捂脸 很无语", out
    name = out["name"]
    assert name.endswith(".gif") and (root / name).is_file(), out
    out2 = asyncio.run(save.run({"source": str(src)}, ctx_for("v5")))
    assert out2["ok"] and "已经在库里" in out2["note"], out2
    # 识图描述里的「捂脸」让这张成为「无语捂脸」的唯一最优，而不是跟旧素材打平
    out = asyncio.run(send.run({"query": "无语捂脸"}, ctx_for("v6")))
    assert out["ok"] and out["emoji"]["name"] == name, out
    assert out["emoji"]["score"] == 1.0, out

    # 只收 temp 下的图；desc 传了就覆盖识图
    out = asyncio.run(save.run({"source": str(root / "stickers" / "rock.png")}, ctx_for("v7")))
    assert out["ok"] is False and "只能收藏 temp" in out["error"], out
    (ROOT / "temp" / "two.gif").write_bytes(b"GIF89b")
    out = asyncio.run(save.run({"source": str(ROOT / "temp" / "two.gif"),
                               "desc": "晚安，月亮睡了"}, ctx_for("v7")))
    assert out["ok"] and out["desc"] == "晚安，月亮睡了", out
    out = asyncio.run(send.run({"query": "道一声晚安"}, ctx_for("v8")))
    assert out["ok"] and out["emoji"]["desc"] == "晚安，月亮睡了", out
    storage.close()
    gc.collect()


def scenario_keyword():
    """未配 embedding：不生成向量，按字面二元组挑图。"""
    storage, rt, lib, bot, _ = make(with_memory=False)
    send = SendEmoji(rt, lib)
    root = ROOT / "tool" / "emoji"
    root.mkdir(parents=True, exist_ok=True)
    (root / "无语_翻白眼.gif").write_bytes(b"GIF89a")
    (root / "开心_猫猫.gif").write_bytes(b"GIF89a")
    assert all(it["vec"] is None for it in asyncio.run(lib.items()))
    out = asyncio.run(send.run({"query": "无语"}, ctx_for("k1")))
    assert out["ok"] and out["emoji"]["name"] == "无语_翻白眼.gif", out
    out = asyncio.run(send.run({"query": "完全无关的话"}, ctx_for("k2")))
    assert out["ok"] is False and "库里没有贴近" in out["error"], out
    assert (root / "index.json").read_text(encoding="utf-8").count('"vec"') == 0
    # 没配 embedding 就根本不落向量文件（派生缓存只在真算出向量时才写）
    assert not (root / "vectors.json").exists() or \
        json.loads((root / "vectors.json").read_text(encoding="utf-8"))["vectors"] == {}
    storage.close()
    gc.collect()


def scenario_v2_migration():
    """旧索引（v2 的 moods 词表 + source 字段）折成 desc，向量重算，落盘升级为 v4。"""
    storage, rt, lib, bot, mem = make()
    root = ROOT / "tool" / "emoji"
    (root / "stickers").mkdir(parents=True, exist_ok=True)
    (root / "stickers" / "a.gif").write_bytes(b"GIF89a")
    (root / "index.json").write_text(
        '{"version": 2, "items": [{"file": "stickers/a.gif", "moods": ["无语", "翻白眼"],'
        ' "source": "builtin", "added_at": "2026-01-01T00:00:00"}]}', encoding="utf-8")
    it = asyncio.run(lib.items())[0]
    assert it["desc"] == "无语 翻白眼" and it["added_at"] == "2026-01-01T00:00:00", it
    assert "source" not in it and set(it) == {"file", "desc", "added_at", "vec",
                                              "use_count", "last_used_at"}, it
    assert it["vec"] is not None and mem.calls == 1, (it["vec"], mem.calls)
    out = asyncio.run(SendEmoji(rt, lib).run({"query": "无语"}, ctx_for("m1")))
    assert out["ok"] and out["emoji"]["name"] == "a.gif", out
    assert '"version": 4' in (root / "index.json").read_text(encoding="utf-8")
    storage.close()
    gc.collect()


def scenario_limits():
    """识图没开时用文件名兜底；整库达到 max_stickers 上限后拒收。"""
    storage, rt, lib, bot, _ = make(vision=FakeVision(enabled=False))
    save = SaveEmoji(rt, lib)
    (ROOT / "temp" / "一.gif").write_bytes(b"A")
    out = asyncio.run(save.run({"source": str(ROOT / "temp" / "一.gif")}, ctx_for("l1")))
    assert out["ok"] and out["desc"] == "一", out
    rt.save_config("emoji", {**DEFAULTS, "max_stickers": 1})
    (ROOT / "temp" / "二.gif").write_bytes(b"B")
    out = asyncio.run(save.run({"source": str(ROOT / "temp" / "二.gif")}, ctx_for("l1")))
    assert out["ok"] is False and "上限" in out["error"], out
    storage.close()
    gc.collect()


def scenario_usage():
    """只读浏览不写盘不嵌入；同档里先躲开刚发过的、再挑用得最少的那张；没贴的附上邻近项。"""
    storage, rt, lib, bot, mem = make()
    send = SendEmoji(rt, lib)
    root = ROOT / "tool" / "emoji"
    root.mkdir(parents=True, exist_ok=True)
    (root / "无语_翻白眼.gif").write_bytes(b"A")
    (root / "无语_摊手.gif").write_bytes(b"B")
    (root / "usage.json").write_text(
        json.dumps({"usage": {"无语_翻白眼.gif": {"use_count": 3,
                                                  "last_used_at": "2026-10-01T00:00:00"}}},
                   ensure_ascii=False), encoding="utf-8")
    parts = {p: (p.stat().st_mtime_ns if p.exists() else 0)
             for p in (root / "index.json", root / "vectors.json", root / "usage.json")}

    # 浏览：两张打平（描述都只含「无语」），只用得少的那张；没算向量也不算，索引也没落盘
    browsed = asyncio.run(lib.rows())
    assert {it["file"]: it["use_count"] for it in browsed} == {"无语_翻白眼.gif": 3,
                                                              "无语_摊手.gif": 0}, browsed
    assert all(it["vec"] is None for it in browsed), browsed
    assert mem.calls == 0, mem.calls
    for p, stamp in parts.items():
        assert (p.stat().st_mtime_ns if p.exists() else 0) == stamp, p.name

    out = asyncio.run(send.run({"query": "无语"}, ctx_for("u1")))
    assert out["ok"] and out["emoji"]["name"] == "无语_摊手.gif", out
    usage = json.loads((root / "usage.json").read_text(encoding="utf-8"))["usage"]
    assert usage["无语_摊手.gif"]["use_count"] == 1, usage
    assert usage["无语_摊手.gif"]["last_used_at"], usage
    assert usage["无语_翻白眼.gif"]["use_count"] == 3, usage
    # 聊天这一次才把新图补进索引、把缺的向量算出来（一批素材描述 + 一次 query）
    assert mem.calls == 2, mem.calls
    assert json.loads((root / "index.json").read_text(encoding="utf-8"))["version"] == 4

    # 放开限流让同一个会话连发：第二张躲开刚发过的那张，哪怕它用得已经更多
    rt.save_config("emoji", {**DEFAULTS, "min_interval_sec": 0, "max_per_turn": 3})
    ctx = ctx_for("u2")
    assert asyncio.run(send.run({"query": "无语"}, ctx))["emoji"]["name"] == "无语_摊手.gif"
    out = asyncio.run(send.run({"query": "无语"}, ctx))
    assert out["emoji"]["name"] == "无语_翻白眼.gif", out
    usage = json.loads((root / "usage.json").read_text(encoding="utf-8"))["usage"]
    assert usage["无语_翻白眼.gif"]["use_count"] == 4, usage
    # 统计是落盘的：换一个库对象（相当于重启）还认这些次数
    reloaded = {r["file"]: r["use_count"] for r in asyncio.run(EmojiLibrary(rt).rows())}
    assert reloaded == {"无语_翻白眼.gif": 4, "无语_摊手.gif": 2}, reloaded

    # 库里没有贴的：明说没有，并把相近的几张说法回给模型
    out = asyncio.run(send.run({"query": "开心"}, ctx_for("u3")))
    assert out["ok"] is False and "库里没有贴近" in out["error"], out
    assert {r["name"] for r in out["near"]} == {"无语_翻白眼.gif", "无语_摊手.gif"}, out
    assert all(r["score"] < DEFAULTS["min_score"] for r in out["near"]), out
    storage.close()
    gc.collect()


def main():
    scenario_v2_migration()
    scenario_keyword()
    scenario_limits()
    scenario_usage()
    scenario_vector()
    print("[PASS] sticker_library  向量挑图/只读浏览/使用轮动/邻近项/识图入库/v2 迁移/改描述重算/限流")
    print("ALL PASS")


if __name__ == "__main__":
    main()
