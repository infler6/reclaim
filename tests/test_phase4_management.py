"""Phase 4: Smart Merge, Delete Duplicates, Skip, and the safety rules behind them."""
import errno
import json
import os
import time
import types
from pathlib import Path

import pytest

from reclaim.core import executor as ex
from reclaim.core import trash as trashlib
from reclaim.core.control import Control
from reclaim.core.decisions import Decisions, choose_keepers, create_delete_operation
from reclaim.core.executor import OperationRunner, revalidate
from reclaim.core.fsutil import PART_SUFFIX
from reclaim.core.history import HistoryStore
from reclaim.core.models import FileRec
from reclaim.core.planner import MergeOptions, plan_merge
from tests.helpers import blob, make_sources, run_scan, sha, snapshot, write


@pytest.fixture
def world(tmp_path):
    d = make_sources(tmp_path)
    store, summary, _ = run_scan(tmp_path, d["A"], d["B"])
    history = HistoryStore(str(tmp_path / "history.db"))
    return types.SimpleNamespace(tmp=tmp_path, A=d["A"], B=d["B"], data=d, store=store, summary=summary,
                                 history=history, decisions=Decisions(store),
                                 trash=tmp_path / "_trash" / "files")


def cancel_after(monkeypatch, control, n):
    """Deterministic cancel: progress callbacks are throttled, so hook the per-item counter instead."""
    original = ex.OperationRunner._count_done
    counter = {"n": 0}

    def hooked(self, item):
        original(self, item)
        counter["n"] += 1
        if counter["n"] >= n:
            control.cancel()

    monkeypatch.setattr(ex.OperationRunner, "_count_done", hooked)


def force_cross_device(monkeypatch):
    """Make a rename between the sources and the destination fail like a rename across drives would."""
    real_rename = os.rename

    def cross_device(src, dst):
        if not str(src).endswith(PART_SUFFIX):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return real_rename(src, dst)

    monkeypatch.setattr(ex.os, "rename", cross_device)


def all_hashes(w):
    return w.store.all_group_hashes()


def run_op(w, op_id, **kw):
    events = []
    state = OperationRunner(w.history, op_id, on_progress=events.append, **kw).run()
    return state, events


def statuses(w, op_id):
    return {it["src"].split(os.sep)[-1] + ":" + it["status"] for it in w.history.items(op_id)}


def tree(root: Path) -> set:
    return {str(p.relative_to(root)).replace(os.sep, "/") for p in root.rglob("*") if p.is_file()}


# =============================================================================== trash
def test_trash_moves_files_and_writes_restore_info(tmp_path):
    f = write(tmp_path / "x" / "gone.txt", "bye")
    where = trashlib.move_to_trash(str(f))
    assert not f.exists() and Path(where).read_text() == "bye"
    info = (tmp_path / "_trash" / "info" / "gone.txt.trashinfo").read_text()
    assert "[Trash Info]" in info and "gone.txt" in info and "DeletionDate=" in info


def test_trash_keeps_same_named_files_apart(tmp_path):
    for i in range(3):
        trashlib.move_to_trash(str(write(tmp_path / f"d{i}" / "same.txt", f"v{i}")))
    names = sorted(p.name for p in (tmp_path / "_trash" / "files").iterdir())
    assert len(names) == 3 and names[0] == "same.txt"
    assert sorted(p.read_text() for p in (tmp_path / "_trash" / "files").iterdir()) == ["v0", "v1", "v2"]


def test_trash_of_missing_file_is_an_error(tmp_path):
    with pytest.raises(trashlib.TrashError):
        trashlib.move_to_trash(str(tmp_path / "nope.txt"))


# =============================================================================== keep rules
def _rec(i, src, path, mtime):
    return FileRec(id=i, src=src, path=path, rel=path, name=path.split("/")[-1], ext="txt", size=10, mtime_ns=mtime, ctime_ns=0)


def test_keep_rules_pick_the_expected_copies():
    a1, a2 = _rec(1, 0, "/a/long/dir/f.txt", 50), _rec(2, 0, "/a/f.txt", 90)
    b1 = _rec(3, 1, "/b/x/f.txt", 10)
    copies = [a1, a2, b1]
    assert choose_keepers(copies, "keep_a") == {1, 2}                       # every A copy stays, B goes
    assert choose_keepers(copies, "keep_a", dedupe_within=True) == {2}      # exactly one: shortest path
    assert choose_keepers(copies, "keep_b") == {3}
    assert choose_keepers([a1, a2], "keep_b") == set()                       # rule cannot decide: leave for review
    assert choose_keepers(copies, "newest") == {2}
    assert choose_keepers(copies, "oldest") == {3}
    assert choose_keepers(copies, "shortest") == {2}
    assert choose_keepers([], "newest") == set()
    with pytest.raises(ValueError):
        choose_keepers(copies, "bogus")


