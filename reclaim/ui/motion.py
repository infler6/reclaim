"""Page transitions. Two styles only (slide, fade), both short, both answering a click.

If the operating system has client-area animation switched off, pages simply swap.
"""
from __future__ import annotations

import os
import sys

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QParallelAnimationGroup, QPoint, QPropertyAnimation
from PySide6.QtWidgets import QGraphicsOpacityEffect, QStackedWidget, QWidget

DURATION_MS = 190
SLIDE_PX = 22


def animations_enabled() -> bool:
    if os.environ.get("RECLAIM_NO_MOTION"):
        return False
    if sys.platform == "win32":
        try:
            import ctypes
            SPI_GETCLIENTAREAANIMATION = 0x1042
            flag = ctypes.c_int(1)
            if ctypes.windll.user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(flag), 0):
                return bool(flag.value)
        except Exception:
            pass
    return True


class MotionStack(QStackedWidget):
    """A QStackedWidget that eases the incoming page in. The page is fully interactive from the first frame."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.style_name = "slide"
        self._anim: QAbstractAnimation | None = None
        self._animated: QWidget | None = None

    def set_style(self, name: str) -> None:
        self.style_name = name if name in ("slide", "fade") else "slide"

    def go(self, index: int) -> None:
        if index == self.currentIndex() or not (0 <= index < self.count()):
            return
        self._finish()
        self.setCurrentIndex(index)
        if not animations_enabled() or not self.isVisible():
            return
        page = self.widget(index)
        effect = QGraphicsOpacityEffect(page)
        effect.setOpacity(0.0)
        page.setGraphicsEffect(effect)
        group = QParallelAnimationGroup(self)

        fade = QPropertyAnimation(effect, b"opacity", group)
        fade.setDuration(DURATION_MS)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.OutCubic)
        group.addAnimation(fade)

        if self.style_name == "slide":
            end = page.pos()
            move = QPropertyAnimation(page, b"pos", group)
            move.setDuration(DURATION_MS)
            move.setStartValue(QPoint(end.x() + SLIDE_PX, end.y()))
            move.setEndValue(end)
            move.setEasingCurve(QEasingCurve.OutCubic)
            group.addAnimation(move)

        self._anim, self._animated = group, page
        group.finished.connect(self._finish)
        group.start()

    def _finish(self) -> None:
        anim, page = self._anim, self._animated
        self._anim = self._animated = None
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass
        if page is not None:
            try:
                page.setGraphicsEffect(None)
            except RuntimeError:
                pass
            lay = self.layout()
            if lay is not None:
                lay.activate()
