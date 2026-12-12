"""Phase 2: scanning and duplicate detection."""
import os
import sys
import threading
import time

import pytest

from reclaim.core.control import Cancelled, Control
from reclaim.core.hasher import quick_fingerprint, sha256_file
from tests.helpers import blob, make_sources, run_scan, sha, snapshot, write


def groups_by_names(store):
    out = {}
    for g in store.group_page(0, 1000):
        out[g.hash] = sorted(c.rel for c in store.copies(g.hash))
    return out


def test_sha256_file_matches_hashlib_and_streams(tmp_path):
    data = blob(7, 3_500_000)  # several chunks
    p = write(tmp_path / "x.bin", data)
    seen = []
    digest, n = sha256_file(str(p), on_bytes=seen.append)
    assert digest == sha(data) and n == len(data) and sum(seen) == len(data) and len(seen) >= 3
    assert sha256_file(str(write(tmp_path / "e", b"")))[0] == sha(b"")


def test_fingerprint_separates_head_and_tail_but_not_middle(tmp_path):
    base = bytearray(blob(8, 300_000))
    head, tail, mid = bytearray(base), bytearray(base), bytearray(base)
    head[10] ^= 1
    tail[-10] ^= 1
    mid[150_000] ^= 1
    fp = lambda name, d: quick_fingerprint(str(write(tmp_path / name, bytes(d))), len(d))
    assert fp("base", base) != fp("head", head)
    assert fp("base2", base) != fp("tail", tail)
    assert fp("base3", base) == fp("mid", mid)  # a fingerprint is only ever a candidate filter


def test_finds_cross_source_and_in_source_duplicates(tmp_path):
    d = make_sources(tmp_path)
    store, summary, _ = run_scan(tmp_path, d["A"], d["B"])
    groups = groups_by_names(store)
    assert sorted(groups.values()) == sorted([
        ["backup/IMG_0001.jpg", "dup_in_a/copy_of_img1.jpg", "photos/img1.jpg"],
        ["docs/report.txt", "docs/report.txt"],
    ])
    assert summary.groups == 2
    assert summary.redundant_files == 3          # 2 extra photos + 1 extra report
    assert summary.groups_in_both == 2
    photo, report = len(d["photo"]), len(d["report"])
    assert summary.recoverable_bytes == photo * 2 + report
    assert summary.files == 11                    # 13 created, the two empty files are ignored
    assert summary.unique_files == summary.files - summary.redundant_files


def test_same_name_different_content_is_not_a_duplicate(tmp_path):
    d = make_sources(tmp_path)
    store, _, _ = run_scan(tmp_path, d["A"], d["B"])
    flat = [rel for names in groups_by_names(store).values() for rel in names]
    assert not any("readme.txt" in rel for rel in flat)


def test_same_size_same_head_and_tail_but_different_middle_is_not_a_duplicate(tmp_path):
    d = make_sources(tmp_path)
    store, summary, _ = run_scan(tmp_path, d["A"], d["B"])
    flat = [rel for names in groups_by_names(store).values() for rel in names]
    assert "bigs/disk.img" not in flat
    assert summary.hashed_files >= 2  # they were fully hashed before being cleared


def test_identical_content_with_different_names_and_extensions(tmp_path):
    data = blob(9, 90_000)
    write(tmp_path / "A" / "vacation.jpg", data)
    write(tmp_path / "B" / "a1b2c3.dat", data)
    store, summary, _ = run_scan(tmp_path, tmp_path / "A", tmp_path / "B")
    assert summary.groups == 1 and summary.groups_in_both == 1
    names = {c.name for c in store.copies(store.group_page(0, 1)[0].hash)}
    assert names == {"vacation.jpg", "a1b2c3.dat"}


def test_min_size_option_controls_empty_files(tmp_path):
    d = make_sources(tmp_path)
    store, summary, _ = run_scan(tmp_path, d["A"], d["B"], min_size=0)
    assert summary.files == 13
    empties = [g for g in store.group_page(0, 100) if g.size == 0]
    assert len(empties) == 1 and empties[0].n == 2 and empties[0].recoverable == 0


def test_read_only_scan_never_modifies_anything(tmp_path):
    d = make_sources(tmp_path)
    before = snapshot(tmp_path / "A"), snapshot(tmp_path / "B")
    run_scan(tmp_path, d["A"], d["B"])
    after = snapshot(tmp_path / "A"), snapshot(tmp_path / "B")
    assert before == after
    leftovers = [f for r in (d["A"], d["B"]) for _, _, fs in os.walk(r) for f in fs if f.startswith(".rclm")]
    assert not leftovers


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_symlinks_are_skipped_not_followed(tmp_path):
    data = blob(10, 50_000)
    write(tmp_path / "A" / "real.bin", data)
    os.symlink(tmp_path / "A" / "real.bin", tmp_path / "A" / "link.bin")
    os.symlink(tmp_path / "A", tmp_path / "A" / "loop")  # would recurse forever if followed
    write(tmp_path / "B" / "other.bin", blob(11, 50_000))
    store, summary, _ = run_scan(tmp_path, tmp_path / "A", tmp_path / "B")
    assert summary.files == 2 and summary.groups == 0 and summary.skipped.get("links", 0) >= 2