def test_a_group_can_never_lose_its_last_kept_copy(world):
    d = world.decisions
    h = all_hashes(world)[0]
    ids = [c.id for c in d.copies(h)]
    d.set_keep(h, [ids[0]])
    assert d.toggle_keep(h, ids[0]) is False          # refused: it is the only copy that stays
    assert d.keep[h] == {ids[0]}
    assert d.toggle_keep(h, ids[1]) is True           # keeping two is fine
    assert d.toggle_keep(h, ids[0]) is True           # and now either may be released
    assert d.keep[h] == {ids[1]}


def test_decision_summary_counts(world):
    d = world.decisions
    assert d.apply_strategy(all_hashes(world), "keep_a") == 2
    s = d.summary(groups_total=2)
    photo, report = len(world.data["photo"]), len(world.data["report"])
    assert (s.groups_decided, s.files_to_remove, s.bytes_to_free) == (2, 2, photo + report)
    assert s.groups_undecided == 0
    d.skip_group(all_hashes(world)[0])
    s = d.summary(groups_total=2)
    assert s.groups_skipped == 1 and s.groups_decided == 1 and s.files_to_remove == 1


# =============================================================================== delete duplicates
def test_delete_keep_a_removes_only_b_copies_via_trash(world):
    w = world
    w.decisions.apply_strategy(all_hashes(w), "keep_a")
    op = create_delete_operation(w.history, w.decisions)
    state, events = run_op(w, op)
    assert state == "completed"
    assert not (w.B / "backup" / "IMG_0001.jpg").exists() and not (w.B / "docs" / "report.txt").exists()
    assert (w.A / "photos" / "img1.jpg").read_bytes() == w.data["photo"]
    assert (w.A / "dup_in_a" / "copy_of_img1.jpg").exists() and (w.A / "docs" / "report.txt").exists()
    assert sorted(p.name for p in w.trash.iterdir()) == ["IMG_0001.jpg", "report.txt"]   # recoverable, not destroyed
    final = w.history.get_operation(op)
    assert final["done_items"] == 2 and final["freed_bytes"] == len(w.data["photo"]) + len(w.data["report"])
    assert all(it["method"] == "trash" for it in w.history.items(op))
    assert events[-1].state == "completed" and events[-1].items_done == 2


def test_unrelated_files_are_never_touched(world):
    w = world
    before = {k: v for k, v in snapshot(w.A).items()} | {k: v for k, v in snapshot(w.B).items()}
    w.decisions.apply_strategy(all_hashes(w), "keep_b")
    run_op(w, create_delete_operation(w.history, w.decisions))
    after = snapshot(w.A) | snapshot(w.B)
    removed = set(before) - set(after)
    assert {os.path.basename(p) for p in removed} == {"img1.jpg", "copy_of_img1.jpg", "report.txt"}
    assert set(after) <= set(before) and all(after[k] == before[k] for k in after)


def test_skipped_groups_and_files_are_left_alone(world):
    w = world
    hashes = all_hashes(w)
    w.decisions.apply_strategy(hashes, "keep_a", dedupe_within=True)   # would remove 2 A/B photo copies and B report
    photo_group = next(h for h in hashes if len(w.decisions.copies(h)) == 3)
    report_group = next(h for h in hashes if h != photo_group)
    w.decisions.skip_group(report_group)
    protected = next(c for c in w.decisions.copies(photo_group) if c.name == "IMG_0001.jpg")
    w.decisions.skip_file(protected.id, photo_group)
    run_op(w, create_delete_operation(w.history, w.decisions))
    assert (w.B / "docs" / "report.txt").exists()                    # skipped group untouched
    assert (w.B / "backup" / "IMG_0001.jpg").exists()                # skipped file untouched
    assert not (w.A / "dup_in_a" / "copy_of_img1.jpg").exists() or not (w.A / "photos" / "img1.jpg").exists()
    assert (w.A / "photos" / "img1.jpg").exists() or (w.A / "dup_in_a" / "copy_of_img1.jpg").exists()


