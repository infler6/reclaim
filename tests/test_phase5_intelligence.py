"""Phase 5: the numbers on the dashboard and in the reports are right, and a huge scan stays quick to browse."""
from __future__ import annotations

import csv
import hashlib
import os
import random
import types
from pathlib import Path

import pytest

from reclaim.core import analytics, report
from reclaim.core.decisions import Decisions, create_delete_operation
from reclaim.core.devices import Device
from reclaim.core.executor import OperationRunner, revalidate
from reclaim.core.fsutil import category_for_ext
from reclaim.core.history import HistoryStore
from reclaim.core.models import SRC_A, SRC_B
from reclaim.core.store import _GROUP_COLS, ORDERS, ScanStore
from tests.helpers import make_sources, run_scan, write


# ------------------------------------------------------------------------------------ an independent oracle
def brute_force(*roots: Path) -> list[tuple]:
    """(source, path, size, extension, sha256) for every non-empty file, by reading each one in full.
    Deliberately shares no code with the engine."""
    out = []
    for src, root in enumerate(roots):
        for dirpath, _dirs, names in os.walk(root):
            for name in names:
                path = os.path.join(dirpath, name)
                data = Path(path).read_bytes()
                if data:
                    out.append((src, path, len(data), os.path.splitext(name)[1].lstrip(".").lower(),
                                hashlib.sha256(data).hexdigest()))
    return out


def expected(files: list[tuple]) -> types.SimpleNamespace:
    by_hash: dict[str, list[tuple]] = {}
    for f in files:
        by_hash.setdefault(f[4], []).append(f)
    dup = {h: fs for h, fs in by_hash.items() if len(fs) > 1}
    e = types.SimpleNamespace()
    e.files = len(files)
    e.bytes = sum(f[2] for f in files)
    e.groups = len(dup)
    e.redundant = sum(len(fs) - 1 for fs in dup.values())
    e.recoverable = sum(fs[0][2] * (len(fs) - 1) for fs in dup.values())
    e.in_both = sum(1 for fs in dup.values() if {f[0] for f in fs} == {0, 1})
    e.per_source = {}
    for src in (0, 1):
        mine = [f for f in files if f[0] == src]
        twins = [f for f in mine if f[4] in dup]
        e.per_source[src] = (len(mine), sum(f[2] for f in mine), len(twins), sum(f[2] for f in twins))
    e.recoverable_share = {src: sum(fs[0][2] * (len(fs) - 1) * sum(1 for f in fs if f[0] == src) / len(fs)
                                    for fs in dup.values()) for src in (0, 1)}
    e.dup = dup
    return e


@pytest.fixture
def scanned(tmp_path):
    d = make_sources(tmp_path / "w")
    store, summary, _ = run_scan(tmp_path, d["A"], d["B"])
    history = HistoryStore(str(tmp_path / "history.db"))
    devices = [Device(id="a", name="Drive A", mount=str(d["A"]), kind="usb", total=10**11, free=4 * 10**10),
               Device(id="b", name="Drive B", mount=str(d["B"]), kind="hdd", total=2 * 10**11, free=10**11)]
    roots = {SRC_A: str(d["A"]), SRC_B: str(d["B"])}
    return types.SimpleNamespace(tmp=tmp_path, d=d, store=store, history=history, devices=devices, roots=roots)


# ------------------------------------------------------------------------------------ analytics
def test_dashboard_numbers_match_an_independent_count(scanned):
    s = scanned
    e = expected(brute_force(s.d["A"], s.d["B"]))
    a = analytics.compute(s.store, s.history, s.devices, s.roots)
    assert a.has_scan
    assert (a.files_scanned, a.bytes_scanned) == (e.files, e.bytes)
    assert (a.duplicate_groups, a.duplicate_files, a.potential_savings) == (e.groups, e.redundant, e.recoverable)
    assert a.groups_in_both == e.in_both
    assert a.unique_files == e.files - e.redundant
    for src in (SRC_A, SRC_B):
        files, size, twins, twin_bytes = e.per_source[src]
        st = a.sources[src]
        assert (st.files, st.bytes, st.duplicated_files, st.duplicated_bytes) == (files, size, twins, twin_bytes)
        assert st.unique_bytes == size - twin_bytes
        assert 0.0 <= st.duplicated_fraction <= 1.0


def test_file_type_rows_add_up_and_are_ordered_by_size(scanned):
    s = scanned
    a = analytics.compute(s.store, s.history, s.devices, s.roots)
    assert sum(r.files for r in a.categories) == a.files_scanned
    assert sum(r.bytes for r in a.categories) == a.bytes_scanned
    assert sum(r.duplicate_files for r in a.categories) == a.duplicate_files
    assert sum(r.recoverable_bytes for r in a.categories) == a.potential_savings
    assert [r.bytes for r in a.categories] == sorted((r.bytes for r in a.categories), reverse=True)
    e = expected(brute_force(s.d["A"], s.d["B"]))
    by_cat: dict[str, int] = {}
    for f in brute_force(s.d["A"], s.d["B"]):
        by_cat[category_for_ext(f[3])] = by_cat.get(category_for_ext(f[3]), 0) + f[2]
    assert {r.name: r.bytes for r in a.categories} == by_cat
    assert e.files == a.files_scanned


