"""Reclaim: compare two folders, see both copies side by side, then merge them or delete the duplicates.

    pip install PySide6
    python main.py

Everything stays on this computer.
* Comparing only reads files. Two files count as the same only when their contents are identical (SHA-256),
  whatever their names. Click any file in the list to see both copies side by side, with a clear
  "Same content" or "Different content" verdict. Files that only share a name can be renamed on the spot.
* Delete duplicates keeps one copy of each ticked file and moves the other copies to the Recycle Bin (the Trash
  on macOS and Linux). Nothing is ever deleted for good: a file that can't go to the Recycle Bin is left alone.
* History (top right) lists every comparison, deletion, merge and rename in plain words, kept between sessions.
* Merge copies files into one folder. Nothing is deleted or replaced, and every copy is read back and checked
  against its original before it gets its real name.
"""
from __future__ import annotations

import errno
import hashlib
import html
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
import traceback
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Optional

try:
    from PySide6.QtCore import (QAbstractTableModel, QBuffer, QByteArray, QEvent, QFile, QFileInfo, QIODevice,
                                QLoggingCategory, QModelIndex, QObject, QRect, QRectF, QRunnable, QSettings, QSize, Qt,
                                QThread, QThreadPool, QTimer, QUrl, Signal)
    from PySide6.QtGui import (QColor, QDesktopServices, QFontDatabase, QIcon, QImage, QImageReader, QKeySequence,
                               QPainter, QPainterPath, QPalette, QPixmap, QShortcut, QTextDocument)
    from PySide6.QtSvg import QSvgRenderer
    from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QDialog, QFileDialog,
                                   QFileIconProvider, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QHeaderView,
                                   QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton,
                                   QRadioButton, QSizePolicy, QTableView, QTextBrowser, QVBoxLayout, QWidget)
except ImportError:
    sys.exit("Reclaim needs PySide6. Install it with:  pip install PySide6")

APP_NAME = "Reclaim"
TAGLINE = "Compare. Consolidate. Reclaim."
BIN = "Recycle Bin" if os.name == "nt" else "Trash"

# Navy ink on cream paper. Blue always means Folder A, orange always means Folder B.
# Green and red are kept for one job only: saying whether two files have the same content.
INK, INK2, INK3 = "#1B2C48", "#4A5A75", "#8A93A3"
PAGE, CARD, WHITE = "#F4EDDB", "#FBF8EF", "#FFFFFF"
LINE, LINE_DARK = "#E3D9C2", "#CFC3A6"
BLUE, ORANGE = "#257DE0", "#F47230"
GREEN, GREEN_BG = "#2E7D4F", "#E5F1E8"
RED, RED_BG = "#B3261E", "#FBEAE7"
PREVIEW_BG = "#F1EADA"


# ═══════════════════════════════════════════════════════════════════════════════ small helpers

def plural(n: int, word: str, many: str = "") -> str:
    return f"{n:,} {word if n == 1 else (many or word + 's')}"


def human_size(n: float) -> str:
    if n < 1024:
        return plural(int(n), "byte")
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if n < 100 else f"{n:,.0f} {unit}"
    return ""


def time_left(seconds: float) -> str:
    if seconds < 60:
        return "less than a minute left"
    if seconds < 3600:
        return f"about {plural(round(seconds / 60), 'minute')} left"
    return f"about {seconds / 3600:.1f} hours left"


def fs(path: str) -> str:
    """Windows refuses paths longer than 260 characters unless they start with \\\\?\\ ."""
    if os.name != "nt" or len(path) < 240 or path.startswith("\\\\?\\"):
        return path
    path = os.path.abspath(path)
    return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path


def canon(path: str) -> str:
    """A path in a form that can be compared: links resolved, letter case ignored where the system ignores it."""
    return os.path.normcase(os.path.realpath(path))


def inside(path: str, folder: str) -> bool:
    """True when the (canonical) path is the folder itself or anywhere under it."""
    try:
        return os.path.commonpath([path, folder]) == folder
    except ValueError:  # different drives
        return False


def system_folders() -> set[str]:
    if os.name == "nt":
        names = [os.environ.get(v, "") for v in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)",
                                                 "ProgramW6432", "ProgramData")]
    elif sys.platform == "darwin":
        names = ["/System", "/Library", "/Applications", "/private", "/usr", "/bin", "/sbin", "/dev", "/cores"]
    else:
        names = ["/proc", "/sys", "/dev", "/run", "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc",
                 "/boot", "/var", "/snap"]
    return {canon(n) for n in names if n}


SYSTEM = system_folders()   # never looked into, never changed


def folder_problem(a: str, b: str) -> str:
    """Why these two folders can't be compared, or "" when they can."""
    for name, path in (("Folder A", a), ("Folder B", b)):
        if not os.path.isdir(path):
            return f"{name} can't be found. If it's on a drive, check that the drive is connected."
        if any(inside(canon(path), s) for s in SYSTEM):
            return f"{name} is a system folder. Reclaim leaves system folders alone."
    ca, cb = canon(a), canon(b)
    if ca == cb:
        return "Folder A and Folder B are the same folder. Choose two different folders."
    if inside(ca, cb):
        return "Folder A is inside Folder B. Choose two folders that don't contain each other."
    if inside(cb, ca):
        return "Folder B is inside Folder A. Choose two folders that don't contain each other."
    return ""


def destination_problem(dest: str, roots: tuple[str, str]) -> str:
    """Why a merge can't go into this new folder, or "" when it can."""
    if not os.path.isdir(dest):
        return "That folder can't be found."
    c = canon(dest)
    if any(inside(c, s) for s in SYSTEM):
        return "That is a system folder. Choose another one."
    for root, letter in zip(roots, "AB"):
        r = canon(root)
        if c == r:
            return f"That is Folder {letter}. Pick “Into Folder {letter}” instead."
        if inside(c, r):
            return f"That folder is inside Folder {letter}. Choose a folder outside both."
        if inside(r, c):
            return f"Folder {letter} is inside that folder. Choose a folder outside both."
    return ""


# ═══════════════════════════════════════════════════════════════════════════════ comparing

CHUNK = 1024 * 1024   # files are read in 1 MiB pieces
HEAD = 64 * 1024      # how much of a file is looked at first
SKIP_NAMES = {"$recycle.bin", "recycler", "system volume information", "lost+found", "windows.old",
              "$windows.~bt", "$windows.~ws", "$winreagent", "found.000"}
HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
ONLINE_ONLY = stat.FILE_ATTRIBUTE_OFFLINE | 0x00040000 | 0x00400000   # cloud files not downloaded to this PC
NAME_SURROGATE = 0x20000000                                         # reparse points that stand for another path


class Cancelled(Exception):
    """The person pressed Stop."""


@dataclass(eq=False, slots=True)
class FileInfo:
    side: int                     # 0 = Folder A, 1 = Folder B
    path: str
    size: int
    mtime: int                    # last modified, in nanoseconds: used to notice changes later
    head: Optional[str] = None    # SHA-256 of the first 64 KiB
    digest: Optional[str] = None  # SHA-256 of the whole file, only for files that might have a twin


def is_link(entry: os.DirEntry, st: os.stat_result) -> bool:
    """Symbolic links, Windows junctions and mount points. Following them could reach the same files twice."""
    if entry.is_symlink():
        return True
    if getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        tag = getattr(st, "st_reparse_tag", None)
        return tag is None or bool(tag & NAME_SURROGATE)   # OneDrive files are reparse points too, but not links
    return False


def list_files(root: str, side: int, cancel: threading.Event,
               tick: Callable[[int], None]) -> tuple[list[FileInfo], int, int]:
    """Every ordinary, non-empty, visible file under root. Returns the files, how many items couldn't be read,
    and how many files are only in the cloud."""
    found: list[FileInfo] = []
    unreadable = online = 0
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(fs(folder)) as it:
                entries = list(it)
        except OSError:
            unreadable += 1
            continue
        for entry in entries:
            if cancel.is_set():
                raise Cancelled()
            name = entry.name
            if name.startswith(".") or name.lower() in SKIP_NAMES:
                continue
            try:
                st = entry.stat(follow_symlinks=False)
                link = is_link(entry, st)
            except OSError:
                unreadable += 1
                continue
            attrs = getattr(st, "st_file_attributes", 0)
            if link or attrs & HIDDEN:
                continue
            path = os.path.join(folder, name)
            if stat.S_ISDIR(st.st_mode):
                if os.path.normcase(path) not in SYSTEM and not (sys.platform == "darwin" and name.endswith(".app")):
                    stack.append(path)
            elif stat.S_ISREG(st.st_mode) and st.st_size > 0:
                if attrs & ONLINE_ONLY:
                    online += 1
                else:
                    found.append(FileInfo(side, path, st.st_size, st.st_mtime_ns))
        tick(len(found))
    return found, unreadable, online


def read_head(path: str) -> str:
    with open(fs(path), "rb") as f:
        return hashlib.sha256(f.read(HEAD)).hexdigest()


def sha256_file(path: str, cancel: Optional[threading.Event] = None,
                on_bytes: Optional[Callable[[int], None]] = None) -> str:
    h = hashlib.sha256()
    buf = bytearray(CHUNK)
    view = memoryview(buf)
    with open(fs(path), "rb") as f:
        while n := f.readinto(buf):
            h.update(view[:n])
            if on_bytes:
                on_bytes(n)
            if cancel is not None and cancel.is_set():
                raise Cancelled()
    return h.hexdigest()


def content_key(f: FileInfo) -> str:
    """Equal keys mean identical content. A file without a digest has no possible twin, so its path stands in."""
    return f.digest or f.path


class Comparison:
    """What a comparison found: every file in both folders, the files that are in both, and the files that only
    share a name."""

    def __init__(self, roots: tuple[str, str], files: list[FileInfo], unreadable: int = 0, online: int = 0) -> None:
        self.roots = roots
        self.files = files
        self.unreadable = unreadable
        self.online = online
        by_digest: dict[str, list[FileInfo]] = {}
        for f in files:
            if f.digest:
                by_digest.setdefault(f.digest, []).append(f)
        # A duplicate is content that is in Folder A and in Folder B, under any name. In each group the copy with
        # the shortest name comes first (usually the original, not "name (1).jpg"); it names the row in the list.
        self.groups = [sorted(g, key=lambda f: (f.side, len(os.path.basename(f.path)), f.path.lower()))
                       for g in by_digest.values() if {f.side for f in g} == {0, 1}]
        self.groups.sort(key=lambda g: (-g[0].size, os.path.basename(g[0].path).lower()))
        self.kept_both: set[int] = set()   # groups the person unticked: both copies stay
        self.different = self.same_name_different_content()

    def same_name_different_content(self) -> list[list[FileInfo]]:
        """Pairs [file in A, file in B] with the same name but different content. These are never deleted."""
        by_name: dict[str, tuple[list[FileInfo], list[FileInfo]]] = {}
        for f in self.files:
            by_name.setdefault(os.path.basename(f.path).lower(), ([], []))[f.side].append(f)
        pairs = []
        for in_a, in_b in by_name.values():
            if not in_a or not in_b:
                continue
            contents_a = {content_key(f) for f in in_a}
            first_a = min(in_a, key=lambda f: (len(f.path), f.path.lower()))
            for b in in_b:
                if content_key(b) not in contents_a:   # no identical copy in A: same name, different file
                    pairs.append([first_a, b])
        pairs.sort(key=lambda p: (os.path.basename(p[0].path).lower(), p[1].path.lower()))
        return pairs

    def ticked(self, group: list[FileInfo]) -> bool:
        return id(group) not in self.kept_both

    def count(self, side: int) -> int:
        return sum(1 for f in self.files if f.side == side)

    def rel(self, f: FileInfo) -> str:
        """The file's path inside its folder."""
        return f.path[len(self.roots[f.side]):].lstrip("\\/")

    def folder_label(self, f: FileInfo) -> str:
        """Where a file is, starting from the chosen folder's own name, like Photos\\2020\\Summer."""
        root = self.roots[f.side].rstrip("\\/")
        top = os.path.basename(root) or root or os.sep
        sub = os.path.dirname(self.rel(f))
        return top + os.sep + sub if sub else top

    def to_delete(self, keep: int) -> list[FileInfo]:
        """Keeping Folder `keep`: the copies in the other folder of the ticked files that are in both."""
        return [f for g in self.groups if self.ticked(g) for f in g if f.side != keep]

    def to_copy(self, into: Optional[int]) -> list[FileInfo]:
        """For a merge. into=0 or 1: what that folder doesn't have yet. into=None: one copy of everything, A first."""
        def content(f: FileInfo) -> str:
            return f.digest or f.path   # no digest: no other file has the same size and start, so it is unique

        have = {content(f) for f in self.files if f.side == into}
        sources = [f for f in self.files if f.side != into] if into is not None else \
            sorted(self.files, key=lambda f: f.side)
        out = []
        for f in sources:
            c = content(f)
            if c not in have:
                have.add(c)
                out.append(f)
        return out