def test_no_decision_means_nothing_is_planned(world):
    op = create_delete_operation(world.history, world.decisions)
    assert world.history.get_operation(op)["total_items"] == 0
    state, _ = run_op(world, op)
    assert state == "completed" and len(tree(world.A)) == 7 and len(tree(world.B)) == 6


def test_keeper_deleted_after_scan_protects_the_remaining_copy(world):
    """The user deletes the kept copy by hand after the scan; the app must not delete the last one."""
    w = world
    w.decisions.apply_strategy(all_hashes(w), "keep_a")
    op = create_delete_operation(w.history, w.decisions)
    (w.A / "docs" / "report.txt").unlink()
    for p in (w.A / "photos" / "img1.jpg", w.A / "dup_in_a" / "copy_of_img1.jpg"):
        p.unlink()
    state, _ = run_op(w, op)
    assert (w.B / "docs" / "report.txt").exists() and (w.B / "backup" / "IMG_0001.jpg").exists()
    assert {it["status"] for it in w.history.items(op)} == {"skipped"}
    assert not w.trash.exists() or not list(w.trash.iterdir())


def test_keeper_modified_after_scan_protects_the_other_copy(world):
    w = world
    w.decisions.apply_strategy(all_hashes(w), "keep_a")
    op = create_delete_operation(w.history, w.decisions)
    path = w.A / "docs" / "report.txt"
    path.write_bytes(b"x" * len(w.data["report"]))                       # same size, different content
    os.utime(path, ns=(1, 1))
    run_op(w, op)
    assert (w.B / "docs" / "report.txt").exists()                        # its twin no longer matches: kept
    assert not (w.B / "backup" / "IMG_0001.jpg").exists()                # the untouched group still processed


def test_candidate_modified_after_scan_is_not_deleted(world):
    w = world
    w.decisions.apply_strategy(all_hashes(w), "keep_a")
    op = create_delete_operation(w.history, w.decisions)
    target = w.B / "backup" / "IMG_0001.jpg"
    data = bytearray(target.read_bytes())
    data[100] ^= 0xFF
    target.write_bytes(bytes(data))                                       # same size, new content, new mtime
    run_op(w, op)
    assert target.exists()
    item = next(i for i in w.history.items(op) if i["src"] == str(target))
    assert item["status"] == "skipped" and "changed" in item["detail"]


def test_a_path_that_is_also_a_keeper_is_never_deleted(world):
    w = world
    h = all_hashes(w)[0]
    copies = w.decisions.copies(h)
    keeper_json = json.dumps([copies[0].path])
    op = w.history.create_operation("delete", "crafted", {})
    w.history.add_items_bulk(op, [(1, "delete", copies[0].path, copies[0].size, copies[0].mtime_ns, h, keeper_json, h)])
    w.history.finalize_plan(op, 0)
    run_op(w, op)
    assert Path(copies[0].path).exists() and w.history.items(op)[0]["status"] == "skipped"


def test_hard_link_to_the_kept_copy_is_not_deleted(world):
    w = world
    link = w.B / "hardlink.bin"
    original = w.A / "unique_a.bin"
    os.link(original, link)
    store, _, _ = run_scan(w.tmp, w.A, w.B)
    d = Decisions(store)
    d.apply_strategy(store.all_group_hashes(), "keep_a")
    op = create_delete_operation(w.history, d)
    run_op(w, op)
    assert link.exists() and original.exists()
    item = next(i for i in w.history.items(op) if i["src"] == str(link))
    assert item["status"] == "skipped" and "hard link" in item["detail"]


def test_without_a_recycle_bin_nothing_is_deleted_unless_allowed(world):
    w = world
    w.decisions.apply_strategy(all_hashes(w), "keep_a")
    op = create_delete_operation(w.history, w.decisions)
    state, _ = run_op(w, op, trash_ok=lambda p: False)
    assert state == "completed_with_errors"
    assert (w.B / "backup" / "IMG_0001.jpg").exists() and (w.B / "docs" / "report.txt").exists()
    assert {i["status"] for i in w.history.items(op)} == {"failed"}
    # the same plan, now with permanent deletion explicitly allowed: failed items are retried on request
    assert w.history.retry_failed(op) == 2
    state, _ = run_op(w, op, trash_ok=lambda p: False, allow_permanent=True)
    assert not (w.B / "backup" / "IMG_0001.jpg").exists()
    assert {i["method"] for i in w.history.items(op)} == {"permanent"}


