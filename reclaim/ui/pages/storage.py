"""Storage selection: choose Source A and Source B, see every detected device, react when drives come and go."""
from __future__ import annotations

import os
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFileDialog, QFrame, QGridLayout, QHBoxLayout, QMenu, QVBoxLayout, QWidget)

from ...core.devices import Device
from ...core.fsutil import human_size
from ...core.sources import Source
from .. import icons
from ..charts import Segment, SegmentBar
from ..theme import pal, qcolor, src_color, theme
from ..widgets import Banner, Button, Card, ElidedLabel, IconLabel, SourceBadge, clear_layout, hrule, label, page_header
from .base import Page


def capacity_bar(device: Optional[Device], height: int = 8) -> SegmentBar:
    bar = SegmentBar(height)
    set_capacity(bar, device)
    return bar


def set_capacity(bar: SegmentBar, device: Optional[Device]) -> None:
    p = pal()
    if device is None or not device.total:
        bar.set_segments([], 0)
        return
    used_color = p.accent_data
    if device.used_fraction >= 0.95:
        used_color = p.crit
    elif device.used_fraction >= 0.88:
        used_color = p.warn
    bar.set_segments([
        Segment(device.used, used_color, "Used", f"{human_size(device.used)} · {device.used_fraction:.0%}"),
        Segment(device.free, p.track, "Free", f"{human_size(device.free)} · {1 - device.used_fraction:.0%}"),
    ], device.total)


def capacity_text(device: Optional[Device]) -> str:
    if device is None or not device.total:
        return "Capacity unknown"
    return f"{human_size(device.free)} free of {human_size(device.total)}"


def fullness_note(device: Optional[Device]) -> str:
    """Colour never works alone: a nearly full drive also says so in words."""
    if device is None or not device.total:
        return ""
    if device.used_fraction >= 0.95:
        return "Full"
    if device.used_fraction >= 0.88:
        return "Almost full"
    return ""


def chip(text: str, tone: str = "ink2") -> QFrame:
    """A small outlined tag: Read-only, System drive. Always text, never colour alone."""
    f = QFrame()
    f.setObjectName("Chip")
    lay = QHBoxLayout(f)
    lay.setContentsMargins(8, 2, 8, 2)
    lay.setSpacing(0)
    lab = label(text, "caption")
    lay.addWidget(lab)
    p = pal()
    f.setStyleSheet(f"QFrame#Chip {{ background: {p.card_alt}; border: none; border-radius: 9px; }}")
    return f


