import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parents[1]
RELEASE = 'KT4_BULK_20261024T123904Z'


class Bulk1AdapterTests(unittest.TestCase):
    def setUp(self):
        folder = APP_ROOT / 'storage' / 'tests_bulk1'
        folder.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=folder)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.pins = {}
        self.coverage = [dict(descriptor_id='d_one', source_sha256='a' * 64,
            source_path='X:/original/CPU1/Project.ap16', engineering_version='16',
            asset_uuid='1605a869-f576-548b-8899-d3fb46396af3', project_key='key1',
            identity_status='REVIEWED_PATH_AND_PINNED_SOURCE', status='PARTIAL_VERIFIED_NATIVE',
            verified_export_objects=1, whole_project_complete=False),
            dict(descriptor_id='d_two', source_sha256='b' * 64,
            source_path='X:/original/CPU2/Project.ap16', engineering_version='16',
            asset_uuid='31f8ea83-c3f2-59f3-bc5e-9b7f4339d564', project_key='key2',
            identity_status='REVIEWED_PATH_AND_PINNED_SOURCE', status='NOT ATTEMPTED',
            verified_export_objects=0, whole_project_complete=False)]
        self.native = dict(bytes=20, descriptor_id='d_one', source_descriptor_sha256='a' * 64,
            reviewed_asset_uuid=self.coverage[0]['asset_uuid'], sha256='c' * 64,
            path='KT4_TIA_LAB/runs/accepted/d_one/raw/o_one/native.xml',
            trust_class='NEW_NATIVE_RUN_EVIDENCE_WITH_PER_OBJECT_TRUST', unclaimed=False,
            native_result_sha256='d' * 64, native_audit_sha256='e' * 64,
            origins=[dict(claim='raw_exports', object_id='o_one', owner='cpu_one', software='sw_one',
                native_path='/Project/CPU/Blocks{name=Motor;type=Siemens.Engineering.SW.Blocks.FC}',
                status='VERIFIED_EXPORTED')])
        self.baseline = dict(bytes=10, sha256='f' * 64, path='K4C_20261019/dataset/raw/ff/' + 'f' * 64,
            trust_class='ACCEPTED_BASELINE_MIXED_TRUST_SEE_ORIGIN_INDEX',
            origin_index='X:/proof/origins.jsonl', origin_index_sha256='1' * 64)
        self.publish()

    def put(self, relative, value, jsonl=False):
        path = self.root / RELEASE / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        text = ''.join(json.dumps(row) + '\n' for row in value) if jsonl else json.dumps(value)
        path.write_text(text, encoding='utf-8')
        self.pins[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        return path

    def publish(self):
        from factory_desktop.adapters import bulk1
        self.put('checkpoints/LATEST_SEND_RECEIPT.json', {'status': 'PASS_CRC_ALL_FILES_SHA_MANIFEST_AND_RESTORED_OFFLINE',
            'archive_sha256': bulk1.ACCEPTED_ARCHIVE_SHA256, 'full_raw_store': {'records': 2,
                'total_byte_unique_hashes': 2, 'total_byte_unique_bytes': 30}})
        self.put('reports/UPDATED_KT4_COVERAGE_MATRIX.json', self.coverage)
        self.put('reports/FACTORY_COVERAGE_SUMMARY.json', {'tia_occurrences': 2, 'with_verified_direct_object': 1,
            'complete_projects_claimed': 0})
        self.put('reports/NATIVE_EXPORT_RESULTS.json', {'projects': [], 'new_raw': {},
            'stats': {'new_verified_direct_objects': 1, 'whole_project_complete_claims': 0}})
        self.put(bulk1.RAW_MANIFEST_RELATIVE, [self.baseline, self.native], jsonl=True)

    def load(self):
        from factory_desktop.adapters import bulk1
        with patch.object(bulk1, '_PINS', self.pins):
            return bulk1.load_bulk1(self.root)

    def test_pinned_metadata_loads_distinct_occurrences_without_opening_raw(self):
        result = self.load()
        self.assertEqual(result['errors'], [])
        self.assertEqual(len(result['projects']), 2)
        first, second = result['projects']
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(first['metadata']['original_project_key'], 'key1')
        self.assertTrue(first['metadata']['accepted_metadata'])
        self.assertTrue(first['metadata']['accepted_content'])
        self.assertFalse(second['metadata']['accepted_content'])
        self.assertEqual(first['metadata']['indexed_object_count'], 1)
        self.assertEqual(first['metadata']['source_release'], 'BULK1_ACCEPTED_20261024')
        self.assertEqual(result['engineering_summary']['with_verified_direct_object'], 1)
        native = next(r for r in result['raws'] if r['metadata'].get('object_id') == 'o_one')
        self.assertEqual(native['project_id'], first['id'])
        self.assertEqual(native['source_hash'], 'a' * 64)
        self.assertEqual(native['owner'], 'cpu_one')
        self.assertEqual(native['verification'], 'NOT_CHECKED')
        self.assertFalse(Path(native['path']).exists())

    def test_mixed_baseline_bytes_remain_unbound(self):
        result = self.load()
        raw = next(r for r in result['raws'] if r['sha256'] == 'f' * 64)
        self.assertEqual(raw['project_id'], '')
        self.assertEqual(raw['trust'], 'MIXED_TRUST_UNVERIFIED')
        self.assertEqual(raw['asset_uuid'], '')
        self.assertEqual(raw['owner'], '')

    def test_same_bytes_and_names_do_not_merge_native_owners(self):
        other = dict(self.native['origins'][0], object_id='o_other', owner='cpu_other', software='sw_other')
        self.native['origins'].append(other)
        self.publish()
        rows = [r for r in self.load()['raws'] if r['sha256'] == 'c' * 64]
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]['id'], rows[1]['id'])
        self.assertEqual({r['owner'] for r in rows}, {'cpu_one', 'cpu_other'})

    def test_source_mismatch_cannot_become_accepted_binding(self):
        self.native['source_descriptor_sha256'] = 'b' * 64
        self.publish()
        raw = next(r for r in self.load()['raws'] if r['sha256'] == 'c' * 64)
        self.assertEqual(raw['project_id'], '')
        self.assertEqual(raw['trust'], 'NO_PROOF')

    def test_missing_owner_is_not_inferred_from_project_or_name(self):
        self.native['origins'][0]['owner'] = ''
        self.publish()
        raw = next(r for r in self.load()['raws'] if r['sha256'] == 'c' * 64)
        self.assertEqual(raw['project_id'], '')
        self.assertEqual(raw['owner'], '')
        self.assertEqual(raw['trust'], 'NO_PROOF')

    def test_unknown_claim_state_is_not_accepted(self):
        self.native.pop('unclaimed')
        self.publish()
        raw = next(r for r in self.load()['raws'] if r['sha256'] == 'c' * 64)
        self.assertEqual(raw['project_id'], '')
        self.assertEqual(raw['trust'], 'NO_PROOF')

    def test_changed_pinned_metadata_fails_closed(self):
        path = self.root / RELEASE / 'reports/UPDATED_KT4_COVERAGE_MATRIX.json'
        path.write_text('[]')
        result = self.load()
        self.assertEqual(result['projects'], [])
        self.assertEqual(result['raws'], [])
        self.assertTrue(result['errors'])
        self.assertIn('SHA_MISMATCH', result['errors'][0]['message'])

    def test_escaping_manifest_path_fails_closed(self):
        self.native['path'] = '../foreign/raw.xml'
        self.publish()
        result = self.load()
        self.assertEqual(result['raws'], [])
        self.assertTrue(result['errors'])
        self.assertIn('UNSAFE', result['errors'][0]['message'])


if __name__ == '__main__':
    unittest.main()