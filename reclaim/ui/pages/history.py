"""Operation history: every merge and delete, what it did, and what can still be resumed or retried."""
from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QMessageBox, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ...core import report
from ...core.appdirs import logs_dir
from ...core.executor import revalidate
from ...core.fsutil import human_count, human_duration, human_size
from ...core.history import FINISHED_STATES, RESUMABLE_STATES
from .. import icons
from ..dialogs import OperationDialog, ReviewData
from ..system import open_folder
from ..theme import pal
from ..widgets import (Banner, Button, ElidedLabel, EmptyState, IconLabel, SegmentedControl, StatTile, align_item, label,
                       page_header)
from .base import Page

STATE_TEXT = {
    "planned": ("info", "Ready to run"),
    "running": ("info", "Running"),
    "completed": ("check", "Completed"),
    "completed_with_errors": ("warn", "Completed, some items left"),
    "cancelled": ("stop", "Stopped by you"),
    "interrupted": ("warn", "Interrupted"),
    "failed": ("error", "Failed"),
}
STATE_TONE = {"check": "good_ink", "warn": "warn", "error": "crit", "info": "ink2", "stop": "ink2"}
KIND_TEXT = {"merge": "Smart Merge", "delete": "Delete duplicates"}


def when(ts: Optional[float]) -> str:
    return time.strftime("%d %b %Y, %H:%M", time.localtime(ts)) if ts else "—"


