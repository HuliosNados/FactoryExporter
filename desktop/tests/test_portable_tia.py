"""TIA inventory identity survives checked transfer without old-root reads."""
import copy
import importlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from coordinator.files import atomic_json, digest
from coordinator.pack_catalog import Catalog, initialise
from coordinator.pack_transfer import export_packs, import_packs
from factory_desktop.services.pack_payloads import resolve_payloads
from factory_desktop.services.pack_sources import register_saved_packs, scan_saved_packs
from factory_desktop.services.pack_version import load_saved_version
from factory_desktop.services.preview import preview_raw
from factory_desktop.services.tia_raw import _catalog_receipt


class PortableTiaTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = self.root / 'Workspace'
        self.destination = self.root / 'Export destination'
        self.destination.mkdir()
        self.job = 'b29447cd-b922-4395-9235-71612153d441'
        self.descriptor = '5a7604f3-9e68-4299-8283-883a05a4c6fe'
        self.prefix = f'state/jobs/tia_v17/{self.job}/n1'
        self.output = self.workspace / self.prefix
        self.output.mkdir(parents=True)
        self.request = dict(request_id=self.job, profile='TIA_V17_PROJECT',
            source=dict(format='TIA_PORTAL', path='C:/Original/Line.ap17', display_name='Линия 你好',
                        descriptor_id=self.descriptor, exact_version='17'),
            identity={'scope': 'PROJECT_ONLY'}, delivery={'destination': str(self.destination)})
        self.objects = [
            dict(object_id='project', native_type='Siemens.Engineering.Project', native_path='/Line',
                 parent_id=None, controller_or_hmi_id=None, program_instance_id=None,
                 role='PROJECT', status='INVENTORIED_ONLY', name='Line', raw_exports=[]),
            dict(object_id='hardware', parent_id='project', native_type='Siemens.Engineering.HW.DeviceItem',
                 native_path='/Line/CPU', role='HARDWARE_ITEM', status='INVENTORIED_ONLY',
                 name='CPU 1511', attributes={'Model': 'CPU 1511', 'OrderNumber': '6ES7-test'}, raw_exports=[]),
            dict(object_id='plc', parent_id='hardware', controller_or_hmi_id='plc',
                 native_type='Siemens.Engineering.SW.PlcSoftware', native_path='/Line/PLC',
                 role='CONTROLLER', status='INVENTORIED_ONLY', name='PLC_1', raw_exports=[]),
            dict(object_id='program', parent_id='plc', controller_or_hmi_id='plc',
                 program_instance_id='program', native_type='Siemens.Engineering.SW.Blocks.PlcBlockGroup',
                 native_path='/Line/PLC/Program', role='PROGRAM_INSTANCE', status='INVENTORIED_ONLY',
                 name='Program', raw_exports=[]),
            dict(object_id='hmi', parent_id='project', controller_or_hmi_id='hmi',
                 native_type='Siemens.Engineering.Hmi.HmiTarget', native_path='/Line/HMI',
                 role='HMI', status='INVENTORIED_ONLY', name='Панель 你好', raw_exports=[])]
        self.exports = []
        for oid, parent, owner, program, native, name, role, relative in (
            ('fb', 'program', 'plc', 'program', 'Siemens.Engineering.SW.Blocks.PlcFB', 'MotorStart', 'NATIVE_BLOCK_EXPORT', 'raw/blocks/Motor.xml'),
            ('screen', 'hmi', 'hmi', None, 'Siemens.Engineering.Hmi.Screen', 'Обзор', 'NATIVE_HMI_EXPORT', 'raw/screens/Main.xml'),
            ('device', 'project', None, None, 'Siemens.Engineering.HW.Device', 'Station', 'NATIVE_HARDWARE_EXPORT', 'raw/hardware/Station.aml')):
            path = self.output / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('<Document><Name>' + name + '</Name></Document>', encoding='utf-8')
            member = dict(relative_path=relative, sha256=digest(path), size_bytes=path.stat().st_size)
            obj = dict(object_id=oid, parent_id=parent, controller_or_hmi_id=owner, program_instance_id=program,
                native_type=native, native_path='/Line/' + name, name=name, role=role,
                status='EXPORTED', raw_exports=[member])
            self.objects.append(obj)
            self.exports.append({key: obj.get(key) for key in ('object_id', 'parent_id', 'controller_or_hmi_id',
                'program_instance_id', 'native_type', 'native_path', 'role')})
            self.exports[-1]['files'] = [dict(member, xml={'well_formed': True})]
        self.audit = dict(jobs=[dict(descriptor_id=self.descriptor, structural_checks_passed=True,
                                    verified_successful_exports=self.exports)])
        self.write_inventory()
        (self.output / 'errors.jsonl').write_text('', encoding='utf-8')
        self.receipt_path = self.workspace / f'state/jobs/receipts/{self.job}.json'
        self.receipt_path.parent.mkdir()
        self.reseal_receipt()

    def write_inventory(self):
        (self.output / 'objects.jsonl').write_text('\n'.join(json.dumps(row) for row in self.objects) + '\n', encoding='utf-8')
        atomic_json(self.output / 'RAW_AUDIT.json', self.audit)

    def reseal_receipt(self):
        self.receipt = dict(schema='factory-job-receipt-v2', job_id=self.job, execution_kind='NATIVE',
            native_verified=True, audit={'kind': 'NATIVE', 'verified': True}, request=self.request,
            result=dict(schema='factory-tia-v17-result-v1', reports=[dict(directory=self.prefix, run='n1', topic=None)],
                verified_objects=[row['object_id'] for row in self.exports],
                files=[dict(path=path.relative_to(self.workspace).as_posix(), sha256=digest(path), bytes=path.stat().st_size)
                       for path in self.output.rglob('*') if path.is_file()]))
        atomic_json(self.receipt_path, self.receipt)
        details = dict(sealed=True, cleanup_proven=True, finished_utc='2026-11-21T00:00:00Z',
            receipt=dict(path=self.receipt_path.relative_to(self.workspace).as_posix(), sha256=digest(self.receipt_path)))
        self.status = dict(details=details, updated_utc='2026-11-21T00:00:00Z')
        with closing(sqlite3.connect(self.workspace / 'state/jobs/queue.sqlite')) as db:
            db.execute('CREATE TABLE IF NOT EXISTS jobs(id TEXT,state TEXT,request TEXT,details TEXT,updated TEXT)')
            db.execute('DELETE FROM jobs')
            db.execute('INSERT INTO jobs VALUES(?,?,?,?,?)', (self.job, 'PARTIAL', json.dumps(self.request),
                json.dumps(details), '2026-11-21T00:00:00Z'))
            db.commit()

    def transfer(self):
        source = initialise(self.root / 'Library A')
        register_saved_packs(source, scan_saved_packs(self.workspace, self.destination))
        self.pack = source.list_projects()[0]
        self.legacy = (_catalog_receipt(self.workspace, self.receipt, self.status,
            dict(id=self.pack['project_pack_id'], name=self.pack['display_name']))
            if 'verified_successful_exports' in self.audit['jobs'][0]
               and (self.output / 'RAW_AUDIT.json').exists() and (self.output / 'objects.jsonl').exists() else [])
        archive = self.root / 'TIA.zip'
        export_packs(source, archive, [self.pack['project_pack_id']],
                     resolver=lambda version: list(resolve_payloads(source, version, self.workspace)))
        target = initialise(self.root / 'Library B')
        self.assertEqual(import_packs(target, archive)['errors'], [])
        moved = self.root / 'Перенос 你好'
        target.root.rename(moved)
        self.catalog = Catalog(moved)
        self.pack = self.catalog.get_project(self.pack['project_pack_id'])
        self.version = self.catalog.list_versions(self.pack['project_pack_id'])[0]
        self.workspace.rename(self.root / 'Original workspace unavailable')

    def load(self):
        return load_saved_version(self.workspace, self.pack, self.version, [], library_root=self.catalog.root)

    def test_relocated_portable_tia_matches_original_object_owner_and_labels_without_xml_reads(self):
        self.transfer()
        try:api = importlib.import_module('factory_desktop.services.portable_tia')
        except ModuleNotFoundError:self.fail('Checked portable TIA reader is not implemented')
        seen = []
        original = api._read_pinned
        def record(path, pin, limit):
            seen.append(path.name)
            return original(path, pin, limit)
        with patch.object(api, '_read_pinned', side_effect=record):
            data = self.load()
        def identity(row):
            return row['object_id'], row['metadata']['controller_or_hmi_id'], row['name'], row['owner'], row['sha256'], row['size']
        self.assertEqual(sorted(map(identity, data['raws'])), sorted(map(identity, self.legacy)))
        self.assertEqual(len(data['raws']), 3)
        from factory_desktop.services.pack_compare import compare_members
        self.assertEqual([row['state'] for row in compare_members(self.legacy, data['raws'])], ['SAME'] * 3)
        self.assertFalse(any(name.endswith(('.xml', '.aml')) for name in seen))
        self.assertEqual(data['inventory_status'], 'VERIFIED')
        self.assertEqual({component['id'] for component in data['projects'][0]['components']}, {'plc', 'hmi'})
        for raw in data['raws']:
            self.assertTrue(Path(raw['path']).is_relative_to(self.catalog.root))
            self.assertEqual(raw['metadata']['tia_job_id'], self.job)
            with patch('factory_desktop.services.tia_raw.verify_preview_member', side_effect=AssertionError('Old workspace read')):
                self.assertNotIn('error', preview_raw(raw, workspace=self.workspace))

    def test_verified_owner_and_native_type_support_tia_smart_browser_after_transfer(self):
        """The UI can group portable TIA RAW without opening original XMLs."""
        from factory_desktop.services.tia_smart import project_tree
        self.transfer()
        data=self.load()
        tree=project_tree(data['raws'])
        self.assertEqual({n['name'] for n in tree},
                         {'Контроллеры PLC','Аппаратная конфигурация','HMI'})
        fb=next(row for row in data['raws'] if row['object_id']=='fb')
        self.assertEqual(fb['metadata']['tia_native_type'],
                         'Siemens.Engineering.SW.Blocks.PlcFB')
        self.assertEqual(fb['metadata']['tia_owner_name'],'PLC_1')
        self.assertIn('Program',[ancestor['name'] for ancestor in fb['metadata']['tia_lineage']])
        self.assertEqual(next(row for row in data['raws'] if row['object_id']=='screen')['metadata']['tia_owner_name'],
                         'Панель 你好')
        # Metadata enrichment must not redefine physical files, hashes or sizes.
        for row in data['raws']:
            original=next(old for old in self.legacy if old['object_id']==row['object_id'])
            self.assertEqual((row['sha256'],row['size']),(original['sha256'],original['size']))

    def test_audit_claim_pin_must_match_inventory_and_receipt_pin(self):
        self.exports[0]['files'][0]['sha256'] = '0' * 64
        self.write_inventory()
        self.reseal_receipt()
        self.transfer()
        with self.assertRaises(ValueError):self.load()

    def test_matching_audit_and_inventory_still_require_the_exact_receipt_pin(self):
        self.objects[-3]['raw_exports'][0]['sha256'] = '0' * 64
        self.exports[0]['files'][0]['sha256'] = '0' * 64
        self.write_inventory()
        self.reseal_receipt()
        self.transfer()
        with self.assertRaises(ValueError):self.load()

    def test_minimal_historical_bundle_without_inventory_stays_an_explicit_generic_file_view(self):
        for path in self.output.rglob('*'):
            if path.is_file() and path.name != 'Motor.xml':
                path.unlink()
        self.request.pop('profile')
        self.request.pop('request_id')
        self.reseal_receipt()
        self.transfer()
        data = self.load()
        self.assertEqual(len(data['raws']), 1)
        self.assertNotIn('object_id', data['raws'][0])
        self.assertNotIn('controller_or_hmi_id', data['raws'][0]['metadata'])
        self.assertEqual(data['inventory_status'], 'UNAVAILABLE')
        self.assertTrue(data['warnings'])
        self.assertIn('MotorStart', preview_raw(data['raws'][0])['text'])

    def test_recorded_owner_must_be_in_the_exact_export_ancestry(self):
        self.objects[-3]['controller_or_hmi_id'] = 'hmi'
        self.exports[0]['controller_or_hmi_id'] = 'hmi'
        self.write_inventory()
        self.reseal_receipt()
        self.transfer()
        with self.assertRaises(ValueError):self.load()

    def test_changed_inventory_never_supplies_stale_names(self):
        self.transfer()
        manifest_path = self.catalog.root / self.version['locator']['manifest_path']
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        ref = next(row for row in manifest['files'] if row['relative_path'].endswith('/objects.jsonl'))
        (manifest_path.parent / ref['path']).write_text('{}', encoding='utf-8')
        with self.assertRaises(ValueError):self.load()

    def test_missing_paired_inventory_never_uses_generic_fallback(self):
        (self.output / 'objects.jsonl').unlink()
        self.reseal_receipt()
        self.transfer()
        with self.assertRaises(ValueError):self.load()

    def test_manifest_payload_traversal_is_rejected(self):
        self.transfer()
        path = self.catalog.root / self.version['locator']['manifest_path']
        document = json.loads(path.read_text(encoding='utf-8'))
        document['files'][0]['relative_path'] = '../outside.xml'
        document['files'][0]['path'] = 'payload/../outside.xml'
        atomic_json(path, document)
        self.version = copy.deepcopy(self.version)
        self.version['locator']['manifest_sha256'] = digest(path)
        with closing(sqlite3.connect(self.catalog.root / 'Catalog/library.sqlite')) as db:
            db.execute('UPDATE versions SET locator=? WHERE version_id=?',
                       (json.dumps(self.version['locator']), self.version['version_id']))
            db.commit()
        with self.assertRaises(ValueError):self.load()

    def test_foreign_original_member_mapping_is_rejected_even_with_resealed_manifest(self):
        self.transfer()
        path = self.catalog.root / self.version['locator']['manifest_path']
        document = json.loads(path.read_text(encoding='utf-8'))
        document['files'][0]['original_member'] = 'state/jobs/tia_v17/foreign/raw/FB.xml'
        atomic_json(path, document)
        self.version = copy.deepcopy(self.version)
        self.version['locator']['manifest_sha256'] = digest(path)
        with closing(sqlite3.connect(self.catalog.root / 'Catalog/library.sqlite')) as db:
            db.execute('UPDATE versions SET locator=? WHERE version_id=?',
                       (json.dumps(self.version['locator']), self.version['version_id']))
            db.commit()
        with self.assertRaises(ValueError):self.load()

    def test_unsupported_inventory_does_not_turn_every_report_into_a_raw_block(self):
        self.audit = dict(jobs=[dict(descriptor_id=self.descriptor, unfamiliar_export_records=[])])
        self.write_inventory()
        self.reseal_receipt()
        self.transfer()
        data = self.load()
        self.assertEqual(data['raws'], [])
        self.assertEqual(data['inventory_status'], 'UNSUPPORTED')
        self.assertTrue(data['warnings'])
        self.assertIn('описи', ' '.join(data['warnings']).casefold())


if __name__ == '__main__':
    unittest.main()
