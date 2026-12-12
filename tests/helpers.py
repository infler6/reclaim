"""Shared test fixtures: build real folder trees and run real scans."""
from __future__ import annotations

import hashlib
import os
import random
from pathlib import Path

from reclaim.core.models import Root, ScanOptions
from reclaim.core.scanner import Scanner
from reclaim.core.store import HashCache, ScanStore

BASE_TIME_NS = 1_700_000_000 * 10**9


def blob(seed: int, size: int) -> bytes:
    rnd = random.Random(seed)
    return rnd.randbytes(size)


def write(path: Path, data, mtime_s: int = 1_700_000_000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    os.utime(path, (mtime_s, mtime_s))
    return path


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def snapshot(root: Path) -> dict:
    out = {}
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            p = os.path.join(dirpath, f)
            st = os.stat(p)
            out[p] = (st.st_size, st.st_mtime_ns)
    return out


def make_sources(tmp: Path) -> dict:
    """Two sources with a known set of duplicates, near-duplicates and look-alikes."""
    A, B = tmp / "A", tmp / "B"
    photo = blob(1, 200_000)
    report = ("quarterly report\n" * 400).encode()
    big1 = bytearray(blob(2, 400_000))
    big2 = bytearray(big1)
    big2[200_000] ^= 0xFF           # differs only in the middle: head and tail fingerprints match
    write(A / "photos" / "img1.jpg", photo)
    write(A / "dup_in_a" / "copy_of_img1.jpg", photo)
    write(B / "backup" / "IMG_0001.jpg", photo)                      # same content, different name
    write(A / "docs" / "report.txt", report)
    write(B / "docs" / "report.txt", report)
    write(A / "notes" / "readme.txt", "alpha version of the notes")  # same name, different content
    write(B / "other" / "readme.txt", "beta version of the notes!")
    write(A / "bigs" / "disk.img", bytes(big1))
    write(B / "bigs" / "disk.img", bytes(big2))
    write(A / "unique_a.bin", blob(3, 5000))
    write(B / "unique_b.bin", blob(4, 7000))
    write(A / "empty.txt", b"")
    write(B / "empty2.txt", b"")
    return {"A": A, "B": B, "photo": photo, "report": report}


def run_scan(tmp: Path, A: Path, B: Path, *, cache: bool = False, progress=None, control=None, **opts):
    store = ScanStore(str(tmp / "scan.db"))
    options = ScanOptions(threads=2, **opts)
    hc = HashCache(str(tmp / "cache.db")) if cache else None
    scanner = Scanner(store, [Root(0, str(A), "A"), Root(1, str(B), "B")], options, control=control,
                      on_progress=progress, cache=hc)
    summary = scanner.run()
    return store, summary, scanner
