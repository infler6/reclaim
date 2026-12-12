"""Storage device detection for Windows, Linux and macOS, using only the standard library.

Detection is read-only. It lists every mounted volume with its name, capacity, free space
and root path, flags read-only volumes, and classifies the device (internal HDD/SSD, USB
stick, SD card, external drive, network share) as well as the platform allows.
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from typing import Optional

from .fsutil import IS_MAC, IS_WIN, norm_key

KIND_LABELS = {
    "ssd": "Internal SSD",
    "hdd": "Internal HDD",
    "internal": "Internal drive",
    "usb": "USB flash drive",
    "sd": "SD / microSD card",
    "external-hdd": "External HDD",
    "external-ssd": "External SSD",
    "removable": "Removable drive",
    "network": "Network drive",
    "optical": "CD / DVD drive",
    "ram": "RAM disk",
    "other": "Storage device",
}


@dataclass
class Device:
    id: str
    name: str
    mount: str
    kind: str = "other"
    fs: str = ""
    total: int = 0
    free: int = 0
    read_only: bool = False
    removable: bool = False
    system: bool = False
    model: str = ""

    @property
    def used(self) -> int:
        return max(0, self.total - self.free)

    @property
    def used_fraction(self) -> float:
        return (self.used / self.total) if self.total else 0.0

    @property
    def kind_label(self) -> str:
        return KIND_LABELS.get(self.kind, KIND_LABELS["other"])

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- Windows
_WIN_DRIVE_KIND = {2: "removable", 3: "internal", 4: "network", 5: "optical", 6: "ram"}
_WIN_DRIVE_NAME = {2: "Removable Disk", 3: "Local Disk", 4: "Network Drive", 5: "CD/DVD Drive", 6: "RAM Disk"}

_PS_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$pd = @{}
Get-PhysicalDisk | ForEach-Object { $pd["$($_.DeviceId)"] = $_ }
$out = @()
Get-Partition | Where-Object { $_.DriveLetter } | ForEach-Object {
  $d = $pd["$($_.DiskNumber)"]
  $out += [pscustomobject]@{ Letter = "$($_.DriveLetter)"; Bus = "$($d.BusType)"; Media = "$($d.MediaType)"; Model = "$($d.FriendlyName)" }
}
ConvertTo-Json -InputObject $out -Compress
"""

_win_enrichment: dict = {"letters": None, "data": {}}


def parse_powershell_disks(text: str) -> dict[str, dict]:
    """Parse the JSON the enrichment script prints: {'C': {'bus': 'NVMe', 'media': 'SSD', 'model': ...}}."""
    text = (text or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    if isinstance(data, dict):
        data = [data]
    out: dict[str, dict] = {}
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict):
            continue
        letter = str(row.get("Letter") or "").strip().upper()[:1]
        if letter:
            out[letter] = {
                "bus": str(row.get("Bus") or ""),
                "media": str(row.get("Media") or ""),
                "model": str(row.get("Model") or ""),
            }
    return out


def classify_windows(base_kind: str, bus: str, media: str, model: str) -> str:
    bus_l, media_l, model_l = bus.lower(), media.lower(), model.lower()
    if base_kind in ("network", "optical", "ram"):
        return base_kind
    external = bus_l in ("usb", "sd", "mmc", "1394", "ieee 1394") or base_kind == "removable"
    if external:
        if bus_l in ("sd", "mmc") or re.search(r"\b(sd|sdhc|sdxc|microsd|card)\b", model_l):
            return "sd"
        if media_l == "ssd":
            return "external-ssd"
        if media_l == "hdd":
            return "external-hdd"
        return "usb"
    if media_l == "ssd" or bus_l == "nvme":
        return "ssd"
    if media_l == "hdd":
        return "hdd"
    return base_kind