class SourceCard(Card):
    """One of the two sources. Its identity colour appears only on the badge and a thin top edge."""

    def __init__(self, page: "StoragePage", which: str) -> None:
        super().__init__(margins=20, spacing=12)
        self.page, self.which = page, which
        self.src_index = 0 if which == "a" else 1
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(SourceBadge(self.src_index, 30))
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(label(f"Source {which.upper()}", "h2"))
        self.role = label("Not chosen yet", "muted")
        col.addWidget(self.role)
        head.addLayout(col, 1)
        self.clear_btn = Button("Clear", "ghost")
        self.clear_btn.clicked.connect(lambda: page.state.clear_source(which))
        head.addWidget(self.clear_btn)
        self.body.addLayout(head)

        self.detail = QWidget()
        d = QVBoxLayout(self.detail)
        d.setContentsMargins(0, 2, 0, 0)
        d.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.kind_icon = IconLabel("hdd", "ink2", 22)
        row.addWidget(self.kind_icon, 0, Qt.AlignTop)
        names = QVBoxLayout()
        names.setSpacing(1)
        self.dev_name = label("", "h3")
        self.path = ElidedLabel("")
        self.path.setProperty("role", "muted")
        names.addWidget(self.dev_name)
        names.addWidget(self.path)
        row.addLayout(names, 1)
        d.addLayout(row)
        self.bar = SegmentBar(8)
        d.addWidget(self.bar)
        self.cap = label("", "caption")
        d.addWidget(self.cap)
        self.chips = QHBoxLayout()
        self.chips.setSpacing(6)
        self.chips.addStretch(1)
        d.addLayout(self.chips)
        self.body.addWidget(self.detail)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.folder_btn = Button("Choose a folder…", "", "folder")
        self.folder_btn.clicked.connect(self._choose_folder)
        self.device_btn = Button("Choose a device", "", "devices")
        self.device_btn.clicked.connect(self._choose_device)
        btns.addWidget(self.folder_btn)
        btns.addWidget(self.device_btn)
        btns.addStretch(1)
        self.body.addLayout(btns)
        self._style()
        theme.changed.connect(self._style)

    def _style(self) -> None:
        self.setStyleSheet(
            f"QFrame[card=\"true\"] {{ background: {pal().card}; border: 1px solid {pal().line}; border-radius: 14px; }}")

    # ---------------------------------------------------------------- actions
    def _start_dir(self) -> str:
        src = getattr(self.page.state, f"source_{self.which}")
        if src and os.path.isdir(src.path):
            return src.path
        last = self.page.state.settings.get(f"last_source_{self.which}")
        return last if last and os.path.isdir(last) else os.path.expanduser("~")

    def _choose_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, f"Choose a folder for Source {self.which.upper()}", self._start_dir())
        if path:
            self.page.state.set_source(self.which, path)

    def _choose_device(self) -> None:
        menu = QMenu(self)
        for d in self.page.state.devices:
            act = menu.addAction(icons.icon(icons.kind_icon(d.kind), pal().ink, 18), f"{d.name}   {d.mount}   ({capacity_text(d)})")
            act.triggered.connect(lambda _=False, dev=d: self.page.state.set_source(self.which, dev.mount))
        if not menu.actions():
            a = menu.addAction("No devices detected")
            a.setEnabled(False)
        menu.exec(self.device_btn.mapToGlobal(self.device_btn.rect().bottomLeft()))

    # ---------------------------------------------------------------- state
    def refresh(self, src: Optional[Source]) -> None:
        has = src is not None
        self.detail.setVisible(has)
        self.clear_btn.setVisible(has)
        self.folder_btn.setText("Change folder…" if has else "Choose a folder…")
        if not has:
            self.role.setText("Not chosen yet")
            return
        dev = src.device
        self.role.setText("Whole device" if src.whole_device else "A folder")
        self.kind_icon.set_icon(icons.kind_icon(dev.kind) if dev else "folder", "ink2")
        self.dev_name.setText(dev.name if dev else "Unknown device")
        self.path.set_full_text(src.path)
        set_capacity(self.bar, dev)
        self.cap.setText(capacity_text(dev) + (f"  ·  {dev.kind_label}" if dev else ""))
        clear_layout(self.chips)
        if fullness_note(dev):
            self.chips.addWidget(chip(fullness_note(dev)))
        if dev and dev.read_only:
            self.chips.addWidget(chip("Read-only"))
        if dev and dev.system:
            self.chips.addWidget(chip("System drive"))
        if dev and dev.removable:
            self.chips.addWidget(chip("Removable"))
        self.chips.addStretch(1)


class DeviceCard(QFrame):
    def __init__(self, page: "StoragePage", device: Device) -> None:
        super().__init__()
        self.setProperty("card", "true")
        self.page, self.device = page, device
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(9)
        top = QHBoxLayout()
        top.setSpacing(11)
        tile = QFrame()
        tile.setFixedSize(38, 38)
        tile.setStyleSheet(f"background: {pal().card_alt}; border-radius: 10px;")
        tl = QHBoxLayout(tile)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(IconLabel(icons.kind_icon(device.kind), "ink", 21), 0, Qt.AlignCenter)
        top.addWidget(tile)
        col = QVBoxLayout()
        col.setSpacing(0)
        name = ElidedLabel(device.name or device.mount, Qt.ElideRight)
        name.setProperty("role", "h3")
        sub = ElidedLabel(f"{device.mount}   ·   {device.kind_label}" + (f"   ·   {device.fs}" if device.fs else ""))
        sub.setProperty("role", "caption")
        col.addWidget(name)
        col.addWidget(sub)
        top.addLayout(col, 1)
        self.badges = QHBoxLayout()
        self.badges.setSpacing(4)
        top.addLayout(self.badges)
        lay.addLayout(top)
        lay.addWidget(capacity_bar(device))
        info = QHBoxLayout()
        info.addWidget(label(capacity_text(device), "caption"))
        info.addStretch(1)
        if fullness_note(device):
            info.addWidget(chip(fullness_note(device)))
        if device.read_only:
            info.addWidget(chip("Read-only"))
        lay.addLayout(info)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.use_a = Button("Use as A")
        self.use_b = Button("Use as B")
        self.use_a.clicked.connect(lambda: page.state.set_source("a", device.mount))
        self.use_b.clicked.connect(lambda: page.state.set_source("b", device.mount))
        btns.addWidget(self.use_a)
        btns.addWidget(self.use_b)
        btns.addStretch(1)
        lay.addLayout(btns)
        self.mark(page.state.source_a, page.state.source_b)

    def mark(self, a: Optional[Source], b: Optional[Source]) -> None:
        clear_layout(self.badges)
        for idx, src in ((0, a), (1, b)):
            if src is not None and src.device is not None and src.device.id == self.device.id:
                self.badges.addWidget(SourceBadge(idx, 22))


