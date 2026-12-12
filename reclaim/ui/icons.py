"""Vector icons drawn from small SVG snippets, tinted at render time. No image files to ship."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer

_PATHS = {
    "overview": '<rect x="3" y="3" width="7.5" height="7.5" rx="2"/><rect x="13.5" y="3" width="7.5" height="7.5" rx="2"/>'
                '<rect x="3" y="13.5" width="7.5" height="7.5" rx="2"/><rect x="13.5" y="13.5" width="7.5" height="7.5" rx="2"/>',
    "devices": '<rect x="3" y="13" width="18" height="7" rx="2"/><path d="M6 13l2.1-7.1A2 2 0 0 1 10 4.5h4a2 2 0 0 1 1.9 1.4L18 13"/>'
               '<path d="M7 16.5h.01M10 16.5h.01"/>',
    "scan": '<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.4-4.4"/>',
    "results": '<rect x="8.5" y="8.5" width="12" height="12" rx="2.2"/><path d="M15.5 8.5V6.7a2.2 2.2 0 0 0-2.2-2.2H6.7a2.2 2.2 0 0 0-2.2 2.2v6.6a2.2 2.2 0 0 0 2.2 2.2h1.8"/>',
    "merge": '<path d="M6 4l6 7v9"/><path d="M18 4l-6 7"/><path d="M9 17l3 3 3-3"/>',
    "history": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    "settings": '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4"/>',
    "moon": '<path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/>',
    "usb": '<rect x="7" y="9" width="10" height="12" rx="2"/><path d="M9.5 9V3.5h5V9"/><path d="M10.5 5.8h.01M13.5 5.8h.01"/>',
    "sd": '<path d="M6.5 3h8L19 7.5V19a2 2 0 0 1-2 2H6.5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M8 7v3M11 7v3M14 7v3"/>',
    "hdd": '<rect x="3" y="13" width="18" height="7" rx="2"/><path d="M6 13l2.1-7.1A2 2 0 0 1 10 4.5h4a2 2 0 0 1 1.9 1.4L18 13"/><path d="M7 16.5h.01"/>',
    "ssd": '<rect x="4" y="6" width="16" height="12" rx="2.6"/><path d="M8 10h3M8 14h8"/>',
    "network": '<rect x="3" y="4" width="18" height="6" rx="1.8"/><rect x="3" y="14" width="18" height="6" rx="1.8"/><path d="M7 7h.01M7 17h.01"/>',
    "optical": '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="2.2"/>',
    "folder": '<path d="M3 7.5a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "warn": '<path d="M12 3.5l9.5 16.5h-19z"/><path d="M12 10v4.5M12 17.4v.01"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v5.5M12 7.6v.01"/>',
    "error": '<circle cx="12" cy="12" r="9"/><path d="M9 9l6 6M15 9l-6 6"/>',
    "trash": '<path d="M4 7h16M9.5 7V4.5h5V7M6.5 7l1 13h9l1-13M10 11v6M14 11v6"/>',
    "skip": '<path d="M5 5l9 7-9 7z"/><path d="M18.5 5v14"/>',
    "play": '<path d="M7 4.5l12 7.5-12 7.5z"/>',
    "pause": '<path d="M8 5v14M16 5v14"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="2"/>',
    "chevron-right": '<path d="M9 6l6 6-6 6"/>',
    "chevron-down": '<path d="M6 9l6 6 6-6"/>',
    "refresh": '<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 5v6h-6"/>',
    "export": '<path d="M12 4v11M7.5 10.5L12 15l4.5-4.5M5 19h14"/>',
    "open": '<path d="M14 4h6v6M20 4l-9 9M18 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4"/>',
    "shield": '<path d="M12 3l8 3v6c0 4.5-3.2 8-8 9-4.8-1-8-4.5-8-9V6z"/><path d="M9 12l2.2 2.2L15.5 10"/>',
    "copy": '<rect x="8.5" y="8.5" width="11.5" height="11.5" rx="2"/><path d="M15.5 8.5V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7.5a2 2 0 0 0 2 2h2.5"/>',
    "file": '<path d="M6 3h8l5 5v11a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M14 3v5h5"/>',
    "image": '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><circle cx="9" cy="10" r="1.6"/><path d="M4 17l5-4.5 4 3.5 3-2.5 4 3.5"/>',
    "video": '<rect x="3" y="5.5" width="13" height="13" rx="2.5"/><path d="M16 10.5l5-3v9l-5-3z"/>',
    "audio": '<path d="M9 18V6l10-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/>',
    "archive": '<rect x="3.5" y="4" width="17" height="4.5" rx="1.5"/><path d="M5 8.5V19a1.5 1.5 0 0 0 1.5 1.5h11A1.5 1.5 0 0 0 19 19V8.5M10 12.5h4"/>',
    "code": '<path d="M8.5 7L3.5 12l5 5M15.5 7l5 5-5 5M13.5 5l-3 14"/>',
    "app": '<rect x="4" y="4" width="16" height="16" rx="3.5"/><path d="M8.5 12h7M12 8.5v7"/>',
    "lock": '<rect x="5" y="10.5" width="14" height="10" rx="2.5"/><path d="M8 10.5V8a4 4 0 0 1 8 0v2.5"/>',
    "wifi-off": '<path d="M3 3l18 18M8.5 16a5 5 0 0 1 7 0M5 12.5a10 10 0 0 1 3-2M12 20h.01"/>',
    "sidebar": '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M9.5 4.5v15"/>',
    "undo": '<path d="M9 7L4.5 11.5 9 16M5 11.5h9a5 5 0 0 1 0 10"/>',
    "x": '<path d="M6 6l12 12M18 6L6 18"/>',
}

_cache: dict = {}


def _dpr() -> float:
    screen = QGuiApplication.primaryScreen()
    return float(screen.devicePixelRatio()) if screen else 1.0


def pixmap(name: str, color: str, size: int = 20, stroke: float = 1.9, dpr: float | None = None) -> QPixmap:
    dpr = dpr or _dpr()
    key = (name, color, size, stroke, dpr)
    hit = _cache.get(key)
    if hit is not None:
        return hit
    body = _PATHS.get(name, _PATHS["file"])
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
           f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    px = QPixmap(int(size * dpr), int(size * dpr))
    px.fill(Qt.transparent)
    px.setDevicePixelRatio(dpr)
    painter = QPainter(px)
    painter.setRenderHint(QPainter.Antialiasing)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    _cache[key] = px
    return px


def icon(name: str, color: str, size: int = 20, stroke: float = 1.9) -> QIcon:
    return QIcon(pixmap(name, color, size, stroke))


def kind_icon(kind: str) -> str:
    return {"usb": "usb", "sd": "sd", "ssd": "ssd", "external-ssd": "ssd", "hdd": "hdd", "external-hdd": "hdd",
            "internal": "hdd", "network": "network", "optical": "optical", "removable": "usb"}.get(kind, "hdd")


def category_icon(category: str) -> str:
    return {"Images": "image", "Videos": "video", "Audio": "audio", "Documents": "file", "Archives": "archive",
            "Code": "code", "Apps & system": "app"}.get(category, "file")


def clear_cache() -> None:
    _cache.clear()


def draw_logo(painter: QPainter, rect: QRectF, a: str, b: str, ink: str, overlap: str) -> None:
    """The mark: two offset rounded squares (the two sources) whose overlap is what they share."""
    s = rect.width()
    r = s * 0.22
    side = s * 0.64
    pa = QRectF(rect.left(), rect.top(), side, side)
    pb = QRectF(rect.left() + s - side, rect.top() + s - side, side, side)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QBrush(QColor(a)))
    painter.drawRoundedRect(pa, r, r)
    painter.setBrush(QBrush(QColor(b)))
    painter.drawRoundedRect(pb, r, r)
    inter = pa.intersected(pb)
    path = QPainterPath()
    path.addRoundedRect(pa, r, r)
    other = QPainterPath()
    other.addRoundedRect(pb, r, r)
    painter.setBrush(QBrush(QColor(overlap)))
    painter.drawPath(path.intersected(other))


def logo_pixmap(size: int = 64, a: str = "#257de0", b: str = "#f47230", overlap: str = "#F4EDDB") -> QPixmap:
    dpr = _dpr()
    px = QPixmap(int(size * dpr), int(size * dpr))
    px.fill(Qt.transparent)
    px.setDevicePixelRatio(dpr)
    painter = QPainter(px)
    painter.setRenderHint(QPainter.Antialiasing)
    draw_logo(painter, QRectF(0, 0, size, size), a, b, "#1B2C48", overlap)
    painter.end()
    return px
