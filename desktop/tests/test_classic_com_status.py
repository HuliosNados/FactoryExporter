"""Visible COM-read status in Projects and Settings; deferred jobs never call Siemens."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from factory_desktop.ui.window import MainWindow


class ClassicComStatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        with patch('factory_desktop.ui.window.APP_ROOT', self.root / 'application'):
            self.w = MainWindow(self.root / 'workspace', auto_load=False)
        self.addCleanup(self.w.close)
        self.pending = patch.object(self.w.tasks, 'start'); self.start = self.pending.start()
        self.addCleanup(self.pending.stop)
        self.w.resize(980, 720); self.w.show_page(1); self.w.show(); self.app.processEvents()

    def begin(self):
        self.w.refresh_classic_catalog()
        return self.start.call_args.args[1:]

    def test_pending_read_is_visible_on_both_pages_and_prevents_duplicate_request(self):
        self.begin()
        self.assertTrue(self.w.classic_catalog_activity.isVisible())
        self.assertTrue(self.w.classic_catalog_activity._clock.isActive())
        self.assertIn('COM', self.w.classic_catalog_activity.title.text())
        self.assertFalse(self.w.classic_catalog_button.isEnabled())
        self.assertNotIn('ещё не получен', self.w.environment_status.text())
        self.w.refresh_classic_catalog(); self.start.assert_called_once()
        self.w.show_page(7); self.app.processEvents()
        self.assertTrue(self.w.classic_settings_activity.isVisible())
        QTest.qWait(1150)
        self.assertNotEqual(self.w.classic_settings_activity.elapsed.text(), '00:00')

    def test_filesystem_snapshot_cannot_hide_or_restart_com_activity(self):
        self.begin()
        started = self.w.classic_catalog_activity._started
        self.w.apply_snapshot(dict(mode='local', projects=[], raws=[]))
        self.assertFalse(self.w.classic_catalog_activity.isHidden())
        self.assertEqual(self.w.classic_catalog_activity._started, started)
        self.assertIn('Чтение списка COM', self.w.environment_status.text())

    def test_empty_success_stops_clocks_and_shows_explicit_result(self):
        ready, _ = self.begin()
        ready(([], {}))
        for panel in (self.w.classic_catalog_activity, self.w.classic_settings_activity):
            self.assertTrue(panel.isHidden())
            self.assertFalse(panel._clock.isActive())
        self.assertTrue(self.w.classic_catalog_button.isEnabled())
        self.assertTrue(self.w.classic_catalog_status.isVisible())
        self.assertIn('0', self.w.classic_catalog_status.text())
        self.assertIn('нет зарегистрированных проектов', self.w.classic_catalog_status.text())

    def test_failure_retains_previous_rows_and_error_survives_snapshot_until_retry(self):
        self.w._classic_raw_rows = []
        _, failed = self.begin()
        failed('RuntimeError: TEST_COM_TIMEOUT')
        self.assertFalse(self.w._classic_refreshing)
        self.assertTrue(self.w.classic_catalog_activity.isHidden())
        self.assertTrue(self.w.classic_settings_activity.isHidden())
        self.assertEqual(self.w._classic_raw_rows, [])
        self.assertIn('TEST_COM_TIMEOUT', self.w.classic_catalog_status.text())
        self.w.apply_snapshot(dict(mode='local', projects=[], raws=[]))
        self.assertIn('TEST_COM_TIMEOUT', self.w.environment_status.text())
        self.begin()
        self.assertFalse(self.w.classic_catalog_activity.isHidden())
        self.assertTrue(self.w.classic_catalog_status.isHidden())
        self.assertNotIn('TEST_COM_TIMEOUT', self.w.environment_status.text())


if __name__ == '__main__':
    unittest.main()
