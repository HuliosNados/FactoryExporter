"""Windows Qt acceptance for the 05c.1 TIA browser layout and tree.

Run with QT_QPA_PLATFORM=offscreen on the existing Factory Exporter Windows venv.
No Siemens or file modifications needed.
"""
import os
import unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
from PySide6.QtWidgets import QApplication, QPushButton, QLabel
from factory_desktop.ui.raw_preview import RawPreview
from factory_desktop.ui.raw_browser import RawBrowser
from factory_desktop.workers.tasks import Tasks
from factory_desktop.services.tia_smart import parse_document


class Tia05c1QtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def preview(self, xml, native):
        view=RawPreview()
        self.addCleanup(view.close)
        view.resize(610,430)
        view.show()
        raw={'id':'source-id','name':'TIA Object','path':'C:/sealed/obj.xml',
             'metadata':{'tia_inventory_status':'VERIFIED','tia_native_type':native,
                         'tia_native_path':'/Project/Devices[0]/Program/TagTableGroup/Tags[0]'}}
        smart=parse_document(xml,native)
        view.show_artifact(raw,{'format':'XML','text':xml,'path':raw['path'],'smart':smart})
        self.app.processEvents()
        return view

    def test_long_tag_table_reachable_in_short_window(self):
        tags=''.join(f'<SW.Tags.PlcTag><AttributeList><Name>TAG_{i}</Name>'
                     f'<LogicalAddress>%M{i}.0</LogicalAddress><DataTypeName>Bool</DataTypeName>'
                     f'</AttributeList></SW.Tags.PlcTag>' for i in range(90))
        xml='<Document><SW.Tags.PlcTagTable><ObjectList>'+tags+'</ObjectList></SW.Tags.PlcTagTable></Document>'
        viewer=self.preview(xml,'Siemens.Engineering.SW.Tags.PlcTagTable')
        self.assertTrue(viewer._table.isVisible())
        self.assertGreaterEqual(viewer._table.height(),315)
        scroll=viewer._body_scroll.verticalScrollBar()
        self.assertGreater(scroll.maximum(),0)
        scroll.setValue(scroll.maximum())
        self.app.processEvents()
        bottom=viewer._table.mapTo(viewer._body_scroll.viewport(),viewer._table.rect().bottomLeft()).y()
        self.assertLess(bottom,viewer._body_scroll.viewport().height()+80)
        self.assertFalse(viewer._title.isVisible())

    def test_source_tab_is_scrollable_and_restores_engineering_table(self):
        xml='<Document><SW.Tags.PlcTag><AttributeList><Name>STOP</Name></AttributeList></SW.Tags.PlcTag></Document>'
        viewer=self.preview(xml,'Siemens.Engineering.SW.Tags.PlcTag')
        viewer._tia_xml.click();self.app.processEvents()
        self.assertTrue(viewer._tia_xml.isChecked())
        self.assertTrue(viewer._text.isVisible())
        viewer._tia_engineering.click();self.app.processEvents()
        self.assertTrue(viewer._tia_engineering.isChecked())
        self.assertFalse(viewer._text.isVisible())

    def test_provenance_collapsed_but_accessible(self):
        xml='<Document><SW.Tags.PlcTag><AttributeList><Name>STOP</Name></AttributeList></SW.Tags.PlcTag></Document>'
        viewer=self.preview(xml,'Siemens.Engineering.SW.Tags.PlcTag')
        self.assertFalse(viewer._technical_toggle.isChecked())
        self.assertFalse(viewer._technical_text.isVisible())
        viewer._technical_toggle.click()
        self.app.processEvents()
        self.assertTrue(viewer._technical_text.isVisible())
        self.assertIn('Путь в проекте', viewer._technical_text.text())

    def test_unknown_owner_not_a_fake_tree_level_and_table_clickable(self):
        browser=RawBrowser(Path('.'),Tasks())
        self.addCleanup(browser.close)
        raw={'id':'tagtable', 'object_id':'tbl', 'project_id':'p', 'name':'I/O',
             'path':'C:/sealed/I_O.xml',
             'metadata':{'tia_inventory_status':'VERIFIED',
                         'tia_native_type':'Siemens.Engineering.SW.Tags.PlcTagTable',
                         'controller_or_hmi_id':'o_d9e769b941'}}
        browser.set_catalog([{'id':'p','name':'KM68','format':'TIA_PORTAL'}],[raw])
        labels=[n['name'] for n in browser._nodes.values()]
        self.assertNotIn('Контроллер или панель · o_d9e769b941',labels)
        self.assertNotIn('Обзор таблицы · XML',labels)
        table_group = next(node for node in browser._nodes.values() if node['name'] == 'Таблицы тегов')
        self.assertTrue(browser.select_node(table_group))
        index = browser.preview._table.model().index(0, 0)
        self.assertEqual(index.data(), 'I/O')
        browser.preview._table.clicked.emit(index)
        self.assertEqual(browser.selected_raw()['id'], 'tagtable')
        self.assertTrue(browser.select_raw('tagtable'))

if __name__=='__main__':unittest.main()
