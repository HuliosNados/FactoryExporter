import os,tempfile,unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import qt_cleanup
from pathlib import Path
from unittest.mock import patch
from PySide6.QtWidgets import QApplication,QWidget
from PySide6.QtCore import Qt
from test_engineering_browser import Deferred

def version(key):return dict(version_id=key,receipt_sha256=key,exported_at='2026-11-21T01:00:00',completeness='COMPLETE',integrity='VERIFIED',size_bytes=1024,is_primary=False)
def pack(pid,count):return dict(project_pack_id=pid,display_name=pid,environment='STEP7_CLASSIC',completeness='COMPLETE',size_bytes=1024,versions=[version(str(n)) for n in range(count)])

class ProjectPackNavigationTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def setUp(self):
  from factory_desktop.ui.engineering_browser import EngineeringBrowser
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.tasks=Deferred();self.w=EngineeringBrowser(Path(self.tmp.name),self.tasks);self.addCleanup(self.w.close);self.w._packs={'single':pack('single',1),'many':pack('many',3)}
 def test_storage_bar_reparentable_and_navigation_hidden_in_catalogue(self):
  self.assertIsInstance(self.w.storage_bar,QWidget);self.assertIsInstance(self.w.navigation,QWidget);self.assertTrue(self.w.navigation.isHidden())
  self.assertLessEqual(self.w.storage_bar.minimumSizeHint().width(),980)
 def test_catalogue_always_opens_overview_until_user_explicitly_opens_raw(self):
  with patch.object(self.w,'open_version') as opened:
   self.w.open_project('single');opened.assert_not_called();self.assertEqual(self.w.stack.currentWidget(),self.w.versions_page)
   self.w.open_selected();opened.assert_called_once();self.assertEqual(opened.call_args.args[0]['version_id'],'0')
  self.w.open_project('many');self.assertEqual(self.w.stack.currentWidget(),self.w.versions_page);self.assertEqual(self.w.versions.topLevelItemCount(),3)
  self.assertEqual(self.w.project_pack.tabs.labels,('Версии RAW','Объекты','Документация','System Pack'))
 def test_pdf_viewer_hides_shared_pack_header_and_address_back_restores(self):
  self.w.show_versions('many');self.w.show_documents();self.w.documents._show_view('viewer');self.assertTrue(self.w.project_header.isHidden())
  self.w.documents.back_to_project.emit();self.assertEqual(self.w.stack.currentWidget(),self.w.versions_page);self.assertFalse(self.w.project_header.isHidden());self.assertEqual(self.w._current,'many')
 def test_library_index_reads_new_catalogue_route_api(self):
  with patch.object(self.w.catalogue,'selected_route',return_value=('project','many','systemA')),patch.object(self.w,'_select_index_sources') as selected:
   self.w.show_library_index();selected.assert_called_once_with(['single','many'],[],system_ids=[]);self.assertIsNone(self.w._current)
 def test_raw_selector_changes_version_exactly_and_breadcrumb_returns_overview(self):
  self.w.show_versions('many');self.w._set_raw_selectors('many',self.w._packs['many']['versions'][1]);self.assertEqual(self.w.raw_version.currentData()['version_id'],'1')
  with patch.object(self.w,'open_version') as opened:self.w.raw_version.setCurrentIndex(2);opened.assert_called_once();self.assertEqual(opened.call_args.args[0]['version_id'],'2')
 def test_pack_context_index_keeps_selected_version_defaults(self):
  self.w.show_versions('many')
  with patch.object(self.w,'_select_index_sources') as selected:
   self.w.show_index();self.assertEqual(selected.call_args.args[0],['many']);self.assertEqual(len(selected.call_args.args[1]),1)
 def test_version_card_ctrl_selection_is_preserved_for_compare(self):
  self.w.show_versions('many');view=self.w.project_pack;view._select(view.versions.topLevelItem(0),False);view._select(view.versions.topLevelItem(1),True)
  self.assertEqual(len(view.versions.selectedItems()),2);self.assertTrue(view.compare.isEnabled())
  self.w.show_versions('many');self.assertEqual(len(view.versions.selectedItems()),2)
  self.assertIsNotNone(view.versions.currentItem(),'Reopening must retain an actionable current version as well as selection')
 def test_delete_group_dialog_keeps_data_and_requires_explicit_confirm(self):
  from factory_desktop.ui.pack_catalogue import SystemRemoval
  from PySide6.QtTest import QSignalSpy,QTest
  dialog=SystemRemoval(dict(system_id='s',display_name='Линия 1',member_project_pack_ids=['single','many']),self.w)
  self.addCleanup(dialog.close);spy=QSignalSpy(dialog.confirmed)
  dialog.show();QTest.mouseClick(dialog.cancel_button,Qt.MouseButton.LeftButton);self.assertEqual(spy.count(),0)
  dialog.show();QTest.mouseClick(dialog.confirm_button,Qt.MouseButton.LeftButton);self.assertEqual(spy.count(),1)
  self.assertIn('2 Project Pack',dialog.notice.text())

