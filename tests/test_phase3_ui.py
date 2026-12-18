"""The interface, driven end to end: every button that changes files goes through review and the safe engine."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.helpers import make_sources, sha
from tests.uihelpers import fake_devices, get_app, pump, release, wait_until

from reclaim.ui import dialogs
from reclaim.ui.dialogs import OperationDialog
from reclaim.ui.main_window import MainWindow
from reclaim.ui.state import AppState
from reclaim.ui.theme import make_font, theme


@pytest.fixture
def env(tmp_path):
    app = get_app()
    app.setFont(make_font(10))
    world = make_sources(tmp_path / "world")
    state = AppState()
    theme.set_mode("light")
    win = MainWindow(state)
    win.resize(1320, 840)
    win.show()
    state.set_devices_for_test(fake_devices(str(world["A"]), str(world["B"])))
    state.set_source("a", str(world["A"]))
    state.set_source("b", str(world["B"]))
    yield state, win, world
    state.shutdown()
    win.close()
    release(win)


def scan(state) -> None:
    assert state.start_scan()
    assert wait_until(lambda: state.scan_state in ("done", "failed", "cancelled")), "scan did not finish"
    assert state.scan_state == "done", state.scan_error


class Shown:
    """What one review step looked like to the person using it."""

    def __init__(self, review, confirm_enabled: bool, ack_shown: bool):
        self.review = review
        self.confirm_enabled = confirm_enabled     # before any acknowledgement is ticked
        self.ack_shown = ack_shown


class DialogDriver:
    """Stands in for the modal dialog's exec(): wait for the review, record it, then confirm or cancel."""

    def __init__(self):
        self.shown: list[Shown] = []
        self.press = True           # True: tick the acknowledgement if asked and confirm. False: cancel.


@pytest.fixture
def dialog(monkeypatch):
    drv = DialogDriver()

    def fake_exec(self):
        self.show()
        assert wait_until(lambda: self.pages.currentIndex() in (1, 3)), "review step never appeared"
        if self.pages.currentIndex() == 1:
            ack = not self.r_ack.isHidden()
            drv.shown.append(Shown(self.review, self.r_go.isEnabled(), ack))
            if not drv.press:
                self.r_cancel.click()
                return 0
            if ack:
                self.r_ack.setChecked(True)
            assert self.r_go.isEnabled(), "confirm button is disabled"
            self.r_go.click()
            assert wait_until(lambda: bool(self.final_state), 60), "operation did not finish"
        return 1

    monkeypatch.setattr(OperationDialog, "exec", fake_exec)
    return drv


def test_starts_on_storage_without_overview(env):
    _, win, _ = env
    assert win.current_key() == 'storage'
    assert 'overview' not in win.pages
    assert 'overview' not in win.sidebar.items


# ----------------------------------------------------------------------------------- scanning
def test_scan_through_the_storage_page_fills_results(env):
    state, win, _world = env
    win.navigate("storage", animate=False)
    win.pages["storage"].scan_btn.click()
    assert win.current_key() == "scan"
    assert wait_until(lambda: state.scan_state == "done")
    s = state.summary
    assert s.groups == 2 and s.redundant_files == 3
    results = win.pages["results"]
    assert results.model.total() == 2
    assert win.sidebar.items["results"].badge == "2"


def test_storage_page_blocks_a_scan_when_sources_overlap(env):
    state, win, world = env
    state.set_source("b", str(world["A"] / "photos"))
    assert not state.can_scan()
    assert not win.pages["storage"].scan_btn.isEnabled()
    assert "overlap" in win.pages["storage"].scan_btn.toolTip().lower()


def test_cancelling_a_scan_leaves_no_results(env, monkeypatch):
    state, win, world = env
    assert state.start_scan()
    state.cancel_scan()
    assert wait_until(lambda: state.scan_state in ("done", "cancelled"))
    if state.scan_state == "cancelled":
        assert not state.has_results
        assert win.pages["results"].stack.currentIndex() == 0


def test_a_fast_background_job_still_reaches_a_listener_connected_a_moment_later(env):
    """Dialogs take a while to build. A job that finishes in the meantime must not lose its result."""
    import time
    state, win, world = env
    got = []
    task = state.background(lambda _t: 42, "fast")
    time.sleep(0.3)
    task.done.connect(got.append)
    assert wait_until(lambda: got == [42]), "the finished job's result was lost"


