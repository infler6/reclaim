"""Shared page scaffolding."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QScrollArea, QVBoxLayout, QWidget

from ..state import AppState

PAD_X = 36
PAD_TOP = 30


class Page(QWidget):
    """A page owns a layout with the standard margins. `scrolling=True` wraps the body in a scroll area."""

    title = ""

    def __init__(self, state: AppState, scrolling: bool = True) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.state = state
        self.main = None  # set by MainWindow so pages can navigate
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.body = QWidget()
        self.body.setObjectName("Page")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(PAD_X, PAD_TOP, PAD_X, 28)
        self.body_layout.setSpacing(18)
        if scrolling:
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.NoFrame)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            area.setWidget(self.body)
            outer.addWidget(area)
        else:
            outer.addWidget(self.body)

    # pages override these
    def on_show(self) -> None:
        """Called each time the page becomes visible."""

    def go(self, key: str) -> None:
        if self.main is not None:
            self.main.navigate(key)
