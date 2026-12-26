"""A mouse-transparent snapshot reveals the theme on native window frames."""
import math,time
from PySide6.QtCore import Qt,QVariantAnimation,QEasingCurve,QPointF,QRectF
from PySide6.QtGui import QPainter,QPainterPath
from PySide6.QtWidgets import QWidget
from .frame_motion import FrameAnimation

# Generous capture budgets avoid dropping the circular theme reveal on HiDPI
# (125–150%) or power-saving laptops while still falling back to an instant
# theme switch if frame capture genuinely stalls.
FIRST_CAPTURE_BUDGET_SECONDS = 0.50
TOTAL_CAPTURE_BUDGET_SECONDS = 0.90


class ThemeReveal(QWidget):
    def __init__(self,window,snapshot,origin,new_snapshot=None):
        super().__init__(window)
        self.snapshot=snapshot;self.new_snapshot=new_snapshot;self.origin=QPointF(origin);self.fraction=0.0
        self.radius=max(math.hypot(x-origin.x(),y-origin.y()) for x,y in
                        ((0,0),(window.width(),0),(0,window.height()),(window.width(),window.height())))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent,new_snapshot is not None)
        self.setGeometry(window.rect())
        self.animation=FrameAnimation(self);self.animation.setDuration(700)
        self.animation.setStartValue(0.0);self.animation.setEndValue(1.0)
        self.animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.animation.valueChanged.connect(self._advance)
        self.animation.finished.connect(self.finish)
    def _advance(self,value):self.fraction=float(value);self.update()
    def finish(self):
        self.animation.stop();self.hide()
        window=self.parentWidget()
        if getattr(window,'_theme_reveal',None) is self:window._theme_reveal=None
        self.deleteLater()
    def paintEvent(self,event):
        if self.parentWidget().size()!=self.size():self.finish();return
        path=QPainterPath();path.setFillRule(Qt.FillRule.OddEvenFill);path.addRect(QRectF(self.rect()))
        radius=self.radius*self.fraction
        path.addEllipse(self.origin,radius,radius)
        painter=QPainter(self);painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.new_snapshot is not None:
            # Two cached frames avoid relaying out/repainting the whole table at each frame.
            painter.drawPixmap(0,0,self.new_snapshot)
        painter.setClipPath(path);painter.drawPixmap(0,0,self.snapshot)


def switch_theme(window, target, origin_widget=None):
    """Switch ``window`` to ``target`` theme with a circular reveal when fast enough.

    Args:
        window: Main window exposing ``theme``, ``set_theme(target)``, ``grab()``,
            and ``sidebar_theme_button``.
        target: Target theme identifier (no-op if already active).
        origin_widget: Optional control whose center anchors the reveal circle;
            defaults to ``window.sidebar_theme_button``.

    Frame-capture budgets (``FIRST_CAPTURE_BUDGET_SECONDS``,
    ``TOTAL_CAPTURE_BUDGET_SECONDS``) measure only the two ``window.grab()`` calls
    and exclude ``window.set_theme(target)`` so QSS/settings work does not cancel
    animation. Slow captures, HiDPI oversize (>4K), or reduced motion fall back to
    an instant theme change.
    """
    if target == window.theme:
        return
    from .motion import motion_enabled
    previous = getattr(window, '_theme_reveal', None)
    if previous is not None:
        previous.finish()
    snapshot = None
    if motion_enabled() and window.isVisible() and window.width() * window.height() <= 3840 * 2160:
        try:
            started = time.monotonic()
            captured = window.grab()
            first_capture = time.monotonic() - started
            if not captured.isNull() and first_capture < FIRST_CAPTURE_BUDGET_SECONDS:
                snapshot = captured
        except (RuntimeError, MemoryError):
            pass

    window.set_theme(target)
    if snapshot is None:
        return
    try:
        started = time.monotonic()
        new_snapshot = window.grab()
        capture_total = first_capture + (time.monotonic() - started)
    except (RuntimeError, MemoryError):
        return
    if new_snapshot.isNull() or capture_total > TOTAL_CAPTURE_BUDGET_SECONDS:
        return

    control = origin_widget if origin_widget is not None else window.sidebar_theme_button
    origin = control.mapTo(window, control.rect().center())
    reveal = ThemeReveal(window, snapshot, origin, new_snapshot)
    window._theme_reveal = reveal
    reveal.show()
    reveal.raise_()
    reveal.animation.start()
