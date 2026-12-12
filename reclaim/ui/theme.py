"""Visual system: two palettes (paper & navy, charcoal & cream), one stylesheet built from tokens.

Identity colours are fixed: Source A is blue, Source B is orange (validated as a colour-blind-safe
pair on both surfaces). Status colours (good, warning, critical) are reserved for meaning and always
travel with an icon and a label. Brand navy and cream act as ink, never as data hues.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from ..core.appdirs import app_data_dir

FONT_FAMILIES = ["Segoe UI Variable Text", "Segoe UI", "SF Pro Text", "Inter", "Helvetica Neue", "Arial", "Sans Serif"]


@dataclass(frozen=True)
class Palette:
    name: str
    dark: bool
    page: str
    card: str
    card_alt: str
    sidebar: str
    sidebar_text: str
    sidebar_muted: str
    pill: str
    pill_text: str
    line: str
    line_strong: str
    ink: str
    ink2: str
    ink3: str
    primary: str
    primary_text: str
    primary_hover: str
    focus: str
    src_a: str
    src_b: str
    on_a: str
    on_b: str
    good: str
    good_ink: str
    warn: str
    serious: str
    crit: str
    track: str
    hover: str
    selected: str
    accent_data: str      # emphasis colour for data marks (navy on light, cream on dark)
    neutral_data: str     # de-emphasis tint for the rest


LIGHT = Palette(
    name="light", dark=False,
    page="#F4EDDB", card="#FBF8EF", card_alt="#EFE7D2",
    sidebar="#1B2C48", sidebar_text="#F4EDDB", sidebar_muted="#A9B2C2", pill="#E8DCC0", pill_text="#1B2C48",
    line="#E3DAC2", line_strong="#CFC4A6",
    ink="#1B2C48", ink2="#566077", ink3="#8890A0",
    primary="#1B2C48", primary_text="#F4EDDB", primary_hover="#2B4268",
    focus="#257de0",
    src_a="#257de0", src_b="#f47230", on_a="#ffffff", on_b="#1B2C48",
    good="#0aac23", good_ink="#006c10", warn="#fbb315", serious="#f18a59", crit="#dc3c3d",
    track="#E6DDC6", hover="#F0E9D6", selected="#E6DDC4",
    accent_data="#1B2C48", neutral_data="#D4CBB2",
)

DARK = Palette(
    name="dark", dark=True,
    page="#1A1B1E", card="#232428", card_alt="#2B2D32",
    sidebar="#121315", sidebar_text="#ECE7DA", sidebar_muted="#8E8F95", pill="#E8DCC0", pill_text="#1B2C48",
    line="#2F3136", line_strong="#3C3F46",
    ink="#ECE7DA", ink2="#A7A59C", ink3="#76766F",
    primary="#E8DCC0", primary_text="#1B2C48", primary_hover="#F2E8D0",
    focus="#338ced",
    src_a="#338ced", src_b="#e76624", on_a="#1B2C48", on_b="#1B2C48",
    good="#0aac23", good_ink="#53c556", warn="#fbb315", serious="#f18a59", crit="#dc3c3d",
    track="#33353B", hover="#2A2C31", selected="#33363D",
    accent_data="#E8DCC0", neutral_data="#44464D",
)

_current: Palette = LIGHT


def pal() -> Palette:
    return _current


def alpha(color: str, a: float) -> str:
    c = QColor(color)
    return f"rgba({c.red()},{c.green()},{c.blue()},{int(a * 255)})"


def qcolor(color: str, a: float = 1.0) -> QColor:
    c = QColor(color)
    c.setAlphaF(a)
    return c


def src_color(src: int) -> str:
    return pal().src_a if src == 0 else pal().src_b


def on_src_color(src: int) -> str:
    """Text colour that stays readable on a source's identity colour."""
    return pal().on_a if src == 0 else pal().on_b


def make_font(point: float = 10.0, weight: int = QFont.Normal) -> QFont:
    f = QFont()
    f.setFamilies(FONT_FAMILIES)
    f.setPointSizeF(point)
    f.setWeight(QFont.Weight(weight))
    return f


def _asset(name: str, svg: str) -> str:
    """Write a small SVG next to the app data so the stylesheet can reference it by path."""
    folder = app_data_dir() / "ui_assets"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    try:
        if not path.exists() or path.read_text(encoding="utf-8") != svg:
            path.write_text(svg, encoding="utf-8")
    except OSError:
        pass
    return str(path).replace("\\", "/")