def test_per_drive_estimate_does_not_depend_on_which_copy_you_keep(scanned):
    s = scanned
    e = expected(brute_force(s.d["A"], s.d["B"]))
    a = analytics.compute(s.store, s.history, s.devices, s.roots)
    by_id = {u.device.id: u for u in a.devices}
    assert by_id["a"].role == "A" and by_id["b"].role == "B"
    assert by_id["a"].recoverable_bytes == pytest.approx(e.recoverable_share[0], abs=2)
    assert by_id["b"].recoverable_bytes == pytest.approx(e.recoverable_share[1], abs=2)
    assert by_id["a"].recoverable_bytes + by_id["b"].recoverable_bytes == pytest.approx(e.recoverable, abs=2)
    assert by_id["a"].scanned_bytes == e.per_source[0][1]
    for u in a.devices:
        assert 0 <= u.used_after <= u.device.used


def test_two_sources_on_one_drive_are_reported_once_with_both_roles(scanned):
    s = scanned
    one = [Device(id="x", name="Everything", mount=str(s.tmp / "w"), kind="ssd", total=10**11, free=10**10)]
    a = analytics.compute(s.store, s.history, one, s.roots)
    assert len(a.devices) == 1 and a.devices[0].role == "A and B"
    e = expected(brute_force(s.d["A"], s.d["B"]))
    assert a.devices[0].recoverable_bytes == pytest.approx(e.recoverable, abs=2)


def test_nothing_scanned_gives_an_empty_but_valid_dashboard(tmp_path):
    a = analytics.compute(None, HistoryStore(str(tmp_path / "h.db")), [], None)
    assert not a.has_scan and a.files_scanned == 0 and a.categories == [] and a.operations == 0


def test_lifetime_numbers_follow_what_was_actually_done(scanned):
    s = scanned
    decisions = Decisions(s.store)
    decisions.apply_strategy(s.store.all_group_hashes(), "keep_a")
    op = create_delete_operation(s.history, decisions)
    revalidate(s.history, op)
    assert OperationRunner(s.history, op).run() == "completed"
    a = analytics.compute(s.store, s.history, s.devices, s.roots)
    freed = s.history.get_operation(op)["freed_bytes"]
    assert freed > 0 and a.recovered_bytes == freed
    assert a.operations == 1 and a.files_deleted == 2
    text = report.optimization_report_text(s.store, s.history)
    assert "Operations run       1" in text and "Duplicates removed   2" in text
    assert "storage optimization report" in text and "Compare. Consolidate. Reclaim." in text


# ------------------------------------------------------------------------------------ reports
def test_duplicates_csv_has_one_row_per_copy_and_survives_awkward_names(tmp_path):
    A, B = tmp_path / "A", tmp_path / "B"
    data = b"same bytes " * 50
    nasty = 'weird, "quoted" name\nwith a newline.txt'
    write(A / nasty, data)
    write(B / "plain.txt", data)
    write(A / "solo.bin", b"unique" * 20)
    store, _summary, _ = run_scan(tmp_path, A, B)
    out = tmp_path / "dups.csv"
    n = report.export_duplicates_csv(store, str(out))
    assert n == 2
    with open(out, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))
    assert rows[0][:3] == ["Group", "Source", "Name"] and len(rows) == 3
    names = {r[2] for r in rows[1:]}
    assert nasty in names and "plain.txt" in names                    # round-trips exactly, even with a newline in it
    assert {r[1] for r in rows[1:]} == {"A", "B"}
    assert all(r[8] == hashlib.sha256(data).hexdigest() for r in rows[1:])
    assert all(os.path.exists(r[7]) for r in rows[1:])


def test_operation_report_and_csv_list_every_item_with_its_outcome(scanned):
    s = scanned
    decisions = Decisions(s.store)
    decisions.apply_strategy(s.store.all_group_hashes(), "keep_a")
    op = create_delete_operation(s.history, decisions)
    revalidate(s.history, op)
    OperationRunner(s.history, op).run()
    text = report.operation_report_text(s.history, op)
    assert "Delete duplicates" in text and "Completed" in text and "Items       2 planned · 2 done" in text
    out = s.tmp / "op.csv"
    assert report.export_operation_csv(s.history, op, str(out)) == 2
    with open(out, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))
    assert rows[0][0] == "#" and {r[2] for r in rows[1:]} == {"done"}
    assert report.operation_report_text(s.history, 9999) == ""


