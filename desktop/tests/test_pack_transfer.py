"""Portable ZIP protocol exercised only with temporary libraries and payloads."""
from contextlib import closing
import hashlib
import importlib
import json
import sqlite3
import tempfile
import unittest
import uuid
import zipfile
import warnings
from pathlib import Path

from coordinator.pack_catalog import initialise
from coordinator.files import canonical


class PackTransferTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.source=initialise(self.root/'Source');self.target=initialise(self.root/'Target')
        try:self.api=importlib.import_module('coordinator.pack_transfer')
        except ModuleNotFoundError:self.fail('Checked portable pack transfer not implemented')
        self.project=self.source.register_project('KM5','TIA 17',{'explicit_uuid':str(uuid.uuid4())})
        self.payload={};self.old=self.add_source_version('old');self.new=self.add_source_version('new')
        self.archive=self.root/'Перенос 你好.zip'

    def add_source_version(self,text,project=None):
        project=project or self.project;path=self.root/(str(uuid.uuid4())+'.xml');path.write_text(text,encoding='utf-8')
        sha=hashlib.sha256(path.read_bytes()).hexdigest()
        version=self.source.add_version(project['project_pack_id'],sha,{'kind':'fixture'},
             '2026-11-21T12:00:00Z',path.stat().st_size,'VERIFIED','PARTIAL')
        self.payload[version['version_id']]=[dict(relative_path='PLC/FB20.xml',source=path,sha256=sha,bytes=path.stat().st_size)]
        return version

    def export(self,**kw):
        return self.api.export_packs(self.source,self.archive,[self.project['project_pack_id']],resolver=lambda v:self.payload[v['version_id']],**kw)

    def test_reviewed_archive_pin_rejects_valid_replacement_before_any_write(self):
        self.export();pin=self.api.inspect_archive(self.archive)['archive_sha256']
        self.archive.unlink();self.export(version_ids='all')
        before=self.target.list_audit()
        with self.assertRaisesRegex(ValueError,'TRANSFER_ARCHIVE_CHANGED_SINCE_REVIEW'):
            self.api.import_packs(self.target,self.archive,expected_archive_sha256=pin)
        self.assertEqual(self.target.list_projects(),[]);self.assertEqual(self.target.list_audit(),before)

    def test_progress_accumulates_all_versions_within_one_project(self):
        events=[];self.export(version_ids='all',progress=lambda **event:events.append(event))
        exported=[event for event in events if event['stage']=='EXPORT'];total=sum(ref['bytes'] for refs in self.payload.values() for ref in refs)
        self.assertEqual({event['current_total_bytes'] for event in exported},{total})
        self.assertEqual(exported[-1]['current_bytes'],total);self.assertEqual(exported[-1]['overall_done'],1)
        events=[];self.api.import_packs(self.target,self.archive,progress=lambda **event:events.append(event))
        copied=[event for event in events if event['stage']=='COPY']
        self.assertEqual({event['current_total_bytes'] for event in copied},{total});self.assertEqual(copied[-1]['current_bytes'],total)
        self.assertEqual([event['current_bytes'] for event in copied],sorted(event['current_bytes'] for event in copied))

    def test_export_primary_default_all_history_explicit_and_self_contained_import(self):
        self.export();inspection=self.api.inspect_archive(self.archive)
        self.assertTrue(inspection['verified']);manifest=inspection['manifest']
        self.assertEqual(len(manifest['projects'][0]['versions']),1)
        self.assertEqual(manifest['projects'][0]['versions'][0]['version_id'],self.new['version_id'])
        self.assertFalse(manifest['indexes_included'])
        report=self.api.import_packs(self.target,self.archive)
        self.assertEqual(report['imported_projects'],1);self.assertEqual(report['errors'],[])
        project=self.target.get_project(self.project['project_pack_id']);self.assertEqual(project['version_count'],1)
        imported=self.target.list_versions(project['project_pack_id'])[0]
        self.assertEqual(imported['locator']['kind'],'portable_bundle')
        local=self.target.root/imported['locator']['manifest_path'];local_doc=json.loads(local.read_text())
        payload=local.parent/local_doc['files'][0]['path']
        self.assertEqual(payload.read_text(),'new')
        self.assertTrue(self.target.get_version(imported['version_id'])['is_primary'])

    def test_all_history_reexport_needs_no_original_resolver(self):
        self.export(version_ids='all');self.api.import_packs(self.target,self.archive)
        self.assertEqual(self.target.get_project(self.project['project_pack_id'])['version_count'],2)
        second=self.root/'again.zip'
        self.api.export_packs(self.target,second,[self.project['project_pack_id']],version_ids='all')
        self.assertEqual(len(self.api.inspect_archive(second)['manifest']['projects'][0]['versions']),2)

    def test_history_preserves_primary_replace_is_non_destructive_and_retry_idempotent(self):
        self.export(version_ids=[self.old['version_id']]);self.api.import_packs(self.target,self.archive)
        pid=self.project['project_pack_id'];old_id=self.target.list_versions(pid)[0]['version_id']
        self.target.set_primary_version(pid,old_id)
        self.archive=self.root/'new.zip';self.export()
        self.api.import_packs(self.target,self.archive,policy='history')
        self.assertEqual(self.target.get_project(pid)['primary_version_id'],old_id)
        self.api.import_packs(self.target,self.archive,policy='replace_primary')
        self.assertNotEqual(self.target.get_project(pid)['primary_version_id'],old_id)
        self.assertEqual(self.target.get_project(pid)['version_count'],2)
        again=self.api.import_packs(self.target,self.archive,policy='replace_primary')
        self.assertEqual(again['added_versions'],0)
        self.assertEqual(self.target.get_project(pid)['version_count'],2)

    def test_skip_and_separate_never_merge_display_name_or_overwrite_project_identity(self):
        self.export();self.api.import_packs(self.target,self.archive)
        original=self.target.get_project(self.project['project_pack_id'])
        self.assertEqual(self.api.import_packs(self.target,self.archive)['skipped_projects'],1)
        separate=self.api.import_packs(self.target,self.archive,policy='separate')
        self.assertEqual(separate['imported_projects'],1)
        projects=self.target.list_projects();self.assertEqual(len(projects),2)
        self.assertEqual(len({p['project_pack_id'] for p in projects}),2)
        self.assertEqual([p['display_name'] for p in projects],['KM5','KM5'])
        self.api.import_packs(self.target,self.archive,policy='separate');self.assertEqual(len(self.target.list_projects()),2)
        self.assertEqual(self.target.get_project(original['project_pack_id'])['source_identity'],original['source_identity'])

    def test_same_name_foreign_uuid_is_separate_and_same_uuid_foreign_identity_errors(self):
        self.target.register_project('KM5','TIA 17',{'source':'foreign'})
        self.export();self.api.import_packs(self.target,self.archive);self.assertEqual(len(self.target.list_projects()),2)
        other=initialise(self.root/'Other');other.register_project('KM5','TIA 17',{'source':'wrong'},project_pack_id=self.project['project_pack_id'])
        report=self.api.import_packs(other,self.archive,policy='history')
        self.assertEqual(len(report['errors']),1);self.assertEqual(other.list_versions(self.project['project_pack_id']),[])

    def test_system_export_expands_members_and_import_keeps_membership(self):
        system=self.source.create_system('КТС-1',[self.project['project_pack_id']])
        self.api.export_packs(self.source,self.archive,[],system_ids=[system['system_id']],resolver=lambda v:self.payload[v['version_id']])
        self.api.import_packs(self.target,self.archive)
        self.assertEqual(self.target.list_systems()[0]['member_project_pack_ids'],[self.project['project_pack_id']])

    def test_export_refuses_existing_archive_and_changed_source_without_overwriting(self):
        self.archive.write_bytes(b'existing')
        with self.assertRaises((ValueError,OSError)):self.export()
        self.assertEqual(self.archive.read_bytes(),b'existing');self.archive.unlink()
        self.payload[self.new['version_id']][0]['source'].write_bytes(b'tampered')
        with self.assertRaises(ValueError):self.export()
        self.assertFalse(self.archive.exists())

    def mutate(self,mutation):
        self.export();replacement=self.root/'bad.zip'
        with zipfile.ZipFile(self.archive) as src,zipfile.ZipFile(replacement,'w') as dst:
            members=[(info,src.read(info)) for info in src.infolist()]
            mutation(members)
            with warnings.catch_warnings():
                warnings.simplefilter('ignore',UserWarning)
                for info,data in members:dst.writestr(info,data)
        return replacement

    def test_hash_mismatch_unknown_members_traversal_duplicate_and_case_collision_rejected(self):
        def alter_payload(items):
            for index,(info,data) in enumerate(items):
                if info.filename!='TRANSFER_MANIFEST.json':items[index]=(info,b'broken');break
        cases=[alter_payload,lambda items:items.append(('extra.txt',b'extra')),
               lambda items:items.append(('../outside',b'bad')),
               lambda items:items.append(items[0]),
               lambda items:items.append(('transfer_manifest.JSON',items[0][1]))]
        for mutate in cases:
            with self.subTest(mutation=mutate):
                bad=self.mutate(mutate)
                with self.assertRaises(ValueError):self.api.inspect_archive(bad)
                self.archive.unlink()
        self.assertEqual(self.target.list_projects(),[])

    def test_symlink_zip_entry_and_oversize_budget_rejected(self):
        def symlink(items):
            info=zipfile.ZipInfo('link');info.create_system=3;info.external_attr=(0o120777<<16)
            items.append((info,b'../outside'))
        bad=self.mutate(symlink)
        with self.assertRaises(ValueError):self.api.inspect_archive(bad)
        self.archive.unlink();self.export()
        from unittest.mock import patch
        with patch.object(self.api,'MAX_TOTAL_BYTES',1):
            with self.assertRaises(ValueError):self.api.inspect_archive(self.archive)

    def test_cancel_before_publication_has_no_registered_project_and_can_retry(self):
        self.export();seen=[]
        def progress(**value):seen.append(value)
        result=self.api.import_packs(self.target,self.archive,cancel=lambda:True,progress=progress)
        self.assertTrue(result['cancelled']);self.assertEqual(self.target.list_projects(),[])
        retry=self.api.import_packs(self.target,self.archive,progress=progress)
        self.assertEqual(retry['imported_projects'],1)
        self.assertTrue(any('current_bytes' in event for event in seen))

    def test_failed_catalog_registration_keeps_existing_payloads_and_retry_recovers(self):
        self.export()
        with closing(sqlite3.connect(self.target.root/'Catalog/library.sqlite')) as db:
            db.execute("CREATE TRIGGER stop_version BEFORE INSERT ON versions BEGIN SELECT RAISE(ABORT,'controlled-register-failure'); END");db.commit()
        result=self.api.import_packs(self.target,self.archive)
        self.assertEqual(len(result['errors']),1)
        self.assertEqual(self.target.list_projects(),[])
        with closing(sqlite3.connect(self.target.root/'Catalog/library.sqlite')) as db:db.execute('DROP TRIGGER stop_version');db.commit()
        retry=self.api.import_packs(self.target,self.archive)
        self.assertEqual(retry['imported_projects'],1)
        self.assertEqual(len(self.target.list_versions(self.project['project_pack_id'])),1)

    def test_per_project_policy_and_original_member_receipt_reference_survive_transfer(self):
        receipt=self.root/'receipt.json';receipt.write_bytes(b'{"schema":"fixture-receipt"}\n')
        pin=hashlib.sha256(receipt.read_bytes()).hexdigest()
        project=self.source.register_project('Other','Classic',{'explicit_uuid':str(uuid.uuid4())})
        version=self.source.add_version(project['project_pack_id'],pin,{'kind':'fixture'},'2026-11-21T12:00:00Z',3,
            'VERIFIED','UNKNOWN',metadata={'receipt_reference':{'path':'foreign/receipt.json','sha256':pin}})
        self.payload[version['version_id']]=[
            dict(relative_path='RECEIPT.json',source=receipt,sha256=pin,bytes=receipt.stat().st_size),
            {**self.payload[self.new['version_id']][0],'original_member':'work/old/native/FB20.xml'}]
        self.api.export_packs(self.source,self.archive,[self.project['project_pack_id'],project['project_pack_id']],
                              resolver=lambda v:self.payload[v['version_id']])
        self.api.import_packs(self.target,self.archive)
        self.api.import_packs(self.target,self.archive,policy={self.project['project_pack_id']:'separate',project['project_pack_id']:'skip'})
        self.assertEqual(len(self.target.list_projects()),3)
        transferred=self.target.list_versions(project['project_pack_id'])[0]
        ref=transferred['metadata']['receipt_reference']
        self.assertEqual(ref['path'],'Catalog/Receipts/'+pin+'.json')
        self.assertEqual((self.target.root/ref['path']).read_bytes(),receipt.read_bytes())
        local=json.loads((self.target.root/transferred['locator']['manifest_path']).read_text())
        self.assertEqual(local['files'][1]['original_member'],'work/old/native/FB20.xml')

    def test_pdf_primary_or_full_history_is_self_contained_without_index_references(self):
        from coordinator.pack_documents import Documents
        from desktop.tests.test_pack_documents import pdf_bytes
        docs=Documents(self.source);pdf=self.root/'Схема.pdf';pdf.write_bytes(pdf_bytes('Old PDF'))
        first=docs.import_pdf(pdf,project_ids=[self.project['project_pack_id']]);did=first['document_id']
        docs.set_primary_revision(self.project['project_pack_id'],did,first['revision_id'])
        pdf.write_bytes(pdf_bytes('New PDF'));docs.import_pdf(pdf,document_id=did)
        docs.protect_index_revision(str(uuid.uuid4()),first['revision_id'])
        self.export();manifest=self.api.inspect_archive(self.archive)['manifest']
        self.assertTrue(manifest['documents_included'])
        self.assertEqual(len(manifest['documents'][0]['revisions']),1)
        report=self.api.import_packs(self.target,self.archive)
        self.assertEqual(report['errors'],[])
        imported=Documents(self.target)
        self.assertEqual(len(imported.list_revisions(did)),1)
        self.assertEqual(imported.list_links(did)[0]['primary_revision_id'],first['revision_id'])
        self.assertIn('Old PDF',imported.extract_text(first['revision_id'])['pages'][0]['text'])
        with closing(sqlite3.connect(self.target.root/'Catalog/library.sqlite')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM doc_index_refs').fetchone()[0],0)
        self.archive=self.root/'full.zip';self.export(version_ids='all')
        self.api.import_packs(self.target,self.archive,policy='replace_primary')
        self.assertEqual(len(imported.list_revisions(did)),2)
        self.assertEqual(imported.list_links(did)[0]['primary_revision_id'],first['revision_id'])

    def test_document_failure_keeps_raw_success_without_false_added_revision_count(self):
        from coordinator.pack_documents import Documents
        from desktop.tests.test_pack_documents import pdf_bytes
        docs=Documents(self.source);pdf=self.root/'diagram.pdf';pdf.write_bytes(pdf_bytes())
        revision=docs.import_pdf(pdf,project_ids=[self.project['project_pack_id']])
        docs.set_primary_revision(self.project['project_pack_id'],revision['document_id'],revision['revision_id'])
        Documents(self.target)._ensure_schema()
        with closing(sqlite3.connect(self.target.root/'Catalog/library.sqlite')) as db:
            db.execute("CREATE TRIGGER fail_pdf_link BEFORE INSERT ON doc_links BEGIN SELECT RAISE(ABORT,'controlled-pdf-link-failure'); END");db.commit()
        self.export();report=self.api.import_packs(self.target,self.archive)
        self.assertEqual(report['imported_projects'],1);self.assertEqual(len(report['errors']),1)
        self.assertEqual(report['added_document_revisions'],0)
        self.assertEqual(Documents(self.target).list_documents(),[])
        with closing(sqlite3.connect(self.target.root/'Catalog/library.sqlite')) as db:db.execute('DROP TRIGGER fail_pdf_link');db.commit()
        retry=self.api.import_packs(self.target,self.archive)
        self.assertEqual(retry['errors'],[]);self.assertEqual(retry['added_document_revisions'],1)

    def test_cancel_after_copy_starts_keeps_no_ready_project_and_retry_is_safe(self):
        self.export();state={'cancel':False}
        def progress(**event):
            if event['stage']=='COPY':state['cancel']=True
        result=self.api.import_packs(self.target,self.archive,cancel=lambda:state['cancel'],progress=progress)
        self.assertTrue(result['cancelled']);self.assertEqual(self.target.list_projects(),[])
        retry=self.api.import_packs(self.target,self.archive)
        self.assertEqual(retry['errors'],[]);self.assertEqual(retry['imported_projects'],1)

    def test_inspection_cancel_is_available_before_payload_or_any_library_writes(self):
        self.export()
        with self.assertRaises(ValueError):self.api.inspect_archive(self.archive,cancel=lambda:True)
        self.assertEqual(self.target.list_projects(),[])

    def test_explicit_document_subset_without_raw_and_free_project_label(self):
        from coordinator.pack_documents import Documents
        from desktop.tests.test_pack_documents import pdf_bytes
        project=self.source.register_project('PLC / Стенд: 你好','Classic',{'name-independent':'source'})
        docs=Documents(self.source);pdf=self.root/'PDF.pdf';pdf.write_bytes(pdf_bytes('Selected old revision'))
        old=docs.import_pdf(pdf,project_ids=[project['project_pack_id']])
        pdf.write_bytes(pdf_bytes('Unselected latest'));docs.import_pdf(pdf,document_id=old['document_id'])
        self.api.export_packs(self.source,self.archive,[project['project_pack_id']],include_raw=False,
                              include_documents=True,document_revision_ids=[old['revision_id']])
        manifest=self.api.inspect_archive(self.archive)['manifest']
        self.assertEqual(manifest['projects'][0]['versions'],[])
        self.assertFalse(manifest['raw_included'])
        self.assertEqual([r['revision_id'] for r in manifest['documents'][0]['revisions']],[old['revision_id']])
        report=self.api.import_packs(self.target,self.archive)
        self.assertEqual(report['errors'],[])
        saved=self.target.get_project(project['project_pack_id'])
        self.assertEqual(saved['display_name'],'PLC / Стенд: 你好');self.assertEqual(saved['version_count'],0)
        self.assertEqual(len(Documents(self.target).list_revisions(old['document_id'])),1)

    def test_raw_only_exclusion_and_arrival_marker_survives_duplicate_retry(self):
        self.export(include_documents=False);self.api.import_packs(self.target,self.archive)
        pid=self.project['project_pack_id']
        self.assertTrue(self.target.get_project(pid).get('has_new_arrivals'))
        self.target.mark_project_opened(pid)
        self.api.import_packs(self.target,self.archive)
        self.assertFalse(self.target.get_project(pid)['has_new_arrivals'])

    def test_new_history_version_marks_existing_project_until_that_version_is_opened(self):
        self.export();self.api.import_packs(self.target,self.archive);pid=self.project['project_pack_id']
        self.target.mark_project_opened(pid)
        self.archive=self.root/'old-version.zip';self.export(version_ids=[self.old['version_id']])
        report=self.api.import_packs(self.target,self.archive,policy='history');self.assertEqual(report['added_versions'],1)
        row=self.target.get_project(pid)
        self.assertFalse(row['new_project']);self.assertEqual(row['unseen_version_count'],1)
        old=self.target.get_version(self.old['version_id']);self.assertTrue(old['is_new'])
        self.target.mark_version_opened(old['version_id'])
        self.assertFalse(self.target.get_project(pid)['has_new_arrivals'])

    def test_per_project_document_scope_does_not_add_shared_document_link_to_raw_only_peer(self):
        from coordinator.pack_documents import Documents
        from desktop.tests.test_pack_documents import pdf_bytes
        other=self.source.register_project('Other','Classic',{'source':'other'});version=self.add_source_version('Peer RAW',other)
        docs=Documents(self.source);pdf=self.root/'shared.pdf';pdf.write_bytes(pdf_bytes())
        revision=docs.import_pdf(pdf,project_ids=[self.project['project_pack_id'],other['project_pack_id']])
        self.api.export_packs(self.source,self.archive,[self.project['project_pack_id'],other['project_pack_id']],
            version_ids=[version['version_id']],document_selections={self.project['project_pack_id']:[revision['revision_id']]},
            resolver=lambda v:self.payload[v['version_id']])
        manifest=self.api.inspect_archive(self.archive)['manifest']
        self.assertEqual([link['project_pack_id'] for link in manifest['documents'][0]['links']],[self.project['project_pack_id']])
        self.assertEqual(self.api.import_packs(self.target,self.archive)['errors'],[])
        self.assertEqual(Documents(self.target).list_documents(other['project_pack_id']),[])
        self.assertEqual(self.target.list_versions(self.project['project_pack_id']),[])
        self.assertEqual(len(self.target.list_versions(other['project_pack_id'])),1)


if __name__=='__main__':unittest.main()
