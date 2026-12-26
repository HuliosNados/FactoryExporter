"""Direct SystemPack PDF survives checked ZIP, index and owned-root relocation."""
import tempfile
import unittest
from pathlib import Path

from coordinator.pack_catalog import initialise
from coordinator.pack_documents import Documents
from coordinator.pack_transfer import export_packs, import_packs
from coordinator.pack_relocation import relocate_library
from coordinator.pack_index import build_index, activate_index, get_active_index, get_index, verify_index, search_index, browse_index, get_index_object
from factory_desktop.services.library_selection import selection_catalog, resolve_index_choices
from factory_desktop.services.pack_payloads import index_objects
from test_pack_documents import pdf_bytes


class SystemDocumentIntegrationTests(unittest.TestCase):
    def test_system_pdf_zip_explicit_index_relocation_and_deleted_group_protection(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=initialise(root/'Source');target=initialise(root/'Target')
            pid=source.register_project('Membership only','TIA',{'fixture':'system-integration'})['project_pack_id']
            sid=source.create_system('Система 你好',[pid])['system_id']
            source.update_system(sid,'Система 你好',[])
            pdf=root/'Original.pdf';pdf.write_bytes(pdf_bytes('SYSTEM_INDEX_NEEDLE'))
            docs=Documents(source);revision=docs.import_pdf(pdf,system_ids=[sid]);rid=revision['revision_id'];did=revision['document_id']
            docs.set_primary_revision(document_id=did,revision_id=rid,system_id=sid)
            choices=resolve_index_choices(source,[dict(system_id=sid,revision_id=rid,pages=[0])])
            before=build_index(source,choices,index_objects(source,choices,root/'Unused workspace'))
            activate_index(source,before['index_id'])
            archive=root/'System.zip'
            export_packs(source,archive,[],system_ids=[sid],include_raw=False,system_document_selections={sid:[rid]})
            imported=import_packs(target,archive)
            self.assertEqual(imported['errors'],[]);self.assertEqual(imported['system_map'],{sid:sid})
            with target._connection() as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM doc_index_refs').fetchone()[0],0)
            self.assertIsNone(get_active_index(target))
            metadata=selection_catalog(target,[],[],system_ids=[sid])
            self.assertEqual(metadata[0]['system_id'],sid);self.assertEqual(metadata[0]['versions'],[])
            self.assertEqual(metadata[0]['documents'][0]['primary_revision_id'],rid)
            choices=resolve_index_choices(target,[dict(system_id=sid,revision_id=rid,pages=[0])])
            snapshot=build_index(target,choices,index_objects(target,choices,root/'No workspace'))
            index_id=snapshot['index_id'];activate_index(target,index_id)
            pdf.unlink()
            moved=relocate_library(target,root/'Переезд библиотеки 你好')
            self.assertEqual(moved.library_id,target.library_id)
            self.assertEqual(get_active_index(moved)['index_id'],index_id)
            self.assertTrue(verify_index(moved,index_id))
            overview=browse_index(moved,index_id,limit=0)
            self.assertEqual(overview['project_counts'],{});self.assertEqual(overview['system_counts'],{sid:1})
            hits=search_index(moved,index_id,'SYSTEM_INDEX_NEEDLE')
            self.assertEqual(len(hits),1);self.assertEqual(hits[0]['system_id'],sid)
            self.assertNotIn('project_pack_id',hits[0])
            exact=get_index_object(moved,index_id,None,rid,hits[0]['object_id'],system_id=sid)
            self.assertIn('SYSTEM_INDEX_NEEDLE',exact['text'])
            moved.delete_system(sid)
            self.assertEqual(Documents(moved).list_system_links(did),[])
            self.assertTrue(verify_index(moved,index_id))
            self.assertEqual(len(search_index(moved,index_id,'SYSTEM_INDEX_NEEDLE')),1)
            self.assertEqual(get_index(moved,index_id)['navigation']['systems'][0]['display_name'],'Система 你好')
            with self.assertRaises(ValueError):Documents(moved).delete_revision(rid,confirm=True)
            with self.assertRaises(ValueError):build_index(moved,choices,index_objects(moved,choices,root/'No workspace'))
            self.assertTrue(target.root.exists())


if __name__=='__main__':unittest.main()
