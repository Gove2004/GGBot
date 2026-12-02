"""预写日记：一天一条时间线，块只有 start / end / event。

0 点后第一次用到时生成；白天可追加/改写；当前块只给请求尾部一行。
生成时读最近几条长期记忆做种子：醒来、走神、睡前各落一处，像是把记得的事
带进了一场梦。仍然是纯规则 + 日期种子，不调模型，稳定、可复现、零运行时成本。
"""

from __future__ import annotations

import random
import re
from datetime import datetime

DAY_FMT = "%Y-%m-%d"
MINUTE_FMT = "%H:%M"
_ID_TAG_RE = re.compile(r"#[0-9A-Fa-f]{4,}")


def today(now: datetime | None = None) -> str:
    return (now or datetime.now()).strftime(DAY_FMT)


def _minutes(text: str) -> int:
    """HH:MM → 当天分钟数；24:00 记作 1440。"""
    if text == "24:00":
        return 1440
    h, m = text.split(":")
    return int(h) * 60 + int(m)


def _clock(minutes: int) -> str:
    if minutes >= 1440:
        return "24:00"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _block(start: str, end: str, event: str) -> dict:
    return {"start": start, "end": end, "event": event}


def _day_bounds(day: str) -> tuple[int, int]:
    """本地日期 → [当天 0 点, 次日 0 点) 的 unix 秒。"""
    start = int(datetime.strptime(day, DAY_FMT).timestamp())
    return start, start + 86400


def _block_ts(day: str, text: str) -> int:
    """`HH:MM` → unix 秒；24:00 落在次日 0 点。"""
    if text == "24:00":
        return _day_bounds(day)[1]
    return int(datetime.strptime(f"{day} {text}", "%Y-%m-%d %H:%M").timestamp())


def _ts_clock(ts) -> str:
    return datetime.fromtimestamp(int(ts)).strftime(MINUTE_FMT)


def _rows_to_blocks(rows: list[dict]) -> list[dict]:
    """plan 日程 → blocks；结束落在 0 点写成 24:00，保持原时间线格式。"""
    blocks = []
    for r in sorted(rows, key=lambda x: int(x["start_ts"])):
        end = _ts_clock(r["end_ts"]) if r.get("end_ts") else "24:00"
        blocks.append(_block(_ts_clock(r["start_ts"]), "24:00" if end == "00:00" else end,
                             str(r.get("content") or "")))
    return blocks


def _read_day_blocks(storage, day: str) -> list[dict] | None:
    """优先读 plan 日程，没有时回退 life_days（双读过渡）。"""
    lister = getattr(storage, "list_day_plans", None)
    if lister is not None:
        try:
            start, end = _day_bounds(day)
            rows = lister(start, end)
        except Exception:  # noqa: BLE001 - 旧库/替身存储没有这一层时回退
            rows = None
        if rows:
            return _rows_to_blocks(rows)
    getter = getattr(storage, "get_life_day", None)
    if getter is None:
        return None
    row = getter(day)
    return list(row.get("blocks") or []) if row else None


def _writes_of(storage, day: str) -> int:
    getter = getattr(storage, "get_life_day", None)
    if getter is None:
        return 0
    row = getter(day) or {}
    return int(row.get("writes") or 0)


def _save_day_blocks(storage, day: str, blocks: list[dict], writes: int) -> None:
    """双写：life_days 留作回滚，plan 日程作为主读。"""
    saver = getattr(storage, "save_life_day", None)
    if saver is not None:
        saver(day, blocks, writes=writes)
    sync = getattr(storage, "sync_day_plans", None)
    if sync is not None:
        start, end = _day_bounds(day)
        items = [{"start_ts": _block_ts(day, b["start"]), "end_ts": _block_ts(day, b["end"]),
                  "content": b["event"]} for b in blocks]
        sync(start, end, items)


def _seed_text(text) -> str:
    """记忆原文进日记前先清理：去掉 `昵称#id` 的稳定 id 尾巴，压平空白。

    不截断——日记是给自己看的，半句话比长一点更难受；记忆本身已有长度上限。
    """
    s = _ID_TAG_RE.sub("", " ".join(str(text or "").split()))
    return " ".join(s.split()).strip()


def memory_seeds(storage, limit: int = 12) -> list[str]:
    """取最近几条记忆当生成种子；存储没这一层或读失败就退回纯模板。"""
    lister = getattr(storage, "list_memories", None)
    if lister is None:
        return []
    try:
        rows = lister(None, limit)
    except Exception:  # noqa: BLE001 - 日记生成失败不能拖垮作息
        return []
    return [s for s in (_seed_text(r.get("content")) for r in rows or []) if s]


