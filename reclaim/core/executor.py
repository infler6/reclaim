"""Runs persisted operations (Smart Merge, Delete duplicates) with verification at every step.

Safety rules enforced here, independent of the interface:

* nothing is overwritten: a copy is written under a temporary name and renamed into place only after it
  has been read back and matches; an existing destination path is never replaced
* a source is removed only after its destination copy has been verified
* a duplicate is deleted only while a copy that stays is present and still matches the scanned content
* deletion goes to the Recycle Bin / Trash; permanent deletion happens only when explicitly allowed
* every item is checked against the disk immediately before it is touched
* an unplugged device or a full destination stops the run cleanly; it can be resumed later
"""
from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import shutil
import time
import uuid
from collections import deque
from dataclasses import dataclass, replace
from typing import Callable, Optional

from . import trash as trashlib
from .control import Cancelled, Control
from .fsutil import PART_SUFFIX, fs_path, human_size, norm_key, root_available
from .hasher import CHUNK, sha256_file
from .history import HistoryStore
from .sources import probe_writable

log = logging.getLogger("reclaim")


class DeviceLost(Exception):
    def __init__(self, where: str):
        super().__init__(f"{where} is no longer available. Reconnect it and resume.")
        self.where = where


class OperationAborted(Exception):
    """A condition that makes continuing pointless (destination full, read-only destination)."""


class PreflightError(Exception):
    pass


class VerificationError(Exception):
    pass


@dataclass
class OpProgress:
    op_id: int = 0
    kind: str = ""
    state: str = "planned"
    phase: str = ""
    items_total: int = 0
    items_done: int = 0
    items_failed: int = 0
    items_skipped: int = 0
    bytes_total: int = 0
    bytes_done: int = 0
    freed_bytes: int = 0
    current: str = ""
    rate_bps: float = 0.0
    eta_seconds: Optional[float] = None
    elapsed: float = 0.0
    message: str = ""
    paused: bool = False

    @property
    def items_processed(self) -> int:
        return self.items_done + self.items_failed + self.items_skipped

    @property
    def fraction(self) -> float:
        if self.bytes_total > 0:
            return min(1.0, self.bytes_done / self.bytes_total)
        return min(1.0, self.items_processed / self.items_total) if self.items_total else 0.0


def friendly_error(exc: BaseException) -> str:
    if isinstance(exc, PermissionError):
        return "Permission denied: the file is in use, protected, or on a read-only device."
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) == 112:
            return "There is not enough space on the destination."
        if exc.errno == errno.EROFS:
            return "The device is read-only."
        return exc.strerror or str(exc)
    return str(exc) or exc.__class__.__name__


def _is_disk_full(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and (exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) == 112)


def revalidate(history: HistoryStore, op_id: int, control: Optional[Control] = None) -> dict:
    """Stat-only check of every pending item against the disk, before the user confirms anything."""
    control = control or Control()
    counts = {"ok": 0, "missing": 0, "changed": 0, "no_keeper": 0}
    keeper_seen: dict[str, bool] = {}
    for batch in history.pending_batches(op_id, 1000):
        for item in batch:
            control.checkpoint()
            try:
                st = os.stat(fs_path(item["src"]))
            except OSError:
                counts["missing"] += 1
                continue
            if st.st_size != item["size"] or st.st_mtime_ns != item["mtime_ns"]:
                counts["changed"] += 1
                continue
            if item["action"] == "delete":
                grp = item["grp"]
                if grp not in keeper_seen:
                    keeper_seen[grp] = any(os.path.exists(fs_path(k)) for k in json.loads(item["keeper"] or "[]"))
                if not keeper_seen[grp]:
                    counts["no_keeper"] += 1
                    continue
            counts["ok"] += 1
    return counts


