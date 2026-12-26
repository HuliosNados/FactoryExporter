import csv
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from coordinator.files import atomic_json, digest


class ClassicCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.destination = self.root / 'exports'
        self.first = self.source('one')
        self.second = self.source('two')

    def source(self, name):
        path = self.root / name / 'same.s7p'
        path.parent.mkdir()
        path.write_bytes(b'SYNTHETIC_STEP7')
        return path

    def build(self, rows, destination=None):
        from factory_desktop.services.classic_catalog import build_catalog
        return build_catalog(self.workspace, rows, self.destination if destination is None else destination)

    def test_com_names_and_exact_paths_survive_reordering_without_fake_machine_identity(self):
        raw = [{'Index': 1, 'Name': 'COM name', 'LogPath': str(self.first)},
               {'Index': 2, 'Name': 'COM name', 'LogPath': str(self.second)}]
        projects = self.build(raw)['projects']
        reordered = self.build([dict(raw[1], Index=1), dict(raw[0], Index=2)])['projects']
        self.assertEqual([p['name'] for p in projects], ['COM name', 'COM name'])
        self.assertEqual({p['path']: p['id'] for p in projects}, {p['path']: p['id'] for p in reordered})
        self.assertEqual(len({p['id'] for p in projects}), 2)
        self.assertTrue(all(p['ready'] for p in projects))
        for project in projects:
            self.assertNotIn('asset_uuid', project)
            self.assertEqual(project['metadata']['identity_scope'], 'PROJECT_ONLY')
            self.assertEqual(project['metadata']['classic_route'], 'LEGACY_ORIGINAL')
            self.assertEqual(project['metadata']['com_log_path'], project['path'])
            uuid.UUID(project['project_uuid'])

    def test_duplicate_exact_com_path_is_visible_and_blocks_both_entries(self):
        rows = self.build([{'Index': 1, 'Name': 'A', 'LogPath': str(self.first)},
                           {'Index': 2, 'Name': 'B', 'LogPath': str(self.first)}])['projects']
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(not row['ready'] for row in rows))
        self.assertTrue(all('Неоднозначный' in row['issues'] for row in rows))

    def test_missing_com_target_stays_visible_with_reason(self):
        missing = self.root / 'gone.s7p'
        row = self.build([{'Index': 9, 'Name': 'Gone', 'LogPath': str(missing)}])['projects'][0]
        self.assertEqual(row['path'], str(missing))
        self.assertFalse(row['ready'])
        self.assertIn('Не найден', row['issues'])

    def test_reviewed_project_identity_is_preserved(self):
        asset = '1605a869-f576-548b-8899-d3fb46396af3'
        folder = self.workspace / 'config/classic'
        folder.mkdir(parents=True)
        refs = {}
        for name, row in [('registry', {'AssetUuid': asset, 'Status': 'ACTIVE', 'DisplayName': 'Known machine'}),
                          ('bindings', {'AssetUuid': asset, 'ProjectKey': 'reviewed_project',
                                        'ProjectPath': str(self.first), 'BindingStatus': 'REVIEWED'})]:
            path = folder / (name + '.csv')
            with path.open('w', newline='', encoding='utf-8') as stream:
                writer = csv.DictWriter(stream, fieldnames=list(row))
                writer.writeheader()
                writer.writerow(row)
            refs[name] = {'path': path.relative_to(self.workspace).as_posix(), 'sha256': digest(path)}
        atomic_json(folder / 'identity.json', refs)
        project = self.build([{'Index': 1, 'Name': 'Original name', 'LogPath': str(self.first)}])['projects'][0]
        self.assertEqual(project['id'], 'reviewed_project')
        self.assertEqual(project['asset_uuid'], asset)
        self.assertEqual(project['machine'], 'Known machine')

    def test_destination_cannot_be_inside_original_container(self):
        target = self.first.parent / 'exports'
        project = self.build([{'Index': 1, 'Name': 'P', 'LogPath': str(self.first)}], target)['projects'][0]
        self.assertFalse(project['ready'])
        self.assertFalse(target.exists())

    def test_extended_path_alias_is_one_identity_and_ambiguous_com_target(self):
        plain = str(self.first).removeprefix('\\\\?\\')
        extended = '\\\\?\\' + plain
        first = self.build([{'Index': 1, 'Name': 'P', 'LogPath': plain}])['projects'][0]
        second = self.build([{'Index': 1, 'Name': 'P', 'LogPath': extended}])['projects'][0]
        self.assertEqual(first['id'], second['id'])
        duplicates = self.build([{'Index': 1, 'Name': 'P', 'LogPath': plain},
                                 {'Index': 2, 'Name': 'P', 'LogPath': extended}])['projects']
        self.assertTrue(all(not row['ready'] for row in duplicates))

    def test_directory_logpath_resolves_only_its_unique_immediate_s7p(self):
        row = self.build([{'Index': 1, 'Name': 'COM directory', 'LogPath': str(self.first.parent)}])['projects'][0]
        self.assertTrue(row['ready'], row['issues'])
        self.assertEqual(row['path'], str(self.first))
        self.assertEqual(row['metadata']['com_log_path'], str(self.first.parent))
        from factory_desktop.services.coordinator_jobs import bound_project_request
        request = bound_project_request(row, self.workspace, destination=self.destination)
        self.assertEqual(request['source']['com_log_path'], str(self.first.parent))
        self.assertEqual(request['source']['path'], str(self.first))

    def test_directory_logpath_with_two_projects_is_visible_and_ambiguous(self):
        (self.first.parent / 'other.s7p').write_bytes(b'SYNTHETIC_OTHER')
        row = self.build([{'Index': 1, 'Name': 'COM directory', 'LogPath': str(self.first.parent)}])['projects'][0]
        self.assertFalse(row['ready'])
        self.assertIn('Неоднозначный', row['issues'])

    def test_directory_resolution_never_recurses_or_selects_by_com_name(self):
        parent = self.root / 'outer'
        nested = parent / 'nested/P.s7p'
        nested.parent.mkdir(parents=True)
        nested.write_bytes(b'SYNTHETIC_NESTED')
        row = self.build([{'Index': 1, 'Name': 'P', 'LogPath': str(parent)}])['projects'][0]
        self.assertFalse(row['ready'])
        self.assertEqual(row['path'], str(parent))

    def test_directory_and_file_com_aliases_cannot_queue_same_original_twice(self):
        rows = self.build([{'Index': 1, 'Name': 'File', 'LogPath': str(self.first)},
                           {'Index': 2, 'Name': 'Directory', 'LogPath': str(self.first.parent)}])['projects']
        self.assertTrue(all(not row['ready'] for row in rows))
        self.assertTrue(all('Неоднозначный' in row['issues'] for row in rows))

    def test_project_only_identity_is_the_same_in_catalog_and_queued_request(self):
        from factory_desktop.services.coordinator_jobs import bound_project_request
        project = self.build([{'Index': 1, 'Name': 'P', 'LogPath': str(self.first)}])['projects'][0]
        request = bound_project_request(project, self.workspace, destination=self.destination)
        self.assertEqual(request['source']['descriptor_id'], project['id'])
        self.assertEqual(request['identity']['project_uuid'], project['project_uuid'])

    def test_failed_legacy_request_can_retry_after_proven_cleanup(self):
        from factory_desktop.services.coordinator_jobs import bound_project_request, retry_job
        from coordinator.store import JobStore
        from coordinator.batches import batch_status
        project = self.build([{'Index': 1, 'Name': 'P', 'LogPath': str(self.first)}])['projects'][0]
        request = bound_project_request(project, self.workspace, destination=self.destination)
        with JobStore(self.workspace) as store:
            store.accept(request)
            store.transition(request['request_id'], 'PREPARING')
            store.transition(request['request_id'], 'RUNNING')
            store.transition(request['request_id'], 'FAILED', cleanup_proven=True, native_launch_attempted=True)
        retry_job(request['request_id'], self.workspace)
        rows = batch_status(self.workspace)['jobs']
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(rows[0]['job_id'], request['request_id'])

    def test_legacy_export_modes_are_explicit_in_queue_requests(self):
        from factory_desktop.services.coordinator_jobs import bound_project_request
        project = self.build([{'Index': 1, 'Name': 'P', 'LogPath': str(self.first)}])['projects'][0]
        for mode in ('full', 'incremental'):
            request = bound_project_request(project, self.workspace, destination=self.destination, classic_mode=mode)
            self.assertEqual(request['source']['classic_mode'], mode)
            self.assertIsNone(request['checkpoint'])
        with self.assertRaisesRegex(ValueError, 'CLASSIC_EXPORT_MODE'):
            bound_project_request(project, self.workspace, destination=self.destination, classic_mode='invalid')

    def test_missing_preview_reads_the_step7_utf16_status_inventory(self):
        from coordinator.classic_legacy import preview_legacy_missing
        self.destination.mkdir(exist_ok=True)
        with (self.destination/'state.csv').open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['ProjectKey','ProjectType','ProjectPath'])
            writer.writerow(['test','STEP7_CLASSIC',str(self.first)])
        output = self.destination/'export'
        output.mkdir()
        (output/'BLOCK_EXPORT_STATUS.csv').write_text(
            'Program,ProgramInstanceId,Block,Status\nPLC,p1,DB1,OK_BULK\nPLC,p1,FB80,PROTECTED\n',
            encoding='utf-16')
        with patch('coordinator.classic_legacy._owned_output', return_value=output):
            report = preview_legacy_missing(self.workspace, {'path':str(self.first),'name':'P'}, self.destination)
        self.assertEqual([(row['Block'],row['Status']) for row in report['blocks']], [('FB80','PROTECTED')])

    def test_partial_legacy_retry_pins_previous_receipt_and_does_not_repeat_create(self):
        from factory_desktop.services.coordinator_jobs import bound_project_request, retry_job
        from coordinator.store import JobStore
        from coordinator.files import read_json
        project = self.build([{'Index': 1, 'Name': 'P', 'LogPath': str(self.first)}])['projects'][0]
        request = bound_project_request(project, self.workspace, destination=self.destination)
        with JobStore(self.workspace) as store:
            store.accept(request)
            for state in ('PREPARING', 'RUNNING', 'VERIFYING'):
                store.transition(request['request_id'], state)
            store.transition(request['request_id'], 'PARTIAL', cleanup_proven=True,
                             receipt={'path': 'state/jobs/receipts/prior.json', 'sha256': 'c' * 64})
        retry_job(request['request_id'], self.workspace)
        retried = read_json(next((self.workspace / 'state/jobs/batch_inbox').glob('*.json')))['requests'][0]
        self.assertEqual(retried['operation'], 'continue')
        self.assertEqual(retried['checkpoint'], {'job_id': request['request_id'], 'receipt_sha256': 'c' * 64})

    def test_legacy_progress_uses_coordinator_observation_without_reading_copy_route_progress(self):
        from factory_desktop.services.coordinator_jobs import bound_project_request
        from factory_desktop.services.export_progress import observe
        from coordinator.batches import make_batch, submit_batch
        from coordinator.intake import ingest
        from coordinator.store import JobStore
        project = self.build([{'Index': 1, 'Name': 'P', 'LogPath': str(self.first)}])['projects'][0]
        request = bound_project_request(project, self.workspace, destination=self.destination)
        submit_batch(make_batch([request]), self.workspace)
        with JobStore(self.workspace) as store:
            ingest(store)
            store.transition(request['request_id'], 'PREPARING')
            store.transition(request['request_id'], 'RUNNING', classic_legacy_job_path='work/classic/legacy_r000000000001',
                             classic_job_path='work/classic/rold', worker_run_id='current',
                             processed=5, total=None, phase='CLASSIC_PHASE2')
        atomic_json(self.workspace / 'work/classic/rold/export/DESKTOP_PROGRESS.json',
                    {'RunId': 'old', 'ProgramsDone': 99, 'ProgramsTotal': 100})
        job = self.workspace / 'work/classic/legacy_r000000000001'
        atomic_json(job / 'REQUEST.json', request)
        output = self.destination / 'owned-export'
        atomic_json(job / 'progress.json', {'requested_path': str(self.first), 'phase': 'PHASE2', 'output': str(output)})
        run_id = 'a' * 32
        source_run = 'b' * 32
        marker = output / 'STEP7_EXPORT_COMPLETE.json'
        atomic_json(marker, {'RunId': source_run, 'ProjectPath': str(self.first), 'ExpectedUserBlocks': 180,
                            'BlocksOk': 36, 'BlocksProtected': 140, 'RecoveryQueueCount': 4,
                            'CompletedAt': '2026-11-11T09:00:00+00:00'})
        attempt = output / 'recovery_phase2' / run_id / '0001_batch_n2'
        atomic_json(attempt / 'INPUT.json', {'RunId': run_id, 'SourceRunId': source_run,
                    'ProjectPath': str(self.first), 'ProgramName': 'PLC 1', 'ControllerId': 'cpu',
                    'ProgramInstanceId': 'plc', 'Entries': [{'Block': 'FB42'}, {'Block': 'DB17'}]})
        atomic_json(attempt / 'WORKER_STAGE.json', {'Stage': 'PROJECT_DIRECT_BEGIN'})
        progress = observe(self.workspace)
        self.assertEqual((progress['current']['processed'], progress['current']['total']), (0, 4))
        self.assertEqual(progress['current']['phase'], 'CLASSIC_PHASE2')
        self.assertNotIn('observation_error', progress['rows'][0])
        self.assertIn('ожидание Siemens COM', progress['current']['worker_status'])
        self.assertEqual(progress['current']['worker_block_summary'],
                         dict(total=180, protected=140, exported=36, remaining=4, unavailable=0, eta_seconds=None))
        atomic_json(attempt / 'WORKER_STAGE.json', {'Stage': 'BLOCK_GENERATE'})
        atomic_json(attempt / 'CURRENT_BLOCK.json', {'Block': 'FB42', 'Ordinal': 1})
        self.assertIn('FB42 · блок 1 / 2', observe(self.workspace)['current']['worker_status'])
        atomic_json(attempt / 'RESULTS.json', {'Block': 'FB42', 'Status': 'OK'})
        current = observe(self.workspace)['current']
        self.assertIn('AWL сохранён', current['worker_status'])
        self.assertEqual((current['processed'], current['total'], current['percent']), (1, 4, 25))
        self.assertEqual(current['worker_block_summary']['exported'], 37)
        self.assertEqual(current['worker_block_summary']['remaining'], 3)
        atomic_json(attempt.parent / 'TARGETED_CHECKPOINT.json', {
            'RunId': run_id, 'SourceRunId': source_run,
            'SelectedTargets': ['FB42', 'DB17', 'FB90', 'FB91'],
            'Succeeded': ['ID:3:cpu|plc|FB42', 'ID:3:cpu|plc|FB91'],
            'ClassifiedFailures': ['ID:3:cpu|plc|FB90'], 'UpdatedAt': '2026-11-11T09:01:30+00:00'})
        current = observe(self.workspace)['current']
        self.assertEqual((current['processed'], current['total'], current['success'], current['protected']),
                         (3, 4, 38, 140))
        self.assertEqual(current['worker_block_summary'],
                         dict(total=180, protected=140, exported=38, remaining=1, unavailable=1, eta_seconds=30))

        atomic_json(job / 'progress.json', {'requested_path': str(self.first), 'phase': 'COMPLETE',
                    'completed': True, 'output': str(output)})
        self.assertIsNone(observe(self.workspace)['current']['worker_block_summary']['eta_seconds'])

        atomic_json(marker, {'RunId': run_id, 'SourceRunId': source_run, 'ProjectPath': str(self.first),
                    'ExpectedUserBlocks': 180, 'BlocksOk': 38, 'BlocksProtected': 140,
                    'BlocksUnresolved': 1, 'BlocksManualRequired': 1})
        atomic_json(job / 'progress.json', {'requested_path': str(self.first), 'phase': 'PHASE2',
                    'completed': True, 'marker_validated': True, 'run_id': run_id, 'output': str(output)})
        self.assertEqual(observe(self.workspace)['current']['worker_block_summary'],
                         dict(total=180, protected=140, exported=38, remaining=1, unavailable=1, eta_seconds=None))

        atomic_json(job / 'progress.json', {'requested_path': str(self.first), 'phase': 'PHASE1', 'output': str(output)})
        (output / 'EXPORT_LOG.txt').write_text(
            f'STEP7 PHASE 1 BULK/CACHE\nProjectPath: {self.first}\n'
            '[1/7] Connecting\n[3/7] Enumerating\n  PLC 1: BULK UPDATED (230 bytes)\n', encoding='utf-16')
        current = observe(self.workspace)['current']
        self.assertIn('Шаг 3/7', current['worker_status'])
        self.assertIn('последняя: PLC 1', current['worker_status'])
        self.assertIsNone(current['percent'])
        self.assertNotIn('worker_block_summary', current)
        atomic_json(output / 'STEP7_CLASSIFICATION_SUMMARY.json', {
            'Phase': 'PHASE1', 'Expected': 180, 'Protected': 140, 'AutomaticSource': 36, 'Unresolved': 4})
        with (output / 'EXPORT_LOG.txt').open('a', encoding='utf-16') as log:
            log.write('[5/7] Writing summary\n')
        self.assertEqual(observe(self.workspace)['current']['worker_block_summary'],
                         dict(total=180, protected=140, exported=36, remaining=4, unavailable=0, eta_seconds=None))

    def test_demo_cannot_hide_running_classic_and_previous_job_can_be_viewed(self):
        from coordinator.batches import batch_status, make_batch, submit_batch
        from coordinator.cli import demo_request
        from coordinator.intake import ingest
        from coordinator.store import JobStore
        from factory_desktop.services.coordinator_jobs import bound_project_request, submit_demo_batch
        from factory_desktop.services.export_progress import observe
        project = self.build([{'Index': 1, 'Name': 'KM16', 'LogPath': str(self.first)}])['projects'][0]
        request = bound_project_request(project, self.workspace, destination=self.destination)
        native = make_batch([request])
        submit_batch(native, self.workspace)
        with JobStore(self.workspace) as store:
            ingest(store)
            store.transition(request['request_id'], 'PREPARING')
            store.transition(request['request_id'], 'RUNNING')
        with self.assertRaisesRegex(ValueError, 'BATCH_ALREADY_ACTIVE'):
            submit_demo_batch(self.workspace)
        self.assertEqual(batch_status(self.workspace)['batch_id'], native['batch_id'])

        demo = make_batch([demo_request()])
        submit_batch(demo, self.workspace)  # Legacy GUI could replace the pointer during a run.
        self.assertEqual(observe(self.workspace)['batch_id'], native['batch_id'])
        with self.assertRaisesRegex(ValueError, 'BATCH_ALREADY_ACTIVE'):
            submit_demo_batch(self.workspace)
        with JobStore(self.workspace) as store:
            store.transition(request['request_id'], 'FAILED', error='TIMEOUT_STEP7_RECOVERY')
        self.assertEqual(observe(self.workspace)['batch_id'], demo['batch_id'])
        historical = observe(self.workspace, history_job_id=request['request_id'])
        self.assertEqual(historical['batch_id'], native['batch_id'])
        self.assertEqual(historical['current']['job_id'], request['request_id'])
        self.assertTrue(historical['viewing_history'])
        self.assertEqual(batch_status(self.workspace)['batch_id'], demo['batch_id'])

    def test_waiting_demo_does_not_block_classic_submission(self):
        from coordinator.batches import batch_status
        from coordinator.intake import ingest
        from coordinator.store import JobStore
        from factory_desktop.services.coordinator_jobs import submit_demo_batch, submit_projects
        demo = submit_demo_batch(self.workspace)
        with JobStore(self.workspace) as store:
            ingest(store)
        project = self.build([{'Index': 1, 'Name': 'KM16', 'LogPath': str(self.first)}])['projects'][0]
        new = submit_projects([project], self.workspace, destination=self.destination, classic_mode='incremental')
        self.assertEqual(batch_status(self.workspace)['batch_id'], new['batch_id'])
        self.assertEqual([row['state'] for row in batch_status(self.workspace, demo['batch_id'])['jobs']],
                         ['QUEUED'] * 3)
        with self.assertRaisesRegex(ValueError, 'BATCH_ALREADY_ACTIVE'):
            submit_projects([project], self.workspace, destination=self.destination, classic_mode='incremental')


if __name__ == '__main__':
    unittest.main()
