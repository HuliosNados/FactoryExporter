"""Run background reads and operations with completion handled by the GUI."""
import threading
import traceback

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from .cancellation import bind, check_cancelled


class Task:
    def __init__(self, fn, done, failed):
        self.fn = fn
        self.on_done = done
        self.on_failed = failed
        self.cancel_event = threading.Event()
        self.result = None

    def run(self):
        bind(self.cancel_event)
        try:
            check_cancelled()
            self.result = (self.on_done, self.fn())
        except Exception:
            self.result = (self.on_failed, traceback.format_exc())
        finally:
            bind(None)


class Tasks(QObject):
    idle = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.active = []
        self.closing = False
        self._collecting = False
        self._poll = QTimer(self)
        self._poll.setInterval(20)
        self._poll.timeout.connect(self._collect)

    def start(self, fn, done, failed):
        if self.closing:
            return
        task = Task(fn, done, failed)
        thread = threading.Thread(target=task.run, name='Factory GUI worker')
        thread.start()
        self.active.append((thread, task))
        if not self._poll.isActive():
            self._poll.start()
        return task

    @Slot()
    def _collect(self):
        if self._collecting:
            return
        self._collecting = True
        try:
            # Workers use only Python. The GUI owns the timer and handles results
            # after the worker has exited, without waiting for Qt thread teardown.
            for thread, task in self.active.copy():
                if thread.is_alive():
                    continue
                try:
                    if not self.closing and task.result is not None:
                        handler, value = task.result
                        handler(value)
                finally:
                    self.active.remove((thread, task))
        finally:
            self._collecting = False
            if not self.active:
                self._poll.stop()
                self.idle.emit()

    def shutdown(self):
        self.closing = True
        for _, task in self.active:
            task.cancel_event.set()
        return not self.active
