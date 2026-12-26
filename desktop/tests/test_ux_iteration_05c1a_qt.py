"""Windows Qt acceptance: compact TIA table and source tabs in UX05c.1a."""
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtWidgets import QApplication

from factory_desktop.services.tia_smart import parse_document
from factory_desktop.ui.raw_preview import RawPreview


class Tia05c2QtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def preview(self,xml,native):
        view=RawPreview()
        self.addCleanup(view.close)
        view.resize(650,490)
        view.show()
        raw={'id':'sample','name':'TIA Object','path':'C:/sealed/sample.xml',
             'metadata':{'tia_inventory_status':'VERIFIED','tia_native_type':native}}
        smart=parse_document(xml,native)
        view.show_artifact(raw,{'format':'XML','text':xml,'path':raw['path'],'smart':smart})
        self.app.processEvents()
        return view

    def test_one_interface_row_does_not_leave_blank_table_viewport(self):
        xml=('''<Document><SW.Blocks.FC><AttributeList><ProgrammingLanguage>LAD</ProgrammingLanguage></AttributeList>'''
             '''<ObjectList><Sections><Section Name="Return"><Member Name="Ret_Val" Datatype="Void"/>'''
             '''</Section></Sections></ObjectList></SW.Blocks.FC></Document>''')
        viewer=self.preview(xml,'Siemens.Engineering.SW.Blocks.PlcFC')
        self.assertEqual(viewer._table.model().rowCount(),1)
        self.assertLess(viewer._table.height(),130)
        self.assertGreater(viewer._table.height(),60)
        self.assertIsNone(getattr(viewer,'_tia_network_panel',None))

    def test_large_table_keeps_scrollable_viewport_and_query_compacts(self):
        tags=''.join('<SW.Tags.PlcTag><AttributeList><Name>TAG_'+str(i)+'</Name>'
                     '</AttributeList></SW.Tags.PlcTag>' for i in range(90))
        xml='<Document><SW.Tags.PlcTagTable><ObjectList>'+tags+'</ObjectList></SW.Tags.PlcTagTable></Document>'
        viewer=self.preview(xml,'Siemens.Engineering.SW.Tags.PlcTagTable')
        self.assertGreaterEqual(viewer._table.height(),315)
        viewer.table_search.setText('TAG_59')
        self.app.processEvents()
        self.assertLess(viewer._table.height(),315)
        viewer.table_search.setText('NO_SUCH_TAG')
        self.app.processEvents()
        self.assertEqual(viewer._table.model().rowCount(),0)
        self.assertLess(viewer._table.height(),130)

    def test_tia_buttons_have_room_for_full_russian_labels(self):
        xml='<Document><SW.Tags.PlcTag><AttributeList><Name>STOP</Name></AttributeList></SW.Tags.PlcTag></Document>'
        viewer=self.preview(xml,'Siemens.Engineering.SW.Tags.PlcTag')
        self.assertGreaterEqual(viewer._tia_engineering.width(),168)
        self.assertGreaterEqual(viewer._tia_xml.width(),144)
        viewer._tia_xml.click();self.app.processEvents()
        self.assertTrue(viewer._text.isVisible())
        viewer._tia_engineering.click();self.app.processEvents()
        self.assertTrue(viewer._tia_engineering.isChecked())

    def test_block_network_count_remains_but_no_sprawling_xml_statistics(self):
        xml=('''<Document><SW.Blocks.FC><ObjectList><SW.Blocks.CompileUnit>'''
             '''<AttributeList><NetworkSource><FlgNet><Parts><Part UId="1"/></Parts>'''
             '''<Wires><Wire UId="2"/></Wires></FlgNet></NetworkSource></AttributeList>'''
             '''</SW.Blocks.CompileUnit></ObjectList></SW.Blocks.FC></Document>''')
        viewer=self.preview(xml,'Siemens.Engineering.SW.Blocks.PlcFC')
        self.assertIsNone(getattr(viewer,'_tia_network_panel',None))
        self.assertTrue(any(name=='Сетей в XML' for name,value in viewer._tia_payload[1]['smart']['fields']))


if __name__=='__main__':
    unittest.main()
