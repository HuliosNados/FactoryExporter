"""Synthetic read-only fixtures and offscreen result-card interactions."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup
import csv
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from coordinator.files import atomic_json, digest
from factory_desktop.services.job_details import describe_job
from factory_desktop.ui.job_details import JobDetailsDialog


class JobDetailsV01Tests(unittest.TestCase):
    def test_cax_device_requires_verified_log_and_is_reported_once(self):
        from factory_desktop.services.job_details import _evidence
        directory = 'state/jobs/tia_v17/' + self.job_id
        audit = self.workspace / directory / 'RAW_AUDIT.json'
        codes = {'CAX_EXPORT_FAILED': 1}
        atomic_json(audit, {'jobs': [{'errors_by_code': codes, 'gaps_by_code': codes}]})
        log = audit.parent / 'partial_cax/PARTIAL_native_cax.log'
        log.parent.mkdir()
        log.write_text('ERROR: device Panel is being skipped. The required attribute TypeIdentifier is invalid or missing.',
                       encoding='utf-8')
        files = [dict(path=p.relative_to(self.workspace).as_posix(), sha256=digest(p), bytes=p.stat().st_size)
                 for p in (audit, log)]
        receipt = dict(request={}, result=dict(files=files))
        problems, _ = _evidence(self.workspace, receipt)
        self.assertEqual([problem['object'] for problem in problems], ['Panel'])
        log.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            _evidence(self.workspace, receipt)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.workspace = self.root / 'workspace'
        self.job_id = str(uuid.uuid4())
        self.status = {'job_id': self.job_id, 'state': 'PARTIAL', 'execution_kind': 'NATIVE',
                       'sealed': True, 'details': {'started_utc': '2026-11-20T10:00:00Z',
                                                   'finished_utc': '2026-11-20T10:01:05Z'}}
        self.status_path = self.workspace / f'state/jobs/status/{self.job_id}.json'
        self.receipt_path = self.workspace / f'state/jobs/receipts/{self.job_id}/receipt.json'
        self.output = self.root / 'destination/export'
        self.output.mkdir(parents=True)
        self.source = self.root / 'source/project.s7p'
        self.source.parent.mkdir()
        self.source.write_bytes(b'fixture only')

    def save(self):
        atomic_json(self.status_path, self.status)

    def classic(self, codes, *, programs=None, native_reader=False):
        marker = self.output / 'STEP7_EXPORT_COMPLETE.json'
        atomic_json(marker, {'RunId': 'fixture-run', 'RunStartedUtc': '2026-11-20T10:00:00Z',
                             'ProjectPath': str(self.source)})
        exceptions = self.output / 'STEP7_EXCEPTIONS.csv'
        with exceptions.open('w', encoding='utf-16', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=['Program', 'Block', 'Status'])
            writer.writeheader()
            for index, code in enumerate(codes):
                writer.writerow({'Program': 'CPU program', 'Block': f'DB{index + 1}', 'Status': code})
        members = [marker, exceptions]
        if programs is not None:
            inventory = self.output / 'STEP7_PROGRAM_INSTANCES.csv'
            with inventory.open('w', encoding='utf-8-sig', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow(('ProgramName', 'ProgramIdentityKey', 'IdentityStatus', 'BlockInventoryStatus'))
                writer.writerows(programs)
            members.append(inventory)
        source = {'path': str(self.source), 'format': 'STEP7_CLASSIC'}
        if native_reader:
            source['classic_engine'] = 'native_reader'
        receipt = {'schema': 'factory-job-receipt-v2', 'job_id': self.job_id, 'execution_kind': 'NATIVE',
                   'audit': {'verified': True, 'kind': 'NATIVE'},
                   'request': {'request_id': self.job_id, 'source': source,
                               'delivery': {'destination': str(self.output.parent)}},
                   'result': {'direct_output': True, 'output_path': str(self.output), 'source_unchanged': True,
                              'cleanup_proven': True, 'run_id': 'fixture-run', 'run_started_utc': '2026-11-20T10:00:00Z',
                              'raw_files': [{'path': str(path), 'bytes': path.stat().st_size, 'sha256': digest(path)}
                                            for path in members]}}
        atomic_json(self.receipt_path, receipt)
        self.status['details']['receipt'] = {'path': self.receipt_path.relative_to(self.workspace).as_posix(),
                                             'sha256': digest(self.receipt_path)}
        self.save()

    def dialog(self, detail):
        dialog = JobDetailsDialog(None, detail)
        dialog.show()
        self.app.processEvents()
        self.addCleanup(dialog.close)
        return dialog

    def test_three_problem_preview_expands_and_technical_action_is_separate(self):
        self.classic(['NOT_FOUND'] * 5)
        detail = describe_job(self.workspace, self.job_id)
        self.assertEqual(len(detail['problems']), 5)
        self.assertEqual(detail['duration'], 65)
        dialog = self.dialog(detail)
        self.assertEqual(sum(label.isVisible() for label in dialog.problem_labels), 3)
        spy = QSignalSpy(dialog.technical_requested)
        QTest.mouseClick(dialog.show_all_button, Qt.MouseButton.LeftButton)
        self.assertEqual(sum(label.isVisible() for label in dialog.problem_labels), 5)
        self.assertFalse(dialog.show_all_button.isVisible())
        QTest.mouseClick(dialog.technical_button, Qt.MouseButton.LeftButton)
        self.assertEqual(spy.at(0), [self.job_id])

    def test_unknown_cause_never_exposes_exception_as_human_reason(self):
        self.classic(['Traceback: secret-native-code'])
        detail = describe_job(self.workspace, self.job_id)
        self.assertEqual(detail['problems'][0]['reason'], 'Причина не определена')
        self.assertTrue(all(detail['counts'][key] is None for key in ('total', 'success', 'errors', 'skipped', 'remaining')))
        self.assertNotIn('Traceback', self.dialog(detail).problem_labels[0].text())

    def test_protected_excluded_note_and_public_counters_stay_in_supplied_unit(self):
        self.classic(['PROTECTED', 'NOT_FOUND'])
        counts = dict(total=8, success=5, errors=1, skipped=1, remaining=1, unit='блоков', protected_excluded=3)
        detail = describe_job(self.workspace, self.job_id, counts=counts)
        self.assertEqual(detail['counts'], counts)
        self.assertEqual(len(detail['problems']), 1)
        dialog = self.dialog(detail)
        self.assertIn('исключены из счётчиков', dialog.protected_note.text())
        self.assertNotIn(': 3',dialog.protected_note.text())
        self.assertIn(': 3',dialog.protected_note.toolTip())

    def test_corrupt_receipt_is_rejected_before_report_read_and_disables_folder(self):
        self.classic(['NOT_FOUND'])
        self.receipt_path.write_bytes(b'corrupt')
        detail = describe_job(self.workspace, self.job_id)
        self.assertFalse(detail['technical_status']['receipt_verified'])
        self.assertIsNone(detail['output_directory'])
        self.assertEqual(detail['problems'][0]['reason'], 'Причина не определена')
        self.assertFalse(self.dialog(detail).output_button.isEnabled())

    def test_report_hash_change_never_supplies_stale_reasons(self):
        self.classic(['NOT_FOUND'])
        (self.output / 'STEP7_EXCEPTIONS.csv').write_bytes(b'replaced')
        detail = describe_job(self.workspace, self.job_id)
        self.assertIsNone(detail['output_directory'])
        self.assertEqual(detail['problems'][0]['reason'], 'Причина не определена')

    def test_native_reader_shows_unresolved_cpu_even_when_block_export_succeeds(self):
        self.status['state'] = 'SUCCEEDED'
        self.classic([], native_reader=True, programs=[
            ('Программа', 'native:00000001', 'PROVEN', 'READ'),
            ('Программа', 'native:00000002', 'CONTROLLER_UNRESOLVED', 'READ'),
        ])
        detail = describe_job(self.workspace, self.job_id)
        self.assertEqual(detail['environment'], 'STEP 7 Classic · NativeReader')
        self.assertEqual(detail['state'], 'Завершено')
        self.assertEqual(detail['output_directory'], str(self.output))
        self.assertEqual([problem['object'] for problem in detail['problems']], ['Программа · native:00000002'])
        self.assertIn('связать программу с ПЛК', self.dialog(detail).problem_labels[0].text())

        inventory = self.output / 'STEP7_PROGRAM_INSTANCES.csv'
        inventory.write_bytes(inventory.read_bytes().replace(b'CONTROLLER_UNRESOLVED', b'PROVEN'))
        detail = describe_job(self.workspace, self.job_id)
        self.assertIsNone(detail['output_directory'])
        self.assertTrue(detail['technical_status']['problem_placeholder'])

    def test_classic_partial_reports_program_inventory_gap_without_block_exceptions(self):
        self.classic([], programs=[
            ('ПЛК 1', 'plc1', 'PROVEN', 'READ'),
            ('ПЛК 2', 'plc2', 'PROVEN', 'FAILED'),
        ])
        detail = describe_job(self.workspace, self.job_id)
        self.assertEqual(detail['state'], 'Частично выгружено')
        self.assertEqual([problem['object'] for problem in detail['problems']], ['ПЛК 2 · plc2'])
        self.assertIn('списка блоков', detail['problems'][0]['reason'])

    def test_output_opens_only_after_explicit_click(self):
        self.classic([])
        with patch('factory_desktop.ui.job_details.QDesktopServices.openUrl') as open_url:
            dialog = self.dialog(describe_job(self.workspace, self.job_id))
            open_url.assert_not_called()
            QTest.mouseClick(dialog.output_button, Qt.MouseButton.LeftButton)
            self.assertEqual(open_url.call_args.args[0].toLocalFile(), str(self.output).replace('\\', '/'))

    def test_unsealed_job_has_real_state_and_unknown_times_without_receipt(self):
        self.status.update(state='QUEUED', sealed=False)
        self.status['details'] = {}
        self.save()
        detail = describe_job(self.workspace, self.job_id)
        self.assertEqual(detail['state'], 'В очереди')
        self.assertIsNone(detail['duration'])
        self.assertIsNone(detail['output_directory'])
        self.assertFalse(detail['problems'])

    def test_tia_audit_requires_receipt_membership_and_hash(self):
        report_dir = f'state/jobs/tia_v17/{self.job_id}/native-run'
        audit = self.workspace / report_dir / 'RAW_AUDIT.json'
        atomic_json(audit, {'jobs': [{'errors_by_code': {'UNRECOGNIZED_NATIVE_CODE': 2}, 'gaps_by_code': {}}]})
        events = audit.parent / 'errors.jsonl'
        events.write_text('{"code":"UNRECOGNIZED_NATIVE_CODE","native_path":"PLC/DB5"}\n', encoding='utf-8')
        receipt = {'schema': 'factory-job-receipt-v2', 'job_id': self.job_id, 'execution_kind': 'NATIVE',
                   'audit': {'verified': True, 'kind': 'NATIVE'},
                   'request': {'request_id': self.job_id, 'source': {'format': 'TIA_PORTAL', 'path': 'P.ap17'}},
                   'result': {'reports': [{'directory': report_dir}], 'files': [
                       {'path': path.relative_to(self.workspace).as_posix(), 'bytes': path.stat().st_size, 'sha256': digest(path)}
                       for path in (audit, events)]}}
        atomic_json(self.receipt_path, receipt)
        self.status['details']['receipt'] = {'path': self.receipt_path.relative_to(self.workspace).as_posix(),
                                             'sha256': digest(self.receipt_path)}
        self.save()
        detail = describe_job(self.workspace, self.job_id)
        self.assertEqual(detail['environment'], 'TIA Portal')
        self.assertEqual(detail['problems'][0]['reason'], 'Причина не определена')
        self.assertEqual(detail['problems'][0]['object'], 'PLC/DB5')
        self.assertEqual(detail['output_directory'], str(audit.parent))
        audit.write_text('{}', encoding='utf-8')
        self.assertIsNone(describe_job(self.workspace, self.job_id)['output_directory'])

    def test_reliability_quick_actions_verification_note_and_project_dialog(self):
        from coordinator.settings import effective_settings_for_source, get_project_override
        from factory_desktop.ui.job_details import ProjectReliabilityDialog

        self.classic([])
        self.status['state'] = 'PARTIAL'
        self.status['cleanup_proven'] = True
        self.status['details']['error'] = 'TOTAL_TIMEOUT'
        self.status['details']['delivery_status'] = 'SAVED_SHA_DEFERRED'
        self.status['details']['verification_summary'] = {
            'source_protection': 'ENFORCED',
            'completeness_check': 'deferred',
            'sha_recheck_status': 'DEFERRED',
            'source_freshness_checked': False,
        }
        self.save()

        detail = describe_job(self.workspace, self.job_id)
        action_ids = [item['id'] for item in detail['quick_actions']]
        self.assertIn('verify_delivery_now', action_ids)
        self.assertIn('increase_timeout_retry', action_ids)
        self.assertIn('project_settings', action_ids)
        self.assertIn('Повторная сверка SHA-256 отложена.', detail['verification_note'])
        self.assertIn('Актуальность исходника не проверялась.', detail['verification_note'])

        dialog = self.dialog(detail)
        self.assertFalse(dialog.verification_note.isHidden())
        self.assertGreaterEqual(len(dialog.quick_action_buttons), 3)

        settings_dlg = ProjectReliabilityDialog(
            None,
            self.workspace,
            source_path=str(self.source),
            title='Fixture',
            source_format='STEP7_CLASSIC',
            can_retry=True,
        )
        self.addCleanup(settings_dlg.close)
        settings_dlg.timeout_spin.setValue(12000)
        settings_dlg.sha_combo.setCurrentIndex(settings_dlg.sha_combo.findData('deferred'))
        settings_dlg._save(retry=False)

        self.assertTrue(get_project_override(self.workspace, self.source))
        eff = effective_settings_for_source(self.workspace, self.source)
        self.assertEqual(eff.resource_limits['classic_timeout_seconds'], 12000)
        self.assertEqual(eff.verification_policy['delivery_sha_recheck'], 'deferred')

        settings_dlg._reset_override()
        self.assertEqual(get_project_override(self.workspace, self.source), {})


if __name__ == '__main__':
    unittest.main()
