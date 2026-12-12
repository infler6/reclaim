"""Draw the Reclaim logo into assets/reclaim.ico (for the Windows build) and assets/reclaim.png.

    python tools/make_icon.py

Uses the same drawing code as the app itself, so the icon always matches the sidebar logo.
"""
from __future__ import annotations

import os
import struct
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QBuffer, QIODevice  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402

from reclaim.ui import icons  # noqa: E402

SIZES = (16, 24, 32, 48, 64, 128, 256)


def png_bytes(size: int) -> bytes:
    pixmap = icons.logo_pixmap(size)
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    if not pixmap.toImage().save(buf, "PNG"):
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
    print(f"Wrote {os.path.join(out, 'reclaim.ico')} ({', '.join(str(s) for s in SIZES)} px) and reclaim.png")
    del app


if __name__ == "__main__":
    main()
