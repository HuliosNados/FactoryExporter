"""Window-update driven animation: native vsync where Qt supports it, no 20Hz timer."""
import time,weakref,math
from PySide6.QtCore import QObject,Signal,QEvent,QTimer,QAbstractAnimation,QEasingCurve

_tickers=weakref.WeakSet()
_animations=weakref.WeakSet()

def screen_period(surface):
    screen=surface.screen();rate=screen.refreshRate() if screen else 60.
    return 1/rate if math.isfinite(rate) and 10<=rate<=1000 else 1/60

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
        self.fallback=QTimer(self);self.fallback.setSingleShot(True);self.fallback.setInterval(16)
        self.fallback.timeout.connect(self._pulse)
        self.surface.installEventFilter(self);self.surface.window().installEventFilter(self)
        _tickers.add(self)
    def isActive(self):return self.active
    def start(self):
        if self.active:return
        self.active=True;self.deadline=0.;self.period=None;self._request()
    def stop(self):self.active=False;self.fallback.stop()
    def _request(self):
        self.queued=False
        if not self.active:return
        if not self.surface.isVisible() or self.surface.window().isMinimized():return
        handle=self.surface.window().windowHandle()
        if handle is None:self.fallback.start();return
        if self.handle is not handle:
            if self.handle is not None:
                try:self.handle.removeEventFilter(self)
                except RuntimeError:pass
            self.handle=handle;handle.installEventFilter(self)
        handle.requestUpdate()
    def _pulse(self):
        from .motion import motion_enabled
        if not self.active:return
        if not motion_enabled():stop_motion();return
        if not self.surface.isVisible() or self.surface.window().isMinimized():return
        now=time.monotonic();period=screen_period(self.surface)
        if period!=self.period:self.period=period;self.deadline=now
        # Qt can deliver extra update requests within one display frame. Coalesce
        # those without replacing native vsync scheduling by a refresh-rate timer.
        if now+period*.12>=self.deadline:
            self.deadline=max(self.deadline+period,now+period*.5)
            self.frame.emit(now)
        if self.active and not self.queued:
            self.queued=True;QTimer.singleShot(0,self._request)
    def eventFilter(self,watched,event):
        if watched is self.handle and event.type()==QEvent.Type.UpdateRequest:self._pulse()
        elif event.type() in (QEvent.Type.Show,QEvent.Type.WindowStateChange,QEvent.Type.Expose) and self.active:self._request()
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
