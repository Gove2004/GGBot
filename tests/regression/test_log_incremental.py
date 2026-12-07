"""日志页增量读取：只追加新字节、轮转/截断失效、尾部半行不提前解析。

面板的日志缓存按 (inode, 文件偏移) 续读。这里直接盯 readers._logs_snapshot：
- 首次读最近 2MB，之后文件追加只把 offset 往后推；
- 重复读同一份文件不再重复出行；
- 轮转/截断/同尺寸改写会让缓存重建，不会把上一份文件串进来；
- 最后一行还没写换行时先不解析，补上换行后只出现一次。
"""

import atexit
import gc
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from ggbot.web.readers import _LOG_CACHE, _logs_snapshot  # noqa: E402

WORK = ROOT / "temp" / "_log_incremental_test"
shutil.rmtree(WORK, ignore_errors=True)
atexit.register(lambda: (gc.collect(), shutil.rmtree(WORK, ignore_errors=True)))
WORK.mkdir(parents=True)
LOG = WORK / "ggbot.log"


def line(ts: str, msg: str) -> str:
    return f"{ts} | INFO  | 系统#0000  | {msg}\n"


def contents(snap: dict) -> list[str]:
    return [x["content"] for x in snap["rows"]]


first = line("2026-12-07 12:00:00,000", "第一行")
second = line("2026-12-07 12:00:01,000", "第二行")
LOG.write_text(first + second, encoding="utf-8")

snap = _logs_snapshot(LOG, "DEBUG", "", "", 400)
assert contents(snap) == ["第一行", "第二行"], snap
cache = _LOG_CACHE[str(LOG)]
assert cache["offset"] == LOG.stat().st_size, (cache["offset"], LOG.stat().st_size)

# 追加只读新字节：offset 前进，旧行不重复
with LOG.open("ab") as f:
    f.write(line("2026-12-07 12:00:02,000", "第三行").encode())
snap = _logs_snapshot(LOG, "DEBUG", "", "", 400)
assert contents(snap) == ["第一行", "第二行", "第三行"], snap
assert _LOG_CACHE[str(LOG)]["offset"] == LOG.stat().st_size

# 没有新内容时复用缓存，仍只有三行
snap = _logs_snapshot(LOG, "DEBUG", "", "", 400)
assert contents(snap) == ["第一行", "第二行", "第三行"], snap

# 尾部半行先不解析；补上换行后只出现一次
with LOG.open("ab") as f:
    f.write(b"2026-12-07 12:00:03,000 | INFO  | \xe7\xb3\xbb\xe7\xbb\x9f#0000  | \xe5\x8d\x8a")
snap = _logs_snapshot(LOG, "DEBUG", "", "", 400)
assert contents(snap)[-1] == "第三行", snap
with LOG.open("ab") as f:
    f.write("行补完\n".encode())
snap = _logs_snapshot(LOG, "DEBUG", "", "", 400)
assert contents(snap).count("半行补完") == 1, snap

# 截断重写：同 inode、尺寸变小也必须重建
LOG.write_text(line("2026-12-07 12:00:04,000", "截断后的新行"), encoding="utf-8")
snap = _logs_snapshot(LOG, "DEBUG", "", "", 400)
assert contents(snap) == ["截断后的新行"], snap

# 轮转：旧文件改名、新文件重建；inode 变化后不能残留旧缓存
LOG.replace(WORK / "ggbot.log.1")
LOG.write_text(line("2026-12-07 12:00:05,000", "轮转后的新文件"), encoding="utf-8")
snap = _logs_snapshot(LOG, "DEBUG", "", "", 400)
assert contents(snap) == ["轮转后的新文件"], snap

print("OK: log incremental tail, partial line, truncate and rotate")
