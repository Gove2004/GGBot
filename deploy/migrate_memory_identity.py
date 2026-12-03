"""一次性迁移：给 memories 补稳定身份、来源与作用域，并清理完全重复条目。

只在发布新版本时手动跑一次，**不接入启动路径**。流程：
  1. 备份线上库（SQLite backup API，不是复制正在写的 -wal）；
  2. 补列/补索引（旧库没有 subject_id/source_session/source_msg_id/scope）；
  3. subject 里的 `昵称#id` 反查唯一 openid；裸名字按「本会话唯一 → actors 唯一 → 全局消息唯一」
     依次消歧；任何一步出现多个候选都不合并，写进报告；
  4. 只对「同一稳定 id 的 profile」和「同一会话的匿名 event」做完全相同的正文去重；
     近似重复、同 subject 的冲突档案只列报告，不自动删；
  5. 写 meta 标记，重复执行默认跳过（确要重跑加 --force）。

用法：
    python deploy/migrate_memory_identity.py --db db/ggbot.db
    python deploy/migrate_memory_identity.py --db db/ggbot.db --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 迁移必须先于新代码部署运行，所以这里不 import ggbot.*：旧树里还没有这些常量与函数。
# 下面三个小工具与 ggbot/core/storage_meta.py 保持同一口径，改那边时记得同步这一份。
MEMORY_SCOPE_GLOBAL = "global"
MEMORY_SCOPE_SESSION = "session"

_SUBJECT_TAG_RE = re.compile(r"^(?P<name>.*?)[#＃](?P<tag>[0-9A-Fa-f]{4,12})$")


def subject_key(name: str | None) -> str | None:
    s = " ".join(str(name or "").split())
    return s[:40] or None


def split_subject_label(name: str | None) -> tuple[str | None, str | None]:
    """拆「昵称#短 id」：返回 (展示名, id 前缀)；没有标签时 id 为 None。"""
    s = " ".join(str(name or "").split()).strip()
    if not s:
        return None, None
    m = _SUBJECT_TAG_RE.match(s)
    if m:
        display = (m.group("name") or "").strip()
        return (display[:40] or None), m.group("tag").upper()
    return s[:40] or None, None

MIGRATION_KEY = "memory_identity_migrated_at"
NEW_COLUMNS = {
    "subject_id": "TEXT",
    "source_session": "TEXT",
    "source_msg_id": "TEXT",
    "scope": "TEXT NOT NULL DEFAULT 'global'",
}


def _ts() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _backup(db_path: Path) -> Path:
    dest = db_path.with_name(f"{db_path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}")
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _read_index(conn: sqlite3.Connection):
    """一次性读入 actors/messages，供 subject 反查；迁移只跑一次，全表读可接受。"""
    actors = [dict(r) for r in conn.execute(
        "SELECT openid, name FROM actors WHERE openid IS NOT NULL AND openid<>''")]
    senders = [dict(r) for r in conn.execute(
        "SELECT DISTINCT sender AS openid, sender_name AS name, session_id"
        " FROM messages WHERE role='user' AND sender IS NOT NULL AND sender<>''")]
    id_to_name: dict[str, str] = {}
    known_ids: set[str] = set()
    for row in actors + senders:
        oid = str(row["openid"])
        known_ids.add(oid)
        name = str(row.get("name") or "").strip()
        if name and oid not in id_to_name:
            id_to_name[oid] = name
    by_name: dict[str, set[str]] = {}
    by_session_name: dict[tuple[str, str], set[str]] = {}
    for row in actors + senders:
        oid = str(row["openid"])
        name = str(row.get("name") or "").strip()
        if name:
            by_name.setdefault(name, set()).add(oid)
        sid = row.get("session_id")
        if sid and name:
            by_session_name.setdefault((str(sid), name), set()).add(oid)
    return id_to_name, by_name, by_session_name, known_ids


