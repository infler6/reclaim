"""Render the Reclaim application icons and the Windows setup wizard panel.

    python tools/make_icon.py

Uses the same drawing code as the app itself, so the icon always matches the sidebar logo.
"""
from __future__ import annotations

import os
import struct
import sys

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter, QPen  # noqa: E402

from reclaim.ui import icons  # noqa: E402

SIZES = (16, 24, 32, 48, 64, 128, 256)


def draw_setup_panel(path: str) -> None:
    """Render at 4x the wizard's 164 by 314 layout for high-DPI screens."""
    panel = QImage(656, 1256, QImage.Format.Format_RGB32)
    panel.fill(QColor("#1B2C48"))
    with QPainter(panel) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for inset in range(0, 144, 36):
            size = 616 - 2 * inset
            radius = size * 0.32
            painter.setPen(QPen(QColor("#284775"), 4))
            painter.drawRoundedRect(QRectF(-126 + inset, -338 + inset, size, size), radius, radius)
            painter.setPen(QPen(QColor("#544048"), 4))
            painter.drawRoundedRect(QRectF(166 + inset, 978 + inset, size, size), radius, radius)

        icons.draw_logo(painter, QRectF(200, 408, 256, 256), "#257DE0", "#F47230", "#1B2C48", "#F4EDDB")
        font = QFont("Segoe UI")
        font.setPixelSize(100)
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(QRectF(0, 682, 656, 146), Qt.AlignmentFlag.AlignCenter, "Reclaim")
    if not panel.save(path, "PNG"):
        raise RuntimeError(f"Cannot write {path}")


def png_bytes(size: int) -> bytes:
    pixmap = icons.logo_pixmap(size)
    image = pixmap.toImage().scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation)
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    if not image.save(buf, "PNG"):
        raise RuntimeError("Qt could not encode a PNG")
    return bytes(buf.data())


def build_ico(images: list[tuple[int, bytes]]) -> bytes:
    """An .ico file whose pictures are stored as PNG, which Windows Vista and later read natively."""
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for size, data in images:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        blobs += data
        offset += len(data)
    return header + entries + blobs


def main() -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    out = os.path.join(ROOT, "assets")
    os.makedirs(out, exist_ok=True)
    images = [(s, png_bytes(s)) for s in SIZES]
    with open(os.path.join(out, "reclaim.ico"), "wb") as fh:
        fh.write(build_ico(images))
    with open(os.path.join(out, "reclaim.png"), "wb") as fh:
        fh.write(images[-1][1])
    draw_setup_panel(os.path.join(out, "setup-panel.png"))
    print(f"Wrote application icons and setup panel to {out}")
    del app


if __name__ == "__main__":
    main()
