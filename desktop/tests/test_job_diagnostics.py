import unittest

from factory_desktop.services.job_diagnostics import diagnose_job, explain_job


class JobDiagnosticsTests(unittest.TestCase):
    def test_native_reader_failure_identifies_the_read_stage(self):
        status = {'state': 'FAILED', 'details': {
            'phase': 'NATIVE_READER_READING',
            'error': 'ValueError:CLASSIC_NATIVE_FOLDER_READ_FAILED: 00000002 09 FIXTURE_CODE',
        }}
        diagnostic = diagnose_job(status)
        self.assertEqual(diagnostic['error_code'], 'CLASSIC_NATIVE_FOLDER_READ_FAILED')
        self.assertEqual(diagnostic['stage'], 'Чтение проекта NativeReader')
        self.assertIn('00000002', diagnostic['raw_error'])
        _, action = explain_job(status)
        self.assertIn('SIMATIC Manager (COM)', action)

    def test_unverified_classic_output_explains_safe_restart(self):
        message, action = explain_job({'state': 'FAILED', 'details': {
            'error': 'ValueError:CLASSIC_LEGACY_UNVERIFIED_OUTPUT: [WinError 2] The system cannot find the file specified.',
        }})
        self.assertIn('предыдущей выгрузки', message)
        self.assertIn('новую пустую папку', action)
        self.assertIn('Полная выгрузка', action)

    def test_other_unverified_classic_output_does_not_claim_a_missing_file(self):
        message, _ = explain_job({'state': 'FAILED', 'details': {
            'error': 'ValueError:CLASSIC_LEGACY_UNVERIFIED_OUTPUT: FOREIGN_SOURCE',
        }})
        self.assertNotIn('отсутствует', message)
        self.assertIn('подтвердить', message)

    def test_tia_open_failures_have_distinct_human_explanations(self):
        cases = [
            ('TIA_PROJECT_PATH_TOO_LONG', 'путь', 'длину'),
            ('TIA_PROJECT_UPGRADE_REQUIRED', 'обновления проекта', 'версию'),
            ('TIA_PROJECT_INCOMPATIBLE', 'несовместимости', 'диагностику'),
        ]
        for code, message_word, action_word in cases:
            with self.subTest(code=code):
                message, action = explain_job({'state': 'BLOCKED', 'details': {
                    'admission': {'reasons': ['RuntimeError:' + code]}}})
                self.assertIn(message_word, message.lower())
                self.assertIn(action_word, action.lower())
                self.assertNotIn('компиля', action.lower())

    def test_zero_coverage_does_not_claim_empty_or_corrupted_source(self):
        message, action = explain_job({'state': 'FAILED', 'details': {
            'error': 'ValueError:TIA_ZERO_EXPORT_COVERAGE', 'tia_native_run': 'fixture'}})
        self.assertIn('ни одного', message)
        self.assertIn('охват', action.lower())
        self.assertNotIn('поврежд', message.lower())
        self.assertNotIn('проект пуст', message.lower())

    def test_source_changed_does_not_present_unsealed_native_files_as_verified_raw(self):
        message, action = explain_job({'state': 'FAILED', 'details': {
            'error': 'RuntimeError:TIA_V17_SOURCE_CHANGED_DURING_EXPORT',
            'tia_native_run': 'fixture', 'sealed': False, 'exported': 1058}})
        self.assertIn('байт', message.lower())
        self.assertIn('Portal', message)
        self.assertIn('не подтвержд', action.lower())
        self.assertNotIn('неизмен', message.lower())

    def test_total_timeout_limit_is_not_a_blanket_project_failure_for_partial(self):
        message, action = explain_job({'state': 'PARTIAL', 'details': {
            'tia_native_run': 'fixture', 'limit_reason': 'TOTAL_TIMEOUT'}})
        self.assertIn('общий лимит времени', message.lower())
        self.assertIn('проверенные', message.lower())
        self.assertNotIn('ошибкой', message.lower())
        self.assertNotIn('повторите', action.lower())

    def test_failed_total_timeout_does_not_claim_verified_files_exist(self):
        message, action = explain_job({'state': 'FAILED', 'details': {'error': 'RuntimeError:TOTAL_TIMEOUT'}})
        self.assertIn('общий лимит времени', message.lower())
        self.assertNotIn('проверенные файлы сохранены', message.lower())
        self.assertIn('диагности', action.lower())

    def test_partial_limitations_are_not_reported_as_failure(self):
        message, action = explain_job({'state': 'PARTIAL', 'details': {
            'tia_native_run': 'fixture', 'limit_reason': 'NATIVE_API_COVERAGE'}})
        self.assertIn('ограничения API', message)
        self.assertIn('RAW_AUDIT', action)
        self.assertNotIn('ошибкой', message)

    def test_memory_partial_keeps_existing_precise_explanation(self):
        message, action = explain_job({'state': 'PARTIAL', 'details': {
            'tia_native_run': 'fixture', 'limit_reason': 'JOB_MEMORY_EARLY_STOP_THRESHOLD'}})
        self.assertIn('лимита памяти', message)
        self.assertIn('проверенные файлы', message)
        self.assertIn('может снова', action)

    def test_long_path_explains_siemens_directory_limit_and_whole_folder_copy(self):
        folder = 'C:\\' + 'Длинная папка\\' * 13
        source = folder + 'project.ap15_1'
        message, action = explain_job({'state': 'BLOCKED', 'source_path': source,
                                       'details': {'error': 'TIA_PROJECT_PATH_TOO_LONG'}})
        self.assertIn('Siemens TIA Portal', message)
        self.assertIn('143', message)
        self.assertIn('каталог', message)
        self.assertIn(str(len(folder.rstrip('\\'))), message)
        self.assertIn('имя файла', message.lower())
        self.assertIn('всю папку', action.lower())
        self.assertIn('вложенными', action.lower())
        self.assertIn('C:\\Projects\\TIA', action)
        self.assertIn('Добавить источник', action)
        self.assertIn('заново', action)
        self.assertIn('не копирует', action)

    def test_unknown_source_path_does_not_invent_current_directory_length(self):
        message, action = explain_job({'state': 'FAILED', 'details': {'error': 'TIA_PROJECT_PATH_TOO_LONG'}})
        self.assertIn('143', message)
        self.assertNotIn('Текущая длина', message)
        self.assertIn('всю папку', action.lower())

    def test_path_length_can_come_from_details_without_reading_source_files(self):
        source = 'C:/Исходники/Машина 1/project.ap14'
        message, _ = explain_job({'state': 'FAILED', 'details': {
            'error': 'TIA_PROJECT_PATH_TOO_LONG', 'source_path': source}})
        self.assertIn('Текущая длина каталога: ' + str(len('C:/Исходники/Машина 1')), message)

    def test_alias_rejection_keeps_its_distinct_explanation(self):
        message, _ = explain_job({'state': 'FAILED', 'details': {'error': 'TIA_PROJECT_PATH_ALIAS_UNSUPPORTED'}})
        self.assertIn('виртуальный диск', message)

    def test_low_memory_and_classic_supervisor_diagnostics_show_real_cause(self):
        msg_tia, act_tia = explain_job({'state': 'FAILED', 'details': {'error': 'RuntimeError:INSUFFICIENT_SYSTEM_MEMORY_HEADROOM'}})
        self.assertIn('оперативной памяти', msg_tia.lower())
        self.assertIn('продолжение', act_tia.lower())

        msg_cls, act_cls = explain_job({'state': 'FAILED', 'details': {'error': 'RuntimeError:CLASSIC_MEMORY_HEADROOM_REQUIRED: свободно 900 МиБ'}})
        self.assertIn('STEP 7 Classic', msg_cls)
        self.assertIn('продолжение', act_cls.lower())

        msg_sup, _ = explain_job({'state': 'FAILED', 'details': {
            'error': 'RuntimeError:CLASSIC_LEGACY_SUPERVISOR_FAILED: LEGACY_OUTPUT_TREE_LIMIT; Could not find path'
        }})
        self.assertIn('STEP 7 Classic', msg_sup)
        self.assertIn('Could not find path', msg_sup)

    def test_low_memory_dialog_flow_persists_override_or_cancels(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from coordinator.settings import load_settings
        from factory_desktop.ui.jobs_v01 import JobsMixin, LOW_MEMORY_WARN_BYTES

        class DummyWindow(JobsMixin):
            def __init__(self, workspace):
                self.workspace = workspace
                self._progress_snapshot = {'managed': True}
                self._low_memory_warned_live = False
                self.paused = False
                self.logs = []
                self.prompt_calls = []
                self.answer = True
            def log(self, text): self.logs.append(text)
            def pause_operator_queue(self): self.paused = True
            def _ask_low_memory_dialog(self, title, text, continue_label, cancel_label):
                self.prompt_calls.append((title, text, continue_label, cancel_label))
                return self.answer

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            win = DummyWindow(ws)

            # 1) Small-RAM host (7 GiB) with 1.4 GiB free -> starts immediately without prompt
            with patch('factory_desktop.ui.jobs_v01._read_system_ram', return_value=(int(1.4 * 1024 ** 3), 7 * 1024 ** 3)):
                self.assertTrue(win._confirm_low_memory_for_start(has_classic=True))
                self.assertEqual(win.prompt_calls, [])
                self.assertFalse(load_settings(ws).allow_low_memory)

            # 2) Below 1 GiB free + user cancels -> blocks start and keeps allow_low_memory=False
            win.answer = False
            with patch('factory_desktop.ui.jobs_v01._read_system_ram', return_value=(800 * 1024 ** 2, 7 * 1024 ** 3)):
                self.assertFalse(win._confirm_low_memory_for_start(has_classic=True))
                self.assertEqual(len(win.prompt_calls), 1)
                self.assertIn('меньше 1 ГБ', win.prompt_calls[-1][1])
                self.assertFalse(load_settings(ws).allow_low_memory)

            # 3) Below 1 GiB free + user chooses Continue -> persists allow_low_memory=True
            win.answer = True
            with patch('factory_desktop.ui.jobs_v01._read_system_ram', return_value=(800 * 1024 ** 2, 7 * 1024 ** 3)):
                self.assertTrue(win._confirm_low_memory_for_start(has_classic=True))
                self.assertTrue(load_settings(ws).allow_low_memory)

            # 4) Once RAM is back above 1 GiB -> auto-resets allow_low_memory=False without prompting
            with patch('factory_desktop.ui.jobs_v01._read_system_ram', return_value=(LOW_MEMORY_WARN_BYTES + 100 * 1024 ** 2, 7 * 1024 ** 3)):
                self.assertTrue(win._confirm_low_memory_for_start(has_classic=False))
                self.assertFalse(load_settings(ws).allow_low_memory)

            # 5) Live drop below 1 GiB during export -> prompts once; Cancel pauses queue
            win._low_memory_warned_live = False
            win.answer = False
            with patch('factory_desktop.ui.jobs_v01._read_system_ram', return_value=(700 * 1024 ** 2, 7 * 1024 ** 3)):
                win._check_live_low_memory(True)
                self.assertTrue(win.paused)
                # Second tick does not spam the dialog
                calls_before = len(win.prompt_calls)
                win._check_live_low_memory(True)
                self.assertEqual(len(win.prompt_calls), calls_before)

    def test_low_memory_remember_checkbox_and_settings_policy_control_behavior(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from coordinator.settings import load_settings, set_low_memory_policy
        from factory_desktop.ui.jobs_v01 import JobsMixin, LOW_MEMORY_WARN_BYTES

        class RememberDummy(JobsMixin):
            def __init__(self, workspace):
                self.workspace = workspace
                self._progress_snapshot = {'managed': True}
                self._low_memory_warned_live = False
                self._last_low_memory_remember = False
                self.paused = False
                self.synced = []
                self.logs = []
                self.prompt_calls = []
                self.answer = True
                self.remember_answer = False
            def log(self, text): self.logs.append(text)
            def pause_operator_queue(self): self.paused = True
            def _sync_low_memory_policy_ui(self, policy): self.synced.append(policy)
            def _ask_low_memory_dialog(self, title, text, continue_label, cancel_label):
                self.prompt_calls.append((title, text))
                self._last_low_memory_remember = self.remember_answer
                return self.answer

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            win = RememberDummy(ws)
            self.assertEqual(load_settings(ws).low_memory_policy, 'ask')
            with self.assertRaisesRegex(ValueError, 'LOW_MEMORY_POLICY_INVALID'):
                set_low_memory_policy(ws, 'bogus')

            # Checking "Remember" + Continue saves low_memory_policy='continue' & skips future prompts.
            win.answer = True
            win.remember_answer = True
            with patch('factory_desktop.ui.jobs_v01._read_system_ram', return_value=(700 * 1024 ** 2, 7 * 1024 ** 3)):
                win._check_live_low_memory(True)
                self.assertEqual(len(win.prompt_calls), 1)
                self.assertEqual(load_settings(ws).low_memory_policy, 'continue')
                self.assertTrue(load_settings(ws).allow_low_memory)
                self.assertEqual(win.synced, ['continue'])

                # Subsequent start & live checks never prompt again under 'continue'.
                self.assertTrue(win._confirm_low_memory_for_start(has_classic=True))
                win._low_memory_warned_live = False
                win._check_live_low_memory(True)
                self.assertEqual(len(win.prompt_calls), 1)
                self.assertFalse(win.paused)

            # Policy 'pause' auto-cancels start and auto-pauses live export without prompting.
            set_low_memory_policy(ws, 'pause')
            self.assertEqual(load_settings(ws).low_memory_policy, 'pause')
            self.assertFalse(load_settings(ws).allow_low_memory)
            with patch('factory_desktop.ui.jobs_v01._read_system_ram', return_value=(700 * 1024 ** 2, 7 * 1024 ** 3)):
                self.assertFalse(win._confirm_low_memory_for_start(has_classic=False))
                win._low_memory_warned_live = False
                win._check_live_low_memory(True)
                self.assertTrue(win.paused)
                self.assertEqual(len(win.prompt_calls), 1)

            # MainWindow Settings combobox initializes from workspace and persists changes.
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            import qt_cleanup  # noqa: F401
            from PySide6.QtWidgets import QApplication
            from factory_desktop.ui.window import MainWindow
            app = QApplication.instance() or QApplication([])
            with patch('factory_desktop.ui.window.APP_ROOT', ws / 'app'):
                mw = MainWindow(ws, auto_load=False)
            self.addCleanup(mw.close)
            self.assertEqual(mw.low_memory_policy_combo.currentData(), 'pause')
            mw.low_memory_policy_combo.setCurrentIndex(mw.low_memory_policy_combo.findData('continue'))
            app.processEvents()
            self.assertEqual(load_settings(ws).low_memory_policy, 'continue')
            self.assertTrue(load_settings(ws).allow_low_memory)
            mw.low_memory_policy_combo.setCurrentIndex(mw.low_memory_policy_combo.findData('ask'))
            app.processEvents()
            self.assertEqual(load_settings(ws).low_memory_policy, 'ask')
