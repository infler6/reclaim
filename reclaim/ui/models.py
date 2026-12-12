"""The duplicate-group table. Rows are fetched a page at a time, so a result of a million groups opens instantly."""
from __future__ import annotations

import os
from collections import OrderedDict
from typing import Optional

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRectF, QSize, Qt
from PySide6.QtGui import QFontMetrics, QIcon, QPainter
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem

from ..core.fsutil import human_size
from ..core.models import GroupRow
from . import icons
from .state import AppState
from .theme import make_font, on_src_color, pal, qcolor, src_color

COLUMNS = ["Name", "Size", "Copies", "Where", "Reclaim", "Your choice"]
SORT_KEYS = {0: "name", 1: "size", 2: "copies", 4: "recoverable"}
ROLE_GROUP = Qt.UserRole + 1


class GroupModel(QAbstractTableModel):
    PAGE = 200
    MAX_PAGES = 80

    def __init__(self, state: AppState) -> None:
        super().__init__()
        self.state = state
        self.filters: dict = {"search": "", "category": None, "where": "all", "min_size": 0}
        self.order = "recoverable"
        self.desc = True
        self._count = 0
        self._pages: OrderedDict[int, list[GroupRow]] = OrderedDict()
        self._icons: dict[tuple, QIcon] = {}

    # ---------------------------------------------------------------- loading
    def reload(self) -> None:
        self.beginResetModel()
        self._pages.clear()
        self._icons.clear()
        self._count = self.state.store.group_count(**self.filters) if self.state.has_results else 0
        self.endResetModel()

    def set_filters(self, **kw) -> None:
        self.filters.update(kw)
        self.reload()

    def set_sort(self, column: int, order: Qt.SortOrder) -> None:
        key = SORT_KEYS.get(column)
        if key is None:
            return
        self.order, self.desc = key, order == Qt.DescendingOrder
        self.reload()

    def total(self) -> int:
        return self._count

    def group_at(self, row: int) -> Optional[GroupRow]:
        if not 0 <= row < self._count:
            return None
        page, off = divmod(row, self.PAGE)
        rows = self._pages.get(page)
        if rows is None:
            rows = self.state.store.group_page(page * self.PAGE, self.PAGE, self.order, self.desc, **self.filters)
            self._pages[page] = rows
            while len(self._pages) > self.MAX_PAGES:
                self._pages.popitem(last=False)
        else:
            self._pages.move_to_end(page)
        return rows[off] if off < len(rows) else None

    def refresh_choices(self) -> None:
        if self._count:
            self.dataChanged.emit(self.index(0, 5), self.index(self._count - 1, 5))

    # ---------------------------------------------------------------- Qt model
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else self._count

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):
        if orientation == Qt.Horizontal:
            if role == Qt.DisplayRole:
                return COLUMNS[section]
            if role == Qt.ToolTipRole:
                return {3: "Which source holds the copies, and how many",
                        4: "Space you get back by keeping just one copy",
                        5: "What happens to this group"}.get(section)
            if role == Qt.TextAlignmentRole and section in (1, 2, 4):
                return int(Qt.AlignRight | Qt.AlignVCenter)
            if role == Qt.TextAlignmentRole:
                return int(Qt.AlignLeft | Qt.AlignVCenter)
        return None

    def _choice(self, g: GroupRow) -> tuple[str, str]:
        d = self.state.decisions
        st = d.state_of(g.hash)
        if st == "skipped":
            return "skip", "Skipped"
        if st == "decided":
            keep = len(d.keep.get(g.hash, ()))
            return "check", f"Keep {keep} of {g.n}"
        return "info", "Undecided"

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        g = self.group_at(index.row())
        if g is None:
            return None
        col = index.column()
        if role == ROLE_GROUP:
            return g
        if role == Qt.DisplayRole:
            if col == 0:
                return g.name
            if col == 1:
                return human_size(g.size)
            if col == 2:
                return str(g.n)
            if col == 4:
                return human_size(g.recoverable)
            if col == 5:
                return self._choice(g)[1]
            return ""
        if role == Qt.DecorationRole:
            p = pal()
            if col == 0:
                key = (g.cat, p.name)
                ic = self._icons.get(key)
                if ic is None:
                    ic = self._icons[key] = icons.icon(icons.category_icon(g.cat), p.ink2, 18)
                return ic
            if col == 5:
                kind = self._choice(g)[0]
                tone = {"check": p.good_ink, "skip": p.ink2, "info": p.ink3}[kind]
                key = (kind, p.name)
                ic = self._icons.get(key)
                if ic is None:
                    ic = self._icons[key] = icons.icon(kind, tone, 17, 2.1)
                return ic
        if role == Qt.TextAlignmentRole:
            if col in (1, 2, 4):
                return int(Qt.AlignRight | Qt.AlignVCenter)
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        if role == Qt.ToolTipRole and col == 0:
            return f"{g.name}  ({os.path.splitext(g.name)[1][1:].upper() or 'no extension'})\n{g.n} identical copies · {human_size(g.size)} each"
        return None

    def flags(self, index: QModelIndex):
        return Qt.ItemIsEnabled | Qt.ItemIsSelectable


class WhereDelegate(QStyledItemDelegate):
    """Draws where the copies of a file live: a blue A pill and an orange B pill with the number of copies in each."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else None
        if style:
            style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        g = index.data(ROLE_GROUP)
        if g is None:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        font = make_font(8.5, 700)
        painter.setFont(font)
        fm = QFontMetrics(font)
        x = opt.rect.left() + 10
        cy = opt.rect.center().y()
        for src, n in ((0, g.na), (1, g.nb)):
            if not n:
                continue
            text = f"{'AB'[src]}×{n}"
            w = fm.horizontalAdvance(text) + 14
            r = QRectF(x, cy - 10, w, 20)
            painter.setPen(Qt.NoPen)
            painter.setBrush(qcolor(src_color(src)))
            painter.drawRoundedRect(r, 6, 6)
            painter.setPen(qcolor(on_src_color(src)))
            painter.drawText(r, Qt.AlignCenter, text)
            x += w + 5
        painter.restore()

    def sizeHint(self, option, index) -> QSize:
        return QSize(92, 40)
