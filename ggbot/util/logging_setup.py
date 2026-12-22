"""日志系统：多等级、文件轮转、控制台输出、第三方库降噪。

- 输出：temp/logs/ggbot.log（RotatingFileHandler，5MB × 5 备份，追加写、跨重启保留，由轮转封顶体积）+ stderr 控制台
- 格式（所有日志统一）：`时间 | 等级 | 会话 | 内容`
  - 会话列优先取 logger extra={"session": ...}（业务代码显式传入，`群聊#1A2B` 形式）；
    一条回应的每一行（收到、上下文预算、LLM 请求/响应、模型决策、工具调用）
    都必须带上同一个会话标签，否则按会话过滤时会断链
  - 未传时从内容兜底识别（群=xx / 会话X），否则系统#0000（启动、调度等无会话日志）
- 内容前缀约定：收到 [昵称/4位id] @=1|0（入站，@ 只表示这条有没有叫到本机器人，
  被动/主动通道由发送侧决定，这里不重复）、模型…（回合决策）、工具 X（admin=…）（模型调用的工具）、
  发送: 正文（内部通道代发的一条消息，不写 admin——谁在说话看「收到」行与会话列）、
  识图/图片已识别（识图 tokens 与正文各一行）、语音已转写（平台 ASR 结果）、
  上线/下线（作息）
- 同一信息只打一行：描述正文只在「图片已识别」出现，语音转写只在「语音已转写」出现，
  tokens 只在「识图」「LLM 请求/响应」出现，工具参数只在「工具 X（…）」出现，
  发出的正文只在「发送: 」出现
- 发送不再补确认行：一行「发送: 正文」就是记录本身；拦截、降级、发送未成功才另留痕
- LLM 两行只报数量：请求行 = 服务商输入 tokens + 工具/历史/新增三段（本地估算按比例缩放到总数），
  响应行 = 输出 tokens + 缓存命中，不打第 N 次
- 等级：root 按配置设置（默认 DEBUG，可调 INFO/WARNING/ERROR）；set_level 热切换
- DEBUG 用于业务排查；第三方库（botpy/openai/httpx/httpcore2/uvicorn）固定 WARNING，避免连接/报文刷屏
"""

from __future__ import annotations

import contextvars
import logging
import logging.handlers
import re
import secrets
from pathlib import Path

from ggbot.util.session import SYSTEM_LABEL

FMT = "%(asctime)s | %(levelname)-5s | %(session)-10s | %(message)s"

# 当前异步/线程上下文的回合短 ID：由 TurnDecider 在回合开始时生成并绑定，
# 同一回合的入站→上下文→LLM→工具→出站日志都自动带 `[回合 xxxxxx]` 前缀，
# 不改四列日志格式（旧日志与解析器完全兼容），面板/文件里可以直接串成一条链路。
_TURN_ID: contextvars.ContextVar[str] = contextvars.ContextVar("ggbot_turn_id", default="")


def new_turn_id() -> str:
    return secrets.token_hex(3)


def bind_turn_id(turn_id: str):
    return _TURN_ID.set(turn_id)


def reset_turn_id(token) -> None:
    _TURN_ID.reset(token)


def current_turn_id() -> str:
    return _TURN_ID.get()

# 第三方库降噪（它们只在自身 logger 上输出 DEBUG，改代码管不到，只能限等级）
NOISY_LOGGERS = (
    "botpy", "openai", "httpx", "httpx2", "httpcore", "httpcore2", "h11", "hpack",
    "urllib3", "truststore", "anyio", "uvicorn", "uvicorn.error", "uvicorn.access", "asyncio",
)


def clip(text: str, n: int = 80) -> str:
    """日志用截断：超长时保留 n-1 个字符并显式补省略号，避免看起来像话没说完。"""
    t = (text or "").strip()
    return t if len(t) <= n else t[: n - 1] + "…"


def extract_session(content: str) -> str:
    """从日志内容兜底提取会话标识（4 位 id），提取不到归 系统#0000。"""
    m = re.search(r"会话\s*((?:群聊|私聊|系统)#?[0-9A-Za-z]{4,8})", content)
    if m:
        return m.group(1)
    m = re.search(r"群=([^\s,]+)", content)
    if m:
        return "群聊#" + m.group(1)[:4]
    return SYSTEM_LABEL