def _template(day: str, seeds: list[str] | None = None) -> list[dict]:
    """按日期种子挑一套低细节生活，不写学校/公司/城市/亲友。

    有记忆种子时，挑三条分别放进睡觉、上午和夜里：不是复述记忆，而是让它
    出现在走神和梦里，像人带着昨天的事醒过来。
    """
    rng = random.Random(day)
    lunch = rng.choice(["土豆粉", "盖饭", "面", "饺子", "炒饭"])
    dinner = rng.choice(["家常菜", "面", "粥和小菜", "剩饭热一下"])
    outside = rng.choice(["出去走了一圈", "下楼买了点东西", "在窗边站了会儿"])
    evening = rng.choice(["听歌，回消息", "追剧", "刷了会儿手机", "看了会儿书"])
    late = rng.choice(["准备睡", "洗漱，准备睡", "关灯躺下"])
    blocks = [
        _block("00:00", "07:50", "睡觉"),
        _block("07:50", "08:30", "起床，洗漱"),
        _block("08:30", "12:00", "上午有事，回消息慢"),
        _block("12:00", "13:00", f"午饭吃了{lunch}"),
        _block("13:00", "14:00", "午休，刷了会儿手机"),
        _block("14:00", "17:30", "下午忙"),
        _block("17:30", "18:30", outside),
        _block("18:30", "19:30", f"晚饭，{dinner}"),
        _block("19:30", "23:30", evening),
        _block("23:30", "24:00", late),
    ]
    # 周末把上午那块松一点，仍然不写具体身份
    if datetime.strptime(day, DAY_FMT).weekday() >= 5:
        blocks[2] = _block("08:30", "12:00", "上午没什么事，赖了会儿")
    pool = [s for s in (seeds or []) if s]
    if pool:
        rng.shuffle(pool)
        picks = pool[:3]
        blocks[0] = _block("00:00", "07:50", f"睡觉，梦到一些旧事：{picks[0]}")
        if len(picks) > 1:
            blocks[2] = _block("08:30", "12:00", f"上午有些走神，想起{picks[1]}")
        if len(picks) > 2:
            blocks[8] = _block("19:30", "23:30", f"{evening}，脑子里冒出{picks[2]}")
    return blocks


def validate(blocks: list[dict]) -> str | None:
    """校验时间线；返回错误文案，合法返回 None。"""
    if not blocks:
        return "日记是空的"
    last_end = 0
    for b in blocks:
        try:
            start, end = _minutes(str(b["start"])), _minutes(str(b["end"]))
        except (KeyError, ValueError):
            return "时间格式不对"
        if end <= start:
            return "结束时间必须晚于开始时间"
        if start < last_end:
            return "时间块重叠或顺序不对"
        last_end = end
    if last_end < 1440:
        return "没有覆盖到 24:00"
    return None


def generate(day: str, seeds: list[str] | None = None) -> list[dict]:
    blocks = _template(day, seeds)
    err = validate(blocks)
    if err:
        raise ValueError(err)
    return blocks


def ensure_day(storage, day: str, seeds: list[str] | None = None) -> dict:
    """当天没有就生成；已有直接返回。重复调用只落一次库。

    seeds 不给时现读最近记忆：新的一天第一次被用到时，把记得的事带进预写稿。
    生成结果同时写成 plan 日程（chat 上下文主读）与 life_days（回滚用）。
    """
    blocks = _read_day_blocks(storage, day)
    if blocks:
        return {"day": day, "blocks": blocks, "writes": _writes_of(storage, day)}
    if seeds is None:
        seeds = memory_seeds(storage)
    blocks = generate(day, seeds)
    _save_day_blocks(storage, day, blocks, 0)
    return {"day": day, "blocks": blocks, "writes": 0}


def regenerate(storage, day: str, seeds: list[str] | None = None) -> dict:
    """按当前规则重写一整天；会覆盖当天已写内容，调用方负责确认。"""
    if seeds is None:
        seeds = memory_seeds(storage)
    blocks = generate(day, seeds)
    _save_day_blocks(storage, day, blocks, 0)
    return {"day": day, "blocks": blocks, "writes": 0}


def current(storage, now: datetime | None = None) -> dict | None:
    now = now or datetime.now()
    finder = getattr(storage, "current_plan", None)
    if finder is not None:
        try:
            row = finder(int(now.timestamp()))
        except Exception:  # noqa: BLE001 - 旧库/替身存储没有这一层时回退
            row = None
        if row:
            end = _ts_clock(row["end_ts"]) if row.get("end_ts") else "24:00"
            return {
                "start": _ts_clock(row["start_ts"]),
                "end": "24:00" if end == "00:00" else end,
                "event": str(row.get("content") or ""),
                "day": datetime.fromtimestamp(int(row["start_ts"])).strftime(DAY_FMT),
                "schedule_id": int(row["id"]),
                "due_ts": int(row["due_ts"]),
            }
    blocks = _read_day_blocks(storage, today(now))
    if not blocks:
        return None
    day = today(now)
    minute = now.hour * 60 + now.minute
    for b in blocks:
        try:
            if _minutes(b["start"]) <= minute < _minutes(b["end"]):
                return {**b, "day": day}
        except (KeyError, ValueError):
            continue
    return None


