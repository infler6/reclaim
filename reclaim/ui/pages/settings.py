"""Settings: appearance, how scans behave, how careful operations are, and where the data lives."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLineEdit, QMessageBox, QVBoxLayout, QWidget

from ... import APP_NAME, POSITIONING, TAGLINE, VERSION
from ...core import trash as trashlib
from ...core.appdirs import app_data_dir, logs_dir
from ...core.fsutil import human_count
from ..system import open_folder
from ..widgets import Button, Card, SegmentedControl, hrule, label, page_header
from .base import Page


class SettingRow(QWidget):
    def __init__(self, title: str, description: str, control: QWidget) -> None:
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 4, 0, 4)
        row.setSpacing(24)
        col = QVBoxLayout()
        col.setSpacing(1)
        col.addStretch(1)   # keeps the title and its description together, centred against the control
        col.addWidget(label(title, "h3"))
        if description:
            col.addWidget(label(description, "muted", wrap=True))
        col.addStretch(1)
        row.addLayout(col, 1)
        row.addWidget(control, 0, Qt.AlignVCenter | Qt.AlignRight)


def section(title: str, rows: list[QWidget]) -> Card:
    card = Card(margins=22, spacing=10)
    card.body.addWidget(label(title, "h2"))
    for i, r in enumerate(rows):
        if i:
            card.body.addWidget(hrule())
        card.body.addWidget(r)
    return card


class SettingsPage(Page):
    title = "Settings"

    def __init__(self, state) -> None:
        super().__init__(state)
        s = state.settings
        head, _row = page_header("Settings", "Changes apply right away.")
        self.body_layout.addWidget(head)
        box = QVBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(16)
        host = QWidget()
        host.setLayout(box)
        host.setMaximumWidth(860)
        self.body_layout.addWidget(host)

        # ---- appearance
        theme_seg = SegmentedControl([("system", "Match my system"), ("light", "Light"), ("dark", "Dark")], s.get("theme"))
        theme_seg.changed.connect(lambda k: s.set("theme", k))
        motion_seg = SegmentedControl([("slide", "Slide"), ("fade", "Fade")], s.get("motion"))
        motion_seg.changed.connect(lambda k: s.set("motion", k))
        box.addWidget(section("Appearance", [
            SettingRow("Theme", "Light or dark, or follow the system.", theme_seg),
            SettingRow("Page transition", "How a page appears when you switch. Turned off automatically if your system disables animations.", motion_seg),
        ]))

        # ---- scanning
        min_size = QComboBox()
        for text, val in (("Include everything", 0), ("Ignore empty files", 1), ("Ignore files under 1 KB", 1024),
                          ("Ignore files under 100 KB", 100 * 1024), ("Ignore files under 1 MB", 1 << 20)):
            min_size.addItem(text, val)
        min_size.setCurrentIndex(max(0, min_size.findData(int(s.get("min_size_bytes") or 0))))
        min_size.currentIndexChanged.connect(lambda _i: s.set("min_size_bytes", int(min_size.currentData())))
        hidden = QCheckBox()
        hidden.setChecked(bool(s.get("skip_hidden")))
        hidden.toggled.connect(lambda v: s.set("skip_hidden", bool(v)))
        sysdirs = QCheckBox()
        sysdirs.setChecked(bool(s.get("skip_system_dirs")))
        sysdirs.toggled.connect(lambda v: s.set("skip_system_dirs", bool(v)))
        excl = QLineEdit(", ".join(s.get("exclude_names") or []))
        excl.setPlaceholderText("for example: node_modules, .git")
        excl.setMinimumWidth(240)
        excl.editingFinished.connect(lambda: s.set("exclude_names", [p.strip() for p in excl.text().split(",") if p.strip()]))
        threads = QComboBox()
        for text, val in (("Automatic", 0), ("1", 1), ("2", 2), ("4", 4), ("8", 8)):
            threads.addItem(text, val)
        threads.setCurrentIndex(max(0, threads.findData(int(s.get("hash_threads") or 0))))
        threads.currentIndexChanged.connect(lambda _i: s.set("hash_threads", int(threads.currentData())))
        cache = QCheckBox()
        cache.setChecked(bool(s.get("use_hash_cache")))
        cache.toggled.connect(lambda v: s.set("use_hash_cache", bool(v)))
        self.cache_btn = Button("", "")
        self.cache_btn.clicked.connect(self._clear_cache)
        cache_row = QWidget()
        cr = QHBoxLayout(cache_row)
        cr.setContentsMargins(0, 0, 0, 0)
        cr.setSpacing(10)
        cr.addWidget(self.cache_btn)
        cr.addWidget(cache)
        box.addWidget(section("Scanning", [
            SettingRow("Small files", "Tiny files rarely free useful space, and skipping them makes scans faster.", min_size),
            SettingRow("Skip hidden files", "Leave out files and folders marked hidden.", hidden),
            SettingRow("Skip system folders", "Operating-system and program folders are never worth deduplicating.", sysdirs),
            SettingRow("Skip folders named", "Folder names to ignore anywhere in a source, separated by commas.", excl),
            SettingRow("Reading speed", "How many files are read at the same time. Automatic suits most drives; use 1 for old spinning disks.", threads),
            SettingRow("Remember file fingerprints", "A later scan skips reading files that have not changed. This only speeds up scanning. "
                                                      "It never replaces the checks made right before a file is changed.", cache_row),
        ]))

        # ---- safety
        verify = SegmentedControl([("full", "Compare content"), ("quick", "Size and date")], s.get("verify_mode"))
        verify.changed.connect(lambda k: s.set("verify_mode", k))
        self.perm = QCheckBox()
        self.perm.setChecked(bool(s.get("allow_permanent_delete")))
        self.perm.clicked.connect(self._perm_clicked)
        bin_ = trashlib.bin_name()
        orig = QCheckBox()
        orig.setChecked(bool(s.get("move_originals_to_trash")))
        orig.toggled.connect(lambda v: s.set("move_originals_to_trash", bool(v)))
        cleanup = QCheckBox()
        cleanup.setChecked(bool(s.get("cleanup_empty_dirs")))
        cleanup.toggled.connect(lambda v: s.set("cleanup_empty_dirs", bool(v)))
        box.addWidget(section("Safety", [
            SettingRow("Check before changing a file",
                       "“Compare content” reads the file and its kept twin again right before deleting. “Size and date” is faster and "
                       "checks only that nothing changed since the scan.", verify),
            SettingRow("Allow permanent deletion",
                       f"Drives without a {bin_} (USB sticks, SD cards, network shares) cannot restore deleted files. "
                       "While this is off, those files are never deleted.", self.perm),
            SettingRow("After a move, send originals to the " + bin_, "Default for Smart Merge when moving instead of copying.", orig),
            SettingRow("After a move, remove empty folders", "Default for Smart Merge when moving.", cleanup),
        ]))

        # ---- data
        open_data = Button("Open", "", "open")
        open_data.clicked.connect(lambda: open_folder(str(app_data_dir())))
        open_logs = Button("Open", "", "open")
        open_logs.clicked.connect(lambda: open_folder(str(logs_dir())))
        box.addWidget(section("Your data", [
            SettingRow("Where Reclaim keeps its records", f"{app_data_dir()}\nScan results, history and settings. Nothing is sent anywhere.", open_data),
            SettingRow("Logs", "Errors and what was done, for troubleshooting. They stay on this computer.", open_logs),
        ]))

        about = Card(margins=22, spacing=4)
        about.body.addWidget(label(f"{APP_NAME} {VERSION}", "h2"))
        about.body.addWidget(label(TAGLINE, "h3"))
        about.body.addWidget(label(f"{POSITIONING} It works fully offline: no account, no tracking, and no network access.", "muted", wrap=True))
        box.addWidget(about)
        self.body_layout.addStretch(1)
        self._cache_label()
        state.historyChanged.connect(self._cache_label)

    def on_show(self) -> None:
        self._cache_label()

    def _cache_label(self) -> None:
        try:
            n = self.state.cache.count()
        except Exception:
            n = 0
        self.cache_btn.setText(f"Clear ({human_count(n)})")
        self.cache_btn.setEnabled(n > 0)

    def _clear_cache(self) -> None:
        self.state.cache.clear()
        self._cache_label()
        self.state.notify.emit("info", "Remembered fingerprints cleared. The next scan reads every file again.")

    def _perm_clicked(self, checked: bool) -> None:
        if not checked:
            self.state.settings.set("allow_permanent_delete", False)
            return
        bin_ = trashlib.bin_name()
        box = QMessageBox(self)
        box.setWindowTitle("Allow permanent deletion?")
        box.setText(f"Files on drives without a {bin_} will be deleted for good. You will not be able to restore them. "
                    "You still review and confirm every deletion first.")
        ok = box.addButton("Allow it", QMessageBox.AcceptRole)
        box.addButton("Keep it off", QMessageBox.RejectRole)
        box.exec()
        allowed = box.clickedButton() is ok
        self.perm.setChecked(allowed)
        self.state.settings.set("allow_permanent_delete", allowed)
