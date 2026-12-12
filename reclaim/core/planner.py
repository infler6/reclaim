"""Smart Merge planning: decide, before anything is touched, exactly what goes where.

For every set of identical files only one copy is carried over; every unique file is carried over;
a file is never written over another one (a different file with the same name gets a clearly tagged
new name); and anything the destination already holds in identical form is left alone.
"""
from __future__ import annotations

import itertools
import os
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional

from .control import Control
from .decisions import Decisions, best_of
from .fsutil import PART_SUFFIX, fs_path, norm_key
from .hasher import sha256_file
from .history import HistoryStore
from .models import FileRec, SRC_A, SRC_LETTER
from .store import ScanStore

PREFERENCES = {
    "A": "Prefer the copy from Source A",
    "B": "Prefer the copy from Source B",
    "newest": "Prefer the newest copy",
    "oldest": "Prefer the oldest copy",
}


@dataclass
class MergeOptions:
    dest: str
    mode: str = "copy"                 # copy | move
    preserve_hierarchy: bool = True    # keep the folder structure of the sources, overlaid into one tree
    prefer: str = "A"                  # which copy represents a group of identical files
    dedupe_destination: bool = True    # also skip files whose content is already in the destination
    cleanup_empty_dirs: bool = False   # after a move, remove source folders that ended up empty
    originals_to_trash: bool = False   # after a move, send originals to the Recycle Bin instead of removing them


@dataclass
class MergePlan:
    op_id: int = 0
    to_transfer: int = 0
    bytes_to_transfer: int = 0
    bytes_by_src: dict = field(default_factory=lambda: {0: 0, 1: 0})
    collapsed_duplicates: int = 0     # identical copies not carried over (one copy per group is kept)
    bytes_saved: int = 0              # what those copies would have cost in the destination
    already_present: int = 0          # skipped: identical file already in the destination
    renamed: int = 0                  # carried over under a new name to avoid overwriting a different file
    skipped_by_user: int = 0
    warnings: list = field(default_factory=list)


def pick_representative(copies: list[FileRec], prefer: str) -> FileRec:
    if prefer in ("A", "B"):
        want = SRC_A if prefer == "A" else 1
        return best_of([c for c in copies if c.src == want] or copies)
    if prefer == "newest":
        top = max(c.mtime_ns for c in copies)
        return best_of([c for c in copies if c.mtime_ns == top])
    if prefer == "oldest":
        low = min(c.mtime_ns for c in copies)
        return best_of([c for c in copies if c.mtime_ns == low])
    raise ValueError(f"unknown preference: {prefer}")


def index_destination(dest: str, control: Control) -> dict[int, list[str]]:
    """size -> files already in the destination (used to avoid carrying over what is already there)."""
    out: dict[int, list[str]] = defaultdict(list)
    if not os.path.isdir(fs_path(dest)):
        return out
    stack = [dest]
    while stack:
        control.checkpoint()
        directory = stack.pop()
        try:
            with os.scandir(fs_path(directory)) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(os.path.join(directory, entry.name))
                        elif entry.is_file(follow_symlinks=False) and not entry.name.endswith(PART_SUFFIX):
                            out[entry.stat(follow_symlinks=False).st_size].append(os.path.join(directory, entry.name))
                    except OSError:
                        continue
        except OSError:
            continue
    return out


def _name_candidates(dst: str, tag: str):
    yield dst
    stem, ext = os.path.splitext(dst)
    yield f"{stem} ({tag}){ext}"
    for i in itertools.count(2):
        yield f"{stem} ({tag} {i}){ext}"


