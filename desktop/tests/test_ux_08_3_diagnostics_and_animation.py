"""Offscreen regressions for theme transitions and operator diagnostics."""

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup
from PySide6.QtCore import QAbstractAnimation, QEventLoop, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QWidget

from coordinator import managed_queue
from coordinator.adapters import tia_v17
from coordinator.cli import demo_request
from coordinator.files import atomic_json
from coordinator.store import JobStore
from factory_desktop.services import job_diagnostics
from factory_desktop.services.job_details import describe_job
from factory_desktop.ui import theme_reveal
from factory_desktop.ui.job_details import JobDetailsDialog
from factory_desktop.ui.raw_preview import _AwlHighlighter
from factory_desktop.ui.window import MainWindow


class DiagnosisTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()
        self.job_id = str(uuid.uuid4())
        self.log_dir = self.workspace / 'logs/jobs'
        self.log_dir.mkdir(parents=True)

    def test_operator_actions_for_native_and_windows_failure_signatures(self):
        cases = [
            ({'error': 'com_error: (-2147221164, "Class not registered")'}, 'classic_com_registration', 'Simatic Manager'),
            ({'worker_error': 'COMException: 0x80080005'}, 'classic_com_start', 'Simatic Manager'),
            ({'error': 'RuntimeError:CLASSIC_LEGACY_SUPERVISOR_FAILED; RPC_E_CALL_REJECTED'}, 'classic_com_busy', 'Simatic Manager'),
            ({'error': 'Simatic Manager: project is not in the COM list'}, 'classic_project_missing', 'Обновить COM'),
            ({'error': 'OPENNESS_ACCESS_DENIED: Openness dialog open'}, 'openness', 'Yes'),
            ({'error': 'TIA_PROJECT_UPGRADE_REQUIRED'}, 'tia_upgrade', 'копии'),
            ({'error': 'This project was created with a newer version'}, 'tia_version', 'Справка'),
            ({'error': 'Required WinCC option is missing'}, 'tia_components', 'HSP'),
            ({'error': 'Password required to read project'}, 'protected', 'владельцу проекта'),
            ({'error': 'TIA_V17_SOURCE_CHANGED_DURING_EXPORT'}, 'source_changed', 'обновите список'),
            ({'error': 'TIA_PROJECT_PATH_TOO_LONG'}, 'path_length', '143'),
            ({'limit_reason': 'JOB_MEMORY_EARLY_STOP_THRESHOLD'}, 'memory', 'Диспетчере задач'),
            ({'error': 'PermissionError: [WinError 5] Access is denied'}, 'permission', 'Свойства'),
            ({'error': 'OSError: [WinError 32] Sharing violation'}, 'file_in_use', 'закройте'),
            ({'error': 'CLASSIC_LEGACY_UNVERIFIED_OUTPUT: [WinError 2]'}, 'unverified_output', 'Полная выгрузка'),
            ({'error': 'RuntimeError:OPERATION_TIMEOUT:PORTAL_START'}, 'portal_timeout', 'Openness Access'),
            ({'error': 'ValueError:DELIVERY_DESTINATION_NOT_DIRECTORY'}, 'destination', 'папку'),
            ({'delivery_error': 'DELIVERY_DISK_RESERVE'}, 'disk_space', 'свободное место'),
            ({'error': 'Project is already open in another process'}, 'project_in_use', 'закройте'),
            ({'error': 'FileNotFoundError: [WinError 3]'}, 'file_missing', 'Проводником'),
            ({'admission': {'reasons': ['COORDINATOR_BUSY']}}, 'coordinator_busy', 'очеред'),
            ({'cleanup_error': 'RuntimeError:TIA_V17_CLEANUP_UNPROVEN'}, 'cleanup', 'Windows'),
        ]
        for details, category, action in cases:
            with self.subTest(details=details):
                result = job_diagnostics.diagnose_job({'state': 'FAILED', 'details': details})
                self.assertEqual(result['category'], category)
                self.assertIn(action.casefold(), '\n'.join(result['checklist']).casefold())
                self.assertIn(len(result['checklist']), range(2, 5))
                self.assertTrue(all(step.startswith(f'{i}. ') for i, step in enumerate(result['checklist'], 1)))
                self.assertEqual(result['needs_archive'], category == 'cleanup')

    def test_stage_and_code_are_reported_with_separate_raw_error(self):
        result = job_diagnostics.diagnose_job({'state': 'FAILED', 'details': {
            'last_stage': 'PROJECT_OPEN', 'error': 'RuntimeError:OPERATION_TIMEOUT:PORTAL_START',
        }})
        self.assertIn('Открытие проекта', result['stage'])
        self.assertEqual(result['error_code'], 'OPERATION_TIMEOUT:PORTAL_START')
        self.assertTrue(result['raw_error'].startswith('RuntimeError:'))
        self.assertTrue(result['causes'])

    def test_partial_status_uses_operation_instead_of_terminal_phase(self):
        result = job_diagnostics.diagnose_job({'state': 'PARTIAL', 'details': {
            'phase': 'PARTIAL', 'limit_reason': 'OPERATION_TIMEOUT:ATTRIBUTE_READ',
        }})
        self.assertEqual(result['stage'], 'Чтение атрибутов объекта')
        self.assertEqual(result['error_code'], 'OPERATION_TIMEOUT:ATTRIBUTE_READ')
        self.assertFalse(result['needs_archive'])

    def test_confirmed_classic_cleanup_no_longer_asks_for_an_archive(self):
        result = job_diagnostics.diagnose_job({'state': 'FAILED', 'cleanup_proven': True, 'details': {
            'error': 'CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN',
        }})
        self.assertIn('уже подтверждено', result['summary'])
        self.assertFalse(result['needs_archive'])

    def test_tia_fatal_exception_survives_as_job_diagnostics(self):
        journal = self.workspace / 'errors.jsonl'
        fatal = {'code': 'WORKER_FATAL', 'status': 'PROTECTED', 'exception_type': 'EngineeringSecurityException',
                 'message': 'Openness Access was denied.', 'hresult': -2147467259}
        journal.write_text('invalid older row\n' + '\n'.join(map(json.dumps, (
            fatal, {'code': 'DISPOSE_FAILED', 'status': 'EXPORT_FAILED', 'message': 'Object cleanup error'},
        ))) + '\n', encoding='utf-8')
        error = tia_v17.native_worker_failure(self.workspace)
        result = job_diagnostics.diagnose_job({'state': 'FAILED', 'details': {
            'error': 'RuntimeError:TIA_V17_WORKER_FAILED', 'worker_exception': error,
        }})
        self.assertEqual(result['category'], 'openness')
        self.assertEqual(result['error_code'], 'TIA_V17_WORKER_FAILED')
        self.assertNotIn('Object cleanup error', result['raw_error'])
        self.assertIn('EngineeringSecurityException', result['raw_error'])

    def test_bounded_job_log_can_supply_a_missing_code(self):
        (self.log_dir / f'{self.job_id}.log').write_text(
            ('old line ' + 'x' * 120 + '\n') * 400 + '\n'.join(f'line {i}' for i in range(50))
            + '\n\nERROR RPC_E_CALL_REJECTED\n', encoding='utf-8')
        (self.log_dir / 'coordinator.log').write_text('unrelated entry', encoding='utf-8')
        result = job_diagnostics.diagnose_job({'state': 'FAILED', 'job_id': self.job_id}, self.workspace)
        self.assertLessEqual(len(result['log_excerpt'].splitlines()), 30)
        self.assertNotIn('old line', result['log_excerpt'])
        self.assertNotIn('unrelated entry', result['log_excerpt'])
        self.assertTrue(result['log_excerpt'].endswith('RPC_E_CALL_REJECTED'))
        self.assertEqual(result['error_code'], 'RPC_E_CALL_REJECTED')

    def test_traversal_and_linked_log_are_ignored(self):
        outside = self.workspace / 'outside.log'
        outside.write_text('RPC_E_CALL_REJECTED', encoding='utf-8')
        result = job_diagnostics.diagnose_job({'state': 'FAILED', 'job_id': '../../outside'}, self.workspace)
        self.assertFalse(result['log_excerpt'])
        linked = self.log_dir / f'{self.job_id}.log'
        try:
            linked.symlink_to(outside)
        except OSError:
            # Windows may deny link creation. Exercise the same fail-closed read path.
            with patch.object(job_diagnostics, 'no_links', side_effect=ValueError('REPARSE_PATH')):
                result = job_diagnostics.diagnose_job({'state': 'FAILED', 'job_id': self.job_id}, self.workspace)
        else:
            result = job_diagnostics.diagnose_job({'state': 'FAILED', 'job_id': self.job_id}, self.workspace)
        self.assertFalse(result['log_excerpt'])
        self.assertTrue(result['needs_archive'])

    def test_job_diagnosis_is_available_without_object_evidence(self):
        status = {'job_id': self.job_id, 'state': 'FAILED', 'sealed': False, 'details': {
            'error': 'PermissionError: [WinError 5] Access is denied', 'stage': 'CLASSIC_RESOLVING',
        }}
        atomic_json(self.workspace / f'state/jobs/status/{self.job_id}.json', status)
        detail = describe_job(self.workspace, self.job_id)
        self.assertIn('Поиск точного проекта', detail['diagnostic']['stage'])
        self.assertEqual(detail['diagnostic']['category'], 'permission')
        self.assertFalse(detail['technical_status']['receipt_verified'])
        self.assertIsNone(detail['output_directory'])
        self.assertEqual([problem['object'] for problem in detail['problems']], ['Задание'])

    def test_damaged_receipt_gets_integrity_diagnosis_without_object_evidence(self):
        receipt_ref = f'state/jobs/receipts/{self.job_id}/receipt.json'
        atomic_json(self.workspace / receipt_ref, {})
        atomic_json(self.workspace / f'state/jobs/status/{self.job_id}.json', {
            'job_id': self.job_id, 'state': 'PARTIAL', 'sealed': True, 'details': {
                'receipt': {'path': receipt_ref, 'sha256': '0' * 64},
            },
        })
        detail = describe_job(self.workspace, self.job_id)
        self.assertEqual(detail['diagnostic']['category'], 'integrity')
        self.assertFalse(detail['technical_status']['receipt_verified'])
        self.assertEqual(detail['problems'][0]['reason'], 'Причина не определена')

    def test_prose_protected_and_timeout_do_not_eclipse_specific_rules(self):
        """Ensure prose words and bare generic codes never override specific rules."""
        cases = [
            ('PermissionError: [WinError 5] Access is denied on protected path', 'permission', 'WinError 5'),
            ('RuntimeError:TOTAL_TIMEOUT while reading protected folder', 'timeout', 'TOTAL_TIMEOUT'),
            ('Some unknown error with write-protected media', 'unknown', ''),
            ('Openness access timeout', 'openness', ''),
            ('Openness dialog TIMEOUT', 'openness', ''),
            ('Portal launch timeout', 'portal_timeout', ''),
            ('Portal start TIMEOUT', 'portal_timeout', ''),
            ('RuntimeError:TIMEOUT', 'timeout', 'TIMEOUT'),
            ('RuntimeError:CLASSIC_LEGACY_SUPERVISOR_FAILED; TIMEOUT', 'timeout', 'TIMEOUT'),
            ('RuntimeError:PROTECTED', 'protected', ''),
        ]
        for message, expected_category, expected_code in cases:
            with self.subTest(message=message):
                result = job_diagnostics.diagnose_job({'state': 'FAILED', 'details': {'error': message}})
                self.assertEqual(result['category'], expected_category)
                self.assertEqual(result['error_code'], expected_code)
        # Informational PROTECTED block lines in a job log must not misclassify an unknown failure.
        (self.log_dir / f'{self.job_id}.log').write_text('Block DB10: PROTECTED (skipped)\n', encoding='utf-8')
        result = job_diagnostics.diagnose_job({'state': 'FAILED', 'job_id': self.job_id}, self.workspace)
        self.assertEqual(result['category'], 'unknown')
        self.assertTrue(result['needs_archive'])


class OffscreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        qt_cleanup.register_windows_offscreen_fonts(cls)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name).resolve()

    def window(self):
        window = MainWindow(self.workspace, auto_load=False)
        self.addCleanup(self._close_window, window)
        window.resize(980, 680)
        return window

    def _close_window(self, window):
        window.close()
        self._wait_until(lambda: not window.tasks.active)

    def test_theme_capture_excludes_time_spent_applying_styles_and_settings(self):
        window = QWidget()
        self.addCleanup(window.close)
        window.theme = 'dark'
        window.sidebar_theme_button = QWidget(window)
        window.show()
        clock = [0.0]
        grab = window.grab

        def capture():
            clock[0] += .04
            return grab()

        def set_theme(target):
            clock[0] += 1.2
            window.theme = target

        window.grab = capture
        window.set_theme = set_theme
        with patch.object(theme_reveal, 'time', SimpleNamespace(monotonic=lambda: clock[0])), \
                patch('factory_desktop.ui.motion.motion_enabled', return_value=True):
            theme_reveal.switch_theme(window, 'light')
        self.assertIsInstance(window._theme_reveal, theme_reveal.ThemeReveal)
        window._theme_reveal.finish()

    def test_active_theme_leaves_reveal_and_frames_alone(self):
        window = self.window()
        window.show()
        with patch.object(window, 'set_theme', wraps=window.set_theme) as apply_theme, \
                patch.object(window, 'grab', wraps=window.grab) as grab:
            theme_reveal.switch_theme(window, window.theme)
        apply_theme.assert_not_called()
        grab.assert_not_called()

    def test_sidebar_reveals_after_menu_closes_and_settings_reveals_from_combo(self):
        window = self.window()
        window.set_theme('dark')
        window.show()
        self.app.processEvents()
        menu = window.sidebar_theme_button.menu()
        self.addCleanup(menu.hide)
        captures = []
        grab = window.grab

        def capture():
            captures.append(menu.isVisible())
            return grab()

        with patch('factory_desktop.ui.motion.motion_enabled', return_value=True), \
                patch.object(window, 'grab', side_effect=capture):
            button = window.sidebar_theme_button
            QTest.mouseClick(button, Qt.MouseButton.LeftButton, pos=button.rect().center())
            self.assertTrue(menu.isVisible())
            action = window._theme_actions['light']
            QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
            self.app.processEvents()
            self.assertEqual(captures, [False, False])
            self.assertIsInstance(window._theme_reveal, theme_reveal.ThemeReveal)
            self.assertEqual(window._theme_reveal.origin.toPoint(), button.mapTo(window, button.rect().center()))
            window.show_page(7)
            combo = window.theme_combo
            combo.setCurrentIndex(combo.findData('hybrid'))
            self.assertEqual(window.theme, 'hybrid')
            self.assertIsInstance(window._theme_reveal, theme_reveal.ThemeReveal)
            self.assertEqual(window._theme_reveal.origin.toPoint(), combo.mapTo(window, combo.rect().center()))
        window.set_animations(False)

    def test_disabling_motion_stops_project_checkbox_animation(self):
        window = self.window()
        animation = window.project_table.itemDelegate().animation
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.start()
        self.assertEqual(animation.state(), QAbstractAnimation.State.Running)
        window.set_animations(False)
        self.assertEqual(animation.state(), QAbstractAnimation.State.Stopped)

    def test_awl_directives_and_jump_label_keep_distinct_colors(self):
        document = QTextDocument()
        highlighter = _AwlHighlighter(document)
        highlighter.set_theme(False)
        document.setPlainText('AUTHOR : example\nVERSION : 1.0\nFAMILY : example\nNAME : example\n_101: NOP 0')
        highlighter.rehighlight()
        for index in range(5):
            formats = document.findBlockByNumber(index).layout().formats()
            fmt = formats[0].format
            expected = highlighter.directive if index < 4 else highlighter.label
            self.assertEqual(fmt.foreground().color(), expected.foreground().color())

    def test_inspector_and_both_windows_expose_readable_diagnostics(self):
        request = demo_request()
        identifier = request['request_id']
        self.assertEqual(len(managed_queue.append_requests(self.workspace, [request])), 1)
        with JobStore(self.workspace) as store:
            store.transition(identifier, 'PREPARING')
            store.transition(identifier, 'FAILED', phase='TIA_OPEN',
                             error='RuntimeError:OPERATION_TIMEOUT:PROJECT_OPEN')
        logs = self.workspace / 'logs/jobs'
        logs.mkdir(parents=True, exist_ok=True)
        (logs / f'{identifier}.log').write_text('Test worker stopped', encoding='utf-8')
        window = self.window()
        window.set_animations(False)
        window.show_page(3)
        window.show()
        window.refresh_progress()
        self._wait_until(lambda: window.job_proxy.rowCount() == 1)
        window.job_table.selectRow(0)
        self._wait_until(lambda: (window.job_inspector.detail or {}).get('job_id') == identifier)

        for theme in ('dark', 'light', 'hybrid'):
            window.set_theme(theme)
            for width, height in ((980, 680), (1440, 900)):
                with self.subTest(theme=theme, size=(width, height)):
                    window.resize(width, height)
                    window.open_operator_details()
                    self._wait_until(lambda: bool(window._detail_dialogs))
                    result = window._detail_dialogs[-1]
                    self.assertIsInstance(result, JobDetailsDialog)
                    window.open_operator_diagnostic()

                    def technical_dialog():
                        return next((dialog for dialog in window.findChildren(QDialog)
                                     if dialog.isVisible() and dialog.windowTitle() == 'Диагностика задания'), None)

                    self._wait_until(technical_dialog)
                    technical = technical_dialog()
                    try:
                        self.app.processEvents()
                        self.assertEqual((window.width(), window.height()), (width, height))
                        archive_button = next(
                            (btn for btn in technical.findChildren(QPushButton)
                             if btn.text() == 'Создать диагностический архив ZIP'),
                            None,
                        )
                        self.assertIsNotNone(archive_button)
                        self.assertTrue(archive_button.isVisible())
                        for owner in (window.job_inspector, result, technical):
                            self._check_diagnostic(owner, identifier)
                    finally:
                        result.close()
                        technical.close()
        self.assertFalse(list(logs.glob('diagnostic_*.zip')))

    def _wait_until(self, predicate):
        if predicate():
            return
        loop = QEventLoop()
        poll = QTimer()
        poll.timeout.connect(lambda: loop.quit() if predicate() else None)
        poll.start(20)
        QTimer.singleShot(10000, loop, loop.quit)
        loop.exec()
        poll.stop()
        self.assertTrue(predicate())

    def _check_diagnostic(self, owner, identifier):
        from factory_desktop.ui.details import JobDiagnosticPanel

        panel = owner.findChild(JobDiagnosticPanel)
        self.assertIsNotNone(panel)
        self.assertTrue(panel.checklist.isVisible())
        self.assertIn('1. ', panel.checklist.text())
        self.assertIn('2. ', panel.checklist.text())
        self.assertGreaterEqual(panel.checklist.height(), panel.checklist.heightForWidth(panel.checklist.width()))
        self.assertIn('Открытие', panel.metadata.text())
        self.assertIn('OPERATION_TIMEOUT:PROJECT_OPEN', panel.metadata.text())
        self.assertTrue(panel.log_toggle.isVisible())
        self.assertFalse(panel.log_view.isVisible())
        viewport = panel._scroll.viewport()
        for control in (panel.checklist, panel.log_toggle):
            bounds = QRect(control.mapTo(viewport, QPoint()), control.size())
            self.assertTrue(viewport.rect().contains(bounds), (owner.objectName(), viewport.size(), bounds))
        self.assertTrue(panel.copy_button.isVisible())
        self.assertTrue(owner.rect().contains(QRect(panel.copy_button.mapTo(owner, QPoint()), panel.copy_button.size())))
        self.assertFalse(panel.copy_button.visibleRegion().isEmpty())
        QTest.mouseClick(panel.copy_button, Qt.MouseButton.LeftButton)
        copied = self.app.clipboard().text()
        for expected in (identifier, 'Имитация', 'Ошибка', 'Открытие', 'OPERATION_TIMEOUT:PROJECT_OPEN',
                         '1. ', '2. ', 'Test worker stopped'):
            self.assertIn(expected, copied)
        QTest.mouseClick(panel.log_toggle, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(panel.log_view.isVisible())
        self.assertIn('Test worker stopped', panel.log_view.toPlainText())
        if panel.log_toggle.visibleRegion().isEmpty():
            viewport.parentWidget().ensureWidgetVisible(panel.log_toggle)
        QTest.mouseClick(panel.log_toggle, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertFalse(panel.log_view.isVisible())
