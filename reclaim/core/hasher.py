"""Memory-efficient content hashing.

Full hashing streams the file through one reusable 1 MiB buffer, so memory stays flat no matter how
large the file is. A quick fingerprint (size + first/last 64 KiB) lets the scanner rule out
same-size files that differ early without reading them completely. Only the full SHA-256 decides
whether two files are duplicates.
"""
from __future__ import annotations

import hashlib
import threading
from typing import Callable, Optional

from .control import Control
from .fsutil import fs_path

CHUNK = 1 << 20
FP_EDGE = 64 * 1024
FP_MIN_SIZE = 2 * FP_EDGE  # smaller files are cheaper to hash fully than to fingerprint

_tls = threading.local()


def _buffer() -> memoryview:
    mv = getattr(_tls, "mv", None)
    if mv is None:
        _tls.mv = mv = memoryview(bytearray(CHUNK))
    return mv


def sha256_file(path: str, control: Optional[Control] = None,
                on_bytes: Optional[Callable[[int], None]] = None) -> tuple[str, int]:
    """Return (hex digest, bytes read). Raises OSError for unreadable files."""
    h = hashlib.sha256()
    mv = _buffer()
    total = 0
    with open(fs_path(path), "rb", buffering=0) as fh:
        while True:
            if control is not None:
                control.checkpoint()
            n = fh.readinto(mv)
            if not n:
                break
            h.update(mv[:n])
            total += n
            if on_bytes is not None:
                on_bytes(n)
    return h.hexdigest(), total


def _read_exact(fh, n: int) -> bytes:
    parts, got = [], 0
    while got < n:
        chunk = fh.read(n - got)
        if not chunk:
            break
        parts.append(chunk)
        got += len(chunk)
    return b"".join(parts)


def quick_fingerprint(path: str, size: int) -> bytes:
    """Cheap signature of size + head + tail. Equal fingerprints are *candidates*, never proof."""
    h = hashlib.sha256()
    h.update(size.to_bytes(8, "little"))
    with open(fs_path(path), "rb", buffering=0) as fh:
        h.update(_read_exact(fh, FP_EDGE))
        if size > FP_EDGE:
            fh.seek(max(FP_EDGE, size - FP_EDGE))
            h.update(_read_exact(fh, FP_EDGE))
    return h.digest()