def compare(a: str, b: str, report: Callable[[str, float], None], cancel: threading.Event) -> Comparison:
    roots = (os.path.realpath(a), os.path.realpath(b))
    files: list[FileInfo] = []
    unreadable = online = 0
    for side, root in enumerate(roots):
        letter = "AB"[side]
        found, bad, cloud = list_files(root, side, cancel,
                                       lambda n: report(f"Listing the files in Folder {letter}: {n:,} so far", -1))
        files += found
        unreadable += bad
        online += cloud

    # Files can only be identical when they have the same size, so only those are opened at all.
    by_size: dict[int, list[FileInfo]] = {}
    for f in files:
        by_size.setdefault(f.size, []).append(f)
    same_size = sorted((f for g in by_size.values() if len(g) > 1 for f in g), key=lambda f: (f.side, f.path))
    failed: set[int] = set()
    for i, f in enumerate(same_size):
        if cancel.is_set():
            raise Cancelled()
        report(f"Comparing files of the same size: {i + 1:,} of {len(same_size):,}", 0.05 * i / len(same_size))
        try:
            f.head = read_head(f.path)
        except OSError:
            failed.add(id(f))

    # Files whose size and first 64 KiB match another file are read in full.
    by_start: dict[tuple[int, str], list[FileInfo]] = {}
    for f in same_size:
        if f.head:
            by_start.setdefault((f.size, f.head), []).append(f)
    to_read = sorted((f for g in by_start.values() if len(g) > 1 for f in g), key=lambda f: (f.side, f.path))
    total = sum(f.size for f in to_read if f.size > HEAD)
    done = 0
    started = time.monotonic()

    def on_bytes(n: int) -> None:
        nonlocal done
        done += n
        text = f"Comparing contents: {human_size(done)} of {human_size(total)}"
        elapsed = time.monotonic() - started
        if elapsed > 3 and done:
            text += f", {time_left((total - done) * elapsed / done)}"
        report(text, 0.05 + 0.95 * done / max(total, 1))

    for f in to_read:
        if f.size <= HEAD:
            f.digest = f.head   # the first 64 KiB were the whole file
            continue
        try:
            f.digest = sha256_file(f.path, cancel, on_bytes)
        except OSError:
            failed.add(id(f))
    kept = [f for f in files if id(f) not in failed]
    return Comparison(roots, kept, unreadable + len(failed), online)


# ═══════════════════════════════════════════════════════════════════════════════ deleting and merging

@dataclass
class Outcome:
    count: int = 0                                      # files moved or copied
    size: int = 0                                       # their total size
    problems: list[str] = field(default_factory=list)   # files left alone, and why
    stopped: bool = False                               # the person pressed Stop
    fatal: str = ""                                     # why the whole task had to stop
    where: str = ""                                     # the folder that was changed
    files: list[str] = field(default_factory=list)      # files moved to the Recycle Bin, or copies made


def unchanged(f: FileInfo) -> bool:
    """Still there, with the same size and modified time as when the folders were compared."""
    try:
        st = os.stat(fs(f.path))
    except OSError:
        return False
    return st.st_size == f.size and st.st_mtime_ns == f.mtime


def same_file(p: str, q: str) -> bool:
    try:
        a, b = os.stat(fs(p)), os.stat(fs(q))
    except OSError:
        return False
    return a.st_ino != 0 and (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def move_to_trash(path: str) -> tuple[bool, str]:
    """Returns whether it worked and where the file went. On Windows, Qt asks for the Recycle Bin and refuses,
    instead of deleting for good, when a file can't go there (no Recycle Bin on the drive, or too big for it)."""
    f = QFile(path)
    if f.moveToTrash():
        return True, f.fileName()
    return False, ""


def verified_copy(copies: list[FileInfo], cancel: threading.Event) -> Optional[FileInfo]:
    """The first copy that is still there and still identical, read again right now."""
    for f in copies:
        try:
            if unchanged(f) and sha256_file(f.path, cancel) == f.digest:
                return f
        except OSError:
            pass
    return None


def put_back(where: str, original: str, keeper: str) -> str:
    """Removing one path removed the other too: they were one file reached two ways. Undo it and explain."""
    try:
        os.rename(fs(where), fs(original))
        return f"{original} and {keeper} turned out to be the same file, so Reclaim put it back and stopped."
    except OSError:
        return (f"{original} and {keeper} turned out to be the same file, so Reclaim stopped. "
                f"Please restore it from the {BIN}.")


def run_delete(cmp: Comparison, keep: int, report: Callable[[str, float], None],
               cancel: threading.Event) -> Outcome:
    out = Outcome(where=cmp.roots[1 - keep])
    total = len(cmp.to_delete(keep))
    done = 0
    try:
        for group in (g for g in cmp.groups if cmp.ticked(g)):
            if cancel.is_set():
                out.stopped = True
                break
            gone = [letter for root, letter in zip(cmp.roots, "AB") if not os.path.isdir(fs(root))]
            if gone:
                out.fatal = f"Folder {gone[0]} is no longer available (was a drive disconnected?), so Reclaim stopped."
                break
            report(f"Moving duplicates to the {BIN}: {done + 1:,} of {total:,}", done / max(total, 1))
            keeper = verified_copy([f for f in group if f.side == keep], cancel)
            for v in (f for f in group if f.side != keep):
                done += 1
                if keeper is None:
                    why = "the copy that should stay has changed or is missing"
                elif not unchanged(v):
                    why = "it changed after the comparison"
                elif same_file(keeper.path, v.path):
                    why = f"it is the same file as {keeper.path}"
                else:
                    moved, where = move_to_trash(v.path)
                    if not moved:
                        why = (f"it couldn't be moved to the {BIN}: it may be open in another app, "
                               f"or the drive has no {BIN}")
                    elif not os.path.exists(fs(keeper.path)):
                        out.fatal = put_back(where, v.path, keeper.path)
                        return out
                    else:
                        out.count += 1
                        out.size += v.size
                        out.files.append(v.path)
                        continue
                out.problems.append(f"{v.path}\n    left alone: {why}")
    except Cancelled:
        out.stopped = True
    return out


def free_name(path: str) -> str:
    """The path itself if nothing is there, otherwise "name (2).ext", "name (3).ext" and so on."""
    if not os.path.lexists(fs(path)):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.lexists(fs(f"{stem} ({n}){ext}")):
        n += 1
    return f"{stem} ({n}){ext}"


def place(tmp: str, target: str) -> str:
    """Give the checked copy its real name, or "name (2).ext" when that name is taken. Never replaces a file."""
    for _ in range(1000):
        final = free_name(target)
        try:
            if os.name == "nt":
                os.rename(fs(tmp), fs(final))   # on Windows, rename refuses to replace an existing file
                return final
            try:
                os.link(tmp, final)             # refuses to replace an existing file
            except FileExistsError:
                raise
            except OSError:                     # drives without hard links (FAT, exFAT, some network shares)
                if os.path.lexists(final):
                    raise FileExistsError(errno.EEXIST, "File exists", final)
                os.rename(tmp, final)
                return final
            os.remove(tmp)
            return final
        except FileExistsError:
            continue                            # the name was taken a moment ago: try the next one
    raise OSError(errno.EEXIST, "no free name was found")


def copy_verified(src: FileInfo, target: str, on_bytes: Callable[[int], None], cancel: threading.Event) -> str:
    """Copy to a hidden temporary file, read it back and check it, then give it its real name."""
    folder, name = os.path.split(target)
    tmp = os.path.join(folder, f".{name}.reclaim-part")
    n = 2
    while os.path.lexists(fs(tmp)):
        tmp = os.path.join(folder, f".{name}.{n}.reclaim-part")
        n += 1
    try:
        h = hashlib.sha256()
        buf = bytearray(CHUNK)
        view = memoryview(buf)
        with open(fs(src.path), "rb") as fin, open(fs(tmp), "xb") as fout:
            while k := fin.readinto(buf):
                fout.write(view[:k])
                h.update(view[:k])
                on_bytes(k)
                if cancel.is_set():
                    raise Cancelled()
            fout.flush()
            os.fsync(fout.fileno())
        digest = h.hexdigest()
        if src.digest and digest != src.digest:
            raise OSError(errno.EIO, "it changed while it was being copied")
        if sha256_file(tmp, cancel, on_bytes) != digest:
            raise OSError(errno.EIO, "the copy didn't match the original")
        os.utime(fs(tmp), ns=(time.time_ns(), src.mtime))   # keep the original's modified date
        return place(tmp, target)
    except BaseException:
        try:
            os.remove(fs(tmp))
        except OSError:
            pass
        raise


def run_merge(cmp: Comparison, files: list[FileInfo], dest: str, report: Callable[[str, float], None],
              cancel: threading.Event) -> Outcome:
    out = Outcome(where=dest)
    total = 2 * sum(f.size for f in files)   # every file is read twice: to copy it, then to check the copy
    done = 0
    started = time.monotonic()
    current = ""

    def on_bytes(n: int) -> None:
        nonlocal done
        done += n
        text = f"Copying {current}"
        elapsed = time.monotonic() - started
        if elapsed > 3 and done:
            text += f"  ({time_left((total - done) * elapsed / done)})"
        report(text, done / max(total, 1))

    for i, f in enumerate(files):
        if cancel.is_set():
            out.stopped = True
            break
        if not os.path.isdir(fs(dest)):
            out.fatal = "The folder everything was going into is no longer available, so Reclaim stopped."
            break
        current = f"{i + 1:,} of {len(files):,}: {os.path.basename(f.path)}"
        before = done
        on_bytes(0)
        if not unchanged(f):
            out.problems.append(f"{f.path}\n    not copied: it changed or disappeared after the comparison")
        else:
            target = os.path.join(dest, cmp.rel(f))
            try:
                os.makedirs(fs(os.path.dirname(target)), exist_ok=True)
                out.files.append(copy_verified(f, target, on_bytes, cancel))
                out.count += 1
                out.size += f.size
            except Cancelled:
                out.stopped = True
                break
            except OSError as e:
                if e.errno == errno.ENOSPC or getattr(e, "winerror", 0) in (39, 112):
                    out.fatal = ("The drive you're merging into is full, so Reclaim stopped. "
                                 "Everything copied before that is complete and checked.")
                    break
                out.problems.append(f"{f.path}\n    not copied: {e.strerror or e}")
        done = before + 2 * f.size
    return out


# ═══════════════════════════════════════════════════════════════════════════════ renaming

RESERVED_NAMES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def name_problem(name: str) -> str:
    """Why this can't be a file name, or "" when it can. Uses Windows' rules, the strictest."""
    if not name.strip():
        return "Type a name."
    if any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name):
        return 'A name can\'t contain any of these: \\ / : * ? " < > |'
    if name.endswith((" ", ".")):
        return "A name can't end with a space or a dot."
    if name.split(".")[0].strip().lower() in RESERVED_NAMES:
        return f"Windows keeps the name \u201c{name.split('.')[0]}\u201d for itself. Choose another one."
    if len(name) > 255:
        return "That name is too long."
    return ""


def suggested_stem(f: FileInfo) -> str:
    """A new name that says something: the file's date, like "Beach (2023-11-28)". Never one that's taken."""
    folder = os.path.dirname(f.path)
    stem, ext = os.path.splitext(os.path.basename(f.path))
    day = time.strftime("%Y-%m-%d", time.localtime(f.mtime / 1e9))
    base = f"{stem} ({day})"
    name, n = base, 2
    while os.path.lexists(fs(os.path.join(folder, name + ext))):
        name, n = f"{base} {n}", n + 1
    return name


def rename_file(f: FileInfo, new_name: str) -> str:
    """Give a file a new name in the same folder. Never replaces another file. Returns the new path."""
    target = os.path.join(os.path.dirname(f.path), new_name)
    if target == f.path:
        return target
    if not os.path.lexists(fs(f.path)):
        raise FileNotFoundError(errno.ENOENT, "It isn't there any more", f.path)
    if os.path.lexists(fs(target)):
        try:   # the same file with different capital letters ("beach.jpg" to "Beach.jpg") is fine
            case_only = target.lower() == f.path.lower() and os.path.samefile(fs(target), fs(f.path))
        except OSError:
            case_only = False
        if not case_only:
            raise FileExistsError(errno.EEXIST, "There's already a file with that name", target)
        os.rename(fs(f.path), fs(target))
    elif os.name == "nt":
        os.rename(fs(f.path), fs(target))   # on Windows, rename refuses to replace an existing file
    else:
        try:
            os.link(f.path, target)         # refuses to replace an existing file
        except FileExistsError:
            raise
        except OSError:                     # drives without hard links (FAT, exFAT, some network shares)
            if os.path.lexists(target):
                raise FileExistsError(errno.EEXIST, "There's already a file with that name", target)
            os.rename(f.path, target)
        else:
            os.remove(f.path)
    f.path = target
    return target