class DeviceGrid(QWidget):
    """Lays device cards out in as many columns as fit."""

    MIN_W = 340

    def __init__(self) -> None:
        super().__init__()
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(14)
        self._cards: list[QWidget] = []
        self._cols = 0

    def set_cards(self, cards: list[QWidget]) -> None:
        for c in self._cards:
            self._grid.removeWidget(c)
            c.setParent(None)
            c.deleteLater()
        self._cards = cards
        self._cols = 0
        self._relayout()

    def _relayout(self) -> None:
        cols = max(1, min(3, (self.width() or 900) // self.MIN_W))
        if cols == self._cols and self._grid.count() == len(self._cards):
            return
        self._cols = cols
        while self._grid.count():
            self._grid.takeAt(0)
        for i, c in enumerate(self._cards):
            self._grid.addWidget(c, i // cols, i % cols)
            c.show()
        for col in range(cols):
            self._grid.setColumnStretch(col, 1)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._relayout()


class StoragePage(Page):
    title = "Storage"

    def __init__(self, state) -> None:
        super().__init__(state)
        head, row = page_header(
            "Storage",
            "Pick two places to compare. Each can be a whole drive or a single folder. Nothing is changed while scanning.")
        self.swap_btn = Button("Swap A and B", "", "refresh")
        self.swap_btn.clicked.connect(state.swap_sources)
        self.scan_btn = Button("Start scan", "primary", "scan")
        self.scan_btn.clicked.connect(self._scan)
        row.addWidget(self.swap_btn, 0, Qt.AlignTop)
        row.addWidget(self.scan_btn, 0, Qt.AlignTop)
        self.body_layout.addWidget(head)

        cards = QHBoxLayout()
        cards.setSpacing(16)
        self.card_a = SourceCard(self, "a")
        self.card_b = SourceCard(self, "b")
        cards.addWidget(self.card_a, 1)
        cards.addWidget(self.card_b, 1)
        self.body_layout.addLayout(cards)

        self.notices = QVBoxLayout()
        self.notices.setSpacing(8)
        self.body_layout.addLayout(self.notices)

        h = QHBoxLayout()
        h.addWidget(label("Detected devices", "h2"))
        self.count = label("", "muted")
        h.addWidget(self.count)
        h.addStretch(1)
        self.refresh_btn = Button("Refresh", "ghost", "refresh")
        self.refresh_btn.clicked.connect(state.refresh_devices)
        h.addWidget(self.refresh_btn)
        self.body_layout.addLayout(h)
        self.grid = DeviceGrid()
        self.body_layout.addWidget(self.grid)
        self.waiting = label("Looking for storage devices…", "muted")
        self.body_layout.addWidget(self.waiting)
        self.body_layout.addStretch(1)

        state.sourcesChanged.connect(self.refresh_sources)
        state.devicesChanged.connect(self.refresh_devices)
        state.scanStateChanged.connect(lambda _s: self.refresh_sources())
        self.refresh_devices()
        self.refresh_sources()

    def _scan(self) -> None:
        if self.state.start_scan():
            self.go("scan")

    def refresh_devices(self) -> None:
        devices = self.state.devices
        self.waiting.setVisible(not devices)
        self.count.setText(f"{len(devices)} found" if devices else "")
        self.grid.set_cards([DeviceCard(self, d) for d in devices])
        self.refresh_sources()

    def refresh_sources(self) -> None:
        s = self.state
        self.card_a.refresh(s.source_a)
        self.card_b.refresh(s.source_b)
        for i in range(self.grid._grid.count()):
            w = self.grid._grid.itemAt(i).widget()
            if isinstance(w, DeviceCard):
                w.mark(s.source_a, s.source_b)
        problems = s.source_problems() if (s.source_a or s.source_b) else []
        clear_layout(self.notices)
        shown = 0
        for p in problems:
            # asking to choose a source is already said by the empty card; show only what needs attention
            if p.message.startswith("Choose Source"):
                continue
            b = Banner()
            b.show_message({"error": "error", "warn": "warn"}.get(p.level, "info"), p.message)
            self.notices.addWidget(b)
            shown += 1
        self.swap_btn.setEnabled(bool(s.source_a or s.source_b) and not s.scanning)
        ok = s.can_scan()
        self.scan_btn.setEnabled(ok)
        if s.scanning:
            self.scan_btn.setToolTip("A scan is already running.")
        elif ok:
            self.scan_btn.setToolTip("Scan both sources for identical files.")
        else:
            first = next((p.message for p in problems if p.blocking), "Choose both sources first.")
            self.scan_btn.setToolTip(first)
