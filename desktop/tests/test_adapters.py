"""Adapter regressions: wrong trust/identity, unstable reads, and merged occurrences."""
from contextlib import closing
import csv
import hashlib
import importlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

try:
    factory = importlib.import_module('factory_desktop.adapters.factory')
except ImportError:
    factory = None


class AdapterAvailability(unittest.TestCase):
    def test_readonly_factory_adapter_exists(self):
        self.assertIsNotNone(factory, 'The pinned read-only adapter is not implemented')


@unittest.skipIf(factory is None, 'implementation not available in RED phase')
class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='fe-adapter-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.release = self.root / 'CF1' / 'release12'
        self.release.mkdir(parents=True)
        discovery = self.root / 'Factory_Physical_Discovery_093'
        discovery.mkdir()
        self.descriptors = discovery / 'PROJECTS.csv'
        self.write_csv(self.descriptors, [
            {'ProjectKey':'project-one','ProjectName':'Shared','ProjectPath':r'C:\factory\one.s7p','ProjectType':'STEP7_CLASSIC','Extension':'.s7p','AssetDisplay':'Guessed machine'},
            {'ProjectKey':'project-unknown','ProjectName':'Unknown','ProjectPath':r'C:\factory\unknown.hmi','ProjectType':'WINCC_FLEXIBLE','Extension':'.hmi','AssetDisplay':'Guessed machine'},
        ])
        provenance = self.release / 'tia' / 'provenance'
        provenance.mkdir(parents=True)
        self.write_csv(provenance / 'registry.csv', [{'AssetUuid':'asset-one','DisplayName':'Reviewed machine','Status':'ACTIVE','Shop':'Workshop'}])
        self.write_csv(provenance / 'bindings.csv', [{'ProjectKey':'project-one','ProjectPath':r'C:\factory\one.s7p','AssetUuid':'asset-one','BindingStatus':'REVIEWED'}])
        db = self.release / 'view.sqlite'
        with closing(sqlite3.connect(db)) as con, con:
            con.execute('CREATE TABLE objects(object_id TEXT PRIMARY KEY,asset_uuid TEXT,format TEXT,owner TEXT,software TEXT,occurrence TEXT,project TEXT,name TEXT,kind TEXT,number TEXT,raw_id TEXT,text TEXT,data TEXT)')
            for i in (1,2):
                con.execute('INSERT INTO objects VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)', (f'obj-{i}','asset-one','STEP7_CLASSIC',f'cpu-{i}',f'sw-{i}',f'occ-{i}','project-one','DB1','DB','1','source-one','text',json.dumps({'object_id':f'obj-{i}','owner_id':f'cpu-{i}'})))
        revision = self.release / 'step7' / 'asset-one' / 'revisions' / 'rev-one'
        revision.mkdir(parents=True)
        (revision / 'manifest.json').write_text(json.dumps({'schema_version':4,'revision_id':'rev-one'}), encoding='utf-8')
        data = b'ORIGINAL RAW\r\n'
        raw_sha = hashlib.sha256(data).hexdigest()
        raw = self.release / 'step7' / 'source_objects' / raw_sha[:2] / raw_sha
        raw.parent.mkdir(parents=True)
        raw.write_bytes(data)
        index = revision / 'index.sqlite'
        with closing(sqlite3.connect(index)) as con, con:
            con.execute('CREATE TABLE sources(source_key TEXT,project_key TEXT,relative_path TEXT,sha256 TEXT,bytes INTEGER,object_locator TEXT,original_locator TEXT,row_json TEXT)')
            con.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?)', ('source-one','project-one','blocks/DB1.awl',raw_sha,len(data),f'source_objects/{raw_sha[:2]}/{raw_sha}','canonical/DB1.awl','{}'))
        files = {}
        for file in [revision/'manifest.json', index, raw]:
            files[file.relative_to(self.release/'step7').as_posix()]={'sha256':self.sha(file),'size':file.stat().st_size}
        self.catalog = {'schema':'cross-format-consumer-v1','consumer_version':'0.2.0-staging1','production_activation':False,'index_sha256':self.sha(db),'reviewed_hashes':{'registry':self.sha(provenance/'registry.csv'),'bindings':self.sha(provenance/'bindings.csv')},'backend_files':{'step7':files,'tia':{}},'assets':[{'asset_uuid':'asset-one','canonical_name':'Reviewed machine','engineering_format':'STEP7_CLASSIC','root':'step7','revision':'rev-one','controllers':[],'software_instances':[],'block_count':2,'known_sources':1,'projects':[{'project_key':'project-one','project_path':r'C:\factory\one.s7p'}],'occurrences':[{'occurrence_id':'occ-1','project_key':'project-one'},{'occurrence_id':'occ-2','project_key':'project-one'}],'coverage':{'status':'PARTIAL','complete':False,'gaps':['KNOWN_GAP']}}]}
        catalog_path = self.release/'CATALOG.json'
        catalog_path.write_text(json.dumps(self.catalog), encoding='utf-8')
        self.seal = self.sha(catalog_path)
        (self.release/'COMMIT.json').write_text(json.dumps({'schema':'cross-format-consumer-v1','catalog_sha256':self.seal}),encoding='utf-8')

    @staticmethod
    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    @staticmethod
    def write_csv(path, rows):
        fields = list(dict.fromkeys(k for row in rows for k in row))
        with path.open('w',encoding='utf-8',newline='') as stream:
            writer=csv.DictWriter(stream,fields);writer.writeheader();writer.writerows(rows)

    def load(self, **kwargs):
        return factory.load_snapshot(self.root, trusted_catalog_sha256=self.seal, descriptor_sha256=self.sha(self.descriptors), **kwargs)

    def test_unreviewed_folder_name_does_not_grant_physical_identity(self):
        snapshot=self.load()
        unknown=next(p for p in snapshot['projects'] if p['id']=='project-unknown')
        self.assertEqual((unknown['asset_uuid'],unknown['machine'],unknown['identity_status']), ('','UNKNOWN','UNKNOWN'))
        reviewed=next(p for p in snapshot['projects'] if p['id']=='project-one')
        self.assertEqual(reviewed['machine'],'Reviewed machine')
        self.assertEqual((reviewed.get('raw_count'), reviewed.get('object_count'), reviewed.get('source_state')), (2,2,'MISSING'))

    def test_lazy_objects_preserve_same_name_in_distinct_owner_occurrences(self):
        rows=factory.load_project_objects('project-one',self.root,trusted_catalog_sha256=self.seal,descriptor_sha256=self.sha(self.descriptors))
        self.assertEqual({(r['id'],r['owner'],r['occurrence_id']) for r in rows},{('obj-1','cpu-1','occ-1'),('obj-2','cpu-2','occ-2')})
        self.assertTrue(all('objects' not in p for p in self.load()['projects']))

    def test_raw_mapping_keeps_both_owner_occurrences_and_exact_bytes(self):
        raws=self.load()['raws']
        self.assertEqual(len(raws),2)
        self.assertEqual({r['owner'] for r in raws},{'cpu-1','cpu-2'})
        self.assertEqual(len({r['id'] for r in raws}),2)
        self.assertEqual({Path(r['path']).read_bytes() for r in raws},{b'ORIGINAL RAW\r\n'})
        self.assertTrue(all(r['source_hash']=='' and r['trust']=='ACCEPTED_SEALED' for r in raws))

    def test_changed_catalog_is_rejected_and_previous_snapshot_is_retained(self):
        previous=self.load()
        (self.release/'CATALOG.json').write_text('{}',encoding='utf-8')
        with self.assertRaises(factory.SnapshotError):self.load()
        retained=self.load(previous=previous)
        self.assertEqual(retained['projects'],previous['projects'])
        self.assertTrue(retained['stale'])
        self.assertEqual(retained['errors'][-1]['code'],'SNAPSHOT_REJECTED')

    def test_changed_index_fails_audit_instead_of_resealing(self):
        self.load()
        with closing(sqlite3.connect(self.release/'view.sqlite')) as con, con:
            con.execute("UPDATE objects SET name='replaced'")
        with self.assertRaises(factory.SnapshotError):self.load(audit=True)

    def test_readonly_connection_cannot_write_or_create_database(self):
        with factory.readonly_connection(self.release/'view.sqlite') as con:
            with self.assertRaises(sqlite3.OperationalError):con.execute('DELETE FROM objects')
        missing=self.root/'missing.sqlite'
        with self.assertRaises((factory.SnapshotError,sqlite3.OperationalError)): 
            with factory.readonly_connection(missing): pass
        self.assertFalse(missing.exists())

    def test_stable_read_detects_concurrent_replacement(self):
        with patch.object(factory,'_signature',side_effect=[(1,2,3,4),(9,2,3,4)]):
            with self.assertRaises(factory.SnapshotError):factory.stable_read_bytes(self.descriptors)

    def test_statistics_use_actual_rows_and_never_count_partial_as_complete(self):
        stats=self.load()['statistics']
        self.assertEqual(stats['total_projects'],2)
        self.assertEqual(stats['projects_with_raw'],1)
        self.assertEqual(stats['projects_without_raw'],1)
        self.assertEqual(stats['unique_raw_files'],1)
        self.assertEqual(stats['complete_projects'],0)
        self.assertEqual(stats['unknown_identity'],1)
        self.assertEqual(stats['reviewed_physical_machines'],1)
        self.assertEqual(stats['not_attempted_projects'],'UNKNOWN')



