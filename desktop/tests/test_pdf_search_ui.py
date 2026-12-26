import os,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtWidgets import QApplication
from test_document_browser import Deferred
from test_document_library_ui import Docs
from factory_desktop.ui.document_browser import DocumentBrowser

HIT=dict(display_name='Linked',source_name='linked.pdf',revision_id='linked-r',document_id='linked',source_sha256='a'*64,query='X3:14',page_index=2,page_number=3,source='EMBEDDED_TEXT',snippet='X3:14',rectangles=[],coordinate_space=None)

class PdfSearchUiTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def setUp(self):
  self.tasks=Deferred();self.docs=Docs();self.w=DocumentBrowser(self.tasks,lambda:self.docs);self.addCleanup(self.w.close);self.w.refresh('A');work,done,_=self.tasks.calls[-1];done(work());self.w.open_item(self.w.tree.topLevelItem(0));self.w.search.setText('X3:14')
 def test_zoom_during_search_does_not_discard_valid_search_results(self):
  self.w.find_text();search=self.tasks.calls[-1];self.w.zoom.setValue(1.25)
  search[1](dict(hits=[HIT],gaps=[],truncated=False,pages_scanned=10,text_pages=10,total_pages=10))
  self.assertEqual(self.w.results.topLevelItemCount(),1)
 def test_no_text_and_no_match_have_distinct_human_messages(self):
  self.w.find_text();self.tasks.calls[-1][1](dict(hits=[],gaps=[],truncated=False,pages_scanned=1143,total_pages=1143,text_pages=1143));self.assertIn('не найден',self.w.search_status.text().lower());self.assertNotIn('нужен OCR',self.w.search_status.text())
  self.w.find_text();self.tasks.calls[-1][1](dict(hits=[],gaps=[],truncated=False,pages_scanned=10,total_pages=10,text_pages=0));self.assertIn('OCR',self.w.search_status.text());self.assertIn('текст',self.w.search_status.text())
 def test_cancel_is_explicit_and_progress_survives_render(self):
  self.w.find_text();self.assertTrue(self.w._search_running);self.w.cancel_search();self.assertTrue(self.w._search_cancel.is_set())
  self.tasks.calls[-1][1](dict(hits=[],gaps=[],truncated=False,cancelled=True,pages_scanned=2,total_pages=1143,text_pages=2));self.assertIn('отмен',self.w.search_status.text().lower());self.assertIn('2',self.w.search_status.text());self.assertFalse(self.w._search_running)
 def test_next_result_opens_exact_page_and_context_clear_rejects_old_result(self):
  self.w.find_text();ready=self.tasks.calls[-1][1];ready(dict(hits=[HIT],gaps=[],truncated=False,pages_scanned=3,total_pages=3,text_pages=3))
  self.w.next_result(1);self.assertEqual(self.w.page.value(),3);self.assertEqual(self.w._search_hit['revision_id'],'linked-r')
  self.w.clear_context();ready(dict(hits=[HIT],gaps=[],truncated=False));self.assertEqual(self.w.results.topLevelItemCount(),0)
 def test_partial_progress_results_are_visible_and_ocr_nomatch_does_not_demand_new_ocr(self):
  self.w.find_text();scope=self.w._scope();self.w._show_search_progress(dict(ui_scope=scope,ui_serial=self.w._search_serial,pages_scanned=1,total_pages=1143,hits=1,page_hits=[HIT]));self.assertEqual(self.w.results.topLevelItemCount(),1)
  self.tasks.calls[-1][1](dict(hits=[],gaps=[],truncated=False,pages_scanned=1,total_pages=1,text_pages=0,ocr_pages_checked=1));self.assertIn('не найден',self.w.search_status.text().lower());self.assertIn('сохранённый OCR',self.w.search_status.text());self.assertNotIn('нужен ручной OCR',self.w.search_status.text())

