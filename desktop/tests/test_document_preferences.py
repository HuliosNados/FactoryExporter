"""Document category/main-document choices are independent metadata, never file guesses."""
import hashlib,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import patch
from coordinator.pack_catalog import initialise,NotFound
from coordinator.pack_documents import Documents
from coordinator import document_preferences as api
from test_pack_documents import pdf_bytes

class DocumentPreferenceTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.parent=Path(self.temp.name);self.cat=initialise(self.parent/'Library')
  self.a=self.cat.register_project('A','TIA',{'fixture':'A'})['project_pack_id'];self.b=self.cat.register_project('B','TIA',{'fixture':'B'})['project_pack_id'];self.docs=Documents(self.cat)
 def import_doc(self,text='First'):
  path=self.parent/'document.pdf';path.write_bytes(pdf_bytes(text));return self.docs.import_pdf(path,project_ids=[self.a,self.b])
 def test_read_only_construction_empty_reads_and_preference_export_do_not_create_schema(self):
  database=self.cat.root/'Catalog/library.sqlite';before=database.read_bytes();docs=Documents(self.cat)
  self.assertEqual(docs.list_documents(),[]);self.assertEqual(docs.list_links(str(uuid.uuid4())),[])
  with self.assertRaises(NotFound):docs.get_revision(str(uuid.uuid4()))
  with self.assertRaises(NotFound):docs.list_revisions(str(uuid.uuid4()))
  self.assertEqual(api.export_preferences(self.cat)['document_categories'],[])
  self.assertEqual(database.read_bytes(),before);self.assertFalse((self.cat.root/'Documents').exists())
 def test_category_main_document_and_project_revision_are_separate(self):
  first=self.import_doc();did=first['document_id'];self.docs.set_category(did,'ELECTRICAL','24V');self.docs.set_primary_document(self.a,did)
  self.assertEqual(self.docs.get_primary_document(self.a,'ELECTRICAL','24V')['document_id'],did);self.assertIsNone(self.docs.get_primary_document(self.b,'ELECTRICAL','24V'))
  self.assertTrue(all(link['primary_revision_id'] is None for link in self.docs.list_links(did)))
  self.docs.set_primary_revision(self.a,did,first['revision_id']);path=self.parent/'next.pdf';path.write_bytes(pdf_bytes('Second'));self.docs.import_pdf(path,document_id=did)
  self.assertEqual(next(link for link in self.docs.list_links(did) if link['project_pack_id']==self.a)['primary_revision_id'],first['revision_id'])
  self.docs.set_category(did,'MANUAL','');self.assertIsNone(self.docs.get_primary_document(self.a,'ELECTRICAL','24V'))
  self.assertIsNone(self.docs.get_primary_document(self.a,'MANUAL',''))
 def test_detach_removes_only_its_primary_document_choice_and_keeps_pdf(self):
  first=self.import_doc();did=first['document_id'];self.docs.set_category(did,'DRIVES','');self.docs.set_primary_document(self.a,did);self.docs.set_primary_document(self.b,did)
  self.docs.detach(self.a,did);self.assertIsNone(self.docs.get_primary_document(self.a,'DRIVES',''));self.assertEqual(self.docs.get_primary_document(self.b,'DRIVES','')['document_id'],did)
  self.assertTrue(self.docs.resolve_revision(first['revision_id']).is_file())
 def test_preferences_transfer_explicit_mapping_and_preserve_existing_destination(self):
  first=self.import_doc();did=first['document_id'];self.docs.set_category(did,'ELECTRICAL','Panel');self.docs.set_primary_document(self.a,did)
  exported=api.export_preferences(self.cat,project_ids=[self.a],document_ids=[did])
  other=initialise(self.parent/'Other');pid=other.register_project('Imported','TIA',{'fixture':'imported'})['project_pack_id'];dest=Documents(other);path=self.parent/'copy.pdf';path.write_bytes(pdf_bytes());target=dest.import_pdf(path,project_ids=[pid])
  api.import_preferences(other,exported,project_map={self.a:pid},document_map={did:target['document_id']})
  self.assertEqual(dest.get_category(target['document_id'])['subcategory'],'Panel');self.assertEqual(dest.get_primary_document(pid,'ELECTRICAL','Panel')['document_id'],target['document_id'])
  dest.set_category(target['document_id'],'MANUAL','Local');report=api.import_preferences(other,exported,project_map={self.a:pid},document_map={did:target['document_id']})
  self.assertEqual(dest.get_category(target['document_id'])['category'],'MANUAL');self.assertTrue(report['skipped'])
 def test_active_index_attention_exact_revision_membership_without_activation_change(self):
  from coordinator.pack_index import build_index,activate_index,get_active_index
  from factory_desktop.services.pack_payloads import index_objects
  first=self.import_doc('IndexedVersion');did=first['document_id'];self.docs.set_primary_revision(self.a,did,first['revision_id'])
  choices=[dict(project_pack_id=self.a,revision_id=first['revision_id'])];index=build_index(self.cat,choices,lambda:index_objects(self.cat,choices,self.parent));activate_index(self.cat,index['index_id'])
  path=self.parent/'second.pdf';path.write_bytes(pdf_bytes('NewPreferred'));second=self.docs.import_pdf(path,document_id=did);self.docs.set_primary_revision(self.a,did,second['revision_id'])
  self.assertEqual(self.docs.index_attention(self.a)['status'],'STALE');self.assertEqual(get_active_index(self.cat)['index_id'],index['index_id'])
  self.docs.set_primary_revision(self.a,did,first['revision_id']);self.assertEqual(self.docs.index_attention(self.a)['status'],'CURRENT')
  with self.assertRaises(ValueError):self.docs.delete_revision(first['revision_id'],confirm=True)
 def test_capabilities_report_optional_engine_without_starting_ocr(self):
  with patch('coordinator.pack_ocr.capabilities',return_value={'available':True,'status':'ENGINE_FOUND_NOT_QUALIFIED','engine':'TESSERACT','engine_path':'installed.exe','automatic_ocr':False}):
   capability=self.docs.capabilities();self.assertTrue(capability['ocr']);self.assertEqual(capability['ocr_engine'],'TESSERACT')
  self.assertFalse((self.cat.root/'Documents/OCR').exists())
