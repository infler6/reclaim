"""Operation history: every merge and delete is a persisted job made of per-file items.

Persisting the plan is what makes interrupted operations resumable and every action auditable.
Item status: pending -> done | skipped | failed.
Operation state: planned, running, completed, completed_with_errors, cancelled, interrupted, failed.
"""
from __future__ import annotations

import json
import time
from typing import Iterable, Iterator, Optional

from .store import ThreadDB

FINISHED_STATES = ("completed", "completed_with_errors", "cancelled", "interrupted", "failed")
RESUMABLE_STATES = ("planned", "cancelled", "interrupted")

_OP_COLS = ("id,kind,state,title,created_at,started_at,finished_at,params,total_items,done_items,failed_items,"
            "skipped_items,total_bytes,done_bytes,freed_bytes,message")
_OP_KEYS = _OP_COLS.split(",")
_ITEM_COLS = "id,op_id,seq,action,src,dst,size,mtime_ns,sha256,keeper,grp,status,detail,method"
_ITEM_KEYS = _ITEM_COLS.split(",")


class HistoryStore(ThreadDB):
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS operations(
      id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, state TEXT NOT NULL, title TEXT NOT NULL,
      created_at REAL NOT NULL, started_at REAL, finished_at REAL, params TEXT NOT NULL DEFAULT '{}',
      total_items INTEGER NOT NULL DEFAULT 0, done_items INTEGER NOT NULL DEFAULT 0,
      failed_items INTEGER NOT NULL DEFAULT 0, skipped_items INTEGER NOT NULL DEFAULT 0,
      total_bytes INTEGER NOT NULL DEFAULT 0, done_bytes INTEGER NOT NULL DEFAULT 0,
      freed_bytes INTEGER NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT '');
    CREATE TABLE IF NOT EXISTS op_items(
      id INTEGER PRIMARY KEY AUTOINCREMENT, op_id INTEGER NOT NULL, seq INTEGER NOT NULL, action TEXT NOT NULL,
      src TEXT NOT NULL, dst TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0,
      mtime_ns INTEGER NOT NULL DEFAULT 0, sha256 TEXT NOT NULL DEFAULT '', keeper TEXT NOT NULL DEFAULT '',
      grp TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending', detail TEXT NOT NULL DEFAULT '',
      method TEXT NOT NULL DEFAULT '', dst_key TEXT NOT NULL DEFAULT '');
    CREATE INDEX IF NOT EXISTS idx_op_items_run ON op_items(op_id, status, seq);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_op_items_dst ON op_items(op_id, dst_key) WHERE dst_key != '';
    """

    # ------------------------------------------------------------------ creating
    def create_operation(self, kind: str, title: str, params: dict, state: str = "planned") -> int:
        cur = self.conn.execute(
            "INSERT INTO operations(kind,state,title,created_at,params) VALUES (?,?,?,?,?)",
            (kind, state, title, time.time(), json.dumps(params, default=str)))
        self.conn.commit()
        return int(cur.lastrowid)

    def add_item(self, op_id: int, seq: int, action: str, src: str, dst: str = "", size: int = 0, mtime_ns: int = 0,
                 sha256: str = "", keeper: str = "", grp: str = "", status: str = "pending", detail: str = "",
                 dst_key: str = "") -> bool:
        """Insert one item. Returns False when `dst_key` is already planned (a name collision inside the plan)."""
        import sqlite3
        try:
            self.conn.execute(
                "INSERT INTO op_items(op_id,seq,action,src,dst,size,mtime_ns,sha256,keeper,grp,status,detail,dst_key) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (op_id, seq, action, src, dst, size, mtime_ns, sha256, keeper, grp, status, detail, dst_key))
            return True
        except sqlite3.IntegrityError:
            return False

    def add_items_bulk(self, op_id: int, rows: Iterable[tuple]) -> None:
        """rows: (seq, action, src, size, mtime_ns, sha256, keeper_json, grp)."""
        self.conn.executemany(
            "INSERT INTO op_items(op_id,seq,action,src,size,mtime_ns,sha256,keeper,grp) VALUES (?,?,?,?,?,?,?,?,?)",
            [(op_id, *r) for r in rows])

    def commit(self) -> None:
        self.conn.commit()

    def finalize_plan(self, op_id: int, total_bytes: int, params: Optional[dict] = None) -> None:
        self.conn.commit()
        self.refresh_counts(op_id)
        self.conn.execute("UPDATE operations SET total_bytes=? WHERE id=?", (int(total_bytes), op_id))
        if params is not None:
            self.conn.execute("UPDATE operations SET params=? WHERE id=?", (json.dumps(params, default=str), op_id))
        self.conn.commit()

    # ------------------------------------------------------------------ reading
    @staticmethod
    def _op(row) -> dict:
        d = dict(zip(_OP_KEYS, row))
        try:
            d["params"] = json.loads(d["params"] or "{}")
        except ValueError:
            d["params"] = {}
        return d

    def get_operation(self, op_id: int) -> Optional[dict]:
        row = self.conn.execute(f"SELECT {_OP_COLS} FROM operations WHERE id=?", (op_id,)).fetchone()
        return self._op(row) if row else None

    def list_operations(self, limit: int = 300) -> list[dict]:
        rows = self.conn.execute(f"SELECT {_OP_COLS} FROM operations ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._op(r) for r in rows]

    def pending_batches(self, op_id: int, batch: int = 200) -> Iterator[list[dict]]:
        last = 0
        while True:
            rows = self.conn.execute(
                f"SELECT {_ITEM_COLS} FROM op_items WHERE op_id=? AND status='pending' AND id>? ORDER BY id LIMIT ?",
                (op_id, last, batch)).fetchall()
            if not rows:
                return
            last = rows[-1][0]
            yield [dict(zip(_ITEM_KEYS, r)) for r in rows]

    def items(self, op_id: int, status: Optional[str] = None, limit: int = 1000, offset: int = 0) -> list[dict]:
        sql, params = f"SELECT {_ITEM_COLS} FROM op_items WHERE op_id=?", [op_id]
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id LIMIT ? OFFSET ?"
        rows = self.conn.execute(sql, (*params, limit, offset)).fetchall()
        return [dict(zip(_ITEM_KEYS, r)) for r in rows]

    def item_count(self, op_id: int, status: Optional[str] = None) -> int:
        if status:
            return self.conn.execute("SELECT COUNT(*) FROM op_items WHERE op_id=? AND status=?", (op_id, status)).fetchone()[0]
        return self.conn.execute("SELECT COUNT(*) FROM op_items WHERE op_id=?", (op_id,)).fetchone()[0]

    def iter_items(self, op_id: int, batch: int = 2000) -> Iterator[list[dict]]:
        last = 0
        while True:
            rows = self.conn.execute(
                f"SELECT {_ITEM_COLS} FROM op_items WHERE op_id=? AND id>? ORDER BY id LIMIT ?", (op_id, last, batch)).fetchall()
            if not rows:
                return
            last = rows[-1][0]
            yield [dict(zip(_ITEM_KEYS, r)) for r in rows]

    # ------------------------------------------------------------------ updating
    def update_items(self, rows: list[tuple[str, str, str, int]]) -> None:
        """rows: (status, detail, method, item_id)."""
        self.conn.executemany("UPDATE op_items SET status=?, detail=?, method=? WHERE id=?", rows)
        self.conn.commit()

    def refresh_counts(self, op_id: int) -> dict:
        c = self.conn
        c.execute(
            "UPDATE operations SET "
            "total_items=(SELECT COUNT(*) FROM op_items WHERE op_id=:o),"
            "done_items=(SELECT COUNT(*) FROM op_items WHERE op_id=:o AND status='done'),"
            "failed_items=(SELECT COUNT(*) FROM op_items WHERE op_id=:o AND status='failed'),"
            "skipped_items=(SELECT COUNT(*) FROM op_items WHERE op_id=:o AND status='skipped'),"
            "done_bytes=(SELECT COALESCE(SUM(size),0) FROM op_items WHERE op_id=:o AND status='done'),"
            "freed_bytes=(SELECT COALESCE(SUM(size),0) FROM op_items WHERE op_id=:o AND status='done' AND action='delete') "
            "WHERE id=:o", {"o": op_id})
        c.commit()
        return self.get_operation(op_id) or {}

    def set_state(self, op_id: int, state: str, message: str = "", *, started: bool = False, finished: bool = False) -> None:
        sets, params = ["state=?", "message=?"], [state, message]
        if started:
            sets.append("started_at=?")
            params.append(time.time())
        if finished:
            sets.append("finished_at=?")
            params.append(time.time())
        self.conn.execute(f"UPDATE operations SET {', '.join(sets)} WHERE id=?", (*params, op_id))
        self.conn.commit()

    def retry_failed(self, op_id: int) -> int:
        """Put failed items back in the queue (e.g. after freeing space or allowing permanent deletion)."""
        cur = self.conn.execute(
            "UPDATE op_items SET status='pending', detail='' WHERE op_id=? AND status='failed'", (op_id,))
        if cur.rowcount:
            self.conn.execute("UPDATE operations SET state='planned', message='' WHERE id=?", (op_id,))
        self.conn.commit()
        self.refresh_counts(op_id)
        return cur.rowcount

    def recover_interrupted(self) -> int:
        """Operations still marked 'running' at startup were cut short (crash, power loss, unplugged drive)."""
        cur = self.conn.execute(
            "UPDATE operations SET state='interrupted', message='The app closed before this finished. "
            "Nothing was lost: you can resume it.' WHERE state='running'")
        self.conn.commit()
        return cur.rowcount

    # ------------------------------------------------------------------ housekeeping and stats
    def delete_operation(self, op_id: int) -> None:
        self.conn.execute("DELETE FROM op_items WHERE op_id=?", (op_id,))
        self.conn.execute("DELETE FROM operations WHERE id=?", (op_id,))
        self.conn.commit()

    def clear_finished(self) -> None:
        ids = [r[0] for r in self.conn.execute(
            "SELECT id FROM operations WHERE state IN ('completed','completed_with_errors','cancelled','failed')")]
        for i in ids:
            self.delete_operation(i)

    def lifetime_stats(self) -> dict:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(freed_bytes),0), COUNT(*), "
            "COALESCE(SUM(CASE WHEN kind='delete' THEN done_items END),0), "
            "COALESCE(SUM(CASE WHEN kind='merge' THEN done_items END),0) "
            "FROM operations WHERE state IN ('completed','completed_with_errors','cancelled','interrupted')").fetchone()
        return {"freed_bytes": int(row[0]), "operations": int(row[1]), "files_deleted": int(row[2]), "files_merged": int(row[3])}
