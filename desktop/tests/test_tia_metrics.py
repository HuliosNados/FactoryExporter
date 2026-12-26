"""Synthetic pinned receipts; no engineering environment or real project writes."""
import copy
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from coordinator.client import list_status
from coordinator.contracts import TIA_PROJECT_PROFILES
from coordinator.files import atomic_json,digest
from factory_desktop.services.tia_metrics import enrich_tia_metrics
from factory_desktop.services.tia_raw import catalog_tia_raw, catalog_tia_summaries


class TiaMetricsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.job=str(uuid.uuid4())
        self.objects=self.root/f'state/jobs/tia_v17/{self.job}/run/objects.jsonl'
        self.receipt_path=self.root/f'state/jobs/receipts/{self.job}/receipt.json'
        self.rows=[{'job_id':self.job,'state':'PARTIAL','execution_kind':'NATIVE','sealed':True,
                    'source_format':'TIA_PORTAL','details':{}}]

    def save(self,objects,verified=(),**result):
        self.objects.parent.mkdir(parents=True,exist_ok=True)
        self.objects.write_text(''.join(json.dumps(row)+'\n' for row in objects),encoding='utf-8')
        self.receipt={'schema':'factory-job-receipt-v2','job_id':self.job,'execution_kind':'NATIVE',
                      'native_verified':True,'request':{'request_id':self.job,'source':{'format':'TIA_PORTAL'}},
                      'audit':{'kind':'NATIVE','verified':True},
                      'result':{'schema':'factory-tia-v17-result-v1','coverage_incomplete':True,
                                'verified_objects':list(verified),'files':[
                                    {'path':self.objects.relative_to(self.root).as_posix(),
                                     'sha256':digest(self.objects),'bytes':self.objects.stat().st_size}],**result}}
        self.reseal()

    def reseal(self):
        atomic_json(self.receipt_path,self.receipt)
        self.rows[0]['details']['receipt']={'path':self.receipt_path.relative_to(self.root).as_posix(),
                                           'sha256':digest(self.receipt_path)}

    def counts(self):
        self.assertIsNone(enrich_tia_metrics(self.root,self.rows))
        return self.rows[0]['tia_public_counts']

    def test_exported_protected_and_failed_identities_are_counted_not_events(self):
        self.save([{'object_id':'ok','status':'EXPORTED'},
                   {'object_id':'hidden','status':'EXPORTED','know_how_protected':True},
                   {'object_id':'fail','status':'EXPORT_FAILED'},
                   {'object_id':'fail','status':'EXPORT_FAILED'},
                   {'object_id':'no','status':'UNSUPPORTED'},
                   {'object_id':'pf','status':'EXPORT_FAILED','know_how_protected':True},
                   {'object_id':'ps','status':'UNSUPPORTED','know_how_protected':True}],['ok','hidden'],remaining=99)
        self.assertEqual(self.counts(),dict(total=None,success=1,errors=1,skipped=1,remaining=None,
                                           unit='объектов TIA',protected_excluded=3,
                                           schema='factory-tia-public-counts-v1',evidence='VERIFIED_RECEIPT'))

    def test_unverified_export_claim_is_not_counted_as_success(self):
        self.save([{'object_id':'claim','status':'EXPORTED'}],[])
        self.assertEqual(self.counts()['success'],0)

    def test_false_or_missing_protection_flag_does_not_exclude(self):
        self.save([{'object_id':'a','status':'EXPORTED','know_how_protected':False},
                   {'object_id':'b','status':'EXPORTED'}],['a','b'])
        self.assertEqual(self.counts()['success'],2)

    def test_counts_zero_is_known_when_pinned_inventory_has_no_failures(self):
        self.save([{'object_id':'a','status':'EXPORTED'}],['a'])
        self.assertEqual(self.counts()['errors'],0)
        self.assertIsNone(self.counts()['remaining'])

    def test_tampered_receipt_and_tampered_member_never_return_cached_counts(self):
        self.save([{'object_id':'a','status':'EXPORTED'}],['a'])
        self.assertEqual(self.counts()['success'],1)
        self.objects.write_text('{"object_id":"z","status":"EXPORTED"}\n',encoding='utf-8')
        self.assertIsNone(self.counts()['success'])
        self.save([{'object_id':'a','status':'EXPORTED'}],['a'])
        self.assertEqual(self.counts()['success'],1)
        self.receipt_path.write_text('{}',encoding='utf-8')
        self.assertIsNone(self.counts()['success'])

    def test_wrong_member_size_and_absent_membership_reject_evidence(self):
        self.save([{'object_id':'a','status':'EXPORTED'}],['a'])
        self.receipt['result']['files'][0]['bytes']+=1;self.reseal()
        self.assertIsNone(self.counts()['errors'])
        self.receipt['result']['files']=[];self.reseal()
        self.assertIsNone(self.counts()['success'])

    def test_unsealed_job_clears_stale_public_counts_without_modifying_details(self):
        self.save([{'object_id':'a','status':'EXPORTED'}],['a'])
        self.counts();before=copy.deepcopy(self.rows[0]['details'])
        self.rows[0]['sealed']=False
        self.assertIsNone(self.counts()['success'])
        self.assertEqual(self.rows[0]['details'],before)

    def test_unchanged_evidence_uses_cache_but_return_values_are_not_shared(self):
        self.save([{'object_id':'a','status':'EXPORTED'}],['a'])
        self.counts()['success']=900
        with patch('factory_desktop.services.tia_metrics._read_pinned',side_effect=AssertionError('cache should avoid file reread')):
            self.assertEqual(self.counts()['success'],1)

    def test_receipt_reference_change_does_not_reuse_an_unrelated_cached_path(self):
        self.save([{'object_id':'a','status':'EXPORTED'}],['a'])
        self.assertEqual(self.counts()['success'],1)
        self.rows[0]['details']['receipt']['path']='state/jobs/receipts/missing.json'
        self.assertIsNone(self.counts()['success'])

    def test_unsealed_observed_journal_projection_is_preserved_with_provenance(self):
        observed=dict(total=None,success=3,errors=1,skipped=0,remaining=None,
                      unit='объектов TIA',protected_excluded=2,
                      schema='factory-tia-public-counts-v1',evidence='OBSERVED_NATIVE_JOURNAL')
        self.rows[0]['sealed']=False
        self.rows[0]['details']['tia_public_counts']=observed
        self.assertEqual(self.counts(),observed)
        self.assertIsNot(self.rows[0]['tia_public_counts'],observed)

    def test_wrong_receipt_identity_and_unrepresented_verified_ids_are_rejected(self):
        self.save([{'object_id':'a','status':'EXPORTED'}],['a'])
        self.receipt['job_id']=str(uuid.uuid4());self.reseal()
        self.assertIsNone(self.counts()['success'])
        self.save([{'object_id':'a','status':'INVENTORIED_ONLY'}],['a'])
        self.assertIsNone(self.counts()['success'])

    def test_other_rows_and_nested_details_are_unchanged(self):
        self.save([{'object_id':'a','status':'EXPORTED'}],['a'])
        classic={'job_id':'other','source_format':'STEP7_CLASSIC','details':{'marker':'same'}}
        self.rows.append(classic);before=copy.deepcopy(self.rows)
        self.counts()
        self.assertEqual(classic,before[1])
        self.assertEqual(self.rows[0]['details'],before[0]['details'])

    def test_verified_supplement_recovers_failed_and_unsupported_prior_reports(self):
        self.save([{'object_id':'recovered-failure','status':'EXPORT_FAILED'},
                   {'object_id':'recovered-unsupported','status':'UNSUPPORTED'},
                   {'object_id':'still-failed','status':'EXPORT_FAILED'},
                   {'object_id':'still-unsupported','status':'UNSUPPORTED'}],
                  ['recovered-failure','recovered-unsupported'])
        supplement=self.objects.parent.parent/'supplement/objects.jsonl'
        supplement.parent.mkdir()
        supplement.write_text(''.join(json.dumps(row)+'\n' for row in [
            {'object_id':'recovered-failure','status':'EXPORTED'},
            {'object_id':'recovered-unsupported','status':'EXPORTED'},
            {'object_id':'still-failed','status':'UNSUPPORTED'}]),encoding='utf-8')
        self.receipt['result']['files'].append({'path':supplement.relative_to(self.root).as_posix(),
                                               'sha256':digest(supplement),'bytes':supplement.stat().st_size})
        self.reseal()
        counts=self.counts()
        self.assertEqual(counts['success'],2)
        self.assertEqual(counts['errors'],1)
        self.assertEqual(counts['skipped'],1)


