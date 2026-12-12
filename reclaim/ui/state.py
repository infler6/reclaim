"""The single place the screens read from and act through.

Screens never talk to the engine directly: they call AppState, which owns the databases, the current
sources, the latest scan and the user's decisions, and runs every long job in a background Task.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field, replace
from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal

from ..core import analytics as analytics_mod
from ..core import trash as trashlib
from ..core.appdirs import hash_cache_path, history_db_path, scans_dir
from ..core.control import Control
from ..core.decisions import Decisions, create_delete_operation
from ..core.devices import Device, device_for_path
from ..core.executor import OperationRunner, revalidate
from ..core.fsutil import is_same_or_within
from ..core.history import HistoryStore
from ..core.models import Progress, Root, ScanOptions, ScanSummary
from ..core.planner import MergeOptions, MergePlan, plan_merge
from ..core.scanner import Scanner
from ..core.settings import Settings
from ..core.sources import Problem, Source, make_source, validate_destination, validate_sources
from ..core.store import HashCache, ScanStore
from .tasks import DevicePoller, Task

log = logging.getLogger("reclaim")


@dataclass
class DeletePreview:
    op_id: int
    items: int = 0
    bytes_to_free: int = 0
    counts: dict = field(default_factory=dict)       # revalidate(): ok / missing / changed / no_keeper
    per_source: dict = field(default_factory=lambda: {0: 0, 1: 0})
    recycle_ok: dict = field(default_factory=lambda: {0: True, 1: True})


@dataclass
class MergePreview:
    plan: MergePlan
    counts: dict = field(default_factory=dict)
    sample: list = field(default_factory=list)


class AppState(QObject):
    devicesChanged = Signal()
    deviceEvent = Signal(str, str)          # "added" | "removed", device name
    sourcesChanged = Signal()
    scanStateChanged = Signal(str)          # idle | running | paused | done | cancelled | failed
    scanProgress = Signal(object)
    scanFinished = Signal(object)           # ScanSummary
    resultsChanged = Signal()
    decisionsChanged = Signal()
    historyChanged = Signal()
    settingsChanged = Signal(str)
    notify = Signal(str, str)               # level, text

    def __init__(self, settings: Optional[Settings] = None) -> None:
        super().__init__()
        self.settings = settings or Settings()
        self.settings.on_change(lambda key, _v: self.settingsChanged.emit(key))
        self.history = HistoryStore(str(history_db_path()))
        self.cache = HashCache(str(hash_cache_path()))
        self.store = ScanStore(str(scans_dir() / "current.db"))
        self.decisions = Decisions(self.store)
        self.devices: list[Device] = []
        self.source_a: Optional[Source] = None
        self.source_b: Optional[Source] = None
        self.summary: Optional[ScanSummary] = None
        self.scan_state = "idle"
        self.scan_progress = Progress()
        self.scan_error = ""
        self.scan_roots: dict[int, str] = {}
        self._scan_control: Optional[Control] = None
        self._tasks: set[Task] = set()
        self._closing = False
        self._poller: Optional[DevicePoller] = None
        self._restored = False
        recovered = self.history.recover_interrupted()
        if recovered:
            log.info("%s operation(s) were interrupted by the last shutdown", recovered)
        # a damaged database is set aside and replaced; say so once the window can show it
        self.startup_notes: list[tuple[str, str]] = []
        for what, db in (("The history of past operations", self.history), ("The saved file fingerprints", self.cache),
                         ("The last scan", self.store)):
            if db.recovered_from:
                self.startup_notes.append(
                    ("warn", f"{what} could not be read, so a fresh one was started. The damaged file was kept as {db.recovered_from}."))

    def flush_startup_notes(self) -> None:
        notes, self.startup_notes = self.startup_notes, []
        for level, text in notes:
            self.notify.emit(level, text)

    # ------------------------------------------------------------------ lifecycle
    def start_device_watch(self) -> None:
        self._poller = DevicePoller()
        self._poller.polled.connect(self._on_polled)
        self._poller.start()

    def set_devices_for_test(self, devices: list[Device]) -> None:
        self._on_polled(devices, [], [])

    def shutdown(self) -> None:
        self._closing = True
        if self._scan_control:
            self._scan_control.cancel()
        if self._poller:
            self._poller.stop()
            self._poller.wait(3000)
        for t in list(self._tasks):
            t.wait(4000)

    def background(self, fn, name: str = "task") -> Task:
        """Run fn(task) off the interface thread. Connect to the returned task's done / failed signals."""
        return self._run(Task(fn, name))

    def _run(self, task: Task) -> Task:
        """Start a worker on the next turn of the event loop, not right now.

        Callers connect to task.done / failed straight after getting the task back, and some of them build a whole
        dialog first. A worker started immediately could finish and emit before any of that is connected, and the
        signal would be lost, leaving a screen waiting forever. Every connect made in the same call stack is in
        place by the time the event loop runs again."""
        self._tasks.add(task)
        task.finished.connect(lambda t=task: self._tasks.discard(t))
        QTimer.singleShot(0, lambda: self._start_task(task))
        return task

    def _start_task(self, task: Task) -> None:
        if self._closing:
            self._tasks.discard(task)
            return
        task.start()

    # ------------------------------------------------------------------ devices
    def _on_polled(self, devices: list, added: list, removed: list) -> None:
        self.devices = devices
        if not self._restored:
            self._restored = True
            self._restore_sources()
        else:
            self._refresh_sources()
        for d in added:
            self.deviceEvent.emit("added", d.name or d.mount)
        for d in removed:
            self.deviceEvent.emit("removed", d.name or d.mount)
        self.devicesChanged.emit()

    def refresh_devices(self) -> None:
        if self._poller:
            self._poller.refresh_now()

    def device_of(self, path: str) -> Optional[Device]:
        return device_for_path(path, self.devices)

    # ------------------------------------------------------------------ sources
    def _restore_sources(self) -> None:
        for which in ("a", "b"):
            path = self.settings.get(f"last_source_{which}") or ""
            if path and os.path.isdir(path):
                setattr(self, f"source_{which}", make_source(path, self.devices))
        self.sourcesChanged.emit()

    def _refresh_sources(self) -> None:
        for which in ("a", "b"):
            src = getattr(self, f"source_{which}")
            if src is not None:
                setattr(self, f"source_{which}", make_source(src.path, self.devices))
        self.sourcesChanged.emit()

    def set_source(self, which: str, path: str) -> None:
        setattr(self, f"source_{which.lower()}", make_source(path, self.devices))
        self.settings.set(f"last_source_{which.lower()}", os.path.abspath(path))
        self.sourcesChanged.emit()

    def clear_source(self, which: str) -> None:
        setattr(self, f"source_{which.lower()}", None)
        self.settings.set(f"last_source_{which.lower()}", "")
        self.sourcesChanged.emit()

    def swap_sources(self) -> None:
        self.source_a, self.source_b = self.source_b, self.source_a
        self.settings.set("last_source_a", self.source_a.path if self.source_a else "", save=False)
        self.settings.set("last_source_b", self.source_b.path if self.source_b else "")
        self.sourcesChanged.emit()

    def source_problems(self) -> list[Problem]:
        return validate_sources(self.source_a, self.source_b)

    def can_scan(self) -> bool:
        return not any(p.blocking for p in self.source_problems()) and self.scan_state not in ("running", "paused")

    def destination_problems(self, dest: str, bytes_needed: int = 0) -> list[Problem]:
        sources = [s for s in (self.source_a, self.source_b) if s is not None]
        # the guard needs both sources, in order; fall back to the scan roots when the selection was changed afterwards
        if len(sources) < 2 and self.scan_roots:
            sources = [make_source(self.scan_roots[i], self.devices) for i in (0, 1) if i in self.scan_roots]
        return validate_destination(dest, sources, self.devices, bytes_needed)

    # ------------------------------------------------------------------ scanning
    @property
    def scanning(self) -> bool:
        return self.scan_state in ("running", "paused")

    def _set_scan_state(self, state: str) -> None:
        self.scan_state = state
        self.scanStateChanged.emit(state)

    def start_scan(self) -> bool:
        if not self.can_scan():
            return False
        a, b = self.source_a, self.source_b
        assert a is not None and b is not None
        s = self.settings
        roots = [Root(0, a.path, a.label), Root(1, b.path, b.label)]
        options = ScanOptions(
            min_size=int(s.get("min_size_bytes") or 0), skip_hidden=bool(s.get("skip_hidden")),
            skip_system_dirs=bool(s.get("skip_system_dirs")), exclude_names=tuple(s.get("exclude_names") or ()),
            use_cache=bool(s.get("use_hash_cache")), threads=s.hash_threads())
        control = Control()
        self._scan_control = control
        self.scan_roots = {0: a.path, 1: b.path}
        self.summary = None
        self.scan_error = ""
        self.scan_progress = Progress(stage="discover")
        self.decisions.clear()
        use_cache = self.cache if options.use_cache else None

        def work(task: Task) -> ScanSummary:
            scanner = Scanner(self.store, roots, options, control, task.progress.emit, use_cache)
            return scanner.run()

        task = Task(work, "scan")
        task.progress.connect(self._on_scan_progress)
        task.done.connect(self._on_scan_done)
        task.failed.connect(self._on_scan_failed)
        task.cancelled.connect(self._on_scan_cancelled)
        self._set_scan_state("running")
        self.resultsChanged.emit()
        self._run(task)
        return True

    def pause_scan(self) -> None:
        if self._scan_control and self.scan_state == "running":
            self._scan_control.pause()
            self._set_scan_state("paused")

    def resume_scan(self) -> None:
        if self._scan_control and self.scan_state == "paused":
            self._scan_control.resume()
            self._set_scan_state("running")

    def cancel_scan(self) -> None:
        if self._scan_control and self.scanning:
            self._scan_control.cancel()

    def _on_scan_progress(self, p: Progress) -> None:
        self.scan_progress = p
        self.scanProgress.emit(p)

    def _on_scan_done(self, summary: ScanSummary) -> None:
        self.summary = summary
        self.decisions = Decisions(self.store)
        self._set_scan_state("done")
        self.scanFinished.emit(summary)
        self.resultsChanged.emit()
        self.decisionsChanged.emit()

    def _on_scan_failed(self, message: str) -> None:
        self.scan_error = message
        self.summary = None
        self._set_scan_state("failed")
        self.resultsChanged.emit()

    def _on_scan_cancelled(self) -> None:
        self.summary = None
        self._set_scan_state("cancelled")
        self.resultsChanged.emit()

    # ------------------------------------------------------------------ results
    @property
    def has_results(self) -> bool:
        return self.summary is not None

    def analytics(self) -> analytics_mod.Analytics:
        roots = self.scan_roots if self.has_results else None
        return analytics_mod.compute(self.store if self.has_results else None, self.history, self.devices, roots)

    def decisions_changed(self) -> None:
        self.decisionsChanged.emit()

    # ------------------------------------------------------------------ delete duplicates
    def prepare_delete(self) -> Task:
        """Turn the current decisions into a stored, previewable delete operation and check it against the disk."""
        roots = dict(self.scan_roots)

        def work(task: Task) -> DeletePreview:
            task.progress.emit(("Planning", 0, 0))
            op_id = create_delete_operation(
                self.history, self.decisions, "Delete duplicates", {"verify_mode": self.settings.get("verify_mode")},
                lambda done, total: task.progress.emit(("Planning", done, total)))
            counts = revalidate(self.history, op_id)
            per_source = {0: 0, 1: 0}
            for batch in self.history.iter_items(op_id):
                for it in batch:
                    for idx, root in roots.items():
                        if is_same_or_within(it["src"], root):
                            per_source[idx] += 1
                            break
            op = self.history.get_operation(op_id) or {}
            summary = self.decisions.summary()
            recycle = {}
            for idx, root in roots.items():
                row = self.store.conn.execute("SELECT path FROM files WHERE src=? LIMIT 1", (idx,)).fetchone()
                sample = row[0] if row else root
                recycle[idx] = trashlib.trash_available(sample)
            return DeletePreview(op_id, int(op.get("total_items", 0)), summary.bytes_to_free, counts, per_source, recycle)

        return self._run(Task(work, "prepare-delete"))

    def discard_operation(self, op_id: int) -> None:
        """Forget a plan the user did not confirm. A plan that already started stays in History."""
        op = self.history.get_operation(op_id)
        if op and op["state"] == "planned" and not op["started_at"]:
            self.history.delete_operation(op_id)
            self.historyChanged.emit()

    def run_operation(self, op_id: int, control: Control) -> Task:
        settings = self.settings

        def work(task: Task) -> str:
            runner = OperationRunner(
                self.history, op_id, verify_mode=settings.get("verify_mode") or "full",
                allow_permanent=bool(settings.get("allow_permanent_delete")), control=control,
                on_progress=lambda p: task.progress.emit(replace(p)))
            return runner.run()

        task = Task(work, f"operation-{op_id}")
        task.finished.connect(lambda: self.historyChanged.emit())
        return self._run(task)

    def apply_operation_effects(self, op_id: int) -> Task:
        """After files were deleted or moved off a source, drop them from the results so the screen stays truthful."""

        def work(task: Task) -> int:
            gone: list[str] = []
            for batch in self.history.iter_items(op_id):
                gone.extend(it["src"] for it in batch if it["status"] == "done" and it["action"] in ("delete", "move"))
            if not gone or not self.has_results:
                return 0
            removed = self.store.remove_paths(gone)
            t = self.store.totals()
            self.summary = replace(
                self.summary, files=t["files"], bytes=t["bytes"], files_a=t["files_a"], files_b=t["files_b"],
                bytes_a=t["bytes_a"], bytes_b=t["bytes_b"], groups=t["groups"], groups_in_both=t["groups_in_both"],
                redundant_files=t["redundant_files"], recoverable_bytes=t["recoverable_bytes"],
                unique_files=t["files"] - t["redundant_files"])
            self.decisions = Decisions(self.store)
            return removed

        task = self.background(work, "apply-effects")
        task.done.connect(lambda _n: (self.resultsChanged.emit(), self.decisionsChanged.emit(), self.historyChanged.emit()))
        return task

    # ------------------------------------------------------------------ smart merge
    def plan_merge_task(self, options: MergeOptions, control: Control) -> Task:
        roots = dict(self.scan_roots)

        def work(task: Task) -> MergePreview:
            plan = plan_merge(self.store, self.history, options, roots, self.decisions, control,
                              lambda label, done, total: task.progress.emit((label, done, total)))
            task.progress.emit(("Checking the plan against the disk", 0, 0))
            counts = revalidate(self.history, plan.op_id, control)
            sample = self.history.items(plan.op_id, limit=300)
            return MergePreview(plan, counts, sample)

        return self._run(Task(work, "plan-merge"))
