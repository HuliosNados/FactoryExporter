import unittest
from unittest.mock import patch
from coordinator.pack_catalog import initialise
from factory_desktop.services.pack_sources import scan_saved_packs,register_saved_packs
from factory_desktop.services.index_sources import source_record
from factory_desktop.services.preview import preview_raw
import test_raw_artifacts as fixtures


class IndexSourceJumpTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.RawArtifactsTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.cat=initialise(self.f.destination.parent/'Library')
        register_saved_packs(self.cat,scan_saved_packs(self.f.workspace,self.f.destination))
        self.pack=self.cat.list_projects()[0];self.version=self.cat.list_versions(self.pack['project_pack_id'])[0]

    def test_csv_report_opens_exact_receipt_member_without_global_preview_root(self):
        from factory_desktop.services.pack_payloads import resolve_payloads
        ref=next(r for r in resolve_payloads(self.cat,self.version,self.f.workspace) if r['relative_path']=='derived/PROGRAM_STRUCTURE.csv')
        hit=dict(project_pack_id=self.pack['project_pack_id'],version_id=self.version['version_id'],raw_sha256=ref['sha256'],provenance=dict(member=ref['original_member']))
        record=source_record(self.cat,hit,self.f.workspace)
        with patch('factory_desktop.services.preview.APPROVED_ARTIFACT_ROOTS',()):
            preview=preview_raw(record,workspace=self.f.workspace)
        self.assertNotIn('error',preview);self.assertIn('Target',preview['text'])
        record['metadata']['index_member']='missing.csv'
        self.assertIn('error',preview_raw(record,workspace=self.f.workspace))

    def test_matching_hash_does_not_substitute_another_member(self):
        hit=dict(project_pack_id=self.pack['project_pack_id'],version_id=self.version['version_id'],raw_sha256='0'*64,provenance=dict(member='missing'))
        with self.assertRaises(ValueError):source_record(self.cat,hit,self.f.workspace)
