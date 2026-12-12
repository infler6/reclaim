"""The application window: a sidebar, one page at a time, and a place for short confirmations."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (QHBoxLayout, QMainWindow, QMessageBox, QVBoxLayout, QWidget)

from .. import APP_NAME, TAGLINE
from . import icons
from .motion import MotionStack
from .pages.history import HistoryPage
from .pages.merge import MergePage
from .pages.overview import OverviewPage
from .pages.results import ResultsPage
from .pages.scan import ScanPage
from .pages.settings import SettingsPage
from .pages.storage import StoragePage
from .state import AppState
from .theme import make_font, pal, qcolor, theme
from .widgets import Button, IconLabel, ToastHost, label

NAV = [
    ("overview", "Overview", "overview"),
    ("storage", "Storage", "devices"),
    ("scan", "Scan", "scan"),
    ("results", "Results", "results"),
    ("merge", "Smart Merge", "merge"),
    ("history", "History", "history"),
    ("settings", "Settings", "settings"),
]


class NavItem(QWidget):
    clicked = Signal()

    def __init__(self, key: str, text: str, icon_name: str) -> None:
        super().__init__()
        self.key, self.text, self.icon_name = key, text, icon_name
        self.active = False
        self.badge = ""
        self._hover = False
        self._kbd = False
        self.setFixedHeight(40)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(text)
        theme.changed.connect(self.update)

    def set_active(self, on: bool) -> None:
        self.active = on
        self.update()

    def set_badge(self, text: str) -> None:
        self.badge = text
        self.update()

    def enterEvent(self, _e) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, _e) -> None:
        self._hover = False
        self.update()

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self.clicked.emit()

    def keyPressEvent(self, e) -> None:
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(e)

    def focusInEvent(self, e) -> None:
        super().focusInEvent(e)
        self._kbd = e.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
        self.update()

    def focusOutEvent(self, e) -> None:
        super().focusOutEvent(e)
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pl = pal()
        r = QRectF(10, 2, self.width() - 20, self.height() - 4)
        p.setPen(Qt.NoPen)
        if self.active:
            p.setBrush(qcolor(pl.pill))
            p.drawRoundedRect(r, 10, 10)
        elif self._hover:
            p.setBrush(qcolor("#ffffff", 0.08))
            p.drawRoundedRect(r, 10, 10)
        if self.hasFocus() and self._kbd:
            p.setPen(QPen(qcolor(pl.focus), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 9, 9)
        ink = pl.pill_text if self.active else pl.sidebar_text
        p.drawPixmap(int(r.left() + 14), int(r.center().y() - 10), icons.pixmap(self.icon_name, ink, 20, 1.9))
        p.setFont(make_font(10.5, 650 if self.active else 500))
        p.setPen(qcolor(ink))
        p.drawText(QRectF(r.left() + 46, r.top(), r.width() - 90, r.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text)
        if self.badge:
            p.setFont(make_font(9.5, 600))
            p.setPen(qcolor(pl.pill_text if self.active else pl.sidebar_muted))
            p.drawText(QRectF(r.right() - 74, r.top(), 62, r.height()), Qt.AlignVCenter | Qt.AlignRight, self.badge)


class LogoMark(QWidget):
    def __init__(self, size: int = 34) -> None:
        super().__init__()
        self.setFixedSize(size, size)
        theme.changed.connect(self.update)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pl = pal()
        icons.draw_logo(p, QRectF(0, 0, self.width(), self.height()), pl.src_a, pl.src_b, pl.ink, pl.sidebar_text)


class Sidebar(QWidget):
    navigate = Signal(str)

    def __init__(self, state: AppState) -> None:
        super().__init__()
        self.setObjectName("Sidebar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedWidth(224)
        self.state = state
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 22, 0, 18)
        lay.setSpacing(2)
        brand = QHBoxLayout()
        brand.setContentsMargins(22, 0, 18, 0)
        brand.setSpacing(11)
        brand.addWidget(LogoMark(34))
        self.name = label(APP_NAME)
        brand.addWidget(self.name, 1)
        lay.addLayout(brand)
        tagrow = QHBoxLayout()
        tagrow.setContentsMargins(22, 8, 18, 0)
        self.tag = label(TAGLINE)
        tagrow.addWidget(self.tag)
        lay.addLayout(tagrow)
        lay.addSpacing(22)
        self.items: dict[str, NavItem] = {}
        for key, text, icon_name in NAV:
            it = NavItem(key, text, icon_name)
            it.clicked.connect(lambda k=key: self.navigate.emit(k))
            self.items[key] = it
            lay.addWidget(it)
        lay.addStretch(1)
        foot = QVBoxLayout()
        foot.setContentsMargins(22, 0, 18, 0)
        foot.setSpacing(10)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.lock = IconLabel("lock", "sidebar_muted", 16)
        self.offline = label("Works offline. Your files never leave this computer.", wrap=True)
        row.addWidget(self.lock, 0, Qt.AlignTop)
        row.addWidget(self.offline, 1)
        foot.addLayout(row)
        self.mode_btn = Button("Dark mode", "ghost", "moon")
        self.mode_btn.clicked.connect(self._flip_theme)
        foot.addWidget(self.mode_btn, 0, Qt.AlignLeft)
        lay.addLayout(foot)
        self._style()
        theme.changed.connect(self._style)
        state.scanFinished.connect(lambda _s: self._badges())
        state.scanStateChanged.connect(lambda _s: self._badges())
        state.resultsChanged.connect(self._badges)
        self._badges()

    def _flip_theme(self) -> None:
        new = "light" if pal().dark else "dark"
        self.state.settings.set("theme", new)
        theme.set_mode(new)

    def _style(self) -> None:
        p = pal()
        self.setStyleSheet(
            f"QWidget#Sidebar {{ background: {p.sidebar}; }}"
            f"QWidget#Sidebar QLabel {{ background: transparent; }}")
        self.name.setStyleSheet(f"color: {p.sidebar_text}; font-size: 15pt; font-weight: 700;")
        self.tag.setStyleSheet(f"color: {p.sidebar_muted}; font-size: 8pt;")
        self.offline.setStyleSheet(f"color: {p.sidebar_muted}; font-size: 8.5pt;")
        self.mode_btn.setStyleSheet(
            f"QPushButton {{ color: {p.sidebar_text}; background: transparent; border: 1px solid transparent; padding: 7px 10px; }}"
            f"QPushButton:hover {{ background: rgba(255,255,255,0.08); }}")
        self.mode_btn.setText("Light mode" if p.dark else "Dark mode")
        self.mode_btn.set_icon_name("sun" if p.dark else "moon")
        # the ghost button icon follows the sidebar ink, not the page ink
        self.mode_btn.setIcon(icons.icon("sun" if p.dark else "moon", p.sidebar_text, 17))

    def set_current(self, key: str) -> None:
        for k, it in self.items.items():
            it.set_active(k == key)

    def _badges(self) -> None:
        s = self.state
        self.items["results"].set_badge(f"{s.summary.groups:,}" if s.summary and s.summary.groups else "")
        self.items["scan"].set_badge({"running": "Running", "paused": "Paused"}.get(s.scan_state, ""))


class MainWindow(QMainWindow):
    def __init__(self, state: AppState) -> None:
        super().__init__()
        self.state = state
        self.setWindowTitle(f"{APP_NAME} — {TAGLINE}")
        self.setMinimumSize(1160, 700)
        central = QWidget()
        central.setObjectName("Surface")
        self.setCentralWidget(central)
        h = QHBoxLayout(central)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.sidebar = Sidebar(state)
        h.addWidget(self.sidebar)
        self.stack = MotionStack()
        h.addWidget(self.stack, 1)
        self.stack.set_style(state.settings.get("motion"))

        self.pages = {
            "overview": OverviewPage(state), "storage": StoragePage(state), "scan": ScanPage(state),
            "results": ResultsPage(state), "merge": MergePage(state), "history": HistoryPage(state),
            "settings": SettingsPage(state),
        }
        self._keys = list(self.pages)
        for key in self._keys:
            page = self.pages[key]
            page.main = self
            self.stack.addWidget(page)
        self.sidebar.navigate.connect(self.navigate)
        self.toasts = ToastHost(central)
        state.notify.connect(self.toasts.push)
        state.deviceEvent.connect(self._on_device_event)
        state.settingsChanged.connect(self._on_setting)
        for i, (key, text, _ic) in enumerate(NAV, start=1):
            sc = QShortcut(QKeySequence(f"Ctrl+{i}"), self)
            sc.activated.connect(lambda k=key: self.navigate(k))
        self.navigate("overview", animate=False)
        state.flush_startup_notes()
        self._restore_geometry()

    # ---------------------------------------------------------------- navigation
    def navigate(self, key: str, animate: bool = True) -> None:
        if key not in self.pages:
            return
        idx = self._keys.index(key)
        self.sidebar.set_current(key)
        if animate:
            self.stack.go(idx)
        else:
            self.stack.setCurrentIndex(idx)
        self.pages[key].on_show()

    def current_key(self) -> str:
        return self._keys[self.stack.currentIndex()]

    # ---------------------------------------------------------------- events
    def _on_device_event(self, kind: str, name: str) -> None:
        if kind == "added":
            self.toasts.push("info", f"{name} was connected.")
        else:
            self.toasts.push("warn", f"{name} was disconnected.")

    def _on_setting(self, key: str) -> None:
        if key == "motion":
            self.stack.set_style(self.state.settings.get("motion"))
        elif key == "theme":
            theme.set_mode(self.state.settings.get("theme"))

    def _restore_geometry(self) -> None:
        g = self.state.settings.get("window") or {}
        try:
            w, h = int(g.get("w", 1320)), int(g.get("h", 840))
        except (TypeError, ValueError):
            w, h = 1320, 840
        self.resize(max(1080, w), max(700, h))

    def closeEvent(self, e) -> None:
        if self.state.scanning:
            box = QMessageBox(self)
            box.setWindowTitle("A scan is running")
            box.setText("A scan is still running. Quit and stop it? Nothing has been changed on your drives.")
            quit_btn = box.addButton("Stop scan and quit", QMessageBox.AcceptRole)
            box.addButton("Keep scanning", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is not quit_btn:
                e.ignore()
                return
        self.state.settings.set("window", {"w": self.width(), "h": self.height()})
        self.state.shutdown()
        e.accept()
