import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[1]


class JobsAndProgressTests(unittest.TestCase):
    def setUp(self):
        temporary = APP_ROOT / 'storage' / 'tests_jobs'
        temporary.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=temporary)
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def write(self, relative, document):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document), encoding='utf-8')
        return path

    def journal(self, *, state='RUNNING', guard=None):
        run = self.root / 'KT4_TIA_LAB' / 'runs' / 'canary_fixture'
        job = run / 'd_fixture'
        job.mkdir(parents=True)
        result = {'run_state': state, 'results': [{'descriptor_id': 'd_fixture',
            'source': 'X:/read-only/Project.ap16', 'job_directory': str(job),
            'run_state': state, 'status': 'INVENTORIED_ONLY',
            'watchdog': guard or {}}]}
        self.write('KT4_TIA_LAB/logs/LAST_CANARY.json', {'run_directory': str(run)})
        self.write('KT4_TIA_LAB/runs/canary_fixture/TIA_CANARY_RESULTS.json', result)
        return run, job

    def test_missing_progress_is_empty(self):
        from factory_desktop.adapters.progress import read_progress
        self.assertEqual(read_progress(self.root), [])

    def test_inventory_does_not_invent_denominator_eta_or_success(self):
        from factory_desktop.adapters.progress import read_progress
        _, job = self.journal()
        (job / 'bulk_checkpoint.json').write_text(json.dumps({'completed_operations': 4,
            'export_attempts': 2, 'queued_tasks': 9, 'state': 'PROVISIONAL_UNTIL_SOURCE_CLEANUP_AND_RAW_AUDIT'}))
        (job / 'active_operation.json').write_text(json.dumps({'operation_id': 7, 'phase': 'CAMPAIGN_SCAN', 'native_path': '/Project/CPU'}))
        row = read_progress(self.root)[0]
        self.assertEqual(row['processed'], 4)
        self.assertEqual(row['stage'], 'inventory')
        self.assertIsNone(row['total'])
        self.assertIsNone(row['percent'])
        self.assertIsNone(row['eta_seconds'])
        self.assertIsNone(row['successful'])
        self.assertIsNone(row['portal_sessions'])
        self.assertTrue(row['mutable'])
        self.assertFalse(row['sealed'])

    def test_finite_export_queue_has_supported_operations_denominator(self):
        from factory_desktop.adapters.progress import read_progress
        _, job = self.journal(state='COMPLETED_WITH_GAPS', guard={'worker_exit_code': 0,
            'portal_cleanup_proven': True, 'assigned_processes_terminated': True, 'job_process_ids_after': []})
        (job / 'bulk_session_result.json').write_text(json.dumps({'stop_reason': 'BOUNDED_OPERATION_LIMIT',
            'completed_operations': 9, 'remaining_in_process': 3, 'native_export_attempts': 5,
            'export_phase_scheduled': True, 'all_project_api_complete': False}))
        row = read_progress(self.root)[0]
        self.assertEqual((row['processed'], row['total'], row['remaining']), (9, 12, 3))
        self.assertEqual(row['percent'], 75.0)
        self.assertEqual(row['stage'], 'partial')
        self.assertEqual(row['denominator_scope'], 'SUPPORTED_ELIGIBLE_OPERATIONS_ONLY')
        self.assertEqual(row['portal_sessions'], 0)
        self.assertFalse(row['whole_project_complete'])

    def test_unhealthy_worker_overrides_completed_sidecar(self):
        from factory_desktop.adapters.progress import read_progress
        _, job = self.journal(state='COMPLETED', guard={'worker_exit_code': 5})
        (job / 'bulk_session_result.json').write_text(json.dumps({'stop_reason': 'QUEUE_CLOSED_WITH_EXPLICIT_GAPS',
            'completed_operations': 9, 'remaining_in_process': 0, 'export_phase_scheduled': True}))
        row = read_progress(self.root)[0]
        self.assertEqual(row['stage'], 'failed')
        self.assertNotEqual(row['status'], 'QUEUE_CLOSED_WITH_EXPLICIT_GAPS')

    def test_tail_ignores_incomplete_append_and_reads_last_complete_memory(self):
        from factory_desktop.adapters.progress import read_progress
        _, job = self.journal()
        (job / 'memory_samples.jsonl').write_bytes(b'{"event":"SYSTEM_MEMORY","used_bytes":123}\n{"event":')
        row = read_progress(self.root)[0]
        self.assertEqual(row['memory_bytes'], 123)
        self.assertIsNone(row['eta_seconds'])

    def test_progress_pointer_cannot_escape_lab_runs(self):
        from factory_desktop.adapters.progress import read_progress
        self.write('KT4_TIA_LAB/logs/LAST_CANARY.json', {'run_directory': str(self.root / 'outside')})
        row = read_progress(self.root)[0]
        self.assertEqual(row['status'], 'LIVE_OBSERVATION_TRANSIENTLY_UNAVAILABLE')
        self.assertIn('BOUNDARY', row['diagnostic'])

    def test_oversize_or_partial_json_is_diagnostic_not_false_completed(self):
        from factory_desktop.adapters.progress import read_progress
        _, job = self.journal()
        with (job / 'active_operation.json').open('wb') as stream:
            stream.truncate(8 * 1024 * 1024 + 1)
        row = read_progress(self.root)[0]
        self.assertTrue(any('SIZE_LIMIT' in value for value in row['diagnostics']))
        self.assertNotEqual(row['stage'], 'completed')
        (job / 'active_operation.json').write_text('{')
        row = read_progress(self.root)[0]
        self.assertTrue(row['diagnostics'])

    def test_blocked_prelaunch_entry_without_job_directory_is_visible(self):
        from factory_desktop.adapters.progress import read_progress
        run, job = self.journal(state='COMPLETED_WITH_GAPS')
        path = run / 'TIA_CANARY_RESULTS.json'
        value = json.loads(path.read_text())
        value['results'][0].pop('job_directory')
        value['results'][0].update(status='VERSION_UNAVAILABLE', run_state='BLOCKED')
        path.write_text(json.dumps(value))
        row = read_progress(self.root)[0]
        self.assertEqual(row['stage'], 'blocked')
        self.assertEqual(row['project_id'], 'd_fixture')

    def test_invalid_nested_journal_is_diagnostic(self):
        from factory_desktop.adapters.progress import read_progress
        run, _ = self.journal()
        path = run / 'TIA_CANARY_RESULTS.json'
        value = json.loads(path.read_text())
        value['results'][0]['watchdog'] = 'incomplete schema'
        path.write_text(json.dumps(value))
        row = read_progress(self.root)[0]
        self.assertEqual(row['status'], 'LIVE_OBSERVATION_TRANSIENTLY_UNAVAILABLE')

    def test_shared_reader_does_not_block_atomic_replacement(self):
        import os
        from factory_desktop.adapters.progress import _shared_open
        path = self.write('old.json', {'value': 1})
        fresh = self.write('replacement.json', {'value': 2})
        with _shared_open(path) as stream:
            if os.name == 'nt':
                # The native worker uses File.Replace / ReplaceFileW, not MoveFileEx.
                import ctypes
                from ctypes import wintypes
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel.ReplaceFileW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                    wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]
                if not kernel.ReplaceFileW(str(path), str(fresh), None, 0, None, None):
                    raise ctypes.WinError(ctypes.get_last_error())
            else:
                os.replace(fresh, path)
            self.assertEqual(json.loads(stream.read()), {'value': 1})
        self.assertEqual(json.loads(path.read_text()), {'value': 2})

    def test_preparing_run_without_jobs_still_has_unknown_progress_row(self):
        from factory_desktop.adapters.progress import read_progress
        run, _ = self.journal()
        path = run / 'TIA_CANARY_RESULTS.json'
        path.write_text(json.dumps({'run_state': 'RUNNING', 'results': [],
            'coverage': [{'descriptor_id': 'd_fixture', 'state': 'NOT_RUN'}]}))
        rows = read_progress(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['stage'], 'preparing')
        self.assertIsNone(rows[0]['total'])
        self.assertIsNone(rows[0]['portal_sessions'])

    def valid_project(self):
        return {'id': 'd_source', 'name': 'KM4', 'path': 'X:/original/Project.ap16',
                'version': '16', 'source_hash': 'a' * 64,
                'asset_uuid': '1605a869-f576-548b-8899-d3fb46396af3',
                'identity_status': 'REVIEWED', 'source_manifest': 'X:/proof/source.json',
                'metadata': {'authoritative': True, 'project_key': 'key1',
                             'checkpoint': {'path': 'X:/proof/checkpoint.json', 'sha256': 'b' * 64}}}

    def prepare(self, project=None, **kwargs):
        from factory_desktop.services import jobs
        with patch.object(jobs, 'APPLICATION_ROOT', self.root):
            return jobs.prepare_job(project or self.valid_project(), self.root / 'output', **kwargs)

    def test_job_is_persisted_reviewable_request_without_dispatch(self):
        result = self.prepare(operation='continue')
        path = Path(result['request_path'])
        self.assertTrue(path.is_relative_to(self.root / 'storage' / 'jobs'))
        stored = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(stored['schema'], 'factory-exporter-desktop-job-request-v1')
        self.assertEqual(stored['status'], 'WAITING_FOR_COORDINATOR')
        self.assertEqual(stored['status_label'], 'Ожидает подключения координатора')
        self.assertFalse(stored['dispatch_enabled'])
        self.assertFalse(stored['native_launched'])
        self.assertEqual(stored['source']['expected_sha256'], 'a' * 64)
        self.assertEqual(stored['source']['exact_version'], '16')
        self.assertTrue(stored['identity']['reviewed'])
        self.assertEqual(stored['checkpoint']['sha256'], 'b' * 64)
        self.assertEqual(stored['requested_operation'], 'continue')
        self.assertEqual(stored['constraints']['worker_total_timeout_seconds'], 600)
        self.assertTrue(stored['dry_run']['only_request_prepared'])
        self.assertIn('COORDINATOR_INTERFACE_UNAVAILABLE', stored['dry_run']['blocking_reasons'])
        self.assertEqual(list(self.root.glob('output')), [])

    def test_missing_proof_stays_unreviewed_and_blocks_dry_run(self):
        project = {'id': 'd_unknown', 'name': 'KM4'}
        result = self.prepare(project)
        self.assertFalse(result['identity']['reviewed'])
        self.assertFalse(result['dry_run']['eligible_for_dispatch'])
        for reason in ('MISSING_SOURCE_SHA256', 'MISSING_EXACT_VERSION', 'MISSING_SOURCE_PATH', 'IDENTITY_NOT_REVIEWED'):
            self.assertIn(reason, result['dry_run']['blocking_reasons'])

    def test_duplicate_requests_are_append_only(self):
        first, second = self.prepare(), self.prepare()
        self.assertNotEqual(first['request_id'], second['request_id'])
        self.assertNotEqual(first['request_path'], second['request_path'])
        self.assertEqual(len(list((self.root / 'storage' / 'jobs').glob('*.json'))), 2)

    def test_malformed_source_hash_is_rejected_before_write(self):
        project = self.valid_project()
        project['source_hash'] = 'not-a-sha'
        with self.assertRaisesRegex(ValueError, 'SOURCE_SHA256'):
            self.prepare(project)
        self.assertFalse((self.root / 'storage' / 'jobs').exists())

    def test_destination_escape_or_unknown_operation_is_rejected(self):
        from factory_desktop.services import jobs
        with patch.object(jobs, 'APPLICATION_ROOT', self.root):
            with self.assertRaisesRegex(ValueError, 'OUTPUT_BOUNDARY'):
                jobs.prepare_job(self.valid_project(), self.root.parent / 'outside')
        with self.assertRaisesRegex(ValueError, 'OPERATION'):
            self.prepare(operation='execute')
        self.assertFalse((self.root / 'storage' / 'jobs').exists())


if __name__ == '__main__':
    unittest.main()