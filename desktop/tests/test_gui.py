import qt_cleanup
import os, unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from factory_desktop.ui.window import MainWindow

class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app=QApplication.instance() or QApplication([])
    def test_all_sections_and_project_raw_selection(self):
        window=MainWindow(auto_load=False)
        window.show()
        window.apply_snapshot({'schema_version':1,'projects':[{'id':'one','name':'КМ2','machine':'UNKNOWN','format':'TIA','version':'17','raw_count':1,'status':'partial'}],
          'raws':[{'id':'raw-one','project_id':'one','name':'Main','owner':'cpu-a','type':'Block','trust':'PARTIAL','size':12}], 'errors':[], 'jobs':[], 'sources':[], 'warnings':['fixture only'], 'statistics':{}})
        self.assertEqual(window.project_model.rowCount(),1)
        self.assertEqual(window.raw_model.rowCount(),1)
        window.nav.setCurrentRow(0); QTest.qWait(20)
        window.project_table.selectRow(0)
        self.assertEqual(window.selected_project()['id'],'one')
        window.project_search.setText('nothing')
        self.assertEqual(window.project_proxy.rowCount(),0)
        window.project_search.clear()
        window.nav.setCurrentRow(2)
        self.assertTrue(window.raw_browser.select_raw("raw-one"))
        self.assertEqual(window.selected_raw()['id'],'raw-one')
        self.assertEqual(len(window.nav.buttons), 6)
        for n, page in enumerate((1, 3, 2, 7)):
            window.nav.setCurrentRow(n); QTest.qWait(5)
            self.assertEqual(window.pages.currentIndex(), page)
        window.show_page(4)
        self.assertEqual(window.pages.currentIndex(), 4)
        window.set_theme('light'); window.set_theme('dark')
        window.close(); QTest.qWait(20)

if __name__=='__main__': unittest.main()
