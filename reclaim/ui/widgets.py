"""Small reusable pieces: cards, buttons with themed icons, banners, badges, segmented control, toasts."""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetrics, QIcon, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from . import icons
from .theme import alpha, make_font, on_src_color, pal, qcolor, repolish, src_color, theme


# ------------------------------------------------------------------------------------------ helpers
class WrapLabel(QLabel):
    """A word-wrapped label that always reserves the height its text needs at the width it is given.

    Qt's box layouts work out the height of wrapped text before they know how narrow the label will be, so
    a label sitting next to a control can end up clipped. Reserving the height on resize fixes that."""

    def __init__(self, text: str = "") -> None:
        super().__init__(text)
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._reserve()

    def setText(self, text: str) -> None:
        super().setText(text)
        self._reserve()

    def _reserve(self) -> None:
        w = self.width()
        if w <= 20:
            return
        h = self.heightForWidth(w)
        if h > 0 and h != self.minimumHeight():
            self.setMinimumHeight(h)


def label(text: str = "", role: str = "", wrap: bool = False, selectable: bool = False) -> QLabel:
    lab = WrapLabel(text) if wrap else QLabel(text)
    if role:
        lab.setProperty("role", role)
    if selectable:
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lab


def align_item(item, flags) -> None:
    """Set a table item's text alignment on any supported PySide6 (newer ones want the flag, older ones an int)."""
    try:
        item.setTextAlignment(flags)
    except TypeError:
        item.setTextAlignment(int(flags))


def hrule() -> QFrame:
    f = QFrame()
    f.setProperty("rule", True)
    f.setFixedHeight(1)
    return f


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


class Card(QFrame):
    def __init__(self, parent: QWidget | None = None, margins: int = 20, spacing: int = 12, kind: str = "true") -> None:
        super().__init__(parent)
        self.setProperty("card", kind)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(margins, margins, margins, margins)
        self.body.setSpacing(spacing)


