"""Selected regression queue never dispatches an unrelated pending project."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from coordinator import managed_queue as queue
from coordinator.cli import demo_request,adapter_for
from coordinator.store import JobStore


class SelectedRetryScopeTests(unittest.TestCase):
    def test_selected_attempts_run_in_operator_queue_and_leave_unrelated_waiting(self):
        from tools.retry_tia_diagnostic_fixes import run_selected
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            docs=[demo_request(1) for _ in range(3)]
            for i,doc in enumerate(docs):doc['source']['path']=f'Fixture {i}'
            queue.append_requests(root,docs)
            selected=[r['request_id'] for r in docs[1:]]
            queue.reorder(root,[*selected,docs[0]['request_id']])
            result=run_selected(root,selected,lambda req:adapter_for(root,req))
            self.assertEqual([row['state'] for row in result],['SUCCEEDED','SUCCEEDED'])
            with JobStore(root) as store:self.assertEqual(store.status(docs[0]['request_id'])['state'],'QUEUED')
            self.assertEqual(queue.snapshot(root)['control']['mode'],'paused')

    def test_unexpected_next_project_stops_before_dispatch(self):
        from tools.retry_tia_diagnostic_fixes import run_selected
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); docs=[demo_request(1) for _ in range(2)]
            for i,doc in enumerate(docs):doc['source']['path']=f'Fixture {i}'
            queue.append_requests(root,docs)
            with self.assertRaisesRegex(ValueError,'SELECTED_RETRY_NEXT_PROJECT_CHANGED'):
                run_selected(root,[docs[1]['request_id']],lambda req:adapter_for(root,req))
            with JobStore(root) as store:
                self.assertTrue(all(store.status(r['request_id'])['state']=='QUEUED' for r in docs))

    def test_operator_reorder_race_is_rejected_inside_dispatch_transaction(self):
        from tools.retry_tia_diagnostic_fixes import run_selected
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); docs=[demo_request(1) for _ in range(2)]
            for i,doc in enumerate(docs):doc['source']['path']=f'Fixture {i}'
            queue.append_requests(root,docs)
            original=queue.run_step
            def reordered(workspace,factory,**kwargs):
                queue.reorder(workspace,[docs[1]['request_id'],docs[0]['request_id']])
                return original(workspace,factory,**kwargs)
            with patch.object(queue,'run_step',side_effect=reordered),self.assertRaisesRegex(ValueError,'SELECTED_RETRY_NEXT_PROJECT_CHANGED'):
                run_selected(root,[docs[0]['request_id']],lambda req:adapter_for(root,req))
            with JobStore(root) as store:
                self.assertTrue(all(store.status(r['request_id'])['state']=='QUEUED' for r in docs))
            self.assertIsNone(queue.snapshot(root)['control']['current_job_id'])


if __name__=='__main__':unittest.main()
