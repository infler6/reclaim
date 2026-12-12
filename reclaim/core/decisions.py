"""What to keep, what to remove, what to skip.

A group of identical files always keeps at least one copy: `keep` can never be emptied, only changed.
Skipped groups and skipped files are excluded from every operation and are never modified.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from .history import HistoryStore
from .models import FileRec, SRC_A, SRC_B
from .store import ScanStore

STRATEGIES = {
    "keep_a": "Keep Source A copies",
    "keep_b": "Keep Source B copies",
    "newest": "Keep the newest copy",
    "oldest": "Keep the oldest copy",
    "shortest": "Keep the shortest path",
}


def _tidy_key(c: FileRec) -> tuple:
    """Tie-break: shortest path, then oldest, then alphabetical."""
    return (len(c.path), c.mtime_ns, c.path.lower())


def best_of(pool: list[FileRec]) -> FileRec:
    return min(pool, key=_tidy_key)


def choose_keepers(copies: list[FileRec], strategy: str, dedupe_within: bool = False) -> set[int]:
    """Ids to keep for one group. An empty set means 'this rule cannot decide' (leave the group for review)."""
    if not copies:
        return set()
    if strategy in ("keep_a", "keep_b"):
        want = SRC_A if strategy == "keep_a" else SRC_B
        pool = [c for c in copies if c.src == want]
        if not pool:
            return set()
        return {best_of(pool).id} if dedupe_within else {c.id for c in pool}
    if strategy == "newest":
        newest = max(c.mtime_ns for c in copies)
        return {best_of([c for c in copies if c.mtime_ns == newest]).id}
    if strategy == "oldest":
        oldest = min(c.mtime_ns for c in copies)
        return {best_of([c for c in copies if c.mtime_ns == oldest]).id}
    if strategy == "shortest":
        return {best_of(copies).id}
    raise ValueError(f"unknown strategy: {strategy}")


@dataclass
class DecisionSummary:
    groups_total: int = 0
    groups_decided: int = 0
    groups_skipped: int = 0
    groups_undecided: int = 0
    files_to_remove: int = 0
    bytes_to_free: int = 0
    files_to_keep: int = 0


class Decisions:
    def __init__(self, store: ScanStore) -> None:
        self.store = store
        self.keep: dict[str, set[int]] = {}
        self.skipped_groups: set[str] = set()
        self.skipped_files: set[int] = set()
        self._removal: dict[str, tuple[int, int]] = {}  # hash -> (files to remove, bytes freed)
        self._copies: dict[str, list[FileRec]] = {}

    # ------------------------------------------------------------------ access
    def copies(self, hash_: str) -> list[FileRec]:
        cached = self._copies.get(hash_)
        if cached is None:
            if len(self._copies) > 4000:
                self._copies.clear()
            cached = self._copies[hash_] = self.store.copies(hash_)
        return cached

    def state_of(self, hash_: str) -> str:
        if hash_ in self.skipped_groups:
            return "skipped"
        return "decided" if self.keep.get(hash_) else "undecided"

    def is_keeping(self, hash_: str, file_id: int) -> bool:
        return file_id in self.keep.get(hash_, ())

    def removal_set(self, hash_: str) -> list[FileRec]:
        keep = self.keep.get(hash_)
        if not keep or hash_ in self.skipped_groups:
            return []
        return [c for c in self.copies(hash_) if c.id not in keep and c.id not in self.skipped_files]

    def _refresh(self, hash_: str) -> None:
        rem = self.removal_set(hash_)
        if rem:
            self._removal[hash_] = (len(rem), sum(c.size for c in rem))
        else:
            self._removal.pop(hash_, None)

    # ------------------------------------------------------------------ changing decisions
    def apply_strategy(self, hashes: Iterable[str], strategy: str, dedupe_within: bool = False,
                       on_progress: Optional[Callable[[int, int], None]] = None) -> int:
        """Apply a keep rule to many groups. Skipped groups are left alone. Returns groups decided."""
        wanted = [h for h in hashes if h not in self.skipped_groups]
        decided = 0
        for i in range(0, len(wanted), 400):
            chunk = wanted[i:i + 400]
            for h, copies in self.store.copies_many(chunk).items():
                self._copies[h] = copies
            for h in chunk:
                keep = choose_keepers(self.copies(h), strategy, dedupe_within)
                if keep:
                    self.keep[h] = keep
                    decided += 1
                else:
                    self.keep.pop(h, None)
                self._refresh(h)
            if on_progress:
                on_progress(min(i + 400, len(wanted)), len(wanted))
        return decided

    def set_keep(self, hash_: str, file_ids: Iterable[int]) -> None:
        ids = {i for i in file_ids if any(c.id == i for c in self.copies(hash_))}
        if ids:
            self.keep[hash_] = ids
            self._refresh(hash_)

    def toggle_keep(self, hash_: str, file_id: int) -> bool:
        """Flip one copy between keep and remove. Refuses (returns False) to un-keep the last kept copy."""
        keep = set(self.keep.get(hash_, ()))
        if file_id in keep:
            if len(keep) == 1:
                return False
            keep.discard(file_id)
        else:
            keep.add(file_id)
        self.keep[hash_] = keep
        self._refresh(hash_)
        return True

    def skip_group(self, hash_: str, skip: bool = True) -> None:
        (self.skipped_groups.add if skip else self.skipped_groups.discard)(hash_)
        self._refresh(hash_)

    def skip_file(self, file_id: int, hash_: str, skip: bool = True) -> None:
        (self.skipped_files.add if skip else self.skipped_files.discard)(file_id)
        self._refresh(hash_)

    def clear_group(self, hash_: str) -> None:
        self.keep.pop(hash_, None)
        self._refresh(hash_)

    def clear(self) -> None:
        self.keep.clear()
        self.skipped_groups.clear()
        self.skipped_files.clear()
        self._removal.clear()

    # ------------------------------------------------------------------ totals
    def summary(self, groups_total: int = 0) -> DecisionSummary:
        decided = [h for h, k in self.keep.items() if k and h not in self.skipped_groups]
        return DecisionSummary(
            groups_total=groups_total,
            groups_decided=len(decided),
            groups_skipped=len(self.skipped_groups),
            groups_undecided=max(0, groups_total - len(decided) - len(self.skipped_groups)),
            files_to_remove=sum(n for n, _ in self._removal.values()),
            bytes_to_free=sum(b for _, b in self._removal.values()),
            files_to_keep=sum(len(self.keep[h]) for h in decided),
        )


def create_delete_operation(history: HistoryStore, decisions: Decisions, title: str = "Delete duplicates",
                            params: Optional[dict] = None, on_progress: Optional[Callable[[int, int], None]] = None) -> int:
    """Turn the current decisions into a persisted, previewable delete operation. Returns its id.

    Every item carries the content hash it must still have and the paths of the copies that stay,
    so the runner can verify a surviving copy right before each deletion.
    """
    store = decisions.store
    targets = [h for h, k in decisions.keep.items() if k and h not in decisions.skipped_groups]
    params = dict(params or {})
    # the source roots let the runner notice an unplugged device and pause instead of failing every file
    params.setdefault("roots", {str(r["index"]): r["path"] for r in (store.get_meta("roots", []) or [])})
    op_id = history.create_operation("delete", title, params)
    seq, total_bytes, skipped_unsafe = 0, 0, 0
    for i in range(0, len(targets), 400):
        chunk = targets[i:i + 400]
        many = store.copies_many(chunk)
        rows = []
        for h in chunk:
            copies = many.get(h, [])
            keep_ids = decisions.keep[h]
            remove = [c for c in copies if c.id not in keep_ids and c.id not in decisions.skipped_files]
            stay = [c for c in copies if c.id in keep_ids or c.id in decisions.skipped_files]
            if not remove or not stay:
                skipped_unsafe += 1 if remove and not stay else 0  # never plan a group with no surviving copy
                continue
            keepers = json.dumps([c.path for c in sorted(stay, key=lambda c: (c.src, c.path))])
            for c in remove:
                seq += 1
                total_bytes += c.size
                rows.append((seq, "delete", c.path, c.size, c.mtime_ns, h, keepers, h))
        history.add_items_bulk(op_id, rows)
        if on_progress:
            on_progress(min(i + 400, len(targets)), len(targets))
    history.finalize_plan(op_id, total_bytes * 2, {**params, "groups": len(targets), "files": seq})
    return op_id