@unittest.skipIf(factory is None or not (Path(__file__).resolve().parents[2] / 'CF1/release12/CATALOG.json').exists(), 'real accepted release not present')
class RealDataIntegration(unittest.TestCase):
    def test_pinned_snapshot_includes_all_descriptors_and_native_hmi_language(self):
        snapshot = factory.load_snapshot(Path(__file__).resolve().parents[2], audit=True)
        core_raws=[r for r in snapshot['raws'] if r['metadata'].get('source_release')=='CF1']
        self.assertGreaterEqual(len(snapshot['projects']),247)
        self.assertEqual(len(core_raws),2510)
        self.assertGreaterEqual(snapshot['statistics']['unique_raw_files'], 2024)
        self.assertGreaterEqual(snapshot['statistics']['total_objects'], 65672)
        vs38 = next(p for p in snapshot['projects'] if p['id']=='354669b54bb0bdab')
        self.assertIn('HMI_RT_1', {h['name'] for h in vs38['hmi']})
        self.assertTrue(any(r['language']=='LAD_CLASSIC' for r in snapshot['raws']))
        self.assertEqual(sum(e.get('code')=='NATIVE_EXPORT_FAILED' and e.get('source')=='CF1' for e in snapshot['errors']),3)
        self.assertGreaterEqual(sum(p['identity_status']=='UNKNOWN' for p in snapshot['projects']), 5)
        vs46=next(p for p in snapshot['projects'] if p['id']=='0f2e11c430a5aa2a')
        self.assertEqual(sum(r['project_id']==vs46['id'] for r in core_raws),8)
        self.assertEqual(vs46['raw_count'],sum(r['project_id']==vs46['id'] for r in snapshot['raws']))
        self.assertEqual(vs46['object_count'],vs46['metadata']['object_count'])