class ElidedLabel(QLabel):
    """A single-line label that shortens long text (paths) in the middle and keeps the full text as a tooltip."""

    def __init__(self, text: str = "", mode: Qt.TextElideMode = Qt.ElideMiddle, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(40)
        self.set_full_text(text)

    def set_full_text(self, text: str) -> None:
        self._full = text or ""
        self.setToolTip(self._full)
        self._apply()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._apply()

    def _apply(self) -> None:
        fm = QFontMetrics(self.font())
        super().setText(fm.elidedText(self._full, self._mode, max(10, self.width())))


class IconLabel(QLabel):
    """An icon that re-tints itself when the theme changes. `tone` names a palette attribute."""

    def __init__(self, name: str, tone: str = "ink2", size: int = 18, stroke: float = 1.9, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._name, self._tone, self._size, self._stroke = name, tone, size, stroke
        self.setFixedSize(size, size)
        self.setScaledContents(False)
        theme.changed.connect(self._paint)
        self._paint()

    def set_icon(self, name: str, tone: Optional[str] = None) -> None:
        self._name = name
        if tone:
            self._tone = tone
        self._paint()

    def _paint(self) -> None:
        self.setPixmap(icons.pixmap(self._name, getattr(pal(), self._tone), self._size, self._stroke))


_VARIANT_ICON_TONE = {"primary": "primary_text", "danger": None, "ghost": "ink2", "": "ink", "keep": "good_ink", "remove": "crit"}


class Button(QPushButton):
    """Text button with an optional themed icon. variant: '' | primary | danger | ghost."""

    def __init__(self, text: str = "", variant: str = "", icon_name: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._icon_name = icon_name
        self._variant = variant
        if variant:
            self.setProperty("variant", variant)
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(17, 17))
        theme.changed.connect(self._retint)
        self._retint()

    def set_variant(self, variant: str) -> None:
        self._variant = variant
        self.setProperty("variant", variant)
        repolish(self)
        self._retint()

    def set_icon_name(self, name: str) -> None:
        self._icon_name = name
        self._retint()

    def _retint(self) -> None:
        if not self._icon_name:
            return
        p = pal()
        if self._variant == "danger":
            normal = "#ffffff"
        else:
            tone = _VARIANT_ICON_TONE.get(self._variant, "ink")
            normal = getattr(p, tone or "ink")
        icon = QIcon()
        icon.addPixmap(icons.pixmap(self._icon_name, normal, 17), QIcon.Normal)
        icon.addPixmap(icons.pixmap(self._icon_name, p.ink3, 17), QIcon.Disabled)
        self.setIcon(icon)


class SegmentedControl(QFrame):
    """A row of mutually exclusive options. Emits the chosen key."""

    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], current: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SegHost")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for key, text in options:
            b = QPushButton(text)
            b.setProperty("seg", True)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            self._group.addButton(b)
            self._buttons[key] = b
            lay.addWidget(b)
            b.clicked.connect(lambda _=False, k=key: self._pick(k))
        self._current = ""
        self.set_current(current or (options[0][0] if options else ""), emit=False)

    def _pick(self, key: str) -> None:
        if key != self._current:
            self._current = key
            self.changed.emit(key)

    def set_current(self, key: str, emit: bool = False) -> None:
        if key in self._buttons:
            self._buttons[key].setChecked(True)
            changed = key != self._current
            self._current = key
            if emit and changed:
                self.changed.emit(key)

    def current(self) -> str:
        return self._current

    def set_text(self, key: str, text: str) -> None:
        if key in self._buttons:
            self._buttons[key].setText(text)

    def set_enabled_keys(self, keys: set[str]) -> None:
        for k, b in self._buttons.items():
            b.setEnabled(k in keys)


class SourceBadge(QWidget):
    """The identity mark for a source: a rounded square with its letter, in the source's own colour."""

    def __init__(self, src: int, size: int = 24, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.src = src
        self.setFixedSize(size, size)
        theme.changed.connect(self.update)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.NoPen)
        p.setBrush(qcolor(src_color(self.src)))
        p.drawRoundedRect(r, r.width() * 0.28, r.width() * 0.28)
        f = make_font(max(7.5, self.width() * 0.36), 700)
        p.setFont(f)
        p.setPen(qcolor(on_src_color(self.src)))
        p.drawText(r, Qt.AlignCenter, "AB"[self.src])


class StatTile(QFrame):
    def __init__(self, caption: str, value: str = "—", sub: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("card", "true")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(2)
        self.caption = label(caption, "muted")
        self.value = label(value, "value")
        self.sub = label(sub or " ", "caption")
        lay.addWidget(self.caption)
        lay.addWidget(self.value)
        lay.addWidget(self.sub)

    def set_value(self, value: str, sub: str = "") -> None:
        self.value.setText(value)
        self.sub.setText(sub or " ")   # the line is always reserved, so every tile in a row has the same height


class Banner(QFrame):
    """An inline notice. Colour never works alone: every level has its own icon and the message states what to do."""

    _LEVELS = {"info": ("info", "ink2", None), "warn": ("warn", "warn", "warn"), "error": ("error", "crit", "crit"),
               "good": ("check", "good_ink", "good")}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Banner")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 11, 14, 11)
        lay.setSpacing(11)
        self._icon = IconLabel("info", "ink2", 18)
        self._text = label("", wrap=True)
        self._text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._action = Button("", "ghost")
        self._action.hide()
        self._action_connected = False
        lay.addWidget(self._icon, 0, Qt.AlignTop)
        lay.addWidget(self._text, 1)
        lay.addWidget(self._action, 0, Qt.AlignVCenter)
        self._level = "info"
        theme.changed.connect(self._restyle)
        self.hide()

    def show_message(self, level: str, text: str, action: str = "", on_action: Optional[Callable[[], None]] = None) -> None:
        self._level = level if level in self._LEVELS else "info"
        self._text.setText(text)
        icon_name, tone, _bg = self._LEVELS[self._level]
        self._icon.set_icon(icon_name, tone)
        if self._action_connected:
            self._action.clicked.disconnect()
            self._action_connected = False
        if action and on_action:
            self._action.setText(action)
            self._action.clicked.connect(lambda: on_action())
            self._action_connected = True
            self._action.show()
        else:
            self._action.hide()
        self._restyle()
        self.show()

    def _restyle(self) -> None:
        p = pal()
        _icon, _tone, bg = self._LEVELS.get(self._level, self._LEVELS["info"])
        fill = alpha(getattr(p, bg), 0.14 if not p.dark else 0.18) if bg else p.card_alt
        self.setStyleSheet(f"QFrame#Banner {{ background: {fill}; border: none; border-radius: 10px; }}")


class EmptyState(QWidget):
    def __init__(self, icon_name: str, title: str, body: str, action: str = "", on_action: Optional[Callable[[], None]] = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignCenter)
        lay.setSpacing(8)
        ic = IconLabel(icon_name, "ink3", 34, 1.6)
        lay.addWidget(ic, 0, Qt.AlignHCenter)
        t = label(title, "h2")
        t.setAlignment(Qt.AlignCenter)
        b = label(body, "muted", wrap=True)
        b.setAlignment(Qt.AlignCenter)
        b.setMaximumWidth(420)
        lay.addWidget(t)
        lay.addWidget(b, 0, Qt.AlignHCenter)
        self.button: Optional[Button] = None
        if action and on_action:
            self.button = Button(action, "primary")
            self.button.clicked.connect(lambda: on_action())
            lay.addSpacing(6)
            lay.addWidget(self.button, 0, Qt.AlignHCenter)


class ToastHost(QWidget):
    """Short messages that confirm an event (a drive connected, a report saved). They leave on their own."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(8)
        self._lay.setAlignment(Qt.AlignBottom | Qt.AlignRight)
        self.setFixedWidth(380)
        parent.installEventFilter(self)
        self.raise_()
        self._place()

    def eventFilter(self, obj, ev) -> bool:
        if ev.type() in (QEvent.Resize, QEvent.Show):
            self._place()
        return False

    def _place(self) -> None:
        par = self.parentWidget()
        if par is None:
            return
        h = max(60, par.height() - 32)
        self.setGeometry(par.width() - self.width() - 20, 16, self.width(), h)
        self.raise_()

    def push(self, level: str, text: str, ms: int = 4500) -> None:
        card = QFrame()
        card.setObjectName("Toast")
        p = pal()
        tone = {"good": "good_ink", "warn": "warn", "error": "crit"}.get(level, "ink2")
        icon_name = {"good": "check", "warn": "warn", "error": "error"}.get(level, "info")
        card.setStyleSheet(f"QFrame#Toast {{ background: {p.card}; border: 1px solid {p.line_strong}; border-radius: 11px; }}")
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 11, 12, 11)
        row.setSpacing(10)
        row.addWidget(IconLabel(icon_name, tone, 18), 0, Qt.AlignTop)
        msg = label(text, wrap=True)
        row.addWidget(msg, 1)
        close = Button("", "ghost", "x")
        close.setFixedSize(28, 28)
        close.setToolTip("Dismiss")
        row.addWidget(close, 0, Qt.AlignTop)
        self._lay.addWidget(card)
        card.show()
        self._place()
        close.clicked.connect(lambda: self._drop(card))
        QTimer.singleShot(ms, lambda: self._drop(card))

    def _drop(self, card: QFrame) -> None:
        try:
            self._lay.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        except RuntimeError:
            pass

    def clear_all(self) -> None:
        clear_layout(self._lay)


class PageHeader(QWidget):
    def __init__(self, title: str, subtitle: str = "") -> None:
        super().__init__()
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(3)
        self.title_label = label(title, "title")
        self.subtitle_label = label(subtitle, "muted", wrap=True)
        self.subtitle_label.setVisible(bool(subtitle))
        col.addWidget(self.title_label)
        col.addWidget(self.subtitle_label)
        col.addStretch(1)
        self.row.addLayout(col, 1)

    def set_subtitle(self, text: str) -> None:
        self.subtitle_label.setText(text)
        self.subtitle_label.setVisible(bool(text))


def page_header(title: str, subtitle: str = "") -> tuple[PageHeader, QHBoxLayout]:
    """The same header on every page: a title, one sentence saying what the page is for, actions at the right."""
    host = PageHeader(title, subtitle)
    return host, host.row
