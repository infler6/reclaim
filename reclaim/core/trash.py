"""Send files to the Recycle Bin / Trash instead of deleting them.

* Windows: SHFileOperationW with FOF_ALLOWUNDO and FOF_WANTNUKEWARNING, so Windows itself warns instead of
  silently deleting when a file cannot be recycled. Only fixed disks are attempted; USB sticks, SD cards and
  network drives have no Recycle Bin, which the app reports up front (`trash_available`).
* Linux: the freedesktop.org Trash specification (home trash, or a per-volume trash on other devices).
* macOS: Finder via osascript.

Setting RECLAIM_TRASH_DIR redirects everything into that folder (used by the tests).
"""
from __future__ import annotations

import os
import stat
import subprocess
import time
from pathlib import Path
from urllib.parse import quote

from .fsutil import IS_MAC, IS_WIN


class TrashError(Exception):
    """The file could not be moved to the Recycle Bin."""


class TrashUnavailable(TrashError):
    """This location has no Recycle Bin / Trash, so only permanent deletion is possible."""


def _override_dir() -> Path | None:
    value = os.environ.get("RECLAIM_TRASH_DIR")
    return Path(value) if value else None


# --------------------------------------------------------------------------- freedesktop (Linux)
def _existing_ancestor(path: Path) -> Path:
    p = path
    while not p.exists() and p.parent != p:
        p = p.parent
    return p


def _mount_top(path: str) -> str:
    """Highest directory on the same device as `path` (the volume's top directory)."""
    cur = os.path.abspath(path)
    dev = os.lstat(cur).st_dev
    while True:
        parent = os.path.dirname(cur)
        if parent == cur or os.lstat(parent).st_dev != dev:
            return cur
        cur = parent


def _linux_trash_root(path: str, create: bool) -> tuple[Path, bool] | None:
    """(trash directory, use_relative_paths) for the volume holding `path`, or None if unavailable."""
    override = _override_dir()
    if override is not None:
        if create:
            override.mkdir(parents=True, exist_ok=True)
        return override, False
    st = os.lstat(path)
    uid = os.getuid() if hasattr(os, "getuid") else 0
    home_trash = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "Trash"
    anchor = _existing_ancestor(home_trash)
    if os.lstat(anchor).st_dev == st.st_dev:
        return home_trash, False
    top = _mount_top(path)
    shared = Path(top) / ".Trash"
    try:
        shared_ok = shared.is_dir() and not shared.is_symlink() and bool(shared.stat().st_mode & stat.S_ISVTX)
    except OSError:
        shared_ok = False
    root = (shared / str(uid)) if shared_ok else (Path(top) / f".Trash-{uid}")
    if root.exists():
        return (root, True) if os.access(root, os.W_OK) else None
    return (root, True) if os.access(top, os.W_OK) else None


def _linux_trash(path: str) -> str:
    path = os.path.abspath(path)
    located = _linux_trash_root(path, create=True)
    if located is None:
        raise TrashUnavailable("No Trash folder can be created on this device.")
    root, relative = located
    files_dir, info_dir = root / "files", root / "info"
    for d in (root, files_dir, info_dir):
        d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    shown = os.path.relpath(path, _mount_top(path)) if relative else path
    base = os.path.basename(path)
    name, n = base, 0
    while True:
        info_path = info_dir / (name + ".trashinfo")
        try:
            fd = os.open(info_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            n += 1
            name = f"{base}.{n}"
            continue
        if (files_dir / name).exists():
            os.close(fd)
            os.remove(info_path)
            n += 1
            name = f"{base}.{n}"
            continue
        break
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("[Trash Info]\nPath=%s\nDeletionDate=%s\n" % (quote(shown, safe="/"), time.strftime("%Y-%m-%dT%H:%M:%S")))
    try:
        os.rename(path, files_dir / name)
    except OSError as exc:
        try:
            os.remove(info_path)
        except OSError:
            pass
        raise TrashError(f"Could not move the file to the Trash: {exc.strerror or exc}") from exc
    return str(files_dir / name)


# --------------------------------------------------------------------------- Windows
def _win_recycle_possible(path: str) -> bool:
    import ctypes
    from ctypes import wintypes

    full = os.path.abspath(path)
    if len(full) > 259:
        return False  # the shell API cannot address longer paths
    drive = os.path.splitdrive(full)[0]
    if not drive or drive.startswith("\\\\"):
        return False
    root = drive + "\\"
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    k32.GetDriveTypeW.restype = wintypes.UINT
    if k32.GetDriveTypeW(root) != 3:  # DRIVE_FIXED
        return False
    try:  # a volume set to "Don't move files to the Recycle Bin"
        import winreg
        buf = ctypes.create_unicode_buffer(64)
        k32.GetVolumeNameForVolumeMountPointW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        if k32.GetVolumeNameForVolumeMountPointW(root, buf, 64):
            guid = buf.value.split("Volume")[-1].strip("\\")
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\%s" % guid)
            try:
                if winreg.QueryValueEx(key, "NukeOnDelete")[0] == 1:
                    return False
            finally:
                winreg.CloseKey(key)
    except OSError:
        pass
    except Exception:
        pass
    return True


def _win_trash(path: str) -> str:
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 0x0003
    FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO = 0x0004, 0x0010, 0x0040
    FOF_NOERRORUI, FOF_WANTNUKEWARNING = 0x0400, 0x4000

    full = os.path.abspath(path)
    if not _win_recycle_possible(full):
        raise TrashUnavailable("This drive has no Recycle Bin (USB sticks, SD cards and network drives delete permanently).")
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = full + "\0"  # double-NUL terminated list
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_WANTNUKEWARNING
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    shell32.SHFileOperationW.restype = ctypes.c_int
    rc = shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0 or op.fAnyOperationsAborted:
        raise TrashError(f"Windows could not move the file to the Recycle Bin (code {rc}).")
    if os.path.exists(full):
        raise TrashError("The file is still in place after Windows reported success.")
    return "Recycle Bin"


# --------------------------------------------------------------------------- macOS
def _mac_trash(path: str) -> str:
    full = os.path.abspath(path).replace("\\", "\\\\").replace('"', '\\"')
    script = f'tell application "Finder" to delete POSIX file "{full}"'
    try:
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise TrashError(f"Finder could not be asked to trash the file: {exc}") from exc
    if proc.returncode != 0:
        raise TrashError((proc.stderr or "Finder refused to trash the file").strip())
    return "Trash"


# --------------------------------------------------------------------------- public API
def bin_name() -> str:
    """What this platform calls it, for messages shown to the person."""
    return "Recycle Bin" if IS_WIN else "Trash"


def trash_available(path: str) -> bool:
    """Best-effort prediction: will `move_to_trash(path)` work, or is permanent deletion the only option?"""
    try:
        if _override_dir() is not None:
            return True
        if IS_WIN:
            return _win_recycle_possible(path)
        if IS_MAC:
            return not os.path.abspath(path).startswith(("/Volumes/",)) or os.access(path, os.W_OK)
        return _linux_trash_root(path, create=False) is not None
    except Exception:
        return False


def move_to_trash(path: str) -> str:
    """Move a file to the Recycle Bin / Trash. Returns where it went; raises TrashError / TrashUnavailable."""
    if not os.path.lexists(path):
        raise TrashError("The file no longer exists.")
    if IS_WIN and _override_dir() is None:
        return _win_trash(path)
    if IS_MAC and _override_dir() is None:
        return _mac_trash(path)
    return _linux_trash(path)
