"""Short interaction feedback layered over the existing Qt theme."""
import ctypes
import sys
import weakref

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QObject, QRectF, QVariantAnimation
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPalette
from PySide6.QtWidgets import QListWidget, QPushButton, QToolButton


_user_motion_enabled = True
_sweeps = weakref.WeakSet()


def _system_motion_enabled():
    """Respect Windows' client-area animation accessibility preference."""
    if sys.platform != 'win32':
        return True
    enabled = ctypes.c_int(1)
    try:
        # SPI_GETCLIENTAREAANIMATION: read-only; never write system preferences.
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return bool(enabled.value)
    except (AttributeError, OSError):
        pass
    return True


def motion_enabled():
    return _user_motion_enabled and _system_motion_enabled()


def set_motion_enabled(enabled):
    """Set the application preference; Windows reduced motion always wins."""
    global _user_motion_enabled
    _user_motion_enabled = bool(enabled)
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
        self.surface = surface
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(150)
        _sweeps.add(self)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(lambda _: surface.update())
        self.animation.finished.connect(surface.update)

    def play(self, *_):
        if motion_enabled() and self.surface.isVisible() and self.surface.isEnabled():
            self.animation.stop()
            self.animation.start()

    def paint(self, rect, radius):
        if (not rect.isValid() or not self.surface.isEnabled()
                or self.animation.state() != QAbstractAnimation.State.Running):
            return
        step = float(self.animation.currentValue())
        rect = QRectF(rect).adjusted(2, 2, -2, -2)
        painter = QPainter(self.surface)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.setClipPath(clip)
        edge = rect.left() + rect.width() * step
        gradient = QLinearGradient(edge - 70, rect.top(), edge + 70, rect.top())
        text = self.surface.palette().color(QPalette.ColorRole.WindowText)
        color = QColor('#00E6DC' if text.lightness() > 128 else '#00C1B6')
        clear = QColor(color)
        clear.setAlpha(0)
        color.setAlpha(round(42 * (1.0 - step)))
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
        self.motion.play()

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
        self.motion.play()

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