def _resolve(raw: str | None, session_id: str | None, index) -> tuple[str | None, str | None, str]:
    """返回 (展示名, 稳定 id, 状态)；状态 used/ambiguous/not_found。"""
    id_to_name, by_name, by_session_name, known_ids = index
    display, tag = split_subject_label(raw)
    if not display:
        return None, None, "empty"
    if tag:
        ids = {oid for oid in known_ids if oid.upper().startswith(tag)}
        if len(ids) == 1:
            oid = next(iter(ids))
            return subject_key(id_to_name.get(oid) or display), oid, "used"
        return display, None, "ambiguous" if ids else "not_found"
    # 本会话唯一 → actors 唯一 → 全局消息唯一
    candidates: list[set[str]] = []
    if session_id:
        candidates.append(by_session_name.get((str(session_id), display), set()))
    candidates.append(by_name.get(display, set()))
    for ids in candidates:
        if len(ids) == 1:
            oid = next(iter(ids))
            return subject_key(id_to_name.get(oid) or display), oid, "used"
        if len(ids) > 1:
            return display, None, "ambiguous"
    return display, None, "not_found"


def _scope(kind: str, source_session: str | None) -> str:
    return MEMORY_SCOPE_GLOBAL if kind == "profile" or not source_session else MEMORY_SCOPE_SESSION


