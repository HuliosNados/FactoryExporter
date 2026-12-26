import json,shutil,tempfile,unittest
from pathlib import Path
from coordinator.pack_catalog import initialise,Catalog
from coordinator.pack_documents import Documents
from coordinator import pack_index as api
from factory_desktop.services.pack_payloads import index_objects
from factory_desktop.services.library_selection import selection_catalog,resolve_index_choices
from test_pack_index_sources import pdf_pages

class IndexSystemDocumentsTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.cat=initialise(self.root/'Library');self.pid=self.cat.register_project('PLC','TIA_PORTAL',{'fixture':'system-index'})['project_pack_id'];self.sid=self.cat.create_system('System A',[self.pid])['system_id'];self.other=self.cat.create_system('System B',[self.pid])['system_id'];self.cat.update_system(self.other,'System B',[]);self.docs=Documents(self.cat);self.source=self.root/'system.pdf';self.source.write_bytes(pdf_pages(['SystemNeedle','SecondNeedle']));self.revision=self.docs.import_pdf(self.source,system_ids=[self.sid]);self.rid=self.revision['revision_id'];self.did=self.revision['document_id']
 def build(self,choices):return api.build_index(self.cat,choices,lambda:index_objects(self.cat,choices,self.root))
 def test_system_only_snapshot_exact_owner_counts_pages_navigation_and_text(self):
  choices=[dict(system_id=self.sid,revision_id=self.rid,pages=[1])];snapshot=self.build(choices);self.assertEqual(snapshot['object_count'],1);self.assertEqual(snapshot['navigation']['projects'],[]);self.assertEqual(snapshot['navigation']['systems'][0]['system_id'],self.sid)
  hit=api.search_index(self.cat,snapshot['index_id'],'SecondNeedle')[0];self.assertEqual(hit['system_id'],self.sid);self.assertNotIn('project_pack_id',hit);self.assertEqual(hit['provenance']['page_index'],1)
  page=api.browse_index(self.cat,snapshot['index_id'],system_id=self.sid);self.assertEqual(page['project_counts'],{});self.assertEqual(page['system_counts'],{self.sid:1});self.assertEqual(page['total'],1)
  full=api.get_index_object(self.cat,snapshot['index_id'],None,self.rid,hit['object_id'],system_id=self.sid);self.assertIn('SecondNeedle',full['text'])
 def test_explicit_shared_document_system_and_project_identities_never_collapse(self):
  self.docs.attach(self.pid,self.did);self.docs.attach(document_id=self.did,system_id=self.other)
  snapshot=self.build([dict(system_id=self.sid,revision_id=self.rid),dict(system_id=self.other,revision_id=self.rid),dict(project_pack_id=self.pid,revision_id=self.rid)])
  self.assertEqual(snapshot['object_count'],6);overview=api.browse_index(self.cat,snapshot['index_id'],limit=0);self.assertEqual(overview['project_counts'],{self.pid:2});self.assertEqual(overview['system_counts'],{self.sid:2,self.other:2})
  self.assertEqual(len(api.search_index(self.cat,snapshot['index_id'],'SystemNeedle')),3)
 def test_unlinked_system_ambiguous_owner_and_system_raw_selection_rejected(self):
  for choice in (dict(system_id=self.other,revision_id=self.rid),dict(system_id=self.sid,project_pack_id=self.pid,revision_id=self.rid),dict(system_id=self.sid,version_id=self.rid)):
   with self.assertRaises(ValueError):self.build([choice])
 def test_forged_system_payload_or_text_never_passes_page_pin(self):
  choices=[dict(system_id=self.sid,revision_id=self.rid,pages=[0])];obj=list(index_objects(self.cat,choices,self.root))[0]
  for changed in (dict(obj,content='forged'),dict(obj,system_id=self.other),dict(obj,project_pack_id=self.pid)):
   with self.assertRaises(ValueError):api.build_index(self.cat,choices,[changed])
 def test_historical_snapshot_survives_system_delete_and_protects_original_pdf(self):
  snapshot=self.build([dict(system_id=self.sid,revision_id=self.rid)]);self.cat.update_system(self.sid,'Renamed',[self.pid]);self.cat.delete_system(self.sid)
  self.assertTrue(api.verify_index(self.cat,snapshot['index_id']));api.activate_index(self.cat,snapshot['index_id']);self.assertEqual(api.search_index(self.cat,snapshot['index_id'],'SystemNeedle')[0]['system_id'],self.sid);self.assertEqual(snapshot['navigation']['systems'][0]['display_name'],'System A')
  with self.assertRaises(ValueError):self.docs.delete_revision(self.rid,confirm=True)
  self.docs.resolve_revision(self.rid).write_bytes(b'changed')
  with self.assertRaises(ValueError):api.verify_index(self.cat,snapshot['index_id'])
 def test_system_selection_metadata_and_resolution_require_exact_live_link(self):
  self.docs.set_primary_revision(document_id=self.did,revision_id=self.rid,system_id=self.sid)
  rows=selection_catalog(self.cat,[self.cat.get_project(self.pid)],[],system_ids=[self.sid]);self.assertEqual(len(rows),1);self.assertEqual(rows[0]['system_id'],self.sid);self.assertEqual(rows[0]['versions'],[]);self.assertEqual(rows[0]['documents'][0]['primary_revision_id'],self.rid)
  selected=resolve_index_choices(self.cat,[dict(system_id=self.sid,revision_id=self.rid,pages=[0])]);self.assertEqual(selected,[dict(system_id=self.sid,revision_id=self.rid,pages=[0])]);self.docs.detach(document_id=self.did,system_id=self.sid)
  with self.assertRaises(ValueError):resolve_index_choices(self.cat,[dict(system_id=self.sid,revision_id=self.rid)])
 def test_relocated_system_snapshot_uses_relative_blob_pin(self):
  snapshot=self.build([dict(system_id=self.sid,revision_id=self.rid)]);moved=self.root/'Moved';shutil.move(str(self.cat.root),moved);cat=Catalog(moved);self.assertTrue(api.verify_index(cat,snapshot['index_id']));self.assertEqual(api.browse_index(cat,snapshot['index_id'],system_id=self.sid)['total'],2)
 def test_same_uuid_in_distinct_owner_namespaces_never_collides(self):
  project=self.cat.register_project('Same UUID project','TIA_PORTAL',{'fixture':'same-uuid'},project_pack_id=self.sid);self.docs.attach(self.sid,self.did)
  snapshot=self.build([dict(system_id=self.sid,revision_id=self.rid),dict(project_pack_id=self.sid,revision_id=self.rid)])
  page=api.browse_index(self.cat,snapshot['index_id']);self.assertEqual(page['total'],4);self.assertEqual(page['project_counts'],{self.sid:2});self.assertEqual(page['system_counts'],{self.sid:2})
 def test_snapshot_revision_source_pin_does_not_silently_follow_changed_metadata(self):
  snapshot=self.build([dict(system_id=self.sid,revision_id=self.rid)]);self.assertTrue(api.verify_index(self.cat,snapshot['index_id']))
  other=self.root/'other.pdf';other.write_bytes(pdf_pages(['OtherSource']));revision=self.docs.import_pdf(other)
  with self.cat._connection(True) as db:db.execute('UPDATE doc_revisions SET sha256=? WHERE revision_id=?',(revision['sha256'],self.rid))
  with self.assertRaises(ValueError):api.verify_index(self.cat,snapshot['index_id'])
 def test_shared_revision_source_is_rehashed_once_per_verify_not_per_owner(self):
  from unittest.mock import patch
  self.docs.attach(self.pid,self.did);snapshot=self.build([dict(system_id=self.sid,revision_id=self.rid),dict(project_pack_id=self.pid,revision_id=self.rid)])
  original=Documents.resolve_revision
  with patch.object(Documents,'resolve_revision',autospec=True,side_effect=lambda docs,rid:original(docs,rid)) as resolve:
   self.assertTrue(api.verify_index(self.cat,snapshot['index_id']));self.assertEqual(resolve.call_count,1)

