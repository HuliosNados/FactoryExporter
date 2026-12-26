"""Receipt mismatch and historical folder reuse; no user data or Siemens."""
import hashlib,json,sqlite3,tempfile,unittest
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from coordinator.files import canonical,digest
from coordinator.pack_catalog import initialise
from factory_desktop.services.pack_workspace import classic_path_map
from factory_desktop.services.pack_sources import scan_saved_packs,merge_saved_catalog,register_saved_packs
from factory_desktop.services.pack_payloads import index_objects


class ClassicMarkerTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.destination=self.root/'original';self.output=self.destination/'assets/job';self.output.mkdir(parents=True)
        self.marker=self.output/'STEP7_EXPORT_COMPLETE.json';self.marker.write_bytes(b'{"RunId":"historical"}')
        self.workspace=self.root/'workspace';self.queue=self.workspace/'state/jobs/queue.sqlite';self.queue.parent.mkdir(parents=True)
        self.cat=initialise(self.root/'library');self.target=self.cat.root/'assets/job';self.target.mkdir(parents=True)
        self.copy=self.target/self.marker.name;self.copy.write_bytes(self.marker.read_bytes())
        self.request={'source':{'format':'STEP7_CLASSIC','path':'C:/Factory/Test.s7p','display_name':'Machine'},'delivery':{'destination':str(self.destination)},'identity':{'scope':'PROJECT_ONLY'}}
        self.receipt={'schema':'factory-job-receipt-v2','job_id':'old-job','execution_kind':'NATIVE','audit':{'verified':True,'kind':'NATIVE'},'request':self.request,'result':{'schema':'factory-classic-legacy-result-v1','output_path':str(self.output),'raw_files':[{'path':str(self.marker),'sha256':digest(self.marker),'bytes':self.marker.stat().st_size}]}}
        data=canonical(self.receipt);self.pin=hashlib.sha256(data).hexdigest();self.receipt_path=self.workspace/'state/jobs/receipt.json';self.receipt_path.write_bytes(data)
        with closing(sqlite3.connect(self.queue)) as db, db:
            db.execute('CREATE TABLE jobs(id TEXT,state TEXT,request TEXT,details TEXT,updated TEXT)')
            db.execute('INSERT INTO jobs VALUES (?,?,?,?,?)',('old-job','PARTIAL',json.dumps(self.request),json.dumps({'sealed':True,'cleanup_proven':True,'receipt':{'sha256':self.pin,'path':'state/jobs/receipt.json'}}),'2026-11-21T00:00:00Z'))
    def probe(self):return scan_saved_packs(self.workspace,self.destination,marker_library=self.cat.root)
    def version(self):return self.probe()['projects'][0]['versions'][0]
    def test_match_is_not_full_integrity(self):
        status=self.version()['raw_marker'];self.assertEqual(status['state'],'MATCH');self.assertIn('остальные RAW-файлы не проверены',status['reason'])
    def test_copy_missing_marker_does_not_fallback_to_original(self):
        self.copy.unlink()
        with self.assertRaisesRegex(FileNotFoundError,'Маркер завершения RAW отсутствует'):classic_path_map(self.cat.root,self.receipt)
        self.assertEqual(self.version()['raw_marker']['state'],'MISSING')
    def test_original_same_path_requires_exact_marker(self):
        self.marker.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'Маркер завершения RAW изменился'):classic_path_map(self.destination,self.receipt)
    def test_absent_copy_can_read_confirmed_original(self):
        self.copy.unlink();self.target.rmdir();self.assertIsNone(classic_path_map(self.cat.root,self.receipt))
        self.marker.write_bytes(b'changed')
        with self.assertRaises(ValueError):classic_path_map(self.cat.root,self.receipt)
    def test_missing_or_duplicate_pins_fail_closed(self):
        for pins in ([],self.receipt['result']['raw_files']*2):
            receipt=dict(self.receipt,result=dict(self.receipt['result'],raw_files=pins))
            with self.assertRaisesRegex(ValueError,'однозначный маркер'):classic_path_map(self.cat.root,receipt)
    def test_failed_version_stays_visible_and_registration_is_not_resealed(self):
        scan=self.probe();register_saved_packs(self.cat,scan)
        self.copy.write_bytes(b'changed');before=digest(self.receipt_path)
        merged=merge_saved_catalog(self.cat,self.probe());v=merged['projects'][0]['versions'][0]
        self.assertEqual(v['raw_marker']['state'],'FAILED');self.assertEqual(v['receipt_sha256'],self.pin)
        self.assertNotIn('raw_marker',self.cat.get_version(v['version_id']));self.assertEqual(digest(self.receipt_path),before)
        self.copy.write_bytes(self.marker.read_bytes());self.assertEqual(merge_saved_catalog(self.cat,self.probe())['projects'][0]['versions'][0]['raw_marker']['state'],'MATCH')
    def test_duplicate_pin_using_alternate_path_spelling_rejected(self):
        # On Windows tempfile may supply the short 8.3 spelling. The resolved
        # path must not let a second pin disguise an ambiguous receipt.
        canonical_pin=dict(self.receipt['result']['raw_files'][0],path=str(self.marker.resolve()))
        receipt=dict(self.receipt,result=dict(self.receipt['result'],raw_files=[self.receipt['result']['raw_files'][0],canonical_pin]))
        with self.assertRaisesRegex(ValueError,'однозначный маркер'):classic_path_map(self.cat.root,receipt)
    def test_other_completion_marker_is_not_the_expected_pin(self):
        other=self.destination/'other'/self.marker.name
        other.parent.mkdir();other.write_bytes(self.marker.read_bytes())
        different_pin=dict(self.receipt['result']['raw_files'][0],path=str(other))
        receipt=dict(self.receipt,result=dict(self.receipt['result'],raw_files=[different_pin]))
        with self.assertRaisesRegex(ValueError,'однозначный маркер'):classic_path_map(self.cat.root,receipt)
    def test_normal_discovery_remains_receipt_only(self):
        with patch('factory_desktop.services.pack_workspace.classic_path_map',side_effect=AssertionError('unexpected marker IO')):
            v=scan_saved_packs(self.workspace,self.destination)['projects'][0]['versions'][0]
        self.assertEqual(v['raw_marker'],{})


class NonTextIndexTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.cat=initialise(self.root/'library');self.pid=self.cat.register_project('PLC','TIA_PORTAL',{'fixture':'binary'})['project_pack_id']
        self.version=self.cat.add_version(self.pid,'a'*64,{'kind':'portable_bundle'},'2026-11-21T00:00:00Z',5,'VERIFIED','UNKNOWN')
        self.choice=[{'project_pack_id':self.pid,'version_id':self.version['version_id']}]
        self.raw=self.root/'logic.xml';self.raw.write_bytes(b'<X/>');self.binary=self.root/'native.dat';self.binary.write_bytes(b'12345')
        self.refs=[dict(source=p,relative_path=p.name,bytes=p.stat().st_size,sha256=digest(p)) for p in [self.raw,self.binary]]
    def objects(self):
        with patch('factory_desktop.services.pack_payloads.resolve_payloads',return_value=iter(self.refs)):
            return list(index_objects(self.cat,self.choice,self.root))
    def test_verified_non_text_member_is_not_indexed(self):self.assertEqual(len(self.objects()),1)
    def test_changed_non_text_member_rejected(self):
        self.binary.write_bytes(b'54321')
        with self.assertRaisesRegex(ValueError,'RAW изменился.*native.dat'):self.objects()
    def test_missing_non_text_member_rejected(self):
        self.binary.unlink()
        with self.assertRaises(OSError):self.objects()