def why_not(e: OSError) -> str:
    if isinstance(e, FileExistsError):
        return "there's already a file with that name in that folder"
    if isinstance(e, FileNotFoundError):
        return "it isn't there any more"
    if isinstance(e, PermissionError) or getattr(e, "winerror", 0) in (5, 32):
        return "it's open in another app, or you don't have permission to change it"
    return e.strerror or str(e)


# ═══════════════════════════════════════════════════════════════════════════════ history

def data_folder() -> str:
    """Where Reclaim keeps its history: %LOCALAPPDATA%\\Reclaim on Windows."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, APP_NAME)


class History:
    """What Reclaim did, newest first, saved in history.json. Only a record: it never changes files."""
    LIMIT = 300        # entries kept
    FILES = 2000       # file names kept per entry

    def __init__(self, path: str) -> None:
        self.path = path
        self.entries: list[dict] = []
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            try:   # unreadable: keep it aside and start a new one
                os.replace(path, path + ".unreadable")
            except OSError:
                pass
            return
        if isinstance(data, list):
            self.entries = [e for e in data if isinstance(e, dict) and isinstance(e.get("title"), str)
                            and isinstance(e.get("time"), (int, float))][:self.LIMIT]

    def add(self, kind: str, title: str, lines: list[str] = (), files: list[str] = (),
            problems: list[str] = (), action: str = "", folder: str = "") -> dict:
        files = list(files)
        entry = {"time": time.time(), "kind": kind, "title": title, "lines": list(lines),
                 "files": files[:self.FILES], "more": max(0, len(files) - self.FILES),
                 "problems": list(problems)[:500], "action": action, "folder": folder}
        self.entries.insert(0, entry)
        del self.entries[self.LIMIT:]
        self.save()
        return entry

    def clear(self) -> None:
        self.entries = []
        self.save()

    def save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.entries, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            pass   # the history is a convenience; never stop work because it can't be saved


def day_label(ts: float) -> str:
    t = time.localtime(ts)
    for days_ago, name in ((0, "Today"), (1, "Yesterday")):
        d = time.localtime(time.time() - days_ago * 86400)
        if (t.tm_year, t.tm_yday) == (d.tm_year, d.tm_yday):
            return name
    return f"{t.tm_mday} {time.strftime('%b %Y', t)}"


def folder_name(root: str) -> str:
    """A folder's own name, like "Documents", or "E:" for a whole drive."""
    root = root.rstrip("\\/")
    return os.path.basename(root) or root or os.sep


def two_names(a: str, b: str) -> tuple[str, str]:
    """Short names for Folder A and Folder B. When both have the same name, the folder above is added."""
    na, nb = folder_name(a), folder_name(b)
    if na.lower() == nb.lower():
        na = os.path.join(folder_name(os.path.dirname(a.rstrip("\\/"))), na)
        nb = os.path.join(folder_name(os.path.dirname(b.rstrip("\\/"))), nb)
    return na, nb


def open_bin() -> None:
    if os.name == "nt":
        subprocess.Popen("explorer shell:RecycleBinFolder")
    elif sys.platform == "darwin":
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.expanduser("~/.Trash")))
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.join(base, "Trash", "files")))


# ═══════════════════════════════════════════════════════════════════════════════ background work

class Worker(QThread):
    """Runs one job away from the window, so the window keeps responding. The job gets report() and a stop flag."""
    progress = Signal(str, float)   # text, fraction done (below 0 when unknown)
    done = Signal(object)           # the job's result, or None when it was stopped
    crashed = Signal(str)           # what went wrong

    def __init__(self, job: Callable[[Callable[[str, float], None], threading.Event], object]) -> None:
        super().__init__()
        self.job = job
        self.cancel = threading.Event()
        self._last = 0.0

    def report(self, text: str, fraction: float) -> None:
        now = time.monotonic()
        if now - self._last >= 0.07:
            self._last = now
            self.progress.emit(text, fraction)

    def run(self) -> None:
        try:
            result = self.job(self.report, self.cancel)
        except Cancelled:
            result = None
        except Exception:
            self.crashed.emit(traceback.format_exc())
            return
        self.done.emit(result)


# ═══════════════════════════════════════════════════════════════════════════════ previews

PREVIEW_W, PREVIEW_H = 480, 360   # previews are made at most this big, in pixels
TEXT_EXTS = {"txt", "md", "csv", "tsv", "log", "json", "xml", "html", "htm", "css", "js", "ts", "py", "java", "c",
             "h", "cpp", "hpp", "cs", "ini", "cfg", "conf", "yaml", "yml", "toml", "sql", "sh", "bat", "cmd", "ps1",
             "srt", "vtt", "rtf", "tex", "php", "rb", "go", "rs", "kt", "swift", "lua", "r", "properties", "nfo"}
VIDEO_EXTS = {"mp4", "m4v", "mov", "avi", "mkv", "wmv", "webm", "mpg", "mpeg", "3gp", "mts", "m2ts", "flv", "ogv"}
PROGRAM_EXTS = {"exe", "msi", "bat", "cmd", "com", "scr", "pif", "ps1", "vbs", "vbe", "js", "jse", "wsf", "wsh",
                "hta", "cpl", "msc", "jar", "lnk", "reg", "url", "appref-ms", "app", "command", "sh"}


def extension(path: str) -> str:
    return os.path.splitext(path)[1].lower().lstrip(".")


def when(ns: int) -> str:
    t = time.localtime(ns / 1e9)
    return f"{t.tm_mday} {time.strftime('%b %Y, %H:%M', t)}"


def text_preview(path: str, sniff: bool = False) -> Optional[str]:
    """The first lines of a text file, or None if it isn't text."""
    try:
        with open(fs(path), "rb") as f:
            data = f.read(4096)
    except OSError:
        return None
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", errors="replace")
    elif b"\x00" in data:
        return None
    else:
        text = data.decode("utf-8", errors="replace")
        if sniff and (not text or sum(c.isprintable() or c in "\n\r\t" for c in text) < 0.97 * len(text)):
            return None
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")[:18]
    return "\n".join(line.expandtabs(4)[:120] for line in lines)


def on_white(img: QImage) -> QImage:
    out = QImage(img.size(), QImage.Format.Format_RGB32)
    out.fill(QColor(WHITE))
    painter = QPainter(out)
    painter.drawImage(0, 0, img)
    painter.end()
    return out


