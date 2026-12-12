"""Charts drawn with QPainter: segmented bars (capacity, composition) and ranked bars (categories).

Rules followed here (they come from the data-visualisation guidance used for this app):
* one hue per job: the A/B identity colours mean sources and nothing else; magnitude uses the ink accent
* bars are thin (14 px), anchored to the baseline, 4 px rounded at the data end, and separated by a 2 px gap
* text uses the text colours, never a series colour; every chart has a text twin (values, tooltip, table view)
* hatching marks "part of this, but redundant" so the meaning survives without colour
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from .theme import make_font, pal, qcolor, theme


@dataclass
class Segment:
    value: float
    color: str
    name: str = ""
    text: str = ""          # tooltip detail, e.g. "212 GB · 41%"
    hatch: bool = False


class SegmentBar(QWidget):
    """One horizontal bar divided into parts that add up to a whole, with 2 px gaps and rounded outer ends."""

    def __init__(self, height: int = 12, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._segments: list[Segment] = []
        self._total = 0.0
        self._h = height
        self.setFixedHeight(height)
        self.setMinimumWidth(80)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMouseTracking(True)
        theme.changed.connect(self.update)

    def set_segments(self, segments: list[Segment], total: Optional[float] = None) -> None:
        self._segments = [s for s in segments if s.value > 0] if total else list(segments)
        self._total = float(total if total is not None else sum(s.value for s in segments))
        self.update()

    def _layout(self) -> list[tuple[float, float, Segment]]:
        out, x, w = [], 0.0, float(self.width())
        if self._total <= 0:
            return out
        for s in self._segments:
            if s.value <= 0:
                continue
            seg_w = w * (s.value / self._total)
            out.append((x, x + seg_w, s))
            x += seg_w
        return out

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, w, h), min(5.0, h / 2), min(5.0, h / 2))
        if self._total <= 0 or not self._segments:
            p.fillPath(clip, qcolor(pal().track))
            return
        p.setClipPath(clip)
        parts = self._layout()
        for i, (x0, x1, seg) in enumerate(parts):
            left = x0 + (1.0 if i > 0 else 0.0)
            right = x1 - (1.0 if i < len(parts) - 1 else 0.0)
            if right - left <= 0.4:
                continue
            r = QRectF(left, 0, right - left, h)
            if seg.hatch:
                p.fillRect(r, qcolor(pal().card))
                p.fillRect(r, QBrush(qcolor(seg.color), Qt.BDiagPattern))
                p.setPen(QPen(qcolor(seg.color), 1.2))
                p.drawRect(r.adjusted(0.6, 0.6, -0.6, -0.6))
            else:
                p.fillRect(r, qcolor(seg.color))

    def mouseMoveEvent(self, e) -> None:
        x = e.position().x()
        for x0, x1, seg in self._layout():
            if x0 <= x <= x1:
                QToolTip.showText(e.globalPosition().toPoint(), f"{seg.name}\n{seg.text}" if seg.text else seg.name, self)
                return
        QToolTip.hideText()

    def leaveEvent(self, _e) -> None:
        QToolTip.hideText()


@dataclass
class RankedRow:
    label: str
    value: float
    value_text: str
    detail: str = ""        # tooltip
    cells: tuple = ()       # extra columns for the table view


class RankedBars(QWidget):
    """Categories ranked by one measure, drawn as horizontal bars; the same data can be shown as a table."""

    ROW_H = 30
    BAR_H = 14

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[RankedRow] = []
        self._headers: tuple = ()
        self._table = False
        self._hover = -1
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        theme.changed.connect(self.update)
        self._resize()

    def set_rows(self, rows: list[RankedRow], headers: tuple = ()) -> None:
        self._rows = rows
        self._headers = headers
        self._hover = -1
        self._resize()
        self.update()

    def set_table(self, on: bool) -> None:
        self._table = on
        self._resize()
        self.update()

    def _resize(self) -> None:
        extra = self.ROW_H if self._table else 0
        self.setFixedHeight(max(self.ROW_H, len(self._rows) * self.ROW_H + extra + 4))

    def sizeHint(self) -> QSize:
        return QSize(360, self.height())

    # ------------------------------------------------------------------ painting
    def _label_w(self, fm: QFontMetrics) -> int:
        return min(160, max([fm.horizontalAdvance(r.label) for r in self._rows] + [60]) + 14)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pl = pal()
        font = make_font(9.5)
        p.setFont(font)
        fm = QFontMetrics(font)
        if not self._rows:
            p.setPen(qcolor(pl.ink3))
            p.drawText(self.rect(), Qt.AlignCenter, "Nothing to show yet")
            return
        if self._table:
            self._paint_table(p, fm)
            return
        lw = self._label_w(fm)
        vw = max(fm.horizontalAdvance(r.value_text) for r in self._rows) + 6
        bar_x = lw + 6
        bar_w = max(20.0, self.width() - bar_x - vw - 12)
        top = max((r.value for r in self._rows), default=0.0) or 1.0
        for i, r in enumerate(self._rows):
            y = i * self.ROW_H
            cy = y + self.ROW_H / 2
            if i == self._hover:
                p.fillRect(QRectF(0, y + 1, self.width(), self.ROW_H - 2), qcolor(pl.hover))
            p.setPen(qcolor(pl.ink))
            p.drawText(QRectF(6, y, lw - 10, self.ROW_H), Qt.AlignVCenter | Qt.AlignLeft,
                       fm.elidedText(r.label, Qt.ElideRight, lw - 12))
            # track, then the bar: flat at the baseline, 4 px rounded at the data end
            track = QRectF(bar_x, cy - self.BAR_H / 2, bar_w, self.BAR_H)
            p.fillRect(track, qcolor(pl.track, 0.55))
            length = max(2.0, bar_w * (r.value / top)) if r.value > 0 else 0.0
            if length:
                path = QPainterPath()
                rect = QRectF(bar_x, cy - self.BAR_H / 2, length, self.BAR_H)
                rad = min(4.0, length / 2)
                path.moveTo(rect.left(), rect.top())
                path.lineTo(rect.right() - rad, rect.top())
                path.quadTo(rect.right(), rect.top(), rect.right(), rect.top() + rad)
                path.lineTo(rect.right(), rect.bottom() - rad)
                path.quadTo(rect.right(), rect.bottom(), rect.right() - rad, rect.bottom())
                path.lineTo(rect.left(), rect.bottom())
                path.closeSubpath()
                p.fillPath(path, qcolor(pl.accent_data))
            p.setPen(qcolor(pl.ink2))
            p.drawText(QRectF(self.width() - vw - 6, y, vw, self.ROW_H), Qt.AlignVCenter | Qt.AlignRight, r.value_text)

    def _paint_table(self, p: QPainter, fm: QFontMetrics) -> None:
        pl = pal()
        cols = len(self._headers) or (1 + len(self._rows[0].cells) + 1)
        headers = self._headers or ("", "")
        first_w = self._label_w(fm)
        rest_w = (self.width() - first_w - 8) / max(1, cols - 1)
        y = 0
        p.setPen(qcolor(pl.ink2))
        p.drawText(QRectF(6, y, first_w, self.ROW_H), Qt.AlignVCenter | Qt.AlignLeft, headers[0])
        for c in range(1, cols):
            p.drawText(QRectF(first_w + (c - 1) * rest_w, y, rest_w - 6, self.ROW_H), Qt.AlignVCenter | Qt.AlignRight, headers[c])
        p.setPen(QPen(qcolor(pl.line), 1))
        p.drawLine(0, self.ROW_H - 1, self.width(), self.ROW_H - 1)
        for i, r in enumerate(self._rows):
            y = (i + 1) * self.ROW_H
            p.setPen(qcolor(pl.ink))
            p.drawText(QRectF(6, y, first_w - 10, self.ROW_H), Qt.AlignVCenter | Qt.AlignLeft, r.label)
            cells = (r.value_text,) + tuple(r.cells)
            p.setPen(qcolor(pl.ink2))
            for c, text in enumerate(cells):
                p.drawText(QRectF(first_w + c * rest_w, y, rest_w - 6, self.ROW_H), Qt.AlignVCenter | Qt.AlignRight, str(text))

    # ------------------------------------------------------------------ hover
    def mouseMoveEvent(self, e) -> None:
        if self._table:
            return
        i = int(e.position().y() // self.ROW_H)
        if 0 <= i < len(self._rows):
            if i != self._hover:
                self._hover = i
                self.update()
            r = self._rows[i]
            QToolTip.showText(e.globalPosition().toPoint(), f"{r.label}\n{r.detail}" if r.detail else r.label, self)
        else:
            self.leaveEvent(None)

    def leaveEvent(self, _e) -> None:
        if self._hover != -1:
            self._hover = -1
            self.update()
        QToolTip.hideText()
