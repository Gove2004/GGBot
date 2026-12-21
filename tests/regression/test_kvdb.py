"""kvdb 的回归：存/取/列/删、按会话隔离、上限、前缀序列与重启不丢（全程离线）。

盯的是「拿它做天天数据」这条路能不能走通：
- 键带日期时 kv_list 取前缀就是一条时间序的序列；
- kv_set 返回 old，算增量不用再多一次 get；
- 前缀里的 % 和 _ 按字面量匹配，不当通配符；
- 超上限是明确报错，不静默截断/挤掉旧数据（存进去的东西必须还是原样）；
- 各会话读写自己的命名空间，别群的同名键互不可见。
"""

import asyncio
import atexit
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tool.kvdb._kv_store import KVStore
from tool.kvdb.kvdb import DEFAULT_CONFIG, get_tools

ROOT = Path(__file__).resolve().parent / "_kvdb_test"
shutil.rmtree(ROOT, ignore_errors=True)
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))
ROOT.mkdir(parents=True)

GROUP = "group:g_kv"
OTHER = "group:g_other"


class FakeRT:
    """只给 kvdb 用到的两样：数据目录 + 一份配置。"""

    def __init__(self, **over):
        self.over = over

    def data_dir(self, name):
        assert name == "kvdb", name
        d = ROOT / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    def load_config(self, name, defaults=None):
        assert name == "kvdb", name
        return {**(defaults or DEFAULT_CONFIG), **self.over}


def tools(**over):
    return {t.name: t for t in get_tools(FakeRT(**over))}


def ctx(sid=GROUP, level=2):
    return {"session_id": sid, "actor": {"openid": "u_alice", "name": "小明", "level": level}}


async def call(ts, name, args, sid=GROUP):
    return await ts[name].run(args, ctx(sid))


async def test_set_get_roundtrip():
    ts = tools()
    r = await call(ts, "kv_set", {"key": "网站价格:2026-11-01", "value": "199"})
    assert r["ok"] and r["created"] and r["old"] is None, r
    g = await call(ts, "kv_get", {"key": "网站价格:2026-11-01"})
    assert g["ok"] and g["found"] and g["value"] == "199" and g["updated_at"], g

    # 覆盖：old 就是被覆盖前的值，算增量一次调用就够
    r = await call(ts, "kv_set", {"key": "网站价格:2026-11-01", "value": "259"})
    assert r["ok"] and not r["created"] and r["old"] == "199", r
    assert (await call(ts, "kv_get", {"key": "网站价格:2026-11-01"}))["value"] == "259"

    # 没存过的键不能当成 0
    g = await call(ts, "kv_get", {"key": "查无此键"})
    assert g["ok"] and g["found"] is False and g["value"] is None, g

    # 数字与对象都按文本存进去（模型传什么都能落库）
    assert (await call(ts, "kv_set", {"key": "计数", "value": 42}))["value"] == "42"
    r = await call(ts, "kv_set", {"key": "多字段", "value": {"pv": 10, "uv": 3}})
    assert r["ok"] and '"pv"' in r["value"], r
    print("OK: 存取与覆盖返回旧值")


async def test_session_isolation():
    ts = tools()
    await call(ts, "kv_set", {"key": "同名键", "value": "本群"})
    # 别群读不到本群的同名键（按会话隔离）
    other = await call(ts, "kv_get", {"key": "同名键"}, sid=OTHER)
    assert other["found"] is False and other["value"] is None, other
    # 别群写自己的同名键，不影响本群
    await call(ts, "kv_set", {"key": "同名键", "value": "别的群"}, sid=OTHER)
    assert (await call(ts, "kv_get", {"key": "同名键"}))["value"] == "本群"
    assert (await call(ts, "kv_get", {"key": "同名键"}, sid=OTHER))["value"] == "别的群"
    assert (await call(ts, "kv_list", {"prefix": "同名键"}, sid=OTHER))["shown"] == 1
    # 没有会话标识就拒绝：按会话台账依赖会话
    for name, args in (("kv_set", {"key": "无会话键", "value": "v"}), ("kv_get", {"key": "无会话键"}),
                       ("kv_list", {}), ("kv_del", {"key": "无会话键"})):
        r = await ts[name].run(args, {"actor": {"openid": "u", "level": 5}})
        assert not r["ok"] and "会话" in r["error"], (name, r)
    print("OK: 按会话隔离，别群同名键互不可见，无会话拒绝")


