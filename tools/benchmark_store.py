"""Measure how the results side of Reclaim copes with a very large scan, without needing millions of real files.

It fills a scan database with synthetic files (about a quarter of them duplicates), then times the operations the
interface performs on it: building the duplicate groups, showing the first and a deep page of results in every sort
order, searching, the overview totals and charts, and forgetting files after a delete.

    python tools/benchmark_store.py              # 1,000,000 files
    python tools/benchmark_store.py 3000000      # more, needs a few GB of free disk space for a minute or two

Nothing here touches your real files or your Reclaim data folder.
"""
from __future__ import annotations

import hashlib
import os
import random
import resource
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reclaim.core import analytics  # noqa: E402
from reclaim.core.devices import Device  # noqa: E402
from reclaim.core.history import HistoryStore  # noqa: E402
from reclaim.core.store import ScanStore  # noqa: E402

EXTS = ["jpg", "png", "mp4", "mp3", "pdf", "docx", "txt", "zip", "xlsx", "heic", "mov", "psd"]


def rss_mb() -> float:
    kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return kb / 1024 if sys.platform != "darwin" else kb / (1024 * 1024)


class Clock:
    def __init__(self) -> None:
        self.rows: list[tuple[str, float, str]] = []

    def time(self, label: str, fn, note=lambda r: ""):
        t0 = time.perf_counter()
        result = fn()
        dt = time.perf_counter() - t0
        self.rows.append((label, dt, note(result)))
        print(f"  {label:<46}{dt * 1000:>10.0f} ms   {note(result)}", flush=True)
        return result


def fill(store: ScanStore, n: int, rng: random.Random) -> int:
    """About a quarter of the files are copies of each other (groups of 2 to 4); the rest are unique."""
    c = store.conn
    batch: list[tuple] = []
    made = 0
    group = 0
    sql = ("INSERT INTO files(src,path,rel,name,ext,size,mtime_ns,ctime_ns,hash,state) VALUES (?,?,?,?,?,?,?,?,?,0)")
    base_t = 1_600_000_000_000_000_000

    def add(src: int, i: int, ext: str, size: int, h: str) -> None:
        folder = f"photos/{2000 + i % 25}/{i % 97:02d}"
        name = f"file_{i:08d}.{ext}"
        root = "/data/A" if src == 0 else "/data/B"
        batch.append((src, f"{root}/{folder}/{name}", f"{folder}/{name}", name, ext, size,
                      base_t + i * 1_000_003, base_t + i * 999_983, h))

    i = 0
    while made < n:
        ext = EXTS[i % len(EXTS)]
        size = int(rng.lognormvariate(11.5, 2.0)) + 1
        if rng.random() < 0.10:                      # a duplicate group
            copies = rng.choice((2, 2, 2, 3, 4))
            h = hashlib.sha256(f"g{group}".encode()).hexdigest()
            group += 1
            spread = rng.random() < 0.7              # most groups have one copy on each side
            for k in range(copies):
                add((k % 2) if spread else 0, i, ext, size, h)
                i += 1
                made += 1
        else:
            add(i % 2, i, ext, size, hashlib.sha256(f"u{i}".encode()).hexdigest())
            i += 1
            made += 1
        if len(batch) >= 50_000:
            c.executemany(sql, batch)
            batch.clear()
    if batch:
        c.executemany(sql, batch)
    c.commit()
    return made


def main() -> None:
    n = int(sys.argv[1].replace(",", "").replace("_", "")) if len(sys.argv) > 1 else 1_000_000
    rng = random.Random(7)
    with tempfile.TemporaryDirectory(prefix="reclaim_bench_") as tmp:
        print(f"Synthetic scan of {n:,} files in {tmp}\n")
        store = ScanStore(os.path.join(tmp, "scan.db"))
        history = HistoryStore(os.path.join(tmp, "history.db"))
        clock = Clock()

        clock.time("Fill the scan database", lambda: fill(store, n, rng), lambda r: f"{r:,} files")
        clock.time("Build duplicate groups and indexes", store.build_groups)
        totals = clock.time("Overview totals", store.totals,
                            lambda t: f"{t['groups']:,} groups, {t['redundant_files']:,} extra copies")
        clock.time("File-type breakdown (everything)", store.category_breakdown, lambda r: f"{len(r)} types")
        clock.time("File-type breakdown (duplicates)", store.duplicate_category_breakdown, lambda r: f"{len(r)} types")
        clock.time("Count of groups", store.group_count)

        print("\nResults table")
        for order in ("recoverable", "size", "copies", "name", "newest"):
            for desc in (True, False):
                label = f"First page, sorted by {order} {'desc' if desc else 'asc'}"
                clock.time(label, lambda o=order, d=desc: store.group_page(0, 200, o, d), lambda r: f"{len(r)} rows")
        mid = totals["groups"] // 2
        clock.time("Page in the middle of the list", lambda: store.group_page(mid, 200, "recoverable", True),
                   lambda r: f"offset {mid:,}")
        clock.time("Page at the very end", lambda: store.group_page(max(0, totals["groups"] - 200), 200, "recoverable", True))
        clock.time("Only groups that span both sources", lambda: store.group_page(0, 200, where="both"))
        clock.time("Filter by file type", lambda: store.group_count(category="Images"))
        clock.time("Filter by minimum size", lambda: store.group_count(min_size=5_000_000))
        clock.time("Search by file name (one hit)", lambda: store.group_count(search="file_00123456"),
                   lambda r: f"{r} groups")
        clock.time("Search by folder (many hits)", lambda: store.group_count(search="photos/2010"), lambda r: f"{r:,} groups")
        hashes = clock.time("Select every group (bulk choice)", lambda: store.all_group_hashes(), lambda r: f"{len(r):,} hashes")
        clock.time("Load the copies of 200 groups", lambda: store.copies_many(hashes[:200]))

        print("\nOverview")
        store.set_meta("finished", "1")      # the dashboard only reads a scan that completed
        devices = [Device(id="a", name="Drive A", mount="/data/A", kind="ssd", fs="ext4", total=4 * 10**12, free=10**12),
                   Device(id="b", name="Drive B", mount="/data/B", kind="hdd", fs="ext4", total=8 * 10**12, free=2 * 10**12)]
        a = clock.time("Full analytics for the dashboard",
                       lambda: analytics.compute(store, history, devices, {0: "/data/A", 1: "/data/B"}),
                       lambda r: f"{len(r.categories)} types, {len(r.devices)} drives")
        assert a.has_scan and a.files_scanned >= n * 0.99, "the benchmark must exercise the real dashboard path"

        print("\nAfter a delete")
        victims = [r[0] for r in store.conn.execute(
            "SELECT path FROM files WHERE src=1 AND hash IN (SELECT hash FROM groups WHERE na>0 AND nb>0 LIMIT 20000)")]
        clock.time("Forget the deleted files, refresh their groups", lambda: store.remove_paths(victims), lambda r: f"{r:,} files")
        clock.time("Totals again", store.totals, lambda t: f"{t['groups']:,} groups left")

        store.close()
        db_mb = sum(os.path.getsize(os.path.join(tmp, f)) for f in os.listdir(tmp) if f.startswith("scan.db")) / 1e6
        print(f"\nScan database size: {db_mb:,.0f} MB   Peak memory of this process: {rss_mb():,.0f} MB")


if __name__ == "__main__":
    main()
