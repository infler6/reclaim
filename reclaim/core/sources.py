"""Source A / Source B selection, destination checks, and the overlap guard.

A source is any readable folder or a whole device. The guard refuses selections that would make the
app scan the same files twice, copy a folder into itself, or delete files it is also reading.
"""
from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from typing import Optional

from .devices import Device, device_for_path, is_whole_device
from .fsutil import fs_path, human_size, is_same_or_within, paths_overlap


@dataclass
class Source:
    path: str
    device: Optional[Device] = None
    whole_device: bool = False

    @property
    def device_name(self) -> str:
        return self.device.name if self.device else "Unknown device"

    @property
    def label(self) -> str:
        if self.whole_device or not self.device:
            return self.device_name if self.device else self.path
        return f"{self.device_name}  ›  {self.path}"


@dataclass
class Problem:
    level: str  # "error" blocks the action, "warn" needs attention, "info" is a note
    message: str

    @property
    def blocking(self) -> bool:
        return self.level == "error"


def make_source(path: str, devices: list[Device]) -> Source:
    path = os.path.abspath(path)
    dev = device_for_path(path, devices)
    return Source(path=path, device=dev, whole_device=is_whole_device(path, dev))


def _check_readable(src: Source, which: str) -> list[Problem]:
    path = src.path
    if not os.path.exists(fs_path(path)):
        return [Problem("error", f"Source {which} no longer exists: {path}")]
    if not os.path.isdir(fs_path(path)):
        return [Problem("error", f"Source {which} is not a folder: {path}")]
    try:
        with os.scandir(fs_path(path)):
            pass
    except OSError as exc:
        return [Problem("error", f"Source {which} cannot be read ({exc.strerror or exc}).")]
    return []


def validate_sources(a: Optional[Source], b: Optional[Source]) -> list[Problem]:
    problems: list[Problem] = []
    if a is None:
        problems.append(Problem("error", "Choose Source A."))
    if b is None:
        problems.append(Problem("error", "Choose Source B."))
    if a is None or b is None:
        return problems
    problems += _check_readable(a, "A") + _check_readable(b, "B")
    if problems:
        return problems
    if os.path.normcase(os.path.abspath(a.path)) == os.path.normcase(os.path.abspath(b.path)) or paths_overlap(a.path, b.path):
        problems.append(Problem(
            "error",
            "Source A and Source B overlap, so the same files would be compared with themselves. "
            "Pick two separate locations.",
        ))
        return problems
    for src, which in ((a, "A"), (b, "B")):
        if src.device and src.device.system and src.whole_device:
            problems.append(Problem(
                "warn",
                f"Source {which} is your system drive. Operating-system and program folders are skipped automatically.",
            ))
        if src.device and src.device.read_only:
            problems.append(Problem(
                "info",
                f"Source {which} is read-only: it can be scanned and copied from, but nothing can be deleted or moved off it.",
            ))
    if a.device and b.device and a.device.id == b.device.id:
        problems.append(Problem("info", "Both sources are on the same device."))
    return problems


def probe_writable(directory: str) -> Optional[str]:
    """Try to create and remove a temp file. Returns an error message, or None when writable."""
    try:
        fd, tmp = tempfile.mkstemp(prefix=".rclm-probe-", dir=fs_path(directory))
        os.close(fd)
        os.remove(tmp)
        return None
    except OSError as exc:
        return exc.strerror or str(exc)


def _nearest_existing(path: str) -> str:
    p = os.path.abspath(path)
    while p and not os.path.exists(fs_path(p)):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def validate_destination(dest: str, sources: list[Source], devices: list[Device],
                         bytes_needed: int = 0) -> list[Problem]:
    problems: list[Problem] = []
    dest = (dest or "").strip()
    if not dest:
        return [Problem("error", "Choose a destination folder.")]
    dest = os.path.abspath(dest)
    for src, which in zip(sources, "AB"):
        if is_same_or_within(dest, src.path):
            problems.append(Problem(
                "error",
                f"The destination is inside Source {which}. Merging there would copy files into the folder being read. "
                "Choose a location outside both sources.",
            ))
        elif is_same_or_within(src.path, dest):
            problems.append(Problem(
                "error",
                f"Source {which} is inside the destination. Choose a destination that does not contain either source.",
            ))
    if os.path.exists(fs_path(dest)) and not os.path.isdir(fs_path(dest)):
        problems.append(Problem("error", "The destination exists but is not a folder."))
    if problems:
        return problems
    anchor = _nearest_existing(dest)
    dev = device_for_path(anchor, devices)
    if dev and dev.read_only:
        problems.append(Problem("error", f"{dev.name} is read-only, so nothing can be written to it."))
        return problems
    if os.path.isdir(fs_path(anchor)):
        err = probe_writable(anchor)
        if err:
            problems.append(Problem("error", f"The destination is not writable ({err})."))
            return problems
    if dev and bytes_needed:
        reserve = max(64 * 1024 * 1024, int(dev.total * 0.005))
        try:
            free = shutil.disk_usage(anchor).free
        except OSError:
            free = dev.free
        if bytes_needed + reserve > free:
            problems.append(Problem(
                "error",
                f"Not enough space on {dev.name}: {human_size(bytes_needed)} needed, {human_size(free)} free.",
            ))
    return problems