def make_preview(path: str) -> tuple[str, object]:
    """Runs in a background thread. Returns ("image", QImage), ("text", str) or ("none", None).
    Pictures and the first page of PDFs come from Qt's image reader."""
    if extension(path) in TEXT_EXTS:
        text = text_preview(path)
        return ("text", text) if text is not None else ("none", None)
    reader = QImageReader(path)
    reader.setAutoTransform(True)   # photos turned the way the camera meant
    if reader.canRead():
        size = reader.size()
        if size.isValid() and (size.width() > PREVIEW_W or size.height() > PREVIEW_H):
            reader.setScaledSize(size.scaled(PREVIEW_W, PREVIEW_H, Qt.AspectRatioMode.KeepAspectRatio))
        img = reader.read()
        if not img.isNull():
            if bytes(reader.format()).lower() == b"pdf":
                img = on_white(img)   # PDF pages come out transparent
            if img.width() > PREVIEW_W or img.height() > PREVIEW_H:
                img = img.scaled(PREVIEW_W, PREVIEW_H, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
            return "image", img
    text = text_preview(path, sniff=True)
    return ("text", text) if text is not None else ("none", None)


def warm_up_qt() -> None:
    """Use, once on the main thread, every Qt call the background threads make. PySide6 sets some of them up on first
    use, and two threads doing that at the same moment can lock each other up for good: previews would then stay on
    "Loading" and Reclaim could hang when closed."""
    img = QImage(QSize(4, 4), QImage.Format.Format_ARGB32)
    img.fill(QColor(WHITE))
    small = on_white(img).scaled(2, 2, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.ReadWrite)
    small.save(buffer, "PNG")
    buffer.seek(0)
    for reader in (QImageReader(buffer), QImageReader(os.devnull)):
        reader.setAutoTransform(True)
        if reader.canRead():
            size = reader.size()
            reader.setScaledSize(size.scaled(1, 1, Qt.AspectRatioMode.KeepAspectRatio))
            reader.read()
        bytes(reader.format())
    QFile(os.devnull).fileName()
    assert callable(QFile.moveToTrash)


def brightness(img: QImage) -> float:
    small = img.scaled(8, 8, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
    return sum(QColor(small.pixel(x, y)).lightness() for x in range(8) for y in range(8)) / (64 * 255)


class PreviewJob(QRunnable):
    def __init__(self, key: tuple[str, int], made) -> None:
        super().__init__()
        self.key = key
        self.made = made

    def run(self) -> None:
        try:
            kind, payload = make_preview(self.key[0])
        except Exception:
            kind, payload = "none", None
        self.made.emit(self.key, kind, payload)


class VideoThumbs(QObject):
    """Takes one frame from a video, without sound, one video at a time. Uses Qt Multimedia when it's there."""
    made = Signal(object, str, object)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.queue: list[tuple[str, int]] = []
        self.key: Optional[tuple[str, int]] = None   # the video being read now
        self.player = None
        self.sink = None
        self.best: Optional[QImage] = None
        self.frames = 0
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.finish)

    def request(self, key: tuple[str, int]) -> None:
        if key != self.key and key not in self.queue:
            self.queue.append(key)
        if self.key is None:
            self.next()

    def stop_all(self) -> None:
        """Let go of every video file, for example before files are moved or deleted."""
        for key in self.queue:
            self.made.emit(key, "none", None)
        self.queue.clear()
        self.finish()

    def next(self) -> None:
        while self.queue and self.key is None:
            key = self.queue.pop(0)
            if not self.start(key):
                self.made.emit(key, "none", None)

    def start(self, key: tuple[str, int]) -> bool:
        if self.player is None:
            try:
                from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
            except ImportError:
                return False
            self.player = QMediaPlayer(self)   # no audio output is attached, so nothing is heard
            self.sink = QVideoSink(self)
            self.player.setVideoOutput(self.sink)
            self.sink.videoFrameChanged.connect(self.frame)
            self.player.errorOccurred.connect(lambda *_: self.finish())
        self.key, self.best, self.frames = key, None, 0
        self.timer.start(5000)
        self.player.setSource(QUrl.fromLocalFile(key[0]))
        self.player.play()
        return True

    def frame(self, frame) -> None:
        if self.key is None or not frame.isValid():
            return
        img = frame.toImage()
        if img.isNull():
            return
        self.frames += 1
        self.best = img.scaled(PREVIEW_W, PREVIEW_H, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        if self.frames >= 30 or brightness(self.best) > 0.12:   # pass over a black first frame (a fade-in)
            self.finish()

    def finish(self) -> None:
        if self.key is None:
            return
        self.timer.stop()
        key, img = self.key, self.best
        self.key = None
        if self.player is not None:
            self.player.stop()
            self.player.setSource(QUrl())   # let go of the file
        self.made.emit(key, "image" if img is not None else "none", img)
        QTimer.singleShot(0, self.next)


class Previews(QObject):
    """Makes previews in the background and keeps the most recent ones."""
    ready = Signal(str)                   # a preview for this path can now be shown
    made = Signal(object, str, object)    # from background threads: key, kind, payload

    def __init__(self) -> None:
        super().__init__()
        self.cache: OrderedDict[tuple[str, int], tuple[str, object]] = OrderedDict()
        self.pending: set[tuple[str, int]] = set()
        warm_up_qt()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)   # one preview at a time: quick enough, and nothing to race
        self.videos = VideoThumbs(self)
        self.videos.made.connect(self.store)
        self.made.connect(self.store)

    def get(self, f: FileInfo) -> Optional[tuple[str, object]]:
        key = (f.path, f.mtime)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        return None

    def request(self, f: FileInfo) -> None:
        key = (f.path, f.mtime)
        if key in self.cache or key in self.pending:
            return
        self.pending.add(key)
        if extension(f.path) in VIDEO_EXTS:
            self.videos.request(key)
        else:
            self.pool.start(PreviewJob(key, self.made))

    def store(self, key: tuple[str, int], kind: str, payload: object) -> None:
        self.pending.discard(key)
        self.cache[key] = (kind, payload)
        while len(self.cache) > 48:
            self.cache.popitem(last=False)
        self.ready.emit(key[0])

    def forget(self) -> None:
        """Files may have changed: drop what is remembered and let go of videos."""
        self.videos.stop_all()
        self.cache.clear()
        self.pending.clear()


_icon_provider: Optional[QFileIconProvider] = None


def system_icon(path: str) -> QIcon:
    global _icon_provider
    if _icon_provider is None:
        _icon_provider = QFileIconProvider()
    return _icon_provider.icon(QFileInfo(path))


def file_type(path: str) -> str:
    global _icon_provider
    if _icon_provider is None:
        _icon_provider = QFileIconProvider()
    kind = _icon_provider.type(QFileInfo(path))
    ext = extension(path)
    if kind and kind.lower() not in ("file", "unknown"):
        return kind
    return f"{ext.upper()} file" if ext else "File"


def open_folder(path: str) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def open_file(path: str) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def show_in_folder(path: str) -> None:
    """Open the folder with this file selected."""
    if os.name == "nt":
        subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')   # Windows names can't contain quotes
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        open_folder(os.path.dirname(path))


# ═══════════════════════════════════════════════════════════════════════════════ look

ICONS = {
    "merge": '<path d="M6 4l6 7v9"/><path d="M18 4l-6 7"/><path d="M9 17l3 3 3-3"/>',
    "trash": '<path d="M4 7h16M9.5 7V4.5h5V7M6.5 7l1 13h9l1-13M10 11v6M14 11v6"/>',
    "same": '<circle cx="12" cy="12" r="9"/><path d="M8 12.4l2.8 2.8L16.2 9.6"/>',
    "differ": '<circle cx="12" cy="12" r="9"/><path d="M8 10h8M8 14h8M14.2 6.8l-4.4 10.4"/>',
    "history": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    "compare": '<path d="M5 8h13l-3.5-3.5M19 16H6l3.5 3.5"/>',
    "rename": '<path d="M4 20h4L19 9l-4-4L4 16v4z"/><path d="M13.5 6.5l4 4"/>',
}

QSS = f"""
* {{ color: {INK}; }}
QMainWindow, QWidget#page {{ background: {PAGE}; }}
QDialog {{ background: {CARD}; }}
QToolTip {{ background: {INK}; color: {WHITE}; border: none; padding: 6px 8px; }}
QLabel {{ background: transparent; }}
QFrame#card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 14px; }}
QFrame#rule {{ background: {LINE}; border: none; }}
QLabel#title {{ font-size: 20pt; font-weight: 700; }}
QLabel#tagline, QLabel#muted {{ color: {INK2}; }}
QLabel#small {{ color: {INK2}; font-size: 9pt; font-weight: 600; }}
QLabel#heading {{ font-size: 13pt; font-weight: 700; }}
QLabel#strong {{ font-weight: 600; }}
QLabel#optionTitle {{ font-size: 12pt; font-weight: 700; }}
QLabel#verdictTitle {{ font-size: 11pt; font-weight: 700; }}
QLabel#problem {{ color: {RED}; }}
QLabel#empty {{ color: {INK2}; font-size: 11pt; }}
QLabel#path[empty="true"] {{ color: {INK3}; }}
QLabel#badgeA {{ background: {BLUE}; color: {WHITE}; border-radius: 7px; font-weight: 700; }}
QLabel#badgeB {{ background: {ORANGE}; color: {INK}; border-radius: 7px; font-weight: 700; }}
QPushButton {{ background: {WHITE}; border: 1px solid {LINE_DARK}; border-radius: 8px; padding: 7px 16px; }}
QPushButton:hover {{ border-color: {INK2}; }}
QPushButton:pressed {{ background: {PAGE}; }}
QPushButton:disabled {{ color: {INK3}; background: {CARD}; border-color: {LINE}; }}
QPushButton#mini {{ padding: 4px 10px; border-radius: 6px; }}
QPushButton#primary {{ background: {INK}; border: 1px solid {INK}; color: {WHITE}; font-weight: 600; padding: 8px 22px; }}
QPushButton#primary:hover {{ background: #2B4470; border-color: #2B4470; }}
QPushButton#primary:disabled {{ background: #CEC6B3; border-color: #CEC6B3; color: {CARD}; }}
QPushButton#tab {{ background: transparent; border: 1px solid {LINE_DARK}; border-radius: 15px; padding: 5px 14px;
                  color: {INK2}; }}
QPushButton#tab:hover {{ border-color: {INK2}; color: {INK}; }}
QPushButton#tab:checked {{ background: {INK}; border-color: {INK}; color: {WHITE}; font-weight: 600; }}
QPushButton#tab:disabled {{ color: {INK3}; border-color: {LINE}; }}
QPushButton#option {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 14px; padding: 0; }}
QPushButton#option:hover {{ background: {WHITE}; border: 1px solid {INK}; }}
QPushButton#option:pressed {{ background: {PAGE}; }}
QPushButton#option:disabled {{ background: #EFE7D3; border: 1px solid {LINE}; }}
QPushButton#option QLabel:disabled {{ color: {INK3}; }}
QLineEdit {{ background: {WHITE}; border: 1px solid {LINE_DARK}; border-radius: 8px; padding: 7px 10px;
             selection-background-color: #C9D9F2; selection-color: {INK}; }}
QLineEdit:focus {{ border-color: {INK}; }}
QLabel#notice {{ color: {GREEN}; font-weight: 600; }}
QFrame#drawer {{ background: {CARD}; border: 1px solid {LINE_DARK}; border-radius: 14px; }}
QTextBrowser#historyList {{ background: {CARD}; border: none; }}
QFrame#verdict {{ border-radius: 10px; }}
QFrame#verdict[kind="same"] {{ background: {GREEN_BG}; }}
QFrame#verdict[kind="different"] {{ background: {RED_BG}; }}
QFrame#choice {{ background: {WHITE}; border: 1px solid {LINE}; border-radius: 12px; }}
QFrame#choice:hover {{ border-color: {INK2}; }}
QFrame#choice[selected="true"] {{ border-color: {INK}; background: #FFFCF4; }}
QFrame#choice:disabled {{ background: {CARD}; border-color: {LINE}; }}
QFrame#choice QLabel:disabled {{ color: {INK3}; }}
QFrame#choice QLabel#path {{ color: {INK2}; }}
QFrame#choice QLabel#path[empty="true"] {{ color: {INK3}; }}
QFrame#choice QLabel#badgeA:disabled, QFrame#choice QLabel#badgeB:disabled {{ background: {LINE_DARK}; color: {WHITE}; }}
QProgressBar {{ background: #E7DECA; border: none; border-radius: 4px; min-height: 8px; max-height: 8px; }}
QProgressBar::chunk {{ background: {INK}; border-radius: 4px; }}
QTableView {{ background: {WHITE}; alternate-background-color: {CARD}; border: 1px solid {LINE};
             border-radius: 10px; selection-background-color: #E9DDC1; selection-color: {INK}; outline: 0; }}
QTableView::item {{ padding: 0 6px; }}
QHeaderView::section {{ background: {WHITE}; color: {INK2}; border: none; border-bottom: 1px solid {LINE};
                       padding: 8px 6px; font-weight: 600; }}
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 4px 2px; }}
QScrollBar::handle:vertical {{ background: #D8CEB6; border-radius: 4px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background: #C5B998; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
"""


def light_palette() -> QPalette:
    p = QPalette()
    for role, color in ((QPalette.Window, PAGE), (QPalette.WindowText, INK), (QPalette.Base, WHITE),
                        (QPalette.AlternateBase, CARD), (QPalette.Text, INK), (QPalette.Button, WHITE),
                        (QPalette.ButtonText, INK), (QPalette.Highlight, INK), (QPalette.HighlightedText, WHITE),
                        (QPalette.ToolTipBase, INK), (QPalette.ToolTipText, WHITE),
                        (QPalette.PlaceholderText, INK3), (QPalette.Link, BLUE)):
        p.setColor(role, QColor(color))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(INK3))
    return p


def new_pixmap(size: int) -> tuple[QPixmap, QPainter]:
    dpr = QApplication.instance().devicePixelRatio()
    px = QPixmap(int(size * dpr), int(size * dpr))
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.transparent)
    painter = QPainter(px)
    painter.setRenderHint(QPainter.Antialiasing)
    return px, painter


def icon_pixmap(name: str, color: str, size: int) -> QPixmap:
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
           f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">{ICONS[name]}</svg>')
    px, painter = new_pixmap(size)
    QSvgRenderer(QByteArray(svg.encode())).render(painter, QRectF(0, 0, size, size))
    painter.end()
    return px


def logo_pixmap(size: int) -> QPixmap:
    """Two overlapping rounded squares: Folder A, Folder B, and what they share."""
    px, painter = new_pixmap(size)
    side, r = size * 0.64, size * 0.2
    a, b = QPainterPath(), QPainterPath()
    a.addRoundedRect(QRectF(0, 0, side, side), r, r)
    b.addRoundedRect(QRectF(size - side, size - side, side, side), r, r)
    painter.fillPath(a, QColor(BLUE))
    painter.fillPath(b, QColor(ORANGE))
    painter.fillPath(a.intersected(b), QColor(INK))
    painter.end()
    return px


def repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)


# ═══════════════════════════════════════════════════════════════════════════════ building blocks

def label(text: str = "", name: str = "", wrap: bool = False) -> QLabel:
    w = QLabel(text)
    if name:
        w.setObjectName(name)
    w.setWordWrap(wrap)
    return w


def card(margins: tuple[int, int] = (20, 16)) -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("card")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(margins[0], margins[1], margins[0], margins[1])
    lay.setSpacing(12)
    return frame, lay


def rule(vertical: bool = False) -> QFrame:
    line = QFrame()
    line.setObjectName("rule")
    if vertical:
        line.setFixedWidth(1)
    else:
        line.setFixedHeight(1)
    return line


def badge(side: int, size: int = 30) -> QLabel:
    b = QLabel("AB"[side])
    b.setObjectName("badgeA" if side == 0 else "badgeB")
    b.setAlignment(Qt.AlignCenter)
    b.setFixedSize(size, size)
    font = b.font()
    font.setPixelSize(round(size * 0.45))
    font.setBold(True)
    b.setFont(font)
    return b


class ElidedLabel(QLabel):
    """One line of text, shortened in the middle when it doesn't fit. The full text is in the tooltip."""

    def __init__(self, text: str = "", name: str = "", empty_text: str = "") -> None:
        super().__init__()
        if name:
            self.setObjectName(name)
        self.empty_text = empty_text
        self.full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(40)
        self.set_text(text)

    def set_text(self, text: str) -> None:
        self.full = text
        self.setToolTip(text)
        self._fit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._fit()

    def _fit(self) -> None:
        shown = self.full or self.empty_text
        super().setText(self.fontMetrics().elidedText(shown, Qt.ElideMiddle, max(20, self.width())))


class PathLabel(ElidedLabel):
    """A chosen folder. Greyed while nothing is chosen."""

    def __init__(self, path: str = "", empty_text: str = "No folder chosen yet") -> None:
        super().__init__("", "path", empty_text)
        self.set_path(path)

    def set_path(self, path: str) -> None:
        self.setProperty("empty", not path)
        repolish(self)
        self.set_text(path)


class FolderRow(QWidget):
    """Folder A or Folder B: its letter, the chosen path and a Choose button. A folder can be dropped on it too."""
    changed = Signal()

    def __init__(self, side: int) -> None:
        super().__init__()
        self.side = side
        self.path = ""
        self.setAcceptDrops(True)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        row.addWidget(badge(side))
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(label(f"Folder {'AB'[side]}", "small"))
        self.text = PathLabel()
        col.addWidget(self.text)
        row.addLayout(col, 1)
        self.button = QPushButton("Choose…")
        self.button.clicked.connect(self.choose)
        row.addWidget(self.button)

    def set_path(self, path: str) -> None:
        self.path = os.path.normpath(path) if path else ""
        self.text.set_path(self.path)
        self.changed.emit()

    def choose(self) -> None:
        start = self.path or os.path.expanduser("~")
        path = QFileDialog.getExistingDirectory(self, f"Choose Folder {'AB'[self.side]}", start)
        if path:
            self.set_path(path)

    @staticmethod
    def dropped_folder(event) -> str:
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        if len(urls) == 1 and urls[0].isLocalFile() and os.path.isdir(urls[0].toLocalFile()):
            return urls[0].toLocalFile()
        return ""

    def dragEnterEvent(self, event) -> None:
        if self.dropped_folder(event):
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        path = self.dropped_folder(event)
        if path:
            self.set_path(path)