def plan_merge(store: ScanStore, history: HistoryStore, options: MergeOptions, roots: dict[int, str],
               decisions: Optional[Decisions] = None, control: Optional[Control] = None,
               on_progress: Optional[Callable[[str, int, int], None]] = None) -> MergePlan:
    """Build and persist a merge operation (state 'planned'). Nothing on disk is modified."""
    control = control or Control()
    plan = MergePlan()
    dest = os.path.abspath(options.dest)
    skipped_groups = decisions.skipped_groups if decisions else set()
    skipped_files = decisions.skipped_files if decisions else set()
    c = store.conn

    # ---- 1. choose one representative per set of identical files; every unique file represents itself
    c.execute("CREATE TEMP TABLE IF NOT EXISTS rep(id INTEGER PRIMARY KEY)")
    c.execute("DELETE FROM rep")
    c.execute("INSERT INTO rep SELECT id FROM files WHERE hash IS NULL OR hash NOT IN (SELECT hash FROM groups)")
    for fid in skipped_files:  # files the user chose to skip are never carried over
        plan.skipped_by_user += c.execute("DELETE FROM rep WHERE id=?", (fid,)).rowcount
    cols = "f.id,f.src,f.path,f.rel,f.name,f.ext,f.size,f.mtime_ns,f.ctime_ns,f.hash"
    cur = c.execute(f"SELECT {cols} FROM files f JOIN groups g ON g.hash=f.hash WHERE f.state!=1 ORDER BY f.hash")
    total_groups = store.conn.execute("SELECT COUNT(*) FROM groups").fetchone()[0]
    done_groups = 0
    for h, rows in itertools.groupby(cur, key=lambda r: r[9]):
        control.checkpoint()
        copies = [FileRec(*r) for r in rows]
        done_groups += 1
        if h in skipped_groups:
            plan.skipped_by_user += len(copies)
            continue
        eligible = [x for x in copies if x.id not in skipped_files]
        plan.skipped_by_user += len(copies) - len(eligible)
        if not eligible:
            continue
        chosen = pick_representative(eligible, options.prefer)
        c.execute("INSERT OR IGNORE INTO rep VALUES (?)", (chosen.id,))
        plan.collapsed_duplicates += len(eligible) - 1
        plan.bytes_saved += chosen.size * (len(eligible) - 1)
        if on_progress and done_groups % 500 == 0:
            on_progress("Choosing one copy of each identical file", done_groups, total_groups)
    c.commit()

    # ---- 2. what the destination already holds
    dest_index = index_destination(dest, control) if options.dedupe_destination else {}
    hash_cache: dict[str, str] = {}

    def hashed(path: str) -> str:
        if path not in hash_cache:
            hash_cache[path] = sha256_file(path, control)[0]
        return hash_cache[path]

    def same_content(src_path: str, known: Optional[str], other: str) -> bool:
        try:
            return hashed(other) == (known or hashed(src_path))
        except OSError:
            return False

    # ---- 3. lay every representative out in the destination
    op_params = {**asdict(options), "dest": dest, "roots": {str(k): v for k, v in roots.items()}}
    op_id = history.create_operation("merge", f"Smart Merge ({options.mode})", op_params)
    plan.op_id = op_id
    action = "move" if options.mode == "move" else "copy"
    total_reps = c.execute("SELECT COUNT(*) FROM rep").fetchone()[0]
    seq = 0
    cur = c.execute(
        "SELECT f.id,f.src,f.path,f.rel,f.name,f.size,f.mtime_ns,f.hash FROM files f JOIN rep r ON r.id=f.id "
        "ORDER BY f.src, f.rel")
    for fid, src, path, rel, name, size, mtime, h in cur:
        control.checkpoint()
        seq += 1
        target_rel = rel if options.preserve_hierarchy else name
        dst = os.path.join(dest, *target_rel.split("/"))
        tag = f"from {SRC_LETTER.get(src, '?')}"

        if os.path.lexists(fs_path(dst)) and os.path.getsize(fs_path(dst)) == size and same_content(path, h, dst):
            history.add_item(op_id, seq, action, path, dst, size, mtime, h or "", "", h or "", "skipped",
                             "An identical file is already at this destination path.")
            plan.already_present += 1
            continue
        if options.dedupe_destination and size in dest_index:
            twin = next((o for o in dest_index[size] if same_content(path, h, o)), None)
            if twin:
                history.add_item(op_id, seq, action, path, twin, size, mtime, h or "", "", h or "", "skipped",
                                 "An identical file is already in the destination.")
                plan.already_present += 1
                continue

        for candidate in _name_candidates(dst, tag):
            if os.path.lexists(fs_path(candidate)):
                continue  # something different is already there: never overwrite it
            detail = "" if candidate == dst else "Renamed so a different file with the same name is not overwritten."
            if history.add_item(op_id, seq, action, path, candidate, size, mtime, h or "", "", h or "", "pending",
                                detail, norm_key(candidate)):
                if candidate != dst:
                    plan.renamed += 1
                plan.to_transfer += 1
                plan.bytes_to_transfer += size
                plan.bytes_by_src[src] = plan.bytes_by_src.get(src, 0) + size
                break
        if seq % 2000 == 0:
            history.commit()
            if on_progress:
                on_progress("Planning the destination layout", seq, total_reps)

    params = {**op_params, "plan": {
        "to_transfer": plan.to_transfer, "bytes_to_transfer": plan.bytes_to_transfer,
        "bytes_by_src": {str(k): v for k, v in plan.bytes_by_src.items()},
        "collapsed_duplicates": plan.collapsed_duplicates, "bytes_saved": plan.bytes_saved,
        "already_present": plan.already_present, "renamed": plan.renamed, "skipped_by_user": plan.skipped_by_user}}
    history.finalize_plan(op_id, plan.bytes_to_transfer * 2, params)
    if options.mode == "move":
        plan.warnings.append("Move mode removes each original only after its copy has been verified.")
    return plan
