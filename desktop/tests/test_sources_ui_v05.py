"""Source UI integration uses temporary config and injected queue decisions."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMainWindow, QVBoxLayout, QWidget


class SourcesUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from factory_desktop.ui.sources_v05 import SourceManagementMixin
        from factory_desktop.ui.source_picker import SourcePicker
        from factory_desktop.services.project_browser import load_browser_config

        class Window(SourceManagementMixin, QMainWindow):
            def update_path_controls(self):
                self.update_sources_picker()

            def refresh(self, **kwargs):
                self.refreshes.append(kwargs)

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.window = Window()
        self.addCleanup(self.window.deleteLater)
        self.window.workspace = Path(self.temp.name) / 'workspace'
        self.window.browser_config = load_browser_config(self.window.workspace)
        self.window.automatic_reads = False
        self.window._browser_revision = 0
        self.window.loading = False
        self.window.refreshes = []
        self.window.source_picker = SourcePicker(self.window)
        self.window._classic_raw_rows = [{'saved': 'COM'}]
        self.source = Path(self.temp.name) / 'source'
        self.source.mkdir()
        (self.source / 'project.ap17').write_bytes(b'synthetic')

    def test_add_only_scans_new_source_and_preserves_saved_com(self):
        self.window.add_project_source(self.source)
        self.assertEqual(len(self.window.browser_config['sources']), 1)
        self.assertEqual(self.window.refreshes, [{'only_sources': [str(self.source.resolve())]}])
        self.assertEqual(self.window._classic_raw_rows, [{'saved': 'COM'}])
        self.assertEqual(self.window.source_picker.current_path(), str(self.source.resolve()))
        self.window.add_project_source(self.source)
        self.assertEqual(len(self.window.refreshes), 1)

    def test_cancel_removal_keeps_source_and_queue(self):
        self.window.add_project_source(self.source)
        with patch.object(self.window, '_source_waiting_count', return_value=2), \
             patch.object(self.window, '_ask_source_removal', return_value=None), \
             patch.object(self.window, '_remove_source_waiting') as remove:
            self.window.remove_project_source(str(self.source))
        self.assertEqual(len(self.window.browser_config['sources']), 1)
        remove.assert_not_called()

    def test_remove_waiting_decision_is_remembered_and_files_survive(self):
        self.window.add_project_source(self.source)
        with patch.object(self.window, '_source_waiting_count', return_value=2), \
             patch.object(self.window, '_ask_source_removal', return_value=('remove', True)), \
             patch.object(self.window, '_remove_source_waiting') as remove:
            self.window.remove_project_source(str(self.source))
        remove.assert_called_once_with(str(self.source))
        self.assertEqual(self.window.browser_config['sources'], [])
        self.assertEqual(self.window.browser_config['removal_policy'], 'remove')
        self.assertTrue((self.source / 'project.ap17').exists())
        self.assertEqual(self.window._classic_raw_rows, [{'saved': 'COM'}])

    def test_no_waiting_does_not_prompt_or_remove_queued_jobs(self):
        self.window.add_project_source(self.source)
        with patch.object(self.window, '_source_waiting_count', return_value=0), \
             patch.object(self.window, '_ask_source_removal') as ask, \
             patch.object(self.window, '_remove_source_waiting') as remove:
            self.window.remove_project_source(str(self.source))
        ask.assert_not_called()
        remove.assert_not_called()
        self.assertEqual(self.window.browser_config['sources'], [])

    def test_saved_keep_policy_does_not_prompt_or_remove_waiting_jobs(self):
        from factory_desktop.services.project_sources import save_source_preferences
        self.window.add_project_source(self.source)
        self.window.browser_config = save_source_preferences(self.window.workspace, 'keep', 30)
        with patch.object(self.window, '_source_waiting_count', return_value=2), \
             patch.object(self.window, '_ask_source_removal') as ask, \
             patch.object(self.window, '_remove_source_waiting') as remove:
            self.window.remove_project_source(str(self.source))
        ask.assert_not_called()
        remove.assert_not_called()
        self.assertEqual(self.window.browser_config['sources'], [])

    def test_preferences_persist_and_background_timer_respects_automatic_reads(self):
        body = QWidget(self.window)
        form = QVBoxLayout(body)
        self.window.build_source_preferences(form)
        self.assertEqual(self.window.source_auto_scan_combo.currentData(), 30)
        self.assertFalse(self.window.source_scan_timer.isActive())
        self.window.source_auto_scan_combo.setCurrentIndex(self.window.source_auto_scan_combo.findData(15))
        self.assertEqual(self.window.browser_config['auto_scan_minutes'], 15)
        self.window.automatic_reads = True
        self.window._configure_source_timer()
        self.assertTrue(self.window.source_scan_timer.isActive())
        self.assertEqual(self.window.source_scan_timer.interval(), 15 * 60 * 1000)
        self.window.add_project_source(self.source)
        self.window._background_source_scan()
        self.assertEqual(self.window.refreshes[-1], {'background': True})
        self.window.loading = True
        count = len(self.window.refreshes)
        self.window._background_source_scan()
        self.assertEqual(len(self.window.refreshes), count)
        self.window.source_auto_scan_combo.setCurrentIndex(self.window.source_auto_scan_combo.findData(0))
        self.assertFalse(self.window.source_scan_timer.isActive())


if __name__ == '__main__':
    unittest.main()
