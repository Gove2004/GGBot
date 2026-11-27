"""定时任务：排程、触发收尾、失败退场与批量清理。"""

from __future__ import annotations

from datetime import datetime

from ggbot.core.storage_meta import _now, _task_filter


class TaskDAO:
    """tasks 表：到点触发、周期排程、失败计数与终态清理。"""

    def add_task(self, session_id: str, owner: str | None, owner_name: str | None,
                 due_ts: int, instruction: str, rule: str = "", times: int = 1) -> int:
        """落一条待触发的任务；due_ts 是下一次到期的 unix 秒（跨时区/重启都比较得动）。

        instruction 是到点交给模型执行的指令，不是到点原样发出去的台词。
        汇报给谁不是一列：到点那一轮就在排下它的那个会话里说话，要点名谁写进 instruction。
        """
        with self._lock, self._conn() as c:
            cur = c.execute(
                "INSERT INTO tasks(session_id, owner, owner_name, due_ts, instruction, "
                "status, created_at, rule, times) VALUES(?,?,?,?,?,?,?,?,?)",
                (session_id, owner, owner_name,
                 int(due_ts), instruction, "pending", _now(), rule or "", max(0, int(times))),
            )
            return int(cur.lastrowid)

    def get_task(self, rid: int) -> dict | None:
        with self._lock, self._conn() as c:
            row = c.execute("SELECT * FROM tasks WHERE id=?", (int(rid),)).fetchone()
        return dict(row) if row else None

    def list_tasks(self, session_id: str | None = None, status: str | None = "pending",
                   limit: int = 50, offset: int = 0, q: str | None = None) -> list[dict]:
        """按会话/状态/关键词筛；待触发的按到期时间从近到远，其余按最后一次落定的时间从新到旧。"""
        where, params = _task_filter(session_id, status, q)
        order = ("due_ts ASC" if status == "pending" else
                 "COALESCE(last_fired_at, fired_at, created_at) DESC, due_ts DESC")
        sql = f"SELECT * FROM tasks{where} ORDER BY {order} LIMIT ? OFFSET ?"
        with self._lock, self._conn() as c:
            rows = c.execute(sql, (*params, int(limit), int(offset))).fetchall()
        return [dict(r) for r in rows]

    def count_tasks(self, session_id: str | None = None, status: str | None = "pending",
                    q: str | None = None) -> int:
        """和 list_tasks 同一份条件——面板要靠它算「还有几页」，不能用另一套口径。"""
        where, params = _task_filter(session_id, status, q)
        with self._lock, self._conn() as c:
            return c.execute(f"SELECT COUNT(*) FROM tasks{where}", params).fetchone()[0]

    def task_stats(self, now_ts: int, day_start_ts: int) -> dict:
        """一次聚合出面板顶部要的数：各状态条数 + 待触发里逾期/今天要跑/周期的条数。"""
        with self._lock, self._conn() as c:
            by_status = {r["status"]: int(r["n"]) for r in c.execute(
                "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")}
            p = c.execute(
                "SELECT COUNT(*) AS n, "
                "SUM(CASE WHEN due_ts < ? THEN 1 ELSE 0 END) AS overdue, "
                "SUM(CASE WHEN due_ts >= ? AND due_ts < ? THEN 1 ELSE 0 END) AS today, "
                "SUM(CASE WHEN rule <> '' THEN 1 ELSE 0 END) AS periodic "
                "FROM tasks WHERE status='pending'",
                # 今天从「现在」起算：已经过点的那几条记在 overdue 里，不重复计一次
                (int(now_ts), max(int(now_ts), int(day_start_ts)), int(day_start_ts) + 86400),
            ).fetchone()
        total = sum(by_status.values())
        return {
            "total": total,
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
        """到期待触发的任务（含停机期间错过的，由调用方按宽限决定跑不跑）。"""
        with self._lock, self._conn() as c:
            rows = c.execute(
                "SELECT * FROM tasks WHERE status='pending' AND due_ts<=? "
                "ORDER BY due_ts ASC LIMIT ?",
                (int(now_ts), int(limit)),
            ).fetchall()
        return [dict(r) for r in rows]

    def finish_task(self, rid: int, status: str, fired_at: str | None = None) -> int:
        """把任务置为 fired / cancelled / expired / failed；只动 pending 的行，返回真正改到的行数。"""
        with self._lock, self._conn() as c:
            cur = c.execute(
                "UPDATE tasks SET status=?, fired_at=? WHERE id=? AND status='pending'",
                (status, fired_at, int(rid)),
            )
            return cur.rowcount

    def complete_task(self, rid: int, fired_at: str) -> int:
        """周期项排满/算不出下一场时的收尾：这一场也算跑过，然后置 fired 退场。

        和 finish_task 分开，是因为「已跑场数」只有在真跑完的那条路上才该加一格——
        取消与过期走的还是原来那条。跑成了就把失败计数清零。
        """
        with self._lock, self._conn() as c:
            cur = c.execute(
                "UPDATE tasks SET status='fired', fired_at=?, fired_count=fired_count+1, "
                "last_fired_at=?, fail_count=0, last_error=NULL WHERE id=? AND status='pending'",
                (fired_at, fired_at, int(rid)),
            )
            return cur.rowcount

    def reschedule_task(self, rid: int, next_due_ts: int, fired_at: str) -> int:
        """周期项跑完一场：记一次并清零失败计数，把到期推到下一场，状态仍是 pending（改不到就说明已被取消）。"""
        with self._lock, self._conn() as c:
            cur = c.execute(
                "UPDATE tasks SET due_ts=?, fired_count=fired_count+1, last_fired_at=?, "
                "fail_count=0, last_error=NULL WHERE id=? AND status='pending'",
                (int(next_due_ts), fired_at, int(rid)),
            )
            return cur.rowcount

    def skip_task(self, rid: int, next_due_ts: int) -> int:
        """周期项错过宽限：只把到期推到下一场——错过的那几场不算跑过。"""
        with self._lock, self._conn() as c:
            cur = c.execute(
                "UPDATE tasks SET due_ts=? WHERE id=? AND status='pending'",
                (int(next_due_ts), int(rid)),
            )
            return cur.rowcount

    def fail_task(self, rid: int, error: str, max_failures: int) -> dict:
        """一次没跑成：记一笔失败次数与原因，连着失败到上限就置 failed 退场。

        不到上限时行仍是 pending，由巡检下一轮重试（超宽限自然过期）；
        到了上限就不再占着 pending 反复烧请求，要恢复得在面板上改时间重新排。
        """
        with self._lock, self._conn() as c:
            row = c.execute(
                "SELECT fail_count FROM tasks WHERE id=? AND status='pending'", (int(rid),)
            ).fetchone()
            if row is None:
                return {"count": 0, "terminal": False}
            count = int(row["fail_count"] or 0) + 1
            terminal = count >= max(1, int(max_failures))
            reason = (error or "")[:200]
            if terminal:
                c.execute(
                    "UPDATE tasks SET fail_count=?, last_error=?, status='failed', fired_at=? "
                    "WHERE id=?", (count, reason, _now(), int(rid)))
            else:
                c.execute("UPDATE tasks SET fail_count=?, last_error=? WHERE id=?",
                          (count, reason, int(rid)))
        return {"count": count, "terminal": terminal}

    def update_task(self, rid: int, due_ts: int | None = None,
                    instruction: str | None = None) -> int:
        """面板改时间/指令：只动还在排的和失败退场的行，其余终态改不了（改历史等于伪造发生过的事）。

        改一次就是重新排上：failed 的行回到 pending，失败计数跟着清零。
        """
        sets, params = [], []
        if due_ts is not None:
            sets.append("due_ts=?")
            params.append(int(due_ts))
        if instruction is not None:
            sets.append("instruction=?")
            params.append(instruction)
        if not sets:
            return 0
        sets += ["status='pending'", "fail_count=0", "last_error=NULL", "fired_at=NULL"]
        params.append(int(rid))
        with self._lock, self._conn() as c:
            cur = c.execute(
                f"UPDATE tasks SET {', '.join(sets)} WHERE id=? AND status IN ('pending','failed')",
                params)
            return cur.rowcount

    def delete_task(self, rid: int) -> int:
        """物理删掉一行（面板「删除」和 CLI 用）；取消才是让它不再触发的动作，删除只清记录。"""
        with self._lock, self._conn() as c:
            cur = c.execute("DELETE FROM tasks WHERE id=?", (int(rid),))
            return cur.rowcount

    def delete_terminal_before(self, cutoff: str) -> int:
        """删掉落定时间早于 cutoff 的终态行（保留天数到了就退场，pending 永不参与）。"""
        with self._lock, self._conn() as c:
            cur = c.execute(
                "DELETE FROM tasks WHERE status<>'pending' "
                "AND COALESCE(last_fired_at, fired_at, created_at) <= ?", (cutoff,))
            return cur.rowcount

    def delete_oldest_terminal(self, n: int) -> int:
        """从最旧的终态行开始删 n 条，用于总量上限腾地方。"""
        if n <= 0:
            return 0
        with self._lock, self._conn() as c:
            ids = [r["id"] for r in c.execute(
                "SELECT id FROM tasks WHERE status<>'pending' "
                "ORDER BY COALESCE(last_fired_at, fired_at, created_at) ASC LIMIT ?", (int(n),))]
            if not ids:
                return 0
            c.executemany("DELETE FROM tasks WHERE id=?", [(i,) for i in ids])
            return len(ids)

    def purge_tasks(self, session_id: str | None = None, status: str | None = None,
                        before_ts: int | None = None) -> int:
        """面板/CLI 的批量清理：只碰终态行；条件全空时删 0 条（整库清空不靠这条路）。

        before_ts 卡的是「落定时间」（last_fired_at / fired_at / created_at）而不是到期时间：
        一条任务过期后可能还挂着旧 due_ts，按到期时间清会把刚取消的行也带走。
        """
        if not any((session_id, status, before_ts)):
            return 0
        if status == "pending":
            return 0  # 待触发的行要退场得走「取消」，清理不替人删掉还没跑的东西
        where = ["status<>'pending'"]
        params: list = []
        if session_id:
            where.append("session_id=?")
            params.append(session_id)
        if status:
            where.append("status=?")
            params.append(status)
        if before_ts:
            where.append("COALESCE(last_fired_at, fired_at, created_at) <= ?")
            params.append(datetime.fromtimestamp(int(before_ts)).strftime("%Y-%m-%d %H:%M:%S"))
        sql = " AND ".join(where)
        with self._lock, self._conn() as c:
            n = c.execute(f"SELECT COUNT(*) FROM tasks WHERE {sql}", params).fetchone()[0]
            c.execute(f"DELETE FROM tasks WHERE {sql}", params)
        return n