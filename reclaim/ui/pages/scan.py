"""Scan workspace: live progress for the comparison, then the headline result."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QProgressBar, QSizePolicy, QStackedLayout, QVBoxLayout, QWidget

from ...core.fsutil import human_count, human_duration, human_elapsed, human_rate, human_size, plural
from ...core.models import Progress
from .. import icons
from ..theme import make_font, pal, qcolor, theme
from ..widgets import Banner, Button, Card, ElidedLabel, EmptyState, StatTile, label, page_header
from .base import Page

STAGES = [("discover", "Find files"), ("sizes", "Compare sizes"), ("fingerprint", "Quick check"),
          ("hash", "Verify content"), ("finalize", "Build results")]
SKIP_LABELS = {
    "links": "shortcuts and links", "excluded": "excluded folders", "system": "system folders",
    "hidden": "hidden items", "other_device": "other drives mounted inside a source",
    "partial": "unfinished transfers", "small": "files below the minimum size", "cloud": "online-only cloud files",
}


class StageTracker(QWidget):
    """The five steps of a scan in order. Done steps are filled, the current one is ringed, the rest are hollow."""

    def __init__(self) -> None:
        super().__init__()
        self._index = -1
        self._finished = False
        self.setFixedHeight(66)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        theme.changed.connect(self.update)

    def set_stage(self, stage: str, finished: bool = False) -> None:
        keys = [k for k, _ in STAGES]
        if stage in keys:
            self._index = keys.index(stage)
        elif stage == "done":
            self._index = len(STAGES)
        elif stage == "idle":
            self._index = -1
        self._finished = finished or stage == "done"
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pl = pal()
        n = len(STAGES)
        slot = self.width() / n
        cy, r = 16.0, 9.0
        for i, (_k, text) in enumerate(STAGES):
            cx = slot * (i + 0.5)
            done = i < self._index or self._finished
            current = i == self._index and not self._finished
            if i < n - 1:
                x0, x1 = cx + r + 6, slot * (i + 1.5) - r - 6
                p.setPen(QPen(qcolor(pl.accent_data if i < self._index or self._finished else pl.line_strong), 2.0,
                              Qt.SolidLine, Qt.RoundCap))
                p.drawLine(int(x0), int(cy), int(x1), int(cy))
            if done:
                p.setPen(Qt.NoPen)
                p.setBrush(qcolor(pl.accent_data))
                p.drawEllipse(QRectF(cx - r, cy - r, 2 * r, 2 * r))
                p.drawPixmap(int(cx - 6), int(cy - 6), icons.pixmap("check", pl.primary_text, 12, 3.2))
            elif current:
                p.setPen(QPen(qcolor(pl.accent_data), 2.2))
                p.setBrush(qcolor(pl.card))
                p.drawEllipse(QRectF(cx - r + 1, cy - r + 1, 2 * r - 2, 2 * r - 2))
                p.setPen(Qt.NoPen)
                p.setBrush(qcolor(pl.accent_data))
                p.drawEllipse(QRectF(cx - 3.5, cy - 3.5, 7, 7))
            else:
                p.setPen(QPen(qcolor(pl.line_strong), 2.0))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QRectF(cx - r + 1, cy - r + 1, 2 * r - 2, 2 * r - 2))
            p.setFont(make_font(9.5, 650 if current else 500))
            p.setPen(qcolor(pl.ink if current else (pl.ink2 if done else pl.ink3)))
            p.drawText(QRectF(slot * i, cy + r + 8, slot, 22), Qt.AlignHCenter | Qt.AlignTop, text)


class ScanPage(Page):
    title = "Scan"

    def __init__(self, state) -> None:
        super().__init__(state)
        self.head, row = page_header("Scan", "")
        self.pause_btn = Button("Pause", "", "pause")
        self.cancel_btn = Button("Cancel scan", "", "stop")
        self.again_btn = Button("Scan again", "", "refresh")
        self.review_btn = Button("Review duplicates", "primary", "results")
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.cancel_btn.clicked.connect(state.cancel_scan)
        self.again_btn.clicked.connect(self._again)
        self.review_btn.clicked.connect(lambda: self.go("results"))
        for b in (self.pause_btn, self.cancel_btn, self.again_btn, self.review_btn):
            row.addWidget(b, 0, Qt.AlignTop)
        self.body_layout.addWidget(self.head)

        self.stack_host = QWidget()
        self.stack = QStackedLayout(self.stack_host)
        self.stack.setContentsMargins(0, 0, 0, 0)
        self.body_layout.addWidget(self.stack_host, 1)

        self.empty = EmptyState("scan", "Nothing scanned yet",
                                "Choose two sources on the Storage page, then start a scan. Reclaim only reads files while it compares them.",
                                "Choose sources", lambda: self.go("storage"))
        self.stack.addWidget(self.empty)

        live = QWidget()
        lv = QVBoxLayout(live)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(16)
        self.banner = Banner()
        lv.addWidget(self.banner)
        track_card = Card(margins=22, spacing=10)
        self.tracker = StageTracker()
        track_card.body.addWidget(self.tracker)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(10)
        track_card.body.addWidget(self.bar)
        info = QHBoxLayout()
        self.stage_text = label("", "h3")
        self.percent = label("", "muted")
        info.addWidget(self.stage_text)
        info.addStretch(1)
        info.addWidget(self.percent)
        track_card.body.addLayout(info)
        self.current = ElidedLabel("")
        self.current.setProperty("role", "caption")
        track_card.body.addWidget(self.current)
        lv.addWidget(track_card)

        grid = QGridLayout()
        grid.setSpacing(14)
        self.t_found = StatTile("Files found")
        self.t_compared = StatTile("Files compared")
        self.t_dups = StatTile("Duplicates found")
        self.t_space = StatTile("Space you can reclaim")
        self.t_eta = StatTile("Time left")
        self.t_elapsed = StatTile("Time elapsed")
        for i, t in enumerate((self.t_found, self.t_compared, self.t_dups, self.t_space, self.t_eta, self.t_elapsed)):
            grid.addWidget(t, i // 3, i % 3)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        lv.addLayout(grid)
        self.notes = label("", "caption", wrap=True)
        lv.addWidget(self.notes)
        lv.addStretch(1)
        self.stack.addWidget(live)

        state.scanStateChanged.connect(self._on_state)
        state.scanProgress.connect(self._on_progress)
        state.scanFinished.connect(self._on_finished)
        self._on_state(state.scan_state)

    # ---------------------------------------------------------------- actions
    def _toggle_pause(self) -> None:
        if self.state.scan_state == "paused":
            self.state.resume_scan()
        else:
            self.state.pause_scan()

    def _again(self) -> None:
        if self.state.can_scan():
            self.state.start_scan()
        else:
            self.go("storage")

    # ---------------------------------------------------------------- state
    def _set_subtitle(self, text: str) -> None:
        self.head.set_subtitle(text)

    def _on_state(self, st: str) -> None:
        running, paused = st == "running", st == "paused"
        self.pause_btn.setVisible(running or paused)
        self.pause_btn.setText("Resume" if paused else "Pause")
        self.pause_btn.set_icon_name("play" if paused else "pause")
        self.cancel_btn.setVisible(running or paused)
        self.again_btn.setVisible(st in ("done", "cancelled", "failed"))
        self.review_btn.setVisible(st == "done" and bool(self.state.summary and self.state.summary.groups))
        if st == "idle":
            self.stack.setCurrentIndex(0)
            self._set_subtitle("Compare two sources and find files with identical content.")
            return
        self.stack.setCurrentIndex(1)
        self.banner.hide()
        if running:
            self._set_subtitle("Reading both sources. You can leave this page; the scan keeps going.")
        elif paused:
            self._set_subtitle("Paused. Nothing is read until you resume.")
        elif st == "cancelled":
            self._set_subtitle("The scan was cancelled, so there are no results.")
            self.tracker.set_stage(self.state.scan_progress.stage if self.state.scan_progress.stage in dict(STAGES) else "idle")
            self.banner.show_message("info", "Scan cancelled. Nothing was changed. Start another scan whenever you are ready.")
        elif st == "failed":
            self._set_subtitle("The scan stopped because of an error.")
            self.banner.show_message("error", f"The scan could not finish: {self.state.scan_error}. Nothing was changed.")
        if st in ("running", "paused"):
            self._on_progress(self.state.scan_progress)

    def _on_progress(self, p: Progress) -> None:
        self.tracker.set_stage(p.stage)
        self.stage_text.setText(("Paused — " if p.paused else "") + p.stage_label)
        frac = p.fraction
        if frac is None:
            self.bar.setRange(0, 0) if not p.paused else self.bar.setRange(0, 1000)
            self.percent.setText(f"{human_count(p.dirs_scanned)} folders read")
        else:
            if self.bar.maximum() == 0:
                self.bar.setRange(0, 1000)
            self.bar.setValue(int(frac * 1000))
            self.percent.setText(f"{frac:.0%}")
        self.current.set_full_text(p.current_path)
        self.t_found.set_value(human_count(p.files_discovered), human_size(p.bytes_discovered))
        if p.files_to_check:
            self.t_compared.set_value(human_count(p.files_checked), f"of {human_count(p.files_to_check)} that could match")
        else:
            self.t_compared.set_value("—", "Starts after files are found")
        self.t_dups.set_value(human_count(p.duplicate_files), f"in {human_count(p.duplicate_groups)} groups")
        self.t_space.set_value(human_size(p.recoverable_bytes))
        if p.eta_seconds is not None:
            self.t_eta.set_value(human_duration(p.eta_seconds), human_rate(p.rate_bps) if p.rate_bps else "")
        else:
            self.t_eta.set_value("Working it out…" if p.stage in ("hash", "fingerprint") else "—")
        self.t_elapsed.set_value(human_duration(p.elapsed), f"{human_count(p.errors)} unreadable" if p.errors else "")
        if p.errors:
            self.notes.setText(f"{human_count(p.errors)} files or folders could not be read (for example, no permission). "
                               "They are skipped and listed in the log.")
        else:
            self.notes.setText("")

    def _on_finished(self, s) -> None:
        self.tracker.set_stage("done", finished=True)
        self.bar.setRange(0, 1000)
        self.bar.setValue(1000)
        self.percent.setText("100%")
        self.stage_text.setText("Finished")
        self.current.set_full_text("")
        if s.groups:
            self.banner.show_message(
                "good", f"Found {plural(s.groups, 'group')} of identical files in {human_elapsed(s.elapsed)}. "
                        f"{human_size(s.recoverable_bytes)} can be reclaimed by keeping one copy of each.")
            self._set_subtitle("Done. Review what was found before anything is changed.")
        else:
            self.banner.show_message("good", f"No identical files were found between these sources ({plural(s.files, 'file')} compared).")
            self._set_subtitle("Done. These sources have no duplicates.")
        self.t_found.set_value(human_count(s.files), human_size(s.bytes))
        self.t_compared.set_value(human_count(s.hashed_files), f"read in full ({human_size(s.hashed_bytes)})")
        self.t_dups.set_value(human_count(s.redundant_files), f"in {human_count(s.groups)} groups")
        self.t_space.set_value(human_size(s.recoverable_bytes))
        self.t_eta.set_value("Done")
        self.t_elapsed.set_value(human_elapsed(s.elapsed))
        parts = [f"{SKIP_LABELS.get(k, k)} ({human_count(n)})" for k, n in sorted(s.skipped.items(), key=lambda kv: -kv[1]) if n]
        notes = []
        if parts:
            notes.append("Left out on purpose: " + ", ".join(parts) + ".")
        if s.errors:
            notes.append(f"{plural(s.errors, 'file')} could not be read and {'was' if s.errors == 1 else 'were'} left out.")
        self.notes.setText(" ".join(notes))
        self.review_btn.setVisible(bool(s.groups))
