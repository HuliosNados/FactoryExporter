"""Display previously accepted Classic output while the exact project waits."""
import copy
import csv
import tempfile
import unittest
import uuid
from pathlib import Path

from coordinator.batches import make_batch, submit_batch
from coordinator.classic_legacy import legacy_request
from coordinator.files import atomic_json, digest
from coordinator.store import JobStore
from factory_desktop.services.classic_catalog import build_catalog
from factory_desktop.services.export_progress import observe
from factory_desktop.services.preview import preview_raw


class ClassicHistoryTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root=Path(temporary.name).resolve()
        self.workspace=root/'workspace'
        self.destination=root/'out'
        self.source=root/'source'/'project.s7p'
        self.source.parent.mkdir()
        self.source.write_bytes(b'synthetic')
        self.rows=[{'Index':1,'Name':'Project','LogPath':str(self.source)}]
        self.request=legacy_request({'path':str(self.source),'metadata':{
            'classic_route':'LEGACY_ORIGINAL','com_log_path':str(self.source)}},
            destination=self.destination,mode='incremental')
        self.job_id=self.request['request_id']
        output=self.destination/'export'
        self.block=output/'source/controllers/CPU/programs/Program/blocks/DB1.awl'
        self.block.parent.mkdir(parents=True)
        self.block.write_text('DATA_BLOCK DB 1\nEND_DATA_BLOCK\n',encoding='utf-8')
        scratch=output/'recovery_phase2'/'GENERATED_DB1.awl'
        scratch.parent.mkdir()
        scratch.write_bytes(self.block.read_bytes())
        marker=output/'STEP7_EXPORT_COMPLETE.json'
        atomic_json(marker,{'RunId':'run','RunStartedUtc':'2026-11-05T12:00:00+00:00','ProjectPath':str(self.source),
                            'ExpectedUserBlocks':2,'BlocksOk':1,'BlocksProtected':1,'BlocksFailed':0})
        status=output/'BLOCK_EXPORT_STATUS.csv'
        row={'ControllerId':'CPU','ProgramInstanceId':'Program','Program':'PLC Program','Block':'DB1',
             'Status':'OK_RECOVERY_INDIVIDUAL','Bytes':self.block.stat().st_size,'File':str(self.block)}
        with status.open('w',encoding='utf-16',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=row)
            writer.writeheader()
            writer.writerow(row)
        self.receipt=self.workspace/f'state/jobs/receipts/{self.job_id}/receipt.json'
        atomic_json(self.receipt,{'schema':'factory-job-receipt-v2','job_id':self.job_id,
            'execution_kind':'NATIVE','request':self.request,'audit':{'kind':'NATIVE','verified':True},
            'result':{'schema':'factory-classic-legacy-result-v1','direct_output':True,
                      'source_unchanged':True,'cleanup_proven':True,'source_mode':'ORIGINAL',
                      'source_path':str(self.source),'output_path':str(output),'run_id':'run',
                      'run_started_utc':'2026-11-05T12:00:00+00:00','exported':1,'remaining':0,'protected':1,
                      'raw_files':[{'path':str(p),'sha256':digest(p),'bytes':p.stat().st_size}
                                   for p in (self.block,scratch,marker,status)]}})
        with JobStore(self.workspace) as store:
            store.accept(self.request)
            store.transition(self.job_id,'PREPARING')
            store.transition(self.job_id,'RUNNING')
            store.transition(self.job_id,'VERIFYING')
            store.transition(self.job_id,'SUCCEEDED',sealed=True,cleanup_proven=True,
                receipt={'path':self.receipt.relative_to(self.workspace).as_posix(),'sha256':digest(self.receipt)})

    def test_catalog_shows_only_canonical_committed_awl_as_history(self):
        catalog=build_catalog(self.workspace,self.rows,self.destination,include_history=True)
        self.assertEqual(catalog['projects'][0]['raw_count'],1)
        raw,=catalog['raws']
        self.assertEqual(raw['path'],str(self.block))
        self.assertEqual(raw['name'],'DB1')
        self.assertEqual(raw['acquired'], '05.11.2026')
        self.assertEqual(raw['verification'], 'Квитанция подтверждена')
        self.assertIn('END_DATA_BLOCK',preview_raw(raw,workspace=self.workspace)['text'])
        self.block.write_bytes(self.block.read_bytes().replace(b'DB 1',b'DB 2'))
        self.assertIn('error',preview_raw(raw,workspace=self.workspace))

    def test_queued_request_shows_history_without_claiming_current_counts(self):
        next_request=copy.deepcopy(self.request)
        next_request['request_id']=str(uuid.uuid4())
        batch=make_batch([next_request])
        submit_batch(batch,self.workspace)
        with JobStore(self.workspace) as store:
            store.accept_batch(batch)
        progress=observe(self.workspace,coordinator_rows=[])
        row,=progress['rows']
        self.assertEqual(row['state'],'QUEUED')
        self.assertEqual(row['previous_classic_export']['summary']['exported'],1)
        self.assertEqual(row['previous_classic_export']['job_id'],self.job_id)
        self.assertIsNone(progress['current']['processed'])

    def test_different_destination_or_changed_receipt_cannot_supply_history(self):
        other=self.destination.parent/'other'
        self.assertFalse(build_catalog(self.workspace,self.rows,other,include_history=True)['raws'])
        with self.receipt.open('ab') as stream:
            stream.write(b' ')
        self.assertFalse(build_catalog(self.workspace,self.rows,self.destination,include_history=True)['raws'])
