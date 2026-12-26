import tempfile
import unittest
from pathlib import Path

from coordinator.batches import make_batch, stop_batch
from coordinator.cli import adapter_for, demo_request
from coordinator.runner import run_next
from coordinator.store import JobStore


class BatchStopResumeTests(unittest.TestCase):
    def test_batch_stop_keeps_waiting_jobs_and_resume_continues_same_batch(self):
        from coordinator.batches import resume_stopped_batch
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            requests = [demo_request() for _ in range(3)]
            batch = make_batch(requests)
            ids = [request['request_id'] for request in requests]
            with JobStore(workspace, batch_id=batch['batch_id']) as store:
                store.accept_batch(batch)
                run = lambda: run_next(store, lambda request: adapter_for(workspace, request))
                run()
                stop_batch(workspace, batch['batch_id'])
                self.assertIsNone(run())
                self.assertEqual([store.status(i)['state'] for i in ids], ['SUCCEEDED', 'CANCELLED', 'QUEUED'])
                self.assertEqual(resume_stopped_batch(workspace, batch['batch_id'])['batch_id'], batch['batch_id'])
                run()
                self.assertEqual([store.status(i)['state'] for i in ids], ['SUCCEEDED', 'SUCCEEDED', 'QUEUED'])

    def test_resume_old_batch_stop_preserves_earlier_individual_stop(self):
        import os
        import time
        from coordinator.batches import resume_stopped_batch
        from coordinator.client import request_stop

        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            requests = [demo_request() for _ in range(4)]
            batch = make_batch(requests)
            ids = [request['request_id'] for request in requests]
            with JobStore(workspace, batch_id=batch['batch_id']) as store:
                store.accept_batch(batch)
                for identifier in ids:
                    request_stop(identifier, workspace)
                stamp = time.time() - 600
                individual = workspace/'state/jobs/stop'/f'{ids[0]}.json'
                os.utime(individual, (stamp, stamp))
                for identifier in ids[:2]:
                    store.transition(identifier, 'CANCELLED', cleanup_proven=True)
                result = resume_stopped_batch(workspace, batch['batch_id'])
                self.assertEqual(result['jobs_resumed'], 3)
                self.assertTrue(individual.exists())
                self.assertEqual([store.status(i)['state'] for i in ids],
                                 ['CANCELLED', 'QUEUED', 'QUEUED', 'QUEUED'])
