"""SQLite storage: the scan inventory, the persistent hash cache, and shared connection plumbing.

The inventory lives on disk so that millions of files never have to fit in memory. The interface
reads it page by page. Each thread gets its own connection (WAL mode), so the scanner can write
while the interface reads.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from typing import Any, Iterable, Iterator, Optional

from .fsutil import category_for_ext
from .models import FileRec, GroupRow

log = logging.getLogger("reclaim")


class ThreadDB:
    """One sqlite3 connection per thread against the same file."""

    SCHEMA = ""

    def __init__(self, path: str, *, synchronous: str = "NORMAL") -> None:
        self.path = str(path)
        self._synchronous = synchronous
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        self.recovered_from: Optional[str] = None   # set when an unreadable file had to be set aside
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        try:
            self._prepare()
        except sqlite3.OperationalError:
            raise                                   # locked, disk full, no permission: not a damaged file
        except sqlite3.DatabaseError as exc:
            self.recovered_from = self._set_aside()
            log.warning("%s was not a readable database (%s). It was kept as %s and a new one was started.",
                        self.path, exc, self.recovered_from)
            self._prepare()

    def _prepare(self) -> None:
        c = self.conn
        c.executescript(self.SCHEMA)
        c.commit()

    def _set_aside(self) -> str:
        """Rename a damaged database (and its journal files) out of the way so a fresh one can start."""
        self.close()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = f"{self.path}.corrupt-{stamp}"
        n = 1
        while os.path.exists(target):
            n += 1
            target = f"{self.path}.corrupt-{stamp}-{n}"
        os.replace(self.path, target)
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                os.replace(self.path + suffix, target + suffix)
            except OSError:
                pass
        return target

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=60, check_same_thread=False)
            try:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute(f"PRAGMA synchronous={self._synchronous}")
            except Exception:
                c.close()                           # an open handle would stop the damaged file being renamed
                raise
            c.create_function("pylower", 1, lambda s: s.lower() if isinstance(s, str) else s, deterministic=True)
            c.create_function("category", 1, category_for_ext, deterministic=True)
            self._local.c = c
            with self._lock:
                self._all.append(c)
        return c

    def close(self) -> None:
        with self._lock:
            conns, self._all = self._all, []
        for c in conns:
            try:
                c.close()
            except sqlite3.Error:
                pass
        self._local = threading.local()


# ----------------------------------------------------------------------------- hash cache
class HashCache(ThreadDB):
    """Remembers full hashes by (path, size, modified time) so rescans skip unchanged files.

    The cache only speeds up *scans*. Before anything is deleted or moved, files are re-read and
    hashed fresh, so a stale cache entry can never cause data loss.
    """

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS cache(path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, sha TEXT NOT NULL);
    """

    def lookup(self, items: list[tuple[str, int, int]]) -> dict[str, str]:
        """items: (path, size, mtime_ns). Returns {path: sha256} for entries that still match."""
        found: dict[str, str] = {}
        c = self.conn
        for i in range(0, len(items), 400):
            chunk = items[i:i + 400]
            marks = ",".join("?" * len(chunk))
            want = {p: (s, m) for p, s, m in chunk}
            for path, size, mtime, sha in c.execute(f"SELECT path,size,mtime_ns,sha FROM cache WHERE path IN ({marks})",
                                                    [p for p, _, _ in chunk]):
                if want.get(path) == (size, mtime):
                    found[path] = sha
        return found

    def put_many(self, rows: Iterable[tuple[str, int, int, str]]) -> None:
        c = self.conn
        c.executemany("INSERT OR REPLACE INTO cache(path,size,mtime_ns,sha) VALUES (?,?,?,?)", list(rows))
        c.commit()

    def count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM cache").fetchone()[0]

    def clear(self) -> None:
        self.conn.execute("DELETE FROM cache")
        self.conn.commit()
        self.conn.execute("VACUUM")


# ----------------------------------------------------------------------------- scan inventory
_FILE_COLS = "id,src,path,rel,name,ext,size,mtime_ns,ctime_ns,hash"
_GROUP_COLS = "hash,size,n,na,nb,recoverable,cat,name,newest"

ORDERS = {
    "recoverable": "recoverable",
    "size": "size",
    "copies": "n",
    "name": "name COLLATE NOCASE",
    "newest": "newest",
}


