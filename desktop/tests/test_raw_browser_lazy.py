import os,unittest,tracemalloc,time
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from pathlib import Path
from PySide6.QtWidgets import QApplication
from factory_desktop.ui.raw_browser import RawBrowser,NODE_ROLE
from factory_desktop.workers.tasks import Tasks

class LazyRawTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def setUp(self):
  self.w=RawBrowser(Path('.'),Tasks());self.addCleanup(self.w.close)
  self.projects=[{'id':'p','name':'Project','machine':'unknown'}]
  self.records=[{'id':f'raw{n}','project_id':'p','name':f'DB{n}','owner':'CPU','software_id':'program'} for n in range(10000)]
  self.w.set_catalog(self.projects,self.records)
 def test_collapsed_catalogue_retains_all_python_nodes_without_thousands_of_qt_items(self):
  self.assertGreaterEqual(len(self.w._nodes),10003)
  self.assertLess(len(self.w._items),10)
  self.assertEqual(len(self.w._raw_ids),10000)
 def test_expansion_materializes_one_level_and_programmatic_child_access_remains_compatible(self):
  root=self.w.model.item(0)
  self.w.view.expand(self.w.proxy.mapFromSource(root.index()));self.app.processEvents()
  self.assertLess(len(self.w._items),10)
  cpu=root.child(0);self.assertEqual(cpu.text(),'CPU')
  program=cpu.child(0);self.assertLess(len(self.w._items),10)
  self.w.view.expand(self.w.proxy.mapFromSource(program.index()));self.app.processEvents()
  self.assertEqual(program.rowCount(),10000)
 def test_select_raw_materializes_ancestors_and_restores_selection_after_refresh(self):
  self.assertTrue(self.w.select_raw('raw9999'));self.assertEqual(self.w.selected_raw()['id'],'raw9999')
  self.w.set_catalog(self.projects,self.records);self.assertEqual(self.w.selected_raw()['id'],'raw9999')
 def test_search_reaches_lazy_leaf_and_restores_user_expansion(self):
  self.assertLess(len(self.w._items),10)
  before=set(self.w._expanded);self.w.search.setText('DB9999')
  self.assertEqual(self.w.proxy.rowCount(),1);self.assertTrue(self.w.select_raw('raw9999'))
  self.w.search.clear();self.assertEqual(self.w._expanded,before)
  self.w.search.setText('does not exist');self.assertEqual(self.w.proxy.rowCount(),0)

 def test_catalog_refresh_retains_search_matches_before_lazy_items_exist(self):
  self.w.search.setText('DB9999');self.assertEqual(self.w.proxy.rowCount(),1)
  self.w.set_catalog(self.projects,self.records)
  self.assertEqual(self.w.search.text(),'DB9999');self.assertEqual(self.w.proxy.rowCount(),1)
