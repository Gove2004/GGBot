"""日程时间规则的回归：when 写法、repeat 归一、下一场怎么算（全离线，不碰库也不碰 QQ）。

时间解析全项目只有 ggbot/core/schedule/rules.py 这一份——面板改时间是日期选择器算出的绝对秒，
不吃这套语法，所以这里只需要盯住这一份实现。

覆盖：
- parse_when 只认固定写法；「18:30」过了今天就说明天
- parse_rule 认中英两种说法；monthly 把「几号」钉进规则串；every:Nm 是间隔轮询
- rule_seconds 与 rule_label 用同一个口径（下限校验、日志、面板都靠它）
- advance 从**原本那一格**往后推，钟点不漂；weekdays 跳过周六日
- monthly:31 一路 clamp 到当月最后一天，但下个月又回到 31 号（不锯齿式漂移）
"""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ggbot.core.schedule.rules import (REPEAT_HELP, WHEN_HELP, advance, fmt_due, parse_rule,
                                       parse_when, rule_label, rule_seconds, span_text)


def ts(y, m, d, h=8, mi=0) -> int:
    return int(datetime(y, m, d, h, mi).timestamp())


def hm(t: int) -> str:
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M")


# ---- parse_when ----
now = int(datetime.now().timestamp())
got, err = parse_when("+30m")
assert not err and abs(got - (now + 1800)) <= 2, (got, err)
got, err = parse_when("+2h")
assert not err and abs(got - (now + 7200)) <= 2, (got, err)
got, err = parse_when("+1d")
assert not err and abs(got - (now + 86400)) <= 2, (got, err)

got, err = parse_when("2030-05-06 09:00")
assert not err and got == ts(2030, 5, 6, 9), (got, err)
got, err = parse_when("2030-05-06T09:00:30")  # T 分隔和带秒都吃得下
assert not err and got == ts(2030, 5, 6, 9) + 30, (got, err)
got, err = parse_when("18：30")  # 中文冒号
assert not err and hm(got).endswith("18:30"), (got, err)

# 只说时刻：还没到就是今天，过了就是明天
due, _ = parse_when("23:59")
assert hm(due).endswith("23:59") and datetime.fromtimestamp(due) > datetime.now(), due
due, _ = parse_when("00:01")
assert datetime.fromtimestamp(due) > datetime.now() and (due - now) <= 86400, due

for bad in ("", "   ", "明天下午三点", "13-01 09:00", "2030-13-01 09:00", "2030-02-30 09:00", "+3w"):
    got, err = parse_when(bad)
    assert err and got == 0, (bad, got, err)
assert WHEN_HELP in parse_when("")[1]
print("OK: when 只认固定写法，越界与自然语言都挡回")

# ---- parse_rule ----
for word, want in [("daily", "daily"), ("每天", "daily"), ("Everyday", "daily"),
                   ("weekdays", "weekdays"), ("工作日", "weekdays"),
                   ("weekly", "weekly"), ("每周", "weekly"),
                   ("every:30m", "every:30m"), ("every:2h", "every:2h"),
                   ("every:1d", "every:1d"), ("every:120m", "every:120m"),
                   ("", ""), ("once", ""), ("一次性", ""), ("none", "")]:
    rule, err = parse_rule(word, ts(2026, 3, 5, 8))
    assert not err and rule == want, (word, rule, err)

# 月周期把号数钉死在串里：1 月 31 号排的叫 monthly:31，不是 monthly
rule, err = parse_rule("monthly", ts(2026, 1, 31, 9))
assert not err and rule == "monthly:31", (rule, err)
assert parse_rule("每月", ts(2026, 12, 1, 9))[0] == "monthly:1"
for bad in ("瞎写", "every other day", "every:", "every:30s", "年"):
    rule, err = parse_rule(bad, ts(2026, 3, 5))
    assert err and rule == "", (bad, rule, err)
