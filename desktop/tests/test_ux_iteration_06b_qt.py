"""Qt offscreen acceptance: full thumbnail navigation and viewer UI, no Siemens activity."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import qt_cleanup
from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

from factory_desktop.ui.pdf_thumbnails import PdfThumbnails
from factory_desktop.ui.document_browser import DocumentBrowser
from test_document_browser import Deferred
from test_document_library_ui import Docs


def raster(path, page, **kwargs):
    return dict(page_index=page, width=1, height=1, stride=4, pixels=bytes(4), format='BGRX')


class Thumb06bQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_thousand_page_model_is_lazy_and_direct_jumps_are_immediate(self):
        tasks=Deferred();thumb=PdfThumbnails(tasks);self.addCleanup(thumb.close)
        thumb.set_document('pdf',1143,lambda:'verified.pdf',('Pack',1))
        self.assertEqual(thumb.list.count(),1143)
        self.assertEqual(tasks.calls,[])
        thumb.resize(192,500);thumb.show();self.app.processEvents()
        self.assertGreaterEqual(len(tasks.calls),1)
        spy=QSignalSpy(thumb.page_selected)
        thumb.set_current_page(499)
        self.assertEqual(thumb.list.currentRow(),499)
        self.assertEqual(thumb.jump.value(),500)
        work,ready,_=tasks.calls[-1]
        with patch('coordinator.pdf_engine.render_page',side_effect=raster) as draw:
            ready(work())
            self.assertGreater(draw.call_count,0)
            self.assertTrue(any(call.args[1]>=490 for call in draw.call_args_list))
        thumb.jump.setValue(200);thumb.jump_button.click()
        self.assertEqual(spy.at(0)[0],199)

    def test_old_revision_callback_does_not_populate_current_page(self):
        tasks=Deferred();thumb=PdfThumbnails(tasks);self.addCleanup(thumb.close)
        thumb.resize(190,550);thumb.show();self.app.processEvents()
        thumb.set_document('first',500,lambda:'a.pdf',('a',))
        work,ready,_=tasks.calls[-1]
        thumb.set_document('second',500,lambda:'b.pdf',('b',),current_page=399)
        with patch('coordinator.pdf_engine.render_page',side_effect=raster):
            with self.assertRaises(InterruptedError):work()
            ready([raster(None,0)])
        self.assertEqual(thumb.list.count(),500)
        self.assertEqual(thumb.list.currentRow(),399)
        self.assertNotIn(0,thumb._cache)

    def test_48_page_cache_and_eviction_also_clear_list_icons(self):
        tasks=Deferred();thumb=PdfThumbnails(tasks);self.addCleanup(thumb.close)
        thumb.resize(190,550);thumb.show();self.app.processEvents()
        thumb.set_document('r',800,lambda:'verified.pdf')
        with patch('coordinator.pdf_engine.render_page',side_effect=raster):
            for target in (0,50,100,150,200,250,300):
                thumb.set_current_page(target)
                work,ready,_=tasks.calls[-1];ready(work())
        self.assertGreaterEqual(thumb.CACHE,40)
        self.assertLessEqual(len(thumb._cache),48)
        self.assertTrue(thumb.list.item(0).icon().isNull())
        self.assertTrue(thumb.list.item(300).icon() is not None)


class Viewer06bQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.tasks=Deferred();self.w=DocumentBrowser(self.tasks,lambda:Docs());self.addCleanup(self.w.close)
        self.w.resize(980,720);self.w.show();self.w.refresh('A')
        work,ready,_=self.tasks.calls[-1];ready(work());self.app.processEvents()

    def test_search_is_folded_and_fit_controls_remain_accessible_at_980px(self):
        self.w.open_item(self.w.tree.topLevelItem(0));self.app.processEvents()
        self.assertEqual(self.w.zoom_mode.currentText(),'В окне')
        self.assertFalse(self.w.search_controls.isVisible())
        self.w.search_toggle.click();self.app.processEvents()
        self.assertTrue(self.w.search_controls.isVisible())
        self.assertTrue(self.w.find_button.isVisible())
        self.w.search_toggle.click();self.app.processEvents()
        self.assertFalse(self.w.search_controls.isVisible())
        self.w.zoom.setValue(1.7)
        self.assertEqual(self.w.zoom_mode.currentText(),'Вручную')
        self.w.fit_page('width')
        self.assertEqual(self.w.zoom_mode.currentText(),'По ширине')
        self.assertLessEqual(self.w.minimumSizeHint().width(),980)

    def test_return_to_catalog_and_reopen_remembers_page_and_scale(self):
        item=self.w.tree.topLevelItem(0)
        self.w.open_item(item);self.w.page.setRange(1,1143)
        self.w.page.setValue(200);self.w.zoom.setValue(1.5)
        self.w.back_to_documents();self.w.open_item(item)
        self.assertEqual(self.w.page.value(),200)
        self.assertAlmostEqual(self.w.zoom.value(),1.5)
        self.assertIsNone(self.w._fit_mode)


if __name__=='__main__':unittest.main()
