"""Plain data classes passed between the engine and the interface."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

SRC_A = 0
SRC_B = 1
SRC_LETTER = {SRC_A: "A", SRC_B: "B"}


@dataclass(slots=True)
class FileRec:
    id: int
    src: int
    path: str
    rel: str
    name: str
    ext: str
    size: int
    mtime_ns: int
    ctime_ns: int
    hash: Optional[str] = None

    @property
    def src_letter(self) -> str:
        return SRC_LETTER.get(self.src, "?")


@dataclass(slots=True)
class GroupRow:
    hash: str
    size: int
    n: int
    na: int
    nb: int
    recoverable: int
    cat: str
    name: str
    newest: int


@dataclass
class Root:
    index: int  # SRC_A or SRC_B
    path: str
    label: str = ""


@dataclass
class ScanOptions:
    min_size: int = 1
    skip_hidden: bool = False
    skip_system_dirs: bool = True
    exclude_names: tuple = ()
    use_cache: bool = True
    threads: int = 2


STAGE_LABELS = {
    "idle": "Ready",
    "discover": "Discovering files",
    "sizes": "Comparing file sizes",
    "fingerprint": "Quick content check",
    "hash": "Verifying content (SHA-256)",
    "finalize": "Building results",
    "done": "Finished",
    "cancelled": "Cancelled",
}


@dataclass
class Progress:
    stage: str = "idle"
    files_discovered: int = 0
    bytes_discovered: int = 0
    dirs_scanned: int = 0
    current_path: str = ""
    # candidates that share a size with another file and still need comparing
    files_to_check: int = 0
    files_checked: int = 0
    bytes_to_hash: int = 0
    bytes_hashed: int = 0
    stage_done: int = 0
    stage_total: int = 0
    duplicate_groups: int = 0
    duplicate_files: int = 0  # redundant copies found so far
    recoverable_bytes: int = 0
    rate_bps: float = 0.0
    eta_seconds: Optional[float] = None
    elapsed: float = 0.0
    errors: int = 0
    paused: bool = False

    @property
    def stage_label(self) -> str:
        return STAGE_LABELS.get(self.stage, self.stage)

    @property
    def fraction(self) -> Optional[float]:
        """0..1 progress of the current stage, or None while it cannot be known (discovery)."""
        if self.stage == "hash" and self.bytes_to_hash > 0:
            return min(1.0, self.bytes_hashed / self.bytes_to_hash)
        if self.stage in ("fingerprint", "hash") and self.stage_total > 0:
            return min(1.0, self.stage_done / self.stage_total)
        if self.stage in ("done", "finalize"):
            return 1.0
        return None


@dataclass
class ScanSummary:
    files: int = 0
    bytes: int = 0
    files_a: int = 0
    files_b: int = 0
    bytes_a: int = 0
    bytes_b: int = 0
    groups: int = 0
    groups_in_both: int = 0
    redundant_files: int = 0
    recoverable_bytes: int = 0
    unique_files: int = 0
    errors: int = 0
    skipped: dict = field(default_factory=dict)
    elapsed: float = 0.0
    hashed_files: int = 0
    hashed_bytes: int = 0
