"""Checked ZIP/relocation preserve system PDF ownership, never project inheritance."""
import tempfile
import unittest
import json
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

from coordinator.files import digest
from coordinator.pack_catalog import initialise, DATABASE
from coordinator.pack_documents import Documents
from coordinator.pack_transfer import export_packs, import_packs, inspect_archive
from coordinator.pack_transfer import MANIFEST
from coordinator.pack_relocation import relocate_library
from test_pack_documents import pdf_bytes


class SystemDocumentTransferTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup);self.root=Path(folder.name)
        self.source=initialise(self.root/'Source');self.target=initialise(self.root/'Target')
        self.pid=self.source.register_project('Project','TIA_PORTAL',{'fixture':'project'})['project_pack_id']
        self.sid=self.source.create_system('Система 你好',[self.pid])['system_id']
        self.pdf=self.root/'System.pdf';self.pdf.write_bytes(pdf_bytes('System transfer needle'))
        self.docs=Documents(self.source);self.revision=self.docs.import_pdf(self.pdf,system_ids=[self.sid])
        self.did=self.revision['document_id'];self.rid=self.revision['revision_id']
        self.docs.set_primary_revision(document_id=self.did,revision_id=self.rid,system_id=self.sid)
        self.docs.set_category(self.did,'ELECTRICAL','System')
        self.docs.set_primary_document(document_id=self.did,system_id=self.sid)
        self.archive=self.root/'System.zip'

    def export(self,**kwargs):
        return export_packs(self.source,self.archive,[],system_ids=[self.sid],include_raw=False,**kwargs)

    def modified_archive(self,change):
        path=self.root/'Changed.zip'
        with zipfile.ZipFile(self.archive) as original,zipfile.ZipFile(path,'w') as target:
            manifest=json.loads(original.read(MANIFEST));change(manifest)
            for name in original.namelist():
                target.writestr(name,json.dumps(manifest).encode('utf-8') if name==MANIFEST else original.read(name))
        return path

    def test_empty_system_document_only_archive_roundtrip_and_retry(self):
        self.source.update_system(self.sid,'Система 你好',[])
        self.export();manifest=inspect_archive(self.archive)['manifest']
        self.assertEqual(manifest['projects'],[])
        self.assertEqual(manifest['documents'][0]['links'],[])
        self.assertEqual(manifest['documents'][0]['system_links'][0]['system_id'],self.sid)
        self.assertEqual(manifest['document_selection'],'OWNER_PRIMARY_REVISIONS')
        report=import_packs(self.target,self.archive)
        self.assertEqual(report['errors'],[]);self.assertEqual(report['system_map'][self.sid],self.sid)
        docs=Documents(self.target)
        self.assertEqual(docs.list_links(self.did),[])
        self.assertEqual(docs.list_system_links(self.did)[0]['primary_revision_id'],self.rid)
        self.assertEqual(docs.get_primary_document(system_id=self.sid,category='ELECTRICAL',subcategory='System')['document_id'],self.did)
        self.assertEqual(import_packs(self.target,self.archive)['added_document_revisions'],0)

    def test_system_pdf_with_members_keeps_membership_without_project_pdf_links(self):
        self.export();report=import_packs(self.target,self.archive)
        self.assertEqual(report['errors'],[])
        self.assertEqual(self.target.get_system(self.sid)['member_project_pack_ids'],[self.pid])
        self.assertEqual(self.target.list_versions(self.pid),[])
        self.assertEqual(Documents(self.target).list_documents(self.pid),[])
        self.assertEqual(len(Documents(self.target).list_documents(system_id=self.sid)),1)

    def test_project_and_system_revision_selections_have_independent_primary(self):
        self.docs.attach(self.pid,self.did)
        self.docs.set_primary_revision(self.pid,self.did,self.rid)
        self.pdf.write_bytes(pdf_bytes('Different system revision'))
        second=self.docs.import_pdf(self.pdf,document_id=self.did)
        self.docs.set_primary_revision(document_id=self.did,revision_id=second['revision_id'],system_id=self.sid)
        self.export(document_selections={self.pid:[self.rid]},system_document_selections={self.sid:[second['revision_id']]})
        manifest=inspect_archive(self.archive)['manifest'];document=manifest['documents'][0]
        self.assertEqual(document['links'][0]['selected_revision_ids'],[self.rid])
        self.assertEqual(document['system_links'][0]['selected_revision_ids'],[second['revision_id']])
        report=import_packs(self.target,self.archive);self.assertEqual(report['errors'],[])
        docs=Documents(self.target)
        self.assertEqual(docs.list_links(self.did)[0]['primary_revision_id'],self.rid)
        self.assertEqual(docs.list_system_links(self.did)[0]['primary_revision_id'],second['revision_id'])

    def test_system_pdf_is_not_exported_when_only_a_member_project_is_selected(self):
        with self.assertRaises(ValueError):
            export_packs(self.source,self.archive,[self.pid],include_raw=False)
        self.assertFalse(self.archive.exists())

    def test_relocation_preserves_system_links_primary_preferences_and_bytes(self):
        self.export();self.assertEqual(import_packs(self.target,self.archive)['errors'],[])
        before=digest(Documents(self.target).resolve_revision(self.rid))
        moved=relocate_library(self.target,self.root/'Переезд 你好')
        docs=Documents(moved)
        self.assertEqual(docs.list_system_links(self.did)[0]['system_id'],self.sid)
        self.assertEqual(docs.get_primary_document(system_id=self.sid,category='ELECTRICAL',subcategory='System')['document_id'],self.did)
        self.assertEqual(digest(docs.resolve_revision(self.rid)),before)
        self.assertTrue(self.target.root.exists())

    def test_foreign_duplicate_and_unselected_system_links_rejected_before_writes(self):
        self.export();before=(self.target.root/DATABASE).read_bytes()
        def foreign(manifest):manifest['documents'][0]['system_links'][0]['system_id']=str(uuid.uuid4())
        with self.assertRaises(ValueError):import_packs(self.target,self.modified_archive(foreign))
        def duplicate(manifest):manifest['documents'][0]['system_links']*=2
        with self.assertRaises(ValueError):inspect_archive(self.modified_archive(duplicate))
        def foreign_primary(manifest):manifest['document_preferences']['system_primary_documents'][0]['system_id']=str(uuid.uuid4())
        with self.assertRaises(ValueError):import_packs(self.target,self.modified_archive(foreign_primary))
        self.assertEqual((self.target.root/DATABASE).read_bytes(),before)
        with self.assertRaises(ValueError):
            export_packs(self.source,self.root/'ForeignSelection.zip',[],system_ids=[self.sid],include_raw=False,
                system_document_selections={str(uuid.uuid4()):[self.rid]})

    def test_cancel_before_document_publication_retains_group_and_retry_is_idempotent(self):
        self.export();stop=[False]
        from coordinator.pack_documents import _pdf_info
        def stop_after_parse(path):
            result=_pdf_info(path);stop[0]=True;return result
        with patch('coordinator.pack_documents._pdf_info',stop_after_parse):
            report=import_packs(self.target,self.archive,cancel=lambda:stop[0])
        self.assertTrue(report['cancelled']);self.assertEqual(report['status'],'CANCELLED')
        self.assertEqual(report['added_document_revisions'],0)
        self.assertEqual(Documents(self.target).list_documents(system_id=self.sid),[])
        retried=import_packs(self.target,self.archive);self.assertEqual(retried['errors'],[])
        self.assertEqual(retried['added_document_revisions'],1)
        self.assertEqual(import_packs(self.target,self.archive)['added_document_revisions'],0)

    def test_local_system_primary_choices_survive_history_import(self):
        self.export();self.assertEqual(import_packs(self.target,self.archive)['errors'],[])
        docs=Documents(self.target);self.pdf.write_bytes(pdf_bytes('Local preferred revision'))
        local=docs.import_pdf(self.pdf,document_id=self.did)
        docs.set_primary_revision(document_id=self.did,revision_id=local['revision_id'],system_id=self.sid)
        self.assertEqual(import_packs(self.target,self.archive,policy='history')['errors'],[])
        self.assertEqual(docs.list_system_links(self.did)[0]['primary_revision_id'],local['revision_id'])

    def test_system_fork_keeps_documents_with_mapped_system_not_original(self):
        self.export();report=import_packs(self.target,self.archive,policy='separate')
        self.assertEqual(report['errors'],[]);new_sid=report['system_map'][self.sid]
        self.assertNotEqual(new_sid,self.sid)
        self.assertEqual(Documents(self.target).list_system_links(self.did)[0]['system_id'],new_sid)
        self.assertEqual(self.target.get_system(new_sid)['member_project_pack_ids'],[report['project_map'][self.pid]])

    def test_no_selected_system_revision_creates_no_link_and_no_extra_preference(self):
        self.docs.attach(self.pid,self.did)
        self.docs.set_primary_revision(self.pid,self.did,self.rid)
        self.export(document_selections={self.pid:[self.rid]},system_document_selections={self.sid:[]})
        manifest=inspect_archive(self.archive)['manifest']
        self.assertEqual(manifest['documents'][0].get('system_links',[]),[])
        self.assertEqual(manifest['document_preferences']['system_primary_documents'],[])
        report=import_packs(self.target,self.archive);self.assertEqual(report['errors'],[])
        self.assertEqual(Documents(self.target).list_system_links(self.did),[])

    def test_pdf_registration_failure_rolls_back_links_and_retry_recovers_owned_bytes(self):
        self.export();original_audit=self.target._audit
        def fail_document_audit(db,operation,identifier,details):
            if operation=='IMPORT_DOCUMENT_PACK':raise ValueError('SIMULATED_DOCUMENT_COMMIT_FAILURE')
            return original_audit(db,operation,identifier,details)
        with patch.object(self.target,'_audit',side_effect=fail_document_audit):
            failed=import_packs(self.target,self.archive)
        self.assertEqual(failed['status'],'PARTIAL');self.assertEqual(failed['added_document_revisions'],0)
        self.assertEqual(Documents(self.target).list_documents(system_id=self.sid),[])
        retried=import_packs(self.target,self.archive)
        self.assertEqual(retried['errors'],[]);self.assertEqual(retried['added_document_revisions'],1)
        self.assertEqual(digest(Documents(self.target).resolve_revision(self.rid)),self.revision['sha256'])

    def test_system_all_history_includes_unpreferred_revisions_and_pins_each_pdf(self):
        self.pdf.write_bytes(pdf_bytes('Unpreferred older/system revision'))
        second=self.docs.import_pdf(self.pdf,document_id=self.did)
        self.export(version_ids='all')
        manifest=inspect_archive(self.archive)['manifest']
        self.assertEqual({r['revision_id'] for r in manifest['documents'][0]['revisions']},{self.rid,second['revision_id']})
        imported=import_packs(self.target,self.archive)
        self.assertEqual(imported['added_document_revisions'],2);self.assertEqual(imported['errors'],[])
        self.assertEqual(Documents(self.target).list_system_links(self.did)[0]['primary_revision_id'],self.rid)

    def test_skipped_project_cannot_leak_its_revision_through_system_document(self):
        self.docs.attach(self.pid,self.did)
        self.docs.set_primary_revision(self.pid,self.did,self.rid)
        self.pdf.write_bytes(pdf_bytes('System selected revision only'))
        second=self.docs.import_pdf(self.pdf,document_id=self.did)
        self.docs.set_primary_revision(document_id=self.did,revision_id=second['revision_id'],system_id=self.sid)
        self.export(document_selections={self.pid:[self.rid]},system_document_selections={self.sid:[second['revision_id']]})
        self.target.register_project('Local unchanged','TIA_PORTAL',{'fixture':'project'},project_pack_id=self.pid)
        report=import_packs(self.target,self.archive,policy='skip');self.assertEqual(report['errors'],[])
        docs=Documents(self.target)
        self.assertEqual(docs.list_documents(self.pid),[])
        self.assertEqual([r['revision_id'] for r in docs.list_revisions(self.did)],[second['revision_id']])

    def test_system_pdf_path_and_selected_revision_tampering_fail_closed(self):
        self.export()
        def traversal(manifest):manifest['documents'][0]['revisions'][0]['archive_path']='../outside.pdf'
        with self.assertRaises(ValueError):inspect_archive(self.modified_archive(traversal))
        def foreign_revision(manifest):manifest['documents'][0]['system_links'][0]['selected_revision_ids']=[str(uuid.uuid4())]
        with self.assertRaises(ValueError):import_packs(self.target,self.modified_archive(foreign_revision))
        self.assertEqual(self.target.list_projects(),[]);self.assertEqual(self.target.list_systems(),[])

    def test_unpreferred_system_link_is_an_explicit_default_selection_gap(self):
        other=self.source.create_system('Other system',[self.pid])['system_id']
        self.docs.attach(document_id=self.did,system_id=other)
        export_packs(self.source,self.archive,[],system_ids=[self.sid,other],include_raw=False)
        manifest=inspect_archive(self.archive)['manifest']
        self.assertFalse(manifest['selection_complete'])
        self.assertTrue(any(other in warning for warning in manifest['warnings']))
        self.assertEqual({link['system_id'] for link in manifest['documents'][0]['system_links']},{self.sid})


if __name__=='__main__':unittest.main()