def test_trash_failure_is_reported_not_swallowed(world):
    w = world
    w.decisions.apply_strategy(all_hashes(w), "keep_a")
    op = create_delete_operation(w.history, w.decisions)

    def broken(path):
        raise trashlib.TrashError("shell refused")

    state, _ = run_op(w, op, trash_fn=broken, allow_permanent=True)   # even with permanent allowed
    assert state == "completed_with_errors" and (w.B / "docs" / "report.txt").exists()


def test_quick_verify_mode_still_protects_against_a_missing_keeper(world):
    w = world
    w.decisions.apply_strategy(all_hashes(w), "keep_a")
    op = create_delete_operation(w.history, w.decisions)
    (w.A / "docs" / "report.txt").unlink()
    run_op(w, op, verify_mode="quick")
    assert (w.B / "docs" / "report.txt").exists()
    assert not (w.B / "backup" / "IMG_0001.jpg").exists()


def test_revalidate_reports_stale_items_before_anything_runs(world):
    w = world
    w.decisions.apply_strategy(all_hashes(w), "keep_a")
    op = create_delete_operation(w.history, w.decisions)
    assert revalidate(w.history, op) == {"ok": 2, "missing": 0, "changed": 0, "no_keeper": 0}
    (w.B / "docs" / "report.txt").unlink()
    write(w.B / "backup" / "IMG_0001.jpg", w.data["photo"], mtime_s=1_800_000_000)
    counts = revalidate(w.history, op)
    assert counts["missing"] == 1 and counts["changed"] == 1 and counts["ok"] == 0


def test_cancel_then_resume_finishes_exactly_the_remaining_items(tmp_path, monkeypatch):
    for i in range(30):
        data = blob(i, 5000)
        write(tmp_path / "A" / f"f{i}.bin", data)
        write(tmp_path / "B" / f"f{i}.bin", data)
    store, _, _ = run_scan(tmp_path, tmp_path / "A", tmp_path / "B")
    history = HistoryStore(str(tmp_path / "history.db"))
    d = Decisions(store)
    d.apply_strategy(store.all_group_hashes(), "keep_a")
    op = create_delete_operation(history, d)
    control = Control()
    cancel_after(monkeypatch, control, 10)
    assert OperationRunner(history, op, control=control).run() == "cancelled"
    mid = history.get_operation(op)
    assert mid["done_items"] == 10 and mid["state"] == "cancelled"
    assert len(tree(tmp_path / "B")) == 30 - 10
    assert OperationRunner(history, op).run() == "completed"
    final = history.get_operation(op)
    assert final["done_items"] == 30 and not tree(tmp_path / "B")
    assert len(tree(tmp_path / "A")) == 30
    assert len(list((tmp_path / "_trash" / "files").iterdir())) == 30     # each file trashed exactly once


def test_unplugged_device_pauses_the_run_and_it_resumes_later(world, monkeypatch):
    w = world
    w.decisions.apply_strategy(all_hashes(w), "keep_a")
    op = create_delete_operation(w.history, w.decisions)
    state = {"unplugged": False, "calls": 0}
    real_hash = ex.sha256_file

    def flaky(path, control=None, on_bytes=None):
        state["calls"] += 1
        if state["calls"] == 4:
            state["unplugged"] = True
            raise OSError(errno.EIO, "Input/output error")
        return real_hash(path, control, on_bytes)

    monkeypatch.setattr(ex, "sha256_file", flaky)
    monkeypatch.setattr(ex, "root_available", lambda p: not state["unplugged"])
    result, _ = run_op(w, op)
    assert result == "interrupted"
    assert "no longer available" in w.history.get_operation(op)["message"]
    assert w.history.item_count(op, "failed") == 0                        # the cut-off item is not marked failed
    state["unplugged"] = False
    assert run_op(w, op)[0] == "completed"
    assert w.history.get_operation(op)["done_items"] == 2


def test_startup_marks_a_crashed_run_as_interrupted(world):
    w = world
    op = w.history.create_operation("merge", "x", {})
    w.history.set_state(op, "running")
    assert w.history.recover_interrupted() == 1
    assert w.history.get_operation(op)["state"] == "interrupted"
    assert w.history.get_operation(op)["state"] in ("interrupted",)


