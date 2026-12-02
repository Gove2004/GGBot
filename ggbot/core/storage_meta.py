"""持久化层的共享底座：表结构、状态常量与纯函数 helpers。

单独成模块是为了让各域 DAO（storage_dao/）与组合入口（storage.py）都能 import 它，
而不必互相 import 造成循环。这里不碰 sqlite3——连接管理只在 storage.py 一处。
"""

from __future__ import annotations

import json
import re
from datetime import datetime

SCHEMA = """CREATE TABLE IF NOT EXISTS messages(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT,
    role TEXT,
    sender TEXT,
    sender_name TEXT,
    content TEXT,
    attachments TEXT,
    msg_id TEXT,
    msg_seq INTEGER,
    event_id TEXT,
    is_at INTEGER DEFAULT 0,
    passive_ok INTEGER DEFAULT 0,
    read_state TEXT NOT NULL DEFAULT 'unread',
    reply_state TEXT NOT NULL DEFAULT 'none',
    ts TEXT
);
CREATE TABLE IF NOT EXISTS sessions(
    id TEXT PRIMARY KEY,
    key TEXT UNIQUE,
    scene TEXT,
    archived_upto INTEGER DEFAULT 0,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS reply_anchors(
    session_id TEXT NOT NULL,
    msg_id TEXT NOT NULL,
    event_id TEXT,
    scene TEXT,
    next_seq INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT,
    updated_at TEXT,
    PRIMARY KEY(session_id, msg_id)
);
CREATE TABLE IF NOT EXISTS sends(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT,
    msg_id TEXT,
    msg_seq INTEGER,
    via TEXT,
    kind TEXT,
    ok INTEGER NOT NULL DEFAULT 1,
    detail TEXT,
    ts TEXT
);
CREATE TABLE IF NOT EXISTS memories(
    id TEXT PRIMARY KEY,
    session_id TEXT,
    type TEXT,
    content TEXT,
    embedding BLOB,
    importance INTEGER DEFAULT 1,
    ts TEXT,
    subject TEXT,
    subject_id TEXT,
    source_session TEXT,
    source_msg_id TEXT,
    scope TEXT NOT NULL DEFAULT 'global',
    hit_count INTEGER DEFAULT 0,
    last_hit_at TEXT,
    expires_at TEXT
);
CREATE TABLE IF NOT EXISTS actors(
    openid TEXT PRIMARY KEY,
    name TEXT,
    level INTEGER NOT NULL DEFAULT 2,
    note TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS life_days(
    day TEXT PRIMARY KEY,
    blocks_json TEXT NOT NULL,
    writes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    owner TEXT,
    owner_name TEXT,
    due_ts INTEGER NOT NULL,
    instruction TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT,
    fired_at TEXT,
    rule TEXT NOT NULL DEFAULT '',
    times INTEGER NOT NULL DEFAULT 1,
    fired_count INTEGER NOT NULL DEFAULT 0,
    last_fired_at TEXT,
    fail_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS schedules(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'session',
    session_id TEXT,
    owner TEXT,
    owner_name TEXT,
    content TEXT NOT NULL,
    action TEXT,
    start_ts INTEGER NOT NULL,
    end_ts INTEGER,
    due_ts INTEGER NOT NULL,
    repeat TEXT NOT NULL DEFAULT '',
    times INTEGER NOT NULL DEFAULT 1,
    fired_count INTEGER NOT NULL DEFAULT 0,
    wake INTEGER NOT NULL DEFAULT 0,
    visibility TEXT NOT NULL DEFAULT 'public',
    status TEXT NOT NULL DEFAULT 'pending',
    lease_token TEXT,
    lease_until INTEGER,
    last_fired_at TEXT,
    fail_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS meta(
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_msg_id ON messages(msg_id);
-- 面板每秒要数待回、今日、积压、总数：没有这些索引，每次都是 messages 全表扫
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_reply ON messages(reply_state, session_id);
CREATE INDEX IF NOT EXISTS idx_messages_ts ON messages(ts);
CREATE INDEX IF NOT EXISTS idx_memories_subject_id ON memories(subject_id);
CREATE INDEX IF NOT EXISTS idx_actors_name ON actors(name);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(status, due_ts);
CREATE INDEX IF NOT EXISTS idx_tasks_session ON tasks(session_id, status);
CREATE INDEX IF NOT EXISTS idx_schedules_due ON schedules(status, due_ts);
CREATE INDEX IF NOT EXISTS idx_schedules_session ON schedules(session_id, status);
CREATE INDEX IF NOT EXISTS idx_schedules_kind ON schedules(kind, status, start_ts);
CREATE INDEX IF NOT EXISTS idx_schedules_origin ON schedules(origin, start_ts);
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# 一条消息的两条独立时间线：
#   已读 read_state —— 有没有被读进上下文；
#   已回 reply_state —— 这条要不要回、回合处理它的结果。
# 「到达」不占列：行存在 + ts 就是到达，角色（user/assistant）就是方向。
READ_UNREAD = "unread"
READ_READ = "read"

REPLY_BACKLOG = "waiting"    # 待处理：等上线窗口或回合消费
REPLY_ANSWERED = "answered"  # 已回
REPLY_FAILED = "failed"      # 这一回合尝试回复但失败
REPLY_SKIPPED = "skipped"    # 这一回合并未回复（silence / 模型无话可说）
REPLY_NONE = "none"          # 不需要回复：助手自己的消息、只读进上下文的积压

REPLY_STATES = (REPLY_BACKLOG, REPLY_ANSWERED, REPLY_FAILED, REPLY_SKIPPED, REPLY_NONE)


def subject_key(name: str | None) -> str | None:
    """记忆归属的人名规范化：折叠空白、掐到 40 字，空串归成 None。

    「同一个人的档案」靠这个名字聚在一起，所以写法上的空格与全角差异要抹平；
    不做同义合并（"小明"和"明哥"是两条），那是模型的判断，不是字符串能判的。
    """
    s = " ".join(str(name or "").split())
    return s[:40] or None


_SUBJECT_TAG_RE = re.compile(r"^(?P<name>.*?)[#＃](?P<tag>[0-9A-Fa-f]{6,12})$")


def split_subject_label(name: str | None) -> tuple[str | None, str | None]:
    """拆「昵称#短id」：返回 (展示名, id 前缀)。没有标签时 id 为 None。

    上下文里的人是 `小明#54019C24`；记忆的 subject 只存展示名，稳定 id 另存 subject_id。
    只在尾巴确实是 6~12 位十六进制时才认作标签，避免把「C#入门」这类正常昵称拆坏。
    """
    s = " ".join(str(name or "").split()).strip()
    if not s:
        return None, None
    m = _SUBJECT_TAG_RE.match(s)
    if m:
        display = (m.group("name") or "").strip()
        return (display[:40] or None), m.group("tag").upper()
    return s[:40] or None, None


MEMORY_SCOPE_GLOBAL = "global"
MEMORY_SCOPE_SESSION = "session"
MEMORY_SCOPES = (MEMORY_SCOPE_GLOBAL, MEMORY_SCOPE_SESSION)


def _task_filter(session_id: str | None, status: str | None,
                 q: str | None) -> tuple[str, tuple]:
    """任务列表/计数的共用条件（面板、CLI、批量清理同一份口径）。"""
    clauses: list[str] = []
    params: list = []
    if session_id:
        clauses.append("session_id=?")
        params.append(session_id)
    if status:
        clauses.append("status=?")
        params.append(status)
    needle = (q or "").strip()
    if needle:
        # 关键词是"像什么"，不是"匹配模式"：% _ 得当字面量，否则搜 % 等于全命中
        like = "%" + needle.replace("%", "\\%").replace("_", "\\_") + "%"
        clauses.append("(instruction LIKE ? ESCAPE '\\' OR COALESCE(owner_name,'') LIKE ? ESCAPE '\\')")
        params += [like, like]
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), tuple(params)


def _schedule_filter(session_id: str | None, status: str | None, kind: str | None,
                     q: str | None, from_ts: int | None = None,
                     to_ts: int | None = None) -> tuple[str, tuple]:
    """日程列表/计数的共用条件（面板、CLI、后台巡检同一份口径）。"""
    clauses: list[str] = []
    params: list = []
    if session_id:
        clauses.append("session_id=?")
        params.append(session_id)
    if status and status != "all":
        clauses.append("status=?")
        params.append(status)
    if kind:
        clauses.append("kind=?")
        params.append(kind)
    needle = (q or "").strip()
    if needle:
        like = "%" + needle.replace("%", "\\%").replace("_", "\\_") + "%"
        clauses.append("(content LIKE ? ESCAPE '\\' OR COALESCE(action,'') LIKE ? ESCAPE '\\' "
                       "OR COALESCE(owner_name,'') LIKE ? ESCAPE '\\')")
        params += [like, like, like]
    if from_ts is not None:
        clauses.append("due_ts>=?")
        params.append(int(from_ts))
    if to_ts is not None:
        clauses.append("due_ts<?")
        params.append(int(to_ts))
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), tuple(params)


def _memory_filter(session_id: str | None, subject: str | None, kind: str | None,
                   global_only: bool = False) -> tuple[str, tuple]:
    """记忆查询/删除的共用条件片段（面板、CLI、批量清理都走这一份）。

    global_only=True 表示「只要没有 session 的全局档案」，写成 session_id IS NULL；
    不能用空字符串代替——空 session_id 在这套接口里等于「不加会话条件」。
    """
    clauses: list[str] = []
    params: list = []
    if global_only:
        clauses.append("session_id IS NULL")
    elif session_id:
        clauses.append("session_id=?")
        params.append(session_id)
    if kind:
        clauses.append("type=?")
        params.append(kind)
    if subject is not None:
        key = subject_key(subject)
        if key:
            clauses.append("subject=?")
            params.append(key)
        else:
            clauses.append("COALESCE(subject,'')=''")
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), tuple(params)


def _row_to_dict(row) -> dict:
    """sqlite 行转 dict，并反序列化 attachments（入库时 json.dumps 存储）。"""
    d = dict(row)
    if isinstance(d.get("attachments"), str):
        try:
            d["attachments"] = json.loads(d["attachments"])
        except (json.JSONDecodeError, TypeError):
            d["attachments"] = []
    if "is_at" in d:
        d["is_at"] = bool(d["is_at"])
    if "passive_ok" in d:
        d["passive_ok"] = bool(d["passive_ok"])
    return d