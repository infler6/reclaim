"""Overview: where you are in Compare → Consolidate → Reclaim, what a scan found, and how storage is used."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import (QFileDialog, QFrame, QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout,
                               QWidget)

from ...core import report
from ...core.analytics import Analytics
from ...core.fsutil import human_count, human_elapsed, human_size, plural
from .. import icons
from ..charts import RankedBars, RankedRow, Segment, SegmentBar
from ..theme import make_font, pal, qcolor, theme
from ..widgets import (Button, Card, ElidedLabel, IconLabel, SegmentedControl, SourceBadge, StatTile, clear_layout,
                       hrule, label, page_header)
from .base import Page
from .storage import capacity_text


class JourneyStrip(QWidget):
    """The three stages of the product as a real sequence. Each shows where this person actually is."""

    def __init__(self) -> None:
        super().__init__()
        self._steps: list[tuple[str, str, str]] = [("Compare", "todo", ""), ("Consolidate", "todo", ""), ("Reclaim", "todo", "")]
        self.setFixedHeight(104)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        theme.changed.connect(self.update)

    def set_steps(self, steps: list[tuple[str, str, str]]) -> None:
        self._steps = steps
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pl = pal()
        n = len(self._steps)
        slot = self.width() / n
        cy, r = 18.0, 12.0
        for i, (title, st, text) in enumerate(self._steps):
            cx = slot * (i + 0.5)
            if i < n - 1:
                nxt_done = st == "done"
                p.setPen(QPen(qcolor(pl.accent_data if nxt_done else pl.line_strong), 2.0, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(int(cx + r + 10), int(cy), int(slot * (i + 1.5) - r - 10), int(cy))
            if st == "done":
                p.setPen(Qt.NoPen)
                p.setBrush(qcolor(pl.accent_data))
                p.drawEllipse(QRectF(cx - r, cy - r, 2 * r, 2 * r))
                p.drawPixmap(int(cx - 8), int(cy - 8), icons.pixmap("check", pl.primary_text, 16, 3.0))
            elif st == "current":
                p.setPen(QPen(qcolor(pl.accent_data), 2.4))
                p.setBrush(qcolor(pl.card))
                p.drawEllipse(QRectF(cx - r + 1, cy - r + 1, 2 * r - 2, 2 * r - 2))
                p.setPen(Qt.NoPen)
                p.setBrush(qcolor(pl.accent_data))
                p.drawEllipse(QRectF(cx - 4.5, cy - 4.5, 9, 9))
            else:
                p.setPen(QPen(qcolor(pl.line_strong), 2.0))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QRectF(cx - r + 1, cy - r + 1, 2 * r - 2, 2 * r - 2))
            p.setFont(make_font(11.5, 700))
            p.setPen(qcolor(pl.ink if st != "todo" else pl.ink2))
            p.drawText(QRectF(slot * i + 8, cy + r + 8, slot - 16, 22), Qt.AlignHCenter | Qt.AlignTop, title)
            p.setFont(make_font(9.5))
            p.setPen(qcolor(pl.ink2))
            p.drawText(QRectF(slot * i + 14, cy + r + 30, slot - 28, 40), Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, text)


class SourceShare(QWidget):
    """One source: how much of it has an identical copy somewhere. Hatching marks the redundant part."""

    def __init__(self, src: int) -> None:
        super().__init__()
        self.src = src
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        top = QHBoxLayout()
        top.setSpacing(9)
        top.addWidget(SourceBadge(src, 22))
        self.name = ElidedLabel("")
        self.name.setProperty("role", "h3")
        top.addWidget(self.name, 1)
        self.share = label("", "muted")
        top.addWidget(self.share)
        lay.addLayout(top)
        self.bar = SegmentBar(12)
        lay.addWidget(self.bar)
        self.detail = label("", "caption")
        lay.addWidget(self.detail)

    def set_data(self, name: str, stats) -> None:
        self.name.set_full_text(name)
        if stats is None or not stats.bytes:
            self.bar.set_segments([], 0)
            self.share.setText("")
            self.detail.setText("Nothing scanned yet" if stats is None else "No files were found in this source")
            return
        color = pal().src_a if self.src == 0 else pal().src_b
        self.bar.set_segments([
            Segment(stats.unique_bytes, color, "No identical copy", f"{human_size(stats.unique_bytes)} in {human_count(stats.files - stats.duplicated_files)} files"),
            Segment(stats.duplicated_bytes, color, "Has an identical copy", f"{human_size(stats.duplicated_bytes)} in {human_count(stats.duplicated_files)} files", hatch=True),
        ], stats.bytes)
        self.share.setText(f"{stats.duplicated_fraction:.0%} has a twin")
        self.detail.setText(f"{human_size(stats.duplicated_bytes)} of {human_size(stats.bytes)} has an identical copy, in this source or the other")


class OverviewPage(Page):
    title = "Overview"

    def __init__(self, state) -> None:
        super().__init__(state)
        self.head, row = page_header("Overview", "")
        self.report_btn = Button("Save report…", "", "export")
        self.report_btn.setToolTip("Save a plain-text storage optimization report: what was found and what has been reclaimed")
        self.report_btn.clicked.connect(self._save_report)
        self.report_btn.hide()
        row.addWidget(self.report_btn, 0, Qt.AlignTop)
        self.cta = Button("Choose sources", "primary", "devices")
        self.cta.clicked.connect(self._cta)
        row.addWidget(self.cta, 0, Qt.AlignTop)
        self.body_layout.addWidget(self.head)

        journey = Card(margins=18, spacing=0)
        self.journey = JourneyStrip()
        journey.body.addWidget(self.journey)
        self.body_layout.addWidget(journey)

        # ---- the headline: what can be reclaimed, and how it splits across the two sources
        hero = Card(margins=24, spacing=0)
        hrow = QHBoxLayout()
        hrow.setSpacing(36)
        left = QVBoxLayout()
        left.setSpacing(2)
        left.addWidget(label("Can be reclaimed", "muted"))
        self.hero_value = label("—", "hero")
        left.addWidget(self.hero_value)
        self.hero_sub = label("Run a scan to see how much space is held by duplicate files.", "muted", wrap=True)
        self.hero_sub.setMaximumWidth(300)
        left.addWidget(self.hero_sub)
        left.addStretch(1)
        hrow.addLayout(left, 2)
        right = QVBoxLayout()
        right.setSpacing(16)
        self.share_a = SourceShare(0)
        self.share_b = SourceShare(1)
        right.addWidget(self.share_a)
        right.addWidget(self.share_b)
        legend = QHBoxLayout()
        legend.setSpacing(16)
        self.legend_unique = SegmentBar(10)
        self.legend_unique.setFixedWidth(30)
        self.legend_hatch = SegmentBar(10)
        self.legend_hatch.setFixedWidth(30)
        legend.addWidget(self.legend_unique)
        legend.addWidget(label("No identical copy", "caption"))
        legend.addSpacing(8)
        legend.addWidget(self.legend_hatch)
        legend.addWidget(label("Has an identical copy", "caption"))
        legend.addStretch(1)
        right.addLayout(legend)
        hrow.addLayout(right, 3)
        hero.body.addLayout(hrow)
        self.body_layout.addWidget(hero)

        # ---- headline numbers
        grid = QGridLayout()
        grid.setSpacing(14)
        self.tiles = {
            "files": StatTile("Files scanned", sub="Across both sources"),
            "bytes": StatTile("Storage scanned", sub="Total size"),
            "unique": StatTile("Unique files", sub="Distinct contents"),
            "dups": StatTile("Duplicate files", sub="Extra copies"),
            "groups": StatTile("Duplicate groups", sub="Sets of identical files"),
            "recovered": StatTile("Space reclaimed", sub="By Reclaim so far"),
        }
        for i, t in enumerate(self.tiles.values()):
            grid.addWidget(t, i // 3, i % 3)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        self.body_layout.addLayout(grid)

        # ---- charts
        charts = QHBoxLayout()
        charts.setSpacing(16)
        dev_card = Card(margins=22, spacing=12)
        dev_card.body.addWidget(label("Storage devices", "h2"))
        self.dev_sub = label("", "caption", wrap=True)
        dev_card.body.addWidget(self.dev_sub)
        self.dev_rows = QVBoxLayout()
        self.dev_rows.setSpacing(14)
        dev_card.body.addLayout(self.dev_rows)
        legend2 = QHBoxLayout()
        legend2.setSpacing(8)
        self.l_used = SegmentBar(10)
        self.l_used.setFixedWidth(26)
        self.l_hatch = SegmentBar(10)
        self.l_hatch.setFixedWidth(26)
        self.l_free = SegmentBar(10)
        self.l_free.setFixedWidth(26)
        for bar, text in ((self.l_used, "Used"), (self.l_hatch, "Duplicates that could be freed"), (self.l_free, "Free")):
            legend2.addWidget(bar)
            legend2.addWidget(label(text, "caption"))
            legend2.addSpacing(8)
        legend2.addStretch(1)
        dev_card.body.addLayout(legend2)
        dev_card.body.addStretch(1)
        charts.addWidget(dev_card, 1)

        type_card = Card(margins=22, spacing=12)
        th = QHBoxLayout()
        th.addWidget(label("File types", "h2"))
        th.addStretch(1)
        self.view_seg = SegmentedControl([("chart", "Chart"), ("table", "Table")], "chart")
        th.addWidget(self.view_seg)
        type_card.body.addLayout(th)
        ctl = QHBoxLayout()
        ctl.setSpacing(10)
        self.metric_seg = SegmentedControl([("size", "Space"), ("count", "Files")], "size")
        self.scope_seg = SegmentedControl([("all", "Everything"), ("dups", "Duplicates only")], "all")
        ctl.addWidget(self.metric_seg)
        ctl.addWidget(self.scope_seg)
        ctl.addStretch(1)
        type_card.body.addLayout(ctl)
        self.types = RankedBars()
        type_card.body.addWidget(self.types)
        self.types_empty = label("Scan two sources to see which kinds of files take the space.", "muted", wrap=True)
        type_card.body.addWidget(self.types_empty)
        type_card.body.addStretch(1)
        charts.addWidget(type_card, 1)
        self.body_layout.addLayout(charts)
        self.body_layout.addStretch(1)

        for seg in (self.view_seg, self.metric_seg, self.scope_seg):
            seg.changed.connect(lambda _k: self._render_types())
        self._a: Optional[Analytics] = None
        self._busy = False
        self._dirty = False
        for sig in (state.scanFinished, state.historyChanged, state.devicesChanged, state.resultsChanged, state.sourcesChanged):
            sig.connect(self.refresh)
        state.decisionsChanged.connect(self._render_journey)
        state.scanStateChanged.connect(lambda _s: self._render_journey())
        theme.changed.connect(self._render_all)
        self._paint_legends()
        self.refresh()

    # ---------------------------------------------------------------- data
    def on_show(self) -> None:
        self.refresh()

    def refresh(self, *_args) -> None:
        if self._busy:
            self._dirty = True
            return
        self._busy = True
        task = self.state.background(lambda _t: self.state.analytics(), "analytics")
        task.done.connect(self._apply)
        task.failed.connect(lambda _m: self._release())

    def _release(self) -> None:
        self._busy = False
        if self._dirty:
            self._dirty = False
            self.refresh()

    def _apply(self, a: Analytics) -> None:
        self._a = a
        self._render_all()
        self._release()

    # ---------------------------------------------------------------- rendering
    def _render_all(self) -> None:
        self._paint_legends()
        self._render_header()
        self._render_journey()
        self._render_hero()
        self._render_tiles()
        self._render_devices()
        self._render_types()

    def _paint_legends(self) -> None:
        p = pal()
        self.legend_unique.set_segments([Segment(1, p.ink2, "No identical copy")], 1)
        self.legend_hatch.set_segments([Segment(1, p.ink2, "Has an identical copy", hatch=True)], 1)
        self.l_used.set_segments([Segment(1, p.accent_data, "Used")], 1)
        self.l_hatch.set_segments([Segment(1, p.accent_data, "Duplicates that could be freed", hatch=True)], 1)
        self.l_free.set_segments([Segment(1, p.track, "Free")], 1)

    def _save_report(self) -> None:
        s = self.state
        path, _ = QFileDialog.getSaveFileName(self, "Save the storage optimization report",
                                              "reclaim-optimization-report.txt", "Text report (*.txt)")
        if not path:
            return
        store = s.store if s.has_results else None

        def work(_task) -> str:
            Path(path).write_text(report.optimization_report_text(store, s.history), encoding="utf-8")
            return path

        task = s.background(work, "save-report")
        task.done.connect(lambda p: s.notify.emit("good", f"Report saved to {p}."))
        task.failed.connect(lambda m: s.notify.emit("error", f"Could not save the report: {m}"))

    def _render_header(self) -> None:
        s, a = self.state, self._a
        self.report_btn.setVisible(bool((s.has_results and s.summary) or (a is not None and a.operations)))
        if s.scanning:
            self.head.set_subtitle("A scan is running. You can follow it on the Scan page.")
            self.cta.setText("View scan")
            self.cta.set_icon_name("scan")
        elif s.has_results and s.summary:
            sm = s.summary
            self.head.set_subtitle(f"Last scan: {plural(sm.files, 'file')} across both sources, finished in {human_elapsed(sm.elapsed)}.")
            if sm.groups:
                self.cta.setText("Review duplicates")
                self.cta.set_icon_name("results")
            else:
                self.cta.setText("Scan again")
                self.cta.set_icon_name("refresh")
        else:
            self.head.set_subtitle("Compare two places, keep one copy of everything, and get the space back.")
            both = s.source_a is not None and s.source_b is not None
            self.cta.setText("Start scan" if both else "Choose sources")
            self.cta.set_icon_name("scan" if both else "devices")

    def _render_journey(self) -> None:
        s, a = self.state, self._a
        compare = ("Compare", "todo", "Choose two sources and scan them")
        consolidate = ("Consolidate", "todo", "Decide what stays, then merge or delete")
        reclaim = ("Reclaim", "todo", "Space comes back when you delete or merge")
        if s.scanning:
            pr = s.scan_progress
            pct = f" · {pr.fraction:.0%}" if pr.fraction is not None else ""
            compare = ("Compare", "current", f"Scanning{pct}")
        elif s.has_results and s.summary:
            sm = s.summary
            compare = ("Compare", "done", f"{human_count(sm.files)} files compared")
            if not sm.groups:
                consolidate = ("Consolidate", "done", "Nothing to consolidate")
            else:
                d = s.decisions.summary(sm.groups)
                if d.groups_undecided == 0:
                    consolidate = ("Consolidate", "done", f"All {human_count(sm.groups)} groups reviewed")
                else:
                    consolidate = ("Consolidate", "current",
                                   f"{human_count(d.groups_undecided)} of {human_count(sm.groups)} groups still to review")
                if d.files_to_remove:
                    reclaim = ("Reclaim", "current", f"Ready to free {human_size(d.bytes_to_free)}")
        elif s.source_a and s.source_b:
            compare = ("Compare", "current", "Both sources chosen. Start the scan")
        else:
            compare = ("Compare", "current", compare[2])
        if a is not None and a.recovered_bytes > 0:
            reclaim = ("Reclaim", "done", f"{human_size(a.recovered_bytes)} reclaimed so far")
        self.journey.set_steps([compare, consolidate, reclaim])

    def _render_hero(self) -> None:
        s, a = self.state, self._a
        if a is None or not a.has_scan:
            self.hero_value.setText("—")
            self.hero_sub.setText("Run a scan to see how much space is held by duplicate files.")
            self.share_a.set_data(s.source_a.label if s.source_a else "Source A", None)
            self.share_b.set_data(s.source_b.label if s.source_b else "Source B", None)
            return
        self.hero_value.setText(human_size(a.potential_savings))
        if a.duplicate_groups:
            self.hero_sub.setText(f"By keeping one copy of each. That is {plural(a.duplicate_files, 'extra file')} "
                                  f"in {plural(a.duplicate_groups, 'group')}.")
        else:
            self.hero_sub.setText("No identical files were found between these sources.")
        self.share_a.set_data(s.source_a.label if s.source_a else "Source A", a.sources.get(0))
        self.share_b.set_data(s.source_b.label if s.source_b else "Source B", a.sources.get(1))

    def _render_tiles(self) -> None:
        a = self._a
        t = self.tiles
        if a is not None and a.has_scan:
            t["files"].set_value(human_count(a.files_scanned), "Across both sources")
            t["bytes"].set_value(human_size(a.bytes_scanned), "Total size")
            t["unique"].set_value(human_count(a.unique_files), "Distinct contents")
            t["dups"].set_value(human_count(a.duplicate_files), "Extra copies")
            t["groups"].set_value(human_count(a.duplicate_groups), f"{human_count(a.groups_in_both)} span both sources")
        else:
            for k, sub in (("files", "Across both sources"), ("bytes", "Total size"), ("unique", "Distinct contents"),
                           ("dups", "Extra copies"), ("groups", "Sets of identical files")):
                t[k].set_value("—", sub)
        rec = a.recovered_bytes if a else 0
        t["recovered"].set_value(human_size(rec), f"{human_count(a.operations)} operations run" if a and a.operations else "By Reclaim so far")

    def _render_devices(self) -> None:
        clear_layout(self.dev_rows)
        a = self._a
        devices = a.devices if a else []
        if not devices:
            self.dev_sub.setText("Looking for storage devices…")
            return
        self.dev_sub.setText("How full each drive is. Hatching shows how much of it is duplicate data.")
        p = pal()
        for du in devices[:10]:
            d = du.device
            box = QVBoxLayout()
            box.setSpacing(5)
            top = QHBoxLayout()
            top.setSpacing(8)
            top.addWidget(IconLabel(icons.kind_icon(d.kind), "ink2", 18))
            shown = d.name or d.mount
            if d.name and d.mount.rstrip("\\/").lower() not in d.name.lower():   # "Windows (C:)" already says where it is
                shown = f"{d.name}  ({d.mount})"
            nm = ElidedLabel(shown, Qt.ElideRight)
            nm.setProperty("role", "h3")
            top.addWidget(nm, 1)
            for ch, idx in (("A", 0), ("B", 1)):
                if ch in du.role:
                    top.addWidget(SourceBadge(idx, 20))
            box.addLayout(top)
            bar = SegmentBar(10)
            if d.total:
                reclaim = min(du.recoverable_bytes, d.used)
                bar.set_segments([
                    Segment(d.used - reclaim, p.accent_data, "Used", f"{human_size(d.used - reclaim)}"),
                    Segment(reclaim, p.accent_data, "Duplicates that could be freed", human_size(reclaim), hatch=True),
                    Segment(d.free, p.track, "Free", f"{human_size(d.free)} · {1 - d.used_fraction:.0%}"),
                ], d.total)
            box.addWidget(bar)
            extra = f"  ·  {human_size(du.recoverable_bytes)} in duplicates" if du.recoverable_bytes else ""
            box.addWidget(label(capacity_text(d) + extra, "caption"))
            host = QWidget()
            host.setLayout(box)
            self.dev_rows.addWidget(host)

    def _render_types(self) -> None:
        a = self._a
        has = bool(a and a.has_scan and a.categories)
        self.types.setVisible(has)
        self.types_empty.setVisible(not has)
        self.metric_seg.setEnabled(has)
        self.scope_seg.setEnabled(has)
        self.view_seg.setEnabled(has)
        if not has:
            return
        metric, scope, table = self.metric_seg.current(), self.scope_seg.current(), self.view_seg.current() == "table"
        cats = a.categories
        total_b = sum(c.bytes for c in cats) or 1
        total_n = sum(c.files for c in cats) or 1
        rows: list[RankedRow] = []
        for c in cats:
            if scope == "all":
                value = c.bytes if metric == "size" else c.files
                text = human_size(c.bytes) if metric == "size" else human_count(c.files)
                share = (c.bytes / total_b) if metric == "size" else (c.files / total_n)
                detail = f"{human_count(c.files)} files · {human_size(c.bytes)} · {share:.0%} of everything scanned"
            else:
                value = c.recoverable_bytes if metric == "size" else c.duplicate_files
                text = human_size(c.recoverable_bytes) if metric == "size" else human_count(c.duplicate_files)
                detail = f"{human_count(c.duplicate_files)} extra copies · {human_size(c.recoverable_bytes)} could be reclaimed"
            if value <= 0 and scope == "dups":
                continue
            rows.append(RankedRow(c.name, float(value), text, detail,
                                  cells=(human_size(c.bytes), human_count(c.duplicate_files), human_size(c.recoverable_bytes))))
        rows.sort(key=lambda r: -r.value)
        if table:
            # the table twin always shows every measure, so no one has to switch views to read a number
            full = [RankedRow(c.name, 0, human_count(c.files), "",
                              cells=(human_size(c.bytes), human_count(c.duplicate_files), human_size(c.recoverable_bytes)))
                    for c in cats]
            self.types.set_rows(full, ("Type", "Files", "Space", "Extra copies", "Reclaimable"))
        else:
            self.types.set_rows(rows)
        self.types.set_table(table)

    def _cta(self) -> None:
        s = self.state
        if s.scanning:
            self.go("scan")
        elif s.has_results and s.summary:
            if s.summary.groups:
                self.go("results")
            elif s.can_scan():
                s.start_scan()
                self.go("scan")
            else:
                self.go("storage")
        elif s.source_a and s.source_b and s.can_scan():
            s.start_scan()
            self.go("scan")
        else:
            self.go("storage")
