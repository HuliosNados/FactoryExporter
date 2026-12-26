"""Windows Qt acceptance for a bounded graphical projection; no Siemens needed."""
import os
import unittest
import importlib.util

if importlib.util.find_spec('PySide6') is not None:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from factory_desktop.services.tia_smart import parse_document
    from factory_desktop.ui.raw_preview import RawPreview
    from factory_desktop.ui.tia_visual import HmiEvidenceCard, FlgNetEvidenceCard


@unittest.skipUnless(importlib.util.find_spec('PySide6') is not None, 'PySide6 is required for Qt rendering')
class Tia05c2GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def preview(self, xml, native):
        view=RawPreview()
        view.resize(800,580)
        self.addCleanup(view.close)
        view.show()
        raw={'id':'test','name':'Example','path':'C:/sealed/Example.xml',
             'metadata':{'tia_inventory_status':'VERIFIED','tia_native_type':native}}
        prepared={'format':'XML','text':xml,'path':raw['path'],
                  'smart':parse_document(xml,native)}
        view.show_artifact(raw,prepared)
        self.app.processEvents()
        return view

    def test_lad_network_graph_and_source_tab(self):
        xml='''<Document><SW.Blocks.FC><AttributeList><ProgrammingLanguage>LAD</ProgrammingLanguage></AttributeList>
         <ObjectList><SW.Blocks.CompileUnit><AttributeList><NetworkSource><FlgNet>
         <Parts><Part UId="1" Name="Contact"/><Part UId="2" Name="Coil"/></Parts>
         <Wires><Wire UId="3"><NameCon UId="1" Name="out"/><NameCon UId="2" Name="in"/></Wire></Wires>
         </FlgNet></NetworkSource></AttributeList></SW.Blocks.CompileUnit></ObjectList></SW.Blocks.FC></Document>'''
        view=self.preview(xml,'Siemens.Engineering.SW.Blocks.PlcFC')
        self.assertIn('NW01', view._awl.toPlainText())
        view.context_tabs.setCurrentIndex(4)
        self.assertIsInstance(view._tia_visual_panel, FlgNetEvidenceCard)
        self.assertTrue(view._tia_visual_panel.canvas.scene().items())
        self.assertEqual(view._tia_visual_panel.network_choice.count(), 1)
        view.context_tabs.setCurrentIndex(3)
        self.assertIsNone(view._tia_visual_panel)
        self.assertTrue(view._text.isVisible())
        view.context_tabs.setCurrentIndex(0)
        self.assertIn('NW01', view._awl.toPlainText())

    def test_hmi_preview_uses_positioned_source_items(self):
        xml='''<Document><Hmi.Screen.Screen><AttributeList><Width>800</Width><Height>480</Height></AttributeList>
         <ObjectList><Hmi.Screen.Button><AttributeList><Name>Button1</Name><Left>20</Left>
         <Top>30</Top><Width>90</Width><Height>40</Height></AttributeList></Hmi.Screen.Button>
         </ObjectList></Hmi.Screen.Screen></Document>'''
        view=self.preview(xml,'Siemens.Engineering.Hmi.Screen.Screen')
        self.assertEqual([view.context_tabs.tabText(i) for i in range(view.context_tabs.count())],
                         ['Схема экрана', 'Теги и события', '</> XML'])
        self.assertIsInstance(view._tia_visual_panel,HmiEvidenceCard)
        self.assertTrue(view._tia_visual_panel.canvas.scene().items())
        self.assertEqual(view._tia_visual_panel.canvas.scene().sceneRect().width(),820)
        view.context_tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertIsNone(view._tia_visual_panel)
        self.assertEqual(view._table.model().rowCount(),1)

    def test_hmi_without_geometry_does_not_show_fake_canvas(self):
        xml='''<Document><Hmi.Screen.Screen><ObjectList><Hmi.Screen.Button>
         <AttributeList><Name>Button1</Name></AttributeList></Hmi.Screen.Button>
         </ObjectList></Hmi.Screen.Screen></Document>'''
        view=self.preview(xml,'Siemens.Engineering.Hmi.Screen.Screen')
        self.assertIsNone(view._tia_visual_panel)
        self.assertEqual(view._table.model().rowCount(),1)

    def test_scl_uses_network_text_and_source_tab(self):
        xml='''<Document><SW.Blocks.FC><AttributeList><ProgrammingLanguage>SCL</ProgrammingLanguage></AttributeList>
         <ObjectList><SW.Blocks.CompileUnit/></ObjectList></SW.Blocks.FC></Document>'''
        view=self.preview(xml,'Siemens.Engineering.SW.Blocks.PlcFC')
        self.assertIsNone(view._tia_visual_panel)
        self.assertIn('NW01', view._awl.toPlainText())
        self.assertIn('SCL', view._awl.toPlainText())
        view.context_tabs.setCurrentIndex(3)
        self.app.processEvents()
        self.assertTrue(view._text.isVisible())


if __name__=='__main__':unittest.main()