class OptionButton(QPushButton):
    """One of the two big options at the bottom of the window."""

    def __init__(self, icon: str, title: str, text: str) -> None:
        super().__init__()
        self.setObjectName("option")
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(80)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.icon_name = icon
        lay = QHBoxLayout(self)
        lay.setContentsMargins(20, 14, 20, 14)
        lay.setSpacing(16)
        self.icon_label = QLabel()
        lay.addWidget(self.icon_label, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(3)
        heading = label(title, "optionTitle")
        words = label(text, "muted", wrap=True)
        col.addWidget(heading)
        col.addWidget(words)
        col.addStretch(1)
        lay.addLayout(col, 1)
        for w in (self.icon_label, heading, words):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.paint_icon()

    def paint_icon(self) -> None:
        self.icon_label.setPixmap(icon_pixmap(self.icon_name, INK if self.isEnabled() else INK3, 28))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        need = max(80, self.layout().totalHeightForWidth(self.width()))   # grow when the words wrap
        if need != self.minimumHeight():
            self.setMinimumHeight(need)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.EnabledChange:
            self.paint_icon()


# ═══════════════════════════════════════════════════════════════════════════════ the list

class ResultsModel(QAbstractTableModel):
    """The list. "same": files that are in both folders, each with a tick box.
    "different": pairs of files that only share a name."""
    HEADERS = ("", "Name", "Size", "In Folder A", "In Folder B")
    ticks_changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.cmp: Optional[Comparison] = None
        self.mode = "same"
        self.rows: list[list[FileInfo]] = []

    def load(self, cmp: Optional[Comparison], mode: Optional[str] = None) -> None:
        self.beginResetModel()
        self.cmp = cmp
        if mode:
            self.mode = mode
        if cmp is None:
            self.rows = []
        else:
            self.rows = list(cmp.groups if self.mode == "same" else cmp.different)
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation, role: int = Qt.DisplayRole):
        if orientation != Qt.Horizontal:
            return None
        if role == Qt.DisplayRole:
            return self.HEADERS[section]
        if role == Qt.TextAlignmentRole:
            return (Qt.AlignRight if section == 2 else Qt.AlignLeft) | Qt.AlignVCenter
        if role == Qt.ToolTipRole and section == 0:
            return "Ticked files lose their extra copy when you choose Delete duplicates.\nClick here to tick or untick them all."
        return None

    def flags(self, index: QModelIndex):
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if index.column() == 0 and self.mode == "same":
            flags |= Qt.ItemIsUserCheckable
        return flags

    def where(self, row: list[FileInfo], side: int) -> str:
        copies = [f for f in row if f.side == side]
        text = self.cmp.folder_label(copies[0])
        return text if len(copies) == 1 else f"{text}  (+{len(copies) - 1} more)"

    def size_text(self, row: list[FileInfo]) -> str:
        a = next(f for f in row if f.side == 0)
        b = next(f for f in row if f.side == 1)
        return human_size(a.size) if a.size == b.size else f"{human_size(a.size)} / {human_size(b.size)}"

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        column = index.column()
        ticked = self.mode != "same" or self.cmp.ticked(row)
        if role == Qt.CheckStateRole and column == 0 and self.mode == "same":
            return Qt.Checked if ticked else Qt.Unchecked
        if role == Qt.DisplayRole:
            if column == 1:
                return os.path.basename(row[0].path)
            if column == 2:
                return self.size_text(row)
            if column in (3, 4):
                return self.where(row, column - 3)
            return None
        if role == Qt.ToolTipRole:
            tip = "\n".join(f"{'AB'[f.side]}:  {f.path}" for f in row)
            if not ticked:
                tip += "\n\nUnticked: both copies stay when you delete duplicates."
            return tip + "\n\nClick to see both copies side by side."
        if role == Qt.TextAlignmentRole and column == 2:
            return Qt.AlignRight | Qt.AlignVCenter
        if role == Qt.ForegroundRole and not ticked:
            return QColor(INK3)
        return None

    def setData(self, index: QModelIndex, value, role: int = Qt.EditRole) -> bool:
        if role != Qt.CheckStateRole or index.column() != 0 or self.mode != "same":
            return False
        row = self.rows[index.row()]
        if getattr(value, "value", value) == getattr(Qt.Checked, "value", 2):
            self.cmp.kept_both.discard(id(row))
        else:
            self.cmp.kept_both.add(id(row))
        self.dataChanged.emit(index.siblingAtColumn(0), index.siblingAtColumn(len(self.HEADERS) - 1))
        self.ticks_changed.emit()
        return True

    def set_all(self, ticked: bool) -> None:
        if self.cmp is None or self.mode != "same":
            return
        if ticked:
            self.cmp.kept_both.clear()
        else:
            self.cmp.kept_both = {id(g) for g in self.cmp.groups}
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(self.HEADERS) - 1))
        self.ticks_changed.emit()

    def sort(self, column: int, order=Qt.AscendingOrder) -> None:
        keys = {1: lambda r: os.path.basename(r[0].path).lower(), 2: lambda r: r[0].size,
                3: lambda r: self.where(r, 0).lower(), 4: lambda r: self.where(r, 1).lower()}
        if column not in keys or self.cmp is None:
            return
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        tracked = [self.rows[i.row()] for i in old]
        self.rows.sort(key=keys[column], reverse=order == Qt.DescendingOrder)
        position = {id(r): n for n, r in enumerate(self.rows)}
        self.changePersistentIndexList(old, [self.index(position[id(r)], i.column()) for i, r in zip(old, tracked)])
        self.layoutChanged.emit()


class ResultsTable(QTableView):
    """The list itself: the name gets the most room, the two folders share the rest."""

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit_columns()

    def fit_columns(self) -> None:
        header = self.horizontalHeader()
        fixed = sum(header.sectionSize(c) for c in (0, 2) if not self.isColumnHidden(c))
        room = max(0, self.viewport().width() - fixed)
        name, folder = int(room * 0.40), int(room * 0.30)
        header.resizeSection(1, name)
        header.resizeSection(3, folder)
        header.resizeSection(4, room - name - folder)


# ═══════════════════════════════════════════════════════════════════════════════ seeing both copies

class PreviewBox(QWidget):
    """A picture scaled to fit, the first lines of a text file, or the file's icon and type."""

    def __init__(self) -> None:
        super().__init__()
        self.setMinimumSize(150, 70)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.mode = "message"
        self.text = ""
        self.image: Optional[QImage] = None
        self.icon: Optional[QIcon] = None
        self.mono = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        self.mono.setPointSizeF(9)

    def set_message(self, text: str) -> None:
        self.mode, self.text = "message", text
        self.update()

    def set_image(self, image: QImage) -> None:
        self.mode, self.image = "image", image
        self.update()

    def set_text(self, text: str) -> None:
        self.mode, self.text = "text", text
        self.update()

    def set_icon(self, icon: QIcon, caption: str) -> None:
        self.mode, self.icon, self.text = "icon", icon, caption
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        painter.fillPath(shape, QColor(WHITE if self.mode == "text" else PREVIEW_BG))
        painter.setPen(QColor(LINE))
        painter.drawPath(shape)
        painter.setClipPath(shape)
        inner = self.rect().adjusted(8, 8, -8, -8)
        if self.mode == "image" and self.image is not None:
            dpr = self.devicePixelRatioF()
            size = self.image.size().scaled(inner.size() * dpr, Qt.KeepAspectRatio)
            if size.width() > self.image.width():   # never blow a small picture up
                size = self.image.size()
            w, h = size.width() / dpr, size.height() / dpr
            target = QRectF(inner.x() + (inner.width() - w) / 2, inner.y() + (inner.height() - h) / 2, w, h)
            painter.drawImage(target, self.image)
        elif self.mode == "text":
            painter.setFont(self.mono)
            painter.setPen(QColor(INK))
            painter.drawText(inner, Qt.AlignLeft | Qt.AlignTop, self.text)
        elif self.mode == "icon" and self.icon is not None:
            pm = self.icon.pixmap(48, 48)
            caption_h = self.fontMetrics().height() + 6
            top = inner.y() + (inner.height() - 48 - caption_h) / 2
            painter.drawPixmap(QRect(int(inner.x() + (inner.width() - 48) / 2), int(top), 48, 48), pm)
            painter.setPen(QColor(INK2))
            painter.drawText(QRect(inner.x(), int(top) + 54, inner.width(), caption_h), Qt.AlignHCenter | Qt.AlignTop,
                             self.fontMetrics().elidedText(self.text, Qt.ElideRight, inner.width()))
        else:
            painter.setPen(QColor(INK3))
            painter.drawText(inner, Qt.AlignCenter | Qt.TextWordWrap, self.text)
        painter.end()


class CopyCard(QWidget):
    """One copy of a file: what it looks like and where it is."""

    def __init__(self, side: int) -> None:
        super().__init__()
        self.side = side
        self.file: Optional[FileInfo] = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(badge(side, 20))
        head.addWidget(label(f"In Folder {'AB'[side]}", "small"), 1)
        lay.addLayout(head)
        self.box = PreviewBox()
        lay.addWidget(self.box, 1)
        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        self.name = ElidedLabel(name="strong")
        name_row.addWidget(self.name, 1)
        self.rename_btn = QPushButton("Rename\u2026")   # only for files that just share a name
        self.rename_btn.setObjectName("mini")
        self.rename_btn.setToolTip("Give this file a new name, so the two are easy to tell apart")
        self.rename_btn.hide()
        name_row.addWidget(self.rename_btn)
        lay.addLayout(name_row)
        self.where = ElidedLabel(name="muted")
        self.meta = ElidedLabel(name="muted")
        self.more = label("", "muted")
        self.more.hide()
        for w in (self.where, self.meta, self.more):
            lay.addWidget(w)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.open_btn = QPushButton("Open")
        self.show_btn = QPushButton("Show in folder")
        for b in (self.open_btn, self.show_btn):
            b.setObjectName("mini")
            buttons.addWidget(b)
        buttons.addStretch(1)
        self.open_btn.clicked.connect(lambda: self.file is not None and open_file(self.file.path))
        self.show_btn.clicked.connect(lambda: self.file is not None and show_in_folder(self.file.path))
        lay.addLayout(buttons)

    def show_file(self, cmp: Comparison, copies: list[FileInfo]) -> None:
        f = copies[0]
        self.file = f
        self.name.set_text(os.path.basename(f.path))
        self.where.set_text(cmp.folder_label(f))
        self.meta.set_text(f"{human_size(f.size)}  ·  {when(f.mtime)}")
        self.meta.setToolTip(f"{f.size:,} bytes, last modified {when(f.mtime)}")
        others = copies[1:]
        self.more.setVisible(bool(others))
        if others:
            self.more.setText(f"+{plural(len(others), 'more copy', 'more copies')} in this folder")
            self.more.setToolTip("\n".join(o.path for o in others))
        program = extension(f.path) in PROGRAM_EXTS
        self.open_btn.setEnabled(not program)
        self.open_btn.setToolTip("Programs and scripts aren't started from here. Use Show in folder."
                                 if program else "Open it with its usual app")


