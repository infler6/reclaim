"""Create two small folders full of realistic duplicates, so Reclaim can be tried without touching real files.

    python tools/make_demo_data.py            # writes ./reclaim-demo/Source A and ./reclaim-demo/Source B
    python tools/make_demo_data.py D:\\demo    # or choose where

Then start Reclaim, pick the two folders as Source A and Source B, and scan.
"""
from __future__ import annotations

import os
import random
import struct
import sys
import zlib
from pathlib import Path

BASE_TIME = 1_700_000_000


def png(seed: int, w: int = 480, h: int = 320) -> bytes:
    """A soft two-colour gradient as a valid PNG (no imaging library needed)."""
    rnd = random.Random(seed)
    c1 = [rnd.randrange(40, 220) for _ in range(3)]
    c2 = [rnd.randrange(40, 220) for _ in range(3)]
    rows = bytearray()
    for y in range(h):
        rows.append(0)
        for x in range(w):
            t = (x / w + y / h) / 2
            noise = rnd.randrange(-6, 7)
            rows += bytes(max(0, min(255, int(c1[i] + (c2[i] - c1[i]) * t) + noise)) for i in range(3))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))


def blob(seed: int, size: int) -> bytes:
    return random.Random(seed).randbytes(size)


def text(title: str, lines: int) -> bytes:
    return (f"{title}\n" + "".join(f"line {i}: the quick brown fox jumps over the lazy dog\n" for i in range(lines))).encode()


def put(root: Path, rel: str, data: bytes, age_days: int = 0) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    stamp = BASE_TIME - age_days * 86400
    os.utime(path, (stamp, stamp))


def build(target: Path) -> tuple[Path, Path]:
    a, b = target / "Source A", target / "Source B"
    photos = {n: png(n) for n in range(1, 13)}
    for n, data in photos.items():
        put(a, f"Photos/Holiday/IMG_{n:04d}.png", data, age_days=400 - n)
    for n in (1, 2, 3, 5, 8):
        put(a, f"Photos/Holiday copy/IMG_{n:04d} (1).png", photos[n], age_days=300)   # copies inside A
    for n in (1, 2, 3, 4, 6, 7, 9):
        put(b, f"Backup 2023/Pictures/{n:04d}.png", photos[n], age_days=200)         # same pictures, other names
    for n in range(20, 24):
        put(b, f"Backup 2023/Pictures/new_{n}.png", png(n), age_days=90)             # only in B

    report = text("Quarterly report", 2200)
    budget = b"item,amount\n" + b"".join(f"row {i},{i * 13 % 997}\n".encode() for i in range(4000))
    put(a, "Documents/Reports/Q3-report.txt", report, 120)
    put(b, "Backup 2023/Documents/Q3-report-final.txt", report, 100)
    put(a, "Documents/budget.csv", budget, 60)
    put(b, "Backup 2023/Documents/budget.csv", budget, 55)
    put(a, "Documents/notes.txt", text("Notes from Monday", 40), 30)          # same name, different content
    put(b, "Backup 2023/Documents/notes.txt", text("Notes from Tuesday", 41), 28)

    script = text("def main(): pass", 300)
    put(a, "Projects/tool/main.py", script, 80)
    put(b, "Backup 2023/Projects/tool/main.py", script, 80)

    film = blob(7, 6_000_000)
    put(a, "Videos/birthday.mp4", film, 250)
    put(b, "Backup 2023/Videos/birthday-2022.mp4", film, 250)
    put(a, "Videos/trip.mp4", blob(8, 3_000_000), 100)
    song = blob(9, 2_500_000)
    put(a, "Music/track01.mp3", song, 500)
    put(a, "Music/Downloads/track01 (1).mp3", song, 480)
    put(b, "Backup 2023/Music/Track 1.mp3", song, 500)

    archive = blob(10, 4_000_000)
    put(b, "Backup 2023/old-projects.zip", archive, 700)
    put(a, "Archive/old-projects.zip", archive, 700)
    put(a, "Archive/installer.exe", blob(11, 1_200_000), 600)
    put(a, "empty-placeholder.txt", b"", 10)
    return a, b


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd() / "reclaim-demo"
    sa, sb = build(out)
    total = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    print(f"Created demo folders ({total / 1e6:.0f} MB):\n  Source A: {sa}\n  Source B: {sb}")