# ----------------------------------------------------------------------------------- choosing
def test_keep_rule_applies_to_all_matching_groups_in_a_worker(env):
    state, win, world = env
    scan(state)
    page = win.pages["results"]
    page.scope.set_current("all")
    page._bulk("keep_a")
    assert wait_until(lambda: not page._busy_now)
    d = state.decisions.summary(state.summary.groups)
    assert d.groups_decided == 2 and d.files_to_remove == 2   # B's copies go; both A copies of the photo stay
    assert page.delete_btn.isEnabled()
    assert "decided" in page.sum1.text()


def test_clicking_a_copy_keeps_only_that_one_and_the_last_keeper_cannot_be_removed(env):
    state, win, world = env
    scan(state)
    page = win.pages["results"]
    page.table.selectRow(0)
    detail = page.detail
    assert detail.hash and len(detail._rows) >= 2
    first, second = detail._rows[0], detail._rows[1]
    first.choice.click()                       # keep this one -> everything else is removed
    keep = state.decisions.keep[detail.hash]
    assert keep == {first.rec.id}
    assert second.choice.text() == "Removing"
    first.choice.click()                       # try to remove the only kept copy
    assert state.decisions.keep[detail.hash] == {first.rec.id}
    second.choice.click()                      # keep the other one too
    assert state.decisions.keep[detail.hash] == {first.rec.id, second.rec.id}


def test_skip_group_excludes_it_from_removal(env):
    state, win, world = env
    scan(state)
    page = win.pages["results"]
    page.scope.set_current("all")
    page._bulk("keep_a")
    assert wait_until(lambda: not page._busy_now)
    page.table.selectRow(0)
    page.detail._skip_group()
    d = state.decisions.summary(state.summary.groups)
    assert d.groups_skipped == 1
    assert page.detail.skip_btn.text() == "Stop skipping"


# ----------------------------------------------------------------------------------- deleting
def test_review_and_delete_goes_to_the_bin_keeps_a_copy_and_updates_everything(env, dialog, tmp_path):
    state, win, world = env
    scan(state)
    page = win.pages["results"]
    page.scope.set_current("all")
    page._bulk("keep_a")
    assert wait_until(lambda: not page._busy_now)
    b_files = [p for p in (world["B"]).rglob("*") if p.is_file()]
    page._review_delete()
    assert dialog.shown, "the review step was never shown"
    review = dialog.shown[0].review
    assert review.kind == "delete" and review.runnable
    assert "Recycle Bin" in review.confirm_text or "Trash" in review.confirm_text
    # B's duplicates are gone, A's copies and every unique file remain
    assert not (world["B"] / "backup" / "IMG_0001.jpg").exists()
    assert not (world["B"] / "docs" / "report.txt").exists()
    assert (world["A"] / "photos" / "img1.jpg").exists() and (world["A"] / "dup_in_a" / "copy_of_img1.jpg").exists()
    assert (world["A"] / "docs" / "report.txt").exists()
    assert (world["B"] / "unique_b.bin").exists() and (world["A"] / "unique_a.bin").exists()
    trash = Path(os.environ["RECLAIM_TRASH_DIR"])
    assert any(trash.rglob("*")), "deleted files should be in the recycle area"
    # history knows about it, and the results no longer list those groups
    ops = state.history.list_operations()
    assert ops and ops[0]["kind"] == "delete" and ops[0]["state"] == "completed"
    # the report group is gone; the photo still has two copies inside A, so exactly that group remains
    assert wait_until(lambda: state.summary.groups == 1 and state.summary.redundant_files == 1)
    assert page.model.total() == 1 and page.stack.currentIndex() == 1
    assert state.decisions.summary(state.summary.groups).files_to_remove == 0, "choices are reset after the run"


def test_cancelling_the_review_changes_nothing_and_leaves_no_ghost_operation(env, monkeypatch):
    state, win, world = env
    scan(state)
    page = win.pages["results"]
    page.scope.set_current("all")
    page._bulk("keep_a")
    assert wait_until(lambda: not page._busy_now)
    before = {str(p) for p in Path(world["A"]).parent.rglob("*") if p.is_file()}

    def cancel_exec(self):
        self.show()
        assert wait_until(lambda: self.pages.currentIndex() == 1)
        self.r_cancel.click()
        return 0

    monkeypatch.setattr(OperationDialog, "exec", cancel_exec)
    page._review_delete()
    after = {str(p) for p in Path(world["A"]).parent.rglob("*") if p.is_file()}
    assert before == after
    assert state.history.list_operations() == []


