"""定时任务兼容层：对外仍是 tasks 的方法名，底层读写统一后的 schedules 表。

阶段 3 起 tasks 表只作迁移来源：旧行由 `migrate_tasks_to_schedules` 灌进 schedules，
之后工具、巡检、面板、CLI 都只看 schedules。这里保留旧方法名与旧字段（instruction / rule /
fired），让还没切过来的调用方与回归测试不用一次性重写；阶段 5 再删掉这层别名。
"""

from __future__ import annotations

from datetime import datetime

from ggbot.core.storage_meta import _now

# schedules 状态 → 旧 tasks 状态（done 在旧口径里叫 fired）
_STATUS_OUT = {"done": "fired", "running": "pending"}
# 旧 tasks 状态 → schedules 状态
_STATUS_IN = {"fired": "done"}


def _out(row: dict | None) -> dict | None:
    """schedules 行 → 旧 tasks 形状。"""
    if not row:
        return None
    d = dict(row)
    d["instruction"] = d.get("action") or d.get("content") or ""
    d["rule"] = d.get("repeat") or ""
    d["fired_at"] = d.get("last_fired_at")
    d["status"] = _STATUS_OUT.get(d.get("status"), d.get("status"))
    return d


def _in_status(status: str | None) -> str | None:
    if not status or status == "all":
        return None
    return _STATUS_IN.get(status, status)


def _task_where(session_id: str | None, status: str | None,
                q: str | None) -> tuple[str, list]:
    """旧 tasks 的筛选条件，改成打在 schedules 上（kind=task）。"""
    clauses = ["kind='task'"]
    params: list = []
    if session_id:
        clauses.append("session_id=?")
        params.append(session_id)
    st = _in_status(status)
    if st:
        clauses.append("status=?")
        params.append(st)
    needle = (q or "").strip()
    if needle:
        like = "%" + needle.replace("%", "\\%").replace("_", "\\_") + "%"
        clauses.append("(content LIKE ? ESCAPE '\\' OR COALESCE(action,'') LIKE ? ESCAPE '\\' "
                       "OR COALESCE(owner_name,'') LIKE ? ESCAPE '\\')")
        params += [like, like, like]
    return " WHERE " + " AND ".join(clauses), params


