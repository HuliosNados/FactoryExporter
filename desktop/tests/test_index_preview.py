import unittest
import test_pack_index as fixtures
from coordinator import pack_index as api

class IndexPreviewTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.IndexTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.index=api.build_index(self.f.cat,self.f.selection,[self.f.obj])
    def test_search_can_return_bounded_previews_and_exact_selected_object(self):
        hit=api.search_index(self.f.cat,self.index['index_id'],'MotorStart',include_text=False)[0]
        self.assertNotIn('text',hit);self.assertLessEqual(len(hit['text_excerpt']),4000)
        obj=api.get_index_object(self.f.cat,self.index['index_id'],hit['project_pack_id'],hit['version_id'],hit['object_id'])
        self.assertIn('MotorStart',obj['text']);self.assertEqual(obj['provenance'],hit['provenance'])
    def test_unknown_object_does_not_fall_back_to_another_version(self):
        with self.assertRaises(ValueError):api.get_index_object(self.f.cat,self.index['index_id'],self.f.p,self.f.v,'foreign')
    def test_reading_empty_library_never_creates_index_registry(self):
        from coordinator.pack_catalog import initialise
        catalog=initialise(self.f.cat.root.parent/'Empty Library')
        before={p.relative_to(catalog.root).as_posix():p.read_bytes() for p in catalog.root.rglob('*') if p.is_file()}
        self.assertEqual(api.list_indexes(catalog),[]);self.assertIsNone(api.get_active_index(catalog))
        after={p.relative_to(catalog.root).as_posix():p.read_bytes() for p in catalog.root.rglob('*') if p.is_file()}
        self.assertEqual(before,after);self.assertFalse((catalog.root/'Indexes').exists())

    def test_exact_pdf_page_preview_keeps_revision_and_page_identity(self):
        from coordinator.pack_documents import Documents
        from test_pack_index_sources import pdf_pages
        from factory_desktop.services.pack_payloads import index_objects
        path=self.f.cat.root.parent/'pdf-preview.pdf';path.write_bytes(pdf_pages(['PreviewFirst','PreviewSecond']))
        revision=Documents(self.f.cat).import_pdf(path,project_ids=[self.f.p]);choices=[dict(project_pack_id=self.f.p,revision_id=revision['revision_id'],pages=[1])]
        index=api.build_index(self.f.cat,choices,lambda:index_objects(self.f.cat,choices,self.f.cat.root.parent))
        hit=api.search_index(self.f.cat,index['index_id'],'PreviewSecond',include_text=False)[0]
        self.assertNotIn('text',hit);self.assertEqual(hit['provenance']['page_index'],1)
        source=api.get_index_object(self.f.cat,index['index_id'],self.f.p,revision['revision_id'],hit['object_id'])
        self.assertEqual(source['revision_id'],revision['revision_id']);self.assertIn('PreviewSecond',source['text']);self.assertNotIn('PreviewFirst',source['text'])

if __name__=='__main__':unittest.main()
