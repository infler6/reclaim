"""The confirm-then-run dialog used for every operation that changes files.

Steps: (preparing) → review → running → finished. Nothing on disk is touched before the person presses the
confirm button on the review step, and the review always says exactly what will happen and where it will go.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QProgressBar, QStackedWidget, QVBoxLayout, QWidget)

from ..core.control import Control
from ..core.executor import OpProgress
from ..core.fsutil import human_count, human_duration, human_rate, human_size
from .state import AppState
from .tasks import Task
from .theme import pal
from .widgets import Banner, Button, ElidedLabel, IconLabel, label


@dataclass
class ReviewData:
    op_id: int
    kind: str                                   # delete | merge
    title: str
    subtitle: str = ""
    facts: list = field(default_factory=list)   # (caption, value)
    notes: list = field(default_factory=list)   # (level, text)
    rows: list = field(default_factory=list)    # (path, detail)
    rows_caption: str = "Files"
    confirm_text: str = "Start"
    confirm_variant: str = "primary"
    ack_text: str = ""
    runnable: bool = True
    before_start: Optional[Callable[[], None]] = None   # runs right after the person confirms, before anything is touched


PHASES = {
    "verifying": "Checking the data",
    "copying": "Copying",
    "moving": "Moving",
    "deleting": "Removing the duplicate",
    "": "Working",
}

FINAL = {
    "completed": ("good", "check", "Finished"),
    "completed_with_errors": ("warn", "warn", "Finished, with some items left"),
    "cancelled": ("info", "stop", "Stopped"),
    "interrupted": ("warn", "warn", "Interrupted"),
    "failed": ("error", "error", "Could not finish"),
}


class OperationDialog(QDialog):
    def __init__(self, state: AppState, kind: str, *, review: Optional[ReviewData] = None,
                 prepare: Optional[Task] = None, make_review: Optional[Callable[[object], ReviewData]] = None,
                 discard_on_cancel: bool = True, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.state = state
        self._discard_on_cancel = discard_on_cancel
        self.kind = kind
        self.review: Optional[ReviewData] = review
        self.control: Optional[Control] = None
        self.task: Optional[Task] = None
        self.final_state = ""
        self._running = False
        self._close_when_done = False
        self._confirmed = False
        self.setModal(True)
        self.setMinimumWidth(700)
        self.setWindowTitle("Delete duplicates" if kind == "delete" else "Smart Merge")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 24, 26, 22)
        lay.setSpacing(0)
        self.pages = QStackedWidget()
        lay.addWidget(self.pages)
        self._build_prepare()
        self._build_review()
        self._build_run()
        self._build_done()

        if prepare is not None and make_review is not None:
            self._make_review = make_review
            self.pages.setCurrentIndex(0)
            prepare.progress.connect(self._on_prepare_progress)
            prepare.done.connect(self._on_prepared)
            prepare.failed.connect(self._on_prepare_failed)
        elif review is not None:
            self._show_review(review)

    # ------------------------------------------------------------------ pages
    def _build_prepare(self) -> None:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        v.addWidget(label("Getting ready", "h2"))
        self.prep_text = label("Checking your choices against the disk. Nothing is changed yet.", "muted", wrap=True)
        v.addWidget(self.prep_text)
        self.prep_bar = QProgressBar()
        self.prep_bar.setRange(0, 0)
        self.prep_bar.setTextVisible(False)
        self.prep_bar.setFixedHeight(10)
        v.addWidget(self.prep_bar)
        v.addSpacing(8)
        self.prep_error = Banner()
        v.addWidget(self.prep_error)
        row = QHBoxLayout()
        row.addStretch(1)
        self.prep_close = Button("Close")
        self.prep_close.clicked.connect(self.reject)
        self.prep_close.hide()
        row.addWidget(self.prep_close)
        v.addLayout(row)
        self.pages.addWidget(w)

    def _build_review(self) -> None:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(14)
        self.r_title = label("", "title")
        self.r_title.setProperty("role", "h2")
        self.r_sub = label("", "muted", wrap=True)
        v.addWidget(self.r_title)
        v.addWidget(self.r_sub)
        self.r_facts = QGridLayout()
        self.r_facts.setHorizontalSpacing(34)
        self.r_facts.setVerticalSpacing(10)
        v.addLayout(self.r_facts)
        self.r_notes = QVBoxLayout()
        self.r_notes.setSpacing(8)
        v.addLayout(self.r_notes)
        self.r_toggle = Button("Show the files", "ghost", "chevron-down")
        self.r_toggle.clicked.connect(self._toggle_rows)
        v.addWidget(self.r_toggle, 0, Qt.AlignLeft)
        self.r_list = QListWidget()
        self.r_list.setFixedHeight(180)
        self.r_list.setProperty("card", "list")
        self.r_list.hide()
        v.addWidget(self.r_list)
        self.r_ack = QCheckBox()
        self.r_ack.hide()
        self.r_ack.toggled.connect(self._sync_confirm)
        v.addWidget(self.r_ack)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch(1)
        self.r_cancel = Button("Cancel")
        self.r_cancel.clicked.connect(self.reject)
        self.r_go = Button("Start", "primary")
        self.r_go.clicked.connect(self._confirm)
        row.addWidget(self.r_cancel)
        row.addWidget(self.r_go)
        v.addLayout(row)
        self.pages.addWidget(w)

    def _build_run(self) -> None:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        self.run_title = label("Working", "h2")
        self.run_phase = label("", "muted")
        v.addWidget(self.run_title)
        v.addWidget(self.run_phase)
        self.run_bar = QProgressBar()
        self.run_bar.setRange(0, 1000)
        self.run_bar.setTextVisible(False)
        self.run_bar.setFixedHeight(10)
        v.addWidget(self.run_bar)
        top = QHBoxLayout()
        self.run_counts = label("", "h3")
        self.run_pct = label("", "muted")
        top.addWidget(self.run_counts)
        top.addStretch(1)
        top.addWidget(self.run_pct)
        v.addLayout(top)
        self.run_current = ElidedLabel("")
        self.run_current.setProperty("role", "caption")
        v.addWidget(self.run_current)
        self.run_stats = label("", "muted")
        v.addWidget(self.run_stats)
        self.run_note = Banner()
        v.addWidget(self.run_note)
        v.addSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch(1)
        self.run_pause = Button("Pause", "", "pause")
        self.run_pause.clicked.connect(self._toggle_pause)
        self.run_cancel = Button("Stop", "", "stop")
        self.run_cancel.clicked.connect(self._stop)
        row.addWidget(self.run_pause)
        row.addWidget(self.run_cancel)
        v.addLayout(row)
        self.pages.addWidget(w)

    def _build_done(self) -> None:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(12)
        self.done_icon = IconLabel("check", "good_ink", 28)
        self.done_title = label("", "h2")
        head.addWidget(self.done_icon)
        head.addWidget(self.done_title, 1)
        v.addLayout(head)
        self.done_msg = label("", "muted", wrap=True)
        v.addWidget(self.done_msg)
        self.done_facts = QGridLayout()
        self.done_facts.setHorizontalSpacing(34)
        self.done_facts.setVerticalSpacing(10)
        v.addLayout(self.done_facts)
        self.done_banner = Banner()
        v.addWidget(self.done_banner)
        v.addSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.done_history = Button("View in History", "ghost", "history")
        self.done_history.clicked.connect(self._open_history)
        self.done_retry = Button("Retry failed items", "", "refresh")
        self.done_retry.clicked.connect(self._retry)
        self.done_resume = Button("Resume", "primary", "play")
        self.done_resume.clicked.connect(self._resume)
        self.done_close = Button("Close", "primary")
        self.done_close.clicked.connect(self.accept)
        row.addWidget(self.done_history)
        row.addStretch(1)
        row.addWidget(self.done_retry)
        row.addWidget(self.done_resume)
        row.addWidget(self.done_close)
        v.addLayout(row)
        self.pages.addWidget(w)

    # ------------------------------------------------------------------ preparing
    def _on_prepare_progress(self, info) -> None:
        try:
            text, done, total = info
        except (TypeError, ValueError):
            return
        if total:
            self.prep_bar.setRange(0, 1000)
            self.prep_bar.setValue(int(1000 * done / total))
        self.prep_text.setText(f"{text}… Nothing is changed yet.")

    def _on_prepared(self, result) -> None:
        try:
            review = self._make_review(result)
        except Exception as exc:  # a failed summary must not strand the dialog
            self._on_prepare_failed(str(exc))
            return
        self._show_review(review)

    def _on_prepare_failed(self, message: str) -> None:
        self.prep_bar.hide()
        self.prep_error.show_message("error", f"Could not prepare this: {message}. Nothing was changed.")
        self.prep_close.show()

    # ------------------------------------------------------------------ review
    def _show_review(self, r: ReviewData) -> None:
        self.review = r
        self.r_title.setText(r.title)
        self.r_sub.setText(r.subtitle)
        self.r_sub.setVisible(bool(r.subtitle))
        self._fill_facts(self.r_facts, r.facts)
        while self.r_notes.count():
            it = self.r_notes.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for level, text in r.notes:
            b = Banner()
            b.show_message(level, text)
            self.r_notes.addWidget(b)
        self.r_list.clear()
        for path, detail in r.rows:
            self.r_list.addItem(QListWidgetItem(f"{path}    {detail}".strip()))
        has_rows = bool(r.rows)
        self.r_toggle.setVisible(has_rows)
        self.r_toggle.setText(f"Show the first {len(r.rows)} files" if has_rows else "")
        self.r_list.hide()
        self.r_ack.setVisible(bool(r.ack_text))
        self.r_ack.setText(r.ack_text)
        self.r_ack.setChecked(False)
        self.r_go.setText(r.confirm_text)
        self.r_go.set_variant(r.confirm_variant)
        self._sync_confirm()
        self.pages.setCurrentIndex(1)
        self.adjustSize()

    def _toggle_rows(self) -> None:
        show = not self.r_list.isVisible()
        self.r_list.setVisible(show)
        self.r_toggle.set_icon_name("chevron-down" if not show else "chevron-right")
        self.adjustSize()

    def _sync_confirm(self) -> None:
        r = self.review
        ok = bool(r and r.runnable and (not r.ack_text or self.r_ack.isChecked()))
        self.r_go.setEnabled(ok)

    @staticmethod
    def _fill_facts(grid: QGridLayout, facts: list) -> None:
        while grid.count():
            it = grid.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for i, (cap, val) in enumerate(facts):
            col = QVBoxLayout()
            box = QWidget()
            box.setLayout(col)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(0)
            col.addWidget(label(cap, "caption"))
            col.addWidget(label(val, "value"))
            grid.addWidget(box, i // 3, i % 3)

    # ------------------------------------------------------------------ running
    def _confirm(self) -> None:
        if not self.review or not self.review.runnable:
            return
        self._confirmed = True
        if self.review.before_start:
            self.review.before_start()
        self._start()

    def _start(self) -> None:
        assert self.review is not None
        self.control = Control()
        self.task = self.state.run_operation(self.review.op_id, self.control)
        self.task.progress.connect(self._on_progress)
        self.task.done.connect(self._on_done)
        self.task.failed.connect(self._on_failed)
        self._running = True
        self.run_title.setText("Deleting duplicates" if self.kind == "delete" else "Merging files")
        self.run_phase.setText("Getting ready")
        self.run_bar.setRange(0, 1000)
        self.run_bar.setValue(0)
        self.run_counts.setText("")
        self.run_pct.setText("")
        self.run_stats.setText("")
        self.run_note.hide()
        self.run_pause.setText("Pause")
        self.run_pause.set_icon_name("pause")
        self.run_pause.setEnabled(True)
        self.run_cancel.setEnabled(True)
        self.pages.setCurrentIndex(2)

    def _on_progress(self, p: OpProgress) -> None:
        self.run_phase.setText(("Paused — " if p.paused else "") + PHASES.get(p.phase, "Working"))
        frac = p.fraction
        self.run_bar.setValue(int(frac * 1000))
        self.run_pct.setText(f"{frac:.0%}")
        self.run_counts.setText(f"{human_count(p.items_processed)} of {human_count(p.items_total)} files")
        self.run_current.set_full_text(p.current)
        bits = []
        if self.kind == "merge" and p.bytes_total:
            bits.append(f"{human_size(p.bytes_done)} of {human_size(p.bytes_total)}")
        if p.rate_bps > 0:
            bits.append(human_rate(p.rate_bps))
        if p.eta_seconds is not None:
            bits.append(f"{human_duration(p.eta_seconds)} left")
        if self.kind == "delete" and p.freed_bytes:
            bits.append(f"{human_size(p.freed_bytes)} freed so far")
        if p.items_failed:
            bits.append(f"{human_count(p.items_failed)} could not be processed")
        self.run_stats.setText("   ·   ".join(bits))

    def _toggle_pause(self) -> None:
        if not self.control:
            return
        if self.control.paused:
            self.control.resume()
            self.run_pause.setText("Pause")
            self.run_pause.set_icon_name("pause")
        else:
            self.control.pause()
            self.run_pause.setText("Resume")
            self.run_pause.set_icon_name("play")

    def _stop(self) -> None:
        if self.control:
            self.control.cancel()
            self.run_cancel.setEnabled(False)
            self.run_pause.setEnabled(False)
            self.run_phase.setText("Stopping after the current file")

    def _on_failed(self, message: str) -> None:
        self._running = False
        self._show_done("failed", message)

    def _on_done(self, state: str) -> None:
        self._running = False
        self._show_done(state, "")

    # ------------------------------------------------------------------ finished
    def _show_done(self, state: str, message: str) -> None:
        self.final_state = state
        r = self.review
        op = self.state.history.get_operation(r.op_id) if r else None
        level, icon_name, title = FINAL.get(state, ("info", "info", state))
        tone = {"good": "good_ink", "warn": "warn", "error": "crit"}.get(level, "ink2")
        self.done_icon.set_icon(icon_name, tone)
        self.done_title.setText(title)
        msg = message or (op["message"] if op else "")
        self.done_msg.setText(msg)
        self.done_msg.setVisible(bool(msg))
        facts = []
        if op:
            facts.append(("Done", human_count(op["done_items"])))
            facts.append(("Left alone", human_count(op["skipped_items"])))
            facts.append(("Could not process", human_count(op["failed_items"])))
            if self.kind == "delete":
                facts.append(("Space freed", human_size(op["freed_bytes"])))
            else:
                facts.append(("Data copied", human_size(op["done_bytes"])))
                if op["freed_bytes"]:
                    facts.append(("Space freed", human_size(op["freed_bytes"])))
        self._fill_facts(self.done_facts, facts)
        self.done_resume.setVisible(state in ("cancelled", "interrupted"))
        self.done_retry.setVisible(bool(op and op["failed_items"]))
        self.done_close.set_variant("" if state in ("cancelled", "interrupted") else "primary")
        self.done_banner.hide()
        if op and op["failed_items"]:
            self.done_banner.show_message(
                "warn", "Some items were not processed. Each one was left exactly as it was. "
                        "History lists them with the reason.")
        elif state == "interrupted":
            self.done_banner.show_message(
                "warn", "Reconnect the drive if it was removed, then resume. Everything already finished is kept.")
        self.pages.setCurrentIndex(3)
        self.adjustSize()
        if self._close_when_done:
            self.accept()

    def _resume(self) -> None:
        self._start()

    def _retry(self) -> None:
        if self.review:
            self.state.history.retry_failed(self.review.op_id)
            self._start()

    def _open_history(self) -> None:
        self.accept()
        win = self.parent().window() if self.parent() else None
        if win is not None and hasattr(win, "navigate"):
            win.navigate("history")

    # ------------------------------------------------------------------ closing
    def reject(self) -> None:
        if self._running:
            self._close_when_done = True
            self._stop()
            return
        if self.review and self._discard_on_cancel and not self._confirmed and self.pages.currentIndex() in (0, 1):
            self.state.discard_operation(self.review.op_id)
        super().reject()

    def done(self, result: int) -> None:
        if self._running:
            return
        super().done(result)
