import threading
import unittest
from unittest.mock import patch

import qt_cleanup
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from factory_desktop.workers import tasks
from factory_desktop.workers.cancellation import check_cancelled


class TasksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def drain(self, manager):
        for _ in range(200):
            if not manager.active:
                break
            QTest.qWait(10)
        self.assertFalse(manager.active)

    def test_background_completion_avoids_qt_thread_teardown(self):
        manager = tasks.Tasks()
        results, errors, idle = [], [], []
        ui_thread = threading.get_ident()
        manager.idle.connect(lambda: idle.append(True))

        def fail():
            raise ValueError('background failure')

        with patch.object(tasks, 'QThread', create=True,
                          side_effect=AssertionError('GUI work uses Qt thread teardown')):
            for value in range(20):
                manager.start(lambda value=value: value,
                              lambda result: results.append((result, threading.get_ident())),
                              errors.append)
            manager.start(fail, results.append, errors.append)
            self.drain(manager)
        self.assertEqual(sorted(results), [(value, ui_thread) for value in range(20)])
        self.assertEqual(len(errors), 1)
        self.assertIn('background failure', errors[0])
        self.assertEqual(idle, [True])

    def test_shutdown_signals_cancellation_and_suppresses_pending_callbacks(self):
        manager = tasks.Tasks()
        entered, release, cancelled = (threading.Event() for _ in range(3))
        callbacks = []

        def work():
            entered.set()
            release.wait(1)
            try:
                check_cancelled()
            except InterruptedError:
                cancelled.set()
                raise

        manager.start(work, callbacks.append, callbacks.append)
        try:
            self.assertTrue(entered.wait(1))
            self.assertFalse(manager.shutdown())
        finally:
            release.set()
            self.drain(manager)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(callbacks, [])
