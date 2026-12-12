"""Results: every group of identical files, with previews, where each copy lives, and what to keep."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QModelIndex, QTimer, Qt
from PySide6.QtGui import QAction, QGuiApplication, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QMenu, QScrollArea, QSplitter, QStackedLayout, QStackedWidget,
                               QTableView, QVBoxLayout, QWidget)

from ...core import report
from ...core import trash as trashlib
from ...core.decisions import STRATEGIES
from ...core.fsutil import CATEGORIES, fmt_time, human_count, human_size
from ...core.models import FileRec, GroupRow, SRC_LETTER
from .. import icons
from ..dialogs import OperationDialog, ReviewData
from ..models import ROLE_GROUP, GroupModel, SORT_KEYS, WhereDelegate
from ..state import DeletePreview
from ..system import PreviewLoader, open_file, reveal
from ..theme import make_font, pal, theme
from ..widgets import (Banner, Button, ElidedLabel, EmptyState, IconLabel, SegmentedControl, SourceBadge, clear_layout,
                       hrule, label, page_header)
from .base import Page


class PreviewPane(QFrame):
    """A look at the selected copy: a thumbnail, the first lines of a text file, or an icon for everything else."""

    def __init__(self) -> None:
        super().__init__()
        self.setProperty("card", "inset")
        self.setFixedHeight(150)
        self._stack = QStackedLayout(self)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignCenter)
        self.text = QLabel()
        self.text.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.text.setMargin(12)
        f = make_font(8.5)
        f.setFamilies(["Cascadia Mono", "Consolas", "SF Mono", "Menlo", "DejaVu Sans Mono", "monospace"])
        self.text.setFont(f)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        holder = QWidget()
        hv = QVBoxLayout(holder)
        hv.setAlignment(Qt.AlignCenter)
        self.icon = IconLabel("file", "ink3", 40, 1.5)
        self.caption = label("", "muted", wrap=True)
        self.caption.setAlignment(Qt.AlignCenter)
        hv.addWidget(self.icon, 0, Qt.AlignHCenter)
        hv.addWidget(self.caption)
        for w in (self.image, self.text, holder):
            self._stack.addWidget(w)
        self.loader = PreviewLoader()
        self.loader.ready.connect(self._ready)
        self._token = 0

    def clear(self) -> None:
        self._token = self.loader.current() + 1
        self.icon.set_icon("file", "ink3")
        self.caption.setText("")
        self._stack.setCurrentIndex(2)

    def show_file(self, rec: FileRec, category: str) -> None:
        self.icon.set_icon(icons.category_icon(category), "ink3")
        self.caption.setText(f"{rec.ext.upper() or 'File'} · {human_size(rec.size)}\nNo preview for this kind of file")
        self._stack.setCurrentIndex(2)
        self._token = self.loader.request(rec.path, rec.ext, max(120, self.width() - 24), self.height() - 20)

    def _ready(self, token: int, kind: str, payload) -> None:
        if token != self._token:
            return
        if kind == "image":
            self.image.setPixmap(QPixmap.fromImage(payload))
            self._stack.setCurrentIndex(0)
        elif kind == "text":
            self.text.setText(payload)
            self._stack.setCurrentIndex(1)
        elif kind == "error":
            self.caption.setText(f"Could not preview this file.\n{payload}")
            self._stack.setCurrentIndex(2)


class CopyRow(QFrame):
    """One copy of a file: which source holds it, where it is, and whether it stays."""

    def __init__(self, detail: "GroupDetail", rec: FileRec) -> None:
        super().__init__()
        self.detail, self.rec = detail, rec
        self.setProperty("card", "inset")
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 11, 12, 11)
        lay.setSpacing(11)
        lay.addWidget(SourceBadge(rec.src, 26), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        dev = detail.state.device_of(rec.path)
        nm = ElidedLabel(rec.name, Qt.ElideMiddle)
        nm.setProperty("role", "h3")
        col.addWidget(nm)
        self.path = ElidedLabel(rec.path)
        self.path.setProperty("role", "muted")
        col.addWidget(self.path)
        where = ElidedLabel(f"Source {SRC_LETTER[rec.src]}  ·  {dev.name if dev else 'Unknown device'}", Qt.ElideRight)
        where.setProperty("role", "caption")
        col.addWidget(where)
        stamps = f"Modified {fmt_time(rec.mtime_ns)}"
        if rec.ctime_ns:   # not every file system records a creation time
            stamps += f"  ·  Created {fmt_time(rec.ctime_ns)}"
        when = ElidedLabel(stamps, Qt.ElideRight)
        when.setProperty("role", "caption")
        col.addWidget(when)
        btns = QHBoxLayout()
        btns.setContentsMargins(0, 6, 0, 0)
        btns.setSpacing(6)
        self.choice = Button("", "")
        self.choice.setMinimumWidth(132)
        self.choice.clicked.connect(self._toggle)
        btns.addWidget(self.choice)
        show = Button("", "ghost", "open")
        show.setToolTip("Show this file in its folder")
        show.setFixedWidth(40)
        show.clicked.connect(lambda: reveal(rec.path))
        btns.addWidget(show)
        btns.addStretch(1)
        col.addLayout(btns)
        lay.addLayout(col, 1)
        self.update_choice()
        self.set_selected(False)

    def set_selected(self, on: bool) -> None:
        p = pal()
        edge = f"1.5px solid {p.focus}" if on else "1.5px solid transparent"
        self.setStyleSheet(f"QFrame[card=\"inset\"] {{ background: {p.card_alt}; border: {edge}; border-radius: 10px; }}")

    def update_choice(self) -> None:
        d = self.detail.state.decisions
        h = self.detail.hash
        skipped = h in d.skipped_groups or self.rec.id in d.skipped_files
        keep = d.keep.get(h)
        if skipped:
            self.choice.setText("Skipped")
            self.choice.set_variant("")
            self.choice.set_icon_name("skip")
            self.choice.setEnabled(False)
            self.choice.setToolTip("This copy is left exactly as it is.")
            return
        self.choice.setEnabled(True)
        if not keep:
            self.choice.setText("Keep this one")
            self.choice.set_variant("")
            self.choice.set_icon_name("check")
            self.choice.setToolTip("Keep this copy and remove the others in this group.")
        elif self.rec.id in keep:
            self.choice.setText("Keeping")
            self.choice.set_variant("keep")
            self.choice.set_icon_name("check")
            self.choice.setToolTip("This copy stays. Click to remove it instead (another copy must stay).")
        else:
            self.choice.setText("Removing")
            self.choice.set_variant("remove")
            self.choice.set_icon_name("trash")
            self.choice.setToolTip("This copy will be removed after you review. Click to keep it.")

    def _toggle(self) -> None:
        self.detail.toggle(self.rec)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self.detail.select(self.rec)
        super().mousePressEvent(e)

    def contextMenuEvent(self, e) -> None:
        menu = QMenu(self)
        menu.addAction("Keep only this copy", lambda: self.detail.keep_only(self.rec))
        menu.addAction("Skip this copy", lambda: self.detail.skip_file(self.rec))
        menu.addSeparator()
        menu.addAction("Show in folder", lambda: reveal(self.rec.path))
        menu.addAction("Open file", lambda: open_file(self.rec.path))
        menu.addAction("Copy path", lambda: QGuiApplication.clipboard().setText(self.rec.path))
        menu.exec(e.globalPos())


class GroupDetail(QWidget):
    def __init__(self, state) -> None:
        super().__init__()
        self.state = state
        self.hash = ""
        self._group: Optional[GroupRow] = None
        self._rows: list[CopyRow] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.stack = QStackedWidget()
        lay.addWidget(self.stack)
        self.placeholder = EmptyState("copy", "Pick a group to see its copies",
                                      "You will see where each identical copy lives, a preview, and you can choose which one stays.")
        self.stack.addWidget(self.placeholder)
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        self.title = ElidedLabel("", Qt.ElideMiddle)
        self.title.setProperty("role", "h2")
        self.sub = label("", "muted", wrap=True)
        v.addWidget(self.title)
        v.addWidget(self.sub)
        self.preview = PreviewPane()
        v.addWidget(self.preview)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(label("Copies", "h3"))
        bar.addStretch(1)
        self.skip_btn = Button("Skip group", "ghost", "skip")
        self.skip_btn.clicked.connect(self._skip_group)
        self.clear_btn = Button("Clear", "ghost", "undo")
        self.clear_btn.setToolTip("Clear the choice for this group")
        self.clear_btn.clicked.connect(self._clear_group)
        bar.addWidget(self.skip_btn)
        bar.addWidget(self.clear_btn)
        v.addLayout(bar)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        host = QWidget()
        host.setObjectName("Surface")
        self.rows_layout = QVBoxLayout(host)
        self.rows_layout.setContentsMargins(0, 0, 4, 0)
        self.rows_layout.setSpacing(8)
        self.rows_layout.addStretch(1)
        self.scroll.setWidget(host)
        v.addWidget(self.scroll, 1)
        self.stack.addWidget(page)
        self.on_changed = lambda: None

    # ---------------------------------------------------------------- showing
    def show_group(self, g: Optional[GroupRow]) -> None:
        self._group = g
        clear_layout(self.rows_layout)
        self.rows_layout.addStretch(1)
        self._rows = []
        if g is None:
            self.hash = ""
            self.stack.setCurrentIndex(0)
            self.preview.clear()
            return
        self.hash = g.hash
        self.stack.setCurrentIndex(1)
        copies = self.state.decisions.copies(g.hash)
        self.title.set_full_text(g.name)
        self.sub.setText(f"{g.n} identical copies of {human_size(g.size)}. Keeping one frees {human_size(g.recoverable)}.")
        for rec in copies[:200]:
            row = CopyRow(self, rec)
            self._rows.append(row)
            self.rows_layout.insertWidget(self.rows_layout.count() - 1, row)
        if len(copies) > 200:
            self.rows_layout.insertWidget(self.rows_layout.count() - 1, label(f"…and {len(copies) - 200} more copies.", "muted"))
        if copies:
            self.select(copies[0])
        self._sync_buttons()

    def refresh(self) -> None:
        for r in self._rows:
            r.update_choice()
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        d = self.state.decisions
        skipped = self.hash in d.skipped_groups
        self.skip_btn.setText("Stop skipping" if skipped else "Skip group")
        self.clear_btn.setEnabled(bool(d.keep.get(self.hash)) or skipped)

    def select(self, rec: FileRec) -> None:
        for r in self._rows:
            r.set_selected(r.rec.id == rec.id)
        if self._group:
            self.title.set_full_text(rec.name)
            self.preview.show_file(rec, self._group.cat)

    # ---------------------------------------------------------------- choices
    def _changed(self) -> None:
        self.refresh()
        self.on_changed()

    def toggle(self, rec: FileRec) -> None:
        d = self.state.decisions
        if not d.keep.get(self.hash):
            d.set_keep(self.hash, [rec.id])
        elif not d.toggle_keep(self.hash, rec.id):
            self.state.notify.emit("warn", "At least one copy of every file has to stay. Pick another copy to keep first.")
            return
        self._changed()

    def keep_only(self, rec: FileRec) -> None:
        self.state.decisions.set_keep(self.hash, [rec.id])
        self._changed()

    def skip_file(self, rec: FileRec) -> None:
        d = self.state.decisions
        d.skip_file(rec.id, self.hash, rec.id not in d.skipped_files)
        self._changed()

    def _skip_group(self) -> None:
        d = self.state.decisions
        d.skip_group(self.hash, self.hash not in d.skipped_groups)
        self._changed()

    def _clear_group(self) -> None:
        d = self.state.decisions
        d.clear_group(self.hash)
        d.skip_group(self.hash, False)
        self._changed()


class ResultsPage(Page):
    title = "Results"

    def __init__(self, state) -> None:
        super().__init__(state, scrolling=False)
        self.head, row = page_header("Results", "")
        self.export_btn = Button("Export list…", "", "export")
        self.export_btn.clicked.connect(self._export)
        row.addWidget(self.export_btn, 0, Qt.AlignTop)
        self.body_layout.addWidget(self.head)

        self.stack = QStackedWidget()
        self.body_layout.addWidget(self.stack, 1)
        self.empty_none = EmptyState("results", "No results yet", "Scan two sources first. Duplicates show up here with a preview and where each copy lives.",
                                     "Choose sources", lambda: self.go("storage"))
        self.empty_clean = EmptyState("shield", "No duplicates found", "Every file in these two sources is different. There is nothing to merge or delete.",
                                      "Scan again", self._scan_again)
        self.empty_busy = EmptyState("scan", "A scan is running", "Results appear here as soon as the scan finishes.",
                                     "View scan", lambda: self.go("scan"))
        main = QWidget()
        mv = QVBoxLayout(main)
        mv.setContentsMargins(0, 0, 0, 0)
        mv.setSpacing(12)
        for w in (self.empty_none, main, self.empty_clean, self.empty_busy):
            self.stack.addWidget(w)

        # ---- filters
        f = QHBoxLayout()
        f.setSpacing(10)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search by file name or folder")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(260)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(260)
        self._debounce.timeout.connect(self._filters_changed)
        self.search.textChanged.connect(lambda _t: self._debounce.start())
        self.where = QComboBox()
        for key, text in (("all", "Copies anywhere"), ("both", "In both sources"), ("a", "Only inside Source A"), ("b", "Only inside Source B")):
            self.where.addItem(text, key)
        self.cat = QComboBox()
        self.cat.addItem("All types", None)
        for c in CATEGORIES:
            self.cat.addItem(c, c)
        self.min_size = QComboBox()
        for text, val in (("Any size", 0), ("1 MB or more", 1 << 20), ("10 MB or more", 10 << 20),
                          ("100 MB or more", 100 << 20), ("1 GB or more", 1 << 30)):
            self.min_size.addItem(text, val)
        for c in (self.where, self.cat, self.min_size):
            c.currentIndexChanged.connect(lambda _i: self._filters_changed())
        f.addWidget(self.search, 1)
        f.addWidget(self.where)
        f.addWidget(self.cat)
        f.addWidget(self.min_size)
        mv.addLayout(f)

        # ---- bulk choices
        b = QHBoxLayout()
        b.setSpacing(10)
        b.addWidget(label("Apply to", "muted"))
        self.scope = SegmentedControl([("selected", "Selected"), ("all", "All matching")], "all")
        b.addWidget(self.scope)
        self.keep_btn = Button("Choose what to keep", "", "check")
        self.keep_btn.clicked.connect(self._keep_menu)
        b.addWidget(self.keep_btn)
        self.skip_btn = Button("Skip", "", "skip")
        self.skip_btn.setToolTip("Leave these groups exactly as they are.")
        self.skip_btn.clicked.connect(lambda: self._bulk("skip"))
        self.clear_btn = Button("Clear choices", "ghost", "undo")
        self.clear_btn.clicked.connect(lambda: self._bulk("clear"))
        self.single = QAction("Also remove extra copies inside the source you keep", self)
        self.single.setCheckable(True)
        self.single.setToolTip("Off: “Keep Source A” keeps every copy that is in A. On: it keeps one copy and removes the rest.")
        b.addWidget(self.skip_btn)
        b.addWidget(self.clear_btn)
        b.addStretch(1)
        self.busy = label("", "muted")
        b.addWidget(self.busy)
        mv.addLayout(b)

        # ---- table + detail
        self.model = GroupModel(state)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.setItemDelegateForColumn(3, WhereDelegate(self.table))
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        hh = self.table.horizontalHeader()
        hh.setStretchLastSection(False)
        hh.setMinimumSectionSize(48)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for col, w in ((1, 82), (2, 64), (3, 96), (4, 84), (5, 118)):
            hh.setSectionResizeMode(col, QHeaderView.Fixed)
            hh.resizeSection(col, w)
        hh.setSectionsClickable(True)
        hh.setSortIndicatorShown(True)
        hh.setSortIndicator(4, Qt.DescendingOrder)
        hh.sortIndicatorChanged.connect(self._sort_changed)
        self._sort = (4, Qt.DescendingOrder)
        self.table.selectionModel().currentRowChanged.connect(self._current_changed)
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._sync_scope())

        table_card = QFrame()
        table_card.setProperty("card", "true")
        tv = QVBoxLayout(table_card)
        tv.setContentsMargins(6, 6, 6, 6)
        tv.addWidget(self.table)
        self.detail = GroupDetail(state)
        self.detail.on_changed = self._choices_changed
        detail_card = QFrame()
        detail_card.setProperty("card", "true")
        dv = QVBoxLayout(detail_card)
        dv.setContentsMargins(16, 16, 12, 12)
        dv.addWidget(self.detail)
        self.split = QSplitter(Qt.Horizontal)
        self.split.addWidget(table_card)
        self.split.addWidget(detail_card)
        self.split.setStretchFactor(0, 5)
        self.split.setStretchFactor(1, 3)
        self.split.setSizes([690, 370])
        detail_card.setMinimumWidth(340)
        table_card.setMinimumWidth(520)
        self.split.setChildrenCollapsible(False)
        mv.addWidget(self.split, 1)

        # ---- summary and the two actions that change files
        foot = QFrame()
        foot.setProperty("card", "true")
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(18, 12, 14, 12)
        fl.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.sum1 = label("", "h3")
        self.sum2 = label("", "muted")
        col.addWidget(self.sum1)
        col.addWidget(self.sum2)
        fl.addLayout(col, 1)
        self.merge_btn = Button("Smart Merge…", "", "merge")
        self.merge_btn.clicked.connect(lambda: self.go("merge"))
        self.delete_btn = Button("Review and delete…", "primary", "trash")
        self.delete_btn.clicked.connect(self._review_delete)
        fl.addWidget(self.merge_btn)
        fl.addWidget(self.delete_btn)
        mv.addWidget(foot)

        state.resultsChanged.connect(self._results_changed)
        state.scanStateChanged.connect(lambda _s: self._pick_page())
        state.decisionsChanged.connect(self._choices_changed)
        theme.changed.connect(self.model.reload)
        self._pick_page()

    # ---------------------------------------------------------------- page state
    def on_show(self) -> None:
        self._pick_page()

    def _pick_page(self) -> None:
        s = self.state
        if s.scanning:
            self.stack.setCurrentIndex(3)
            self.head.set_subtitle("")
        elif not s.has_results:
            self.stack.setCurrentIndex(0)
            self.head.set_subtitle("")
        elif not s.summary.groups:
            self.stack.setCurrentIndex(2)
            self.head.set_subtitle("")
        else:
            self.stack.setCurrentIndex(1)
            self.head.set_subtitle(
                f"{human_count(s.summary.groups)} groups of identical files. Choose which copy stays in each, "
                "then review before anything changes.")
        self.export_btn.setVisible(self.stack.currentIndex() == 1)

    def _results_changed(self) -> None:
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.model.filters.update(search="", category=None, where="all", min_size=0)
        for c in (self.where, self.cat, self.min_size):
            c.blockSignals(True)
            c.setCurrentIndex(0)
            c.blockSignals(False)
        self.model.reload()
        self.detail.show_group(None)
        self._pick_page()
        self._choices_changed()
        if self.model.total():
            self.table.selectRow(0)

    def _filters_changed(self) -> None:
        self.model.set_filters(search=self.search.text().strip(), category=self.cat.currentData(),
                               where=self.where.currentData(), min_size=int(self.min_size.currentData() or 0))
        self.detail.show_group(None)
        self._sync_scope()
        if self.model.total():
            self.table.selectRow(0)

    def _sort_changed(self, column: int, order: Qt.SortOrder) -> None:
        if column not in SORT_KEYS:
            hh = self.table.horizontalHeader()
            hh.blockSignals(True)
            hh.setSortIndicator(*self._sort)
            hh.blockSignals(False)
            return
        self._sort = (column, order)
        self.model.set_sort(column, order)
        self.detail.show_group(None)

    def _current_changed(self, current: QModelIndex, _prev: QModelIndex) -> None:
        g = self.model.group_at(current.row()) if current.isValid() else None
        self.detail.show_group(g)

    def _selected_hashes(self) -> list[str]:
        out = []
        for idx in self.table.selectionModel().selectedRows():
            g = self.model.group_at(idx.row())
            if g:
                out.append(g.hash)
        return out

    def _sync_scope(self) -> None:
        n_sel = len(self.table.selectionModel().selectedRows())
        self.scope.set_text("selected", f"Selected ({human_count(n_sel)})")
        self.scope.set_text("all", f"All matching ({human_count(self.model.total())})")

    # ---------------------------------------------------------------- choices
    def _choices_changed(self) -> None:
        s = self.state
        if not s.has_results or not s.summary:
            return
        self.model.refresh_choices()
        self.detail.refresh()
        d = s.decisions.summary(s.summary.groups)
        self.sum1.setText(f"{human_count(d.groups_decided)} decided   ·   {human_count(d.groups_skipped)} skipped   ·   "
                          f"{human_count(d.groups_undecided)} still to review")
        self.sum2.setText(f"{human_count(d.files_to_remove)} files marked for removal, freeing {human_size(d.bytes_to_free)}. "
                          "Nothing changes until you confirm.")
        self.delete_btn.setEnabled(d.files_to_remove > 0 and not self._busy_now)
        self.merge_btn.setEnabled(True)

    _busy_now = False

    def _set_busy(self, on: bool, text: str = "") -> None:
        self._busy_now = on
        for w in (self.keep_btn, self.skip_btn, self.clear_btn, self.delete_btn, self.scope):
            w.setEnabled(not on)
        self.busy.setText(text)
        if not on:
            self._choices_changed()

    def _keep_menu(self) -> None:
        menu = QMenu(self)
        for key, text in STRATEGIES.items():
            menu.addAction(text, lambda k=key: self._bulk(k))
        menu.addSeparator()
        menu.addAction(self.single)
        menu.exec(self.keep_btn.mapToGlobal(self.keep_btn.rect().bottomLeft()))

    def _bulk(self, action: str) -> None:
        if self._busy_now:
            return
        s = self.state
        scope_all = self.scope.current() == "all"
        selected = [] if scope_all else self._selected_hashes()
        if not scope_all and not selected:
            s.notify.emit("info", "Select one or more groups first, or switch to “All matching”.")
            return
        filters = dict(self.model.filters)
        dedupe = self.single.isChecked()
        decisions = s.decisions

        def work(task):
            hashes = s.store.all_group_hashes(**filters) if scope_all else selected
            if action in STRATEGIES:
                n = decisions.apply_strategy(hashes, action, dedupe, lambda d, t: task.progress.emit((d, t)))
            elif action == "skip":
                for h in hashes:
                    decisions.skip_group(h)
                n = len(hashes)
            else:
                for h in hashes:
                    decisions.clear_group(h)
                    decisions.skip_group(h, False)
                n = len(hashes)
            return n, len(hashes)

        self._set_busy(True, "Working…")
        task = s.background(work, "bulk-choice")
        task.progress.connect(lambda dt: self.busy.setText(f"Working… {human_count(dt[0])} of {human_count(dt[1])}"))
        task.done.connect(lambda r: self._bulk_done(action, r[0], r[1]))
        task.failed.connect(lambda m: (self._set_busy(False), s.notify.emit("error", f"That did not work: {m}")))

    def _bulk_done(self, action: str, n: int, total: int) -> None:
        self._set_busy(False)
        if action in STRATEGIES:
            msg = f"Chose what to keep in {human_count(n)} of {human_count(total)} groups."
            if n < total:
                msg += f" The other {human_count(total - n)} have no copy that fits “{STRATEGIES[action]}”. Review them yourself."
            self.state.notify.emit("good" if n else "warn", msg)
        elif action == "skip":
            self.state.notify.emit("info", f"Skipped {human_count(n)} groups. They will not be touched.")
        else:
            self.state.notify.emit("info", f"Cleared the choices for {human_count(n)} groups.")
        self.state.decisions_changed()

    # ---------------------------------------------------------------- delete flow
    def _review_delete(self) -> None:
        s = self.state
        if s.decisions.summary(s.summary.groups).files_to_remove <= 0:
            s.notify.emit("info", "Nothing is marked for removal yet. Choose what to keep first.")
            return
        task = s.prepare_delete()
        dlg = OperationDialog(s, "delete", prepare=task, make_review=self._delete_review, parent=self.window())
        dlg.exec()
        if dlg.review and dlg.final_state:
            s.apply_operation_effects(dlg.review.op_id)

    def _delete_review(self, pv: DeletePreview) -> ReviewData:
        s = self.state
        bin_ = trashlib.bin_name()
        allow_perm = bool(s.settings.get("allow_permanent_delete"))
        c = pv.counts
        notes: list = []
        permanent = 0
        recyclable = 0
        for idx in (0, 1):
            n = pv.per_source.get(idx, 0)
            if not n:
                continue
            src = s.source_a if idx == 0 else s.source_b
            where = f"Source {'AB'[idx]}" + (f" ({src.device_name})" if src and src.device else "")
            if pv.recycle_ok.get(idx, True):
                recyclable += n
                notes.append(("info", f"{human_count(n)} files from {where} go to the {bin_}, so you can restore them."))
            elif allow_perm:
                permanent += n
                notes.append(("warn", f"{human_count(n)} files on {where} cannot go to a {bin_}. They will be deleted permanently and cannot be recovered."))
            else:
                notes.append(("warn", f"{human_count(n)} files on {where} cannot go to a {bin_}, so they will be left untouched. "
                                      "To delete them anyway, allow permanent deletion in Settings."))
        if c.get("changed"):
            notes.append(("warn", f"{human_count(c['changed'])} files changed after the scan and will be left alone."))
        if c.get("missing"):
            notes.append(("info", f"{human_count(c['missing'])} files are already gone."))
        if c.get("no_keeper"):
            notes.append(("warn", f"{human_count(c['no_keeper'])} files would lose their last copy, so they will be left alone."))
        notes.append(("info", "Right before each deletion, Reclaim checks again that an identical copy still exists."
                              if s.settings.get("verify_mode") == "full"
                              else "Right before each deletion, Reclaim checks that a kept copy still exists and the file is unchanged."))
        rows = [(it["src"], human_size(it["size"])) for it in s.history.items(pv.op_id, limit=100)]
        n_ok = recyclable + permanent
        d = s.decisions.summary(s.summary.groups)
        if permanent:
            confirm, variant = f"Delete {human_count(n_ok)} files", "danger"
            ack = f"I understand that {human_count(permanent)} files will be deleted permanently."
        else:
            confirm, variant, ack = f"Move {human_count(n_ok)} files to the {bin_}", "primary", ""
        return ReviewData(
            op_id=pv.op_id, kind="delete", title=f"Remove {human_count(pv.items)} duplicate files?",
            subtitle="Only the copies you marked. At least one copy of every file stays.",
            facts=[("Files to remove", human_count(pv.items)), ("Space to free", human_size(pv.bytes_to_free)),
                   ("Groups", human_count(d.groups_decided))],
            notes=notes, rows=rows, confirm_text=confirm, confirm_variant=variant, ack_text=ack,
            runnable=n_ok > 0 and c.get("ok", 0) > 0)

    # ---------------------------------------------------------------- misc
    def _scan_again(self) -> None:
        if self.state.can_scan():
            self.state.start_scan()
            self.go("scan")
        else:
            self.go("storage")

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export the list of duplicates", "duplicates.csv", "CSV file (*.csv)")
        if not path:
            return
        task = self.state.background(lambda _t: report.export_duplicates_csv(self.state.store, path), "export")
        task.done.connect(lambda n: self.state.notify.emit("good", f"Saved {human_count(n)} rows to {path}."))
        task.failed.connect(lambda m: self.state.notify.emit("error", f"Could not save the file: {m}"))
