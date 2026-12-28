import qt_cleanup
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from coordinator.settings import set_classic_engine
from factory_desktop.ui.window import MainWindow
from factory_desktop.services.project_browser import save_browser_config


class ClassicLegacyStartupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @unittest.skipUnless(os.name == 'nt', 'Windows Classic readiness')
    def test_environment_check_cannot_replace_profile_during_export(self):
        from coordinator.classic_legacy import prepare_legacy_readiness
        from coordinator.lock import Busy, ExecutionLock
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve()
            with ExecutionLock(workspace), patch('coordinator.classic_execution.prepare_readiness',
                                                 side_effect=AssertionError('Readiness must not start')) as check:
                with self.assertRaisesRegex(Busy, 'COORDINATOR_BUSY'):
                    prepare_legacy_readiness(workspace)
                check.assert_not_called()

    def test_filesystem_snapshot_keeps_unregistered_classic_visible(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch('factory_desktop.ui.window.APP_ROOT', root / 'application'):
                set_classic_engine(root / 'workspace', 'com_legacy')
                window = MainWindow(root / 'workspace', auto_load=False)
                try:
                    window.apply_snapshot({'mode': 'local', 'projects': [
                        {'id': 'disk_sm', 'name': 'Disk SM', 'path': str(root / 'disk.s7p'), 'family': 'CLASSIC'},
                        {'id': 'disk_tia', 'name': 'Disk TIA', 'path': str(root / 'disk.ap17'), 'family': 'TIA'}], 'raws': []})
                    self.assertEqual(window.project_proxy.rowCount(), 2)
                    window.environment_filter.setCurrentText('Simatic Manager')
                    self.assertEqual(window.project_proxy.rowCount(), 1)
                    self.assertFalse(window.project_proxy.record(window.project_proxy.index(0, 0))['ready'])
                    window.environment_filter.setCurrentText('TIA')
                    self.assertEqual(window.project_proxy.rowCount(), 1)
                finally:
                    window.close()


class ClassicLegacyGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.destination = self.root / 'exports'
        self.sources = self.root / 'sources'
        self.sources.mkdir()
        self.raw = []
        for index, name in enumerate(('A', 'B'), 1):
            path = self.sources / name / 'same.s7p'
            path.parent.mkdir()
            path.write_bytes(b'SYNTHETIC_ONLY')
            self.raw.append({'Index': index, 'Name': 'COM ' + name, 'LogPath': str(path)})
        (self.sources / 'panel.ap17').write_bytes(b'SYNTHETIC_TIA')
        set_classic_engine(self.workspace, 'com_legacy')
        save_browser_config(self.workspace, [self.sources], self.destination)
        self.app_root_patch = patch('factory_desktop.ui.window.APP_ROOT', self.root / 'application')
        self.app_root_patch.start()
        self.external = patch('coordinator.classic_legacy.read_catalog', return_value=self.raw)
        self.external_mock = self.external.start()
        self.launch = patch('factory_desktop.services.coordinator_jobs.start_coordinator',
                            return_value={'pid': 987654, 'status': 'COORDINATOR_START_REQUESTED'})
        self.launch_mock = self.launch.start()
        self.window = MainWindow(self.workspace, auto_load=False)

    def wait(self):
        if not self.window.tasks.active:
            QCoreApplication.processEvents()
            if not self.window.tasks.active:return
        loop = QEventLoop()
        timeout = QTimer()
        timeout.setSingleShot(True)
        self.window.tasks.idle.connect(loop.quit)
        timeout.timeout.connect(loop.quit)
        timeout.start(10000)
        loop.exec()
        self.window.tasks.idle.disconnect(loop.quit)
        timeout.stop()
        self.assertFalse(self.window.tasks.active, 'GUI background work did not finish: ' + '\n'.join(self.window.local_log))

    def tearDown(self):
        self.window.close()
        self.wait()
        self.external.stop()
        self.launch.stop()
        self.app_root_patch.stop()
        self.temp.cleanup()

    def refresh_com(self):
        self.window.refresh_classic_catalog()
        self.wait()
        self.window.environment_filter.setCurrentText('Simatic Manager')

    def queue_requests(self):
        from coordinator.managed_queue import snapshot
        from coordinator.store import JobStore
        rows = snapshot(self.workspace)['rows']
        self.assertTrue(rows, '\n'.join(self.window.local_log))
        self.assertFalse(list((self.workspace / 'state/jobs/batch_inbox').glob('*.json')))
        self.launch_mock.assert_not_called()
        with JobStore(self.workspace) as store:
            return [store.request(row['job_id']) for row in rows]

    def test_startup_and_filesystem_refresh_never_read_com_and_keep_blocked_rows(self):
        self.window.close()
        with patch('coordinator.classic_legacy.read_catalog', side_effect=AssertionError('Implicit COM read')):
            self.window = MainWindow(self.workspace, auto_load=True)
            QTest.qWait(20)
            self.wait()
            self.assertEqual(self.window.project_proxy.rowCount(), 3)
            self.window.environment_filter.setCurrentText('Simatic Manager')
            self.assertEqual(self.window.project_proxy.rowCount(), 2)
            self.assertTrue(all(not row['ready'] for row in self.window.project_proxy.visible_projects()))
            self.window.environment_filter.setCurrentText('TIA')
            self.assertEqual(self.window.project_proxy.rowCount(), 1)
            self.window.refresh()
            self.wait()

    def test_explicit_refresh_displays_com_name_and_original_path_without_tia_or_copy_advice(self):
        self.refresh_com()
        self.assertEqual(self.window.project_proxy.rowCount(), 2)
        self.window.project_table.selectRow(0)
        self.assertIn('COM A', self.window.project_diagnostics.toPlainText())
        self.assertIn(str(self.sources / 'A/same.s7p'), self.window.project_diagnostics.toPlainText())
        self.assertNotIn('рабочую копию', self.window.project_diagnostics.toPlainText())
        self.assertFalse(self.window.export_selected_button.isEnabled())
        index = self.window.project_proxy.mapToSource(self.window.project_proxy.index(0, 0))
        self.window.project_model.setData(index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        self.assertTrue(self.window.export_selected_button.isEnabled())
        self.assertFalse(hasattr(self.window, 'open_classic_copy_button'))

    def test_directory_com_logpath_is_shown_alongside_resolved_project_file(self):
        self.raw[0]['LogPath'] = str(self.sources / 'A')
        self.refresh_com()
        self.window.project_table.selectRow(0)
        details = self.window.project_diagnostics.toPlainText()
        self.assertIn('COM LogPath: ' + str(self.sources / 'A'), details)
        self.assertIn(str(self.sources / 'A/same.s7p'), details)

    def test_checked_action_accepts_multiple_projects_but_row_selection_does_not_queue(self):
        self.refresh_com()
        self.window.project_table.selectAll()
        self.window.prepare_request()
        self.wait()
        self.assertFalse(list((self.workspace / 'state/jobs/batch_inbox').glob('*.json')))
        for row in range(self.window.project_model.rowCount()):
            self.window.project_model.setData(self.window.project_model.index(row, 0),
                                             Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        self.window.prepare_request()
        self.wait()
        self.assertEqual({r['source']['path'] for r in self.queue_requests()},
                         {str(self.sources / 'A/same.s7p'), str(self.sources / 'B/same.s7p')})

    def test_selected_project_uses_exact_path_when_com_names_are_equal(self):
        self.raw[0]['Name'] = self.raw[1]['Name'] = 'Same COM name'
        self.refresh_com()
        self.window.project_table.selectRow(1)
        selected = self.window.selected_project()['path']
        index = self.window.project_proxy.mapToSource(self.window.project_proxy.index(1, 0))
        self.window.project_model.setData(index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
        self.window.prepare_request()
        self.wait()
        requests = self.queue_requests()
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]['source']['path'], selected)

    def test_all_uses_only_visible_com_rows_after_search_filter(self):
        self.refresh_com()
        self.window.project_search.setText('COM B')
        self.assertEqual(self.window.project_proxy.rowCount(), 0)
        self.window.project_search.setText('same.s7p')
        self.assertEqual(self.window.project_proxy.rowCount(), 2)
        self.window.queue_filtered_projects()
        self.wait()
        requests = self.queue_requests()
        self.assertEqual({request['source']['path'] for request in requests},
                         {str(self.sources / 'A/same.s7p'), str(self.sources / 'B/same.s7p')})

    def test_all_button_loads_com_and_submits_only_configured_originals(self):
        unrelated = self.destination / 'unrelated.s7p'
        self.destination.mkdir()
        unrelated.write_bytes(b'SYNTHETIC_OUTSIDE_SOURCE_ROOT')
        self.raw.append({'Index': 3, 'Name': 'Unrelated COM project', 'LogPath': str(unrelated)})
        self.window.apply_snapshot({'mode': 'local', 'projects': [], 'raws': []})
        self.window.environment_filter.setCurrentText('Simatic Manager')
        self.assertIsNone(self.window._classic_raw_rows)
        self.assertTrue(self.window.export_filtered_button.isEnabled())

        self.window.export_filtered_button.click()
        self.wait()

        self.assertEqual({r['source']['path'] for r in self.queue_requests()},
                         {str(self.sources / 'A/same.s7p'), str(self.sources / 'B/same.s7p')})
        self.assertIn('Добавлено заданий', self.window.queue_submission_status.text())

    def test_com_refresh_excludes_outside_conflicting_logpath(self):
        self.destination.mkdir()
        self.raw.append({'Index': 3, 'Name': 'Outside originals', 'LogPath': str(self.destination)})

        self.refresh_com()

        visible = [self.window.project_proxy.record(self.window.project_proxy.index(i, 0))
                   for i in range(self.window.project_proxy.rowCount())]
        self.assertEqual({(row['name'], row['ready']) for row in visible},
                         {('COM A', True), ('COM B', True)})
        status = self.window.environment_status.text()
        self.assertIn('всего записей: 3', status)
        self.assertIn('в выбранных папках: 2', status)
        self.assertIn('Вне выбранных папок: 1', status)

    def test_all_captures_visible_originals_and_destination_at_click(self):
        self.refresh_com()
        self.window.queue_filtered_projects()
        self.window._classic_raw_rows = []
        self.window.set_output_directory(self.root / 'changed_output')
        self.wait()
        requests = self.queue_requests()
        self.assertEqual({r['source']['path'] for r in requests}, {str(self.sources / 'A/same.s7p'), str(self.sources / 'B/same.s7p')})
        self.assertEqual({r['delivery']['destination'] for r in requests}, {str(self.destination)})
        self.assertTrue(all(r['selection'][0]['object_id'] == 'CLASSIC_PROJECT_LEGACY_FULL' for r in requests))
        self.assertTrue(all(r['identity']['scope'] == 'PROJECT_ONLY' for r in requests))
        from factory_desktop.services.operator_jobs import read
        self.assertEqual({row['name'] for row in read(self.workspace)[0]['rows']}, {'COM A', 'COM B'})
        self.assertFalse((self.workspace / 'work/classic').exists())

    def test_all_reports_unavailable_count_instead_of_dropping_project(self):
        Path(self.raw[1]['LogPath']).unlink()
        self.refresh_com()
        self.window.queue_filtered_projects()
        self.wait()
        self.assertFalse(list((self.workspace / 'state/jobs/batch_inbox').glob('*.json')))
        self.assertIn('1', self.window.queue_submission_status.text())
        self.assertIn('недоступ', self.window.queue_submission_status.text().lower())

    def test_output_change_reuses_catalog_without_implicit_com_and_preserves_tia(self):
        self.window.refresh()
        self.wait()
        self.refresh_com()
        with patch('coordinator.classic_legacy.read_catalog', side_effect=AssertionError('Implicit COM read')):
            self.window.set_output_directory(self.root / 'other_exports')
            self.wait()
        self.assertEqual(self.window.project_proxy.rowCount(), 2)
        self.window.environment_filter.setCurrentText('TIA')
        self.assertEqual(self.window.project_proxy.rowCount(), 1)

    def test_native_discovery_queues_classic_without_reading_com(self):
        (self.sources / 'A/ombstx').mkdir()
        self.window.environment_filter.setCurrentText('Simatic Manager')
        self.window.classic_engine_combo.setCurrentIndex(
            self.window.classic_engine_combo.findData('native_reader'))
        self.wait()
        self.assertEqual(self.window.starter_scope.currentData(), 'plc_only')
        self.window.queue_filtered_projects()
        self.wait()
        request, = self.queue_requests()
        self.assertEqual(request['source']['classic_engine'], 'native_reader')
        self.assertEqual(request['source']['path'], self.raw[0]['LogPath'])
        self.external_mock.assert_not_called()
        from factory_desktop.services.operator_jobs import read
        self.window._operator_snapshot = read(self.workspace)[0]
        with patch.object(self.window, '_confirm_low_memory_for_start',
                          side_effect=AssertionError('NativeReader does not use the Siemens RAM gate')):
            self.window.start_operator_queue()
            self.wait()
        self.launch_mock.assert_called_once()

    def test_com_failure_keeps_previous_snapshot_and_shows_reason(self):
        self.refresh_com()
        with patch('coordinator.classic_legacy.read_catalog', side_effect=ValueError('COM_CATALOG_INCOMPLETE')):
            self.window.refresh_classic_catalog()
            self.wait()
        self.assertEqual(self.window.project_proxy.rowCount(), 2)
        self.assertIn('COM_CATALOG_INCOMPLETE', self.window.environment_status.text())

    def test_reopening_window_observes_same_operator_queue_without_starting_it(self):
        from factory_desktop.services.operator_jobs import read
        self.refresh_com()
        self.window.queue_filtered_projects()
        self.wait()
        identifiers = {row['request_id'] for row in self.queue_requests()}
        self.window.close()
        self.window = MainWindow(self.workspace, auto_load=False)
        self.window.apply_operator_progress(read(self.workspace))
        self.assertEqual({row['job_id'] for row in self.window._operator_snapshot['rows']}, identifiers)
        self.assertEqual(self.window.overall_progress_bar.format(), 'Обработано 0 / 2 проектов · %p%')
        self.assertEqual(self.window._operator_snapshot['control']['mode'], 'idle')
        self.assertFalse(list((self.workspace / 'state/jobs/batch_inbox').glob('*.json')))
        self.launch_mock.assert_not_called()

    def test_partial_and_skipped_projects_are_distinct_and_unknown_phase2_volume_is_busy(self):
        from coordinator.progress import batch_progress
        rows = [{'job_id': 'old', 'name': 'Unchanged', 'state': 'SUCCEEDED', 'details': {'outcome': 'SKIPPED'}},
                {'job_id': 'partial', 'name': 'Partial', 'state': 'PARTIAL', 'details': {'remaining': 3}},
                {'job_id': 'active', 'name': 'Active', 'state': 'RUNNING', 'details': {'phase': 'CLASSIC_PHASE2'}}]
        self.window.render_progress({'name': 'Fixture', **batch_progress(rows)})
        self.assertIn('пропущено: 1', self.window.overall_progress_details.text())
        self.assertIn('неполных: 1', self.window.overall_progress_details.text())
        self.assertEqual((self.window.progress_bar.minimum(), self.window.progress_bar.maximum()), (0, 0))
        self.assertIn('Довыгрузка', self.window.progress_title.text())
        self.assertNotIn('100%', self.window.progress_bar.format())


if __name__ == '__main__':
    unittest.main()