def test_hidden_and_excluded_folders(tmp_path):
    data = blob(12, 40_000)
    write(tmp_path / "A" / "keep.bin", data)
    write(tmp_path / "A" / "node_modules" / "pkg" / "dep.bin", data)
    write(tmp_path / "A" / ".hidden" / "h.bin", data)
    write(tmp_path / "B" / "keep.bin", data)
    _, plain, _ = run_scan(tmp_path, tmp_path / "A", tmp_path / "B")
    assert plain.files == 4
    store, filtered, _ = run_scan(tmp_path, tmp_path / "A", tmp_path / "B", exclude_names=("Node_Modules",),
                                  skip_hidden=True)
    assert filtered.files == 2 and filtered.skipped["excluded"] == 1 and filtered.skipped["hidden"] == 1


def test_partial_transfer_files_are_ignored(tmp_path):
    write(tmp_path / "A" / "x.bin", blob(13, 1000))
    write(tmp_path / "A" / "y.bin.rclm-part", blob(13, 1000))
    write(tmp_path / "B" / "z.bin", blob(14, 1000))
    _, summary, _ = run_scan(tmp_path, tmp_path / "A", tmp_path / "B")
    assert summary.files == 2 and summary.skipped["partial"] == 1


def test_progress_reports_stages_counts_and_live_duplicates(tmp_path):
    d = make_sources(tmp_path)
    events = []
    run_scan(tmp_path, d["A"], d["B"], progress=events.append)
    stages = [e.stage for e in events]
    for expected in ("discover", "sizes", "hash", "finalize", "done"):
        assert expected in stages
    assert stages.index("discover") < stages.index("sizes") < stages.index("hash") < stages.index("done")
    last = events[-1]
    assert last.files_discovered == 11
    assert last.duplicate_groups == 2 and last.duplicate_files == 3 and last.recoverable_bytes > 0
    assert last.fraction == 1.0
    assert all(b.files_discovered >= a.files_discovered for a, b in zip(events, events[1:]))
    assert any(e.current_path for e in events)


def test_cancel_stops_the_scan_quickly(tmp_path):
    for i in range(300):
        write(tmp_path / "A" / f"d{i % 10}" / f"f{i}.bin", blob(i, 2000))
        write(tmp_path / "B" / f"d{i % 10}" / f"f{i}.bin", blob(i, 2000))
    control = Control()
    events = []

    def on_progress(p):
        events.append(p)
        if p.stage == "hash":
            control.cancel()

    t0 = time.monotonic()
    with pytest.raises(Cancelled):
        run_scan(tmp_path, tmp_path / "A", tmp_path / "B", progress=on_progress, control=control)
    assert time.monotonic() - t0 < 5
    assert events[-1].stage == "cancelled"
    assert not [t for t in threading.enumerate() if t.name.startswith("reclaim-walk")]


def test_pause_blocks_progress_until_resumed(tmp_path):
    for i in range(50):
        write(tmp_path / "A" / f"f{i}.bin", blob(i, 3000))
        write(tmp_path / "B" / f"f{i}.bin", blob(i, 3000))
    control = Control()
    control.pause()
    result = {}
    t = threading.Thread(target=lambda: result.update(s=run_scan(tmp_path, tmp_path / "A", tmp_path / "B", control=control)[1]))
    t.start()
    time.sleep(0.6)
    assert t.is_alive() and not result            # still paused
    control.resume()
    t.join(20)
    assert result["s"].groups == 50


def test_hash_cache_skips_unchanged_files_and_rehashes_changed_ones(tmp_path):
    d = make_sources(tmp_path)
    _, first, _ = run_scan(tmp_path, d["A"], d["B"], cache=True)
    assert first.hashed_files > 0
    store, second, _ = run_scan(tmp_path, d["A"], d["B"], cache=True)
    assert second.hashed_files == 0 and second.groups == first.groups
    # same size, new content and a new modified time: the cache must not hide the change
    write(d["A"] / "docs" / "report.txt", ("quarterly sketch\n" * 400), mtime_s=1_700_000_500)
    store, third, _ = run_scan(tmp_path, d["A"], d["B"], cache=True)
    assert third.hashed_files >= 1                  # only the changed pair is read again
    flat = [rel for names in groups_by_names(store).values() for rel in names]
    assert "docs/report.txt" not in flat           # no longer identical to B's copy
    # a changed size is ruled out by the size filter alone, so nothing needs hashing
    write(d["A"] / "docs" / "report.txt", "short", mtime_s=1_700_000_900)
    _, fourth, _ = run_scan(tmp_path, d["A"], d["B"], cache=True)
    assert fourth.hashed_files == 0 and fourth.groups == 1