class TiaLatestReceiptSelectionTests(unittest.TestCase):
    """Verify TIA summary and RAW selection order by completion time, not JSON mtime."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        self.project_path = self.ws / 'sources' / 'DemoLine.ap17'
        self.project_path.parent.mkdir(parents=True, exist_ok=True)
        self.project_path.write_bytes(b'synthetic-tia')

    def _write_sealed_tia_job(self, job_id, *, finished_utc, updated_utc, state='SUCCEEDED',
                              block_name='Main', seq=1):
        prefix = f'state/jobs/tia_v17/{job_id}/'
        run_dir = self.ws / prefix
        raw_file = run_dir / 'raw' / f'{block_name}.xml'
        raw_file.parent.mkdir(parents=True, exist_ok=True)
        raw_file.write_text(f'<Block>{block_name}</Block>', encoding='utf-8')

        objects_path = run_dir / 'objects.jsonl'
        objects_path.write_text(
            json.dumps({
                'object_id': 'plc-1', 'name': 'PLC_1', 'native_type': 'Siemens.Engineering.SW.PlcSoftware',
                'controller_or_hmi_id': 'plc-1', 'status': 'EXPORTED', 'raw_exports': [f'raw/{block_name}.xml'],
            }) + '\n' + json.dumps({
                'object_id': 'blk-1', 'name': block_name, 'native_type': 'SW.Blocks.OB',
                'controller_or_hmi_id': 'plc-1', 'parent_id': 'plc-1', 'status': 'EXPORTED',
                'raw_exports': [f'raw/{block_name}.xml'],
            }) + '\n',
            encoding='utf-8',
        )
        audit_path = run_dir / 'RAW_AUDIT.json'
        atomic_json(audit_path, {'jobs': [{
            'verified_successful_exports': [{
                'object_id': 'blk-1',
                'controller_or_hmi_id': 'plc-1',
                'native_type': 'SW.Blocks.OB',
                'role': 'NATIVE_OBJECT_EXPORT',
                'native_path': f'PLC_1/{block_name}',
                'files': [{
                    'relative_path': f'raw/{block_name}.xml',
                    'sha256': digest(raw_file),
                    'bytes': raw_file.stat().st_size,
                }],
            }],
        }]})

        files = [
            {'path': prefix + 'raw/' + f'{block_name}.xml', 'sha256': digest(raw_file), 'bytes': raw_file.stat().st_size},
            {'path': prefix + 'objects.jsonl', 'sha256': digest(objects_path), 'bytes': objects_path.stat().st_size},
            {'path': prefix + 'RAW_AUDIT.json', 'sha256': digest(audit_path), 'bytes': audit_path.stat().st_size},
        ]
        receipt_path = self.ws / f'state/jobs/receipts/{job_id}/receipt.json'
        atomic_json(receipt_path, {
            'schema': 'factory-job-receipt-v2',
            'job_id': job_id,
            'execution_kind': 'NATIVE',
            'native_verified': True,
            'request': {
                'request_id': job_id,
                'profile': next(iter(sorted(TIA_PROJECT_PROFILES))),
                'source': {'descriptor_id': 'proj-tia-1', 'path': str(self.project_path), 'format': 'TIA_PORTAL'},
            },
            'audit': {'kind': 'NATIVE', 'verified': True},
            'result': {'schema': 'factory-tia-v17-result-v1', 'files': files},
        })
        status_path = self.ws / f'state/jobs/status/{job_id}.json'
        atomic_json(status_path, {
            'schema': 'factory-job-status-v1',
            'job_id': job_id,
            'state': state,
            'execution_kind': 'NATIVE',
            'sealed': True,
            'updated_utc': updated_utc,
            'seq': seq,
            'details': {
                'tia_native_run': True,
                'finished_utc': finished_utc,
                'receipt': {'path': f'state/jobs/receipts/{job_id}/receipt.json', 'sha256': digest(receipt_path)},
            },
        })
        return status_path

    def test_older_finished_receipt_with_newer_mtime_never_outranks_newer_export(self):
        older_job = '11111111-1111-4111-8111-111111111111'
        newer_job = '22222222-2222-4222-8222-222222222222'
        older_status = self._write_sealed_tia_job(
            older_job,
            finished_utc='2026-12-01T10:00:00+00:00',
            updated_utc='2026-12-05T12:00:00+00:00',
            state='PARTIAL',
            block_name='Main_Dec01',
        )
        newer_status = self._write_sealed_tia_job(
            newer_job,
            finished_utc='2026-12-02T10:00:00Z',
            updated_utc='2026-12-02T10:00:00Z',
            state='SUCCEEDED',
            block_name='Main_Dec02',
        )
        # Touch Dec 01 file to have a strictly newer OS mtime than Dec 02.
        os.utime(newer_status, (1_700_000_000, 1_700_000_000))
        os.utime(older_status, (1_800_000_000, 1_800_000_000))
        self.assertGreater(older_status.stat().st_mtime_ns, newer_status.stat().st_mtime_ns)

        ordered = list_status(self.ws)
        self.assertEqual([row['job_id'] for row in ordered], [newer_job, older_job])

        proj_summary = {'id': 'proj-tia-1', 'name': 'DemoLine', 'path': str(self.project_path), 'format': 'TIA_PORTAL'}
        catalog_tia_summaries(self.ws, [proj_summary])
        proj_raw = {'id': 'proj-tia-1', 'name': 'DemoLine', 'path': str(self.project_path), 'format': 'TIA_PORTAL'}
        raws = catalog_tia_raw(self.ws, [proj_raw])

        self.assertEqual(proj_summary['export_date'], '2026-12-02T10:00:00Z')
        self.assertEqual(proj_summary['raw_export_state'], 'SUCCEEDED')
        self.assertEqual([component['provenance'] for component in proj_summary['components']],
                         [f'state/jobs/tia_v17/{newer_job}/objects.jsonl'])
        self.assertEqual(proj_raw['export_date'], proj_summary['export_date'])
        self.assertEqual(proj_raw['raw_export_state'], proj_summary['raw_export_state'])
        self.assertEqual(len(raws), 1)
        self.assertEqual(raws[0]['metadata']['tia_job_id'], newer_job)
        self.assertIn('Main_Dec02', raws[0]['name'])

    def test_equal_finished_timestamps_with_different_utc_formats_break_ties_stably(self):
        job_a = 'aaaaaaaa-1111-4111-8111-111111111111'
        job_b = 'bbbbbbbb-2222-4222-8222-222222222222'
        status_a = self._write_sealed_tia_job(
            job_a, finished_utc='2026-12-02T10:00:00+00:00', updated_utc='2026-12-02T10:00:00+00:00',
            block_name='BlockA', seq=1,
        )
        status_b = self._write_sealed_tia_job(
            job_b, finished_utc='2026-12-02T10:00:00Z', updated_utc='2026-12-02T10:00:00Z',
            block_name='BlockB', seq=1,
        )
        # Flip mtimes in both directions; job_b must win deterministically by job_id tie-break.
        for a_time, b_time in ((1_800_000_000, 1_700_000_000), (1_700_000_000, 1_800_000_000)):
            os.utime(status_a, (a_time, a_time))
            os.utime(status_b, (b_time, b_time))
            ordered = list_status(self.ws)
            self.assertEqual([row['job_id'] for row in ordered], [job_b, job_a])
            proj = {'id': 'proj-tia-1', 'name': 'DemoLine', 'path': str(self.project_path), 'format': 'TIA_PORTAL'}
            raws = catalog_tia_raw(self.ws, [proj])
            self.assertEqual(raws[0]['metadata']['tia_job_id'], job_b)

    def test_status_order_uses_parseable_fallbacks_and_creation_time_for_ties(self):
        """Exercise malformed timestamps, UTC offsets, and a legacy creation time."""
        fixtures = (
            ('a-tied-newer', '2026-12-04T12:00:00+02:00', '2026-12-04T10:00:00Z',
             '2026-12-03T10:00:00Z'),
            ('z-tied-older', '2026-12-04T10:00:00Z', '2026-12-04T10:00:00Z',
             '2026-12-02T10:00:00Z'),
            ('updated', 'invalid', '2026-12-03T10:00:00Z', '2026-12-01T10:00:00Z'),
            ('created', None, 'invalid', '2026-12-02T10:00:00'),
            ('legacy', '', '', None),
            ('undated', None, None, None),
        )
        for job_id, finished, updated, created in fixtures:
            atomic_json(self.ws / f'state/jobs/status/{job_id}.json', {
                'job_id': job_id, 'updated_utc': updated, 'created_utc': created,
                'details': {'finished_utc': finished, 'created_utc': '2026-12-01T10:00:00Z'
                            if job_id == 'legacy' else None},
            })
        self.assertEqual([row['job_id'] for row in list_status(self.ws)],
                         [job_id for job_id, *_ in fixtures])


if __name__=='__main__':unittest.main()
