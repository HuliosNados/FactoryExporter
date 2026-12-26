"""Historical format import locations and manifests are workspace inputs."""
import json
import unittest
import test_adapters as adapters
import test_bulk1 as bulk_fixtures
from coordinator.files import atomic_json


class LegacyImportPortabilityTests(unittest.TestCase):
    def test_cf1_location_and_seal_are_read_from_selected_library(self):
        fixture=adapters.AdapterTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        moved=fixture.root/'imports/archive';moved.parent.mkdir();fixture.release.rename(moved)
        descriptors=fixture.root/'inputs/projects.csv';descriptors.parent.mkdir();fixture.descriptors.rename(descriptors)
        atomic_json(fixture.root/'config/settings.json',dict(schema='factory-settings-v1',legacy_imports={
            'cf1':dict(release='imports/archive',descriptors='inputs/projects.csv')}))
        try:snapshot=adapters.factory.load_snapshot(fixture.root)
        except ValueError as error:self.fail('The importer still requires one historical folder/seal: '+str(error))
        self.assertEqual(len(snapshot['projects']),2)
        self.assertEqual(snapshot['sources'][0]['path'],str(descriptors))
        self.assertEqual(snapshot['sources'][1]['sha256'],fixture.seal)

    def test_bulk_metadata_can_describe_another_export_and_manifest_name(self):
        fixture=bulk_fixtures.Bulk1AdapterTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        from factory_desktop.adapters import bulk1
        receipt=fixture.root/bulk_fixtures.RELEASE/'checkpoints/LATEST_SEND_RECEIPT.json'
        value=json.loads(receipt.read_text(encoding='utf-8'));value['archive_sha256']='a'*64
        fixture.put('checkpoints/LATEST_SEND_RECEIPT.json',value)
        old=fixture.root/bulk_fixtures.RELEASE
        moved=fixture.root/'imports/export';moved.parent.mkdir();old.rename(moved)
        manifest=moved/'raw/manifest.jsonl';manifest.parent.mkdir()
        (moved/bulk1.RAW_MANIFEST_RELATIVE).rename(manifest)
        fixture.pins['raw/manifest.jsonl']=fixture.pins.pop(bulk1.RAW_MANIFEST_RELATIVE)
        atomic_json(fixture.root/'config/settings.json',dict(schema='factory-settings-v1',legacy_imports={
            'bulk1':dict(root='imports/export',archive_sha256='a'*64,raw_manifest='raw/manifest.jsonl',metadata_pins=fixture.pins)}))
        result=bulk1.load_bulk1(fixture.root)
        self.assertFalse(result['errors'],result['errors'])
        self.assertEqual(len(result['projects']),2)
