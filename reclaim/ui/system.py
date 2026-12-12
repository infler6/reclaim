"""Talking to the operating system: opening folders, revealing files, and loading previews without blocking."""
from __future__ import annotations

import os
import subprocess
import sys

from PySide6.QtCore import QObject, QProcess, QRunnable, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QImageReader

TEXT_EXT = set("txt md csv log json py js ts html htm css xml yml yaml ini cfg conf toml c cpp h hpp java cs go rs rb php sh bat ps1 sql tex".split())
IMAGE_EXT = set("png jpg jpeg gif bmp webp ico tif tiff svg jfif".split())


def open_folder(path: str) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def open_file(path: str) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def reveal(path: str) -> None:
    """Show a file in the system file manager with the file selected where the platform supports it."""
    path = os.path.normpath(path)
    try:
        if sys.platform == "win32":
            QProcess.startDetached("explorer.exe", ["/select,", path])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        else:
            open_folder(os.path.dirname(path) or path)
    except Exception:
        open_folder(os.path.dirname(path) or path)


class PreviewLoader(QObject):
    """Loads one preview at a time off the interface thread. A newer request makes older results obsolete."""

    ready = Signal(int, str, object)  # token, kind ('image' | 'text' | 'none' | 'error'), payload

    def __init__(self) -> None:
        super().__init__()
        self._token = 0
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)

    def request(self, path: str, ext: str, max_w: int, max_h: int) -> int:
        self._token += 1
        token = self._token
        self._pool.start(_PreviewJob(self, token, path, ext.lower(), max_w, max_h))
        return token

    def current(self) -> int:
        return self._token


class _PreviewJob(QRunnable):
    def __init__(self, owner: PreviewLoader, token: int, path: str, ext: str, w: int, h: int) -> None:
        super().__init__()
        self.owner, self.token, self.path, self.ext, self.w, self.h = owner, token, path, ext, w, h

    def run(self) -> None:
        if self.token != self.owner.current():
            return
        try:
            if self.ext in IMAGE_EXT:
                reader = QImageReader(self.path)
                reader.setAutoTransform(True)
                size = reader.size()
                if size.isValid() and (size.width() > self.w or size.height() > self.h):
                    scaled = size.scaled(self.w, self.h, Qt.KeepAspectRatio)
                    reader.setScaledSize(scaled)
                img: QImage = reader.read()
                if img.isNull():
                    self.owner.ready.emit(self.token, "error", reader.errorString() or "This image could not be read.")
                else:
                    self.owner.ready.emit(self.token, "image", img)
            elif self.ext in TEXT_EXT:
                with open(self.path, "rb") as fh:
                    raw = fh.read(4096)
                if b"\x00" in raw:
                    self.owner.ready.emit(self.token, "none", "")
                else:
                    text = raw.decode("utf-8", errors="replace")
                    lines = text.splitlines()[:16]
                    self.owner.ready.emit(self.token, "text", "\n".join(line[:110] for line in lines))
            else:
                self.owner.ready.emit(self.token, "none", "")
        except OSError as exc:
            self.owner.ready.emit(self.token, "error", exc.strerror or "This file could not be read.")
        except Exception as exc:  # a broken file must never break the interface
            self.owner.ready.emit(self.token, "error", str(exc))