class OperationRunner:
    def __init__(self, history: HistoryStore, op_id: int, *, verify_mode: str = "full", allow_permanent: bool = False,
                 control: Optional[Control] = None, on_progress: Optional[Callable[[OpProgress], None]] = None,
                 trash_fn: Callable[[str], str] = trashlib.move_to_trash,
                 trash_ok: Callable[[str], bool] = trashlib.trash_available) -> None:
        self.h = history
        self.op_id = op_id
        self.verify_mode = verify_mode
        self.allow_permanent = allow_permanent
        self.control = control or Control()
        self.on_progress = on_progress
        self.trash_fn = trash_fn
        self.trash_ok = trash_ok
        self.p = OpProgress(op_id=op_id)
        self._t0 = 0.0
        self._last_emit = 0.0
        self._last_probe = 0.0
        self._samples: deque = deque(maxlen=200)
        self._dirs_ready: set[str] = set()
        self._moved_dirs: set[str] = set()
        self._keeper_cache: tuple[str, bool] = ("", False)
        self._anchors: list[str] = []
        self._params: dict = {}

    # ------------------------------------------------------------------ driver
    def run(self) -> str:
        op = self.h.get_operation(self.op_id)
        if op is None:
            raise ValueError(f"operation {self.op_id} does not exist")
        self._params = op["params"]
        self.p = OpProgress(op_id=self.op_id, kind=op["kind"], state="running", items_total=op["total_items"],
                            bytes_total=op["total_bytes"])
        self._t0 = time.monotonic()
        self.h.set_state(self.op_id, "running", "", started=True)
        log.info("operation %s (%s) started: %s items", self.op_id, op["kind"], op["total_items"])
        state, message = "completed", ""
        try:
            self._anchors = self._collect_anchors(op)
            if op["kind"] == "merge":
                self._preflight_merge()
            self._loop(op["kind"])
        except Cancelled:
            state, message = "cancelled", "Stopped by you. Items already finished are kept; you can resume the rest."
        except DeviceLost as exc:
            state, message = "interrupted", str(exc)
        except OperationAborted as exc:
            state, message = "interrupted", str(exc)
        except PreflightError as exc:
            state, message = "failed", str(exc)
        except Exception as exc:  # last line of defence: record it, never crash the app
            log.exception("operation %s crashed", self.op_id)
            state, message = "failed", f"Unexpected error: {exc}"
        finally:
            self._finish_up(state)
        final = self.h.refresh_counts(self.op_id)
        if state == "completed" and final.get("failed_items"):
            state = "completed_with_errors"
            message = f"{final['failed_items']} item(s) could not be processed. See the details in History."
        if state == "completed" and not message:
            message = "Finished."
        self.h.set_state(self.op_id, state, message, finished=True)
        self.p.state, self.p.message = state, message
        self.p.items_done, self.p.items_failed = final.get("done_items", 0), final.get("failed_items", 0)
        self.p.items_skipped, self.p.freed_bytes = final.get("skipped_items", 0), final.get("freed_bytes", 0)
        self._emit(force=True)
        log.info("operation %s finished: %s (%s)", self.op_id, state, message)
        return state

    def _collect_anchors(self, op: dict) -> list[str]:
        params = op["params"]
        anchors = [p for p in (params.get("roots") or {}).values() if p]
        if op["kind"] == "merge" and params.get("dest"):
            anchors.append(os.path.abspath(params["dest"]))
        return anchors

    def _check_devices(self) -> None:
        for anchor in self._anchors:
            probe = anchor
            while probe and not os.path.exists(fs_path(probe)):  # a destination that is not created yet is fine
                parent = os.path.dirname(probe)
                if parent == probe:
                    break
                probe = parent
            if not root_available(probe):
                raise DeviceLost(anchor)

    def _loop(self, kind: str) -> None:
        updates: list[tuple[str, str, str, int]] = []
        last_flush = time.monotonic()
        handler = self._transfer if kind == "merge" else self._delete

        def flush() -> None:
            nonlocal last_flush
            if updates:
                self.h.update_items(updates)
                updates.clear()
            last_flush = time.monotonic()

        try:
            for batch in self.h.pending_batches(self.op_id, 200):
                for item in batch:
                    self.control.checkpoint()
                    now = time.monotonic()
                    if now - self._last_probe > 2.0:
                        self._last_probe = now
                        self._check_devices()
                    self.p.current = item["src"]
                    try:
                        status, detail, method = handler(item)
                    except (Cancelled, DeviceLost, OperationAborted):
                        raise
                    except Exception as exc:
                        if _is_disk_full(exc):
                            raise OperationAborted("The destination is full. Free some space and resume.") from exc
                        self._check_devices()  # an unplugged drive must pause the run, not fail every item
                        status, detail, method = "failed", friendly_error(exc), ""
                        log.warning("item failed: %s -> %s", item["src"], detail)
                    updates.append((status, detail, method, item["id"]))
                    {"done": self._count_done, "failed": self._count_failed, "skipped": self._count_skipped}[status](item)
                    self._emit()
                    if len(updates) >= 100 or time.monotonic() - last_flush > 1.0:
                        flush()
        finally:
            flush()

    def _count_done(self, item: dict) -> None:
        self.p.items_done += 1
        if item["action"] == "delete":
            self.p.freed_bytes += item["size"]

    def _count_failed(self, _item: dict) -> None:
        self.p.items_failed += 1

    def _count_skipped(self, _item: dict) -> None:
        self.p.items_skipped += 1

    def _finish_up(self, state: str) -> None:
        if self._params.get("cleanup_empty_dirs") and self._moved_dirs and state in ("completed", "cancelled"):
            roots = [norm_key(r) for r in (self._params.get("roots") or {}).values()]
            for d in sorted(self._moved_dirs, key=len, reverse=True):
                cur = d
                while norm_key(cur) not in roots and any(norm_key(cur).startswith(r + os.sep) for r in roots):
                    try:
                        os.rmdir(fs_path(cur))
                    except OSError:
                        break
                    cur = os.path.dirname(cur)

    # ------------------------------------------------------------------ progress
    def _count_bytes(self, n: int) -> None:
        self.p.bytes_done += n

    def _emit(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_emit < 0.1:
            return
        self._last_emit = now
        p = self.p
        p.elapsed = now - self._t0
        p.paused = self.control.paused
        if not p.paused:
            self._samples.append((now, p.bytes_done, p.items_processed))
            while len(self._samples) > 2 and now - self._samples[0][0] > 6.0:
                self._samples.popleft()
            t0, b0, i0 = self._samples[0]
            dt = now - t0
            if dt >= 1.0:
                p.rate_bps = (p.bytes_done - b0) / dt
                estimates = []
                if p.rate_bps > 0 and p.bytes_total > p.bytes_done:
                    estimates.append((p.bytes_total - p.bytes_done) / p.rate_bps)
                ips = (p.items_processed - i0) / dt
                if ips > 0 and p.items_total > p.items_processed:
                    estimates.append((p.items_total - p.items_processed) / ips)
                p.eta_seconds = max(estimates) if estimates else None
        if self.on_progress is not None:
            self.on_progress(replace(p))

    # ------------------------------------------------------------------ merge
    def _preflight_merge(self) -> None:
        params = self._params
        dest = os.path.abspath(params["dest"])
        anchor = dest
        while not os.path.exists(fs_path(anchor)):
            parent = os.path.dirname(anchor)
            if parent == anchor:
                break
            anchor = parent
        if not os.path.isdir(fs_path(anchor)):
            raise PreflightError("The destination location is not available.")
        err = probe_writable(anchor)
        if err:
            raise PreflightError(f"The destination is read-only or not writable ({err}). Nothing was changed.")
        roots = [r for r in (params.get("roots") or {}).values() if r]
        same_device = False
        if params.get("mode") == "move" and roots:
            try:
                dev = os.stat(fs_path(anchor)).st_dev
                same_device = all(os.stat(fs_path(r)).st_dev == dev for r in roots)
            except OSError:
                same_device = False
        if not same_device:
            row = self.h.conn.execute(
                "SELECT COALESCE(SUM(size),0) FROM op_items WHERE op_id=? AND status='pending'", (self.op_id,)).fetchone()
            needed = int(row[0])
            usage = shutil.disk_usage(anchor)
            reserve = max(64 * 1024 * 1024, int(usage.total * 0.005))
            if needed + reserve > usage.free:
                raise PreflightError(
                    f"Not enough space on the destination: {human_size(needed)} needed, {human_size(usage.free)} free. "
                    "Nothing was copied.")

    def _prepare_dir(self, directory: str) -> None:
        if directory in self._dirs_ready:
            return
        os.makedirs(fs_path(directory), exist_ok=True)
        try:  # leftovers from an interrupted run: only our own hidden partial files
            for name in os.listdir(fs_path(directory)):
                if name.startswith(".") and name.endswith(PART_SUFFIX):
                    try:
                        os.remove(os.path.join(fs_path(directory), name))
                    except OSError:
                        pass
        except OSError:
            pass
        self._dirs_ready.add(directory)

    def _transfer(self, item: dict) -> tuple[str, str, str]:
        src, dst, size, mtime = item["src"], item["dst"], item["size"], item["mtime_ns"]
        expected = item["sha256"]
        move = item["action"] == "move"
        try:
            st = os.stat(fs_path(src))
        except FileNotFoundError:
            return "failed", "The source file no longer exists.", ""
        if st.st_size != size or st.st_mtime_ns != mtime:
            return "failed", "The file changed after the scan. Scan again to pick up the new version.", ""
        dst_dir = os.path.dirname(dst)
        self._prepare_dir(dst_dir)

        if os.path.lexists(fs_path(dst)):
            # normal after an interruption: identical content already there counts as transferred
            if os.path.getsize(fs_path(dst)) == size and sha256_file(dst, self.control, self._count_bytes)[0] == (
                    expected or sha256_file(src, self.control, self._count_bytes)[0]):
                if move:
                    self._remove_original(src)
                    self._moved_dirs.add(os.path.dirname(src))
                return "done", "Already at the destination (resumed).", "existing"
            return "failed", "A different file already exists at the destination. Nothing was overwritten.", ""

        if move and os.stat(fs_path(src)).st_dev == os.stat(fs_path(dst_dir)).st_dev:
            self.p.phase = "moving"  # same volume: an atomic rename, no data is rewritten
            try:
                os.rename(fs_path(src), fs_path(dst))
            except OSError as exc:
                if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
                    raise  # anything but "different drive" is a real error
            else:
                if os.path.getsize(fs_path(dst)) != size:
                    raise VerificationError("The moved file has a different size than the original.")
                self.p.bytes_done += size * 2
                self._moved_dirs.add(os.path.dirname(src))
                return "done", "", "rename"
        self._copy_verified(src, dst, size, st, expected)
        if move:
            method = self._remove_original(src)
            self._moved_dirs.add(os.path.dirname(src))
            return "done", f"Copied, verified, then the original was removed ({method}).", "copy+remove"
        return "done", "", "copy"

    def _copy_verified(self, src: str, dst: str, size: int, st: os.stat_result, expected: str) -> str:
        tmp = os.path.join(os.path.dirname(dst), f".{os.path.basename(dst)[:80]}.{uuid.uuid4().hex[:8]}{PART_SUFFIX}")
        digest = hashlib.sha256()
        written = 0
        buf = memoryview(bytearray(CHUNK))
        try:
            self.p.phase = "copying"
            with open(fs_path(src), "rb", buffering=0) as fin, open(fs_path(tmp), "xb") as fout:
                while True:
                    self.control.checkpoint()
                    n = fin.readinto(buf)
                    if not n:
                        break
                    digest.update(buf[:n])
                    fout.write(buf[:n])
                    written += n
                    self._count_bytes(n)
                    self._emit()
                fout.flush()
                os.fsync(fout.fileno())
            if written != size:
                raise VerificationError("The source changed while it was being copied.")
            if expected and digest.hexdigest() != expected:
                raise VerificationError("The content no longer matches what was scanned.")
            self.p.phase = "verifying"
            back, nread = sha256_file(tmp, self.control, self._count_bytes)
            if back != digest.hexdigest() or nread != size:
                raise VerificationError("Verification failed: the copy does not match the original.")
            try:
                os.utime(fs_path(tmp), ns=(st.st_atime_ns, st.st_mtime_ns))
            except OSError:
                pass
            if os.path.lexists(fs_path(dst)):
                raise FileExistsError(errno.EEXIST, "The destination appeared while copying; not overwriting it.")
            os.rename(fs_path(tmp), fs_path(dst))  # publish only a verified file
            return digest.hexdigest()
        except BaseException:
            try:
                os.remove(fs_path(tmp))
            except OSError:
                pass
            raise

    def _remove_original(self, src: str) -> str:
        if self._params.get("originals_to_trash") and self.trash_ok(src):
            try:
                self.trash_fn(src)
                return "recycled"
            except trashlib.TrashError:
                pass
        os.remove(fs_path(src))
        return "deleted"

    # ------------------------------------------------------------------ delete
    def _keeper_ok(self, grp: str, keepers: list[str], expected: str, size: int) -> bool:
        if self._keeper_cache[0] == grp:
            return self._keeper_cache[1]
        ok = False
        for path in keepers:
            try:
                st = os.stat(fs_path(path))
                if st.st_size != size:
                    continue
                if self.verify_mode == "full":
                    digest, n = sha256_file(path, self.control, self._count_bytes)
                    if digest != expected or n != size:
                        continue
                ok = True
                break
            except Cancelled:
                raise
            except OSError:
                continue
        self._keeper_cache = (grp, ok)
        return ok

    def _delete(self, item: dict) -> tuple[str, str, str]:
        path, size, mtime, expected, grp = item["src"], item["size"], item["mtime_ns"], item["sha256"], item["grp"]
        keepers = json.loads(item["keeper"] or "[]")
        if not keepers:
            return "skipped", "No surviving copy is recorded for this file, so nothing was deleted.", ""
        me = norm_key(path)
        if any(norm_key(k) == me for k in keepers):
            return "skipped", "This path is also marked to keep, so it was left alone.", ""
        try:
            st = os.stat(fs_path(path))
        except FileNotFoundError:
            return "skipped", "The file was already gone.", ""
        self.p.phase = "verifying"
        if not self._keeper_ok(grp, keepers, expected, size):
            return "skipped", "The copy that should stay is missing or has changed, so nothing was deleted.", ""
        if st.st_size != size:
            return "skipped", "The file changed after the scan, so it was left untouched.", ""
        if self.verify_mode == "full":
            digest, n = sha256_file(path, self.control, self._count_bytes)
            if digest != expected or n != size:
                return "skipped", "The content changed after the scan, so the file was left untouched.", ""
        elif st.st_mtime_ns != mtime:
            return "skipped", "The file changed after the scan, so it was left untouched.", ""
        for k in keepers:
            try:
                if os.path.samefile(fs_path(path), fs_path(k)):
                    return "skipped", "Same file as the kept copy (a hard link): nothing to free.", ""
            except OSError:
                continue
        self.p.phase = "deleting"
        return self._remove(path)

    def _remove(self, path: str) -> tuple[str, str, str]:
        unavailable = not self.trash_ok(path)
        if not unavailable:
            try:
                self.trash_fn(path)
                return "done", "", "trash"
            except trashlib.TrashUnavailable:
                unavailable = True
            except trashlib.TrashError as exc:
                return "failed", f"Could not move it to the Recycle Bin: {exc}", ""
        if not self.allow_permanent:
            return ("failed", "This location has no Recycle Bin, and permanent deletion is not enabled. "
                              "The file was left untouched.", "")
        os.remove(fs_path(path))
        return "done", "Permanently deleted (no Recycle Bin on this device).", "permanent"