async def test_prefix_series_and_escaping():
    ts = tools()
    for day, val in (("2026-11-03", "300"), ("2026-11-01", "100"), ("2026-11-02", "200")):
        await call(ts, "kv_set", {"key": f"日数据:{day}", "value": val})
    await call(ts, "kv_set", {"key": "别的指标:2026-11-01", "value": "9"})
    r = await call(ts, "kv_list", {"prefix": "日数据:"})
    assert [i["key"] for i in r["items"]] == [
        "日数据:2026-11-01", "日数据:2026-11-02", "日数据:2026-11-03"], r
    assert [i["value"] for i in r["items"]] == ["100", "200", "300"], r

    # 前缀里的 _ 和 % 是字面量，不是 LIKE 通配符
    await call(ts, "kv_set", {"key": "a_b:1", "value": "x"})
    await call(ts, "kv_set", {"key": "axb:1", "value": "y"})
    keys = [i["key"] for i in (await call(ts, "kv_list", {"prefix": "a_b:"}))["items"]]
    assert keys == ["a_b:1"], keys
    await call(ts, "kv_set", {"key": "100%:1", "value": "x"})
    await call(ts, "kv_set", {"key": "100abc:1", "value": "y"})
    keys = [i["key"] for i in (await call(ts, "kv_list", {"prefix": "100%:"}))["items"]]
    assert keys == ["100%:1"], keys

    # limit 有上限，列表里的长值只给一小段（全值走 kv_get）
    ts2 = tools(max_list_items=2, list_value_chars=10)
    r = await call(ts2, "kv_list", {"prefix": "日数据:", "limit": 99})
    assert r["shown"] == 2 and r["total"] >= 3, r
    long = "字" * 500
    await call(ts2, "kv_set", {"key": "长值", "value": long})
    item = (await call(ts2, "kv_list", {"prefix": "长值"}))["items"][0]
    assert len(item["value"]) < len(long), item
    assert (await call(ts2, "kv_get", {"key": "长值"}))["value"] == long, "列表截断不能动库里存的值"
    print("OK: 前缀取日序列、通配符按字面量、列表截断不改库")


async def test_caps_are_explicit():
    ts = tools(max_keys=2, max_key_chars=5, max_value_chars=10)
    caps = "group:g_caps"
    # 按会话台账：先清掉这个会话命名空间里的键，条数上限才从空库算（直接走存储层，不受键长上限拦）
    cleaner = KVStore(FakeRT())
    for item in cleaner.list(caps, "", 1000):
        cleaner.delete(caps, item["key"])
    cleaner.close()

    async def put(args):
        return await ts["kv_set"].run(args, ctx(caps))

    assert not (await put({"key": "", "value": "v"}))["ok"]
    assert not (await put({"key": "这个键名超过五个字", "value": "v"}))["ok"]
    assert not (await put({"key": "带\n换行", "value": "v"}))["ok"]
    r = await put({"key": "k", "value": "超" * 11})
    assert not r["ok"] and "太长" in r["error"], r
    assert not (await put({"key": "k", "value": None}))["ok"]

    async def rest(name, args):
        return await ts[name].run(args, ctx(caps))

    await put({"key": "k1", "value": "1"})
    await put({"key": "k2", "value": "2"})
    r = await put({"key": "k3", "value": "3"})
    assert not r["ok"] and "上限" in r["error"], r
    # 覆盖已有的键不受条数上限拦（不是新增）
    assert (await put({"key": "k1", "value": "9"}))["ok"]
    # 删掉一条才腾出位置；删不存在的键也算成功
    assert (await rest("kv_del", {"key": "k2"}))["deleted"] is True
    assert (await rest("kv_del", {"key": "k2"}))["ok"]
    assert (await rest("kv_del", {"key": "k2"}))["deleted"] is False
    assert (await put({"key": "k3", "value": "3"}))["ok"]
    assert (await rest("kv_get", {"key": "k2"}))["found"] is False
    print("OK: 超限明确报错，不静默截断或挤掉旧数据")


async def test_survives_restart():
    ts = tools()
    await call(ts, "kv_set", {"key": "重启前", "value": "还在"})
    # 换一个 store 实例（相当于进程重启）读同一个库文件、同一个会话命名空间
    store2 = KVStore(FakeRT())
    assert store2.get(GROUP, "重启前")["value"] == "还在"
    assert store2.get(GROUP, "重启前") is not None
    store2.close()
    wal = ROOT / "kvdb" / "kv.db-wal"
    assert not wal.exists() or not wal.read_bytes(), "收尾后 WAL 该归并回主库"
    print("OK: 重启不丢，收尾归并 WAL")


async def test_schema_and_levels():
    ts = tools()
    assert set(ts) == {"kv_set", "kv_get", "kv_list", "kv_del"}, ts
    for t in ts.values():
        assert t.category == "" or t.category == "kvdb", t.category
        assert t.data_name == "kvdb" and t.min_level == 2, t.name
        assert t.schema()["function"]["name"] == t.name
    # 只有 kv_set 承担配置与启停，另外三个跟着同一份 config.json
    assert ts["kv_set"].config_owner and ts["kv_set"].toggleable
    for name in ("kv_get", "kv_list", "kv_del"):
        assert not ts[name].config_owner and not ts[name].toggleable, name
    print("OK: 四个工具共用一份配置与数据目录")


asyncio.run(test_set_get_roundtrip())
asyncio.run(test_session_isolation())
asyncio.run(test_prefix_series_and_escaping())
asyncio.run(test_caps_are_explicit())
asyncio.run(test_survives_restart())
asyncio.run(test_schema_and_levels())
print("ALL PASS")