class ScanStore(ThreadDB):
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS files(
      id INTEGER PRIMARY KEY, src INTEGER NOT NULL, path TEXT NOT NULL, rel TEXT NOT NULL,
      name TEXT NOT NULL, ext TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
      ctime_ns INTEGER NOT NULL, qhash BLOB, hash TEXT, state INTEGER NOT NULL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS idx_files_size ON files(size);
    CREATE INDEX IF NOT EXISTS idx_files_hash ON files(hash);
    CREATE TABLE IF NOT EXISTS groups(
      hash TEXT PRIMARY KEY, size INTEGER, n INTEGER, na INTEGER, nb INTEGER,
      recoverable INTEGER, cat TEXT, name TEXT, newest INTEGER);
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS errors(id INTEGER PRIMARY KEY, path TEXT, message TEXT);
    """
    # files.state: 0 = normal, 1 = unreadable or changed while scanning, 2 = needs comparison

    def __init__(self, path: str) -> None:
        super().__init__(path, synchronous="OFF")

    # ---- lifecycle
    def reset(self) -> None:
        c = self.conn
        c.executescript("DELETE FROM files; DELETE FROM groups; DELETE FROM meta; DELETE FROM errors;")
        c.commit()

    def set_meta(self, key: str, value: Any) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES (?,?)", (key, json.dumps(value)))
        self.conn.commit()

    def get_meta(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    # ---- discovery
    def add_files(self, rows: list[tuple]) -> None:
        c = self.conn
        c.executemany("INSERT INTO files(src,path,rel,name,ext,size,mtime_ns,ctime_ns) VALUES (?,?,?,?,?,?,?,?)", rows)
        c.commit()

    def add_error(self, path: str, message: str) -> None:
        c = self.conn
        if c.execute("SELECT COUNT(*) FROM errors").fetchone()[0] < 500:
            c.execute("INSERT INTO errors(path,message) VALUES (?,?)", (path, message))
            c.commit()

    def errors(self) -> list[tuple[str, str]]:
        return list(self.conn.execute("SELECT path,message FROM errors ORDER BY id"))

    # ---- comparison stages
    def mark_candidates(self) -> tuple[int, int]:
        """Flag files that share their size with at least one other file. Returns (files, bytes)."""
        c = self.conn
        c.execute("UPDATE files SET state=2 WHERE state=0 AND size IN "
                  "(SELECT size FROM files WHERE state=0 GROUP BY size HAVING COUNT(*)>1)")
        c.commit()
        return self.candidate_stats()

    def candidate_stats(self) -> tuple[int, int]:
        row = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files WHERE state=2").fetchone()
        return int(row[0]), int(row[1])

    def pending_hash_stats(self) -> tuple[int, int]:
        row = self.conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(size),0) FROM files WHERE state=2 AND hash IS NULL").fetchone()
        return int(row[0]), int(row[1])

    def _batches(self, where: str, params: tuple, cols: str, batch: int = 5000) -> Iterator[list[tuple]]:
        """Keyset-paginated reads: constant memory, and safe while the same table is being updated."""
        last = 0
        while True:
            rows = self.conn.execute(
                f"SELECT {cols} FROM files WHERE {where} AND id>? ORDER BY id LIMIT {batch}", (*params, last)).fetchall()
            if not rows:
                return
            last = rows[-1][0]
            yield rows

    def fingerprint_target_count(self, min_size: int) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM files WHERE state=2 AND qhash IS NULL AND size>=?", (min_size,)).fetchone()[0]

    def fingerprint_targets(self, min_size: int) -> Iterator[list[tuple]]:
        return self._batches("state=2 AND qhash IS NULL AND size>=?", (min_size,), "id,path,size")

    def hash_targets(self) -> Iterator[list[tuple]]:
        return self._batches("state=2 AND hash IS NULL", (), "id,path,size,mtime_ns")

    def set_qhashes(self, rows: list[tuple[bytes, int]]) -> None:
        self.conn.executemany("UPDATE files SET qhash=? WHERE id=?", rows)
        self.conn.commit()

    def set_hashes(self, rows: list[tuple[str, int]]) -> None:
        self.conn.executemany("UPDATE files SET hash=? WHERE id=?", rows)
        self.conn.commit()

    def mark_problem(self, ids: list[int]) -> None:
        self.conn.executemany("UPDATE files SET state=1 WHERE id=?", [(i,) for i in ids])
        self.conn.commit()

    def prune_by_fingerprint(self) -> None:
        """Files whose (size, fingerprint) is unique cannot have a duplicate: drop them from comparison."""
        self.conn.execute(
            "UPDATE files SET state=0 WHERE state=2 AND qhash IS NOT NULL AND (size,qhash) IN "
            "(SELECT size,qhash FROM files WHERE state=2 AND qhash IS NOT NULL GROUP BY size,qhash HAVING COUNT(*)=1)")
        self.conn.commit()

    # a duplicate group is every hash that more than one readable file shares
    _GROUPS_SQL = ("INSERT INTO groups(hash,size,n,na,nb,recoverable,cat,name,newest) "
                   "SELECT hash, MIN(size), COUNT(*), SUM(src=0), SUM(src=1), MIN(size)*(COUNT(*)-1), "
                   "category(MIN(ext)), MIN(name), MAX(mtime_ns) FROM files WHERE hash IS NOT NULL AND state!=1 {extra} "
                   "GROUP BY hash HAVING COUNT(*)>1")

    def build_groups(self) -> None:
        c = self.conn
        c.execute("DELETE FROM groups")
        c.execute(self._GROUPS_SQL.format(extra=""))
        # one index per sortable column so a page of a million-group result is an index range scan, not a full sort
        for name, expr in (("rec", "recoverable"), ("size", "size"), ("n", "n"),
                           ("name", "name COLLATE NOCASE"), ("newest", "newest")):
            c.execute(f"CREATE INDEX IF NOT EXISTS idx_groups_{name} ON groups({expr}, hash)")
        c.commit()

    def remove_paths(self, paths: list[str]) -> int:
        """Forget files that no longer exist (after a delete or a move) and refresh only the groups they belonged to.

        Regrouping a few thousand hashes takes a moment even on a scan of millions of files, where a full rebuild
        would take many seconds."""
        c = self.conn
        c.execute("CREATE INDEX IF NOT EXISTS idx_files_path ON files(path)")
        removed = 0
        affected: set[str] = set()
        for i in range(0, len(paths), 500):
            chunk = paths[i:i + 500]
            marks = ",".join("?" * len(chunk))
            affected.update(r[0] for r in c.execute(
                f"SELECT DISTINCT hash FROM files WHERE path IN ({marks}) AND hash IS NOT NULL", chunk))
            cur = c.execute(f"DELETE FROM files WHERE path IN ({marks})", chunk)
            removed += max(cur.rowcount, 0)
        self._refresh_groups(sorted(affected))
        c.commit()
        return removed

    def _refresh_groups(self, hashes: list[str]) -> None:
        c = self.conn
        for i in range(0, len(hashes), 500):
            chunk = hashes[i:i + 500]
            marks = ",".join("?" * len(chunk))
            c.execute(f"DELETE FROM groups WHERE hash IN ({marks})", chunk)
            c.execute(self._GROUPS_SQL.format(extra=f"AND hash IN ({marks})"), chunk)

    # ---- reading results
    @staticmethod
    def _group_where(search: str, category: Optional[str], where: str, min_size: int) -> tuple[str, list]:
        clauses, params = ["1=1"], []
        if where == "both":
            clauses.append("g.na>0 AND g.nb>0")
        elif where == "a":
            clauses.append("g.nb=0")
        elif where == "b":
            clauses.append("g.na=0")
        if category and category != "All":
            clauses.append("g.cat=?")
            params.append(category)
        if min_size:
            clauses.append("g.size>=?")
            params.append(int(min_size))
        if search:
            clauses.append("EXISTS (SELECT 1 FROM files f WHERE f.hash=g.hash AND instr(pylower(f.path), ?)>0)")
            params.append(search.lower())
        return " AND ".join(clauses), params

    def group_count(self, search: str = "", category: Optional[str] = None, where: str = "all", min_size: int = 0) -> int:
        w, p = self._group_where(search, category, where, min_size)
        return self.conn.execute(f"SELECT COUNT(*) FROM groups g WHERE {w}", p).fetchone()[0]

    def group_summary(self, **filters) -> tuple[int, int, int]:
        """(groups, redundant copies, recoverable bytes) for the filtered groups."""
        w, p = self._group_where(filters.get("search", ""), filters.get("category"), filters.get("where", "all"),
                                 filters.get("min_size", 0))
        row = self.conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(n-1),0), COALESCE(SUM(recoverable),0) FROM groups g WHERE {w}", p).fetchone()
        return int(row[0]), int(row[1]), int(row[2])

    def group_page(self, offset: int, limit: int, order: str = "recoverable", descending: bool = True,
                   search: str = "", category: Optional[str] = None, where: str = "all", min_size: int = 0) -> list[GroupRow]:
        w, p = self._group_where(search, category, where, min_size)
        col = ORDERS.get(order, "recoverable")
        direction = "DESC" if descending else "ASC"
        rows = self.conn.execute(
            f"SELECT {_GROUP_COLS} FROM groups g WHERE {w} ORDER BY {col} {direction}, hash {direction} LIMIT ? OFFSET ?",
            (*p, limit, offset)).fetchall()
        return [GroupRow(*r) for r in rows]

    def all_group_hashes(self, **filters) -> list[str]:
        w, p = self._group_where(filters.get("search", ""), filters.get("category"), filters.get("where", "all"),
                                 filters.get("min_size", 0))
        return [r[0] for r in self.conn.execute(f"SELECT hash FROM groups g WHERE {w}", p)]

    def get_group(self, hash_: str) -> Optional[GroupRow]:
        row = self.conn.execute(f"SELECT {_GROUP_COLS} FROM groups WHERE hash=?", (hash_,)).fetchone()
        return GroupRow(*row) if row else None

    def copies(self, hash_: str) -> list[FileRec]:
        rows = self.conn.execute(
            f"SELECT {_FILE_COLS} FROM files WHERE hash=? AND state!=1 ORDER BY src, path", (hash_,)).fetchall()
        return [FileRec(*r) for r in rows]

    def copies_many(self, hashes: list[str]) -> dict[str, list[FileRec]]:
        out: dict[str, list[FileRec]] = {h: [] for h in hashes}
        for i in range(0, len(hashes), 400):
            chunk = hashes[i:i + 400]
            marks = ",".join("?" * len(chunk))
            for r in self.conn.execute(
                    f"SELECT {_FILE_COLS} FROM files WHERE hash IN ({marks}) AND state!=1 ORDER BY src, path", chunk):
                out[r[9]].append(FileRec(*r))
        return out

    def iter_files(self, batch: int = 5000) -> Iterator[list[FileRec]]:
        for rows in self._batches("1=1", (), _FILE_COLS, batch):
            yield [FileRec(*r) for r in rows]

    # ---- statistics
    def totals(self) -> dict:
        c = self.conn
        row = c.execute(
            "SELECT COUNT(*), COALESCE(SUM(size),0), COALESCE(SUM(src=0),0), COALESCE(SUM(src=1),0), "
            "COALESCE(SUM(CASE WHEN src=0 THEN size END),0), COALESCE(SUM(CASE WHEN src=1 THEN size END),0) "
            "FROM files").fetchone()
        g = c.execute("SELECT COUNT(*), COALESCE(SUM(n-1),0), COALESCE(SUM(recoverable),0), "
                      "COALESCE(SUM(na>0 AND nb>0),0), COALESCE(SUM(n),0) FROM groups").fetchone()
        return {
            "files": row[0], "bytes": row[1], "files_a": row[2], "files_b": row[3],
            "bytes_a": row[4], "bytes_b": row[5],
            "groups": g[0], "redundant_files": g[1], "recoverable_bytes": g[2], "groups_in_both": g[3],
            "files_in_groups": g[4],
        }

    def category_breakdown(self) -> dict[str, tuple[int, int]]:
        out: dict[str, list[int]] = {}
        for ext, n, size in self.conn.execute("SELECT ext, COUNT(*), COALESCE(SUM(size),0) FROM files GROUP BY ext"):
            cat = category_for_ext(ext)
            acc = out.setdefault(cat, [0, 0])
            acc[0] += n
            acc[1] += size
        return {k: (v[0], v[1]) for k, v in out.items()}

    def duplicate_category_breakdown(self) -> dict[str, tuple[int, int]]:
        """category -> (redundant copies, recoverable bytes)."""
        return {cat: (int(n), int(rec)) for cat, n, rec in self.conn.execute(
            "SELECT cat, SUM(n-1), SUM(recoverable) FROM groups GROUP BY cat")}