def _pretend_no_recycle_bin(monkeypatch) -> None:
    """Make every drive look like a network share: no Recycle Bin or Trash available."""
    monkeypatch.setattr("reclaim.core.trash.trash_available", lambda p: False)
    from reclaim.core import executor
    orig = executor.OperationRunner.__init__

    def init(self, *a, **kw):
        kw["trash_ok"] = lambda p: False
        orig(self, *a, **kw)

    monkeypatch.setattr(executor.OperationRunner, "__init__", init)


def test_without_a_recycle_bin_nothing_is_deleted_unless_permanent_deletion_is_allowed(env, dialog, monkeypatch):
    state, win, world = env
    scan(state)
    page = win.pages["results"]
    page.scope.set_current("all")
    page._bulk("keep_a")
    assert wait_until(lambda: not page._busy_now)
    _pretend_no_recycle_bin(monkeypatch)
    victim = world["B"] / "docs" / "report.txt"

    # 1) permanent deletion is off (the default): the review says so, offers no way to confirm, and leaves no stray plan
    assert state.settings.get("allow_permanent_delete") is False
    dialog.press = False
    page._review_delete()
    shown = dialog.shown[-1]
    assert not shown.review.runnable and not shown.confirm_enabled
    assert any("left untouched" in text for _level, text in shown.review.notes)
    assert victim.exists()
    assert state.history.list_operations() == []

    # 2) permanent deletion is allowed: the review must be loud about it and ask for an explicit tick
    state.settings.set("allow_permanent_delete", True)
    dialog.press = True
    page._review_delete()
    shown = dialog.shown[-1]
    assert shown.review.confirm_variant == "danger" and shown.ack_shown and shown.review.ack_text
    assert not shown.confirm_enabled, "the confirm button stays off until the acknowledgement is ticked"
    assert not victim.exists()
    assert (world["A"] / "docs" / "report.txt").exists(), "the kept copy is never touched"
    items = state.history.items(shown.review.op_id, limit=10)
    assert items and all(it["status"] == "done" for it in items)


# ----------------------------------------------------------------------------------- merging
def test_merge_copy_through_the_interface(env, dialog, tmp_path):
    state, win, world = env
    scan(state)
    page = win.pages["merge"]
    page.on_show()
    dest = tmp_path / "merged"
    page.dest.setText(str(dest))
    assert page.build_btn.isEnabled()
    page.build_btn.click()
    assert wait_until(lambda: page.preview is not None), "preview was not built"
    assert page.start_btn.isEnabled()
    assert page.f_files.value.text() != "—"
    before = {str(p): p.stat().st_mtime_ns for p in Path(world["A"]).parent.rglob("*") if p.is_file()}
    page.start_btn.click()
    assert dialog.shown and dialog.shown[0].review.kind == "merge"
    merged = {p.name: sha(p.read_bytes()) for p in dest.rglob("*") if p.is_file()}
    assert sha(world["photo"]) in merged.values() and sha(world["report"]) in merged.values()
    photo_copies = [p for p in dest.rglob("*") if p.is_file() and sha(p.read_bytes()) == sha(world["photo"])]
    assert len(photo_copies) == 1, "identical files are merged into one copy"
    after = {str(p): p.stat().st_mtime_ns for p in Path(world["A"]).parent.rglob("*") if p.is_file() and dest not in p.parents}
    assert {k: v for k, v in before.items() if dest.name not in k} == after, "copy mode leaves both sources untouched"
    assert state.history.list_operations()[0]["kind"] == "merge"


def test_merge_refuses_a_destination_inside_a_source(env, tmp_path):
    state, win, world = env
    scan(state)
    page = win.pages["merge"]
    page.on_show()
    page.dest.setText(str(world["A"] / "merged_here"))
    assert not page.build_btn.isEnabled()
    assert page.dest_notes.count() >= 1


def test_changing_options_after_a_preview_discards_the_plan(env, tmp_path):
    state, win, world = env
    scan(state)
    page = win.pages["merge"]
    page.on_show()
    page.dest.setText(str(tmp_path / "merged2"))
    page.build_btn.click()
    assert wait_until(lambda: page.preview is not None)
    op_id = page.preview.plan.op_id
    page.mode.set_current("move", emit=True)
    assert page.preview is None and not page.start_btn.isEnabled()
    assert state.history.get_operation(op_id) is None, "the unused plan must not stay in History"


