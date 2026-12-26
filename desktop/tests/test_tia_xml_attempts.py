"""Closed synthetic XML journals; no Siemens calls or historical writes."""
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from coordinator.files import atomic_json, digest
from factory_desktop.services.tia_metrics import enrich_tia_metrics
from factory_desktop.services.job_metrics import counts_from_status
from coordinator.adapters.tia_v17 import progress_reader


class XmlAttemptMetricsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.row = dict(job_id='fixture', state='PARTIAL', execution_kind='NATIVE', sealed=True,
                        source_format='TIA_PORTAL', details={})

    def save(self, outcomes, unsupported=(), protected=(), extra_objects=()):
        self.objects = self.root/'run/objects.jsonl'
        self.objects.parent.mkdir(exist_ok=True)
        rows = []
        events = []
        for number, (oid, outcome) in enumerate(outcomes, 1):
            common = dict(schema='factory-tia-xml-attempt-v1', attempt_id=number,
                          object_id=oid, operation='XML_EXPORT', know_how_protected=oid in protected)
            events.extend([{**common, 'event':'START'}, {**common, 'event':'FINISH', 'outcome':outcome}])
            rows.append(dict(object_id=oid, status=outcome, know_how_protected=oid in protected))
        rows.extend(dict(object_id=oid, status='UNSUPPORTED', know_how_protected=oid in protected)
                    for oid in unsupported)
        rows.extend(extra_objects)
        self.objects.write_text(''.join(json.dumps(item)+'\n' for item in rows), encoding='utf-8')
        self.journal = self.root/'run/xml_export_attempts.jsonl'
        self.journal.write_text(''.join(json.dumps(item)+'\n' for item in events), encoding='utf-8')
        self.worker = self.root/'run/worker_result.json'
        self.worker_doc = dict(run_state='COMPLETED_WITH_GAPS', xml_export_attempts=dict(
            schema='factory-tia-xml-attempt-closure-v1', path=self.journal.name,
            sha256=digest(self.journal), bytes=self.journal.stat().st_size,
            started=len(outcomes), finished=len(outcomes), complete=True))
        atomic_json(self.worker, self.worker_doc)
        self.receipt_path = self.root/'receipt.json'
        self.receipt = dict(schema='factory-job-receipt-v2', job_id='fixture', execution_kind='NATIVE',
                            native_verified=True, audit=dict(kind='NATIVE', verified=True),
                            request=dict(request_id='fixture', source=dict(format='TIA_PORTAL')),
                            result=dict(schema='factory-tia-v17-result-v1', verified_objects=sorted({
                                oid for oid, outcome in outcomes if outcome=='EXPORTED'} | {
                                item['object_id'] for item in extra_objects if item['status']=='EXPORTED'}),
                                files=[]))
        self.reseal()

    def reseal(self):
        self.receipt['result']['files'] = [dict(path=path.relative_to(self.root).as_posix(),
                                              sha256=digest(path), bytes=path.stat().st_size)
                                           for path in (self.objects, self.journal, self.worker)]
        atomic_json(self.receipt_path, self.receipt)
        self.row['details']['receipt'] = dict(path='receipt.json', sha256=digest(self.receipt_path))

    def counts(self):
        enrich_tia_metrics(self.root, [self.row])
        return self.row['tia_public_counts']

    def test_non_object_receipt_replaces_cached_counts_with_unknown(self):
        self.save([('ok','EXPORTED')]);self.assertEqual(self.counts()['total'],1)
        self.receipt_path.write_text('[]',encoding='utf-8')
        self.row['details']['receipt']['sha256']=digest(self.receipt_path)
        self.assertIsNone(self.counts()['total'])

    def test_non_object_journal_and_closure_are_rejected_as_invalid_evidence(self):
        from coordinator.tia_xml_attempts import read_attempts
        for data,closure in ((b'[]\n',None),(b'null\n',None),(b'',[])):
            with self.subTest(data=data,closure=closure),self.assertRaises(ValueError):read_attempts(data,closure)

    def test_cax_hardware_is_not_xml_success_before_first_attempt(self):
        self.save([],extra_objects=[dict(object_id='cax',status='EXPORTED',role='NATIVE_HARDWARE_EXPORT')])
        self.journal.unlink()
        output=[];reader=progress_reader(self.objects.parent,lambda **detail:output.append(detail))
        reader(dict(phase='CAX_EXPORT',native_path='/Project/CAxHardware'))
        self.assertEqual(output[-1]['tia_public_counts']['success'],0)

    def test_legacy_receipt_excludes_cax_from_public_xml_success(self):
        self.save([('xml','EXPORTED')],extra_objects=[dict(object_id='cax',status='EXPORTED',role='NATIVE_HARDWARE_EXPORT')])
        self.receipt['result']['files']=self.receipt['result']['files'][:1]
        atomic_json(self.receipt_path,self.receipt)
        self.row['details']['receipt']['sha256']=digest(self.receipt_path)
        counts=self.counts();self.assertEqual(counts['success'],1);self.assertIsNone(counts['total'])

    def test_terminal_total_is_unique_attempted_xml_not_events_files_or_skips(self):
        self.save([('ok','EXPORTED'), ('bad','EXPORT_FAILED'), ('bad','EXPORTED'),
                   ('error','EXPORT_FAILED'), ('hidden','EXPORTED')],
                  unsupported=['not-attempted','hidden-skip'], protected=['hidden','hidden-skip'],
                  extra_objects=[dict(object_id='hardware', status='EXPORTED', role='NATIVE_HARDWARE_EXPORT')])
        counts = self.counts()
        self.assertEqual([counts[key] for key in ('total','success','errors','skipped','remaining')], [3,2,1,1,0])
        self.assertEqual(counts['scope'], 'XML_EXPORT_ATTEMPTS')
        self.assertEqual(counts['protected_excluded'], 2)
        self.assertEqual(counts_from_status(self.row)['total'], 3)

    def test_acceptance_97_success_three_errors_and_independent_skipped(self):
        self.save([(str(i),'EXPORTED' if i<97 else 'EXPORT_FAILED') for i in range(100)],
                  unsupported=[f'skip{i}' for i in range(200)])
        counts = self.counts()
        self.assertEqual([counts[key] for key in ('total','success','errors','skipped','remaining')], [100,97,3,200,0])
        self.assertEqual(counts_from_status(self.row)['total'], 100)

    def test_running_never_uses_a_terminal_receipt_total(self):
        self.save([('ok','EXPORTED')])
        self.assertEqual(self.counts()['total'],1)
        self.row['state']='RUNNING'
        self.assertIsNone(self.counts()['total'])
        self.assertIsNone(self.counts()['remaining'])

    def test_missing_or_incomplete_journal_keeps_total_unknown(self):
        self.save([('ok','EXPORTED')])
        self.worker_doc['xml_export_attempts']['complete']=False
        atomic_json(self.worker,self.worker_doc); self.reseal()
        self.assertIsNone(self.counts()['total'])
        self.worker.unlink()
        self.assertIsNone(self.counts()['success'])

    def test_forged_closure_hash_cannot_prove_completeness(self):
        self.save([('ok','EXPORTED')])
        self.worker_doc['xml_export_attempts']['sha256']='0'*64
        atomic_json(self.worker,self.worker_doc); self.reseal()
        self.assertIsNone(self.counts()['total'])

    def test_tampering_worker_or_journal_invalidates_cached_counts(self):
        for target in ('worker','journal','objects'):
            with self.subTest(target=target):
                self.save([('ok','EXPORTED')])
                self.assertEqual(self.counts()['total'],1)
                getattr(self,target).write_text('{}\n',encoding='utf-8')
                self.assertIsNone(self.counts()['total'])
                self.assertIsNone(self.counts()['success'])

    def test_unpaired_attempt_or_unknown_operation_never_proves_total(self):
        for mutate in ('drop-finish','operation','duplicate-id','bad-outcome'):
            with self.subTest(mutate=mutate):
                self.save([('ok','EXPORTED')])
                events=[json.loads(line) for line in self.journal.read_text().splitlines()]
                if mutate=='drop-finish': events.pop()
                elif mutate=='operation': events[0]['operation']='CAX_EXPORT'
                elif mutate=='duplicate-id': events.extend(copy.deepcopy(events))
                else: events[-1]['outcome']='INVENTORIED_ONLY'
                self.journal.write_text(''.join(json.dumps(item)+'\n' for item in events),encoding='utf-8')
                closure=self.worker_doc['xml_export_attempts']
                closure.update(sha256=digest(self.journal),bytes=self.journal.stat().st_size)
                atomic_json(self.worker,self.worker_doc); self.reseal()
                self.assertIsNone(self.counts()['total'])

    def test_empty_complete_journal_is_a_known_zero(self):
        self.save([],unsupported=['discovered'])
        counts=self.counts()
        self.assertEqual([counts[key] for key in ('total','success','errors','skipped','remaining')],[0,0,0,1,0])

    def test_successful_xml_outcome_requires_existing_verified_identity(self):
        self.save([('ok','EXPORTED')])
        self.receipt['result']['verified_objects']=[]; self.reseal()
        self.assertIsNone(self.counts()['total'])

    def test_live_progress_counts_xml_pairs_and_keeps_unknown_total(self):
        self.save([('ok','EXPORTED'),('error','UNSUPPORTED'),('hidden','EXPORTED')],
                  unsupported=['unattempted'],protected=['hidden'],
                  extra_objects=[dict(object_id='hardware',status='EXPORTED',role='NATIVE_HARDWARE_EXPORT')])
        output=[]
        progress=progress_reader(self.objects.parent,lambda **detail: output.append(detail))
        progress(dict(phase='EXPORT',native_path='/Project/Blocks[2]',object_record=dict(name='FB20')))
        counts=output[-1]['tia_public_counts']
        self.assertEqual([counts[key] for key in ('total','success','errors','skipped','remaining')],[None,1,1,1,None])
        self.assertEqual(counts['scope'],'XML_EXPORT_ATTEMPTS')
        self.assertEqual(output[-1]['current_object_name'],'FB20')
        self.assertEqual(output[-1]['current_object_path'],'/Project/Blocks[2]')

    def test_live_object_label_has_neutral_fallback_and_keeps_technical_path(self):
        self.save([('ok','EXPORTED')])
        output=[]
        progress=progress_reader(self.objects.parent,lambda **detail: output.append(detail))
        progress(dict(phase='EXPORT',native_path='/Project/Blocks[2]',object_record={}))
        self.assertFalse(output[-1]['current_object'])
        self.assertEqual(output[-1]['current_object_path'],'/Project/Blocks[2]')


if __name__=='__main__': unittest.main()
