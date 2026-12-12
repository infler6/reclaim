"""Cancel / pause handshake shared by scans and file operations."""
from __future__ import annotations

import threading


class Cancelled(Exception):
    """Raised inside worker code when the user cancels."""


class Control:
    """Thread-safe cancel and pause flags. Workers call checkpoint() between units of work."""

    def __init__(self) -> None:
        self._cancel = threading.Event()
        self._run = threading.Event()
        self._run.set()

    def cancel(self) -> None:
        self._cancel.set()
        self._run.set()  # wake anything waiting on a pause

    def pause(self) -> None:
        self._run.clear()

    def resume(self) -> None:
        self._run.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    @property
    def paused(self) -> bool:
        return not self._run.is_set()

    def checkpoint(self) -> None:
        while not self._run.is_set():
            self._run.wait(0.2)
        if self._cancel.is_set():
            raise Cancelled()
