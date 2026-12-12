"""Scan engine: walk both sources, filter by size, fingerprint, then verify with SHA-256.

The scan is strictly read-only. Stages:

1. discover     walk every folder of both sources in parallel (one thread each)
2. sizes        a file can only have a twin if another file has exactly the same size
3. fingerprint  size + first/last 64 KiB rules out most same-size files cheaply
4. hash         full streaming SHA-256 of what is left (cached hashes are reused when the file is unchanged)
5. finalize     group identical hashes and total everything up
"""
from __future__ import annotations

import collections
import os
import queue
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, replace
from typing import Callable, Iterable, Iterator, Optional

from .control import Cancelled, Control
from .fsutil import (ATTR_CLOUD_ONLY, ATTR_REPARSE, IS_WIN, PART_SUFFIX, creation_ns, fs_path, is_hidden,
                     is_system_dir, split_name, win_attrs)
from .hasher import FP_MIN_SIZE, quick_fingerprint, sha256_file
from .models import Progress, Root, ScanOptions, ScanSummary
from .store import HashCache, ScanStore

BATCH_ROWS = 2000


class Scanner:
    def __init__(self, store: ScanStore, roots: list[Root], options: Optional[ScanOptions] = None,
                 control: Optional[Control] = None, on_progress: Optional[Callable[[Progress], None]] = None,
                 cache: Optional[HashCache] = None) -> None:
        self.store = store
        self.roots = roots
        self.options = options or ScanOptions()
        self.control = control or Control()
        self.on_progress = on_progress
        self.cache = cache
        self.p = Progress()
        self._lock = threading.Lock()
        self._skipped: collections.Counter = collections.Counter()
        self._errors = 0
        self._last_emit = 0.0
        self._t0 = 0.0
        self._samples: collections.deque = collections.deque(maxlen=400)
        self._live: dict[int, int] = {}
        self._walk_failure: Optional[BaseException] = None
        self._stop = threading.Event()
        self._hashed_files = 0
        self._hashed_bytes = 0

    # ------------------------------------------------------------------ public
    def run(self) -> ScanSummary:
        self._t0 = time.monotonic()
        try:
            self.store.reset()
            self.store.set_meta("roots", [{"index": r.index, "path": r.path, "label": r.label} for r in self.roots])
            self.store.set_meta("options", asdict(self.options))
            self.store.set_meta("started", time.time())
            self._stage("discover")
            self._discover()
            self._stage("sizes")
            n, b = self.store.mark_candidates()
            self.p.files_to_check = n
            self.p.bytes_to_hash = b
            self._emit(force=True)
            self._stage("fingerprint")
            self._fingerprint()
            self._stage("hash")
            self._hash()
            self._stage("finalize")
            summary = self._finalize()
            self._stage("done")
            return summary
        except Cancelled:
            self._stage("cancelled")
            raise

    # ------------------------------------------------------------------ plumbing
    def _stage(self, name: str) -> None:
        self.p.stage = name
        self.p.stage_done = 0
        self.p.stage_total = 0
        self.p.rate_bps = 0.0
        self.p.eta_seconds = None
        self._samples.clear()
        self._emit(force=True)

    def _emit(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_emit < 0.1:
            return
        self._last_emit = now
        p = self.p
        p.elapsed = now - self._t0
        p.errors = self._errors
        p.paused = self.control.paused
        self._update_rate(now)
        if self.on_progress is not None:
            self.on_progress(replace(p))

    def _update_rate(self, now: float) -> None:
        p = self.p
        if p.stage != "hash" or p.paused:
            return
        self._samples.append((now, p.bytes_hashed, p.stage_done))
        while len(self._samples) > 2 and now - self._samples[0][0] > 8.0:
            self._samples.popleft()
        t0, b0, f0 = self._samples[0]
        dt = now - t0
        if dt < 1.5:
            return
        rate = (p.bytes_hashed - b0) / dt
        frate = (p.stage_done - f0) / dt
        p.rate_bps = rate
        estimates = []
        if rate > 0:
            estimates.append(max(0, p.bytes_to_hash - p.bytes_hashed) / rate)
        if frate > 0 and p.stage_total:
            estimates.append(max(0, p.stage_total - p.stage_done) / frate)
        p.eta_seconds = max(estimates) if estimates else None

    def _skip(self, kind: str) -> None:
        with self._lock:
            self._skipped[kind] += 1

    def _error(self, path: str, exc) -> None:
        with self._lock:
            self._errors += 1
        message = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        try:
            self.store.add_error(path, message)
        except Exception:
            pass

    def _add_bytes(self, n: int) -> None:
        with self._lock:
            self.p.bytes_hashed += n

    def _register_hash(self, digest: str, size: int) -> None:
        key = int(digest[:16], 16)
        seen = self._live.get(key, 0)
        self._live[key] = seen + 1
        if seen:
            self.p.duplicate_files += 1
            self.p.recoverable_bytes += size
            if seen == 1:
                self.p.duplicate_groups += 1

    # ------------------------------------------------------------------ stage 1: discovery
    def _discover(self) -> None:
        q: queue.Queue = queue.Queue(maxsize=64)
        walkers = [threading.Thread(target=self._walk_root, args=(r, q), daemon=True, name=f"reclaim-walk-{r.index}")
                   for r in self.roots]
        for t in walkers:
            t.start()
        finished = 0
        try:
            while finished < len(walkers):
                try:
                    batch = q.get(timeout=0.1)
                except queue.Empty:
                    self.control.checkpoint()
                    self._emit()
                    continue
                if batch is None:
                    finished += 1
                    continue
                self.store.add_files(batch)
                self.p.files_discovered += len(batch)
                self.p.bytes_discovered += sum(row[5] for row in batch)
                self.control.checkpoint()
                self._emit()
        finally:
            self._stop.set()
            deadline = time.monotonic() + 2.0  # unblock walkers that are waiting on a full queue
            while any(t.is_alive() for t in walkers) and time.monotonic() < deadline:
                try:
                    q.get(timeout=0.05)
                except queue.Empty:
                    pass
        if self._walk_failure is not None:
            raise self._walk_failure
        self.control.checkpoint()

    def _tick(self) -> None:
        self.control.checkpoint()
        if self._stop.is_set():
            raise Cancelled()

    def _walk_root(self, root: Root, q: "queue.Queue") -> None:
        opts = self.options
        base = os.path.abspath(root.path)
        prefix_len = len(base.rstrip("\\/")) + 1
        excluded = {n.strip().lower() for n in opts.exclude_names if n and n.strip()}
        try:
            root_dev = os.stat(fs_path(base)).st_dev
        except OSError:
            root_dev = None
        stack = [base]
        batch: list[tuple] = []
        try:
            while stack:
                self._tick()
                directory = stack.pop()
                self.p.current_path = directory
                self.p.dirs_scanned += 1
                try:
                    it = os.scandir(fs_path(directory))
                except OSError as exc:
                    self._error(directory, exc)
                    continue
                with it:
                    for entry in it:
                        try:
                            self._visit(entry, directory, root, base, prefix_len, excluded, root_dev, stack, batch)
                        except OSError as exc:
                            self._error(os.path.join(directory, entry.name), exc)
                        if len(batch) >= BATCH_ROWS:
                            q.put(batch)
                            batch = []
                            self._tick()
            if batch:
                q.put(batch)
        except Cancelled:
            pass
        except BaseException as exc:  # a bug must surface in the scan thread, not vanish here
            self._walk_failure = exc
        finally:
            q.put(None)

    def _visit(self, entry, directory, root, base, prefix_len, excluded, root_dev, stack, batch) -> None:
        opts = self.options
        name = entry.name
        if entry.is_symlink():
            self._skip("links")
            return
        if entry.is_dir(follow_symlinks=False):
            full = os.path.join(directory, name)
            st = entry.stat(follow_symlinks=False)
            if IS_WIN and win_attrs(st) & ATTR_REPARSE:
                self._skip("links")  # junctions and mount points
            elif name.lower() in excluded:
                self._skip("excluded")
            elif opts.skip_system_dirs and is_system_dir(full, name):
                self._skip("system")
            elif opts.skip_hidden and is_hidden(name, st):
                self._skip("hidden")
            elif not IS_WIN and root_dev is not None and st.st_dev != root_dev:
                self._skip("other_device")
            else:
                stack.append(full)
            return
        if not entry.is_file(follow_symlinks=False):
            return
        if name.endswith(PART_SUFFIX):
            self._skip("partial")
            return
        st = entry.stat(follow_symlinks=False)
        if st.st_size < opts.min_size:
            self._skip("small")
            return
        if IS_WIN and win_attrs(st) & ATTR_CLOUD_ONLY:
            self._skip("cloud")  # online-only placeholder: reading it would download it
            return
        if opts.skip_hidden and is_hidden(name, st):
            self._skip("hidden")
            return
        full = os.path.join(directory, name)
        _, ext = split_name(name)
        batch.append((root.index, full, full[prefix_len:].replace(os.sep, "/"), name, ext, st.st_size,
                      st.st_mtime_ns, creation_ns(st)))

    # ------------------------------------------------------------------ parallel helper
    def _workers(self) -> int:
        return max(1, int(self.options.threads))

    def _parallel(self, items: Iterable, fn: Callable, on_result: Callable) -> None:
        """Run fn over items with a bounded number in flight; on_result runs on the calling thread."""
        workers = self._workers()
        it = iter(items)
        exhausted = False
        pending: dict = {}
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="reclaim-hash") as pool:
            try:
                while True:
                    while not exhausted and len(pending) < workers * 3:
                        try:
                            item = next(it)
                        except StopIteration:
                            exhausted = True
                            break
                        pending[pool.submit(fn, item)] = item
                    if not pending:
                        return
                    done, _ = wait(list(pending), timeout=0.2, return_when=FIRST_COMPLETED)
                    self.control.checkpoint()
                    for fut in done:
                        on_result(pending.pop(fut), fut)
                    self._emit()
            except BaseException:
                for fut in pending:
                    fut.cancel()
                raise

    @staticmethod
    def _flatten(batches: Iterator[list[tuple]]) -> Iterator[tuple]:
        for batch in batches:
            yield from batch

    # ------------------------------------------------------------------ stage 3: fingerprint
    def _fingerprint(self) -> None:
        p = self.p
        before, _ = self.store.candidate_stats()
        p.stage_total = self.store.fingerprint_target_count(FP_MIN_SIZE)
        if not p.stage_total:
            return
        fps: list[tuple[bytes, int]] = []
        problems: list[int] = []

        def work(item):
            self.control.checkpoint()
            return quick_fingerprint(item[1], item[2])

        def flush() -> None:
            if fps:
                self.store.set_qhashes(fps)
                fps.clear()
            if problems:
                self.store.mark_problem(problems)
                problems.clear()

        def on_result(item, fut) -> None:
            p.stage_done += 1
            p.current_path = item[1]
            try:
                fps.append((fut.result(), item[0]))
            except Cancelled:
                raise
            except Exception as exc:
                self._error(item[1], exc)
                problems.append(item[0])
            if len(fps) + len(problems) >= 500:
                flush()

        self._parallel(self._flatten(self.store.fingerprint_targets(FP_MIN_SIZE)), work, on_result)
        flush()
        self.store.prune_by_fingerprint()
        after, after_bytes = self.store.candidate_stats()
        p.files_checked += before - after
        p.files_to_check = after + p.files_checked
        p.bytes_to_hash = after_bytes
        self._emit(force=True)

    # ------------------------------------------------------------------ stage 4: full hash
    def _apply_cache(self) -> None:
        if self.cache is None or not self.options.use_cache:
            return
        for batch in self.store.hash_targets():
            self.control.checkpoint()
            found = self.cache.lookup([(path, size, mtime) for _id, path, size, mtime in batch])
            hits = [(found[path], id_) for id_, path, size, mtime in batch if path in found]
            if hits:
                self.store.set_hashes(hits)
                sizes = {id_: size for id_, _p, size, _m in batch}
                for digest, id_ in hits:
                    self._register_hash(digest, sizes[id_])
                self.p.files_checked += len(hits)
            self._emit()

    def _hash(self) -> None:
        p = self.p
        self._apply_cache()
        count, total_bytes = self.store.pending_hash_stats()
        p.stage_total, p.stage_done = count, 0
        p.bytes_to_hash, p.bytes_hashed = total_bytes, 0
        self._samples.clear()
        self._emit(force=True)
        hashes: list[tuple[str, int]] = []
        problems: list[int] = []
        cache_rows: list[tuple[str, int, int, str]] = []

        def flush() -> None:
            if hashes:
                self.store.set_hashes(hashes)
                hashes.clear()
            if problems:
                self.store.mark_problem(problems)
                problems.clear()
            if cache_rows and self.cache is not None and self.options.use_cache:
                self.cache.put_many(cache_rows)
            cache_rows.clear()

        def work(item):
            return sha256_file(item[1], self.control, self._add_bytes)

        def on_result(item, fut) -> None:
            id_, path, size, mtime = item
            p.stage_done += 1
            p.files_checked += 1
            p.current_path = path
            try:
                digest, nread = fut.result()
            except Cancelled:
                raise
            except Exception as exc:
                self._error(path, exc)
                problems.append(id_)
                return
            if nread != size:
                self._error(path, "file changed while it was being scanned")
                problems.append(id_)
                return
            self._hashed_files += 1
            self._hashed_bytes += size
            hashes.append((digest, id_))
            cache_rows.append((path, size, mtime, digest))
            self._register_hash(digest, size)
            if len(hashes) >= 500:
                flush()

        self._parallel(self._flatten(self.store.hash_targets()), work, on_result)
        flush()

    # ------------------------------------------------------------------ stage 5: finalize
    def _finalize(self) -> ScanSummary:
        self.store.build_groups()
        t = self.store.totals()
        elapsed = time.monotonic() - self._t0
        summary = ScanSummary(
            files=t["files"], bytes=t["bytes"], files_a=t["files_a"], files_b=t["files_b"],
            bytes_a=t["bytes_a"], bytes_b=t["bytes_b"], groups=t["groups"], groups_in_both=t["groups_in_both"],
            redundant_files=t["redundant_files"], recoverable_bytes=t["recoverable_bytes"],
            unique_files=t["files"] - t["redundant_files"], errors=self._errors, skipped=dict(self._skipped),
            elapsed=elapsed, hashed_files=self._hashed_files, hashed_bytes=self._hashed_bytes,
        )
        p = self.p
        p.duplicate_groups = t["groups"]
        p.duplicate_files = t["redundant_files"]
        p.recoverable_bytes = t["recoverable_bytes"]
        self.store.set_meta("summary", asdict(summary))
        self.store.set_meta("finished", time.time())
        return summary
