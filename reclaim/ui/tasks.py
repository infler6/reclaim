"""Background work. Every long job (scan, planning, merge, delete, device polling) runs off the interface thread."""
from __future__ import annotations

import logging
import threading
from dataclasses import replace
from typing import Callable

from PySide6.QtCore import QThread, Signal

from ..core.control import Cancelled
from ..core.devices import DeviceWatcher, enrich_devices
from ..core.executor import friendly_error

log = logging.getLogger("reclaim")


class Task(QThread):
    """Runs `fn(task)` in a thread. The function reports through task.progress.emit(...) and may raise Cancelled."""

    progress = Signal(object)
    done = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, fn: Callable[["Task"], object], name: str = "task") -> None:
        super().__init__()
        self._fn = fn
        self.setObjectName(name)

    def run(self) -> None:
        try:
            result = self._fn(self)
        except Cancelled:
            self.cancelled.emit()
        except BaseException as exc:  # nothing a worker raises may take the app down
            log.exception("task %s failed", self.objectName())
            self.failed.emit(friendly_error(exc))
        else:
            self.done.emit(result)


class DevicePoller(QThread):
    """Watches for drives being connected or removed. Detection can block on a dead network share, so it never runs
    on the interface thread."""

    polled = Signal(object, object, object)   # devices, added, removed

    def __init__(self, interval: float = 3.0) -> None:
        super().__init__()
        self._interval = interval
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.setObjectName("device-poller")

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def refresh_now(self) -> None:
        self._wake.set()

    def run(self) -> None:
        watcher = DeviceWatcher()
        first = True
        while not self._stop.is_set():
            try:
                devices, added, removed, changed = watcher.poll()
            except Exception:
                log.exception("device poll failed")
                devices, added, removed, changed = None, [], [], False
            if devices is not None and (first or changed):
                self.polled.emit([replace(d) for d in devices], [] if first else [replace(d) for d in added],
                                 [replace(d) for d in removed])
                if first or added:
                    try:
                        enrich_devices(devices)  # slower detail (drive type); sent as a second update
                        self.polled.emit([replace(d) for d in devices], [], [])
                    except Exception:
                        pass
                first = False
            self._wake.wait(self._interval)
            self._wake.clear()
