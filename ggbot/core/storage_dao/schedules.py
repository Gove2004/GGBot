"""日程：统一承载 plan / task，事务领取、结算与失败退场。"""

from __future__ import annotations

import uuid
from datetime import datetime

from ggbot.core.storage_meta import _now, _schedule_filter


def schedule_msg_id(row: dict) -> str:
    """一条日程某一场触发的幂等键；同一行同一 due_ts 只记一次。"""
    return f"sched:{int(row['id'])}:{int(row['due_ts'])}"


class ScheduleDAO:
    """schedules 表：面板读写、后台巡检领取与收尾。"""

    def add_schedule(self, kind: str, source: str, content: str, start_ts: int,
                     due_ts: int | None = None, end_ts: int | None = None,
                     scope: str = "session", session_id: str | None = None,
                     owner: str | None = None, owner_name: str | None = None,
                     action: str | None = None, repeat: str = "", times: int = 1,
                     wake: bool = False, visibility: str = "public",
                     origin: str = "", status: str = "pending",
                     fired_count: int = 0) -> int:
        """落一条日程；due_ts 省略时等于 start_ts。

        content 是人看的正文；action 是到点给模型的指令。两者可以只填一个：
        只填 content 就是纯记录，只填 action 时正文用 action 兜底。
        """
        start = int(start_ts)
        due = start if due_ts is None else int(due_ts)
        body = (content or "").strip() or (action or "").strip()
        if not body:
            raise ValueError("日程 content/action 不能同时为空")
        with self._lock, self._conn() as c:
            cur = c.execute(
                "INSERT INTO schedules(kind, source, origin, scope, session_id, owner, "
                "owner_name, content, action, start_ts, end_ts, due_ts, repeat, times, "
                "fired_count, wake, visibility, status, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (kind, source, origin or "", scope, session_id, owner, owner_name,
                 body, (action or "").strip() or None, start, end_ts, due, repeat or "",
                 max(0, int(times)), max(0, int(fired_count)), 1 if wake else 0,
                 visibility or "public", status or "pending", _now(), _now()),
            )
            return int(cur.lastrowid)

    def get_schedule(self, rid: int) -> dict | None:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM schedules WHERE id=?", (int(rid),)).fetchone()
        return dict(row) if row else None

    def list_schedules(self, session_id: str | None = None, status: str | None = "pending",
                       kind: str | None = None, q: str | None = None,
                       from_ts: int | None = None, to_ts: int | None = None,
                       limit: int = 50, offset: int = 0) -> list[dict]:
        """待触发按时间从近到远，其余按最后一次落定的时间从新到旧。"""
        where, params = _schedule_filter(session_id, status, kind, q, from_ts, to_ts)
        order = ("due_ts ASC" if status == "pending" else
                 "COALESCE(last_fired_at, created_at) DESC, due_ts DESC")
        sql = f"SELECT * FROM schedules{where} ORDER BY {order} LIMIT ? OFFSET ?"
        with self._lock, self._conn() as c:
            rows = c.execute(sql, (*params, int(limit), int(offset))).fetchall()
        return [dict(r) for r in rows]

    def delete_schedule_history_before(self, cutoff: str) -> int:
        """删掉落定时间早于 cutoff 的终态日程（plan/task 都算）；pending/running 永不参与。"""
        with self._lock, self._conn() as c:
            cur = c.execute(
                "DELETE FROM schedules WHERE status NOT IN ('pending','running') "
                "AND COALESCE(last_fired_at, created_at) <= ?", (cutoff,))
            return int(cur.rowcount)

    def delete_oldest_schedule_history(self, n: int) -> int:
        """从最旧的终态日程开始删 n 条，用于总量上限腾地方。"""
        if n <= 0:
            return 0
        with self._lock, self._conn() as c:
            ids = [r["id"] for r in c.execute(
                "SELECT id FROM schedules WHERE status NOT IN ('pending','running') "
                "ORDER BY COALESCE(last_fired_at, created_at) ASC LIMIT ?", (int(n),))]
            if not ids:
                return 0
            c.executemany("DELETE FROM schedules WHERE id=?", [(i,) for i in ids])
            return len(ids)

    def count_schedules(self, session_id: str | None = None, status: str | None = "pending",
                        kind: str | None = None, q: str | None = None,
                        from_ts: int | None = None, to_ts: int | None = None) -> int:
        where, params = _schedule_filter(session_id, status, kind, q, from_ts, to_ts)
        with self._lock, self._conn() as c:
            return int(c.execute(
                f"SELECT COUNT(*) FROM schedules{where}", params).fetchone()[0])

    def schedule_stats(self, now_ts: int, day_start_ts: int) -> dict:
        """日程页顶部聚合：只数 task 行；plan 块由今天的时间线单独展示。"""
        with self._lock, self._conn() as c:
            raw = {r["status"]: int(r["n"]) for r in c.execute(
                "SELECT status, COUNT(*) AS n FROM schedules WHERE kind='task' "
                "GROUP BY status")}
            p = c.execute(
                "SELECT COUNT(*) AS n, "
                "SUM(CASE WHEN due_ts < ? THEN 1 ELSE 0 END) AS overdue, "
                "SUM(CASE WHEN due_ts >= ? AND due_ts < ? THEN 1 ELSE 0 END) AS today, "
                "SUM(CASE WHEN repeat <> '' THEN 1 ELSE 0 END) AS periodic "
                "FROM schedules WHERE status='pending' AND kind='task'",
                (int(now_ts), max(int(now_ts), int(day_start_ts)), int(day_start_ts) + 86400),
            ).fetchone()
        return {
            "total": sum(raw.values()),
            "pending": int(p["n"] or 0),
            "overdue": int(p["overdue"] or 0),
            "today": int(p["today"] or 0),
            "periodic": int(p["periodic"] or 0),
            "done": raw.get("done", 0),
            "cancelled": raw.get("cancelled", 0),
            "expired": raw.get("expired", 0),
            "failed": raw.get("failed", 0),
        }

    def update_schedule(self, rid: int, due_ts: int | None = None,
                        content: str | None = None) -> int:
        """面板改时间/正文：只动还在排的和失败退场的行，改一次就是重新排上。"""
        sets = ["status='pending'", "fail_count=0", "last_error=NULL", "last_fired_at=NULL"]
        params: list = []
        if due_ts is not None:
            sets += ["due_ts=?", "start_ts=?"]
            params += [int(due_ts), int(due_ts)]
        if content is not None:
            sets += ["content=?", "action=?"]
            params += [str(content)[:80], str(content)]
        if len(sets) == 4:
            return 0
        sets.append("updated_at=?")
        params += [_now(), int(rid)]
        with self._lock, self._conn() as c:
            cur = c.execute(
                f"UPDATE schedules SET {', '.join(sets)} "
                "WHERE id=? AND status IN ('pending','failed')", params)
            return cur.rowcount

    def delete_schedule(self, rid: int) -> int:
        with self._lock, self._conn() as c:
            return int(c.execute("DELETE FROM schedules WHERE id=?", (int(rid),)).rowcount)

    def purge_schedules(self, session_id: str | None = None, status: str | None = None,
                        before_ts: int | None = None) -> int:
        """只碰终态行；条件全空或指定 pending 时不动。"""
        if not any((session_id, status, before_ts)) or status == "pending":
            return 0
        where = ["status NOT IN ('pending','running')"]
        params: list = []
        if session_id:
            where.append("session_id=?")
            params.append(session_id)
        if status:
            where.append("status=?")
            params.append(status)
        if before_ts:
            where.append("COALESCE(last_fired_at, created_at) <= ?")
            params.append(datetime.fromtimestamp(int(before_ts)).strftime("%Y-%m-%d %H:%M:%S"))
        sql = " AND ".join(where)
        with self._lock, self._conn() as c:
            n = int(c.execute(f"SELECT COUNT(*) FROM schedules WHERE {sql}", params).fetchone()[0])
            c.execute(f"DELETE FROM schedules WHERE {sql}", params)
        return n

    def list_day_plans(self, day_start_ts: int, day_end_ts: int) -> list[dict]:
        """某一天的计划块（plan），按开始时间从早到晚；面板时间线与日记共用一份口径。"""
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT * FROM schedules WHERE kind='plan' AND start_ts>=? AND start_ts<? "
                "ORDER BY start_ts ASC",
                (int(day_start_ts), int(day_end_ts)),
            ).fetchall()
        return [dict(r) for r in rows]

    def current_plan(self, now_ts: int) -> dict | None:
        """此刻所在的 plan 块：已开始的最近一块，结束时间还没到。

        done 也保留：计划块到点记完就置 done，但它在自己的时间段里仍是「当前」。
        """
        with self._lock, self._conn() as c:
            row = c.execute(
                "SELECT * FROM schedules WHERE kind='plan' AND start_ts<=? "
                "AND (end_ts IS NULL OR end_ts>?) AND status IN ('pending','running','done') "
                "ORDER BY start_ts DESC LIMIT 1",
                (int(now_ts), int(now_ts)),
            ).fetchone()
        return dict(row) if row else None

    def sync_day_plans(self, day_start_ts: int, day_end_ts: int, items: list[dict]) -> None:
        """把一天的 blocks 同步成 plan 日程：同 start_ts 就地改，缺的插入，多出来的待触发行删掉。

        就地改是为了保住行 id：到点记录的幂等键 `sched:<id>:<due_ts>` 不会因为文案变了就重写一遍；
        已落定的行只改正文，不改状态，历史事实不回头改。
        """
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT id, start_ts, status FROM schedules WHERE kind='plan' "
                "AND start_ts>=? AND start_ts<?",
                (int(day_start_ts), int(day_end_ts)),
            ).fetchall()
            existing = {int(r["start_ts"]): dict(r) for r in rows}
            wanted = set()
            for it in items:
                start = int(it["start_ts"])
                wanted.add(start)
                body = str(it.get("content") or "").strip()
                end = int(it["end_ts"]) if it.get("end_ts") is not None else None
                row = existing.get(start)
                if row:
                    if row["status"] == "pending":
                        c.execute(
                            "UPDATE schedules SET content=?, end_ts=?, due_ts=?, updated_at=? "
                            "WHERE id=?",
                            (body, end, start, _now(), int(row["id"])),
                        )
                    else:
                        c.execute(
                            "UPDATE schedules SET content=?, end_ts=?, updated_at=? WHERE id=?",
                            (body, end, _now(), int(row["id"])),
                        )
                else:
                    c.execute(
                        "INSERT INTO schedules(kind, source, origin, scope, content, start_ts, "
                        "end_ts, due_ts, repeat, times, fired_count, wake, visibility, status, "
                        "created_at, updated_at) "
                        "VALUES('plan','ai','ai_nightly','global',?,?,?,?,'',1,0,0,'public',"
                        "'pending',?,?)",
                        (body, start, end, start, _now(), _now()),
                    )
            for start, row in existing.items():
                if start not in wanted and row["status"] == "pending":
                    c.execute("DELETE FROM schedules WHERE id=? AND status='pending'",
                              (int(row["id"]),))

    # ---------- 每日额度 ----------

    @staticmethod
    def _quota_key(name: str, day: str) -> str:
        return f"quota:{name}:{day}"

    def bump_quota(self, name: str, day: str, cap: int) -> tuple[bool, int]:
        """原子占用一个当日额度；cap<=0 表示不限。返回（是否占到, 占用后已用数）。

        计数落在 meta 表里，跨重启一样有效；键带日期，第二天天然从零开始。
        这里不做「先读再写」，读与写在同一个事务里，两台进程也不会互相超发。
        """
        key = self._quota_key(name, day)
        with self._lock, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
            used = int(row["v"]) if row else 0
            cap = int(cap or 0)
            if cap > 0 and used >= cap:
                return False, used
            c.execute("INSERT INTO meta(k,v) VALUES(?,?) "
                      "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, str(used + 1)))
        return True, used + 1

    def quota_used(self, name: str, day: str) -> int:
        key = self._quota_key(name, day)
        with self._lock, self._conn() as c:
            row = c.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return int(row["v"]) if row else 0

    def prune_quotas(self, keep_day: str) -> int:
        """清掉除今天以外的额度计数（每天一个键，不清理会一直攒）。"""
        with self._lock, self._conn() as c:
            cur = c.execute(
                "DELETE FROM meta WHERE k LIKE 'quota:%' AND k NOT LIKE ?",
                (f"%:{keep_day}",))
            return int(cur.rowcount)

    def claim_due(self, now_ts: int, limit: int = 20, lease_sec: int = 120,
                  exclude_ids=None) -> list[dict]:
        """事务领取到点日程：置 running + 租约，返回本次领到的行。

        SQLite 的 BEGIN IMMEDIATE 让多进程也只有一个能先拿到写锁；
        后到的一个重新查时，这些行已经是 running，不会重复领取。
        exclude_ids 给同一拍里已经试过的行留位：失败/被频控放回 pending 的行
        不该被这一拍反复领到，否则排在后面的行永远轮不上。
        """
        now = int(now_ts)
        n = max(1, int(limit))
        lease_until = now + max(1, int(lease_sec))
        token = uuid.uuid4().hex
        exclude = [int(i) for i in (exclude_ids or [])]
        where = "status='pending' AND due_ts<=?"
        params: list = [now]
        if exclude:
            where += f" AND id NOT IN ({','.join('?' * len(exclude))})"
            params += exclude
        with self._lock, self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            rows = c.execute(
                f"SELECT id FROM schedules WHERE {where} ORDER BY due_ts ASC LIMIT ?",
                (*params, n)).fetchall()
            ids = [int(r["id"]) for r in rows]
            if not ids:
                return []
            marks = ",".join("?" * len(ids))
            c.execute(
                f"UPDATE schedules SET status='running', lease_token=?, lease_until=?, "
                f"updated_at=? WHERE id IN ({marks}) AND status='pending'",
                (token, lease_until, _now(), *ids),
            )
            claimed = c.execute(
                "SELECT * FROM schedules WHERE lease_token=? ORDER BY due_ts ASC",
                (token,)).fetchall()
        return [dict(r) for r in claimed]

    def release_stale_leases(self, now_ts: int, max_failures: int = 0) -> int:
        """回收租约过期的 running 行；max_failures>0 时到上限直接 failed。

        租约过期说明这一场没在允许的时间内跑完（进程崩溃/休眠），按一次失败记：
        成功的场次会在 reschedule/complete 时把 fail_count 清零，不会一直挂着。
        """
        cap = max(0, int(max_failures or 0))
        with self._lock, self._conn() as c:
            cur = c.execute(
                "UPDATE schedules SET "
                "status=CASE WHEN ?>0 AND fail_count+1>=? THEN 'failed' ELSE 'pending' END, "
                "fail_count=fail_count+1, last_error=?, lease_token=NULL, lease_until=NULL, "
                "updated_at=? WHERE status='running' AND lease_until IS NOT NULL AND lease_until<=?",
                (cap, cap, "租约过期", _now(), int(now_ts)),
            )
            return int(cur.rowcount)

    def release_schedule(self, rid: int, lease_token: str | None = None) -> int:
        """把本次领取放回 pending，不算失败：频控拦住的那一场下一轮还能再试。"""
        sql = ("UPDATE schedules SET status='pending', lease_token=NULL, lease_until=NULL, "
               "updated_at=? WHERE id=? AND status='running'")
        params: list = [_now(), int(rid)]
        if lease_token:
            sql += " AND lease_token=?"
            params.append(lease_token)
        with self._lock, self._conn() as c:
            return int(c.execute(sql, params).rowcount)

    def skip_schedule(self, rid: int, next_due_ts: int,
                      lease_token: str | None = None) -> int:
        """周期项错过宽限：只推进到下一场，不算跑过，也不记失败。"""
        sql = ("UPDATE schedules SET due_ts=?, status='pending', lease_token=NULL, "
               "lease_until=NULL, updated_at=? WHERE id=? AND status IN ('pending','running')")
        params: list = [int(next_due_ts), _now(), int(rid)]
        if lease_token:
            sql += " AND lease_token=?"
            params.append(lease_token)
        with self._lock, self._conn() as c:
            return int(c.execute(sql, params).rowcount)

    def reschedule_schedule(self, rid: int, next_due_ts: int,
                            fired_at: str | None = None,
                            lease_token: str | None = None) -> int:
        """周期场次成功收尾：推进 due_ts，回到 pending。"""
        sql = ("UPDATE schedules SET due_ts=?, fired_count=fired_count+1, last_fired_at=?, "
               "fail_count=0, last_error=NULL, status='pending', lease_token=NULL, "
               "lease_until=NULL, updated_at=? WHERE id=? AND status IN ('pending','running')")
        params: list = [int(next_due_ts), fired_at or _now(), _now(), int(rid)]
        if lease_token:
            sql += " AND lease_token=?"
            params.append(lease_token)
        with self._lock, self._conn() as c:
            return int(c.execute(sql, params).rowcount)

    def complete_schedule(self, rid: int, fired_at: str | None = None,
                          lease_token: str | None = None) -> int:
        """一次性/排满的场次成功收尾：置 done。"""
        sql = ("UPDATE schedules SET status='done', fired_count=fired_count+1, "
               "last_fired_at=?, fail_count=0, last_error=NULL, lease_token=NULL, "
               "lease_until=NULL, updated_at=? WHERE id=? AND status IN ('pending','running')")
        params: list = [fired_at or _now(), _now(), int(rid)]
        if lease_token:
            sql += " AND lease_token=?"
            params.append(lease_token)
        with self._lock, self._conn() as c:
            return int(c.execute(sql, params).rowcount)

    def finish_schedule(self, rid: int, status: str, fired_at: str | None = None,
                        lease_token: str | None = None, error: str | None = None) -> int:
        """把 pending/running 的日程置为指定终态（cancelled/expired/failed）。

        error 只用来记「为什么没跑成」（如当天唤醒额度用满），不覆盖已有的 last_error。
        """
        sql = ("UPDATE schedules SET status=?, last_fired_at=COALESCE(?, last_fired_at), "
               "last_error=COALESCE(?, last_error), "
               "lease_token=NULL, lease_until=NULL, updated_at=? "
               "WHERE id=? AND status IN ('pending','running')")
        params: list = [status, fired_at, error, _now(), int(rid)]
        if lease_token:
            sql += " AND lease_token=?"
            params.append(lease_token)
        with self._lock, self._conn() as c:
            return int(c.execute(sql, params).rowcount)

    def cancel_schedule(self, rid: int, fired_at: str | None = None) -> int:
        return self.finish_schedule(rid, "cancelled", fired_at)

    def fail_schedule(self, rid: int, error: str, max_failures: int,
                      fired_at: str | None = None,
                      lease_token: str | None = None) -> dict:
        """记一次失败：未到上限回 pending，到上限置 failed。"""
        cap = max(0, int(max_failures or 0))
        with self._lock, self._conn() as c:
            sql = "SELECT fail_count, status FROM schedules WHERE id=?"
            params: list = [int(rid)]
            if lease_token:
                sql += " AND lease_token=?"
                params.append(lease_token)
            row = c.execute(sql, params).fetchone()
            if not row or row["status"] not in ("pending", "running"):
                return {"count": 0, "terminal": False, "status": row["status"] if row else ""}
            count = int(row["fail_count"]) + 1
            terminal = bool(cap and count >= cap)
            status = "failed" if terminal else "pending"
            sql = ("UPDATE schedules SET status=?, fail_count=?, last_error=?, last_fired_at=?, "
                   "lease_token=NULL, lease_until=NULL, updated_at=? "
                   "WHERE id=? AND status IN ('pending','running')")
            params = [status, count, (error or "")[:500], fired_at or _now(), _now(), int(rid)]
            if lease_token:
                sql += " AND lease_token=?"
                params.append(lease_token)
            c.execute(sql, params)
        return {"count": count, "terminal": terminal, "status": status}