# =============================================================================== smart merge
def merge(w, dest, run=True, decisions=None, **opts):
    options = MergeOptions(dest=str(dest), **opts)
    plan = plan_merge(w.store, w.history, options, {0: str(w.A), 1: str(w.B)}, decisions)
    if not run:
        return plan, None, None
    state, events = run_op(w, plan.op_id)
    return plan, state, events


def test_merge_copy_keeps_one_copy_of_each_identical_file_and_every_unique_file(world):
    w = world
    out = w.tmp / "merged"
    plan, state, _ = merge(w, out)
    assert state == "completed"
    got = tree(out)
    assert got == {
        "photos/img1.jpg", "docs/report.txt", "notes/readme.txt", "other/readme.txt", "bigs/disk.img",
        "unique_a.bin", "unique_b.bin",
    } | {"bigs/disk (from B).img"}
    contents = {sha((out / p).read_bytes()) for p in got}
    assert len(contents) == len(got)                                     # no two merged files are identical
    assert plan.collapsed_duplicates == 3 and plan.bytes_saved == len(w.data["photo"]) * 2 + len(w.data["report"])
    assert plan.renamed == 1 and plan.to_transfer == 8
    assert (out / "photos" / "img1.jpg").read_bytes() == w.data["photo"]


def test_merge_copy_leaves_the_sources_untouched_and_preserves_timestamps(world):
    w = world
    before = snapshot(w.A) | snapshot(w.B)
    out = w.tmp / "merged"
    merge(w, out)
    assert snapshot(w.A) | snapshot(w.B) == before
    assert os.stat(out / "unique_a.bin").st_mtime_ns == os.stat(w.A / "unique_a.bin").st_mtime_ns
    assert not [p for p in out.rglob("*") if p.name.endswith(PART_SUFFIX)]


def test_merge_never_overwrites_a_different_file_with_the_same_path(world):
    w = world
    write(w.A / "same" / "name.txt", "alpha content")
    write(w.B / "same" / "name.txt", "bravo content")
    store, _, _ = run_scan(w.tmp, w.A, w.B)
    w.store = store
    out = w.tmp / "merged"
    merge(w, out)
    assert (out / "same" / "name.txt").read_text() == "alpha content"           # A has priority for the plain name
    assert (out / "same" / "name (from B).txt").read_text() == "bravo content"   # B's different file is kept, tagged


def test_merge_flat_mode_renames_colliding_names(world):
    w = world
    out = w.tmp / "flat"
    plan, state, _ = merge(w, out, preserve_hierarchy=False)
    assert state == "completed"
    names = sorted(p.name for p in out.iterdir())
    assert all(p.is_file() for p in out.iterdir())                       # nothing nested
    assert len(names) == plan.to_transfer == 8
    assert sorted(n for n in names if n.startswith("readme")) == ["readme (from B).txt", "readme.txt"]
    assert {sha(p.read_bytes()) for p in out.iterdir()} and len({sha(p.read_bytes()) for p in out.iterdir()}) == 8


def test_merge_prefer_option_decides_which_copy_is_carried_over(world):
    w = world
    out_b = w.tmp / "pref_b"
    merge(w, out_b, prefer="B")
    assert "backup/IMG_0001.jpg" in tree(out_b) and "photos/img1.jpg" not in tree(out_b)
    out_a = w.tmp / "pref_a"
    merge(w, out_a, prefer="A")
    assert "photos/img1.jpg" in tree(out_a) and "backup/IMG_0001.jpg" not in tree(out_a)


def test_merge_into_a_destination_that_already_has_content(world):
    w = world
    out = w.tmp / "existing"
    write(out / "docs" / "report.txt", w.data["report"])                  # identical, same path
    write(out / "elsewhere" / "pic.jpg", w.data["photo"])                 # identical to the photo, different path
    write(out / "unique_a.bin", "someone else's file")                    # different content, same path
    plan, state, _ = merge(w, out)
    assert state == "completed" and plan.already_present == 2
    assert (out / "unique_a.bin").read_text() == "someone else's file"    # never overwritten
    assert (out / "unique_a (from A).bin").read_bytes() == (w.A / "unique_a.bin").read_bytes()
    assert not (out / "photos" / "img1.jpg").exists()                     # photo already present at another path
    assert sum(1 for p in out.rglob("*.jpg")) == 1


