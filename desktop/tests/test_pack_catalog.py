"""Owned metadata catalog, entirely in temporary roots; no native exports."""
import concurrent.futures
from contextlib import closing
import hashlib
import importlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
import uuid
from unittest.mock import patch
from pathlib import Path


class PackCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.parent=Path(self.temp.name);self.root=self.parent/'Engineering'
        try:self.api=importlib.import_module('coordinator.pack_catalog')
        except ModuleNotFoundError:self.fail('Durable independent engineering catalog is not implemented')

    def catalog(self):return self.api.initialise(self.root)

    def project(self,cat,name='KM5',identity=None,**kw):
        return cat.register_project(name,'TIA 17',identity or {'origin_namespace':'test','source_id':str(uuid.uuid4())},**kw)

    def version(self,cat,pid,token='1',**kw):
        args=dict(receipt_sha256=token*64,locator={'kind':'relative','receipt_path':'RAW/export/receipt.json'},
                  exported_at='2026-11-21T12:00:00+00:00',size_bytes=12,
                  integrity='VERIFIED',completeness='UNKNOWN')
        args.update(kw)
        return cat.add_version(pid,**args)

    def test_open_missing_or_foreign_root_does_not_create_files(self):
        with self.assertRaises(ValueError):self.api.Catalog(self.root)
        self.assertFalse(self.root.exists())
        self.root.mkdir();(self.root/'foreign.txt').write_bytes(b'foreign')
        before=list(self.root.rglob('*'))
        with self.assertRaises(ValueError):self.api.Catalog(self.root)
        with self.assertRaises(ValueError):self.api.initialise(self.root)
        self.assertEqual(list(self.root.rglob('*')),before)

    def test_explicit_initialisation_preserves_existing_payload_and_reuses_owned_root(self):
        self.root.mkdir();raw=self.root/'old.xml';raw.write_bytes(b'<original/>')
        cat=self.api.initialise(self.root,allow_existing=True)
        self.assertEqual(raw.read_bytes(),b'<original/>')
        self.assertEqual(self.api.initialise(self.root).library_id,cat.library_id)
        self.assertEqual(self.api.Catalog(self.root).library_id,cat.library_id)
        uuid.UUID(cat.library_id)

    def test_random_project_uuid_persists_and_name_does_not_merge_foreign_sources(self):
        cat=self.catalog();a=self.project(cat);b=self.project(cat)
        self.assertNotEqual(a['project_pack_id'],b['project_pack_id'])
        self.assertEqual(a['display_name'],b['display_name'])
        self.assertEqual(uuid.UUID(a['project_pack_id']).version,4)
        reopened=self.api.Catalog(self.root)
        self.assertEqual({p['project_pack_id'] for p in reopened.list_projects()},
                         {a['project_pack_id'],b['project_pack_id']})

    def test_dedup_only_exact_explicit_identity_environment_and_add_alias_provenance(self):
        cat=self.catalog();identity={'namespace':'verified-receipt-scope','descriptor':'A','source_path':'C:/a'}
        a=self.project(cat,identity=identity,legacy_alias='local_path_1')
        b=self.project(cat,name='Renamed',identity=dict(reversed(list(identity.items()))),legacy_alias='local_path_2')
        self.assertEqual(a['project_pack_id'],b['project_pack_id'])
        self.assertEqual(cat.get_project(a['project_pack_id'])['legacy_aliases'],['local_path_1','local_path_2'])
        self.assertEqual(cat.find_project_by_legacy_alias('local_path_1')['project_pack_id'],a['project_pack_id'])
        self.assertEqual(b['identity_provenance'],'EXPLICIT_REGISTRATION')
        c=cat.register_project('KM5','Classic',identity)
        self.assertNotEqual(c['project_pack_id'],a['project_pack_id'])
        with self.assertRaises(ValueError):self.project(cat,identity={'descriptor':'foreign'},legacy_alias='local_path_1')
        self.assertEqual(len(cat.list_projects()),2)

    def test_supplied_canonical_uuid_cannot_silently_rebind_a_different_identity(self):
        cat=self.catalog();pid=str(uuid.uuid4());a=self.project(cat,identity={'source_id':'a'},project_pack_id=pid)
        self.assertEqual(a['project_pack_id'],pid)
        with self.assertRaises(ValueError):self.project(cat,identity={'source_id':'b'},project_pack_id=pid)
        with self.assertRaises(ValueError):self.project(cat,identity={'source_id':'a'},project_pack_id=str(uuid.uuid4()))
        with self.assertRaises(ValueError):self.project(cat,project_pack_id='local_path_uuid')
        self.assertEqual(len(cat.list_projects()),1)

    def test_multiple_system_membership_deduplicates_links_and_edit_preserves_ids(self):
        cat=self.catalog();a=self.project(cat);b=self.project(cat,'KM63')
        one=cat.create_system('КТС-1',[a['project_pack_id'],b['project_pack_id'],a['project_pack_id']])
        two=cat.create_system('Вентиляция',[a['project_pack_id']])
        self.assertEqual(set(one['member_project_pack_ids']),{a['project_pack_id'],b['project_pack_id']})
        changed=cat.update_system(one['system_id'],'КТС-2',[])
        self.assertEqual(changed['system_id'],one['system_id'])
        self.assertEqual(changed['member_project_pack_ids'],[])
        self.assertEqual(cat.get_system(two['system_id'])['member_project_pack_ids'],[a['project_pack_id']])
        self.assertEqual(len(self.api.Catalog(self.root).list_systems()),2)

    def test_invalid_names_duplicate_names_and_empty_creation_are_explicit_errors(self):
        cat=self.catalog();pid=self.project(cat)['project_pack_id']
        for name in ('','  ','bad/name','bad\\name','a:b','CON','con.txt','nul.any','bad.','bad ','bad\x00','..'):
            with self.subTest(name=name),self.assertRaises(ValueError):cat.create_system(name,[pid])
        with self.assertRaises(ValueError):cat.create_system('empty',[])
        first=cat.create_system('ВЕНТИЛЯЦИЯ',[pid])
        with self.assertRaises(ValueError):cat.create_system('вентиляция',[pid])
        self.assertEqual(cat.update_system(first['system_id'],'вентиляция',[pid])['system_id'],first['system_id'])
        self.assertEqual(len(cat.list_systems()),1)

    def test_foreign_uuid_in_create_or_update_rolls_back_entire_system_and_audit(self):
        cat=self.catalog();pid=self.project(cat)['project_pack_id']
        system=cat.create_system('Original',[pid]);before=cat.list_audit()
        with self.assertRaises(ValueError):cat.update_system(system['system_id'],'New',[pid,str(uuid.uuid4())])
        with self.assertRaises(ValueError):cat.create_system('Broken',[pid,str(uuid.uuid4())])
        self.assertEqual(cat.get_system(system['system_id']),system)
        self.assertEqual(cat.list_audit(),before)

    def test_versions_are_immutable_dedup_receipt_and_primary_change_preserves_history(self):
        cat=self.catalog();pid=self.project(cat)['project_pack_id']
        a=self.version(cat,pid);b=self.version(cat,pid,'2',make_primary=False,size_bytes=30,completeness='PARTIAL')
        self.assertTrue(cat.get_version(a['version_id'])['is_primary'])
        self.assertFalse(cat.get_version(b['version_id'])['is_primary'])
        self.assertEqual(self.version(cat,pid,make_primary=False)['version_id'],a['version_id'])
        cat.set_primary_version(pid,b['version_id'])
        summary=cat.get_project(pid)
        self.assertEqual(summary['primary_version_id'],b['version_id'])
        self.assertEqual(summary['version_count'],2);self.assertEqual(summary['size_bytes'],42)
        self.assertEqual(summary['integrity'],'VERIFIED');self.assertEqual(summary['completeness'],'PARTIAL')
        self.assertEqual(len(cat.list_versions(pid)),2)
        self.assertEqual(self.api.Catalog(self.root).get_project(pid)['primary_version_id'],b['version_id'])

    def test_version_receipt_locator_is_data_not_an_instruction_to_read_raw(self):
        cat=self.catalog();pid=self.project(cat)['project_pack_id']
        v=self.version(cat,pid,locator={'kind':'legacy_receipt','relative_path':'not-present/receipt.json'},metadata={'observed':'fixture'})
        self.assertEqual(cat.get_version(v['version_id'])['metadata'],{'observed':'fixture'})
        self.assertFalse((self.root/'not-present').exists())
        for locator in ({'relative_path':'../outside'},{'relative_path':'C:/outside'}, {'path':'/outside'}, {'path':'a\\..\\outside'}):
            with self.subTest(locator=locator),self.assertRaises(ValueError):self.version(cat,pid,'3',locator=locator)

    def test_version_validation_and_foreign_primary_do_not_mutate_catalog(self):
        cat=self.catalog();a=self.project(cat)['project_pack_id'];b=self.project(cat)['project_pack_id']
        va=self.version(cat,a);vb=self.version(cat,b,'2');before=cat.list_audit()
        with self.assertRaises(ValueError):cat.set_primary_version(a,vb['version_id'])
        for kwargs in (dict(size_bytes=-1),dict(size_bytes=True),dict(receipt_sha256='bad'),
                       dict(exported_at='yesterday'),dict(integrity='COMPLETE'),dict(completeness='VERIFIED')):
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):self.version(cat,a,'3',**kwargs)
        self.assertEqual(cat.list_audit(),before)
        self.assertTrue(cat.get_version(va['version_id'])['is_primary'])

    def test_grouping_operations_never_copy_delete_or_modify_payload_bytes(self):
        cat=self.catalog();raw=self.root/'Project_Packs/KM5/RAW/a.xml';raw.parent.mkdir(parents=True)
        raw.write_bytes(b'<untouched/>');pdf=self.root/'shared.pdf';pdf.write_bytes(b'%PDF-test')
        payload={path.relative_to(self.root).as_posix():hashlib.sha256(path.read_bytes()).hexdigest() for path in (raw,pdf)}
        a=self.project(cat);self.version(cat,a['project_pack_id'])
        system=cat.create_system('My system',[a['project_pack_id']])
        cat.update_system(system['system_id'],'Renamed',[]);cat.delete_system(system['system_id'])
        self.assertEqual(cat.list_systems(),[]);self.assertEqual(len(cat.list_projects()),1)
        self.assertEqual(len(cat.list_versions(a['project_pack_id'])),1)
        self.assertEqual({path.relative_to(self.root).as_posix():hashlib.sha256(path.read_bytes()).hexdigest() for path in (raw,pdf)},payload)
        self.assertEqual(set(p.relative_to(self.root).as_posix() for p in self.root.rglob('*') if p.is_file()),
                         {'.factory-exporter-library.json','Catalog/library.sqlite',*payload})

    def test_relocated_root_keeps_library_uuid_links_and_relative_locators(self):
        cat=self.catalog();a=self.project(cat);v=self.version(cat,a['project_pack_id'])
        system=cat.create_system('System',[a['project_pack_id']]);moved=self.parent/'Moved'
        shutil.move(str(self.root),str(moved));reopened=self.api.Catalog(moved)
        self.assertEqual(reopened.library_id,cat.library_id)
        self.assertEqual(reopened.get_system(system['system_id']),system)
        self.assertEqual(reopened.get_version(v['version_id'])['locator'],v['locator'])
        with self.assertRaises(ValueError):cat.list_projects()
        self.assertFalse(self.root.exists())

    def test_corrupt_marker_foreign_database_and_missing_database_are_not_recreated(self):
        cat=self.catalog();marker=self.root/'.factory-exporter-library.json';db=self.root/'Catalog/library.sqlite'
        original=marker.read_bytes();marker.write_text('[]',encoding='utf-8')
        with self.assertRaises(ValueError):self.api.Catalog(self.root)
        marker.write_bytes(original)
        foreign=self.api.initialise(self.parent/'Other');otherdb=foreign.root/'Catalog/library.sqlite'
        shutil.copy2(otherdb,db)
        with self.assertRaises(ValueError):self.api.Catalog(self.root)
        db.unlink()
        with self.assertRaises(ValueError):self.api.Catalog(self.root)
        self.assertFalse(db.exists())

    def test_corrupt_database_is_rejected_without_changing_its_bytes(self):
        self.catalog();db=self.root/'Catalog/library.sqlite';db.write_bytes(b'foreign/corrupt')
        with self.assertRaises(ValueError):self.api.Catalog(self.root)
        self.assertEqual(db.read_bytes(),b'foreign/corrupt')

    def test_concurrent_workers_use_independent_connections_and_exact_identity_dedup(self):
        cat=self.catalog();identity={'explicit_source_uuid':str(uuid.uuid4())}
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            projects=list(pool.map(lambda _:self.project(cat,identity=identity),range(12)))
        self.assertEqual(len({p['project_pack_id'] for p in projects}),1)
        self.assertEqual(len(cat.list_projects()),1)
        self.assertEqual(len([a for a in cat.list_audit() if a['operation']=='REGISTER_PROJECT']),1)

    def test_sqlite_write_failure_after_system_insert_rolls_back_record_links_and_audit(self):
        cat=self.catalog();pid=self.project(cat)['project_pack_id'];before=cat.list_audit()
        with closing(sqlite3.connect(self.root/'Catalog/library.sqlite')) as db:
            db.execute("CREATE TRIGGER fail_member BEFORE INSERT ON system_members BEGIN SELECT RAISE(ABORT,'controlled-write-failure'); END")
            db.commit()
        with self.assertRaisesRegex(ValueError,'controlled-write-failure'):cat.create_system('Failed',[pid])
        self.assertEqual(cat.list_systems(),[]);self.assertEqual(cat.list_audit(),before)
        with closing(sqlite3.connect(self.root/'Catalog/library.sqlite')) as db:
            db.execute('DROP TRIGGER fail_member')
            db.commit()
        self.assertEqual(cat.create_system('Retry',[pid])['member_project_pack_ids'],[pid])

    def test_marker_publication_failure_does_not_leave_openable_or_replace_foreign_payload(self):
        self.root.mkdir();raw=self.root/'legacy.awl';raw.write_bytes(b'ORIGINAL')
        with patch.object(self.api,'atomic_json',side_effect=OSError('controlled-marker-write-failure')):
            with self.assertRaisesRegex(OSError,'controlled-marker-write-failure'):
                self.api.initialise(self.root,allow_existing=True)
        self.assertEqual(raw.read_bytes(),b'ORIGINAL')
        self.assertFalse((self.root/'Catalog/library.sqlite').exists())
        self.assertFalse((self.root/'.factory-exporter-library.json').exists())
        with self.assertRaises(ValueError):self.api.Catalog(self.root)
        recovered=self.api.initialise(self.root,allow_existing=True)
        self.assertEqual(recovered.list_projects(),[])

    def test_stale_catalog_handle_rejects_another_library_at_same_path(self):
        original=self.catalog();old=self.parent/'Old';self.root.rename(old)
        replacement=self.api.initialise(self.root)
        self.assertNotEqual(original.library_id,replacement.library_id)
        with self.assertRaisesRegex(ValueError,'CATALOG_LIBRARY_CHANGED'):original.list_projects()
        self.assertEqual(replacement.list_projects(),[])

    def test_reparse_root_and_locator_are_rejected_without_target_writes(self):
        target=self.parent/'External';target.mkdir();sentinel=target/'sentinel';sentinel.write_bytes(b'untouched')
        link=self.parent/'Linked'
        def make_link(path):
            try:os.symlink(target,path,target_is_directory=True)
            except OSError as error:
                if os.name!='nt':self.skipTest('Directory symlink unavailable: '+str(error))
                result=subprocess.run(['cmd','/c','mklink','/J',str(path),str(target)],capture_output=True,text=True)
                if result.returncode:self.skipTest('Directory reparse point unavailable: '+result.stdout+result.stderr)
        def remove_link(path):
            if path.is_symlink():path.unlink()
            else:path.rmdir()
        make_link(link)
        try:
            with self.assertRaises(ValueError):self.api.initialise(link,allow_existing=True)
            with self.assertRaises(ValueError):self.api.Catalog(link)
            cat=self.catalog();pid=self.project(cat)['project_pack_id'];inner=self.root/'linked'
            make_link(inner)
            try:
                with self.assertRaises(ValueError):self.version(cat,pid,locator={'relative_path':'linked/sentinel'})
            finally:remove_link(inner)
            self.assertEqual(sentinel.read_bytes(),b'untouched')
            self.assertEqual([p.name for p in target.iterdir()],['sentinel'])
        finally:remove_link(link)

    def test_project_display_label_is_independent_of_windows_system_folder_rules(self):
        cat=self.catalog();name='PLC / Стенд: 你好'
        project=self.project(cat,name)
        self.assertEqual(project['display_name'],name)
        self.assertNotIn(name,[p.name for p in self.root.iterdir()])
        with self.assertRaises(ValueError):cat.create_system(name,[project['project_pack_id']])

    def test_arrivals_stay_unseen_on_read_and_reopen_until_explicit_open(self):
        cat=self.catalog();pid=self.project(cat)['project_pack_id'];version=self.version(cat,pid)
        self.assertFalse(cat.get_project(pid).get('has_new_arrivals',False))
        with cat._connection(True) as db:cat._record_import_arrivals(db,pid,True,[version['version_id']])
        reopened=self.api.Catalog(self.root)
        self.assertTrue(reopened.list_projects()[0].get('new_project'))
        self.assertEqual(reopened.get_project(pid).get('unseen_version_count'),1)
        self.assertTrue(reopened.get_version(version['version_id']).get('is_new'))
        reopened.mark_project_opened(pid)
        self.assertFalse(self.api.Catalog(self.root).get_project(pid)['has_new_arrivals'])
        self.assertFalse(reopened.get_version(version['version_id'])['is_new'])

    def test_old_catalog_reads_and_open_without_arrivals_do_not_create_arrival_schema(self):
        cat=self.catalog();pid=self.project(cat)['project_pack_id']
        self.api.Catalog(self.root).list_projects();cat.mark_project_opened(pid)
        with cat._connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='catalog_arrivals'").fetchone())


if __name__=='__main__':unittest.main()
