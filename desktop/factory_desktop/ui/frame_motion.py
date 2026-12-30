"""Paced frame animation: smooth 60 FPS cap on laptops without busy-spin update loops."""
import time,weakref,math
from PySide6.QtCore import Qt,QObject,Signal,QEvent,QTimer,QAbstractAnimation,QEasingCurve

_tickers=weakref.WeakSet()
_animations=weakref.WeakSet()

def screen_period(surface):
    screen=surface.screen();rate=screen.refreshRate() if screen else 60.
    if not (math.isfinite(rate) and 10<=rate<=1000):
        return 1/60
    # Cap software-rasterized Qt Widgets painting at 60 FPS on high-Hz laptops
    # so animations stay silky without saturating the CPU/GUI thread.
    return 1/min(rate, 60.0)

def stop_motion():
    for animation in list(_animations):
        try:animation.complete()
        except RuntimeError:pass
    for ticker in list(_tickers):
        try:ticker.stop()
        except RuntimeError:pass


class FrameTicker(QObject):
    frame=Signal(float)
    def __init__(self,surface):
        super().__init__(surface);self.surface=surface;self.handle=None;self.active=False;self.queued=False
        self.fallback=QTimer(self);self.fallback.setSingleShot(True);self.fallback.setTimerType(Qt.TimerType.PreciseTimer);self.fallback.setInterval(16)
        self.fallback.timeout.connect(self._pulse)
        self._pace=QTimer(self);self._pace.setSingleShot(True);self._pace.setTimerType(Qt.TimerType.PreciseTimer)
        self._pace.timeout.connect(self._on_pace)
        self.surface.installEventFilter(self);self.surface.window().installEventFilter(self)
        _tickers.add(self)
    def isActive(self):return self.active
    def start(self):
        if self.active:return
        self.active=True;self.deadline=0.;self.period=None;self._request()
    def stop(self):
        self.active=False;self.queued=False;self.fallback.stop();self._pace.stop()
    def _on_pace(self):
        self.queued=False
        self._pulse()
    def _request(self):
        self.queued=False
        if not self.active:return
        if not self.surface.isVisible() or self.surface.window().isMinimized():return
        handle=self.surface.window().windowHandle()
        period_ms=max(4, int(round(screen_period(self.surface)*1000)))
        if handle is None:
            self.fallback.start(period_ms)
            return
        if self.handle is not handle:
            if self.handle is not None:
                try:self.handle.removeEventFilter(self)
                except RuntimeError:pass
            self.handle=handle;handle.installEventFilter(self)
        handle.requestUpdate()
        # Backstop if the platform plugin drops an initial requestUpdate before expose.
        self._pace.start(period_ms)
    def _pulse(self):
        from .motion import motion_enabled
        if not self.active:return
        if not motion_enabled():stop_motion();return
        if not self.surface.isVisible() or self.surface.window().isMinimized():return
        now=time.monotonic();period=screen_period(self.surface)
        if period!=self.period:self.period=period;self.deadline=now
        # Qt can deliver extra update requests within one display frame. Coalesce
        # those and sleep cleanly until the next frame instead of spinning at 0ms.
        if now+period*.12>=self.deadline:
            self.deadline=max(self.deadline+period,now+period*.5)
            self.frame.emit(now)
        if self.active and (not self.queued or not self._pace.isActive()):
            self.queued=True
            wait_ms=max(1, int(round((self.deadline - now)*1000)))
            self._pace.start(min(wait_ms, 33))
    def eventFilter(self,watched,event):
        if watched is self.handle and event.type()==QEvent.Type.UpdateRequest:self._pulse()
        elif event.type() in (QEvent.Type.Show,QEvent.Type.WindowStateChange,QEvent.Type.Expose) and self.active and not self.queued:
            self._request()
        return False


class FrameAnimation(QObject):
    valueChanged=Signal(float)
    finished=Signal()
    def __init__(self,surface):
        super().__init__(surface);self._duration=400;self._start=0.;self._end=1.;self._value=0.
        self._time=0;self._state=QAbstractAnimation.State.Stopped;self.curve=QEasingCurve(QEasingCurve.Type.Linear)
        self.ticker=FrameTicker(surface);self.ticker.frame.connect(self._frame);_animations.add(self)
    def setDuration(self,value):self._duration=max(1,int(value))
    def duration(self):return self._duration
    def setStartValue(self,value):self._start=float(value)
    def setEndValue(self,value):self._end=float(value)
    def setEasingCurve(self,curve):self.curve=QEasingCurve(curve)
    def currentValue(self):return self._value
    def state(self):return self._state
    def start(self):
        self.stop();self._state=QAbstractAnimation.State.Running;self.started=time.monotonic()
        self.setCurrentTime(0);self.ticker.start()
    def stop(self):self.ticker.stop();self._state=QAbstractAnimation.State.Stopped
    def pause(self):self.ticker.stop();self._state=QAbstractAnimation.State.Paused
    def setCurrentTime(self,value):
        self._time=max(0,min(self._duration,float(value)))
        step=self.curve.valueForProgress(self._time/self._duration)
        self._value=self._start+(self._end-self._start)*step;self.valueChanged.emit(self._value)
        if self._time>=self._duration and self._state!=QAbstractAnimation.State.Stopped:
            self.stop();self.finished.emit()
    def complete(self):
        if self._state!=QAbstractAnimation.State.Stopped:self.setCurrentTime(self._duration)
    def _frame(self,now):self.setCurrentTime((now-self.started)*1000)
