import os,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtWidgets import QApplication
from test_document_browser import Deferred
from test_document_library_ui import Docs
from factory_desktop.ui.document_browser import DocumentBrowser

class SystemDocs(Docs):
 def __init__(self):super().__init__();self.reads=[];self.writes=[]
 def list_documents(self,pid=None,*,system_id=None):self.reads.append((pid,system_id));return [dict(document_id='scheme',display_name='System drawing')]
 def list_revisions(self,did):return [dict(document_id=did,revision_id='scheme-r',source_name='System.pdf',created_at='2026-11-21',page_count=4)]
 def list_links(self,did):return []
 def list_system_links(self,did):return [dict(system_id='S',primary_revision_id='scheme-r')]
 def attach(self,pid=None,did=None,*,system_id=None):self.writes.append(('attach',pid,did,system_id))
 def set_primary_revision(self,pid=None,did=None,rid=None,*,system_id=None):self.writes.append(('revision',pid,did,rid,system_id))

class PdfSystemContextTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def setUp(self):self.tasks=Deferred();self.docs=SystemDocs();self.w=DocumentBrowser(self.tasks,lambda:self.docs);self.addCleanup(self.w.close)
 def finish(self):work,done,_=self.tasks.calls[-1];done(work())
 def test_system_is_never_passed_as_project_and_callbacks_guard_cross_system(self):
  self.w.refresh(None,system_id='S');self.finish();self.w.set_owner_name('Line A');self.assertEqual(self.docs.reads,[(None,'S')]);self.assertIsNone(self.w.project_id);self.assertEqual(self.w.system_id,'S')
  self.w.tree.setCurrentItem(self.w.tree.topLevelItem(0));self.w.attach_selected();self.finish();self.assertEqual(self.docs.writes,[('attach',None,'scheme','S')])
  self.finish();self.assertEqual(self.w.owner_back.text(),'Line A');self.w.open_item(self.w.tree.topLevelItem(0));self.w.set_primary();old=self.tasks.calls[-1]
  self.w.refresh(None,system_id='T');old[1](None);self.assertEqual(self.w.system_id,'T');self.assertIsNone(self.w._revision)
 def test_unattached_filter_counts_system_links_and_navigation_has_direct_catalogue(self):
  self.w.refresh(None,system_id='S');self.finish();self.w.library_mode.setCurrentIndex(2);self.finish();self.assertEqual(self.w.tree.topLevelItemCount(),0)
  from PySide6.QtTest import QSignalSpy
  spy=QSignalSpy(self.w.back_to_catalogue);self.w.back_to_catalogue.emit();self.assertEqual(spy.count(),1)
 def test_actual_system_only_pdf_search_uses_exact_system_provenance(self):
  import tempfile
  from pathlib import Path
  from coordinator.pack_catalog import initialise
  from coordinator.pack_documents import Documents
  from test_pack_documents import pdf_bytes
  with tempfile.TemporaryDirectory() as temporary:
   root=Path(temporary);catalog=initialise(root/'Library');pid=catalog.register_project('A','TIA',{'fixture':'A'})['project_pack_id'];sid=catalog.create_system('Line',[pid])['system_id'];docs=Documents(catalog);source=root/'drawing.pdf';source.write_bytes(pdf_bytes('SYSTEM_LITERAL'));revision=docs.import_pdf(source,system_ids=[sid])
   self.w.documents=lambda:docs;self.w.write_documents=lambda:docs;self.w.refresh(None,system_id=sid);self.finish();self.w.open_item(self.w.tree.topLevelItem(0));self.w.search.setText('SYSTEM_LITERAL');self.w.find_text();self.finish()
   hit=self.w.results.topLevelItem(0).data(0,256);self.assertEqual(hit['system_id'],sid);self.assertEqual(hit['revision_id'],revision['revision_id']);self.assertNotIn('project_pack_id',hit);self.assertEqual(docs.list_links(revision['document_id']),[])