@unittest.skipIf(factory is None, 'adapter unavailable')
class SupplementMergeTests(unittest.TestCase):
    def test_exact_path_merges_display_project_but_preserves_proof_namespaces(self):
        primary = {'id':'historic-key','name':'Same name','path':r'C:\factory\one.ap17','source_manifest':'primary-seal','owners':[{'id':'cpu-a'}],'metadata':{'accepted':True,'source_release':'CF1'}}
        secondary = {'id':'descriptor-id','name':'Same name','path':r'C:\factory\ONE.ap17','source_manifest':'secondary-seal','owners':[{'id':'cpu-b'}],'metadata':{'accepted':True,'source_release':'BULK1_ACCEPTED_20261024','evidence_status':'verified'}}
        snapshot={'projects':[primary], 'raws':[{'id':'cf1-raw','project_id':'historic-key'}], 'errors':[], 'sources':[], 'warnings':[]}
        supplement={'projects':[secondary], 'raws':[{'id':'bulk-raw','project_id':'descriptor-id','metadata':{'source_release':'BULK1_ACCEPTED_20261024'}}], 'errors':[{'project_id':'descriptor-id','code':'NATIVE_FAIL'}], 'sources':[], 'warnings':[]}
        factory._merge_supplement(snapshot,supplement)
        self.assertEqual(len(snapshot['projects']),1)
        self.assertEqual(primary['source_manifest'],'primary-seal')
        self.assertEqual(primary['owners'],[{'id':'cpu-a'}])
        self.assertEqual(primary['metadata']['accepted_snapshots'][0]['source_manifest'],'secondary-seal')
        self.assertEqual(snapshot['raws'][1]['project_id'],'historic-key')
        self.assertEqual(snapshot['raws'][1]['metadata']['original_project_id'],'descriptor-id')
        self.assertEqual(snapshot['errors'][0]['project_id'],'historic-key')

    def test_same_name_different_source_is_never_merged(self):
        snapshot={'projects':[{'id':'one','name':'Same','path':r'C:\one.ap17','metadata':{}}], 'raws':[], 'errors':[], 'sources':[], 'warnings':[]}
        supplement={'projects':[{'id':'two','name':'Same','path':r'C:\two.ap17','metadata':{}}], 'raws':[], 'errors':[], 'sources':[], 'warnings':[]}
        factory._merge_supplement(snapshot,supplement)
        self.assertEqual([p['id'] for p in snapshot['projects']],['one','two'])

@unittest.skipIf(factory is None or not (Path(__file__).resolve().parents[2] / 'KT4_BULK_20261024T123904Z').exists(), 'accepted Bulk1 source unavailable')
class Bulk1MergedIntegration(unittest.TestCase):
    def test_sealed_supplement_includes_non_tia_sources_and_unbound_trust(self):
        snapshot=factory.load_snapshot(Path(__file__).resolve().parents[2])
        self.assertTrue(any(p['format']=='ZELIO_SOFT2' for p in snapshot['projects']))
        bulk=[r for r in snapshot['raws'] if r['metadata'].get('source_release')=='BULK1_ACCEPTED_20261024']
        self.assertEqual(len(bulk),17943)
        self.assertEqual(sum(not r['project_id'] and r['trust']=='MIXED_TRUST_UNVERIFIED' for r in bulk),13242)
        self.assertEqual(sum(bool(r['project_id']) for r in bulk),4701)
        self.assertEqual(snapshot['statistics']['closed_supported_queues'],31)
        self.assertEqual(snapshot['statistics']['not_attempted_projects'],45)
        self.assertEqual(snapshot['statistics']['parent_content_members'],71045)
        rows=factory.load_project_objects('37cd2ce5337e3e07',Path(__file__).resolve().parents[2],limit=10)
        self.assertEqual(len(rows),10)
        self.assertTrue(all(row['metadata'].get('source_release')=='BULK1_ACCEPTED_20261024' for row in rows))
if __name__=='__main__':unittest.main()