def current_line(storage, now: datetime | None = None) -> str:
    b = current(storage, now)
    if not b:
        return ""
    return f"[今天 {b['start']}-{b['end']}] {b['event']}"


def _clock_text(text: str, cn: bool = False) -> str:
    """`08:00` → `8:00`；cn=True 时 → `8点` / `8点30分`。"""
    h, m = (int(x) for x in str(text).split(":"))
    if cn:
        return f"{h}点" if m == 0 else f"{h}点{m}分"
    return f"{h}:{m:02d}"


def entry_text(block: dict) -> str:
    """一块日记 → 四段式注入消息：`8:00|系统0000|日程状态|8点-10点, 晨起跑步`。"""
    event = " ".join(str(block.get("event") or "").split())
    start = _clock_text(block["start"])
    span = f"{_clock_text(block['start'], True)}-{_clock_text(block['end'], True)}"
    return f"{start}|系统0000|日程状态|{span}, {event}"


def current_entry(storage, now: datetime | None = None) -> str:
    """start 注入用的四段式消息：`8:00|系统0000|日程状态|8点-10点, 晨起跑步`。"""
    b = current(storage, now)
    return entry_text(b) if b else ""


def at(storage, day: str, time_text: str) -> dict:
    blocks = _read_day_blocks(storage, day) or []
    minute = _minutes(time_text)
    for i, b in enumerate(blocks):
        try:
            if _minutes(b["start"]) <= minute < _minutes(b["end"]):
                return {
                    "day": day,
                    "block": b,
                    "prev": blocks[i - 1] if i > 0 else None,
                    "next": blocks[i + 1] if i + 1 < len(blocks) else None,
                }
        except (KeyError, ValueError):
            continue
    return {}


def is_sleeping(storage, now: datetime | None = None) -> bool:
    """周期窗口不吵睡觉：当前事件带「睡」就算睡觉；@/私聊/任务仍可叫醒。"""
    b = current(storage, now)
    return bool(b and "睡" in str(b.get("event") or ""))


def write(storage, day: str, start: str, end: str, event: str,
          *, max_writes: int = 6) -> dict:
    """写一条今天的事件：同 start 替换，否则插入；落在单个已有块里就切开那一段。

    预写时间线覆盖 24 小时，所以新事件必然与某块相交；切开后前后两段保留原事件。
    跨多个块、超出每日次数或时间非法才拒绝。
    """
    event = (event or "").strip()
    if not event:
        return {"ok": False, "error": "事件不能为空"}
    if len(event) > 80:
        return {"ok": False, "error": "事件太长（最多 80 字）"}
    try:
        s, e = _minutes(start), _minutes(end)
    except (ValueError, AttributeError):
        return {"ok": False, "error": "时间格式不对"}
    if e <= s:
        return {"ok": False, "error": "结束时间必须晚于开始时间"}
    row_blocks = _read_day_blocks(storage, day)
    if row_blocks is None:
        row_blocks = ensure_day(storage, day)["blocks"]
    blocks = list(row_blocks)
    writes = _writes_of(storage, day)
    if writes >= max(0, int(max_writes)):
        return {"ok": False, "error": f"今天最多写 {max_writes} 次"}
    # 预写时间线覆盖 24 小时，新事件一定落在某块里：把那一块切开，而不是拒绝。
    hits = []
    for i, b in enumerate(blocks):
        try:
            bs, be = _minutes(b["start"]), _minutes(b["end"])
        except (KeyError, ValueError):
            continue
        if s < be and bs < e:
            hits.append((i, bs, be))
    if len(hits) > 1:
        return {"ok": False, "error": "跨了多个时间块，先查 diary_at 再写"}
    if hits:
        i, bs, be = hits[0]
        pieces = []
        if bs < s:
            pieces.append(_block(_clock(bs), _clock(s), blocks[i]["event"]))
        if e < be:
            pieces.append(_block(_clock(e), _clock(be), blocks[i]["event"]))
        blocks[i:i + 1] = pieces
    blocks.append(_block(start, end, event))
    if len(blocks) > 24:
        return {"ok": False, "error": "今天的块太多了，先整理一下"}
    blocks.sort(key=lambda b: _minutes(str(b.get("start", "00:00"))))
    err = validate(blocks)
    if err:
        return {"ok": False, "error": err}
    _save_day_blocks(storage, day, blocks, writes + 1)
    return {"ok": True, "block": _block(start, end, event), "writes": writes + 1}


def delete(storage, day: str, start: str) -> dict:
    """面板删除一块；删完不能破坏 24 小时覆盖，所以拒绝。"""
    row_blocks = _read_day_blocks(storage, day)
    if not row_blocks:
        return {"ok": False, "error": "这一天还没有日记"}
    writes = _writes_of(storage, day)
    blocks = [b for b in row_blocks if b.get("start") != start]
    if len(blocks) == len(row_blocks):
        return {"ok": False, "error": "没有这个时间块"}
    err = validate(blocks)
    if err:
        return {"ok": False, "error": err}
    _save_day_blocks(storage, day, blocks, writes)
    return {"ok": True}
