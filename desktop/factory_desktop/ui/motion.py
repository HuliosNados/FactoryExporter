"""Short interaction feedback layered over the existing Qt theme."""
import ctypes
import sys
import time
import weakref

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QObject, QRectF
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPalette
from PySide6.QtWidgets import QListWidget, QPushButton, QToolButton


_user_motion_enabled = True
_sweeps = weakref.WeakSet()
_sys_motion_cache = (0.0, True)


def _system_motion_enabled():
    """Respect Windows' client-area animation accessibility preference (cached briefly to avoid per-frame syscalls)."""
    global _sys_motion_cache
    if sys.platform != 'win32':
        return True
    now = time.monotonic()
    cached_at, cached_val = _sys_motion_cache
    if now - cached_at < 2.0:
        return cached_val
    enabled = ctypes.c_int(1)
    result = True
    try:
        # SPI_GETCLIENTAREAANIMATION: read-only; never write system preferences.
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            result = bool(enabled.value)
    except (AttributeError, OSError):
        pass
    _sys_motion_cache = (now, result)
    return result


def motion_enabled():
    return _user_motion_enabled and _system_motion_enabled()


def set_motion_enabled(enabled):
    """Set the application preference; Windows reduced motion always wins."""
    global _user_motion_enabled, _sys_motion_cache
    _user_motion_enabled = bool(enabled)
    _sys_motion_cache = (0.0, True)
    if not motion_enabled():
        from .frame_motion import stop_motion
        stop_motion()
        for sweep in list(_sweeps):
            try:
                sweep.animation.stop()
                sweep.surface.update()
            except RuntimeError:
                # Qt may have deleted a widget before Python releases its wrapper.
                pass


class _AccentSweep(QObject):
    def __init__(self, surface):
        super().__init__(surface)
        from .frame_motion import FrameAnimation
        self.surface = surface
        self.animation = FrameAnimation(surface)
        self.animation.setDuration(140)
        _sweeps.add(self)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(lambda _: surface.update())
        self.animation.finished.connect(surface.update)
        self._last_hover = 0.0

    def play(self, *_, hover=False):
        if not (motion_enabled() and self.surface.isVisible() and self.surface.isEnabled()):
            return
        now = time.monotonic()
        if hover:
            if self.animation.state() == QAbstractAnimation.State.Running or now - self._last_hover < 0.25:
                return
        self._last_hover = now
        self.animation.stop()
        self.animation.start()

    def paint(self, rect, radius):
        if (not rect.isValid() or not self.surface.isEnabled()
                or self.animation.state() != QAbstractAnimation.State.Running):
            return
        step = float(self.animation.currentValue())
        rect = QRectF(rect).adjusted(2, 2, -2, -2)
        painter = QPainter(self.surface)
        painter.setClipRect(rect)
        edge = rect.left() + rect.width() * step
        gradient = QLinearGradient(edge - 64, rect.top(), edge + 64, rect.top())
        text = self.surface.palette().color(QPalette.ColorRole.WindowText)
        color = QColor('#00E6DC' if text.lightness() > 128 else '#00C1B6')
        clear = QColor(color)
        clear.setAlpha(0)
        color.setAlpha(round(38 * (1.0 - step)))
        gradient.setColorAt(0, clear)
        gradient.setColorAt(0.5, color)
        gradient.setColorAt(1, clear)
        painter.fillRect(rect, gradient)
        painter.end()


class MotionButton(QPushButton):
    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        self.motion = _AccentSweep(self)
        self.pressed.connect(self.motion.play)
        self.toggled.connect(self.motion.play)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.motion.play(hover=True)

    def paintEvent(self, event):
        super().paintEvent(event)
        self.motion.paint(self.rect(), 3)


class MotionToolButton(QToolButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.motion = _AccentSweep(self)
        self.pressed.connect(self.motion.play)
        self.toggled.connect(self.motion.play)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.motion.play(hover=True)

    def paintEvent(self, event):
        super().paintEvent(event)
        self.motion.paint(self.rect(), 3)


class MotionNavigation(QListWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.motion = _AccentSweep(self.viewport())
        self.currentRowChanged.connect(self.motion.play)

    def paintEvent(self, event):
        super().paintEvent(event)
        current = self.currentItem()
        if current is not None:
            self.motion.paint(self.visualItemRect(current), 8)
