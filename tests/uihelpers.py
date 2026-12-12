"""Helpers for driving the real interface headlessly (offscreen Qt)."""
from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("RECLAIM_NO_MOTION", "1")

from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from reclaim.core.devices import Device  # noqa: E402


def get_app() -> QApplication:
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    return app


def pump(ms: int = 50) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_until(cond, timeout: float = 30.0, step: int = 20) -> bool:
    """Run the Qt event loop until cond() is true. Returns False on timeout."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        pump(step)
    return bool(cond())


def fake_devices(*mounts: str) -> list[Device]:
    out = [Device(id="sys", name="System", mount="/__nowhere_system__", kind="ssd", fs="ext4",
                  total=500 * 10**9, free=100 * 10**9, system=True)]
    for i, m in enumerate(mounts):
        out.append(Device(id=f"d{i}", name=f"Drive {i}", mount=m, kind="usb", fs="exFAT",
                          total=64 * 10**9, free=20 * 10**9, removable=True))
    return out


def release(widget) -> None:
    """Really destroy a window. Windows that merely stay hidden are re-styled on every theme change by every later test."""
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    pump(5)
