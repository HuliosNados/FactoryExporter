import os,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QSignalSpy
from test_document_browser import Deferred
from test_document_library_ui import Docs
from factory_desktop.ui.document_browser import DocumentBrowser

class PdfRestorationTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def setUp(self):
  self.tasks=Deferred();self.w=DocumentBrowser(self.tasks,lambda:Docs());self.addCleanup(self.w.close);self.w.resize(1100,700);self.w.show();self.w.refresh('A');work,done,_=self.tasks.calls[-1];done(work());self.app.processEvents()
 def test_toolbar_edit_fields_remain_readable_under_application_stylesheet(self):
  from factory_desktop.ui.theme import stylesheet
  from PySide6.QtGui import QFontDatabase
  QFontDatabase.addApplicationFont('C:/Windows/Fonts/arial.ttf')
  self.w.setStyleSheet(stylesheet('dark'));self.w._show_view('viewer');self.w.page.setRange(1,1143);self.w.page.setValue(1143);self.w.zoom.setValue(1.25);self.app.processEvents()
  for box in (self.w.page,self.w.zoom):
   self.assertGreaterEqual(box.lineEdit().width(),box.lineEdit().fontMetrics().horizontalAdvance(box.text())+4)
  self.assertFalse(self.w.search.isVisible());self.w.search_toggle.setChecked(True);self.app.processEvents()
  self.assertTrue(self.w.search.isVisible());self.assertTrue(self.w.find_button.isVisible())
 def test_catalogue_then_full_viewer_then_back_preserves_selection(self):
  row=self.w.tree.topLevelItem(0);self.w.tree.setCurrentItem(row);spy=QSignalSpy(self.w.view_changed)
  self.assertEqual(self.w.views.currentWidget(),self.w.catalog_page);self.assertFalse(row.isExpanded())
  self.w.open_item(row);self.app.processEvents()
  self.assertEqual(self.w.views.currentWidget(),self.w.viewer_page);self.assertFalse(self.w.tree.isVisible());self.assertEqual(self.w._revision,'linked-r');self.assertEqual(spy.at(0)[0],'viewer')
  self.w.back_to_documents();self.assertEqual(self.w.views.currentWidget(),self.w.catalog_page);self.assertEqual(self.w.selected()['document_id'],'linked')
 def test_actions_remain_discoverable_in_catalogue_and_viewer_menu(self):
  self.w.tree.setCurrentItem(self.w.tree.topLevelItem(0));menu=self.w.document_menu();labels=[action.text() for action in menu.actions()]
  for label in ('Открыть PDF','История редакций','Новая редакция…','Категория…','Основной документ','Привязать к текущему проекту','Отвязать документ','Распознать скан (OCR)…','Результаты OCR…','Удалить редакцию…'):self.assertIn(label,labels)
 def test_thumbnail_splitter_and_fit_controls_leave_central_width(self):
  self.w.open_item(self.w.tree.topLevelItem(0));self.w.thumbnails_toggle.setChecked(True);self.app.processEvents()
  self.assertTrue(self.w.thumbnails.isVisible());self.assertGreaterEqual(self.w.page_splitter.count(),2);self.assertGreater(self.w.scroll.viewport().width(),600)
  self.w.thumbnails_toggle.setChecked(False);self.assertFalse(self.w.thumbnails.isVisible())
 def test_fit_uses_current_page_geometry_without_backend_writes(self):
  self.w.open_item(self.w.tree.topLevelItem(0));self.w._page_geometry=(600,800);self.w.fit_page('width');self.assertAlmostEqual(self.w.zoom.value(),min(4,round((self.w.scroll.viewport().width()-24)/600,2)),places=2)
  self.w.fit_page('window');self.assertLessEqual(self.w.zoom.value(),self.w.scroll.viewport().height()/800)
 def test_clearing_context_returns_catalogue_and_invalidates_viewer(self):
  self.w.open_item(self.w.tree.topLevelItem(0));self.w.clear_context();self.assertEqual(self.w.views.currentWidget(),self.w.catalog_page);self.assertIsNone(self.w._revision)


class PdfToolbarValues(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def test_percentage_preserves_engine_factor_and_large_page_has_room(self):
  from factory_desktop.ui.document_browser import PercentZoom
  box=PercentZoom();box.setRange(.05,4);box.setDecimals(2);box.setValue(1.25)
  self.assertEqual(box.text(),'125%');self.assertAlmostEqual(box.valueFromText('200%'),2)
  box.lineEdit().setText('75%');box.interpretText();self.assertAlmostEqual(box.value(),.75)
  box.close()