assert REPEAT_HELP in parse_rule("瞎写", ts(2026, 3, 5))[1]
assert "every:30m" in parse_rule("every:30s", ts(2026, 3, 5))[1], "间隔写错要当场纠正单位"
print("OK: repeat 归一，monthly 钉号，every 认单位")

# ---- rule_seconds：只有 every 是固定间隔 ----
assert [rule_seconds(r) for r in ("", "daily", "weekdays", "weekly", "monthly:31")] == [0] * 5
assert rule_seconds("every:30m") == 1800
assert rule_seconds("every:2h") == 7200
assert rule_seconds("every:1d") == 86400
assert rule_seconds("every:120m") == 7200, "不做单位归一，秒数说了算"
print("OK: every 的间隔秒数一份口径")

# ---- rule_label ----
assert [rule_label(r) for r in ("", "daily", "weekdays", "weekly", "monthly:31",
                               "every:30m", "every:2h", "every:1d")] == \
    ["一次性", "每天", "工作日", "每周", "每月31号", "每30分", "每2小时", "每1天"], \
    [rule_label(r) for r in ("", "daily", "weekdays", "weekly", "monthly:31",
                             "every:30m", "every:2h", "every:1d")]
print("OK: 规则串说回人话")

# ---- advance：从原本那一格往后推 ----
assert advance(ts(2026, 3, 5, 8), "") == 0, "一次性没有下一场"
assert advance(ts(2026, 3, 5, 8), "daily") == ts(2026, 3, 6, 8), "每天=+1 天，钟点不动"
assert advance(ts(2026, 3, 5, 8, 30), "daily") == ts(2026, 3, 6, 8, 30), "晚发两分钟也不漂钟点"
assert advance(ts(2026, 3, 5, 8), "weekly") == ts(2026, 3, 12, 8)
assert advance(ts(2026, 3, 5, 8), "every:30m") == ts(2026, 3, 5, 8, 30), "间隔项从上一场加间隔"

# 2026-03-05 是周四，03-06 周五，周末跳过 → 周一
assert datetime(2026, 3, 5).weekday() == 3
assert advance(ts(2026, 3, 5, 8), "weekdays") == ts(2026, 3, 6, 8)
assert advance(ts(2026, 3, 6, 8), "weekdays") == ts(2026, 3, 9, 8), "周五下一场是周一"
assert advance(ts(2026, 3, 7, 8), "weekdays") == ts(2026, 3, 9, 8), "周六排上来也是周一"

# 月末：31 号在二月被 clamp，但三月又回到 31 号——不是一路漂成 28
t = ts(2026, 1, 31, 9)
chain = []
for _ in range(5):
    t = advance(t, "monthly:31")
    chain.append(datetime.fromtimestamp(t).strftime("%m-%d"))
assert chain == ["02-28", "03-31", "04-30", "05-31", "06-30"], chain

# 跨年：12 号的月周期下一场落到次年 1 月
assert advance(ts(2026, 12, 5, 8), "monthly:5") == ts(2027, 1, 5, 8)
assert advance(ts(2026, 12, 20, 8), "weekly") == ts(2026, 12, 27, 8)
assert advance(ts(2026, 3, 5, 8), "monthly:31") == ts(2026, 4, 30, 8)
assert advance(ts(2026, 3, 5, 8), "unknown:1") == 0, "认不出的规则按跑完处理"
print("OK: 下一场从原定那一格推，周末跳过、月末 clamp、跨年不断")

# ---- 显示口径 ----
assert fmt_due(ts(2026, 3, 5, 8)) == "2026-03-05 08:00 星期四", fmt_due(ts(2026, 3, 5, 8))
assert fmt_due(None) == "—" and fmt_due("瞎写") == "—"
assert span_text(59) == "不到一分钟"
assert span_text(3600) == "1小时"
assert span_text(3660) == "1小时1分"
assert span_text(90060) == "1天1小时", span_text(90060)
assert span_text(-5) == "不到一分钟", "负数不写成 -5秒"
print("OK: 时间与时长显示")