class TaskDAO:
    """tasks 兼容方法：全部转调 schedules，返回旧字段名。"""

    def add_task(self, session_id: str, owner: str | None, owner_name: str | None,
                 due_ts: int, instruction: str, rule: str = "", times: int = 1) -> int:
        """落一条待触发的任务（kind=task，wake=1）。"""
        text = str(instruction or "")
        return self.add_schedule(
            kind="task", source="user", origin="user", scope="session",
            session_id=session_id, owner=owner, owner_name=owner_name,
            content=text[:80], action=text, start_ts=int(due_ts), due_ts=int(due_ts),
            repeat=rule or "", times=max(0, int(times)), wake=True,
        )

    def get_task(self, rid: int) -> dict | None:
        row = self.get_schedule(rid)
        return _out(row) if row and row.get("kind") == "task" else None

    def list_tasks(self, session_id: str | None = None, status: str | None = "pending",
                   limit: int = 50, offset: int = 0, q: str | None = None) -> list[dict]:
        where, params = _task_where(session_id, status, q)
        order = ("due_ts ASC" if _in_status(status) == "pending" else
                 "COALESCE(last_fired_at, created_at) DESC, due_ts DESC")
        sql = f"SELECT * FROM schedules{where} ORDER BY {order} LIMIT ? OFFSET ?"
        with self._lock, self._conn() as c:
            rows = c.execute(sql, (*params, int(limit), int(offset))).fetchall()
        return [_out(dict(r)) for r in rows]

    def count_tasks(self, session_id: str | None = None, status: str | None = "pending",
                    q: str | None = None) -> int:
        where, params = _task_where(session_id, status, q)
        with self._lock, self._conn() as c:
            return int(c.execute(f"SELECT COUNT(*) FROM schedules{where}", params).fetchone()[0])

    def task_stats(self, now_ts: int, day_start_ts: int) -> dict:
        """面板顶部聚合：状态条数按旧叫法（done→fired）返回。"""
        with self._lock, self._conn() as c:
            raw = {r["status"]: int(r["n"]) for r in c.execute(
                "SELECT status, COUNT(*) AS n FROM schedules WHERE kind='task' GROUP BY status")}
            p = c.execute(
                "SELECT COUNT(*) AS n, "
                "SUM(CASE WHEN due_ts < ? THEN 1 ELSE 0 END) AS overdue, "
                "SUM(CASE WHEN due_ts >= ? AND due_ts < ? THEN 1 ELSE 0 END) AS today, "
                "SUM(CASE WHEN repeat <> '' THEN 1 ELSE 0 END) AS periodic "
                "FROM schedules WHERE kind='task' AND status='pending'",
                (int(now_ts), max(int(now_ts), int(day_start_ts)), int(day_start_ts) + 86400),
            ).fetchone()
        by_status = {_STATUS_OUT.get(k, k): v for k, v in raw.items()}
        return {
            "total": sum(by_status.values()),
            "pending": int(p["n"] or 0),
            "overdue": int(p["overdue"] or 0),
            "today": int(p["today"] or 0),
            "periodic": int(p["periodic"] or 0),
            "fired": by_status.get("fired", 0),
            "cancelled": by_status.get("cancelled", 0),
            "expired": by_status.get("expired", 0),
            "failed": by_status.get("failed", 0),
        }

    def due_tasks(self, now_ts: int, limit: int = 20) -> list[dict]:
        """到期待触发的任务（不含已被巡检领走的 running 行）。"""
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT * FROM schedules WHERE kind='task' AND status='pending' AND due_ts<=? "
                "ORDER BY due_ts ASC LIMIT ?", (int(now_ts), int(limit)),
            ).fetchall()
        return [_out(dict(r)) for r in rows]

    def finish_task(self, rid: int, status: str, fired_at: str | None = None) -> int:
        return self.finish_schedule(rid, _in_status(status) or status, fired_at)

    def complete_task(self, rid: int, fired_at: str) -> int:
        """周期项排满/算不出下一场：这一场也算跑过，置 done。"""
        return self.complete_schedule(rid, fired_at)

    def reschedule_task(self, rid: int, next_due_ts: int, fired_at: str) -> int:
        return self.reschedule_schedule(rid, int(next_due_ts), fired_at)

    def skip_task(self, rid: int, next_due_ts: int) -> int:
        return self.skip_schedule(rid, int(next_due_ts))

    def fail_task(self, rid: int, error: str, max_failures: int) -> dict:
        res = self.fail_schedule(rid, error, max_failures)
        return {"count": res["count"], "terminal": res["terminal"]}

    def update_task(self, rid: int, due_ts: int | None = None,
                    instruction: str | None = None) -> int:
        """面板改时间/指令：只动还在排的和失败退场的行，改一次就是重新排上。"""
        sets = ["status='pending'", "fail_count=0", "last_error=NULL", "last_fired_at=NULL"]
        params: list = []
        if due_ts is not None:
            sets += ["due_ts=?", "start_ts=?"]
            params += [int(due_ts), int(due_ts)]
        if instruction is not None:
            sets += ["content=?", "action=?"]
            params += [str(instruction)[:80], str(instruction)]
        if len(sets) == 4:
            return 0
        sets.append("updated_at=?")
        params += [_now(), int(rid)]
        with self._lock, self._conn() as c:
            cur = c.execute(
                f"UPDATE schedules SET {', '.join(sets)} "
                "WHERE id=? AND kind='task' AND status IN ('pending','failed')", params)
            return cur.rowcount

    def delete_task(self, rid: int) -> int:
        with self._lock, self._conn() as c:
            cur = c.execute("DELETE FROM schedules WHERE id=? AND kind='task'", (int(rid),))
            return cur.rowcount

    def delete_terminal_before(self, cutoff: str) -> int:
        with self._lock, self._conn() as c:
            cur = c.execute(
                "DELETE FROM schedules WHERE kind='task' AND status NOT IN ('pending','running') "
                "AND COALESCE(last_fired_at, created_at) <= ?", (cutoff,))
            return cur.rowcount

    def delete_oldest_terminal(self, n: int) -> int:
        if n <= 0:
            return 0
        with self._lock, self._conn() as c:
            ids = [r["id"] for r in c.execute(
                "SELECT id FROM schedules WHERE kind='task' "
                "AND status NOT IN ('pending','running') "
                "ORDER BY COALESCE(last_fired_at, created_at) ASC LIMIT ?", (int(n),))]
            if not ids:
                return 0
            c.executemany("DELETE FROM schedules WHERE id=?", [(i,) for i in ids])
            return len(ids)

    def purge_tasks(self, session_id: str | None = None, status: str | None = None,
                    before_ts: int | None = None) -> int:
        """只碰终态行；条件全空或指定 pending 时不动。"""
        if not any((session_id, status, before_ts)) or status == "pending":
            return 0
        where = ["kind='task'", "status NOT IN ('pending','running')"]
        params: list = []
        if session_id:
            where.append("session_id=?")
            params.append(session_id)
        st = _in_status(status)
        if st:
            where.append("status=?")
            params.append(st)
        if before_ts:
            where.append("COALESCE(last_fired_at, created_at) <= ?")
            params.append(datetime.fromtimestamp(int(before_ts)).strftime("%Y-%m-%d %H:%M:%S"))
        sql = " AND ".join(where)
        with self._lock, self._conn() as c:
            n = int(c.execute(f"SELECT COUNT(*) FROM schedules WHERE {sql}", params).fetchone()[0])
            c.execute(f"DELETE FROM schedules WHERE {sql}", params)
        return n

    def migrate_tasks_to_schedules(self) -> int:
        """把旧 tasks 行灌进 schedules，按 id 水位可重复执行；旧表只读不删。"""
        with self._lock, self._conn() as c:
            row = c.execute("SELECT v FROM meta WHERE k='tasks_migrated_id'").fetchone()
            watermark = int(row["v"] or 0) if row else 0
            rows = c.execute("SELECT * FROM tasks WHERE id>? ORDER BY id ASC",
                             (watermark,)).fetchall()
            for r in rows:
                d = dict(r)
                status = _STATUS_IN.get(d.get("status"), d.get("status") or "pending")
                instruction = str(d.get("instruction") or "")
                c.execute(
                    "INSERT INTO schedules(kind, source, origin, scope, session_id, owner, "
                    "owner_name, content, action, start_ts, end_ts, due_ts, repeat, times, "
                    "fired_count, wake, visibility, status, last_fired_at, fail_count, "
                    "last_error, created_at, updated_at) "
                    "VALUES('task','user','user','session',?,?,?,?,?,?,NULL,?,?,?,?,1,'public',"
                    "?,?,?,?,?,?)",
                    (d.get("session_id"), d.get("owner"), d.get("owner_name"),
                     instruction[:80], instruction, int(d.get("due_ts") or 0),
                     int(d.get("due_ts") or 0), d.get("rule") or "",
                     max(1, int(d.get("times") or 1)), int(d.get("fired_count") or 0),
                     status, d.get("fired_at"), int(d.get("fail_count") or 0),
                     d.get("last_error"), d.get("created_at") or _now(), _now()),
                )
            if rows:
                c.execute(
                    "INSERT INTO meta(k, v) VALUES('tasks_migrated_id', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                    (str(int(rows[-1]["id"])),),
                )
        return len(rows)
