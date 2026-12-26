"""Managed document foundation with isolated real files and SQLite transactions."""
from contextlib import closing
import hashlib
import importlib
import json
import shutil
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from coordinator.pack_catalog import initialise


def pdf_bytes(text='Engineering sheet'):
    stream=('BT /F1 12 Tf 40 100 Td ('+text+') Tj ET').encode('ascii')
    objects=[b'<< /Type /Catalog /Pages 2 0 R >>',b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
             b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
             b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
             b'<< /Length '+str(len(stream)).encode()+b' >>\nstream\n'+stream+b'\nendstream']
    data=b'%PDF-1.4\n';offsets=[0]
    for i,obj in enumerate(objects,1):offsets.append(len(data));data+=str(i).encode()+b' 0 obj\n'+obj+b'\nendobj\n'
    xref=len(data);data+=b'xref\n0 6\n0000000000 65535 f \n'
    data+=b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets[1:])
    return data+b'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n'+str(xref).encode()+b'\n%%EOF\n'


class PackDocumentsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.parent=Path(self.temp.name);self.root=self.parent/'Library';self.catalog=initialise(self.root)
        try:self.api=importlib.import_module('coordinator.pack_documents')
        except ModuleNotFoundError:self.fail('Managed PDF document service not implemented')
        self.docs=self.api.Documents(self.catalog)
        self.a=self.catalog.register_project('KM5','TIA17',{'source':'a'})['project_pack_id']
        self.b=self.catalog.register_project('KM63','Classic',{'source':'b'})['project_pack_id']
        self.source=self.parent/'Электросхема 你好.pdf';self.source.write_bytes(pdf_bytes())

    def test_copies_original_once_by_sha_and_keeps_logical_documents_distinct(self):
        before=self.source.read_bytes()
        one=self.docs.import_pdf(self.source,display_name='Схема',project_ids=[self.a])
        two=self.docs.import_pdf(self.source,display_name='Same bytes other document',project_ids=[self.b])
        self.assertNotEqual(one['document_id'],two['document_id'])
        self.assertEqual(one['sha256'],hashlib.sha256(before).hexdigest())
        self.assertEqual(one['relative_path'],two['relative_path'])
        self.assertEqual(self.docs.resolve_revision(one['revision_id']).read_bytes(),before)
        self.assertEqual(self.source.read_bytes(),before)
        self.assertEqual(len(list((self.root/'Documents/objects').rglob('*.pdf'))),1)
        self.assertIsNone(self.docs.list_links(one['document_id'])[0]['primary_revision_id'])

    def test_new_revision_never_changes_project_specific_primary(self):
        first=self.docs.import_pdf(self.source,project_ids=[self.a,self.b])
        did=first['document_id'];self.docs.set_primary_revision(self.a,did,first['revision_id'])
        self.source.write_bytes(pdf_bytes('Changed sheet'))
        second=self.docs.import_pdf(self.source,document_id=did)
        self.docs.set_primary_revision(self.b,did,second['revision_id'])
        links={row['project_pack_id']:row for row in self.docs.list_links(did)}
        self.assertEqual(links[self.a]['primary_revision_id'],first['revision_id'])
        self.assertEqual(links[self.b]['primary_revision_id'],second['revision_id'])
        self.assertEqual(len(self.docs.list_revisions(did)),2)
        self.assertEqual(len(self.docs.list_documents(self.a)),1)

    def test_identical_revision_in_same_document_does_not_create_fake_history(self):
        one=self.docs.import_pdf(self.source)
        two=self.docs.import_pdf(self.source,document_id=one['document_id'])
        self.assertEqual(one['revision_id'],two['revision_id'])
        self.assertEqual(len(self.docs.list_revisions(one['document_id'])),1)

    def test_detach_preserves_shared_pdf_history_and_other_project(self):
        one=self.docs.import_pdf(self.source,project_ids=[self.a,self.b]);did=one['document_id']
        self.docs.detach(self.a,did)
        self.assertEqual(self.docs.list_documents(self.a),[])
        self.assertEqual(len(self.docs.list_documents(self.b)),1)
        self.assertEqual(len(self.docs.list_revisions(did)),1)
        self.assertTrue(self.docs.resolve_revision(one['revision_id']).exists())

    def test_explicit_physical_delete_refuses_project_and_index_references(self):
        one=self.docs.import_pdf(self.source,project_ids=[self.a]);rid=one['revision_id'];did=one['document_id']
        with self.assertRaises(ValueError):self.docs.delete_revision(rid)
        with self.assertRaises(ValueError):self.docs.delete_revision(rid,confirm=True)
        self.docs.detach(self.a,did);index_id=str(uuid.uuid4())
        self.docs.protect_index_revision(index_id,rid)
        with self.assertRaises(ValueError):self.docs.delete_revision(rid,confirm=True)
        self.docs.release_index_revision(index_id,rid)
        path=self.docs.resolve_revision(rid);result=self.docs.delete_revision(rid,confirm=True)
        self.assertTrue(result['bytes_deleted']);self.assertFalse(path.exists());self.assertTrue(self.source.exists())
        self.assertEqual(self.docs.list_revisions(did),[])

    def test_shared_bytes_not_deleted_and_foreign_protected_reference_blocks_removal(self):
        a=self.docs.import_pdf(self.source);b=self.docs.import_pdf(self.source,project_ids=[self.b])
        with self.assertRaises(ValueError):self.docs.delete_revision(a['revision_id'],confirm=True)
        self.docs.detach(self.b,b['document_id'])
        result=self.docs.delete_revision(a['revision_id'],confirm=True)
        self.assertFalse(result['bytes_deleted'])
        self.assertTrue(self.docs.resolve_revision(b['revision_id']).exists())

    def test_missing_source_invalid_pdf_and_bad_uuid_do_not_publish(self):
        for source in (self.parent/'missing.pdf',self.parent/'not.pdf'):
            if source.name=='not.pdf':source.write_bytes(b'not a PDF')
            with self.assertRaises((ValueError,OSError)):self.docs.import_pdf(source)
        with self.assertRaises(ValueError):self.docs.import_pdf(self.source,project_ids=[str(uuid.uuid4())])
        with self.assertRaises(ValueError):self.docs.import_pdf(self.source,document_id='../../outside')
        self.assertEqual(self.docs.list_documents(),[])
        self.assertEqual(list((self.root/'Documents').rglob('*.pdf')) if (self.root/'Documents').exists() else [],[])

    def test_metadata_failure_rolls_back_without_publishing_or_overwriting_original(self):
        self.docs._ensure_schema()  # Explicit fixture mutation, not read-time DDL.
        before=self.catalog.list_audit()
        with closing(sqlite3.connect(self.root/'Catalog/library.sqlite')) as db:
            db.execute("CREATE TRIGGER stop_revision BEFORE INSERT ON doc_revisions BEGIN SELECT RAISE(ABORT,'controlled-doc-failure'); END")
            db.commit()
        with self.assertRaisesRegex(ValueError,'controlled-doc-failure'):self.docs.import_pdf(self.source,project_ids=[self.a])
        self.assertEqual(self.docs.list_documents(),[]);self.assertEqual(self.catalog.list_audit(),before)
        self.assertEqual(list((self.root/'Documents').rglob('*.pdf')) if (self.root/'Documents').exists() else [],[])
        self.assertEqual(self.source.read_bytes(),pdf_bytes())

    def test_missing_or_tampered_managed_bytes_are_rejected_on_resolve(self):
        one=self.docs.import_pdf(self.source);path=self.docs.resolve_revision(one['revision_id'])
        path.write_bytes(b'%PDF-1.4\ntampered')
        with self.assertRaises(ValueError):self.docs.resolve_revision(one['revision_id'])
        path.unlink()
        with self.assertRaises((ValueError,OSError)):self.docs.resolve_revision(one['revision_id'])

    def test_tampered_locator_cannot_escape_validated_root(self):
        one=self.docs.import_pdf(self.source)
        with closing(sqlite3.connect(self.root/'Catalog/library.sqlite')) as db:
            db.execute('UPDATE doc_blobs SET relative_path=? WHERE sha256=?',('../outside.pdf',one['sha256']));db.commit()
        with self.assertRaises(ValueError):self.docs.resolve_revision(one['revision_id'])

    def test_reopen_relocate_preserves_links_revisions_and_relative_blob(self):
        one=self.docs.import_pdf(self.source,project_ids=[self.a]);did=one['document_id']
        self.docs.set_primary_revision(self.a,did,one['revision_id']);moved=self.parent/'Перенесённая библиотека'
        shutil.move(str(self.root),str(moved));reopened=self.api.Documents(moved)
        self.assertEqual(reopened.resolve_revision(one['revision_id']).read_bytes(),pdf_bytes())
        self.assertEqual(reopened.list_links(did)[0]['primary_revision_id'],one['revision_id'])

    def test_text_capability_honest_and_never_runs_ocr(self):
        one=self.docs.import_pdf(self.source);capability=self.docs.capabilities()
        with patch.object(self.api,'_qt_available',return_value=False),patch.object(self.api.pdf_engine,'available',return_value=False):
            result=self.docs.extract_text(one['revision_id'])
        self.assertEqual(result['status'],'UNAVAILABLE_QTPDF')
        self.assertEqual(result['pages'],[]);self.assertEqual(result['ocr_status'],'NOT_REQUESTED')
        self.assertIsInstance(capability['qt_pdf'],bool)

    def test_foreign_document_revision_cannot_become_primary_for_link(self):
        a=self.docs.import_pdf(self.source,project_ids=[self.a]);b=self.docs.import_pdf(self.source)
        with self.assertRaises(ValueError):self.docs.set_primary_revision(self.a,a['document_id'],b['revision_id'])
        with self.assertRaises(ValueError):self.docs.set_primary_revision(self.b,a['document_id'],a['revision_id'])
        self.assertIsNone(self.docs.list_links(a['document_id'])[0]['primary_revision_id'])

    def test_header_only_copy_has_explicit_limited_verification_scope(self):
        with patch.object(self.api,'_qt_available',return_value=False),patch.object(self.api.pdf_engine,'available',return_value=False):
            one=self.docs.import_pdf(self.source)
        self.assertEqual(one.get('verification_scope'),'BYTE_SHA256_AND_PDF_HEADER')
        self.assertEqual(one.get('pdf_readability'),'UNKNOWN')
        self.assertIsNone(one['page_count'])

    def test_publication_failure_rolls_back_metadata_audit_and_leaves_original(self):
        before=self.catalog.list_audit()
        with patch.object(self.api.os,'link',side_effect=OSError('controlled-publish-failure')):
            with self.assertRaisesRegex(OSError,'controlled-publish-failure'):self.docs.import_pdf(self.source)
        self.assertEqual(self.docs.list_documents(),[]);self.assertEqual(self.catalog.list_audit(),before)
        self.assertEqual(self.source.read_bytes(),pdf_bytes())
        self.assertEqual(list((self.root/'Documents').rglob('*.part')),[])

    def test_delete_metadata_failure_restores_quarantined_bytes_and_revision(self):
        one=self.docs.import_pdf(self.source);rid=one['revision_id'];path=self.docs.resolve_revision(rid)
        before=self.catalog.list_audit()
        with closing(sqlite3.connect(self.root/'Catalog/library.sqlite')) as db:
            db.execute("CREATE TRIGGER stop_delete BEFORE DELETE ON doc_revisions BEGIN SELECT RAISE(ABORT,'controlled-delete-failure'); END")
            db.commit()
        with self.assertRaisesRegex(ValueError,'controlled-delete-failure'):self.docs.delete_revision(rid,confirm=True)
        self.assertEqual(path.read_bytes(),pdf_bytes());self.assertEqual(self.docs.get_revision(rid)['sha256'],one['sha256'])
        self.assertEqual(self.catalog.list_audit(),before)

    def test_explicit_repair_restores_referenced_quarantine_after_interrupted_delete(self):
        one=self.docs.import_pdf(self.source);path=self.docs.resolve_revision(one['revision_id'])
        tomb=self.root/'Documents/.trash'/f"{one['sha256']}.pdf";tomb.parent.mkdir(parents=True,exist_ok=True)
        path.rename(tomb)
        reopened=self.api.Documents(self.root)
        with self.assertRaises(ValueError):reopened.resolve_revision(one['revision_id'])
        self.assertTrue(tomb.exists());reopened.repair()
        self.assertEqual(reopened.resolve_revision(one['revision_id']).read_bytes(),pdf_bytes())
        self.assertFalse(tomb.exists())

    def test_real_pdfium_parses_counts_extracts_and_renders_copied_pdf(self):
        one=self.docs.import_pdf(self.source)
        self.assertEqual(one['page_count'],1)
        self.assertEqual(one['pdf_validation'],'PDFIUM_PARSEABLE')
        self.assertEqual(one['verification_scope'],'BYTE_SHA256_AND_PDFIUM_PARSE')
        extraction=self.docs.extract_text(one['revision_id'])
        self.assertEqual(extraction['status'],'EXTRACTED')
        self.assertIn('Engineering sheet',extraction['pages'][0]['text'])
        engine=importlib.import_module('coordinator.pdf_engine')
        image=engine.render_page(self.docs.resolve_revision(one['revision_id']),0,scale=1.0,rotation=90)
        self.assertEqual((image['width'],image['height']),(200,300))
        self.assertEqual(image['format'],'BGRX')
        self.assertEqual(len(image['pixels']),image['stride']*image['height'])
        self.assertEqual(image['page_count'],1)

    def test_parser_rejects_header_only_garbage_and_invalid_render_requests(self):
        bad=self.parent/'broken.pdf';bad.write_bytes(b'%PDF-1.4\nnot-a-document')
        with self.assertRaisesRegex(ValueError,'PDF'):self.docs.import_pdf(bad)
        self.assertEqual(self.docs.list_documents(),[])
        engine=importlib.import_module('coordinator.pdf_engine')
        for options in (dict(page_index=2),dict(page_index=0,scale=5),dict(page_index=0,rotation=45)):
            with self.subTest(options=options),self.assertRaises(ValueError):engine.render_page(self.source,**options)


if __name__=='__main__':unittest.main()
