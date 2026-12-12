"""Smart Merge workspace: one destination, one copy of every file, nothing overwritten."""
from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLineEdit,
                               QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ...core import trash as trashlib
from ...core.control import Control
from ...core.fsutil import fs_path, human_count, human_size
from ...core.planner import PREFERENCES, MergeOptions
from ...core.sources import Problem
from ..charts import Segment, SegmentBar
from ..dialogs import OperationDialog, ReviewData
from ..state import MergePreview
from ..theme import pal
from ..widgets import (Banner, Button, Card, ElidedLabel, EmptyState, SegmentedControl, StatTile, align_item, clear_layout, label,
                       page_header)
from .base import Page


class MergePage(Page):
    title = "Smart Merge"

    def __init__(self, state) -> None:
        super().__init__(state)
        self.head, row = page_header(
            "Smart Merge", "Bring both sources together in one folder with a single copy of every file. Nothing is overwritten.")
        self.body_layout.addWidget(self.head)
        self.stack = QStackedWidget()
        self.body_layout.addWidget(self.stack, 1)
        self.empty = EmptyState("merge", "Scan first, then merge",
                                "Smart Merge works from a finished scan, so it knows which files are identical.",
                                "Choose sources", lambda: self.go("storage"))
        self.stack.addWidget(self.empty)
        main = QWidget()
        cols = QHBoxLayout(main)
        cols.setContentsMargins(0, 0, 0, 0)
        cols.setSpacing(18)
        self.stack.addWidget(main)

        # ---------------------------------------------------------------- options
        opts = Card(margins=22, spacing=14)
        opts.setFixedWidth(400)
        opts.body.addWidget(label("Destination", "h2"))
        drow = QHBoxLayout()
        drow.setSpacing(8)
        self.dest = QLineEdit()
        self.dest.setPlaceholderText("Choose a folder outside both sources")
        self.dest.setText(state.settings.get("last_destination") or "")
        self.dest.textChanged.connect(self._options_changed)
        self.choose = Button("Choose…", "", "folder")
        self.choose.clicked.connect(self._choose)
        drow.addWidget(self.dest, 1)
        drow.addWidget(self.choose)
        opts.body.addLayout(drow)
        self.dest_info = label("", "caption", wrap=True)
        opts.body.addWidget(self.dest_info)
        self.dest_notes = QVBoxLayout()
        self.dest_notes.setSpacing(6)
        opts.body.addLayout(self.dest_notes)

        opts.body.addWidget(label("How files are brought over", "h2"))
        self.mode = SegmentedControl([("copy", "Copy"), ("move", "Move")], "copy")
        self.mode.changed.connect(self._options_changed)
        opts.body.addWidget(self.mode, 0, Qt.AlignLeft)
        self.mode_note = label("", "muted", wrap=True)
        opts.body.addWidget(self.mode_note)

        opts.body.addWidget(label("Which copy represents identical files", "h3"))
        self.prefer = QComboBox()
        for k, text in PREFERENCES.items():
            self.prefer.addItem(text, k)
        self.prefer.currentIndexChanged.connect(self._options_changed)
        opts.body.addWidget(self.prefer)

        self.keep_tree = QCheckBox("Keep the folder structure of each source")
        self.keep_tree.setChecked(True)
        self.skip_present = QCheckBox("Skip files that are already in the destination")
        self.skip_present.setChecked(True)
        self.cleanup = QCheckBox("Remove source folders left empty after a move")
        self.cleanup.setChecked(bool(state.settings.get("cleanup_empty_dirs")))
        self.to_bin = QCheckBox("Send originals to the Recycle Bin after a move")
        self.to_bin.setChecked(bool(state.settings.get("move_originals_to_trash")))
        for cb in (self.keep_tree, self.skip_present, self.cleanup, self.to_bin):
            cb.toggled.connect(self._options_changed)
            opts.body.addWidget(cb)
        self.skipped_note = label("", "caption", wrap=True)
        opts.body.addWidget(self.skipped_note)
        self.build_btn = Button("Build preview", "primary", "scan")
        self.build_btn.clicked.connect(self._build)
        opts.body.addWidget(self.build_btn, 0, Qt.AlignLeft)
        opts.body.addStretch(1)
        cols.addWidget(opts)

        # ---------------------------------------------------------------- preview
        prev = Card(margins=22, spacing=14)
        ph = QHBoxLayout()
        ph.addWidget(label("Preview", "h2"))
        ph.addStretch(1)
        self.stale = label("", "muted")
        ph.addWidget(self.stale)
        prev.body.addLayout(ph)
        self.p_stack = QStackedWidget()
        prev.body.addWidget(self.p_stack, 1)
        idle = QWidget()
        iv = QVBoxLayout(idle)
        iv.setAlignment(Qt.AlignCenter)
        self.idle_text = label("Build the preview to see exactly what will be copied or moved, what will be merged, and where "
                               "everything will land. Nothing is touched until you confirm.", "muted", wrap=True)
        self.idle_text.setAlignment(Qt.AlignCenter)
        self.idle_text.setMaximumWidth(420)
        iv.addWidget(self.idle_text, 0, Qt.AlignHCenter)
        busy = QWidget()
        bv = QVBoxLayout(busy)
        bv.setAlignment(Qt.AlignCenter)
        self.busy_text = label("Planning…", "h3")
        self.busy_text.setAlignment(Qt.AlignCenter)
        bv.addWidget(self.busy_text)
        ready = QWidget()
        rv = QVBoxLayout(ready)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(14)
        grid = QGridLayout()
        grid.setSpacing(12)
        self.f_files = StatTile("Files to bring over")
        self.f_merged = StatTile("Identical copies merged")
        self.f_present = StatTile("Already in destination")
        self.f_renamed = StatTile("Renamed, not overwritten")
        for i, t in enumerate((self.f_files, self.f_merged, self.f_present, self.f_renamed)):
            grid.addWidget(t, i // 2, i % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        rv.addLayout(grid)
        self.space_label = label("", "muted", wrap=True)
        rv.addWidget(self.space_label)
        self.space_bar = SegmentBar(10)
        rv.addWidget(self.space_bar)
        self.notes = QVBoxLayout()
        self.notes.setSpacing(8)
        rv.addLayout(self.notes)
        rv.addWidget(label("First files in the plan", "h3"))
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["From", "To", "Size"])
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.Fixed)
        hh.resizeSection(2, 90)
        self.table.verticalHeader().setDefaultSectionSize(34)
        rv.addWidget(self.table, 1)
        self.start_btn = Button("Start merge…", "primary", "play")
        self.start_btn.clicked.connect(self._start)
        rv.addWidget(self.start_btn, 0, Qt.AlignRight)
        for w in (idle, busy, ready):
            self.p_stack.addWidget(w)
        cols.addWidget(prev, 1)

        self.preview: Optional[MergePreview] = None
        self.options: Optional[MergeOptions] = None
        self._control: Optional[Control] = None
        state.resultsChanged.connect(self._pick)
        state.scanStateChanged.connect(lambda _s: self._pick())
        state.decisionsChanged.connect(self._invalidate)
        state.devicesChanged.connect(self._check_dest)
        self._options_changed()
        self._pick()

    # ---------------------------------------------------------------- state
    def on_show(self) -> None:
        self._pick()
        self._check_dest()

    def _pick(self) -> None:
        s = self.state
        ok = s.has_results and not s.scanning
        self.stack.setCurrentIndex(1 if ok else 0)
        if ok:
            d = s.decisions.summary(s.summary.groups)
            skipped = d.groups_skipped
            self.skipped_note.setText(f"You skipped {human_count(skipped)} groups in Results. Those files are not touched or copied."
                                      if skipped else "")
            self.skipped_note.setVisible(bool(skipped))
        self._invalidate()

    def _invalidate(self) -> None:
        if self.preview is not None:
            self.state.discard_operation(self.preview.plan.op_id)
        self.preview = None
        self.p_stack.setCurrentIndex(0)
        self.stale.setText("")
        self.start_btn.setEnabled(False)

    def _options_changed(self, *_a) -> None:
        move = self.mode.current() == "move"
        self.cleanup.setVisible(move)
        self.to_bin.setVisible(move)
        bin_ = trashlib.bin_name()
        self.to_bin.setText(f"Send originals to the {bin_} after a move")
        if move:
            self.mode_note.setText(
                "Each file is copied, read back and checked. Only then is the original removed from its source. "
                "Moves within one drive are instant.")
        else:
            self.mode_note.setText("Both sources stay exactly as they are. The destination gets one copy of every distinct file.")
        if self.preview is not None:
            self.stale.setText("Options changed. Build the preview again.")
            self.state.discard_operation(self.preview.plan.op_id)
            self.preview = None
            self.start_btn.setEnabled(False)
            self.p_stack.setCurrentIndex(0)
        self._check_dest()

    def _check_dest(self) -> None:
        dest = self.dest.text().strip()
        clear_layout(self.dest_notes)
        if not dest:
            self.dest_info.setText("The merged files go here. It must be outside Source A and Source B.")
            self.build_btn.setEnabled(False)
            return
        problems = self.state.destination_problems(dest)
        dev = self.state.device_of(dest)
        self.dest_info.setText((f"On {dev.name}: {human_size(dev.free)} free of {human_size(dev.total)}." if dev else "")
                               + ("" if os.path.isdir(fs_path(dest)) else "  The folder will be created."))
        for p in problems:
            b = Banner()
            b.show_message("error" if p.blocking else "warn", p.message)
            self.dest_notes.addWidget(b)
        self.build_btn.setEnabled(not any(p.blocking for p in problems) and self.state.has_results)

    def _choose(self) -> None:
        start = self.dest.text().strip() or self.state.settings.get("last_destination") or os.path.expanduser("~")
        path = QFileDialog.getExistingDirectory(self, "Choose the destination folder", start)
        if path:
            self.dest.setText(path)

    # ---------------------------------------------------------------- planning
    def _gather(self) -> MergeOptions:
        move = self.mode.current() == "move"
        return MergeOptions(
            dest=self.dest.text().strip(), mode=self.mode.current(), preserve_hierarchy=self.keep_tree.isChecked(),
            prefer=self.prefer.currentData(), dedupe_destination=self.skip_present.isChecked(),
            cleanup_empty_dirs=move and self.cleanup.isChecked(), originals_to_trash=move and self.to_bin.isChecked())

    def _build(self) -> None:
        s = self.state
        opts = self._gather()
        self.options = opts
        s.settings.set("last_destination", opts.dest)
        self.build_btn.setEnabled(False)
        self.start_btn.setEnabled(False)
        self.p_stack.setCurrentIndex(1)
        self.busy_text.setText("Planning…")
        self._control = Control()
        task = s.plan_merge_task(opts, self._control)
        task.progress.connect(self._plan_progress)
        task.done.connect(self._planned)
        task.failed.connect(self._plan_failed)

    def _plan_progress(self, info) -> None:
        try:
            text, done, total = info
        except (TypeError, ValueError):
            return
        self.busy_text.setText(f"{text}…" + (f" {human_count(done)} of {human_count(total)}" if total else ""))

    def _plan_failed(self, message: str) -> None:
        self.p_stack.setCurrentIndex(0)
        self.idle_text.setText(f"The preview could not be built: {message}. Nothing was changed.")
        self._check_dest()

    def _needed_bytes(self, pv: MergePreview) -> int:
        s, opts = self.state, self.options
        dest_dev = s.device_of(opts.dest)
        need = 0
        for idx, nbytes in pv.plan.bytes_by_src.items():
            if opts.mode == "copy":
                need += nbytes
                continue
            src_dev = s.device_of(s.scan_roots.get(idx, ""))
            if dest_dev is None or src_dev is None or src_dev.id != dest_dev.id:
                need += nbytes
        return need

    def _planned(self, pv: MergePreview) -> None:
        self.preview = pv
        self.stale.setText("")
        plan, c = pv.plan, pv.counts
        self.f_files.set_value(human_count(plan.to_transfer), human_size(plan.bytes_to_transfer))
        self.f_merged.set_value(human_count(plan.collapsed_duplicates), f"saves {human_size(plan.bytes_saved)}")
        self.f_present.set_value(human_count(plan.already_present), "skipped")
        self.f_renamed.set_value(human_count(plan.renamed), "different file, same name")
        need = self._needed_bytes(pv)
        dest = self.options.dest
        problems = self.state.destination_problems(dest, need)
        dev = self.state.device_of(dest)
        if dev and dev.total:
            p = pal()
            free = max(0, dev.free)
            self.space_label.setText(f"Needs {human_size(need)}. {human_size(free)} is free on {dev.name}.")
            self.space_bar.set_segments([
                Segment(min(need, free), p.accent_data, "Needed", human_size(need)),
                Segment(max(0, free - need), p.track, "Left free", human_size(max(0, free - need))),
            ], max(free, need) or 1)
        else:
            self.space_label.setText(f"Needs {human_size(need)}.")
            self.space_bar.set_segments([], 0)
        clear_layout(self.notes)
        blocking = False
        for pr in problems:
            b = Banner()
            b.show_message("error" if pr.blocking else "warn", pr.message)
            self.notes.addWidget(b)
            blocking = blocking or pr.blocking
        for w in plan.warnings:
            b = Banner()
            b.show_message("warn", str(w))
            self.notes.addWidget(b)
        if c.get("changed"):
            b = Banner()
            b.show_message("warn", f"{human_count(c['changed'])} files changed after the scan and will be left alone.")
            self.notes.addWidget(b)
        if c.get("missing"):
            b = Banner()
            b.show_message("info", f"{human_count(c['missing'])} files are already gone and will be skipped.")
            self.notes.addWidget(b)
        if plan.to_transfer == 0:
            b = Banner()
            b.show_message("info", "There is nothing to bring over: everything is already in the destination.")
            self.notes.addWidget(b)
        self.table.setRowCount(0)
        dest_root = self.options.dest
        for it in pv.sample:
            r = self.table.rowCount()
            self.table.insertRow(r)
            rel = os.path.relpath(it["dst"], dest_root) if it["dst"] else ""
            for c_i, text in enumerate((it["src"], rel, human_size(it["size"]))):
                cell = QTableWidgetItem(text)
                cell.setToolTip(text)
                if c_i == 2:
                    align_item(cell, Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c_i, cell)
        self.start_btn.setEnabled(plan.to_transfer > 0 and not blocking and c.get("ok", 0) > 0)
        self.p_stack.setCurrentIndex(2)
        self._check_dest()

    # ---------------------------------------------------------------- running
    def _review(self) -> ReviewData:
        pv, opts, s = self.preview, self.options, self.state
        assert pv is not None and opts is not None
        plan, c = pv.plan, pv.counts
        move = opts.mode == "move"
        bin_ = trashlib.bin_name()
        notes: list = []
        if move:
            notes.append(("info", f"After each file is copied and verified, the original is removed from its source "
                                  f"({'to the ' + bin_ if opts.originals_to_trash else 'permanently'})."))
        else:
            notes.append(("info", "Both sources stay exactly as they are."))
        notes.append(("info", "Every file is written under a temporary name, read back and compared with the original, "
                              "and only then given its final name. Existing files are never overwritten."))
        if c.get("changed"):
            notes.append(("warn", f"{human_count(c['changed'])} files changed after the scan and will be left alone."))
        if c.get("missing"):
            notes.append(("info", f"{human_count(c['missing'])} files are already gone and will be skipped."))
        rows = [(it["src"], "→  " + os.path.relpath(it["dst"], opts.dest)) for it in pv.sample[:100] if it["dst"]]
        name = os.path.basename(opts.dest.rstrip("\\/")) or opts.dest
        needs_ack = move and not opts.originals_to_trash
        return ReviewData(
            op_id=plan.op_id, kind="merge",
            title=f"{'Move' if move else 'Copy'} {human_count(plan.to_transfer)} files to “{name}”?",
            subtitle=f"Destination: {opts.dest}",
            facts=[("Files", human_count(plan.to_transfer)), ("Data", human_size(plan.bytes_to_transfer)),
                   ("Identical copies merged", human_count(plan.collapsed_duplicates))],
            notes=notes, rows=rows, rows_caption="Files", confirm_text="Move files" if move else "Start merge",
            confirm_variant="danger" if needs_ack else "primary",
            ack_text="I understand the originals are removed after each file is verified." if needs_ack else "",
            runnable=plan.to_transfer > 0 and c.get("ok", 0) > 0)

    def _start(self) -> None:
        if self.preview is None:
            return
        review = self._review()
        dlg = OperationDialog(self.state, "merge", review=review, parent=self.window())
        dlg.exec()
        op_id = self.preview.plan.op_id
        confirmed = bool(dlg.final_state)
        self.preview = None  # the plan has been used (or discarded by the dialog)
        self.p_stack.setCurrentIndex(0)
        self.start_btn.setEnabled(False)
        if confirmed:
            self.state.apply_operation_effects(op_id)
            self.idle_text.setText("Done. Build a new preview to run another merge.")
        else:
            self.idle_text.setText("Build the preview to see exactly what will be copied or moved, what will be merged, and where "
                                   "everything will land. Nothing is touched until you confirm.")