# ----------------------------------------------------------------------------------- history
def test_history_lists_the_operation_and_can_export_a_report(env, dialog, tmp_path):
    state, win, world = env
    scan(state)
    page = win.pages["results"]
    page.scope.set_current("all")
    page._bulk("keep_a")
    assert wait_until(lambda: not page._busy_now)
    page._review_delete()
    hist = win.pages["history"]
    hist.refresh()
    assert hist.stack.currentIndex() == 1 and hist.table.rowCount() == 1
    assert "Completed" in hist.table.item(0, 2).text()
    from reclaim.core import report
    out = tmp_path / "r.txt"
    report.save_operation_report(state.history, hist._current_id(), str(out))
    assert "Delete duplicates" in out.read_text(encoding="utf-8")


def test_an_interrupted_operation_offers_resume_and_finishes_the_rest(env, tmp_path, monkeypatch):
    state, win, world = env
    scan(state)
    d = state.decisions
    d.apply_strategy(state.store.all_group_hashes(), "keep_a")
    from reclaim.core.control import Control
    from reclaim.core.decisions import create_delete_operation
    op_id = create_delete_operation(state.history, d)
    state.history.set_state(op_id, "interrupted", "Device was removed", started=True, finished=True)
    hist = win.pages["history"]
    hist.refresh()
    hist.table.selectRow(0)
    hist._selected()
    assert not hist.resume_btn.isHidden()

    def resume_exec(self):
        self.show()
        assert wait_until(lambda: self.pages.currentIndex() == 1)
        assert self.r_go.isEnabled()
        self.r_go.click()
        assert wait_until(lambda: bool(self.final_state), 60)
        return 1

    monkeypatch.setattr(OperationDialog, "exec", resume_exec)
    hist._run_again(retry=False)
    assert state.history.get_operation(op_id)["state"] == "completed"
    assert not (world["B"] / "docs" / "report.txt").exists()


# ----------------------------------------------------------------------------------- look and feel
def test_every_page_fits_the_smallest_window(env):
    state, win, world = env
    scan(state)
    available = win.minimumWidth() - win.sidebar.width()
    for key, page in win.pages.items():
        assert page.body.minimumSizeHint().width() <= available, f"{key} is wider than the smallest window"


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_every_page_renders_in_both_themes(env, mode, tmp_path):
    state, win, world = env
    scan(state)
    theme.set_mode(mode)
    for key in win.pages:
        win.navigate(key, animate=False)
        pump(60)
        img = win.grab().toImage()
        assert not img.isNull() and img.width() > 800
        # not a blank page: more than one distinct colour is on screen
        colours = {img.pixel(x, y) for x in range(240, img.width(), 53) for y in range(20, img.height(), 47)}
        assert len(colours) > 3, f"{key} looks empty in {mode}"
    theme.set_mode("light")


def test_settings_change_the_state_immediately(env):
    state, win, world = env
    page = win.pages["settings"]
    state.settings.set("theme", "dark")
    assert theme.mode == "dark"
    state.settings.set("theme", "light")
    state.settings.set("motion", "fade")
    assert win.stack.style_name == "fade"
    assert state.settings.get("verify_mode") == "full"
    assert state.settings.get("allow_permanent_delete") is False   # off by default


def test_device_events_reach_the_user_as_messages(env):
    state, win, world = env
    shown = []
    state.notify.connect(lambda lvl, text: shown.append((lvl, text)))
    state.deviceEvent.emit("removed", "Drive 1")
    pump(50)
    assert win.toasts._lay.count() >= 1


def test_a_source_that_disappears_blocks_the_scan_with_a_reason(env, tmp_path):
    state, win, world = env
    import shutil
    shutil.rmtree(world["B"])
    state.sourcesChanged.emit()
    assert not state.can_scan()
    assert any("no longer exists" in p.message for p in state.source_problems())


def test_a_damaged_history_file_starts_fresh_and_tells_the_user(tmp_path):
    get_app()
    home = Path(os.environ["RECLAIM_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "history.db").write_bytes(b"this is not a database " * 300)
    state = AppState()
    win = None
    try:
        assert state.startup_notes and "history" in state.startup_notes[0][1].lower()
        assert list(home.glob("history.db.corrupt-*")), "the damaged file must be kept, not deleted"
        win = MainWindow(state)
        win.show()
        pump(60)
        assert win.toasts._lay.count() >= 1 and state.startup_notes == []
        assert state.history.list_operations() == []
    finally:
        if win:
            win.close()
            release(win)
        state.shutdown()
