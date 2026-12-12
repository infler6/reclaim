"""Storage analytics: the numbers behind the Overview dashboard.

Everything is derived from the current scan inventory, the operation history and the detected devices.
Nothing here touches the disk beyond reading the local databases.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .devices import Device, device_for_path
from .fsutil import CATEGORIES
from .history import HistoryStore
from .models import SRC_A, SRC_B
from .store import ScanStore


@dataclass
class SourceStats:
    index: int
    files: int = 0
    bytes: int = 0
    duplicated_files: int = 0   # files in this source that have at least one identical twin somewhere
    duplicated_bytes: int = 0

    @property
    def unique_bytes(self) -> int:
        return max(0, self.bytes - self.duplicated_bytes)

    @property
    def duplicated_fraction(self) -> float:
        return (self.duplicated_bytes / self.bytes) if self.bytes else 0.0


@dataclass
class CategoryRow:
    name: str
    files: int = 0
    bytes: int = 0
    duplicate_files: int = 0      # redundant copies in this category
    recoverable_bytes: int = 0


@dataclass
class DeviceUse:
    device: Device
    role: str = ""                # "A", "B", "A and B" or ""
    scanned_bytes: int = 0
    recoverable_bytes: int = 0

    @property
    def used_after(self) -> int:
        return max(0, self.device.used - self.recoverable_bytes)


@dataclass
class Analytics:
    has_scan: bool = False
    files_scanned: int = 0
    bytes_scanned: int = 0
    unique_files: int = 0
    duplicate_files: int = 0
    duplicate_groups: int = 0
    groups_in_both: int = 0
    potential_savings: int = 0
    recovered_bytes: int = 0
    operations: int = 0
    files_deleted: int = 0
    files_merged: int = 0
    sources: dict = field(default_factory=dict)
    categories: list = field(default_factory=list)
    devices: list = field(default_factory=list)


def compute(store: Optional[ScanStore], history: Optional[HistoryStore], devices: list[Device],
            roots: Optional[dict[int, str]] = None) -> Analytics:
    a = Analytics()
    if history is not None:
        life = history.lifetime_stats()
        a.recovered_bytes = life["freed_bytes"]
        a.operations = life["operations"]
        a.files_deleted = life["files_deleted"]
        a.files_merged = life["files_merged"]

    per_device_scanned: dict[str, int] = {}
    per_device_recoverable: dict[str, int] = {}
    roles: dict[str, set] = {}

    if store is not None and store.get_meta("finished") is not None:
        t = store.totals()
        a.has_scan = True
        a.files_scanned = t["files"]
        a.bytes_scanned = t["bytes"]
        a.duplicate_files = t["redundant_files"]
        a.duplicate_groups = t["groups"]
        a.groups_in_both = t["groups_in_both"]
        a.potential_savings = t["recoverable_bytes"]
        a.unique_files = t["files"] - t["redundant_files"]

        a.sources = {SRC_A: SourceStats(SRC_A, t["files_a"], t["bytes_a"]),
                     SRC_B: SourceStats(SRC_B, t["files_b"], t["bytes_b"])}
        for src, n, size in store.conn.execute(
                "SELECT src, COUNT(*), COALESCE(SUM(size),0) FROM files "
                "WHERE hash IN (SELECT hash FROM groups) AND state!=1 GROUP BY src"):
            if src in a.sources:
                a.sources[src].duplicated_files = int(n)
                a.sources[src].duplicated_bytes = int(size)

        dup = store.duplicate_category_breakdown()
        rows = []
        for name, (files, size) in store.category_breakdown().items():
            d_files, d_bytes = dup.get(name, (0, 0))
            rows.append(CategoryRow(name, files, size, d_files, d_bytes))
        order = {n: i for i, n in enumerate(CATEGORIES)}
        rows.sort(key=lambda r: (-r.bytes, order.get(r.name, 99)))
        a.categories = rows

        # how much of each device was read, and how much of it is redundant
        if roots:
            for src, root in roots.items():
                dev = device_for_path(root, devices)
                if dev is None:
                    continue
                per_device_scanned[dev.id] = per_device_scanned.get(dev.id, 0) + a.sources[src].bytes
                roles.setdefault(dev.id, set()).add("AB"[src])
            # an estimate that does not depend on which copy the user keeps: split a group's recoverable bytes
            # across its copies in proportion to how many copies each source holds
            for src_n_col, src in (("na", SRC_A), ("nb", SRC_B)):
                dev = device_for_path(roots.get(src, ""), devices) if roots.get(src) else None
                if dev is None:
                    continue
                row = store.conn.execute(
                    f"SELECT COALESCE(SUM(CAST(recoverable AS REAL) * {src_n_col} / n),0) FROM groups").fetchone()
                per_device_recoverable[dev.id] = per_device_recoverable.get(dev.id, 0) + int(row[0])

    for d in devices:
        a.devices.append(DeviceUse(
            device=d,
            role=" and ".join(sorted(roles.get(d.id, ()))),
            scanned_bytes=per_device_scanned.get(d.id, 0),
            recoverable_bytes=per_device_recoverable.get(d.id, 0),
        ))
    return a