def build_qss(p: Palette) -> str:
    check = _asset(f"check-{p.name}.svg",
                   f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{p.primary_text}" '
                   f'stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>')
    chevron = _asset(f"chevron-{p.name}.svg",
                     f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{p.ink2}" '
                     f'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg>')
    fam = ", ".join(f'"{f}"' for f in FONT_FAMILIES)
    return f"""
* {{ font-family: {fam}; }}
QMainWindow, QDialog, QWidget#Page, QWidget#Surface {{ background: {p.page}; color: {p.ink}; }}
QWidget {{ color: {p.ink}; }}
QLabel {{ background: transparent; color: {p.ink}; }}
QLabel[role="title"] {{ font-size: 21pt; font-weight: 700; }}
QLabel[role="h2"] {{ font-size: 12.5pt; font-weight: 650; }}
QLabel[role="h3"] {{ font-size: 10.5pt; font-weight: 650; }}
QLabel[role="muted"] {{ color: {p.ink2}; }}
QLabel[role="caption"] {{ color: {p.ink3}; font-size: 8.5pt; }}
QLabel[role="hero"] {{ font-size: 36pt; font-weight: 700; }}
QLabel[role="value"] {{ font-size: 18pt; font-weight: 650; }}
QLabel[role="error"] {{ color: {p.crit}; }}
QFrame[card="true"] {{ background: {p.card}; border: 1px solid {p.line}; border-radius: 14px; }}
QFrame[card="inset"] {{ background: {p.card_alt}; border: none; border-radius: 10px; }}
QFrame[card="bare"] {{ background: transparent; border: none; }}
QFrame[rule="true"] {{ background: {p.line}; border: none; max-height: 1px; min-height: 1px; }}

QPushButton {{
  background: {p.card}; color: {p.ink}; border: 1px solid {p.line_strong}; border-radius: 9px;
  padding: 8px 16px; font-weight: 600; min-height: 20px;
}}
QPushButton:hover {{ background: {p.hover}; }}
QPushButton:pressed {{ background: {p.selected}; }}
QPushButton:focus {{ border: 1.5px solid {p.focus}; }}
QPushButton:disabled {{ color: {p.ink3}; background: {p.card_alt}; border-color: {p.line}; }}
QPushButton[variant="primary"] {{ background: {p.primary}; color: {p.primary_text}; border: 1px solid {p.primary}; }}
QPushButton[variant="primary"]:hover {{ background: {p.primary_hover}; border-color: {p.primary_hover}; }}
QPushButton[variant="primary"]:disabled {{ background: {p.line_strong}; color: {p.ink3}; border-color: {p.line_strong}; }}
QPushButton[variant="danger"] {{ background: {p.crit}; color: #ffffff; border: 1px solid {p.crit}; }}
QPushButton[variant="danger"]:hover {{ background: #c53132; }}
QPushButton[variant="danger"]:disabled {{ background: {p.line_strong}; color: {p.ink3}; border-color: {p.line_strong}; }}
QPushButton[variant="keep"] {{ background: {alpha(p.good, 0.16)}; color: {p.good_ink}; border: 1px solid transparent; }}
QPushButton[variant="keep"]:hover {{ background: {alpha(p.good, 0.26)}; }}
QPushButton[variant="remove"] {{ background: {alpha(p.crit, 0.12)}; color: {p.crit}; border: 1px solid transparent; }}
QPushButton[variant="remove"]:hover {{ background: {alpha(p.crit, 0.2)}; }}
QPushButton[variant="ghost"] {{ background: transparent; border: 1px solid transparent; }}
QPushButton[variant="ghost"]:hover {{ background: {p.hover}; }}
QPushButton[seg="true"] {{
  background: transparent; border: none; border-radius: 8px; padding: 6px 14px; color: {p.ink2}; font-weight: 600;
}}
QPushButton[seg="true"]:hover {{ color: {p.ink}; }}
QPushButton[seg="true"]:checked {{ background: {p.primary}; color: {p.primary_text}; }}
QPushButton[chip="true"] {{
  background: transparent; border: 1px solid {p.line_strong}; border-radius: 15px; padding: 4px 12px; color: {p.ink2};
}}
QPushButton[chip="true"]:checked {{ background: {p.primary}; color: {p.primary_text}; border-color: {p.primary}; }}
QPushButton[chip="true"]:hover:!checked {{ background: {p.hover}; }}
QFrame#SegHost {{ background: {p.card_alt}; border-radius: 11px; border: none; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {{
  background: {p.card}; border: 1px solid {p.line_strong}; border-radius: 9px; padding: 7px 10px;
  selection-background-color: {p.selected}; selection-color: {p.ink}; color: {p.ink};
}}
QLineEdit:focus, QSpinBox:focus, QPlainTextEdit:focus {{ border: 1.5px solid {p.focus}; }}
QLineEdit:disabled {{ background: {p.card_alt}; color: {p.ink3}; }}
QComboBox {{
  background: {p.card}; border: 1px solid {p.line_strong}; border-radius: 9px; padding: 7px 12px; min-height: 20px; color: {p.ink};
}}
QComboBox:hover {{ background: {p.hover}; }}
QComboBox:focus {{ border: 1.5px solid {p.focus}; }}
QComboBox::drop-down {{ border: none; width: 28px; }}
QComboBox::down-arrow {{ image: url({chevron}); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{
  background: {p.card}; color: {p.ink}; border: 1px solid {p.line_strong}; border-radius: 8px; padding: 4px;
  selection-background-color: {p.selected}; selection-color: {p.ink}; outline: none;
}}
QCheckBox {{ spacing: 9px; color: {p.ink}; background: transparent; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1.5px solid {p.line_strong}; background: {p.card}; }}
QCheckBox::indicator:hover {{ border-color: {p.ink2}; }}
QCheckBox::indicator:checked {{ background: {p.primary}; border-color: {p.primary}; image: url({check}); }}
QCheckBox:disabled {{ color: {p.ink3}; }}
QCheckBox::indicator:disabled {{ background: {p.card_alt}; border-color: {p.line}; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 13px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {p.line_strong}; border-radius: 4px; min-height: 30px; margin: 0 2px; }}
QScrollBar::handle:vertical:hover {{ background: {p.ink3}; }}
QScrollBar:horizontal {{ background: transparent; height: 13px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {p.line_strong}; border-radius: 4px; min-width: 30px; margin: 2px 0; }}
QScrollBar::handle:horizontal:hover {{ background: {p.ink3}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; width: 0; }}

QTreeView, QTableView, QListView, QTableWidget {{ background: transparent; border: none; outline: none; color: {p.ink}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{
  background: transparent; color: {p.ink2}; border: none; border-bottom: 1px solid {p.line}; padding: 9px 10px; font-weight: 600;
}}
QTableCornerButton::section {{ background: transparent; border: none; }}
QTableView::item {{ padding: 0 10px; border: none; border-bottom: 1px solid {p.line}; }}
QTableView::item:selected {{ background: {p.selected}; color: {p.ink}; }}
QTableView::item:hover {{ background: {p.hover}; }}
QListWidget[card="list"] {{ background: {p.card}; border: 1px solid {p.line}; border-radius: 10px; padding: 4px; }}
QListWidget[card="list"]::item {{ padding: 4px 8px; border-radius: 6px; }}
QToolTip {{ background: {p.card}; color: {p.ink}; border: 1px solid {p.line_strong}; padding: 6px 9px; border-radius: 6px; }}
QMenu {{ background: {p.card}; border: 1px solid {p.line_strong}; border-radius: 10px; padding: 6px; color: {p.ink}; }}
QMenu::item {{ padding: 7px 20px 7px 14px; border-radius: 6px; }}
QMenu::item:selected {{ background: {p.hover}; color: {p.ink}; }}
QMenu::item:disabled {{ color: {p.ink3}; }}
QMenu::separator {{ height: 1px; background: {p.line}; margin: 6px 8px; }}
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ width: 10px; }}
QProgressBar {{ background: {p.track}; border: none; border-radius: 5px; height: 10px; text-align: center; }}
QProgressBar::chunk {{ background: {p.accent_data}; border-radius: 5px; }}
"""