def test_merge_move_removes_originals_only_after_they_are_verified(world):
    w = world
    out = w.tmp / "moved"
    plan, state, _ = merge(w, out, mode="move")
    assert state == "completed"
    assert (out / "unique_a.bin").exists() and not (w.A / "unique_a.bin").exists()
    assert (w.A / "dup_in_a" / "copy_of_img1.jpg").exists()               # duplicates that were not carried over stay put
    assert w.history.get_operation(plan.op_id)["done_items"] == 8


def test_merge_move_across_drives_uses_copy_verify_then_remove(world, monkeypatch):
    w = world
    force_cross_device(monkeypatch)
    out = w.tmp / "moved"
    plan, state, _ = merge(w, out, mode="move")
    assert state == "completed" and not (w.A / "unique_a.bin").exists()
    assert {i["method"] for i in w.history.items(plan.op_id)} == {"copy+remove"}
    assert (out / "unique_b.bin").read_bytes() == blob(4, 7000)


def test_corrupted_copy_is_caught_and_the_original_is_kept(world, monkeypatch):
    w = world
    real = ex.sha256_file

    def corrupt_readback(path, control=None, on_bytes=None):
        digest, n = real(path, control, on_bytes)
        return ("0" * 64, n) if str(path).endswith(PART_SUFFIX) else (digest, n)

    monkeypatch.setattr(ex, "sha256_file", corrupt_readback)
    force_cross_device(monkeypatch)
    out = w.tmp / "bad"
    plan, state, _ = merge(w, out, mode="move")
    assert state == "completed_with_errors"
    assert not [p for p in out.rglob("*") if p.is_file()]                  # nothing published
    assert (w.A / "unique_a.bin").exists() and (w.B / "unique_b.bin").exists()   # nothing removed
    assert all("Verification failed" in i["detail"] for i in w.history.items(plan.op_id, "failed"))


def test_source_changed_after_scan_is_reported_and_the_rest_continue(world):
    w = world
    plan, _, _ = merge(w, w.tmp / "out", run=False)
    write(w.A / "unique_a.bin", b"changed after the scan", mtime_s=1_800_000_000)
    state, _ = run_op(w, plan.op_id)
    assert state == "completed_with_errors"
    failed = w.history.items(plan.op_id, "failed")
    assert len(failed) == 1 and "changed after the scan" in failed[0]["detail"]
    assert not (w.tmp / "out" / "unique_a.bin").exists() and (w.tmp / "out" / "unique_b.bin").exists()


def test_skipped_groups_and_files_are_not_merged(world):
    w = world
    d = w.decisions
    hashes = all_hashes(w)
    photo_group = next(h for h in hashes if len(d.copies(h)) == 3)
    d.skip_group(photo_group)
    unique = next(c for c in w.store.iter_files(100).__next__() if c.name == "unique_b.bin")
    d.skip_file(unique.id, "")
    out = w.tmp / "partial"
    plan, state, _ = merge(w, out, decisions=d)
    got = tree(out)
    assert not any("jpg" in p for p in got) and "unique_b.bin" not in got and "unique_a.bin" in got
    assert plan.skipped_by_user == 3 + 1


def test_not_enough_space_stops_before_copying_anything(world, monkeypatch):
    w = world
    plan, _, _ = merge(w, w.tmp / "full", run=False)
    monkeypatch.setattr(ex.shutil, "disk_usage", lambda p: types.SimpleNamespace(total=10**9, used=10**9 - 1000, free=1000))
    state, _ = run_op(w, plan.op_id)
    assert state == "failed" and "Not enough space" in w.history.get_operation(plan.op_id)["message"]
    assert not (w.tmp / "full").exists() or not tree(w.tmp / "full")


def test_read_only_destination_is_refused_up_front(world, monkeypatch):
    w = world
    plan, _, _ = merge(w, w.tmp / "ro", run=False)
    monkeypatch.setattr(ex, "probe_writable", lambda d: "Read-only file system")
    state, _ = run_op(w, plan.op_id)
    assert state == "failed" and "read-only" in w.history.get_operation(plan.op_id)["message"].lower()