class HistoryPage(Page):
    title = "History"

    def __init__(self, state) -> None:
        super().__init__(state, scrolling=False)
        self.head, row = page_header(
            "History", "Everything Reclaim has merged or deleted. Resume what was interrupted, retry what failed, export a report.")
        self.log_btn = Button("Open log folder", "ghost", "open")
        self.log_btn.clicked.connect(lambda: open_folder(str(logs_dir())))
        self.clear_btn = Button("Clear finished", "ghost", "trash")
        self.clear_btn.clicked.connect(self._clear_finished)
        row.addWidget(self.log_btn, 0, Qt.AlignTop)
        row.addWidget(self.clear_btn, 0, Qt.AlignTop)
        self.body_layout.addWidget(self.head)

        tiles = QHBoxLayout()
        tiles.setSpacing(14)
        self.t_freed = StatTile("Space reclaimed")
        self.t_ops = StatTile("Operations run")
        self.t_del = StatTile("Duplicates removed")
        self.t_merged = StatTile("Files merged")
        for t in (self.t_freed, self.t_ops, self.t_del, self.t_merged):
            tiles.addWidget(t, 1)
        self.body_layout.addLayout(tiles)

        self.stack = QStackedWidget()
        self.body_layout.addWidget(self.stack, 1)
        self.empty = EmptyState("history", "Nothing here yet",
                                "When you delete duplicates or merge files, each operation is recorded here with a full list of what happened.")
        self.stack.addWidget(self.empty)
        main = QWidget()
        h = QHBoxLayout(main)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(16)
        self.stack.addWidget(main)

        card = QFrame()
        card.setProperty("card", "true")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(6, 6, 6, 6)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["When", "What", "Result", "Items", "Freed"])
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.verticalHeader().setDefaultSectionSize(44)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Fixed)
        hh.resizeSection(0, 150)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.Fixed)
        hh.resizeSection(2, 196)
        hh.setSectionResizeMode(3, QHeaderView.Fixed)
        hh.resizeSection(3, 90)
        hh.setSectionResizeMode(4, QHeaderView.Fixed)
        hh.resizeSection(4, 90)
        self.table.itemSelectionChanged.connect(self._selected)
        cv.addWidget(self.table)
        h.addWidget(card, 3)

        side = QFrame()
        side.setProperty("card", "true")
        sv = QVBoxLayout(side)
        sv.setContentsMargins(18, 16, 14, 14)
        sv.setSpacing(10)
        self.d_title = ElidedLabel("")
        self.d_title.setProperty("role", "h2")
        self.d_when = label("", "muted")
        sv.addWidget(self.d_title)
        sv.addWidget(self.d_when)
        self.d_banner = Banner()
        sv.addWidget(self.d_banner)
        self.d_facts = QGridLayout()
        self.d_facts.setHorizontalSpacing(24)
        self.d_facts.setVerticalSpacing(8)
        sv.addLayout(self.d_facts)
        fr = QHBoxLayout()
        fr.addWidget(label("Items", "h3"))
        fr.addStretch(1)
        self.filter = SegmentedControl([("all", "All"), ("failed", "Failed"), ("skipped", "Left alone"), ("done", "Done")], "all")
        self.filter.changed.connect(lambda _k: self._load_items())
        fr.addWidget(self.filter)
        sv.addLayout(fr)
        self.items = QTableWidget(0, 3)
        self.items.setHorizontalHeaderLabels(["Status", "File", "Detail"])
        self.items.verticalHeader().hide()
        self.items.setShowGrid(False)
        self.items.setEditTriggers(QTableWidget.NoEditTriggers)
        self.items.verticalHeader().setDefaultSectionSize(34)
        ih = self.items.horizontalHeader()
        ih.setSectionResizeMode(0, QHeaderView.Fixed)
        ih.resizeSection(0, 80)
        ih.setSectionResizeMode(1, QHeaderView.Stretch)
        ih.setSectionResizeMode(2, QHeaderView.Stretch)
        sv.addWidget(self.items, 1)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.resume_btn = Button("Resume", "primary", "play")
        self.resume_btn.clicked.connect(lambda: self._run_again(retry=False))
        self.retry_btn = Button("Retry failed", "", "refresh")
        self.retry_btn.clicked.connect(lambda: self._run_again(retry=True))
        self.report_btn = Button("Save report…", "", "export")
        self.report_btn.clicked.connect(self._save_report)
        self.remove_btn = Button("Remove record", "ghost", "trash")
        self.remove_btn.clicked.connect(self._remove)
        for b in (self.resume_btn, self.retry_btn, self.report_btn):
            actions.addWidget(b)
        actions.addStretch(1)
        actions.addWidget(self.remove_btn)
        sv.addLayout(actions)
        h.addWidget(side, 2)

        self._ops: list[dict] = []
        state.historyChanged.connect(self.refresh)
        self.refresh()

    def on_show(self) -> None:
        self.refresh()

    # ---------------------------------------------------------------- list
    def refresh(self) -> None:
        h = self.state.history
        life = h.lifetime_stats()
        self.t_freed.set_value(human_size(life["freed_bytes"]))
        self.t_ops.set_value(human_count(life["operations"]))
        self.t_del.set_value(human_count(life["files_deleted"]))
        self.t_merged.set_value(human_count(life["files_merged"]))
        keep = self._current_id()
        self._ops = h.list_operations(300)
        self.stack.setCurrentIndex(1 if self._ops else 0)
        self.clear_btn.setEnabled(any(o["state"] in FINISHED_STATES for o in self._ops))
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._ops))
        p = pal()
        for r, op in enumerate(self._ops):
            icon_name, text = STATE_TEXT.get(op["state"], ("info", op["state"]))
            self.table.setItem(r, 0, QTableWidgetItem(when(op["created_at"])))
            self.table.setItem(r, 1, QTableWidgetItem(f"{KIND_TEXT.get(op['kind'], op['kind'])}  ·  {op['title']}"))
            res = QTableWidgetItem(text)
            res.setIcon(icons.icon(icon_name, getattr(p, STATE_TONE.get(icon_name, "ink2")), 17, 2.1))
            self.table.setItem(r, 2, res)
            items = QTableWidgetItem(f"{op['done_items']:,} / {op['total_items']:,}")
            align_item(items, Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(r, 3, items)
            freed = QTableWidgetItem(human_size(op["freed_bytes"]) if op["freed_bytes"] else "—")
            align_item(freed, Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(r, 4, freed)
        self.table.blockSignals(False)
        if self._ops:
            target = next((i for i, o in enumerate(self._ops) if o["id"] == keep), 0)
            self.table.selectRow(target)
            self._selected()

    def _current_id(self) -> Optional[int]:
        r = self.table.currentRow()
        return self._ops[r]["id"] if 0 <= r < len(self._ops) else None

    def _current_op(self) -> Optional[dict]:
        op_id = self._current_id()
        return self.state.history.get_operation(op_id) if op_id else None

    # ---------------------------------------------------------------- detail
    def _selected(self) -> None:
        op = self._current_op()
        if op is None:
            return
        icon_name, text = STATE_TEXT.get(op["state"], ("info", op["state"]))
        self.d_title.set_full_text(f"{KIND_TEXT.get(op['kind'], op['kind'])}: {op['title']}")
        dur = ""
        if op["started_at"] and op["finished_at"]:
            dur = f"  ·  took {human_duration(op['finished_at'] - op['started_at'])}"
        self.d_when.setText(f"{when(op['created_at'])}{dur}")
        level = {"check": "good", "warn": "warn", "error": "error"}.get(icon_name, "info")
        self.d_banner.show_message(level, f"{text}. {op['message']}".strip())
        # facts
        while self.d_facts.count():
            it = self.d_facts.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        facts = [("Done", human_count(op["done_items"])), ("Left alone", human_count(op["skipped_items"])),
                 ("Failed", human_count(op["failed_items"])), ("Data", human_size(op["done_bytes"]))]
        if op["freed_bytes"]:
            facts.append(("Freed", human_size(op["freed_bytes"])))
        for i, (cap, val) in enumerate(facts):
            box = QVBoxLayout()
            box.setSpacing(0)
            w = QWidget()
            w.setLayout(box)
            box.setContentsMargins(0, 0, 0, 0)
            box.addWidget(label(cap, "caption"))
            box.addWidget(label(val, "h3"))
            self.d_facts.addWidget(w, 0, i)
        pending = self.state.history.item_count(op["id"], "pending")
        resumable = op["state"] in RESUMABLE_STATES and pending > 0
        self.resume_btn.setVisible(resumable)
        self.resume_btn.setText(f"Resume ({human_count(pending)} left)")
        self.retry_btn.setVisible(op["failed_items"] > 0 and op["state"] in FINISHED_STATES)
        self.remove_btn.setEnabled(op["state"] in FINISHED_STATES or op["state"] == "planned")
        self.filter.set_current("failed" if op["failed_items"] else "all")
        self._load_items()

    def _load_items(self) -> None:
        op = self._current_op()
        if op is None:
            return
        key = self.filter.current()
        rows = self.state.history.items(op["id"], status=None if key == "all" else key, limit=400)
        self.items.setRowCount(len(rows))
        for r, it in enumerate(rows):
            status = {"done": "Done", "failed": "Failed", "skipped": "Left alone", "pending": "Waiting"}.get(it["status"], it["status"])
            self.items.setItem(r, 0, QTableWidgetItem(status))
            path = QTableWidgetItem(it["src"])
            path.setToolTip(f"{it['src']}\n→ {it['dst']}" if it["dst"] else it["src"])
            self.items.setItem(r, 1, path)
            self.items.setItem(r, 2, QTableWidgetItem(it["detail"] or ("Copied" if it["method"] == "copy" else it["method"]).capitalize()))

    # ---------------------------------------------------------------- actions
    def _run_again(self, retry: bool) -> None:
        op = self._current_op()
        if op is None:
            return
        s = self.state
        if retry:
            n = op["failed_items"]
            review = ReviewData(
                op_id=op["id"], kind=op["kind"], title=f"Retry {human_count(n)} failed items?",
                facts=[("Items to retry", human_count(n))],
                notes=[("info", "Only the items that failed are tried again. Each one is checked against the disk first, "
                                "and anything that has changed is left alone.")],
                confirm_text="Retry", runnable=n > 0, before_start=lambda: s.history.retry_failed(op["id"]))
            dlg = OperationDialog(s, op["kind"], review=review, discard_on_cancel=False, parent=self.window())
        else:
            task = s.background(lambda _t: revalidate(s.history, op["id"]), "revalidate")

            def make_review(counts) -> ReviewData:
                pending = s.history.item_count(op["id"], "pending")
                notes = [("info", "Everything already finished stays as it is. Only the remaining items are processed, "
                                  "and each one is checked against the disk first.")]
                if counts.get("changed"):
                    notes.append(("warn", f"{human_count(counts['changed'])} files changed since they were planned and will be left alone."))
                if counts.get("missing"):
                    notes.append(("info", f"{human_count(counts['missing'])} files are already gone."))
                return ReviewData(
                    op_id=op["id"], kind=op["kind"], title=f"Resume “{op['title']}”?", facts=[("Items left", human_count(pending))],
                    notes=notes, confirm_text="Resume", runnable=pending > 0 and counts.get("ok", 0) > 0)

            dlg = OperationDialog(s, op["kind"], prepare=task, make_review=make_review, discard_on_cancel=False, parent=self.window())
        dlg.exec()
        if dlg.final_state:
            s.apply_operation_effects(op["id"])
        self.refresh()

    def _save_report(self) -> None:
        op = self._current_op()
        if op is None:
            return
        path, flt = QFileDialog.getSaveFileName(self, "Save the report", f"reclaim-operation-{op['id']}.txt",
                                                "Text report (*.txt);;Every item as a spreadsheet (*.csv)")
        if not path:
            return
        try:
            if path.lower().endswith(".csv"):
                report.export_operation_csv(self.state.history, op["id"], path)
            else:
                report.save_operation_report(self.state.history, op["id"], path)
            self.state.notify.emit("good", f"Report saved to {path}.")
        except OSError as exc:
            self.state.notify.emit("error", f"Could not save the report: {exc.strerror or exc}")

    def _remove(self) -> None:
        op = self._current_op()
        if op is None:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Remove this record?")
        box.setText("This removes the record from History only. It does not undo anything that was done to your files.")
        ok = box.addButton("Remove record", QMessageBox.AcceptRole)
        box.addButton("Keep it", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is ok:
            self.state.history.delete_operation(op["id"])
            self.refresh()

    def _clear_finished(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Clear finished operations?")
        box.setText("This clears the records of finished operations. Operations that can still be resumed stay. "
                    "It does not undo anything that was done to your files.")
        ok = box.addButton("Clear finished", QMessageBox.AcceptRole)
        box.addButton("Keep them", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is ok:
            self.state.history.clear_finished()
            self.refresh()
