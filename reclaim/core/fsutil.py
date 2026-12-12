"""Filesystem helpers shared by the engine: paths, overlap checks, formatting, categories."""
from __future__ import annotations

import os
import sys
import time
from typing import Optional

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

PART_SUFFIX = ".rclm-part"  # partial transfers are written under this suffix and renamed when verified

# Windows file attribute bits (st_file_attributes)
ATTR_HIDDEN = 0x2
ATTR_SYSTEM = 0x4
ATTR_REPARSE = 0x400
ATTR_OFFLINE = 0x1000
ATTR_RECALL_ON_OPEN = 0x40000
ATTR_RECALL_ON_DATA_ACCESS = 0x400000
ATTR_CLOUD_ONLY = ATTR_OFFLINE | ATTR_RECALL_ON_OPEN | ATTR_RECALL_ON_DATA_ACCESS


# --------------------------------------------------------------------------- paths
def fs_path(p: str) -> str:
    """Path to hand to OS calls. On Windows, long paths get the \\\\?\\ prefix."""
    if not IS_WIN or p.startswith("\\\\?\\"):
        return p
    p = os.path.abspath(p)
    if len(p) < 240:
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def norm_key(p: str) -> str:
    """Case/separator-normalised absolute path, used as a dictionary key."""
    return os.path.normcase(os.path.abspath(p))


def _canon(p: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(p)))


def is_same_or_within(child: str, parent: str) -> bool:
    """True when child is parent itself or lives inside it (symlinks resolved)."""
    c, p = _canon(child), _canon(parent)
    if c == p:
        return True
    try:
        return os.path.commonpath([c, p]) == p
    except ValueError:  # different drives
        return False


def paths_overlap(a: str, b: str) -> bool:
    return is_same_or_within(a, b) or is_same_or_within(b, a)


def split_name(name: str) -> tuple[str, str]:
    """('report', 'pdf') for 'report.PDF'; extension is lower-case and has no dot."""
    stem, ext = os.path.splitext(name)
    return stem, ext[1:].lower()


def rel_unix(path: str, root: str) -> str:
    rel = os.path.relpath(path, root)
    return rel.replace(os.sep, "/")


def root_available(path: str) -> bool:
    """False when the location has gone away (device unplugged, share dropped)."""
    try:
        return os.path.isdir(fs_path(path))
    except OSError:
        return False


# --------------------------------------------------------------------------- formatting
def human_size(n: float) -> str:
    n = float(n or 0)
    if n < 1024:
        return f"{int(n)} B"
    for unit in ("KB", "MB", "GB", "TB", "PB"):
        n /= 1024.0
        if n < 1024 or unit == "PB":
            if n < 10:
                return f"{n:.2f} {unit}"
            if n < 100:
                return f"{n:.1f} {unit}"
            return f"{n:.0f} {unit}"
    return f"{n:.0f} B"


def human_rate(bps: float) -> str:
    return f"{human_size(bps)}/s"


def human_duration(sec: Optional[float]) -> str:
    if sec is None or sec != sec or sec < 0:
        return "—"
    sec = int(round(sec))
    if sec < 60:
        return f"{sec}s"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m}m {s:02d}s"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h {m:02d}m"
    d, h = divmod(h, 24)
    return f"{d}d {h}h"


def human_count(n: int) -> str:
    return f"{int(n):,}"


def plural(n: int, singular: str, many: Optional[str] = None) -> str:
    """'1 file', '2 files', '1,204 files'."""
    return f"{int(n):,} {singular if int(n) == 1 else (many or singular + 's')}"


def human_elapsed(sec: Optional[float]) -> str:
    """For sentences ('finished in …'): a very short time reads as 'under a second' instead of '0s'."""
    if sec is not None and sec == sec and 0 <= sec < 1:
        return "under a second"
    return human_duration(sec)


def fmt_time(ns: int) -> str:
    if not ns:
        return "—"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ns / 1e9))
    except (OverflowError, OSError, ValueError):
        return "—"


# --------------------------------------------------------------------------- file attributes
def creation_ns(st: os.stat_result) -> int:
    """Creation time in ns where the platform reports one, otherwise 0 (shown as a dash)."""
    birth = getattr(st, "st_birthtime_ns", None)
    if birth:
        return int(birth)
    if IS_WIN:
        return int(st.st_ctime_ns)
    birth = getattr(st, "st_birthtime", None)  # macOS
    if birth:
        return int(birth * 1e9)
    return 0


def win_attrs(st: os.stat_result) -> int:
    return getattr(st, "st_file_attributes", 0) if IS_WIN else 0


def is_hidden(name: str, st: os.stat_result) -> bool:
    if IS_WIN:
        return bool(win_attrs(st) & (ATTR_HIDDEN | ATTR_SYSTEM))
    return name.startswith(".")


# --------------------------------------------------------------------------- system folders
WIN_SYSTEM_DIRS = {
    "windows", "program files", "program files (x86)", "programdata", "$recycle.bin",
    "system volume information", "recovery", "$winreagent", "config.msi", "msocache",
    "$windows.~bt", "$windows.~ws", "$sysreset", "documents and settings",
}
POSIX_SYSTEM_DIRS = {
    "/proc", "/sys", "/dev", "/run", "/boot", "/usr", "/bin", "/sbin", "/lib", "/lib32",
    "/lib64", "/etc", "/var", "/snap", "/lost+found",
}
MAC_SYSTEM_DIRS = {
    "/system", "/library", "/applications", "/usr", "/bin", "/sbin", "/private", "/cores",
    "/volumes", "/opt",
}


def is_system_dir(path: str, name: str) -> bool:
    """Operating-system / application folders that a duplicate cleaner should never touch."""
    if IS_WIN:
        parent = os.path.dirname(path.rstrip("\\/"))
        at_drive_root = os.path.splitdrive(parent)[1] in ("", "\\", "/")
        return at_drive_root and name.lower() in WIN_SYSTEM_DIRS
    if IS_MAC:
        return path.lower() in MAC_SYSTEM_DIRS
    return path in POSIX_SYSTEM_DIRS


# --------------------------------------------------------------------------- categories
CATEGORIES = ["Images", "Videos", "Audio", "Documents", "Archives", "Code", "Apps & system", "Other"]

_EXT_TABLE = {
    "Images": "jpg jpeg png gif bmp tif tiff webp heic heif svg ico raw cr2 cr3 nef arw dng orf rw2 psd ai eps avif jfif",
    "Videos": "mp4 mkv avi mov wmv flv webm m4v mpg mpeg 3gp ts m2ts vob mts",
    "Audio": "mp3 wav flac aac ogg m4a wma opus aiff mid midi amr",
    "Documents": "pdf doc docx xls xlsx ppt pptx odt ods odp txt rtf csv md tex epub mobi pages numbers key one pub xps log",
    "Archives": "zip rar 7z tar gz bz2 xz tgz iso img dmg cab zst",
    "Code": "py js ts tsx jsx html htm css json xml yml yaml c cpp h hpp java cs go rs rb php sh bat ps1 sql ipynb kt swift lua r",
    "Apps & system": "exe msi dll sys bin apk app deb rpm jar lnk dat db sqlite ini cfg reg ttf otf woff woff2",
}
EXT_TO_CATEGORY = {ext: cat for cat, exts in _EXT_TABLE.items() for ext in exts.split()}


def category_for_ext(ext: str) -> str:
    return EXT_TO_CATEGORY.get((ext or "").lower(), "Other")
