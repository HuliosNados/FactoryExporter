import tempfile,unittest
from pathlib import Path
from coordinator.pack_catalog import initialise
from coordinator.pack_documents import Documents
from coordinator.pack_transfer import export_packs,import_packs,inspect_archive
from test_pack_documents import pdf_bytes


class DocumentPreferencesTransferTests(unittest.TestCase):
    def test_shared_document_preference_respects_manual_project_link_scope(self):
        from coordinator.files import digest
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=initialise(root/'Source')
            a=source.register_project('A','TIA',{'fixture':'A'})['project_pack_id'];b=source.register_project('B','TIA',{'fixture':'B'})['project_pack_id']
            path=root/'shared.pdf';path.write_bytes(pdf_bytes());docs=Documents(source);rev=docs.import_pdf(path,project_ids=[a,b]);did=rev['document_id']
            docs.set_category(did,'ELECTRICAL');docs.set_primary_document(b,did)
            raw=root/'block.txt';raw.write_bytes(b'block');version=source.add_version(b,'b'*64,{},'2026-11-21T00:00:00Z',5,'VERIFIED','COMPLETE')
            archive=root/'Mixed.zip';export_packs(source,archive,[a,b],version_ids=[version['version_id']],document_selections={a:[rev['revision_id']],b:[]},
                resolver=lambda v:[dict(relative_path='block.txt',source=raw,sha256=digest(raw),bytes=5)])
            manifest=inspect_archive(archive)['manifest'];self.assertEqual(manifest['document_preferences']['primary_documents'],[])
            target=initialise(root/'Target');report=import_packs(target,archive);self.assertEqual(report['errors'],[])
            self.assertEqual(Documents(target).list_documents(b),[])
    def test_documents_only_roundtrip_preserves_category_main_and_project_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=initialise(root/'Source');pid=source.register_project('Машина','TIA',{'fixture':'preferences'})['project_pack_id']
            path=root/'Схема.pdf';path.write_bytes(pdf_bytes())
            docs=Documents(source);revision=docs.import_pdf(path,project_ids=[pid]);did=revision['document_id']
            docs.set_category(did,'ELECTRICAL','24V');docs.set_primary_document(pid,did);docs.set_primary_revision(pid,did,revision['revision_id'])
            archive=root/'PDF.zip';export_packs(source,archive,[pid],include_raw=False)
            prefs=inspect_archive(archive)['manifest']['document_preferences'];self.assertEqual(prefs['primary_documents'][0]['document_id'],did)
            target=initialise(root/'Target');report=import_packs(target,archive)
            self.assertEqual(report['errors'],[]);self.assertEqual(report['document_preferences']['primary_imported'],1)
            target_docs=Documents(target)
            self.assertEqual(target_docs.get_category(did)['category'],'ELECTRICAL')
            self.assertEqual(target_docs.get_primary_document(pid,'ELECTRICAL','24V')['document_id'],did)
            self.assertEqual(target_docs.list_links(did)[0]['primary_revision_id'],revision['revision_id'])