class SessionFormatter(logging.Formatter):
    """每条日志附加「会话」列：优先业务显式传入，其次从内容兜底提取。"""

    def format(self, record: logging.LogRecord) -> str:
        if not getattr(record, "session", None):
            try:
                record.session = extract_session(record.getMessage())
            except Exception:  # noqa: BLE001
                record.session = SYSTEM_LABEL
        tid = current_turn_id()
        if tid:
            record.msg = f"[回合 {tid}] {record.getMessage()}"
            record.args = ()
        return super().format(record)


def setup_logging(log_file: Path, level: str = "DEBUG", console: bool = True) -> None:
    """初始化根 logger：文件（轮转）+ 可选控制台。幂等，可重复调用。"""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level.upper())

    # 清除已有 handlers，避免重复
    for h in list(root.handlers):
        root.removeHandler(h)
        try:
            h.close()
        except Exception:  # noqa: BLE001
            pass

    formatter = SessionFormatter(FMT)

    # mode 必须显式写 "a"：RotatingFileHandler 在 maxBytes>0 时把传进来的 mode 直接改成 "a"，
    # 写 "w" 不会报错、也永远不会清空，只会让读代码的人以为每次启动是干净的
    fh = logging.handlers.RotatingFileHandler(
        log_file, mode="a", maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    fh.setFormatter(formatter)
    root.addHandler(fh)

    if console:
        ch = logging.StreamHandler()
        ch.setFormatter(formatter)
        root.addHandler(ch)

    # 第三方库降噪
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def set_level(level: str) -> None:
    """热切换根日志等级（Web 面板调用）。"""
    logging.getLogger().setLevel(level.upper())


LEVEL_ORDER = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}


def _line_level(line: str) -> int:
    """取一行开头那列的等级；认不出来返回 0（异常续行、非本格式行）。"""
    parts = line.split(" | ", 2)
    return LEVEL_ORDER.get(parts[1].strip().upper(), 0) if len(parts) > 1 else 0


TAIL_WINDOW_BYTES = 256 * 1024       # 面板每秒都在读：先读最近 256KB，不够再往前扩
TAIL_MAX_WINDOW_BYTES = 2 * 1024 * 1024  # 带筛选的查询最多回溯 2MB，别把 5MB 日志整份读进来


def tail_log(log_file: Path, lines: int | None = 200, level: str = "INFO",
             window_bytes: int | None = None) -> list[str]:
    """日志文件里达到等级门槛（该级**及以上**）的最后 N 行；`lines=None` 表示不截断。

    顺序是先按等级筛、后截断：反过来会在 DEBUG 噪声里只剩最近几行符合的，
    窗口外的日志无论怎么筛都搜不到。没有等级列的行（traceback 续行）跟着上一条的等级，
    不然选了 WARNING 就只剩报错第一行、堆栈正文全没了。

    从文件尾部按字节窗口读，不再整份加载：日志轮转封顶 5MB，每读一次都解析全文的话，
    面板每秒刷新一次就等于每秒扫一遍 5MB。
    """
    if not log_file.exists():
        return []
    try:
        size = log_file.stat().st_size
    except OSError:
        return []
    # 不截断 = 调用方还要自己筛（会话/关键词），直接给足最大回溯窗口
    window = window_bytes or (TAIL_MAX_WINDOW_BYTES if lines is None else TAIL_WINDOW_BYTES)
    threshold = LEVEL_ORDER.get((level or "").upper(), 10)
    while True:
        start = max(0, size - window)
        try:
            with open(log_file, "rb") as f:
                f.seek(start)
                data = f.read()
        except OSError:
            return []
        text = data.decode("utf-8", "replace")
        # 只按 \n 切：splitlines() 还会把 \x85、\u2028 这些正文里的字符当换行，日志行会被腰斩
        raw_lines = text.split("\n")
        if raw_lines and raw_lines[-1] == "":
            raw_lines.pop()
        # 二进制读不会替我们吃掉 CRLF 的 \r，补一次，和文本模式读到的行保持一致
        raw_lines = [ln[:-1] if ln.endswith("\r") else ln for ln in raw_lines]
        if start > 0 and raw_lines:
            raw_lines = raw_lines[1:]  # 起点落在行中间：第一行是半截，丢掉
        if threshold <= 10:
            kept = raw_lines
        else:
            kept = []
            last = 0
            for ln in raw_lines:
                lv = _line_level(ln) or last
                last = lv
                if lv >= threshold:
                    kept.append(ln)
        if (lines is None or len(kept) >= lines or start == 0
                or window >= TAIL_MAX_WINDOW_BYTES):
            return kept[-lines:] if lines else kept
        window = min(TAIL_MAX_WINDOW_BYTES, window * 2)
