"""Accepted historical metadata is discoverable without opening RAW or Siemens."""
import hashlib,json,sqlite3,tempfile,unittest
from pathlib import Path
from coordinator.files import canonical

class PackSourcesTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        (self.root/'state/jobs/receipts').mkdir(parents=True)
        self.db=sqlite3.connect(self.root/'state/jobs/queue.sqlite');self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE jobs(id TEXT,state TEXT,request TEXT,details TEXT,updated TEXT)')
    def add(self,job='j1',name='Line',source_path='C:/Sources/line.ap17',state='PARTIAL',stamp='2026-11-21T01:00:00+00:00'):
        request=dict(source=dict(format='TIA_PORTAL',exact_version='17',path=source_path,display_name=name,descriptor_id=source_path),identity=dict(scope='PROJECT_ONLY'),delivery=dict(destination=str(self.root/'out')))
        receipt=dict(schema='factory-job-receipt-v2',job_id=job,execution_kind='NATIVE',native_verified=True,
            audit=dict(verified=True,kind='NATIVE'),request=request,result=dict(schema='factory-tia-v17-result-v1',files=[dict(path='missing/raw/FB20.xml',bytes=123,sha256='a'*64)]))
        data=canonical(receipt);path=self.root/f'state/jobs/receipts/{job}.json';path.write_bytes(data)
        details=dict(sealed=True,cleanup_proven=True,receipt=dict(path=path.relative_to(self.root).as_posix(),sha256=hashlib.sha256(data).hexdigest()))
        self.db.execute('INSERT INTO jobs VALUES(?,?,?,?,?)',(job,state,json.dumps(request),json.dumps(details),stamp));self.db.commit();return path
    def scan(self):
        from factory_desktop.services.pack_sources import scan_saved_packs
        return scan_saved_packs(self.root,self.root/'out')
    def test_summaries_do_not_read_raw_and_unknown_coverage_is_not_complete(self):
        self.add(state='SUCCEEDED');result=self.scan()
        self.assertEqual(len(result['projects']),1)
        p=result['projects'][0];self.assertEqual(p['display_name'],'Line');self.assertEqual(p['versions'][0]['size_bytes'],123)
        self.assertEqual(p['versions'][0]['completeness'],'UNKNOWN')
        self.assertEqual(result['raw_bytes_read'],0)
    def test_multiple_versions_preserve_stable_anchor_and_same_names_are_separate(self):
        self.add();first=self.scan()['projects'][0]
        self.add('j2',stamp='2026-11-21T02:00:00+00:00');self.add('j3',source_path='C:/Different/line.ap17')
        projects=self.scan()['projects'];self.assertEqual(len(projects),2)
        p=next(x for x in projects if len(x['versions'])==2)
        self.assertEqual(p['project_pack_id'],first['project_pack_id'])
        self.assertEqual(p['source_identity']['anchor_receipt_sha256'],first['source_identity']['anchor_receipt_sha256'])
    def test_changed_receipt_cannot_be_admitted_and_other_versions_remain(self):
        path=self.add();self.add('j2',source_path='C:/Other/line.ap17');path.write_text('{}',encoding='utf-8')
        result=self.scan();self.assertEqual(len(result['projects']),1);self.assertEqual(len(result['warnings']),1)
    def test_discovery_never_creates_root_or_mutates_queue(self):
        self.add();before=self.db.iterdump();before='\n'.join(before)
        self.scan();self.assertFalse((self.root/'out').exists());self.assertEqual('\n'.join(self.db.iterdump()),before)
    def test_foreign_destination_does_not_join_selected_library(self):
        self.add()
        from factory_desktop.services.pack_sources import scan_saved_packs
        self.assertEqual(scan_saved_packs(self.root,self.root/'other')['projects'],[])
    def test_classic_starter_pairing_counts_distinct_packs_at_each_path(self):
        from factory_desktop.services.pack_sources import find_classic_starter_pairs

        def pack(pid, environment, path):
            return dict(project_pack_id=pid, environment=environment, versions=[
                dict(metadata=dict(legacy_source=dict(path=str(self.root/path)))),
            ])

        for duplicate_environment in ('STEP7_CLASSIC', 'STARTER'):
            with self.subTest(environment=duplicate_environment):
                classic = pack('classic', 'STEP7_CLASSIC', 'Shared.s7p')
                starter = pack('starter', 'STARTER', 'SHARED.S7P')
                pair = [classic, starter]
                duplicate = pack('distinct', duplicate_environment, 'Shared.s7p')
                other_pair = [
                    pack('other-classic', 'STEP7_CLASSIC', 'Other.s7p'),
                    pack('other-starter', 'STARTER', 'Other.s7p'),
                ]
                result = find_classic_starter_pairs([*pair, classic, *other_pair])
                self.assertEqual(len(result['pairs']), 2)
                self.assertEqual(result['ambiguous'], [])

                result = find_classic_starter_pairs([*pair, duplicate, *other_pair])
                self.assertEqual([p['member_project_pack_ids'] for p in result['pairs']],
                                 [['other-classic', 'other-starter']])
                self.assertEqual(len(result['ambiguous']), 1)
                candidate = result['ambiguous'][0]
                self.assertEqual(candidate['reason'], 'MULTIPLE_CLASSIC_OR_STARTER_PROJECTS_AT_SAME_S7P')
                self.assertEqual(candidate['member_project_pack_ids'], ['classic', 'distinct', 'starter'])

    def test_registration_reopen_reveals_new_versions_without_changing_primary(self):
        from coordinator.pack_catalog import initialise,Catalog
        from factory_desktop.services.pack_sources import register_saved_packs,merge_saved_catalog
        self.add();catalog=initialise(self.root/'out');register_saved_packs(catalog,self.scan())
        original=catalog.list_projects()[0];self.add('j2',stamp='2026-11-21T02:00:00+00:00')
        merged=merge_saved_catalog(Catalog(self.root/'out'),self.scan())
        self.assertEqual(len(merged['projects'][0]['versions']),2)
        register_saved_packs(catalog,merged);register_saved_packs(catalog,merged)
        current=catalog.list_projects()[0]
        self.assertEqual(current['project_pack_id'],original['project_pack_id'])
        self.assertEqual(current['primary_version_id'],original['primary_version_id'])
        self.assertEqual(len(catalog.list_versions(current['project_pack_id'])),2)

if __name__=='__main__':unittest.main()
