"""Full Classic hierarchy from an actual checked transfer; originals never rewritten."""
import copy
import csv
import hashlib
import importlib
import io
import json
from pathlib import Path
import shutil
import sqlite3
from contextlib import closing
import unittest

from coordinator.files import atomic_json, digest
from coordinator.pack_catalog import Catalog, initialise
from coordinator.pack_transfer import export_packs, import_packs
from factory_desktop.services.pack_payloads import resolve_payloads
from factory_desktop.services.pack_sources import scan_saved_packs, register_saved_packs
from factory_desktop.services.preview import preview_raw


def descendants(roots):
    for node in roots:
        yield node
        yield from descendants(node['children'])


class PortableClassicTests(unittest.TestCase):
    def setUp(self):
        # Reuse the established, genuinely receipt-pinned hardware fixture.
        from desktop.tests.test_raw_artifacts import RawArtifactsTests
        self.fixture=RawArtifactsTests('test_project_displays_saved_hardware_network_drive_and_symbols')
        self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        try:self.api=importlib.import_module('factory_desktop.services.portable_classic')
        except ModuleNotFoundError:self.fail('Checked portable Classic prior is not implemented')
        f=self.fixture;self.parent=f.destination.parent
        self.original_pins={str(path):digest(path) for path in f.output.rglob('*') if path.is_file()}
        source=initialise(self.parent/'Library A');register_saved_packs(source,scan_saved_packs(f.workspace,f.destination))
        self.pack=source.list_projects()[0]
        archive=self.parent/'Classic.zip'
        export_packs(source,archive,[self.pack['project_pack_id']],resolver=lambda v:list(resolve_payloads(source,v,f.workspace)))
        target=initialise(self.parent/'Library B');report=import_packs(target,archive)
        self.assertEqual(report['errors'],[])
        moved=self.parent/'Перенос 你好';target.root.rename(moved);self.catalog=Catalog(moved)
        self.pack=self.catalog.get_project(self.pack['project_pack_id'])
        self.version=self.catalog.list_versions(self.pack['project_pack_id'])[0]
        self.manifest_path=self.catalog.root/self.version['locator']['manifest_path']

    def load(self):return self.api.load_portable_classic(self.catalog,self.pack,self.version)

    def assert_originals_unchanged(self):
        self.assertEqual({path:digest(path) for path in self.original_pins},self.original_pins)

    def test_full_program_hardware_network_symbol_tree_after_cyrillic_cjk_root_relocation(self):
        data=self.load();roots=data['artifacts'][self.pack['project_pack_id']]
        programs={n['name']:n for n in descendants(roots) if n['kind']=='program'}
        self.assertEqual(set(programs),{'S7 Program','S120_CU310_DP','Unassigned program'})
        self.assertIn('Local symbol',str(programs['S7 Program']))
        self.assertNotIn('Local symbol',str(programs['S120_CU310_DP']))
        self.assertIn('Project symbol',str(roots));self.assertNotIn('Project symbol',str(programs))
        self.assertIn('6ES7 315-2EH14-0AB0',str(roots))
        hardware=next(n for n in roots if n['kind']=='hardware')
        station=next(n for n in hardware['children'] if n['name']=='Station')
        rack=next(n for n in station['children'] if n['name']=='Rack 0')
        cpu=next(n for n in rack['children'] if n['name']=='CPU 315-2 PN/DP')
        self.assertIn('CP 343-1 Lean',[n['name'] for n in cpu['children']])
        network=next(n for n in roots if n['name']=='Сети и шины')['preview']['topology']
        labels={n['id']:n['label'] for n in network['nodes']}
        edges={(labels[a],labels[b],kind) for (a,b),kind in zip(network['edges'],network['edge_kinds'])}
        self.assertIn(('CPU 315-2 PN/DP','DP','owns'),edges)
        self.assertIn(('DP','Remote I/O','membership'),edges)
        self.assertNotIn(('DP','Unknown','membership'),edges)
        self.assertEqual(len(data['raws']),3)
        self.assertIn('FUNCTION FC 1',preview_raw(data['raws'][0])['text'])
        self.assertTrue(all('classic_receipt_job_id' not in raw['metadata'] for raw in data['raws']))
        self.assert_originals_unchanged()

    def test_never_opens_the_old_output_and_does_not_need_original_projects_or_queue(self):
        old=self.fixture.output;hidden=self.parent/'Old output unavailable';old.rename(hidden)
        try:
            data=self.load();self.assertEqual(len(data['raws']),3)
            self.assertIn('Local symbol',str(data['artifacts']))
            self.assertTrue(all(Path(raw['path']).is_relative_to(self.catalog.root) for raw in data['raws']))
        finally:hidden.rename(old)
        self.assert_originals_unchanged()

    def test_remapping_is_copy_only_and_only_exact_proven_paths_are_accepted(self):
        prior=self.api.portable_prior(self.catalog,self.pack,self.version);mapper=prior['remap_csv_row']
        source={'ControllerId':'cpu','ProgramInstanceId':'one','SourceDirectory':str(self.fixture.output/'source/controllers/cpu/programs/one'),
                'SymbolFile':str(self.fixture.output/'source/controllers/cpu/programs/one/SYMBOL_TABLE.asc')}
        before=copy.deepcopy(source);mapped=mapper('STEP7_PROGRAM_INSTANCES.csv',source)
        self.assertEqual(source,before)
        self.assertEqual(Path(mapped['SourceDirectory']),prior['output']/'source/controllers/cpu/programs/one')
        self.assertEqual(Path(mapped['SymbolFile']),prior['output']/'source/controllers/cpu/programs/one/SYMBOL_TABLE.asc')
        for foreign in (str(self.fixture.output)+'-foreign/source/controllers/cpu/programs/one',
                        str(self.fixture.output/'../other/source/controllers/cpu/programs/one'),
                        r'C:\Foreign\source\controllers\cpu\programs\one'):
            with self.subTest(foreign=foreign),self.assertRaises(ValueError):
                mapper('STEP7_PROGRAM_INSTANCES.csv',{**source,'SourceDirectory':foreign})
        with self.assertRaises(ValueError):mapper('BLOCK_EXPORT_STATUS.csv',{'Status':'OK_INDIVIDUAL','File':r'C:\Foreign\FC1.awl'})
        with self.assertRaises(ValueError):
            mapper('STEP7_PROGRAM_INSTANCES.csv',{**source,'SymbolFile':str(self.fixture.output/'source/controllers/drive/programs/two/SYMBOL_TABLE.asc')})

    def reseal_manifest(self,document):
        atomic_json(self.manifest_path,document)
        version=copy.deepcopy(self.version);version['locator']['manifest_sha256']=digest(self.manifest_path)
        with closing(sqlite3.connect(self.catalog.root/'Catalog/library.sqlite')) as db:
            db.execute('UPDATE versions SET locator=? WHERE version_id=?',(json.dumps(version['locator']),version['version_id']));db.commit()
        return version

    def test_duplicate_foreign_or_mismatched_original_member_map_is_rejected(self):
        original=self.manifest_path.read_bytes();document=json.loads(original)
        for mode in ('foreign-prefix','wrong-relative','wrong-pin','duplicate'):
            with self.subTest(mode=mode):
                changed=copy.deepcopy(document);raw=next(r for r in changed['files'] if r['relative_path'].endswith('FC1.awl'))
                if mode=='foreign-prefix':raw['original_member']=r'C:\Foreign\FC1.awl'
                elif mode=='wrong-relative':raw['original_member']=str(self.fixture.output/'foreign.awl')
                elif mode=='wrong-pin':raw['sha256']='0'*64
                else:changed['files'].append(copy.deepcopy(raw))
                version=self.reseal_manifest(changed)
                with self.assertRaises(ValueError):self.api.portable_prior(self.catalog,self.pack,version)
                self.reseal_manifest(document)

    def test_changed_evidence_and_changed_payload_never_reuse_trusted_metadata(self):
        original=self.manifest_path.read_bytes();self.manifest_path.write_text('{}',encoding='utf-8')
        with self.assertRaises(ValueError):self.load()
        self.manifest_path.write_bytes(original)
        prior=self.api.portable_prior(self.catalog,self.pack,self.version)
        hardware=prior['output']/'STEP7_HARDWARE_NETWORK.json';hardware.write_bytes(b'{}')
        data=self.load();self.assertFalse(any(n['kind']=='hardware' for n in data['artifacts'][self.pack['project_pack_id']]))
        self.assertEqual(len(data['raws']),3)
        block=Path(data['raws'][0]['path']);block.write_bytes(b'changed')
        self.assertIn('error',preview_raw(data['raws'][0]))
        self.assert_originals_unchanged()

    def test_failed_block_observation_does_not_require_a_nonexistent_export_file(self):
        prior=self.api.portable_prior(self.catalog,self.pack,self.version)
        diagnostic={'Status':'EXPORT_FAILED','File':str(self.fixture.output/'source/controllers/cpu/programs/one/blocks/FC99.awl')}
        self.assertEqual(prior['remap_csv_row']('BLOCK_EXPORT_STATUS.csv',diagnostic),diagnostic)

    def test_prior_construction_does_not_eagerly_read_program_hardware_or_block_payloads(self):
        from unittest.mock import patch
        from factory_desktop.services import classic_history
        with patch.object(classic_history,'shared_read',wraps=classic_history.shared_read) as reader:
            prior=self.api.portable_prior(self.catalog,self.pack,self.version)
        names=[Path(call.args[0]).name for call in reader.call_args_list]
        self.assertNotIn('STEP7_PROGRAM_INSTANCES.csv',names)
        self.assertNotIn('STEP7_HARDWARE_NETWORK.json',names)
        self.assertFalse(any(name.endswith(('.awl','.asc')) for name in names))
        self.assertEqual(prior['summary']['exported'],3)

    def test_malformed_resealed_members_fail_as_evidence_error(self):
        document=json.loads(self.manifest_path.read_bytes());document['files'][0]={}
        version=self.reseal_manifest(document)
        with self.assertRaises(ValueError):self.api.portable_prior(self.catalog,self.pack,version)


if __name__=='__main__':unittest.main()