def _detect_windows() -> list[Device]:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetLogicalDrives.restype = wintypes.DWORD
    k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    k32.GetDriveTypeW.restype = wintypes.UINT
    k32.GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR, wintypes.DWORD,
    ]
    k32.GetVolumeInformationW.restype = wintypes.BOOL
    k32.SetThreadErrorMode.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    k32.SetThreadErrorMode.restype = wintypes.BOOL

    previous = wintypes.DWORD(0)
    # SEM_FAILCRITICALERRORS: an empty card reader must not pop up "There is no disk in the drive"
    have_mode = bool(k32.SetThreadErrorMode(0x0001, ctypes.byref(previous)))
    devices: list[Device] = []
    try:
        mask = k32.GetLogicalDrives()
        system_drive = (os.environ.get("SystemDrive") or "C:").upper()
        for i in range(26):
            if not mask & (1 << i):
                continue
            letter = chr(65 + i)
            root = f"{letter}:\\"
            dtype = int(k32.GetDriveTypeW(root))
            if dtype in (0, 1):
                continue
            label = ctypes.create_unicode_buffer(261)
            fsname = ctypes.create_unicode_buffer(261)
            serial, maxlen, flags = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
            ok = k32.GetVolumeInformationW(root, label, 261, ctypes.byref(serial), ctypes.byref(maxlen),
                                           ctypes.byref(flags), fsname, 261)
            if not ok:  # empty reader, disc not ready
                continue
            try:
                usage = shutil.disk_usage(root)
            except OSError:
                continue
            title = label.value or _WIN_DRIVE_NAME.get(dtype, "Disk")
            devices.append(Device(
                id=root,
                name=f"{title} ({letter}:)",
                mount=root,
                kind=_WIN_DRIVE_KIND.get(dtype, "other"),
                fs=fsname.value,
                total=usage.total,
                free=usage.free,
                read_only=bool(flags.value & 0x00080000) or dtype == 5,  # FILE_READ_ONLY_VOLUME
                removable=dtype == 2,
                system=f"{letter}:" == system_drive,
            ))
    finally:
        if have_mode:
            k32.SetThreadErrorMode(previous.value, None)
    return devices


def _enrich_windows(devices: list[Device]) -> None:
    letters = frozenset(d.mount[:1].upper() for d in devices)
    if _win_enrichment["letters"] != letters:
        data: dict[str, dict] = {}
        try:
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _PS_SCRIPT],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                creationflags=0x08000000,  # CREATE_NO_WINDOW
            )
            data = parse_powershell_disks(proc.stdout)
        except (OSError, subprocess.SubprocessError):
            data = {}
        _win_enrichment.update(letters=letters, data=data)
    for d in devices:
        info = _win_enrichment["data"].get(d.mount[:1].upper())
        if info:
            d.kind = classify_windows(d.kind, info["bus"], info["media"], info["model"])
            d.model = info["model"]


# --------------------------------------------------------------------------- Linux
_LINUX_REAL_FS = {
    "ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "jfs", "reiserfs", "ntfs", "ntfs3", "fuseblk",
    "vfat", "exfat", "msdos", "hfs", "hfsplus", "apfs", "zfs", "udf", "iso9660",
}
_LINUX_NET_FS = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "afs", "ceph", "glusterfs", "fuse.sshfs", "fuse.rclone"}
_LINUX_SKIP_PREFIXES = (
    "/proc", "/sys", "/dev", "/run/user", "/run/lock", "/run/snapd", "/snap", "/boot",
    "/var/lib/docker", "/var/lib/snapd", "/var/snap", "/var/lib/containers",
)
_OCTAL = re.compile(r"\\([0-7]{3})")


def _unescape_mount(s: str) -> str:
    return _OCTAL.sub(lambda m: chr(int(m.group(1), 8)), s)


def parse_mounts_text(text: str) -> list[tuple[str, str, str, list[str]]]:
    """Parse /proc/mounts content into (device, mountpoint, fstype, options)."""
    rows = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        rows.append((_unescape_mount(parts[0]), _unescape_mount(parts[1]), parts[2], parts[3].split(",")))
    return rows


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _linux_labels() -> dict[str, str]:
    base = "/dev/disk/by-label"
    out: dict[str, str] = {}
    try:
        for entry in os.listdir(base):
            target = os.path.realpath(os.path.join(base, entry))
            out[target] = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), entry)
    except OSError:
        pass
    return out


