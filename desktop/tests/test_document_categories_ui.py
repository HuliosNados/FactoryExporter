import os,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from unittest.mock import patch
from PySide6.QtWidgets import QApplication
from test_document_browser import Deferred
from test_document_library_ui import Docs
from factory_desktop.ui.document_browser import DocumentBrowser

class DocumentCategoriesUiTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def setUp(self):
  self.tasks=Deferred();self.docs=Docs();self.w=DocumentBrowser(self.tasks,lambda:self.docs);self.addCleanup(self.w.close)
 def finish(self):
  work,ready,_=self.tasks.calls[-1];ready(work())
 def test_category_and_main_document_are_explicit_separate_actions(self):
  changes=[];self.docs.set_category=lambda *args:changes.append(('category',args));self.docs.set_primary_document=lambda *args:changes.append(('document',args))
  self.w.refresh('A');self.finish();self.w.tree.setCurrentItem(self.w.tree.topLevelItem(0))
  with patch('factory_desktop.ui.document_browser.QInputDialog.getItem',return_value=('Электрика',True)),patch('factory_desktop.ui.document_browser.QInputDialog.getText',return_value=('24V',True)):self.w.edit_category()
  self.finish();self.finish();self.w.tree.setCurrentItem(self.w.tree.topLevelItem(0));self.w.set_primary_document();self.finish()
  self.assertEqual(changes,[('category',('linked','ELECTRICAL','24V')),('document',('A','linked'))])
 def test_running_mutation_remains_busy_until_callback_even_after_context_clear(self):
  self.w.refresh('A');self.finish();self.w.tree.setCurrentItem(self.w.tree.topLevelItem(0));self.w.attach_selected();work,ready,_=self.tasks.calls[-1]
  self.assertTrue(self.w._mutation_running);work();self.w.clear_context();self.assertTrue(self.w._mutation_running);ready(None);self.assertFalse(self.w._mutation_running)
 def test_selected_search_has_exact_revision_scope_and_no_ocr_call(self):
  queries=[];self.docs.search_text=lambda query,**kw:queries.append((query,kw)) or dict(hits=[],gaps=[],truncated=False)
  self.w.refresh('A');self.finish();self.w.tree.setCurrentItem(self.w.tree.topLevelItem(0).child(0));self.w.search_scope.setCurrentIndex(0);self.w.search.setText('X3:14');self.w.find_text();self.finish()
  self.assertEqual(queries[0][0],'X3:14');self.assertEqual(queries[0][1]['revision_id'],'linked-r');self.assertTrue(callable(queries[0][1]['cancel']));self.assertTrue(callable(queries[0][1]['progress']))
 def test_category_layout_at_980_and_1480_has_no_window_minimum_overflow(self):
  for width in (980,1480):
   self.w.resize(width,800);self.w.show();self.app.processEvents();self.assertLessEqual(self.w.minimumSizeHint().width(),980)