def test_disk_full_mid_copy_stops_cleanly_and_can_resume(world, monkeypatch):
    w = world
    plan, _, _ = merge(w, w.tmp / "tight", run=False)
    calls = {"n": 0}
    real_fsync = os.fsync

    def full_once(fd):
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_fsync(fd)

    monkeypatch.setattr(ex.os, "fsync", full_once)
    state, _ = run_op(w, plan.op_id)
    assert state == "interrupted" and "full" in w.history.get_operation(plan.op_id)["message"]
    assert not [p for p in (w.tmp / "tight").rglob("*") if p.name.endswith(PART_SUFFIX)]   # temp file cleaned up
    pending = w.history.item_count(plan.op_id, "pending")
    assert pending >= 1 and w.history.item_count(plan.op_id, "failed") == 0
    monkeypatch.setattr(ex.os, "fsync", real_fsync)                       # space freed
    assert run_op(w, plan.op_id)[0] == "completed"
    assert len(tree(w.tmp / "tight")) == plan.to_transfer


def test_resume_cleans_stale_partial_files_and_skips_finished_items(world, monkeypatch):
    w = world
    out = w.tmp / "resumed"
    plan, _, _ = merge(w, out, run=False)
    control = Control()
    cancel_after(monkeypatch, control, 3)
    assert OperationRunner(w.history, plan.op_id, control=control).run() == "cancelled"
    write(out / (".unique_b.bin.deadbeef" + PART_SUFFIX), "half a file")   # what a crash would leave behind
    done_before = w.history.item_count(plan.op_id, "done")
    assert done_before == 3
    assert run_op(w, plan.op_id)[0] == "completed"
    assert not [p for p in out.rglob("*") if p.name.endswith(PART_SUFFIX)]
    assert len(tree(out)) == plan.to_transfer


def test_resume_after_a_crash_between_copy_and_bookkeeping(world):
    """File is already at the destination but the item still says pending: resume must not duplicate or fail."""
    w = world
    out = w.tmp / "crash"
    plan, _, _ = merge(w, out, run=False)
    write(out / "unique_a.bin", blob(3, 5000), mtime_s=1_700_000_000)    # copied before the 'crash'
    state, _ = run_op(w, plan.op_id)
    assert state == "completed"
    item = next(i for i in w.history.items(plan.op_id) if i["dst"].endswith("unique_a.bin"))
    assert item["status"] == "done" and item["method"] == "existing"
    assert not (out / "unique_a (from A).bin").exists()


def test_move_cleanup_removes_emptied_folders_but_never_the_source_root(world):
    w = world
    out = w.tmp / "moved"
    merge(w, out, mode="move", cleanup_empty_dirs=True)
    assert not (w.A / "photos").exists() and not (w.A / "notes").exists()      # emptied, removed
    assert (w.A / "dup_in_a").exists()                                         # still holds a duplicate that stayed
    assert w.A.exists() and w.B.exists()


def test_merge_plan_is_a_dry_run(world):
    w = world
    out = w.tmp / "dry"
    before = snapshot(w.A) | snapshot(w.B)
    plan, _, _ = merge(w, out, run=False)
    assert not out.exists() and snapshot(w.A) | snapshot(w.B) == before
    op = w.history.get_operation(plan.op_id)
    assert op["state"] == "planned" and op["total_items"] == plan.to_transfer
    assert all(i["status"] == "pending" for i in w.history.items(plan.op_id))


def test_progress_reports_speed_phase_and_counts(world):
    w = world
    for i in range(4):
        write(w.A / "big" / f"{i}.bin", blob(100 + i, 3_000_000))
    store, _, _ = run_scan(w.tmp, w.A, w.B)
    w.store = store
    plan, state, events = merge(w, w.tmp / "speed")
    assert state == "completed"
    assert {"copying", "verifying"} <= {e.phase for e in events}
    last = events[-1]
    assert last.items_done == plan.to_transfer and last.bytes_done > 0 and last.state == "completed"
    assert all(b.bytes_done >= a.bytes_done for a, b in zip(events, events[1:-1]))
    assert any(e.current for e in events)


def test_history_lifetime_stats(world):
    w = world
    w.decisions.apply_strategy(all_hashes(w), "keep_a")
    run_op(w, create_delete_operation(w.history, w.decisions))
    merge(w, w.tmp / "m")
    stats = w.history.lifetime_stats()
    assert stats["operations"] == 2 and stats["files_deleted"] == 2
    assert stats["freed_bytes"] == len(w.data["photo"]) + len(w.data["report"])
    assert len(w.history.list_operations()) == 2
