import qt_cleanup,unittest,tempfile
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from test_engineering_browser import Deferred
from test_project_pack_navigation import pack

class OperatorUiFollowupTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
 def test_pending_raw_cannot_override_user_system_tab(self):
  from factory_desktop.ui.engineering_browser import EngineeringBrowser
  with tempfile.TemporaryDirectory() as folder:
   tasks=Deferred();browser=EngineeringBrowser(Path(folder),tasks);self.addCleanup(browser.close)
   browser._packs={'many':pack('many',2)};browser.show_versions('many');browser.open_selected()
   completed=tasks.calls[-1][1];browser.project_pack.tabs.setCurrentIndex(3)
   completed(dict(projects=[],raws=[],artifacts={}))
   self.assertIs(browser.stack.currentWidget(),browser.versions_page)
   self.assertEqual(browser.project_pack.tabs.currentIndex(),3)
 def test_opening_single_version_pack_waits_for_explicit_open(self):
  from factory_desktop.ui.engineering_browser import EngineeringBrowser
  from unittest.mock import patch
  with tempfile.TemporaryDirectory() as folder:
   browser=EngineeringBrowser(Path(folder),Deferred());self.addCleanup(browser.close);browser._packs={'single':pack('single',1)}
   with patch.object(browser,'open_version') as opened:browser.open_project('single');opened.assert_not_called()
   self.assertIs(browser.stack.currentWidget(),browser.versions_page)
 def test_pending_raw_cannot_override_document_catalogue(self):
  from factory_desktop.ui.engineering_browser import EngineeringBrowser
  with tempfile.TemporaryDirectory() as folder:
   tasks=Deferred();browser=EngineeringBrowser(Path(folder),tasks);self.addCleanup(browser.close)
   browser._packs={'many':pack('many',2)};browser.show_versions('many');browser.open_selected()
   completed=tasks.calls[-1][1];browser.show_documents();completed(dict(projects=[],raws=[],artifacts={}))
   self.assertIs(browser.stack.currentWidget(),browser.documents)
 def test_metadata_only_heading_stays_compact_at_top(self):
  from factory_desktop.ui.raw_preview import RawPreview
  widget=RawPreview();self.addCleanup(widget.close);widget.resize(760,620);widget.show()
  widget.show_node(dict(kind='controller',name='HMI',preview={}));self.app.processEvents()
  self.assertLess(widget._title.mapTo(widget,widget._title.rect().topLeft()).y(),70)
  self.assertLess(widget._message.mapTo(widget,widget._message.rect().topLeft()).y(),110)
 def test_rack_hidden_in_tree_station_shows_schematic_and_module_properties(self):
  from factory_desktop.ui.raw_browser import RawBrowser
  from PySide6.QtTest import QTest
  module=dict(kind='module',id='m',name='DI32xDC24V',preview={'fields':[('Слот','3'),('Артикул','6ES7-321')]},children=[])
  rack=dict(kind='rack',id='r',name='UR',children=[module],preview={})
  station=dict(kind='station',id='s',name='CPU 317 PN/DP',children=[rack],preview={})
  browser=RawBrowser(Path('.'),Deferred());self.addCleanup(browser.close);browser.resize(1100,700);browser.show()
  browser.set_catalog([dict(id='p',name='KM5')],[],{'p':[station]})
  self.assertFalse(any(node.get('kind')=='rack' for node in browser._nodes.values()))
  selected=next(node for node in browser._nodes.values() if node.get('kind')=='station')
  browser.preview.show_node(selected);self.app.processEvents();diagram=browser.preview.rack_diagram
  self.assertTrue(diagram.isVisible());self.assertEqual(len(diagram.module_buttons),1)
  QTest.mouseClick(diagram.module_buttons[0],Qt.MouseButton.LeftButton)
  self.assertEqual(diagram.module_title.text(),'DI32xDC24V');self.assertTrue(diagram.isVisible());self.assertTrue(diagram.properties.isVisible());self.assertEqual(diagram.selected_node['preview']['fields'],module['preview']['fields'])
 def test_rack_keeps_unknown_slot_order_and_original_nodes(self):
  from factory_desktop.ui.rack_diagram import RackDiagram
  a=dict(name='CPU',preview={'fields':[('Слот','2')]});b=dict(name='Unknown',preview={'fields':[]})
  diagram=RackDiagram();self.addCleanup(diagram.close);diagram.set_racks([dict(name='UR',children=[a,b])])
  self.assertEqual([button.node for button in diagram.module_buttons],[a,b]);diagram.select_module(b);self.assertIs(diagram.selected_node,b)
  self.assertEqual(diagram.selected_caption.text(),'ВЫБРАННЫЙ МОДУЛЬ · СЛОТ —')
  diagram.resize(760,400);diagram.show();diagram.select_module(dict(name='Detailed',preview={'fields':[(str(n),'Value') for n in range(40)]}));self.app.processEvents();self.assertLessEqual(diagram.height(),400);self.assertGreater(diagram.field_scroll.verticalScrollBar().maximum(),0)
  diagram.set_racks([]);self.assertIsNone(diagram.selected_node);self.assertFalse(diagram.field_body.isVisible())
 def test_project_pdf_index_source_drops_previous_system_owner(self):
  from factory_desktop.ui.engineering_browser import EngineeringBrowser
  from unittest.mock import Mock,patch
  with tempfile.TemporaryDirectory() as folder:
   browser=EngineeringBrowser(Path(folder),Deferred());self.addCleanup(browser.close);browser._packs={'many':pack('many',2)}
   browser._catalog=Mock();browser._catalog.get_project.return_value=browser._packs['many'];browser._catalog.get_system.return_value=dict(display_name='Wrong System');browser._current_system='old-system'
   with patch('coordinator.pack_documents.Documents') as factory,patch.object(browser.documents,'refresh'):
    factory.return_value.get_revision.return_value={'sha256':'a'*64}
    browser.open_index_source(dict(project_pack_id='many',revision_id='r',raw_sha256='a'*64))
   self.assertIsNone(browser._current_system)
   browser.show_owner();self.assertIs(browser.stack.currentWidget(),browser.versions_page)
 def test_orphan_document_catalogue_never_shows_stale_project_summary(self):
  from factory_desktop.ui.engineering_browser import EngineeringBrowser
  with tempfile.TemporaryDirectory() as folder:
   browser=EngineeringBrowser(Path(folder),Deferred());self.addCleanup(browser.close);browser._packs={'many':pack('many',2)};browser.show_versions('many')
   browser._current=None;browser._current_system=None;browser.documents._show_view('catalog');browser.stack.setCurrentWidget(browser.documents);browser._page_changed()
   self.assertTrue(browser.project_header.isHidden())
 def test_explicit_system_documents_resets_previous_all_library_filter(self):
  from factory_desktop.ui.engineering_browser import EngineeringBrowser
  from unittest.mock import Mock,patch
  with tempfile.TemporaryDirectory() as folder:
   browser=EngineeringBrowser(Path(folder),Deferred());self.addCleanup(browser.close);browser._current_system='s';browser._catalog=Mock();browser._catalog.get_system.return_value=dict(display_name='System S')
   with patch.object(browser.documents,'refresh'):
    browser.documents.library_mode.setCurrentIndex(1);browser.show_system_documents()
   self.assertEqual(browser.documents.library_mode.currentIndex(),0)