# ------------------------------------------------------------------------------------ scale
def synthetic_store(path: str, n: int, seed: int = 3) -> ScanStore:
    """A scan database with n synthetic files, about a quarter of them copies of each other."""
    rng = random.Random(seed)
    store = ScanStore(path)
    rows, i = [], 0
    while len(rows) < n:
        ext = ("jpg", "mp4", "txt", "zip", "pdf")[i % 5]
        size = rng.randint(1, 10**7)
        if rng.random() < 0.10:
            h = hashlib.sha256(f"g{i}".encode()).hexdigest()
            copies = rng.choice((2, 3, 4))
            for k in range(copies):
                rows.append((k % 2, f"/r{k % 2}/d{i % 50}/f{i}_{k}.{ext}", f"d{i % 50}/f{i}_{k}.{ext}", f"f{i}_{k}.{ext}", ext,
                             size, 10**18 + i * 7, 10**18 + i * 5, h))
        else:
            rows.append((i % 2, f"/r{i % 2}/d{i % 50}/f{i}.{ext}", f"d{i % 50}/f{i}.{ext}", f"f{i}.{ext}", ext,
                         size, 10**18 + i * 7, 10**18 + i * 5, hashlib.sha256(f"u{i}".encode()).hexdigest()))
        i += 1
    store.conn.executemany(
        "INSERT INTO files(src,path,rel,name,ext,size,mtime_ns,ctime_ns,hash,state) VALUES (?,?,?,?,?,?,?,?,?,0)", rows)
    store.conn.commit()
    store.build_groups()
    return store


def group_table(store: ScanStore) -> list[tuple]:
    return store.conn.execute("SELECT * FROM groups ORDER BY hash").fetchall()


def test_refreshing_only_the_affected_groups_equals_a_full_rebuild(tmp_path):
    store = synthetic_store(str(tmp_path / "s.db"), 6000)
    rng = random.Random(11)
    victims: list[str] = []
    for round_no in range(5):                      # several rounds: groups shrink, vanish, or are not touched at all
        in_groups = [r[0] for r in store.conn.execute("SELECT path FROM files WHERE hash IN (SELECT hash FROM groups)")]
        singles = [r[0] for r in store.conn.execute("SELECT path FROM files WHERE hash NOT IN (SELECT hash FROM groups) LIMIT 400")]
        victims = rng.sample(in_groups, 150) + rng.sample(singles, 20)
        before = {r[0] for r in store.conn.execute("SELECT path FROM files")}
        assert store.remove_paths(victims) == len(victims)
        incremental = group_table(store)
        store.build_groups()
        assert incremental == group_table(store), f"round {round_no}: groups differ from a full rebuild"
        after = {r[0] for r in store.conn.execute("SELECT path FROM files")}
        assert after == before - set(victims)
    frozen = group_table(store)
    assert store.remove_paths(victims) == 0       # forgetting files that are already forgotten changes nothing
    assert group_table(store) == frozen


def test_a_group_that_drops_to_one_copy_disappears_and_totals_follow(tmp_path):
    store = synthetic_store(str(tmp_path / "s.db"), 3000)
    before = store.totals()
    h = store.conn.execute("SELECT hash FROM groups WHERE n=2 LIMIT 1").fetchone()[0]
    path = store.copies(h)[0].path
    store.remove_paths([path])
    assert store.get_group(h) is None
    after = store.totals()
    assert after["groups"] == before["groups"] - 1 and after["files"] == before["files"] - 1


@pytest.mark.parametrize("order", sorted(ORDERS))
@pytest.mark.parametrize("direction", ["ASC", "DESC"])
def test_every_sort_order_pages_from_an_index_not_a_full_sort(tmp_path, order, direction):
    store = synthetic_store(str(tmp_path / "s.db"), 2000)
    col = ORDERS[order]
    plan = " ".join(str(r) for r in store.conn.execute(
        f"EXPLAIN QUERY PLAN SELECT {_GROUP_COLS} FROM groups g WHERE 1=1 "
        f"ORDER BY {col} {direction}, hash {direction} LIMIT 200 OFFSET 0"))
    assert "TEMP B-TREE" not in plan, f"sorting by {order} would sort every group: {plan}"
    assert "idx_groups_" in plan


def test_paging_and_filters_agree_with_each_other_on_a_large_synthetic_scan(tmp_path):
    n = 60_000
    store = synthetic_store(str(tmp_path / "s.db"), n)
    t = store.totals()
    assert t["files"] == n
    groups = store.group_count()
    assert groups == t["groups"] > 1000
    seen, offset = set(), 0
    while True:
        page = store.group_page(offset, 500, "size", True)
        if not page:
            break
        seen.update(g.hash for g in page)
        offset += len(page)
    assert len(seen) == groups                                   # paging walks every group exactly once
    both = store.group_count(where="both")
    only_a, only_b = store.group_count(where="a"), store.group_count(where="b")
    assert both + only_a + only_b == groups
    assert store.group_count(search="/d7/") <= groups
    summary_groups, redundant, recoverable = store.group_summary()
    assert (summary_groups, redundant, recoverable) == (t["groups"], t["redundant_files"], t["recoverable_bytes"])
