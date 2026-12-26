"""System-owned PDFs are separate stable links, never inherited project links."""
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from coordinator.files import digest
from coordinator.pack_catalog import initialise, Catalog
from coordinator.pack_documents import Documents
from test_pack_documents import pdf_bytes


class SystemDocumentsTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.root=Path(folder.name);self.cat=initialise(self.root/'Library')
        self.a=self.cat.register_project('A','TIA_PORTAL',{'fixture':'a'})['project_pack_id']
        self.b=self.cat.register_project('B','STEP7_CLASSIC',{'fixture':'b'})['project_pack_id']
        self.sid=self.cat.create_system('System 1',[self.a])['system_id']
        self.pdf=self.root/'Системная схема 你好.pdf';self.pdf.write_bytes(pdf_bytes('SystemOnlyNeedle'))
        self.docs=Documents(self.cat)

    def test_system_listing_on_legacy_catalogue_is_read_only(self):
        before={p.relative_to(self.cat.root).as_posix():p.read_bytes() for p in self.cat.root.rglob('*') if p.is_file()}
        self.assertEqual(self.docs.list_documents(system_id=self.sid),[])
        after={p.relative_to(self.cat.root).as_posix():p.read_bytes() for p in self.cat.root.rglob('*') if p.is_file()}
        self.assertEqual(before,after)

    def test_system_import_and_primary_choices_never_link_member_projects(self):
        revision=self.docs.import_pdf(self.pdf,system_ids=[self.sid]);did=revision['document_id']
        self.assertEqual(self.docs.list_links(did),[])
        self.assertEqual(self.docs.list_documents(self.a),[])
        self.assertEqual([d['document_id'] for d in self.docs.list_documents(system_id=self.sid)],[did])
        self.docs.set_primary_revision(document_id=did,revision_id=revision['revision_id'],system_id=self.sid)
        self.assertEqual(self.docs.list_system_links(did)[0]['primary_revision_id'],revision['revision_id'])
        self.docs.set_category(did,'ELECTRICAL','24V')
        self.docs.set_primary_document(document_id=did,system_id=self.sid)
        self.assertEqual(self.docs.get_primary_document(system_id=self.sid,category='ELECTRICAL',subcategory='24V')['document_id'],did)
        self.assertIsNone(self.docs.get_primary_document(self.a,'ELECTRICAL','24V'))

    def test_links_survive_rename_membership_restart_and_group_delete_keeps_pdf(self):
        revision=self.docs.import_pdf(self.pdf,system_ids=[self.sid]);pin=digest(self.docs.resolve_revision(revision['revision_id']))
        self.cat.update_system(self.sid,'Новое имя',[self.b])
        docs=Documents(Catalog(self.cat.root))
        self.assertEqual(len(docs.list_documents(system_id=self.sid)),1)
        self.assertEqual(docs.list_documents(self.b),[])
        self.cat.delete_system(self.sid)
        self.assertEqual(docs.list_system_links(revision['document_id']),[])
        self.assertEqual(digest(docs.resolve_revision(revision['revision_id'])),pin)
        self.assertEqual(len(docs.list_documents()),1)

    def test_system_and_index_references_protect_physical_deletion(self):
        revision=self.docs.import_pdf(self.pdf,system_ids=[self.sid]);rid=revision['revision_id'];did=revision['document_id']
        with self.assertRaises(ValueError):self.docs.delete_revision(rid,confirm=True)
        index_id=str(uuid.uuid4());self.docs.protect_index_revision(index_id,rid)
        self.docs.detach(document_id=did,system_id=self.sid)
        with self.assertRaises(ValueError):self.docs.delete_revision(rid,confirm=True)
        self.docs.release_index_revision(index_id,rid)
        self.docs.delete_revision(rid,confirm=True)
        with self.assertRaises(ValueError):self.docs.get_revision(rid)

    def test_invalid_or_mixed_scope_cannot_attach_or_choose_foreign_revision(self):
        revision=self.docs.import_pdf(self.pdf,system_ids=[self.sid]);did=revision['document_id']
        with self.assertRaises(ValueError):self.docs.attach(self.a,did,system_id=self.sid)
        with self.assertRaises(ValueError):self.docs.import_pdf(self.pdf,system_ids=[str(uuid.uuid4())])
        other=self.docs.import_pdf(self.pdf,display_name='Other')
        with self.assertRaises(ValueError):self.docs.set_primary_revision(document_id=did,revision_id=other['revision_id'],system_id=self.sid)
        self.assertEqual(self.docs.list_links(did),[])

    def test_system_search_is_scoped_and_reports_real_page_progress(self):
        system=self.docs.import_pdf(self.pdf,system_ids=[self.sid])
        self.pdf.write_bytes(pdf_bytes('ProjectOnlyNeedle'));self.docs.import_pdf(self.pdf,project_ids=[self.a])
        progress=[]
        result=self.docs.search_text('Needle',system_id=self.sid,include_ocr=False,progress=progress.append)
        self.assertEqual({hit['revision_id'] for hit in result['hits']},{system['revision_id']})
        self.assertEqual(result['pages_scanned'],1);self.assertEqual(result['text_pages'],1)
        self.assertEqual(progress[-1]['pages_scanned'],1)
        self.assertEqual(result['hits'][0]['system_id'],self.sid)

    def test_cancelled_search_keeps_only_scanned_hits_and_honest_counts(self):
        revision=self.docs.import_pdf(self.pdf,system_ids=[self.sid]);stop=[False]
        def pages(*args,**kwargs):
            yield dict(page_index=0,page_number=1,page_count=3,text_present=True,hit=dict(snippet='Needle',rectangles=[],coordinate_space=None))
            raise AssertionError('must stop before reading another page')
        def progress(value):stop[0]=True
        with patch('coordinator.pdf_engine.search_pages',pages):
            result=self.docs.search_text('Needle',system_id=self.sid,cancel=lambda:stop[0],progress=progress,include_ocr=False)
        self.assertTrue(result['cancelled']);self.assertEqual(result['status'],'CANCELLED')
        self.assertEqual(result['pages_scanned'],1);self.assertEqual(result['total_pages'],3)
        self.assertEqual([hit['revision_id'] for hit in result['hits']],[revision['revision_id']])

    def test_limit_is_partial_search_and_ocr_progress_emits_exact_new_hits(self):
        revision=self.docs.import_pdf(self.pdf,system_ids=[self.sid]);rid=revision['revision_id']
        limited=self.docs.search_text('Needle',system_id=self.sid,include_ocr=False,limit=1)
        self.assertTrue(limited['truncated']);self.assertEqual(limited['status'],'PARTIAL')
        from coordinator import pack_ocr
        with patch.object(pack_ocr,'find_tesseract',return_value=Path('fixture.exe')),patch.object(pack_ocr,'_recognize',return_value='Saved manual OCR SystemOnlyNeedle'):
            pack_ocr.run_ocr(self.docs,rid,pages=[0])
        progress=[];result=self.docs.search_text('Saved manual',system_id=self.sid,progress=progress.append)
        self.assertEqual(result['ocr_pages_checked'],1)
        self.assertTrue(any(event['page_hits'] and event['page_hits'][0]['source']=='MANUAL_OCR' for event in progress))

    def test_external_root_rename_needs_no_origin_pdf_and_preserves_system_uuid(self):
        revision=self.docs.import_pdf(self.pdf,system_ids=[self.sid]);did=revision['document_id']
        self.docs.set_primary_revision(document_id=did,revision_id=revision['revision_id'],system_id=self.sid)
        self.pdf.unlink();new_root=self.root/'Переименованная библиотека 你好'
        self.cat.root.rename(new_root);catalog=Catalog(new_root);docs=Documents(catalog)
        self.assertEqual(catalog.get_system(self.sid)['system_id'],self.sid)
        self.assertEqual(docs.list_system_links(did)[0]['primary_revision_id'],revision['revision_id'])
        self.assertEqual(digest(docs.resolve_revision(revision['revision_id'])),revision['sha256'])
        self.assertEqual(len(docs.search_text('SystemOnlyNeedle',system_id=self.sid,include_ocr=False)['hits']),1)

    def test_unknown_system_auxiliary_schema_fails_read_without_mutation(self):
        revision=self.docs.import_pdf(self.pdf,system_ids=[self.sid])
        self.docs.set_primary_document(document_id=revision['document_id'],system_id=self.sid)
        with self.cat._connection(True) as db:db.execute('UPDATE doc_system_schema SET version=2')
        from coordinator.pack_catalog import DATABASE
        before=(self.cat.root/DATABASE).read_bytes()
        with self.assertRaises(ValueError):self.docs.list_system_links(revision['document_id'])
        with self.assertRaises(ValueError):self.docs.list_documents(system_id=self.sid)
        with self.assertRaises(ValueError):self.docs.get_primary_document(system_id=self.sid)
        self.assertEqual((self.cat.root/DATABASE).read_bytes(),before)


if __name__=='__main__':unittest.main()