@pytest.mark.skipif(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="permission bits are not enforced for root / Windows")
def test_unreadable_files_are_reported_and_scan_continues(tmp_path):
    data = blob(20, 30_000)
    locked = write(tmp_path / "A" / "locked.bin", data)
    write(tmp_path / "A" / "ok.bin", blob(21, 30_000))
    write(tmp_path / "B" / "ok.bin", blob(21, 30_000))
    write(tmp_path / "B" / "locked.bin", data)
    os.chmod(locked, 0)
    try:
        store, summary, _ = run_scan(tmp_path, tmp_path / "A", tmp_path / "B")
    finally:
        os.chmod(locked, 0o644)
    assert summary.errors >= 1 and summary.groups == 1
    assert any("locked.bin" in path for path, _msg in store.errors())


def test_file_that_changes_during_hashing_is_excluded(tmp_path, monkeypatch):
    from reclaim.core import scanner as sc
    data = blob(30, 20_000)
    write(tmp_path / "A" / "moving.bin", data)
    write(tmp_path / "B" / "moving.bin", data)
    real = sc.sha256_file

    def fake(path, control=None, on_bytes=None):
        digest, n = real(path, control, on_bytes)
        return digest, n + 1  # pretend the file grew while being read

    monkeypatch.setattr(sc, "sha256_file", fake)
    store, summary, _ = run_scan(tmp_path, tmp_path / "A", tmp_path / "B")
    assert summary.groups == 0 and summary.errors == 2


def test_filtering_sorting_and_search_over_groups(tmp_path):
    d = make_sources(tmp_path)
    write(d["A"] / "music" / "song.mp3", blob(40, 80_000))
    write(d["B"] / "music" / "song.mp3", blob(40, 80_000))
    write(d["A"] / "only_a1.zip", blob(41, 10_000))
    write(d["A"] / "only_a2.zip", blob(41, 10_000))
    store, summary, _ = run_scan(tmp_path, d["A"], d["B"])
    assert store.group_count() == 4
    assert store.group_count(where="both") == 3 and store.group_count(where="a") == 1 and store.group_count(where="b") == 0
    assert store.group_count(category="Audio") == 1 and store.group_count(category="Archives") == 1
    assert store.group_count(search="IMG_0001") == 1            # case-insensitive, matches any copy's path
    assert store.group_count(search="nothing-like-this") == 0
    by_size = store.group_page(0, 10, order="size")
    assert [g.size for g in by_size] == sorted([g.size for g in by_size], reverse=True)
    by_name = store.group_page(0, 10, order="name", descending=False)
    assert [g.name.lower() for g in by_name] == sorted(g.name.lower() for g in by_name)
    assert store.group_summary(category="Images")[0] == 1
    cats = store.category_breakdown()
    assert cats["Images"][0] == 3 and cats["Audio"] == (2, 160_000)


def test_scales_to_many_small_files(tmp_path):
    n = 4000
    for i in range(n):
        write(tmp_path / "A" / f"d{i % 40}" / f"f{i}.dat", f"payload-{i % 1000}".encode() * 3)
    for i in range(n // 2):
        write(tmp_path / "B" / f"e{i % 20}" / f"g{i}.dat", f"payload-{i % 1000}".encode() * 3)
    t0 = time.monotonic()
    store, summary, _ = run_scan(tmp_path, tmp_path / "A", tmp_path / "B")
    elapsed = time.monotonic() - t0
    assert summary.files == n + n // 2
    assert summary.groups == 1000                  # 1000 distinct payloads, each repeated many times
    assert elapsed < 30


def test_locked_file_is_reported_and_scan_continues(tmp_path, monkeypatch):
    """Simulates a file another program holds open (works for root and on Windows too)."""
    from reclaim.core import scanner as sc
    data = blob(50, 30_000)
    write(tmp_path / "A" / "locked.bin", data)
    write(tmp_path / "B" / "locked.bin", data)
    write(tmp_path / "A" / "ok.bin", blob(51, 30_000))
    write(tmp_path / "B" / "ok.bin", blob(51, 30_000))
    real = sc.sha256_file

    def fake(path, control=None, on_bytes=None):
        if os.path.basename(path) == "locked.bin":
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real(path, control, on_bytes)

    monkeypatch.setattr(sc, "sha256_file", fake)
    store, summary, _ = run_scan(tmp_path, tmp_path / "A", tmp_path / "B")
    assert summary.errors == 2 and summary.groups == 1
    assert all("locked.bin" in path for path, _msg in store.errors())
    assert "being used by another process" in store.errors()[0][1]