class ThemeManager(QObject):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.mode = "system"

    def system_is_dark(self) -> bool:
        app = QGuiApplication.instance()
        if app is None:
            return False
        hints = app.styleHints()
        try:
            return hints.colorScheme() == Qt.ColorScheme.Dark
        except AttributeError:  # Qt older than 6.5: judge by the window colour
            return QColor(QApplication.palette().color(QPalette.Window)).lightness() < 128

    def effective_dark(self) -> bool:
        return self.system_is_dark() if self.mode == "system" else self.mode == "dark"

    def set_mode(self, mode: str) -> None:
        self.mode = mode if mode in ("system", "light", "dark") else "system"
        self.apply()

    def apply(self) -> None:
        global _current
        _current = DARK if self.effective_dark() else LIGHT
        app = QApplication.instance()
        if app is None:
            return
        app.setStyleSheet(build_qss(_current))
        qpal = QPalette()
        qpal.setColor(QPalette.Window, QColor(_current.page))
        qpal.setColor(QPalette.WindowText, QColor(_current.ink))
        qpal.setColor(QPalette.Base, QColor(_current.card))
        qpal.setColor(QPalette.Text, QColor(_current.ink))
        qpal.setColor(QPalette.Button, QColor(_current.card))
        qpal.setColor(QPalette.ButtonText, QColor(_current.ink))
        qpal.setColor(QPalette.Highlight, QColor(_current.selected))
        qpal.setColor(QPalette.HighlightedText, QColor(_current.ink))
        qpal.setColor(QPalette.ToolTipBase, QColor(_current.card))
        qpal.setColor(QPalette.ToolTipText, QColor(_current.ink))
        app.setPalette(qpal)
        self.changed.emit()


theme = ThemeManager()


def repolish(w: QWidget) -> None:
    """Re-apply the stylesheet after a dynamic property changed."""
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()