def _linux_block_info(devnode: str) -> dict:
    """Classify a /dev node using sysfs (removable, rotational, bus)."""
    real = os.path.realpath(devnode)
    name = os.path.basename(real)
    sys_node = os.path.realpath(f"/sys/class/block/{name}")
    if not os.path.isdir(sys_node):
        return {}
    disk = os.path.dirname(sys_node) if os.path.exists(os.path.join(sys_node, "partition")) else sys_node
    removable = _read(os.path.join(disk, "removable")) == "1"
    rotational = _read(os.path.join(disk, "queue", "rotational")) == "1"
    is_usb = "/usb" in sys_node
    is_mmc = name.startswith("mmcblk") or "/mmc" in sys_node
    model = " ".join(x for x in (_read(os.path.join(disk, "device", "vendor")), _read(os.path.join(disk, "device", "model"))) if x)
    if is_mmc and not name.startswith("mmcblk0boot"):
        kind = "sd" if _read(os.path.join(disk, "device", "type")) in ("SD", "SDIO", "") else "internal"
    elif is_usb or removable:
        if rotational:
            kind = "external-hdd"
        else:
            kind = "usb" if removable else "external-ssd"
    elif name.startswith("nvme"):
        kind = "ssd"
    else:
        kind = "hdd" if rotational else "ssd"
    return {"kind": kind, "removable": removable or is_usb or is_mmc, "model": model}


def _detect_linux() -> list[Device]:
    text = _read("/proc/self/mounts")
    labels = _linux_labels()
    devices: list[Device] = []
    seen: set[str] = set()
    for dev, mp, fstype, opts in parse_mounts_text(text):
        is_net = fstype in _LINUX_NET_FS
        wanted = fstype in _LINUX_REAL_FS or is_net or (fstype == "overlay" and mp == "/")
        if not wanted or mp.startswith(_LINUX_SKIP_PREFIXES) or not os.path.isdir(mp):
            continue
        if dev in seen and not is_net:
            continue
        seen.add(dev)
        try:
            usage = shutil.disk_usage(mp)
        except OSError:
            continue
        if usage.total <= 0:
            continue
        info = _linux_block_info(dev) if dev.startswith("/dev/") else {}
        if is_net:
            kind = "network"
        elif fstype == "iso9660" or fstype == "udf":
            kind = "optical"
        else:
            kind = info.get("kind", "internal")
        label = labels.get(os.path.realpath(dev)) if dev.startswith("/dev/") else None
        name = label or ("System volume" if mp == "/" else os.path.basename(mp.rstrip("/")) or dev)
        devices.append(Device(
            id=mp, name=name, mount=mp, kind=kind, fs=fstype, total=usage.total, free=usage.free,
            read_only="ro" in opts, removable=bool(info.get("removable")), system=mp == "/",
            model=info.get("model", ""),
        ))
    return devices


# --------------------------------------------------------------------------- macOS
_MAC_MOUNT = re.compile(r"^(?P<dev>\S+) on (?P<mp>.+) \((?P<opts>[^)]*)\)$")


def parse_macos_mount(text: str) -> list[tuple[str, str, list[str]]]:
    rows = []
    for line in text.splitlines():
        m = _MAC_MOUNT.match(line.strip())
        if m:
            rows.append((m["dev"], m["mp"], [o.strip() for o in m["opts"].split(",")]))
    return rows


