"""Crash recovery and native admission tests using synthetic workspaces."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from coordinator.adapters.base import NativeQueuePause
from coordinator.adapters.classic_legacy import LegacyClassicAdapter
from coordinator.batches import batch_status, make_batch, stop_batch, submit_batch
from coordinator.classic_legacy import legacy_request
from coordinator.cli import demo_request
from coordinator.files import atomic_json, read_json
from coordinator.recovery import reconcile, review_classic_cleanup
from coordinator.runner import run_next
from coordinator.store import JobStore


def classic_batch(workspace, count=2):
    source = workspace / 'fixture' / 'project.s7p'
    source.parent.mkdir()
    source.write_bytes(b'synthetic')
    project = {'id': 'fixture', 'path': str(source), 'name': 'Fixture',
               'metadata': {'classic_route': 'LEGACY_ORIGINAL', 'com_log_path': str(source)}}
    requests = [legacy_request(project, destination=workspace / 'out') for _ in range(count)]
    batch = make_batch(requests)
    submit_batch(batch, workspace)
    return batch, requests


class ClassicQueueRecoveryTests(unittest.TestCase):
    def test_stale_readiness_pauses_entire_batch_and_survives_worker_restart(self):
        with tempfile.TemporaryDirectory() as scratch:
            workspace = Path(scratch)
            batch, requests = classic_batch(workspace)
            adapter = LegacyClassicAdapter(workspace)
            with patch('coordinator.classic_legacy._legacy_environment_readiness',
                       side_effect=ValueError('CLASSIC_LEGACY_FRESH_READINESS_REQUIRED')), \
                    patch.object(adapter, 'execute', side_effect=AssertionError('native launch')):
                for _ in range(2):
                    with JobStore(workspace, batch_id=batch['batch_id']) as store:
                        run_next(store, adapter)
                        self.assertEqual([store.status(r['request_id'])['state'] for r in requests],
                                         ['QUEUED', 'QUEUED'])
            pause = batch_status(workspace, batch['batch_id'])['pause']
            self.assertEqual(pause['reason'], 'CLASSIC_LEGACY_FRESH_READINESS_REQUIRED')
            self.assertEqual(pause['attempts'], 1)
            self.assertEqual(pause['job_id'], requests[0]['request_id'])

    def test_prelaunch_inspection_retries_without_marking_jobs_failed(self):
        with tempfile.TemporaryDirectory() as scratch:
            workspace = Path(scratch)
            batch, requests = classic_batch(workspace)
            identifier = requests[0]['request_id']
            adapter = LegacyClassicAdapter(workspace)
            blocked = NativeQueuePause('CLASSIC_PROCESS_INSPECTION_UNAVAILABLE', 'inspection timed out')
            with JobStore(workspace, batch_id=batch['batch_id']) as store, \
                    patch('coordinator.classic_legacy.load_legacy_readiness'), \
                    patch('coordinator.classic_legacy.execute_legacy', side_effect=blocked):
                run_next(store, adapter)
                first_retry = datetime.fromisoformat(store.queue_pause()['retry_utc'])
                run_next(store, adapter, retry_paused=True)
                pause = store.queue_pause()
                self.assertEqual(pause['attempts'], 2)
                self.assertGreater(datetime.fromisoformat(pause['retry_utc']), first_retry)
                self.assertEqual(store.status(identifier)['state'], 'QUEUED')
                self.assertIs(store.status(identifier)['details']['native_launch_attempted'], False)
                stop_batch(workspace, batch['batch_id'])
                run_next(store, adapter)
                run_next(store, adapter)
                self.assertIsNone(store.queue_pause())
                self.assertEqual([store.status(r['request_id'])['state'] for r in requests],
                                 ['CANCELLED', 'CANCELLED'])

    def test_global_ownership_prevents_running_a_new_job(self):
        with tempfile.TemporaryDirectory() as scratch:
            workspace = Path(scratch)
            batch, requests = classic_batch(workspace)
            blocked, pending = (r['request_id'] for r in requests)
            with JobStore(workspace, batch_id=batch['batch_id']) as store:
                store.accept_batch(batch)
                store.transition(blocked, 'PREPARING')
                store.transition(blocked, 'RUNNING', native_launch_attempted=True)
                store.transition(blocked, 'FAILED', cleanup_proven=False)
                with patch.object(LegacyClassicAdapter, 'preflight', side_effect=AssertionError('preflight called')):
                    run_next(store, LegacyClassicAdapter(workspace))
                self.assertEqual(store.status(pending)['state'], 'QUEUED')
                self.assertEqual(store.queue_pause()['blocker_job_ids'], [blocked])

    def test_source_change_blocks_only_the_affected_job(self):
        with tempfile.TemporaryDirectory() as scratch:
            workspace = Path(scratch)
            batch, requests = classic_batch(workspace)
            Path(requests[0]['source']['path']).write_bytes(b'changed after the batch was submitted')
            with JobStore(workspace, batch_id=batch['batch_id']) as store, \
                    patch('coordinator.classic_legacy._legacy_environment_readiness', return_value=({}, True)):
                run_next(store, LegacyClassicAdapter(workspace))
                blocked, queued = (store.status(r['request_id']) for r in requests)
                self.assertEqual(blocked['state'], 'BLOCKED')
                self.assertEqual(blocked['details']['admission']['reasons'], ['CLASSIC_SOURCE_CHANGED'])
                self.assertEqual(queued['state'], 'QUEUED')
                self.assertIsNone(store.queue_pause())

    def test_timeout_circuit_keeps_remaining_jobs_queued_until_explicit_retry(self):
        with tempfile.TemporaryDirectory() as scratch:
            workspace = Path(scratch)
            batch, requests = classic_batch(workspace, 5)
            ids = [request['request_id'] for request in requests]
            with JobStore(workspace, batch_id=batch['batch_id']) as store, \
                    patch('coordinator.classic_legacy.load_legacy_readiness'), \
                    patch('coordinator.classic_legacy.execute_legacy', side_effect=RuntimeError('fixture failure')):
                store.accept_batch(batch)
                for identifier in ids[:2]:
                    store.transition(identifier, 'PREPARING')
                    store.transition(identifier, 'RUNNING')
                    store.transition(identifier, 'FAILED', legacy_timeout=True, cleanup_proven=True)
                run_next(store, LegacyClassicAdapter(workspace))
                self.assertEqual(store.status(ids[2])['state'], 'QUEUED')
                self.assertEqual(store.queue_pause()['reason'], 'CLASSIC_BATCH_TIMEOUT_LIMIT_REACHED')
                self.assertIsNone(store.queue_pause()['retry_utc'])
                run_next(store, LegacyClassicAdapter(workspace), retry_paused=True)
                self.assertEqual(store.status(ids[2])['state'], 'FAILED')
                self.assertIsNone(store.queue_pause())
                run_next(store, LegacyClassicAdapter(workspace))
                self.assertEqual(store.status(ids[3])['state'], 'FAILED')
                self.assertEqual(store.status(ids[4])['state'], 'QUEUED')

    def test_cleanup_review_can_recover_after_inspection_output_was_unavailable(self):
        with tempfile.TemporaryDirectory() as scratch:
            workspace = Path(scratch)
            batch, requests = classic_batch(workspace)
            request = requests[0]
            identifier = request['request_id']
            relative = 'work/classic/legacy_r1234567890ab'
            attempt = workspace / relative
            atomic_json(attempt / 'REQUEST.json', request)
            atomic_json(attempt / 'OWNED_PROCESS_CLEANUP.json',
                        {'basis': 'OWN_JOB_HANDLE_ONLY_NO_IMAGE_NAME_KILL',
                         'assigned_processes_terminated': True, 'job_process_ids_after': []})
            atomic_json(attempt / 'OS_BEFORE.json', {'processes': []})
            atomic_json(attempt / 'NATIVE_CLEANUP.json', {'cleanup_proven': False,
                        'inspection_error': 'CLASSIC_PROCESS_INSPECTION_UNAVAILABLE'})
            with JobStore(workspace) as store:
                store.accept_batch(batch)
                store.transition(identifier, 'PREPARING')
                store.transition(identifier, 'RUNNING', native_launch_attempted=True, classic_legacy_job_path=relative)
                store.transition(identifier, 'FAILED', cleanup_proven=False,
                                 error='RuntimeError:CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN')
            inspector = SimpleNamespace(processes=lambda: {'processes': []})
            proof = review_classic_cleanup(workspace, identifier, inspector=inspector)
            self.assertEqual(proof['status'], 'CLASSIC_CLEANUP_REVIEWED')
            with JobStore(workspace) as store:
                self.assertEqual(store.status(identifier)['state'], 'FAILED')
                self.assertTrue(store.status(identifier)['cleanup_proven'])

    def test_committed_batch_is_republished_after_crash(self):
        with tempfile.TemporaryDirectory() as scratch:
            workspace = Path(scratch)
            batch = make_batch([demo_request(), demo_request()])
            submit_batch(batch, workspace)
            with JobStore(workspace) as store, patch('coordinator.store.atomic_json', side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    store.accept_batch(batch)
            with JobStore(workspace) as store:
                store.accept_batch(batch)
            self.assertTrue((workspace / 'state/jobs/batches' / (batch['batch_id'] + '.json')).is_file())
            self.assertEqual([row['state'] for row in batch_status(workspace)['jobs']], ['QUEUED', 'QUEUED'])

    def test_batch_status_can_find_committed_metadata_when_inbox_is_gone(self):
        with tempfile.TemporaryDirectory() as scratch:
            workspace = Path(scratch)
            batch = make_batch([demo_request(), demo_request()])
            submit_batch(batch, workspace)
            with JobStore(workspace) as store, patch('coordinator.store.atomic_json', side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    store.accept_batch(batch)
            (workspace / 'state/jobs/batch_inbox' / (batch['batch_id'] + '.json')).unlink()
            self.assertEqual(batch_status(workspace)['total'], 2)
            with JobStore(workspace) as store:
                reconcile(store)
            self.assertEqual([row['state'] for row in batch_status(workspace)['jobs']], ['QUEUED', 'QUEUED'])

    def test_desktop_surfaces_paused_batch_and_retries_same_scope(self):
        from factory_desktop.services.coordinator_jobs import retry_job, start_coordinator
        from factory_desktop.services.export_progress import observe
        with tempfile.TemporaryDirectory() as scratch:
            workspace = Path(scratch)
            batch, requests = classic_batch(workspace)
            identifier = requests[0]['request_id']
            with JobStore(workspace, batch_id=batch['batch_id']) as store:
                store.accept_batch(batch)
                store.pause_queue(identifier, 'CLASSIC_PROCESS_INSPECTION_UNAVAILABLE')
                observation = observe(workspace, coordinator_rows=store.list_jobs())
            self.assertIn('Проверка процессов Siemens временно недоступна', observation['queue_pause_message'])
            self.assertIn('В очереди: 2', observation['queue_pause_message'])
            self.assertIn('Следующая проверка в', observation['queue_pause_message'])
            retry = retry_job(identifier, workspace)
            self.assertEqual(retry['batch_id'], batch['batch_id'])
            with patch('factory_desktop.services.coordinator_jobs.subprocess.Popen',
                       return_value=SimpleNamespace(pid=123)) as launch:
                start_coordinator(workspace, batch_id=retry['batch_id'], retry_paused=retry['retry_paused'])
            command = launch.call_args.args[0]
            self.assertEqual(command[command.index('--batch-id') + 1], batch['batch_id'])
            self.assertIn('--retry-paused', command)
            self.assertEqual(len(list((workspace / 'state/jobs/batch_inbox').glob('*.json'))), 1)

    def test_reconcile_replays_stale_json_after_terminal_commit(self):
        with tempfile.TemporaryDirectory() as scratch:
            workspace = Path(scratch)
            request = demo_request()
            job_id = request['request_id']
            status = workspace / 'state/jobs/status' / (job_id + '.json')
            with JobStore(workspace) as store:
                store.accept(request)
                store.transition(job_id, 'PREPARING')
                store.transition(job_id, 'RUNNING')
                store.transition(job_id, 'VERIFYING')
                with patch('coordinator.store.atomic_json', side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        store.transition(job_id, 'SUCCEEDED', sealed=True, cleanup_proven=True)
            self.assertEqual(read_json(status)['state'], 'VERIFYING')
            with JobStore(workspace) as store:
                reconcile(store)
            self.assertEqual(read_json(status)['state'], 'SUCCEEDED')
            self.assertTrue(read_json(status)['sealed'])
