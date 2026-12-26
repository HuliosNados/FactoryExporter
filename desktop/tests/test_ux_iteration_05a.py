"""Windows/offscreen GUI acceptance; no real library or Siemens calls."""
import os, unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from factory_desktop.ui.ui_kit import LoadingIndicator
from factory_desktop.ui.index_browser import IndexBrowser
from factory_desktop.ui.raw_preview import RawPreview
from factory_desktop.ui.engineering_browser import EngineeringBrowser
from pathlib import Path
from test_engineering_browser import Deferred
from test_project_pack_navigation import pack
class UXIteration05a(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_loading_lifecycle(self):
        w=LoadingIndicator();self.addCleanup(w.close);w.start('Чтение','RAW');self.assertFalse(w.isHidden());self.assertTrue(w._clock.isActive());w.finish();self.assertTrue(w.isHidden());self.assertFalse(w._clock.isActive())
    def test_preview_clears_loading_on_failure(self):
        w=RawPreview();self.addCleanup(w.close);w.set_loading('DB100');self.assertFalse(w.loading.isHidden());w.show_message('DB100','Ошибка');self.assertTrue(w.loading.isHidden())
    def test_cancelled_navigation_removes_pending_notice(self):
        tasks=Deferred();w=EngineeringBrowser(Path('.'),tasks);self.addCleanup(w.close);w._packs={'many':pack('many',2)};w.show_versions('many');w.open_selected();self.assertFalse(w.read_activity.isHidden());w.show_catalogue();self.assertTrue(w.read_activity.isHidden());tasks.calls[-1][2]('late error');self.assertTrue(w.read_activity.isHidden())
    def test_modal_build_dialog_leaves_compact_header_and_explorer_in_place(self):
        w=IndexBrowser(Deferred(),lambda:None,lambda c:[],lambda c,x:[]);self.addCleanup(w.close);w.resize(1100,700);w.show();self.app.processEvents()
        explorer=w.split.geometry();self.assertLessEqual(explorer.top(),110);self.assertTrue(w.build_dialog.isHidden())
        w.new_snapshot.click();self.app.processEvents()
        self.assertTrue(w.build_dialog.isVisible());self.assertTrue(w.build_dialog.isModal());self.assertEqual(w.split.geometry(),explorer)
        QTest.keyClick(w.build_dialog,Qt.Key.Key_Escape);self.app.processEvents()
        self.assertTrue(w.build_dialog.isHidden());self.assertEqual(w.split.geometry(),explorer)
    def test_reopening_build_dialog_preserves_pending_choices_without_starting_work(self):
        tasks=Deferred();w=IndexBrowser(tasks,lambda:None,lambda c:[],lambda c,x:[]);self.addCleanup(w.close);w.show()
        w.new_snapshot.click();w.set_selection_count(2,1);w.build_dialog.reject();w.new_snapshot.click()
        self.assertTrue(w.build_dialog.isVisible());self.assertEqual(w.selection_metrics[2].text(),'2')
        self.assertEqual(tasks.calls,[]);self.assertTrue(w.build_panel.isHidden())