def _detect_macos() -> list[Device]:
    try:
        out = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    devices: list[Device] = []
    for dev, mp, opts in parse_macos_mount(out):
        is_net = dev.startswith("//") or "nfs" in opts or "smbfs" in opts
        if not (dev.startswith("/dev/disk") or is_net):
            continue
        if mp.startswith(("/System/Volumes", "/private/var", "/Library/Developer")) or not os.path.isdir(mp):
            continue
        try:
            usage = shutil.disk_usage(mp)
        except OSError:
            continue
        kind, removable, model, fs, name = ("network" if is_net else "internal"), False, "", "", ""
        if not is_net:
            try:
                raw = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", mp], capture_output=True, timeout=10).stdout
                info = plistlib.loads(raw)
                name = info.get("VolumeName") or ""
                fs = info.get("FilesystemName") or ""
                model = info.get("MediaName") or ""
                external = bool(info.get("RemovableMediaOrExternalDevice")) or info.get("Internal") is False
                bus = str(info.get("BusProtocol") or "").lower()
                solid = bool(info.get("SolidState"))
                if "sd" in bus or "secure digital" in model.lower():
                    kind = "sd"
                elif external:
                    kind = "external-ssd" if solid else ("usb" if bus == "usb" and info.get("Removable") else "external-hdd")
                else:
                    kind = "ssd" if solid else "hdd"
                removable = external
            except Exception:
                pass
        devices.append(Device(
            id=mp, name=name or ("Macintosh HD" if mp == "/" else os.path.basename(mp)), mount=mp, kind=kind,
            fs=fs, total=usage.total, free=usage.free, read_only="read-only" in opts, removable=removable,
            system=mp == "/", model=model,
        ))
    return devices


# --------------------------------------------------------------------------- public API
def _fallback_device() -> Device:
    home = os.path.expanduser("~")
    try:
        usage = shutil.disk_usage(home)
        total, free = usage.total, usage.free
    except OSError:
        total = free = 0
    return Device(id=home, name="This computer", mount=home, kind="internal", total=total, free=free, system=True)


def detect_devices(enrich: bool = False) -> list[Device]:
    """Return all accessible storage devices. Fast by default; enrich=True adds drive-type detail."""
    try:
        if IS_WIN:
            devices = _detect_windows()
        elif IS_MAC:
            devices = _detect_macos()
        else:
            devices = _detect_linux()
    except Exception:
        devices = []
    if not devices:
        devices = [_fallback_device()]
    devices.sort(key=lambda d: (not d.system, d.mount.lower()))
    if enrich:
        enrich_devices(devices)
    return devices


def enrich_devices(devices: list[Device]) -> None:
    """Best-effort extra detail (Windows: bus and media type via PowerShell). Never raises."""
    if IS_WIN:
        try:
            _enrich_windows(devices)
        except Exception:
            pass


def _under(path_key: str, mount_key: str) -> bool:
    base = mount_key.rstrip("\\/")
    return path_key == mount_key or path_key == base or path_key.startswith(base + os.sep)


def device_for_path(path: str, devices: list[Device]) -> Optional[Device]:
    """The device a path lives on (longest matching mount point)."""
    key = norm_key(path)
    best, best_len = None, -1
    for d in devices:
        mk = norm_key(d.mount)
        if _under(key, mk) and len(mk) > best_len:
            best, best_len = d, len(mk)
    return best


def is_whole_device(path: str, device: Optional[Device]) -> bool:
    return bool(device) and norm_key(path).rstrip("\\/") == norm_key(device.mount).rstrip("\\/")


class DeviceWatcher:
    """Polls for connect / disconnect events. Cheap enough to call every few seconds off the UI thread."""

    def __init__(self) -> None:
        self._last: dict[str, Device] = {}

    def poll(self) -> tuple[list[Device], list[Device], list[Device], bool]:
        """Returns (devices, added, removed, changed). `changed` also covers free-space changes."""
        devices = detect_devices()
        current = {d.id: d for d in devices}
        added = [d for k, d in current.items() if k not in self._last]
        removed = [d for k, d in self._last.items() if k not in current]
        changed = bool(added or removed) or any(
            (self._last[k].free, self._last[k].total, self._last[k].read_only) != (d.free, d.total, d.read_only)
            for k, d in current.items() if k in self._last
        )
        # carry over classification detail learned by enrichment
        for k, d in current.items():
            old = self._last.get(k)
            if old and old.kind != d.kind and old.model:
                d.kind, d.model = old.kind, old.model
        self._last = current
        return devices, added, removed, changed
