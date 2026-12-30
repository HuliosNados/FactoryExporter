import tempfile
import unittest
from pathlib import Path
from coordinator.cli import demo_request, adapter_for
from coordinator.store import JobStore
from coordinator import managed_queue as q


class ManagedQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ws = Path(self.temp.name)

    def add(self, name='машина α', objects=3):
        doc = demo_request(objects)
        doc['source']['path'] = 'C:/Исходники/' + name
        q.append_requests(self.ws, [doc], ['C:/Исходники'])
        return doc['request_id']

    def step(self, adapter=None):
        return q.run_step(self.ws, adapter or (lambda r: adapter_for(self.ws, r)))

    def test_native_reader_starts_with_an_unresolved_com_cleanup(self):
        from unittest.mock import Mock
        from coordinator.classic_legacy import legacy_request
        from coordinator.classic_native_reader import native_reader_request
        from coordinator.runner import run_next

        source = self.ws / 'input' / 'project.s7p'
        source.parent.mkdir()
        (source.parent / 'ombstx').mkdir()
        source.write_bytes(b'synthetic')
        destination = self.ws / 'raw'
        legacy = legacy_request({'path': source, 'metadata': {
            'classic_route': 'LEGACY_ORIGINAL', 'com_log_path': str(source)
        }}, destination=destination)
        offline = native_reader_request({'path': source}, destination=destination)
        with JobStore(self.ws) as store:
            store.accept(legacy)
            store.transition(legacy['request_id'], 'PREPARING')
            store.transition(legacy['request_id'], 'INTERRUPTED', cleanup_proven=False)
            store.accept(offline)
            adapter = Mock(kind='NATIVE')
            adapter.preflight.return_value = {'eligible': False}
            run_next(store, adapter, ingest_inbox=False)
            adapter.preflight.assert_called_once_with(offline)
            self.assertEqual(store.status(offline['request_id'])['details']['error'], 'PREFLIGHT_BLOCKED')
            self.assertTrue(store.native_recovery_required())

    def test_manual_start_and_repeat_keeps_receipt(self):
        first = self.add()
        self.step()
        self.assertEqual(q.snapshot(self.ws)['rows'][0]['state'], 'QUEUED')
        q.start(self.ws)
        self.step()
        with JobStore(self.ws) as store:
            old = store.status(first)
            self.assertTrue(old['sealed'])
        q.repeat(self.ws, first)
        snap = q.snapshot(self.ws)
        self.assertEqual(len(snap['rows']), 2)
        self.assertNotEqual(snap['rows'][1]['job_id'], first)
        with JobStore(self.ws) as store:
            self.assertEqual(store.status(first)['details']['receipt'], old['details']['receipt'])

    def test_deduplicate_only_pending_same_source(self):
        self.add()
        other = demo_request()
        other['source']['path'] = 'c:\\исходники\\МАШИНА α'
        self.assertEqual(q.append_requests(self.ws, [other], ['c:/исходники']), [])
        self.assertEqual(len(q.snapshot(self.ws)['rows']), 1)

    def test_append_during_run_then_complete_to_idle(self):
        first = self.add()
        q.start(self.ws)
        def adapter(request):
            self.add('другая машина')
            return adapter_for(self.ws, request)
        self.step(adapter)
        self.step()
        self.step()
        snap = q.snapshot(self.ws)
        self.assertEqual(snap['control']['mode'], 'idle')
        self.assertEqual([r['state'] for r in snap['rows']], ['SUCCEEDED']*2)

    def test_pause_then_resume_creates_attempt_and_really_stops(self):
        first = self.add()
        self.add('следующая')
        q.start(self.ws)
        def adapter(request):
            real = adapter_for(self.ws, request)
            original = real.execute
            def execute(req, emit, stop):
                q.pause(self.ws)
                return original(req, emit, stop)
            real.execute = execute
            return real
        self.step(adapter)
        snap = q.snapshot(self.ws)
        self.assertEqual(snap['control']['mode'], 'paused')
        self.assertTrue(snap['rows'][0]['pending_resume'])
        self.step()
        self.assertEqual(q.snapshot(self.ws)['rows'][1]['state'], 'QUEUED')
        q.start(self.ws)
        self.step()
        snap = q.snapshot(self.ws)
        self.assertEqual(snap['rows'][0]['state'], 'SUCCEEDED')
        self.assertNotEqual(snap['rows'][0]['job_id'], first)
        with JobStore(self.ws) as store:
            self.assertEqual(store.status(first)['state'], 'CANCELLED')

    def test_skip_only_current_preserves_following(self):
        first = self.add()
        second = self.add('следующая')
        with self.assertRaises(ValueError):q.skip_current(self.ws)
        q.start(self.ws)
        def adapter(req):
            q.skip_current(self.ws)
            return adapter_for(self.ws, req)
        self.step(adapter)
        self.assertEqual(q.snapshot(self.ws)['rows'][0]['queue_result'], 'skipped')
        self.step()
        with JobStore(self.ws) as store:self.assertEqual(store.status(second)['state'], 'SUCCEEDED')

    def test_remove_clear_retains_all_jobs(self):
        first = self.add()
        self.add('следующая')
        q.remove(self.ws, first)
        self.assertEqual(q.snapshot(self.ws)['rows'][0]['position'], 1)
        q.start(self.ws);self.step();self.step()
        q.clear_processed(self.ws)
        self.assertEqual(q.snapshot(self.ws)['rows'], [])
        with JobStore(self.ws) as store:self.assertEqual(len(store.list_jobs()), 2)

    def test_reorder_only_waiting_slots(self):
        ids = [self.add(str(n)) for n in range(3)]
        q.start(self.ws);self.step()
        q.reorder(self.ws, [ids[2], ids[1]])
        self.assertEqual([r['job_id'] for r in q.snapshot(self.ws)['rows']], [ids[0], ids[2], ids[1]])
        with self.assertRaises(ValueError):q.reorder(self.ws, list(reversed(ids)))

    def test_source_remove_waiting_only(self):
        self.add();q.start(self.ws);self.step()
        self.add('вторая')
        self.assertEqual(q.source_waiting_count(self.ws, 'c:/ИСХОДНИКИ'), 1)
        self.assertEqual(q.remove_source_waiting(self.ws, 'c:/исходники'), 1)
        self.assertEqual(len(q.snapshot(self.ws)['rows']), 1)

    def test_restart_does_not_auto_dispatch(self):
        first = self.add();q.start(self.ws)
        with JobStore(self.ws) as store:
            store.transition(first, 'PREPARING')
            store.transition(first, 'RUNNING')
            with store.db:store.db.execute('UPDATE operator_control SET current_job_id=?',(first,))
        q.recover(self.ws)
        snap = q.snapshot(self.ws)
        self.assertEqual(snap['control']['mode'], 'paused')
        self.assertEqual(snap['rows'][0]['state'], 'INTERRUPTED')
        self.step()
        self.assertEqual(q.snapshot(self.ws)['rows'][0]['state'], 'INTERRUPTED')

    def test_crash_does_not_resurrect_previously_skipped_entries(self):
        first=self.add();second=self.add('следующая');q.start(self.ws)
        def adapter(req):
            q.skip_current(self.ws);return adapter_for(self.ws,req)
        self.step(adapter)
        with JobStore(self.ws) as store:
            store.transition(second,'PREPARING');store.transition(second,'RUNNING')
            with store.db:store.db.execute('UPDATE operator_control SET current_job_id=?',(second,))
        q.recover(self.ws)
        rows=q.snapshot(self.ws)['rows']
        self.assertFalse(rows[0]['pending_resume']);self.assertEqual(rows[0]['queue_result'],'skipped')
        self.assertTrue(rows[1]['pending_resume'])

    def test_atomic_admission_rolls_back_entries_on_conflicting_request(self):
        doc=demo_request();doc['source']['path']='different'
        with JobStore(self.ws) as store:store.accept(doc)
        conflicting={**doc,'source':{**doc['source'],'path':'changed'}}
        with self.assertRaisesRegex(ValueError,'REQUEST_ID_CONFLICT'):
            q.append_requests(self.ws,[conflicting])
        self.assertEqual(q.snapshot(self.ws)['rows'],[])

    def test_concurrent_duplicate_add_has_one_durable_entry(self):
        from concurrent.futures import ThreadPoolExecutor
        # Initialize schema before racing admission, as the GUI does at startup.
        q.snapshot(self.ws)
        docs=[demo_request(),demo_request()]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda doc:q.append_requests(self.ws,[doc]),docs))
        self.assertEqual(sum(len(r) for r in results),1)
        self.assertEqual(len(q.snapshot(self.ws)['rows']),1)

    def test_pause_during_prelaunch_wait_settles_without_dispatch(self):
        first=self.add();q.start(self.ws)
        with JobStore(self.ws) as store:
            with store.db:store.db.execute('UPDATE operator_control SET current_job_id=?',(first,))
        q.pause(self.ws)
        def forbidden(request):raise AssertionError('Paused queue dispatched an adapter')
        self.step(forbidden)
        snap=q.snapshot(self.ws)
        self.assertEqual(snap['control']['mode'],'paused')
        self.assertTrue(snap['rows'][0]['pending_resume'])
        from coordinator.client import get_status
        self.assertEqual(get_status(first,self.ws)['state'],'CANCELLED')

    def test_managed_dispatch_does_not_rescan_unrelated_legacy_inbox(self):
        from unittest.mock import patch
        self.add();q.start(self.ws)
        with patch('coordinator.runner.ingest',side_effect=AssertionError('legacy inbox scanned')):
            self.step()
        self.assertEqual(q.snapshot(self.ws)['rows'][0]['state'],'SUCCEEDED')

    def test_per_project_overrides_deferred_sha_and_adaptive_timeout_retry(self):
        from coordinator.client import get_status
        from coordinator.delivery import verify_job_delivery
        from coordinator.settings import (
            DEFAULT_TIMEOUT_LIMITS,
            effective_settings_for_source,
            set_verification_policy,
        )

        delivery_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(delivery_tmp.cleanup)
        delivery_root = Path(delivery_tmp.name)
        doc = demo_request()
        doc['schema'] = 'factory-job-request-v3'
        doc['delivery'] = {'destination': str(delivery_root)}
        doc['source']['path'] = 'C:/Synthetic/LineA.s7p'
        set_verification_policy(self.ws, {
            'completeness_check': 'deferred',
            'delivery_sha_recheck': 'deferred',
            'source_freshness_check': 'skip',
        })
        q.append_requests(self.ws, [doc], ['C:/Synthetic'])
        q.start(self.ws)
        self.step()

        status = get_status(doc['request_id'], self.ws)
        self.assertEqual(status['state'], 'SUCCEEDED')
        self.assertEqual(status['details']['delivery_status'], 'SAVED_SHA_DEFERRED')
        summary = status['details']['verification_summary']
        self.assertEqual(summary['source_protection'], 'ENFORCED')
        self.assertEqual(summary['sha_recheck_status'], 'DEFERRED')
        self.assertEqual(summary['completeness_check'], 'deferred')
        self.assertFalse(summary['source_freshness_checked'])

        verified = verify_job_delivery(self.ws, doc['request_id'])
        self.assertEqual(verified['status'], 'VERIFIED')
        status_after = get_status(doc['request_id'], self.ws)
        self.assertEqual(status_after['details']['delivery_status'], 'VERIFIED')
        self.assertEqual(status_after['details']['verification_summary']['sha_recheck_status'], 'VERIFIED')

        retried = q.repeat(self.ws, doc['request_id'], overrides={'timeout_multiplier': 2.0, 'save_for_project': True})
        self.assertEqual(len(retried), 1)
        eff = effective_settings_for_source(self.ws, 'C:/Synthetic/LineA.s7p')
        self.assertEqual(eff.resource_limits['classic_timeout_seconds'],
                         DEFAULT_TIMEOUT_LIMITS['classic_timeout_seconds'] * 2)
