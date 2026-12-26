"""Read-only service integration: native receipt counts reach queue and history."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
from coordinator.files import atomic_json, digest
from factory_desktop.services import operator_jobs


class OperatorTiaMetricsTests(unittest.TestCase):
    def test_receipt_counts_reach_queue_history_and_invalidate_cached_history(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); job='test-native'
            objects=root/'objects.jsonl'
            objects.write_text(json.dumps(dict(object_id='ok',status='EXPORTED'))+'\n'+
                json.dumps(dict(object_id='p',status='EXPORTED',know_how_protected=True))+'\n',encoding='utf-8')
            receipt=root/'receipt.json'
            atomic_json(receipt,dict(schema='factory-job-receipt-v2',job_id=job,execution_kind='NATIVE',
                native_verified=True, audit=dict(kind='NATIVE',verified=True),
                request=dict(request_id=job,source=dict(format='TIA_PORTAL')),
                result=dict(schema='factory-tia-v17-result-v1',verified_objects=['ok','p'],files=[
                    dict(path=objects.name,sha256=digest(objects),bytes=objects.stat().st_size)])))
            row=dict(job_id=job,state='PARTIAL',execution_kind='NATIVE',sealed=True,pending_resume=False,
                     source_format='TIA_PORTAL',name='Fixture',details=dict(exported=999,
                     receipt=dict(path=receipt.name,sha256=digest(receipt))))
            snap=dict(control=dict(mode='idle'),rows=[copy.deepcopy(row)])
            scoped=MagicMock(); scoped.__enter__.return_value=scoped
            scoped.workspace=root; scoped.db.execute.return_value.fetchone.return_value=(1,'stable')
            scoped.db.execute.return_value.__iter__.return_value=iter([(job,)])
            scoped.status.return_value=copy.deepcopy(row)
            scoped.request.return_value=dict(source=dict(path='fixture.ap17',format='TIA_PORTAL',exact_version='17'))
            with patch.object(operator_jobs.queue,'import_legacy'),patch.object(operator_jobs.queue,'snapshot',return_value=snap),\
                 patch.object(operator_jobs,'_queue_names',return_value={job:'Fixture'}),\
                 patch('factory_desktop.services.export_progress.observe',return_value=dict(rows=[])),\
                 patch.object(operator_jobs,'JobStore',return_value=scoped),\
                 patch('factory_desktop.services.classic_history.add_queue_history'):
                queue,_,history=operator_jobs.read(root,include_history=True)
                self.assertEqual(queue['rows'][0]['counts']['success'],1)
                self.assertEqual(history[0]['counts']['success'],1)
                self.assertIsNone(history[0]['counts']['remaining'])
                objects.write_text('{}\n',encoding='utf-8')
                _,_,cached=operator_jobs.read(root,include_history=True)
                self.assertIsNone(cached[0]['counts']['success'])


if __name__=='__main__': unittest.main()