def migrate(db_path: str | Path, *, backup: bool = True, dry_run: bool = False,
            force: bool = False) -> dict:
    db_path = Path(db_path)
    report_path = db_path.with_name(
        f"memory_identity_migration_{datetime.now():%Y%m%d-%H%M%S}.json")
    out: dict = {"db": str(db_path), "dry_run": dry_run, "backup": "",
                 "columns_added": [], "memories": 0, "resolved": 0, "ambiguous": 0,
                 "not_found": 0, "deduped": 0, "near_duplicates": 0,
                 "profile_conflicts": 0, "report": str(report_path), "skipped": False}
    if not db_path.exists():
        out["error"] = "数据库不存在"
        return out
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "memories" not in tables:
            out["skipped"] = True
            out["error"] = "没有 memories 表（旧版本或空库），无需迁移"
            return out
        if dry_run:
            cols = _columns(conn, "memories")
            missing = [c for c in NEW_COLUMNS if c not in cols]
            out["columns_added"] = missing
            out["dry_run_note"] = "只检查；正式执行会先备份再改库"
            return out
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        if not force:
            row = conn.execute("SELECT v FROM meta WHERE k=?", (MIGRATION_KEY,)).fetchone()
            if row:
                out["skipped"] = True
                out["already_migrated"] = row["v"]
                return out
        if backup:
            out["backup"] = str(_backup(db_path))
        cols = _columns(conn, "memories")
        for name, decl in NEW_COLUMNS.items():
            if name not in cols:
                conn.execute(f"ALTER TABLE memories ADD COLUMN {name} {decl}")
                out["columns_added"].append(name)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_subject_id ON memories(subject_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_actors_name ON actors(name)")

        index = _read_index(conn)
        rows = [dict(r) for r in conn.execute("SELECT * FROM memories")]
        out["memories"] = len(rows)
        ambiguous, not_found, exact_dups, conflicts, near = [], [], [], [], []
        for r in rows:
            existing_id = str(r.get("subject_id") or "").strip() or None
            if existing_id:
                # --force 重跑时首轮已剥离 #tag：保留已有身份，绝不因裸名歧义回填成 NULL
                display, _ = split_subject_label(r.get("subject"))
                display = subject_key(display or r.get("subject"))
                subject_id, status = existing_id, "kept"
            else:
                display, subject_id, status = _resolve(
                    r.get("subject"), r.get("session_id"), index)
            if status == "used":
                out["resolved"] += 1
            elif status == "ambiguous":
                out["ambiguous"] += 1
                ambiguous.append({"id": r["id"], "subject": r.get("subject"),
                                  "session_id": r.get("session_id")})
            elif status == "not_found":
                out["not_found"] += 1
                not_found.append({"id": r["id"], "subject": r.get("subject")})
            source = r.get("source_session") or r.get("session_id")
            kind = r.get("type") or "profile"
            conn.execute(
                "UPDATE memories SET subject=?, subject_id=?, source_session=?, scope=?"
                " WHERE id=?",
                (subject_key(display), subject_id, source,
                 _scope(kind, source), r["id"]),
            )
            r["subject"], r["subject_id"], r["source_session"] = (
                subject_key(display), subject_id, source)
            r["scope"] = _scope(kind, source)

        # 只合并「确定是同一个人/同一会话同一件事」且正文完全相同的重复
        groups: dict[tuple, list[dict]] = {}
        for r in rows:
            kind = r.get("type") or "profile"
            ident = r.get("subject_id")
            sid = r.get("source_session") or r.get("session_id")
            content = (r.get("content") or "").strip()
            if not content:
                continue
            if kind == "profile":
                if not ident:
                    continue  # 名字歧义：不自动合并
                key = (kind, ident, content)
            else:
                # 事件去重必须带上归属名：同一会话里两个不同 subject 的同文事件不是同一条
                key = (kind, ident or "", r.get("subject") or "", sid or "", content)
            groups.setdefault(key, []).append(r)
        for group in groups.values():
            if len(group) < 2:
                continue
            group.sort(key=lambda x: (int(x.get("importance") or 1),
                                      x.get("ts") or "", int(x.get("hit_count") or 0)),
                       reverse=True)
            keep = group[0]
            drop = group[1:]
            total_hits = sum(int(r.get("hit_count") or 0) for r in group)
            last_hit = max((r.get("last_hit_at") or "") for r in group) or None
            conn.execute("UPDATE memories SET hit_count=?, last_hit_at=? WHERE id=?",
                         (total_hits, last_hit, keep["id"]))
            conn.executemany("DELETE FROM memories WHERE id=?", [(r["id"],) for r in drop])
            out["deduped"] += len(drop)
            exact_dups.append({"keep": keep["id"], "dropped": [r["id"] for r in drop],
                               "content": keep["content"]})

        # 近似重复只列报告，不自动删：只合并正文完全相同的；语义相近的交人判断
        live = [dict(r) for r in conn.execute("SELECT * FROM memories")]
        near_groups: dict[tuple, list[dict]] = {}
        for r in live:
            kind = r.get("type") or "profile"
            ident = r.get("subject_id")
            sid = r.get("source_session") or r.get("session_id")
            if kind == "profile":
                key = ("profile", ident) if ident else None
            else:
                key = ("event", ident or r.get("subject") or "", sid or "")
            if key:
                near_groups.setdefault(key, []).append(r)

        def grams(s: str) -> set[str]:
            text = "".join((s or "").lower().split())
            return {text[i:i + 2] for i in range(max(0, len(text) - 1))}

        for group in near_groups.values():
            if len(group) < 2:
                continue
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    a, b = group[i], group[j]
                    ca, cb = (a.get("content") or "").strip(), (b.get("content") or "").strip()
                    if not ca or not cb or ca == cb:
                        continue
                    ga, gb = grams(ca), grams(cb)
                    if not ga or not gb:
                        continue
                    sim = len(ga & gb) / min(len(ga), len(gb))
                    if sim >= 0.86:
                        near.append({"ids": [a["id"], b["id"]], "score": round(sim, 3),
                                     "contents": [ca, cb]})
                        if len(near) >= 500:
                            break
                if len(near) >= 500:
                    break
            if len(near) >= 500:
                break

        # 同 subject 的冲突 profile 只列报告，交人复核
        by_subject: dict[tuple, list[dict]] = {}
        for r in live:
            if (r.get("type") or "profile") == "profile" and r.get("subject_id"):
                by_subject.setdefault((r["subject_id"],), []).append(r)
        for group in by_subject.values():
            contents = {(r.get("content") or "").strip() for r in group}
            if len(group) > 1 and len(contents) > 1:
                out["profile_conflicts"] += 1
                conflicts.append({"subject_id": group[0]["subject_id"],
                                  "ids": [r["id"] for r in group],
                                  "contents": sorted(contents)[:8]})
        out["near_duplicates"] = len(near)
        out["profile_conflicts"] = len(conflicts)
        conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES(?,?)",
                     (MIGRATION_KEY, _ts()))
        conn.commit()
        report = {
            "summary": out,
            "ambiguous": ambiguous,
            "not_found": not_found,
            "exact_duplicates": exact_dups,
            "near_duplicates": near,
            "profile_conflicts": conflicts,
        }
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                               encoding="utf-8")
        return out
    finally:
        conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="GGBot 记忆身份/来源一次性迁移")
    ap.add_argument("--db", default=str(ROOT / "db" / "ggbot.db"), help="SQLite 库路径")
    ap.add_argument("--dry-run", action="store_true", help="只检查缺哪些列，不改库")
    ap.add_argument("--no-backup", action="store_true", help="跳过备份（不推荐）")
    ap.add_argument("--force", action="store_true", help="已经有迁移标记也重跑")
    args = ap.parse_args(argv)
    out = migrate(args.db, backup=not args.no_backup, dry_run=args.dry_run,
                  force=args.force)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 1 if out.get("error") and not out.get("skipped") else 0


if __name__ == "__main__":
    raise SystemExit(main())
