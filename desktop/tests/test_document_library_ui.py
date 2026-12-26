import os,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication,QTreeWidgetItem
from test_document_browser import Deferred
from factory_desktop.ui.document_browser import DocumentBrowser

class Docs:
 def __init__(self):self.attached=[];self.deleted=[]
 def list_documents(self,pid=None):return [{'document_id':key,'display_name':key} for key in (['linked'] if pid else ['linked','loose'])]
 def list_revisions(self,key):return [dict(document_id=key,revision_id=key+'-r',source_name=key+'.pdf',created_at='2026-11-21')]
 def list_links(self,key):return [dict(project_pack_id='A',primary_revision_id=None)] if key=='linked' else []
 def attach(self,pid,did):self.attached.append((pid,did))
 def delete_revision(self,rid,confirm=False):self.deleted.append((rid,confirm))

class DocumentLibraryUiTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def setUp(self):
  self.tasks=Deferred();self.docs=Docs();self.w=DocumentBrowser(self.tasks,lambda:self.docs);self.addCleanup(self.w.close)
 def finish(self):
  work,ready,_=self.tasks.calls[-1];ready(work())
 def test_all_library_and_unattached_mode_reach_detached_document(self):
  self.w.refresh('A');self.finish();self.assertEqual(self.w.tree.topLevelItemCount(),1)
  self.w.library_mode.setCurrentText('Вся библиотека');self.finish();self.assertEqual(self.w.tree.topLevelItemCount(),2)
  self.w.library_mode.setCurrentText('Без привязок');self.finish();self.assertEqual(self.w.tree.topLevelItem(0).text(0),'loose');self.assertEqual(self.w.project_id,'A')
  self.w.tree.setCurrentItem(self.w.tree.topLevelItem(0));self.w.attach_selected();self.finish();self.assertEqual(self.docs.attached,[('A','loose')])
 def test_library_without_project_can_delete_unattached_revision_but_not_attach(self):
  from unittest.mock import patch
  from PySide6.QtWidgets import QMessageBox
  self.w.library_mode.setCurrentText('Без привязок');self.w.refresh(None);self.finish()
  self.w.tree.setCurrentItem(self.w.tree.topLevelItem(0).child(0))
  self.w.attach_selected();self.assertEqual(self.docs.attached,[])
  with patch('factory_desktop.ui.document_browser.QMessageBox.question',return_value=QMessageBox.StandardButton.Yes):self.w.delete_revision()
  self.finish();self.assertEqual(self.docs.deleted,[('loose-r',True)])
 def test_no_thumbnail_renders_until_explicitly_enabled_and_clear_invalidates(self):
  from factory_desktop.ui.pdf_thumbnails import PdfThumbnails
  thumbs=PdfThumbnails(self.tasks);self.addCleanup(thumbs.close)
  thumbs.set_document('r',100,lambda:'verified.pdf',('A',1));self.assertEqual(self.tasks.calls,[])
  thumbs.show();self.app.processEvents();self.assertEqual(len(self.tasks.calls),1)
  thumbs.clear_document();self.tasks.calls[0][1]([dict(page_index=n,width=1,height=1,stride=4,pixels=bytes(4),format='BGRX') for n in range(8)])
  self.assertEqual(thumbs.list.count(),0)
 def test_thumbnails_scroll_any_page_and_cache_is_bounded(self):
  from factory_desktop.ui.pdf_thumbnails import PdfThumbnails
  from unittest.mock import patch
  from PySide6.QtTest import QSignalSpy
  thumbs=PdfThumbnails(self.tasks);self.addCleanup(thumbs.close);thumbs.show();self.app.processEvents()
  thumbs.set_document('r',100,lambda:'verified.pdf',('A',1))
  self.assertEqual(thumbs.list.count(),100)
  self.assertGreaterEqual(thumbs.CACHE,40)
  def raster(path,page,**kwargs):return dict(page_index=page,width=1,height=1,stride=4,pixels=bytes(4),format='BGRX')
  with patch('coordinator.pdf_engine.render_page',side_effect=raster) as render:
   self.finish();self.assertLessEqual(render.call_count,thumbs.BATCH)
   thumbs.set_current_page(40);self.finish()
   thumbs.set_current_page(80);self.finish()
   self.assertLessEqual(len(thumbs._cache),thumbs.CACHE)
  spy=QSignalSpy(thumbs.page_selected);thumbs.list.setCurrentRow(82)
  self.assertEqual(spy.at(0)[0],82)

 def test_manual_ocr_is_explicit_cancellable_and_ignores_stale_progress(self):
  from unittest.mock import patch
  item=QTreeWidgetItem(['loose']);item.setData(0,Qt.ItemDataRole.UserRole,{'revision_id':'r','document_id':'loose'})
  self.w.refresh('A');self.w.tree.addTopLevelItem(item);self.w.tree.setCurrentItem(item)
  initial=len(self.tasks.calls)
  with patch('factory_desktop.ui.document_browser.QInputDialog.getItem',return_value=('Текущая страница',True)),patch('factory_desktop.ui.document_browser.QInputDialog.getText',return_value=('eng',True)):
   self.w.manual_ocr()
  self.assertEqual(len(self.tasks.calls),initial+1);self.assertFalse(self.w.ocr.isEnabled())
  work,ready,_=self.tasks.calls[-1]
  self.w.clear_context();self.assertTrue(self.w.ocr.isEnabled())
  ready({'job_id':'old','status':'COMPLETED','message':'obsolete text'})
  self.assertNotIn('obsolete text',self.w.message.text())
  with self.assertRaises(InterruptedError):work()
 def test_thumbnail_list_contains_all_page_numbers_without_changing_current_page(self):
  from factory_desktop.ui.pdf_thumbnails import PdfThumbnails
  thumbs=PdfThumbnails(self.tasks);self.addCleanup(thumbs.close)
  thumbs.set_document('r',1143,lambda:'source',None)
  self.assertEqual(thumbs.list.count(),1143)
  self.assertEqual(thumbs._page,0)
  self.assertEqual(self.tasks.calls,[])

 def test_library_import_and_new_revision_do_not_implicitly_attach(self):
  from unittest.mock import patch
  imported=[]
  self.docs.import_pdf=lambda path,**kwargs:imported.append(kwargs)
  self.w.refresh('A');self.w.library_mode.setCurrentText('Без привязок');self.finish();self.w.tree.setCurrentItem(self.w.tree.topLevelItem(0))
  with patch('factory_desktop.ui.document_browser.QFileDialog.getOpenFileName',return_value=('selected.pdf','PDF')):
   self.w.import_pdf(True);self.finish()
   self.w.import_pdf(False);self.finish()
  self.assertEqual([value['project_ids'] for value in imported],[[],[]])
 def test_changing_library_filter_clears_previous_pdf_and_pending_page(self):
  from PySide6.QtGui import QPixmap
  self.w.refresh('A');self.w._revision='loose-r';self.w._document='loose';self.w.image.setPixmap(QPixmap(2,2))
  self.w.library_mode.setCurrentText('Без привязок')
  self.assertIsNone(self.w._revision);self.assertTrue(self.w.image.pixmap().isNull());self.assertEqual(self.w.project_id,'A')

 def test_successful_revision_deletion_clears_current_pdf_image(self):
  from unittest.mock import patch
  from PySide6.QtGui import QPixmap
  from PySide6.QtWidgets import QMessageBox
  self.w.library_mode.setCurrentText('Без привязок');self.w.refresh(None);self.finish();self.w.tree.setCurrentItem(self.w.tree.topLevelItem(0).child(0))
  self.w._revision='loose-r';self.w.image.setPixmap(QPixmap(2,2))
  with patch('factory_desktop.ui.document_browser.QMessageBox.question',return_value=QMessageBox.StandardButton.Yes):self.w.delete_revision()
  self.finish();self.assertIsNone(self.w._revision);self.assertTrue(self.w.image.pixmap().isNull())

 def test_application_shutdown_cancellation_reaches_manual_ocr_worker(self):
  from unittest.mock import patch
  from factory_desktop.workers.cancellation import bind
  import threading
  item=QTreeWidgetItem(['selected']);item.setData(0,Qt.ItemDataRole.UserRole,{'revision_id':'r','document_id':'d'})
  self.w.refresh('A');self.w.tree.addTopLevelItem(item);self.w.tree.setCurrentItem(item)
  with patch('factory_desktop.ui.document_browser.QInputDialog.getItem',return_value=('Текущая страница',True)),patch('factory_desktop.ui.document_browser.QInputDialog.getText',return_value=('eng',True)):self.w.manual_ocr()
  work=self.tasks.calls[-1][0];cancelled=threading.Event();cancelled.set();bind(cancelled)
  try:
   with patch('coordinator.pack_ocr.run_ocr',side_effect=lambda *args,**kwargs:kwargs['cancel']()):
    with self.assertRaises(InterruptedError):work()
  finally:bind(None)

 def test_thumbnail_cache_bounds_raster_dimensions_as_well_as_count(self):
  from factory_desktop.ui.pdf_thumbnails import PdfThumbnails
  from unittest.mock import patch
  thumbs=PdfThumbnails(self.tasks);self.addCleanup(thumbs.close);thumbs.show();self.app.processEvents();thumbs.set_document('r',1,lambda:'source')
  value=dict(page_index=0,width=200,height=400,stride=800,pixels=bytes(320000),format='BGRX')
  with patch('coordinator.pdf_engine.render_page',return_value=value):self.finish()
  self.assertLessEqual(thumbs._cache[0].width(),96);self.assertLessEqual(thumbs._cache[0].height(),130)

 def test_hiding_thumbnails_cancels_queued_batch_before_any_pdf_read(self):
  from factory_desktop.ui.pdf_thumbnails import PdfThumbnails
  thumbs=PdfThumbnails(self.tasks);self.addCleanup(thumbs.close);thumbs.show();self.app.processEvents();thumbs.set_document('r',100,lambda:'not-read.pdf')
  work=self.tasks.calls[-1][0];thumbs.hide()
  with self.assertRaises(InterruptedError):work()