class Verdict(QFrame):
    """Green "Same content" or red "Different content", always with an icon and words."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("verdict")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)
        self.icon = QLabel()
        lay.addWidget(self.icon, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title = label("", "verdictTitle")
        self.text = label("", "", wrap=True)
        col.addWidget(self.title)
        col.addWidget(self.text)
        lay.addLayout(col, 1)

    def set(self, same: bool, names_differ: bool) -> None:
        color = GREEN if same else RED
        self.setProperty("kind", "same" if same else "different")
        repolish(self)
        self.icon.setPixmap(icon_pixmap("same" if same else "differ", color, 22))
        self.title.setText("Same content" if same else "Different content")
        self.title.setStyleSheet(f"color: {color};")
        if same:
            self.text.setText(("The names are different, but every byte is identical. " if names_differ
                               else "Every byte is identical. ") + "Deleting one copy loses nothing.")
        else:
            self.text.setText("Only the name is the same. These are two different files, and Reclaim keeps both.")


class PreviewPanel(QWidget):
    """The selected file in Folder A next to its copy (or namesake) in Folder B, with a verdict on top."""
    rename_requested = Signal(object)   # the FileInfo to rename

    def __init__(self, previews: Previews) -> None:
        super().__init__()
        self.previews = previews
        previews.ready.connect(self.preview_ready)
        self.setMinimumWidth(420)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.hint = label("", "empty", wrap=True)
        self.hint.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.hint, 1)
        self.content = QWidget()
        c = QVBoxLayout(self.content)
        c.setContentsMargins(0, 0, 0, 0)
        c.setSpacing(10)
        self.verdict = Verdict()
        c.addWidget(self.verdict)
        pair = QHBoxLayout()
        pair.setSpacing(6)
        self.cards = [CopyCard(0), CopyCard(1)]
        for card in self.cards:
            card.rename_btn.clicked.connect(
                lambda _=False, card=card: card.file is not None and self.rename_requested.emit(card.file))
        self.sign = QLabel()
        self.sign.setAlignment(Qt.AlignCenter)
        self.sign.setFixedWidth(26)
        pair.addWidget(self.cards[0], 1)
        pair.addWidget(self.sign)
        pair.addWidget(self.cards[1], 1)
        c.addLayout(pair, 1)
        lay.addWidget(self.content, 1)
        self.clear()

    def clear(self, text: str = "") -> None:
        self.content.hide()
        self.hint.setText(text or "Click a file in the list to see both copies side by side.")
        self.hint.show()
        for c in self.cards:
            c.file = None

    def show_row(self, cmp: Comparison, row: list[FileInfo], same: bool) -> None:
        a = [f for f in row if f.side == 0]
        b = [f for f in row if f.side == 1]
        names = {os.path.basename(a[0].path).lower(), os.path.basename(b[0].path).lower()}
        self.verdict.set(same, names_differ=len(names) > 1)
        self.sign.setText("=" if same else "≠")
        self.sign.setStyleSheet(f"color: {GREEN if same else RED}; font-size: 20pt; font-weight: 700;")
        for c, copies in zip(self.cards, (a, b)):
            c.show_file(cmp, copies)
            c.rename_btn.setVisible(not same)
            self.fill(c)
            self.previews.request(c.file)
        self.hint.hide()
        self.content.show()

    def fill(self, c: CopyCard) -> None:
        got = self.previews.get(c.file)
        if got is None:
            c.box.set_message("Loading the preview…")
            return
        kind, payload = got
        if kind == "image":
            c.box.set_image(payload)
        elif kind == "text":
            c.box.set_text(payload)
        else:
            c.box.set_icon(system_icon(c.file.path), file_type(c.file.path))

    def preview_ready(self, path: str) -> None:
        for c in self.cards:
            if c.file is not None and c.file.path == path:
                self.fill(c)


# ═══════════════════════════════════════════════════════════════════════════════ the history panel

class HistoryPanel(QFrame):
    """The side panel: what Reclaim did, in plain words, grouped by day. Links show the files or open places."""
    closed = Signal()
    KIND_ICON = {"compare": "compare", "delete": "trash", "merge": "merge", "rename": "rename"}

    def __init__(self, history: History, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("drawer")
        self.history = history
        self.open_entries: set[float] = set()   # entries whose file list is shown
        self.setFixedWidth(400)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(28)
        shadow.setOffset(-4, 4)
        shadow.setColor(QColor(27, 44, 72, 70))
        self.setGraphicsEffect(shadow)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 12, 12)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.addWidget(label("History", "heading"), 1)
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.setObjectName("mini")
        self.clear_btn.setToolTip("Empty this list. Your files are not changed.")
        self.clear_btn.clicked.connect(self.ask_clear)
        close = QPushButton("Close")
        close.setObjectName("mini")
        close.clicked.connect(self.closed.emit)
        top.addWidget(self.clear_btn)
        top.addWidget(close)
        lay.addLayout(top)
        lay.addWidget(label("What Reclaim has done on this computer, newest first.", "muted", wrap=True))
        self.view = QTextBrowser()
        self.view.setObjectName("historyList")
        self.view.setOpenLinks(False)
        self.view.anchorClicked.connect(self.link)
        doc = self.view.document()
        doc.setDocumentMargin(2)
        doc.setDefaultStyleSheet(f"a {{ color: {BLUE}; text-decoration: none; font-weight: 600; }}")
        for kind, name in self.KIND_ICON.items():
            doc.addResource(QTextDocument.ImageResource, QUrl(f"icon:{kind}"),
                            icon_pixmap(name, INK, 40).toImage())
        lay.addWidget(self.view, 1)
        self.hide()

    def entry_html(self, i: int, e: dict) -> str:
        esc = html.escape
        lines = "".join(f'<br><span style="color:{INK2}">{esc(t)}</span>' for t in e.get("lines", []))
        problems = e.get("problems", [])
        if problems:
            n = len(problems)
            lines += (f'<br><span style="color:{RED}">{plural(n, "file")} {"was" if n == 1 else "were"} '
                      "left alone.</span>")
        links = []
        files = e.get("files", [])
        if files or problems:
            shown = e["time"] in self.open_entries
            count = len(files) + e.get("more", 0)
            what = plural(count, "file") if files else plural(len(problems), "file") + " left alone"
            links.append(f'<a href="files:{i}">{"Hide" if shown else "Show"} the {what}</a>')
        if e.get("action") == "bin" and files:
            links.append(f'<a href="bin:{i}">Open the {BIN}</a>')
        if e.get("action") == "folder" and e.get("folder"):
            links.append(f'<a href="folder:{i}">Open the folder</a>')
        if links:
            lines += "<br>" + " &nbsp;&nbsp; ".join(links)
        if e["time"] in self.open_entries:
            names = [esc(p) for p in files]
            if e.get("more"):
                names.append(f"\u2026 and {e['more']:,} more")
            names += [esc(p).replace("\n    ", " \u2014 ") for p in problems]
            lines += (f'<div style="color:{INK2}; font-size:8.5pt; margin-top:6px">' + "<br>".join(names) + "</div>")
        when = time.strftime("%H:%M", time.localtime(e["time"]))
        kind = e.get("kind") if e.get("kind") in self.KIND_ICON else "compare"
        return (f'<table width="100%" cellspacing="0" cellpadding="10" border="0" bgcolor="{WHITE}" '
                f'style="margin-bottom:8px">'
                f'<tr><td width="30" valign="top"><img src="icon:{kind}" width="20" height="20"></td>'
                f'<td valign="top"><b>{esc(e["title"])}</b> <span style="color:{INK3}">&nbsp;{when}</span>'
                f'{lines}</td></tr></table>')

    def rebuild(self) -> None:
        scroll = self.view.verticalScrollBar().value()
        entries = self.history.entries
        self.clear_btn.setEnabled(bool(entries))
        if not entries:
            body = (f'<p style="color:{INK2}">Nothing yet. Every compare, delete, merge and rename '
                    "will be listed here.</p>")
        else:
            parts, day = [], None
            for i, e in enumerate(entries):
                d = day_label(e["time"])
                if d != day:
                    parts.append(f'<p style="color:{INK2}; font-weight:600; margin-top:10px; '
                                 f'margin-bottom:6px">{d}</p>')
                    day = d
                parts.append(self.entry_html(i, e))
            body = "".join(parts)
        self.view.setHtml(body)
        self.view.verticalScrollBar().setValue(scroll)

    def link(self, url: QUrl) -> None:
        kind, _, number = url.toString().partition(":")
        try:
            e = self.history.entries[int(number)]
        except (ValueError, IndexError):
            return
        if kind == "files":
            self.open_entries ^= {e["time"]}
            self.rebuild()
        elif kind == "bin":
            open_bin()
        elif kind == "folder" and os.path.isdir(e.get("folder", "")):
            open_folder(e["folder"])

    def ask_clear(self) -> None:
        answer = QMessageBox.question(self, APP_NAME, "Clear the history? This only empties the list. "
                                                      "No files are changed.")
        if answer == QMessageBox.Yes:
            self.history.clear()
            self.open_entries.clear()
            self.rebuild()


# ═══════════════════════════════════════════════════════════════════════════════ the two option dialogs

class Choice(QFrame):
    """One answer in a dialog. Clicking anywhere on it picks it."""

    def __init__(self, title: str, side: Optional[int] = None) -> None:
        super().__init__()
        self.setObjectName("choice")
        self.setCursor(Qt.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.radio = QRadioButton()
        self.radio.toggled.connect(self.restyle)
        top.addWidget(self.radio)
        if side is not None:
            top.addWidget(badge(side, 22))
        top.addWidget(label(title, "strong"), 1)
        lay.addLayout(top)
        self.lines = QVBoxLayout()
        self.lines.setContentsMargins(28, 0, 0, 0)
        self.lines.setSpacing(3)
        lay.addLayout(self.lines)

    def add(self, item) -> None:
        if isinstance(item, str):
            self.lines.addWidget(label(item, "muted", wrap=True))
        elif isinstance(item, QWidget):
            self.lines.addWidget(item)
        else:
            self.lines.addLayout(item)

    def mousePressEvent(self, event) -> None:
        if self.isEnabled():
            self.radio.setChecked(True)
        super().mousePressEvent(event)

    def restyle(self, on: bool) -> None:
        self.setProperty("selected", on)
        repolish(self)


class Dialog(QDialog):
    def __init__(self, parent: QWidget, title: str, intro: str) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(580)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 22, 26, 22)
        lay.setSpacing(12)
        lay.addWidget(label(title, "heading"))
        lay.addWidget(label(intro, "muted", wrap=True))
        lay.addSpacing(4)
        self.body = QVBoxLayout()
        self.body.setSpacing(10)
        lay.addLayout(self.body)
        self.note = label("", "problem", wrap=True)
        self.note.hide()
        lay.addWidget(self.note)
        lay.addSpacing(6)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(self.reject)
        self.ok = QPushButton("OK")
        self.ok.setObjectName("primary")
        self.ok.setDefault(True)
        self.ok.clicked.connect(self.accept)
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.ok)
        lay.addLayout(buttons)


def size_of(files: list[FileInfo]) -> int:
    return sum(f.size for f in files)


class DeleteDialog(Dialog):
    def __init__(self, parent: QWidget, cmp: Comparison) -> None:
        unticked = len(cmp.kept_both)
        intro = (f"Keep one copy of each ticked file. The other copies go to the {BIN}, "
                 "so you can still get them back.")
        if unticked:
            intro += f" {plural(unticked, 'unticked file')} {'keeps' if unticked == 1 else 'keep'} both copies."
        super().__init__(parent, "Delete duplicates", intro)
        self.cmp = cmp
        self.body.addWidget(label("Which copies should stay?", "strong"))
        self.group = QButtonGroup(self)
        for keep in (0, 1):
            files = cmp.to_delete(keep)
            choice = Choice(f"Keep the copies in Folder {'AB'[keep]}", keep)
            choice.add(PathLabel(cmp.roots[keep]))
            goes = "goes" if len(files) == 1 else "go"
            choice.add(f"{plural(len(files), 'copy', 'copies')} ({human_size(size_of(files))}) {goes} "
                       f"from Folder {'AB'[1 - keep]} to the {BIN}.")
            self.group.addButton(choice.radio, keep)
            self.body.addWidget(choice)
        self.group.idToggled.connect(lambda *_: self.refresh())
        self.group.button(0).setChecked(True)
        self.refresh()

    def keep(self) -> int:
        return self.group.checkedId()

    def refresh(self) -> None:
        n = len(self.cmp.to_delete(self.keep()))
        self.ok.setText(f"Move {plural(n, 'copy', 'copies')} to the {BIN}")
        self.ok.setEnabled(n > 0)


class MergeDialog(Dialog):
    NEW = 2

    def __init__(self, parent: QWidget, cmp: Comparison) -> None:
        super().__init__(parent, "Merge",
                         "Put everything from both folders in one place. Identical files are copied only once. "
                         "Nothing is deleted, and no file is replaced.")
        self.cmp = cmp
        self.new_folder = ""
        self.body.addWidget(label("Where should everything go?", "strong"))
        self.group = QButtonGroup(self)
        for into in (0, 1):
            other = "AB"[1 - into]
            files = cmp.to_copy(into)
            choice = Choice(f"Into Folder {'AB'[into]}", into)
            choice.add(PathLabel(cmp.roots[into]))
            if files:
                choice.add(f"Adds {plural(len(files), 'file')} ({human_size(size_of(files))}) from Folder {other} "
                           "that it doesn't have yet.")
            else:
                choice.add(f"It already has everything that's in Folder {other}.")
                choice.setEnabled(False)
            self.group.addButton(choice.radio, into)
            self.body.addWidget(choice)
        choice = Choice("Into a new folder")
        row = QHBoxLayout()
        row.setSpacing(10)
        self.new_path = PathLabel()
        row.addWidget(self.new_path, 1)
        pick = QPushButton("Choose…")
        pick.clicked.connect(self.choose_folder)
        row.addWidget(pick)
        choice.add(row)
        files = cmp.to_copy(None)
        choice.add(f"Copies {plural(len(files), 'file')} ({human_size(size_of(files))}): one copy of everything.")
        self.group.addButton(choice.radio, self.NEW)
        self.body.addWidget(choice)
        self.group.idToggled.connect(lambda *_: self.refresh())
        for button in self.group.buttons():
            if button.parent().isEnabled():
                button.setChecked(True)
                break
        self.refresh()

    def choose_folder(self) -> None:
        start = self.new_folder or os.path.dirname(self.cmp.roots[0])
        path = QFileDialog.getExistingDirectory(self, "Choose or make a folder for everything", start)
        if path:
            self.new_folder = os.path.normpath(path)
            self.new_path.set_path(self.new_folder)
            self.group.button(self.NEW).setChecked(True)
        self.refresh()

    def target(self) -> tuple[str, list[FileInfo], str]:
        """Where to merge, what to copy there, and what to call that place."""
        into = self.group.checkedId()
        if into == self.NEW:
            return self.new_folder, self.cmp.to_copy(None), "the new folder"
        return self.cmp.roots[into], self.cmp.to_copy(into), f"Folder {'AB'[into]}"

    def refresh(self) -> None:
        dest, files, name = self.target()
        problem = destination_problem(dest, self.cmp.roots) if dest and self.group.checkedId() == self.NEW else ""
        if dest and not problem:
            try:
                free = shutil.disk_usage(dest).free
            except OSError:
                free = None
            if free is not None and size_of(files) > free - 50 * 1024 * 1024:
                problem = (f"There isn't enough free space there: this needs {human_size(size_of(files))} "
                           f"and the drive has {human_size(free)} free.")
        self.note.setText(problem)
        self.note.setVisible(bool(problem))
        self.ok.setText(f"Copy {plural(len(files), 'file')} into {name}")
        self.ok.setEnabled(bool(dest) and bool(files) and not problem)


class RenameDialog(Dialog):
    """A new name for one file, in the same folder. The ending (.jpg, .pdf) stays as it is."""

    def __init__(self, parent: QWidget, cmp: Comparison, f: FileInfo) -> None:
        super().__init__(parent, "Rename",
                         f"Give this file in Folder {'AB'[f.side]} a new name. It stays in the same folder, "
                         "and nothing inside it changes.")
        self.f = f
        self.stem, self.ext = os.path.splitext(os.path.basename(f.path))
        where = QHBoxLayout()
        where.setSpacing(10)
        where.addWidget(badge(f.side, 22))
        where.addWidget(PathLabel(os.path.dirname(f.path)), 1)
        self.body.addLayout(where)
        self.body.addWidget(label(f"Now called \u201c{self.stem}{self.ext}\u201d", "muted"))
        self.body.addSpacing(4)
        self.body.addWidget(label("New name", "strong"))
        row = QHBoxLayout()
        row.setSpacing(6)
        self.edit = QLineEdit(suggested_stem(f))
        self.edit.setMaxLength(240)
        row.addWidget(self.edit, 1)
        if self.ext:
            row.addWidget(label(self.ext, "strong"))
        self.body.addLayout(row)
        self.ok.setText("Rename")
        self.edit.textChanged.connect(self.check)
        self.edit.selectAll()   # like Windows: typing replaces the name, the ending stays
        self.edit.setFocus()
        self.check()

    def new_name(self) -> str:
        return self.edit.text().strip() + self.ext

    def check(self) -> None:
        problem = name_problem(self.new_name())
        if not problem and self.edit.text().strip() != self.stem:
            target = os.path.join(os.path.dirname(self.f.path), self.new_name())
            if os.path.lexists(fs(target)) and target.lower() != self.f.path.lower():
                problem = "There's already a file with that name in this folder."
        self.note.setText(problem)
        self.note.setVisible(bool(problem))
        self.ok.setEnabled(not problem and self.new_name() != os.path.basename(self.f.path))

    def accept(self) -> None:
        if not self.ok.isEnabled():
            return
        try:
            rename_file(self.f, self.new_name())
        except OSError as e:
            self.note.setText(f"It couldn't be renamed: {why_not(e)}.")
            self.note.show()
            return
        super().accept()


# ═══════════════════════════════════════════════════════════════════════════════ the window

class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(980, 670)
        self.settings = QSettings(APP_NAME, APP_NAME)
        self.cmp: Optional[Comparison] = None
        self.worker: Optional[Worker] = None
        self.message = ""   # shown where the list goes when there is nothing to list
        self.previews = Previews()
        self.history = History(os.path.join(data_folder(), "history.json"))

        page = QWidget()
        page.setObjectName("page")
        self.setCentralWidget(page)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(28, 18, 28, 20)
        lay.setSpacing(12)

        self.head = QWidget()
        head = QHBoxLayout(self.head)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(12)
        logo = QLabel()
        logo.setPixmap(logo_pixmap(36))
        head.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(label(APP_NAME, "title"))
        names.addWidget(label(TAGLINE, "tagline"))
        head.addLayout(names)
        head.addStretch(1)
        self.history_btn = QPushButton("History")   # opens and closes the side panel
        self.history_btn.setObjectName("tab")
        self.history_btn.setCheckable(True)
        self.history_btn.setCursor(Qt.PointingHandCursor)
        self.history_btn.setToolTip("Everything Reclaim has done: compares, deletes, merges and renames")
        self.history_btn.toggled.connect(self.show_history)
        head.addWidget(self.history_btn, 0, Qt.AlignVCenter)
        lay.addWidget(self.head)
        self.drawer = HistoryPanel(self.history, page)
        self.drawer.closed.connect(lambda: self.show_history(False))
        page.installEventFilter(self)
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=lambda: self.show_history(False))

        # 1. the two folders: A on the left and B on the right, like everything below
        box, inner = card((18, 14))
        inner.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(18)
        self.rows = [FolderRow(0), FolderRow(1)]
        row.addWidget(self.rows[0], 1)
        row.addWidget(rule(vertical=True))
        row.addWidget(self.rows[1], 1)
        self.compare_btn = QPushButton("Compare")
        self.compare_btn.setObjectName("primary")
        self.compare_btn.setToolTip("Comparing only reads your files. Nothing changes until you pick Merge or "
                                    "Delete duplicates.")
        self.compare_btn.clicked.connect(self.start_compare)
        row.addWidget(self.compare_btn)
        inner.addLayout(row)
        self.problem = label("", "problem", wrap=True)
        self.problem.hide()
        inner.addWidget(self.problem)
        lay.addWidget(box)

        # progress, while something is running
        self.busy, b = card((18, 14))
        top = QHBoxLayout()
        self.busy_text = label("")
        top.addWidget(self.busy_text, 1)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.clicked.connect(self.stop)
        top.addWidget(self.stop_btn)
        b.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        b.addWidget(self.bar)
        self.busy.hide()
        lay.addWidget(self.busy)

        # 2. what was found: the list on the left, both copies of the selected file on the right
        results, r = card((20, 16))
        self.empty = label("", "empty", wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        r.addWidget(self.empty, 1)
        self.found = QWidget()
        f = QVBoxLayout(self.found)
        f.setContentsMargins(0, 0, 0, 0)
        f.setSpacing(10)
        self.summary = label("", "heading")
        self.details = label("", "muted", wrap=True)
        f.addWidget(self.summary)
        f.addWidget(self.details)
        tabs = QHBoxLayout()
        tabs.setSpacing(8)
        self.tab_same = QPushButton()
        self.tab_diff = QPushButton()
        self.tabs = QButtonGroup(self)
        for i, t in enumerate((self.tab_same, self.tab_diff)):
            t.setObjectName("tab")
            t.setCheckable(True)
            t.setCursor(Qt.PointingHandCursor)
            self.tabs.addButton(t, i)
            tabs.addWidget(t)
        self.tab_same.setToolTip("Files whose contents are exactly the same in both folders, whatever their names")
        self.tab_diff.setToolTip("Files with the same name in both folders but different contents. "
                                 "They are different files, so Reclaim never deletes them.")
        self.tab_same.setChecked(True)
        self.tabs.idClicked.connect(lambda i: self.show_list("same" if i == 0 else "different"))
        tabs.addStretch(1)
        self.notice = label("", "notice")          # "Renamed to ..." with Undo, for a little while
        self.undo_btn = QPushButton("Undo")
        self.undo_btn.setObjectName("mini")
        self.undo_btn.clicked.connect(self.undo_rename)
        tabs.addWidget(self.notice)
        tabs.addWidget(self.undo_btn)
        self.last_rename: Optional[tuple[FileInfo, str]] = None
        self.notice_timer = QTimer(self)
        self.notice_timer.setSingleShot(True)
        self.notice_timer.setInterval(30000)
        self.notice_timer.timeout.connect(self.hide_notice)
        self.hide_notice()
        f.addLayout(tabs)
        split = QHBoxLayout()
        split.setSpacing(16)
        self.model = ResultsModel()
        self.model.ticks_changed.connect(self.refresh)
        self.table = ResultsTable()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.setMinimumWidth(400)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(32)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setMinimumSectionSize(30)
        for column in range(5):
            header.setSectionResizeMode(column, QHeaderView.Fixed)
        header.resizeSection(0, 34)
        header.resizeSection(2, 112)
        header.setSortIndicator(2, Qt.DescendingOrder)   # biggest first; click a heading to sort by it
        self.table.setSortingEnabled(True)
        header.setSortIndicatorShown(False)              # after setSortingEnabled, which turns it back on
        header.sectionClicked.connect(self.header_clicked)
        self.table.selectionModel().currentRowChanged.connect(lambda *_: self.preview_soon.start())
        self.table.doubleClicked.connect(self.open_row)
        split.addWidget(self.table, 11)
        self.preview = PreviewPanel(self.previews)
        self.preview.rename_requested.connect(self.rename)
        split.addWidget(self.preview, 9)
        f.addLayout(split, 1)
        r.addWidget(self.found, 1)
        lay.addWidget(results, 1)
        self.preview_soon = QTimer(self)   # wait a moment while the selection is moving
        self.preview_soon.setSingleShot(True)
        self.preview_soon.setInterval(60)
        self.preview_soon.timeout.connect(self.show_preview)

        # 3. the two options
        options = QHBoxLayout()
        options.setSpacing(14)
        self.merge_btn = OptionButton("merge", "Merge", "Everything in one folder, one copy of each file.")
        self.delete_btn = OptionButton("trash", "Delete duplicates",
                                       f"Keep one copy of each ticked file. The extras go to the {BIN}.")
        self.merge_btn.clicked.connect(self.merge)
        self.delete_btn.clicked.connect(self.delete)
        options.addWidget(self.merge_btn)
        options.addWidget(self.delete_btn)
        lay.addLayout(options)

        for folder_row, key in zip(self.rows, ("folder_a", "folder_b")):
            saved = self.settings.value(key, "")
            if isinstance(saved, str) and saved and os.path.isdir(saved):
                folder_row.set_path(saved)
            folder_row.changed.connect(self.folders_changed)
        geometry = self.settings.value("geometry")
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)
        self.paint_history_btn()
        self.refresh()

    # ---------------------------------------------------------------- the history panel
    def show_history(self, on: bool) -> None:
        if self.history_btn.isChecked() != on:
            self.history_btn.setChecked(on)   # comes back here through toggled
            return
        self.paint_history_btn()
        if on:
            self.drawer.rebuild()
            self.place_drawer()
            self.drawer.show()
            self.drawer.raise_()
        else:
            self.drawer.hide()

    def paint_history_btn(self) -> None:
        self.history_btn.setIcon(QIcon(icon_pixmap("history", WHITE if self.history_btn.isChecked() else INK2, 18)))

    def place_drawer(self) -> None:
        page = self.centralWidget()
        top = self.head.geometry().bottom() + 10
        self.drawer.setGeometry(page.width() - self.drawer.width() - 16, top, self.drawer.width(),
                                page.height() - top - 16)

    def eventFilter(self, obj, event) -> bool:
        if obj is self.centralWidget() and event.type() == QEvent.Resize and self.drawer.isVisible():
            self.place_drawer()
        return super().eventFilter(obj, event)

    def note(self, *args, **kwargs) -> None:
        """Add a line to the history, and show it if the panel is open."""
        self.history.add(*args, **kwargs)
        if self.drawer.isVisible():
            self.drawer.rebuild()

    # ---------------------------------------------------------------- state
    def refresh(self) -> None:
        busy = self.worker is not None
        a, b = self.rows[0].path, self.rows[1].path
        problem = folder_problem(a, b) if a and b else ""
        self.problem.setText(problem)
        self.problem.setVisible(bool(problem))
        for folder_row in self.rows:
            folder_row.setEnabled(not busy)
        self.compare_btn.setEnabled(not busy and bool(a and b) and not problem)
        self.busy.setVisible(busy)
        cmp = self.cmp
        self.found.setEnabled(not busy)   # no ticking or renaming while files are being changed
        self.merge_btn.setEnabled(not busy and cmp is not None)
        self.delete_btn.setEnabled(not busy and cmp is not None and bool(cmp.to_delete(0)))
        if cmp is None:
            self.found.hide()
            if busy:
                text = "Working…"
            else:
                text = self.message or ("Choose two folders, then press Compare.\n"
                                        "Comparing only reads your files. Nothing changes until you pick "
                                        "Merge or Delete duplicates.")
            self.empty.setText(text)
            self.empty.show()
            return
        self.empty.hide()
        self.found.show()
        n, m = len(cmp.groups), len(cmp.different)
        self.summary.setText(f"{plural(n, 'file')} {'is' if n == 1 else 'are'} in both folders" if n
                             else "No files are in both folders")
        parts = [f"Compared {plural(cmp.count(0), 'file')} in Folder A with {plural(cmp.count(1), 'file')} "
                 "in Folder B."]
        if n:
            freed = max(size_of(cmp.to_delete(0)), size_of(cmp.to_delete(1)))
            ticked = n - len(cmp.kept_both)
            if cmp.kept_both:
                parts.append(f"Deleting the duplicates of the {plural(ticked, 'ticked file')} frees up to "
                             f"{human_size(freed)}.")
            else:
                parts.append(f"Deleting the duplicates frees up to {human_size(freed)}.")
        if cmp.unreadable:
            parts.append(f"{plural(cmp.unreadable, 'file or folder', 'files or folders')} couldn't be read "
                         f"and {'was' if cmp.unreadable == 1 else 'were'} left out.")
        if cmp.online:
            parts.append(f"{plural(cmp.online, 'file')} only in the cloud (not downloaded to this computer) "
                         f"{'was' if cmp.online == 1 else 'were'} left out.")
        self.details.setText(" ".join(parts))
        self.tab_same.setText(f"Identical  ({n:,})")
        self.tab_diff.setText(f"Same name, different content  ({m:,})")
        self.tab_diff.setEnabled(bool(m) or self.model.mode == "different")

    def folders_changed(self) -> None:
        if self.cmp is not None or self.message:
            self.set_results(None)
            self.message = ""
        self.refresh()

    def set_results(self, cmp: Optional[Comparison]) -> None:
        self.cmp = cmp
        self.previews.forget()
        self.hide_notice()
        mode = "same"
        if cmp is not None and not cmp.groups and cmp.different:
            mode = "different"   # nothing identical: open the list that has something in it
        (self.tab_same if mode == "same" else self.tab_diff).setChecked(True)
        self.show_list(mode)

    def show_list(self, mode: str, row: int = 0) -> None:
        self.model.load(self.cmp, mode)
        self.table.setColumnHidden(0, mode != "same")
        self.table.horizontalHeader().resizeSection(2, 112 if mode == "same" else 150)   # room for two sizes
        self.table.fit_columns()
        if self.cmp is not None:
            header = self.table.horizontalHeader()
            self.model.sort(header.sortIndicatorSection(), header.sortIndicatorOrder())
        if self.model.rowCount():
            self.table.selectRow(max(0, min(row, self.model.rowCount() - 1)))
        self.show_preview()
        self.refresh()

    # ---------------------------------------------------------------- renaming a file that only shares a name
    def rename(self, f: FileInfo) -> None:
        if self.cmp is None or self.worker is not None:
            return
        self.previews.forget()   # let go of a video that might hold the file open
        old = f.path
        if not RenameDialog(self, self.cmp, f).exec():
            self.show_preview()
            return
        self.last_rename = (f, old)
        self.note("rename", f"Renamed \u201c{os.path.basename(old)}\u201d to \u201c{os.path.basename(f.path)}\u201d",
                  [f"In {os.path.dirname(f.path)}"])
        self.after_rename(f"Renamed to \u201c{os.path.basename(f.path)}\u201d.", undo=True)

    def undo_rename(self) -> None:
        if self.last_rename is None or self.cmp is None or self.worker is not None:
            return
        f, old = self.last_rename
        new = f.path
        self.previews.forget()
        try:
            rename_file(f, os.path.basename(old))
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"It couldn't get its old name back: {why_not(e)}.")
            return
        self.last_rename = None
        self.note("rename", f"Changed \u201c{os.path.basename(new)}\u201d back to \u201c{os.path.basename(old)}\u201d",
                  [f"In {os.path.dirname(old)}"])
        self.after_rename(f"Changed back to \u201c{os.path.basename(old)}\u201d.", undo=False)

    def after_rename(self, text: str, undo: bool) -> None:
        """A name changed: the pair may no longer share a name, so work out that list again."""
        self.cmp.different = self.cmp.same_name_different_content()
        self.show_list(self.model.mode, row=self.table.currentIndex().row())
        self.notice.setText(text)
        self.notice.show()
        self.undo_btn.setVisible(undo)
        self.notice_timer.start()

    def hide_notice(self) -> None:
        self.notice.hide()
        self.undo_btn.hide()
        if self.notice_timer.isActive():
            self.notice_timer.stop()

    def show_preview(self) -> None:
        index = self.table.currentIndex()
        if self.cmp is None or not index.isValid() or index.row() >= len(self.model.rows):
            if self.model.mode == "same":
                text = "No file is in both folders." if self.cmp is not None and not self.cmp.groups else ""
            else:
                text = "No file shares its name with a different file in the other folder."
            self.preview.clear(text if self.cmp is not None and not self.model.rows else "")
            return
        self.preview.show_row(self.cmp, self.model.rows[index.row()], same=self.model.mode == "same")

    def header_clicked(self, section: int) -> None:
        if section == 0 and self.cmp is not None and self.model.mode == "same":
            self.model.set_all(bool(self.cmp.kept_both))   # tick all if any is unticked, otherwise untick all

    # ---------------------------------------------------------------- running things
    def start(self, job, on_done: Callable[[object], None], first: str) -> None:
        worker = Worker(job)
        worker.progress.connect(self.show_progress)
        worker.done.connect(lambda result: self.finished(on_done, result))
        worker.crashed.connect(self.crashed)
        self.worker = worker
        self.stop_btn.setEnabled(True)
        self.show_progress(first, -1)
        self.refresh()
        worker.start()

    def show_progress(self, text: str, fraction: float) -> None:
        if self.worker is not None and self.worker.cancel.is_set():
            return
        self.busy_text.setText(text)
        if fraction < 0:
            self.bar.setRange(0, 0)
        else:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(min(1.0, fraction) * 1000))

    def stop(self) -> None:
        if self.worker is not None:
            self.worker.cancel.set()
            self.stop_btn.setEnabled(False)
            self.busy_text.setText("Stopping after the current file…")

    def finished(self, on_done: Callable[[object], None], result: object) -> None:
        worker, self.worker = self.worker, None
        if worker is not None:
            worker.wait()
        on_done(result)

    def crashed(self, details: str) -> None:
        worker, self.worker = self.worker, None
        if worker is not None:
            worker.wait()
        self.set_results(None)
        self.message = "Something went wrong, so Reclaim stopped. Press Compare to start again."
        self.refresh()
        box = QMessageBox(QMessageBox.Critical, APP_NAME, "Something went wrong, so Reclaim stopped.", parent=self)
        box.setInformativeText("Anything finished before this point is complete. "
                               "Show Details has the technical description of the problem.")
        box.setDetailedText(details)
        box.exec()

    # ---------------------------------------------------------------- compare
    def start_compare(self) -> None:
        a, b = self.rows[0].path, self.rows[1].path
        self.settings.setValue("folder_a", a)
        self.settings.setValue("folder_b", b)
        self.set_results(None)
        self.message = ""
        self.start(lambda report, cancel: compare(a, b, report, cancel), self.compared, "Getting started…")

    def compared(self, cmp: Optional[Comparison]) -> None:
        self.message = "" if cmp else "Stopped. Press Compare to start again."
        self.set_results(cmp)
        if cmp is not None:
            n, m = len(cmp.groups), len(cmp.different)
            lines = [f"{plural(n, 'file')} {'is' if n == 1 else 'are'} in both folders." if n
                     else "No files are in both folders."]
            if m:
                lines.append(f"{plural(m, 'file')} only {'shares' if m == 1 else 'share'} a name "
                             "with a different file.")
            if n:
                freed = max(size_of(cmp.to_delete(0)), size_of(cmp.to_delete(1)))
                lines.append(f"Deleting the duplicates could free up to {human_size(freed)}.")
            na, nb = two_names(*cmp.roots)
            self.note("compare", f"Compared {na} with {nb}", lines)

    def open_row(self, index: QModelIndex) -> None:
        row = self.model.rows[index.row()]
        side = 1 if index.column() == 4 else 0
        show_in_folder(next(f for f in row if f.side == side).path)

    # ---------------------------------------------------------------- the two options
    def delete(self) -> None:
        if self.cmp is None:
            return
        dialog = DeleteDialog(self, self.cmp)
        if not dialog.exec():
            return
        cmp, keep = self.cmp, dialog.keep()
        self.previews.forget()   # let go of any video being previewed
        side = 1 - keep
        before = sum(f.size for f in cmp.files if f.side == side)
        names = two_names(*cmp.roots)
        about = {"from": f"Folder {'AB'[side]} ({names[side]})", "kept": f"Folder {'AB'[keep]} ({names[keep]})",
                 "short": f"Folder {'AB'[side]}", "before": before}
        self.start(lambda report, cancel: run_delete(cmp, keep, report, cancel),
                   lambda out: self.operation_done(out, "delete", f"Folder {'AB'[side]}", about),
                   "Getting ready\u2026")

    def merge(self) -> None:
        if self.cmp is None:
            return
        dialog = MergeDialog(self, self.cmp)
        if not dialog.exec():
            return
        cmp = self.cmp
        dest, files, name = dialog.target()
        self.previews.forget()
        about = {"into": folder_name(dest)}
        self.start(lambda report, cancel: run_merge(cmp, files, dest, report, cancel),
                   lambda out: self.operation_done(out, "merge", name, about), "Getting ready\u2026")

    def operation_done(self, out: Optional[Outcome], kind: str, name: str, about: Optional[dict] = None) -> None:
        out = out or Outcome(stopped=True)
        self.set_results(None)
        self.record(out, kind, about or {})
        self.show_history(True)   # what just happened, at the top of the list
        if kind == "delete":
            head = f"Moved {plural(out.count, 'file')} ({human_size(out.size)}) from {name} to the {BIN}."
            if out.count:
                head += f" Empty the {BIN} to get the space back."
        else:
            head = f"Copied {plural(out.count, 'file')} ({human_size(out.size)}) into {name}."
            if out.count:
                head += " Every copy was checked against its original."
        if out.stopped:
            head = "Stopped. " + head
        self.message = head + "\n\nPress Compare to see the two folders as they are now."
        self.refresh()
        notes = [out.fatal] if out.fatal else []
        if out.problems:
            n = len(out.problems)
            notes.append(f"{plural(n, 'file')} {'was' if n == 1 else 'were'} left alone. "
                         "Show Details lists them and says why.")
        icon = QMessageBox.Warning if notes else QMessageBox.Information
        box = QMessageBox(icon, APP_NAME, head, parent=self)
        if notes:
            box.setInformativeText("\n\n".join(notes))
        if out.problems:
            box.setDetailedText("\n".join(out.problems))
        open_btn = box.addButton("Open the folder", QMessageBox.ActionRole) if kind == "merge" and out.count else None
        box.addButton(QMessageBox.Ok)
        box.exec()
        if open_btn is not None and box.clickedButton() is open_btn:
            open_folder(out.where)

    def record(self, out: Outcome, kind: str, about: dict) -> None:
        lines = []
        if kind == "delete":
            title = f"Moved {plural(out.count, 'copy', 'copies')} to the {BIN}"
            src, kept, before = about.get("from", "?"), about.get("kept", "?"), about.get("before", 0)
            lines.append(f"From {src}. The copies in {kept} stayed.")
            if out.count:
                lines.append(f"{about.get('short', src)} went from {human_size(before)} to "
                             f"{human_size(max(0, before - out.size))}. "
                             f"Empty the {BIN} to get the {human_size(out.size)} back.")
            action, folder = "bin", ""
        else:
            title = f"Copied {plural(out.count, 'file')} into {about.get('into', '?')}"
            if out.count:
                lines.append(f"{human_size(out.size)}. Every copy was checked against its original. "
                             "Nothing was deleted.")
            action, folder = "folder", out.where
        if out.stopped:
            lines.append("Stopped before the end.")
        if out.fatal:
            lines.append(out.fatal)
        self.note(kind, title, lines, out.files, out.problems, action, folder)

    # ---------------------------------------------------------------- closing
    def closeEvent(self, event) -> None:
        if self.worker is not None:
            answer = QMessageBox.question(self, APP_NAME, "Reclaim is still working. Stop and close?")
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            self.worker.cancel.set()
            self.worker.wait(20000)
        self.previews.forget()
        self.settings.setValue("geometry", self.saveGeometry())
        super().closeEvent(event)


def show_crash(kind, value, tb) -> None:
    details = "".join(traceback.format_exception(kind, value, tb))
    sys.stderr.write(details)
    if QApplication.instance() is not None:
        box = QMessageBox(QMessageBox.Critical, APP_NAME, "Something went wrong.")
        box.setInformativeText("Reclaim stopped what it was doing. Show Details has the technical description.")
        box.setDetailedText(details)
        box.exec()


def main() -> None:
    if os.name == "nt":   # show Reclaim's own icon in the taskbar, not Python's
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Reclaim.App")
        except (AttributeError, OSError):
            pass
    QLoggingCategory.setFilterRules("qt.multimedia*=false")   # video previews are quiet about odd files
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)
    app.setStyle("Fusion")
    app.setPalette(light_palette())
    font = app.font()
    font.setPointSizeF(10)
    app.setFont(font)
    app.setStyleSheet(QSS)
    app.setWindowIcon(QIcon(logo_pixmap(256)))
    sys.excepthook = show_crash
    window = MainWindow()
    if window.settings.value("geometry") is None:
        screen = app.primaryScreen().availableGeometry()
        window.resize(min(1200, screen.width() - 60), min(880, screen.height() - 50))
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
