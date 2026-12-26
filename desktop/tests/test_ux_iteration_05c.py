"""Windows/Qt acceptance for TIA Smart Browser 05c.

Run using the installed Windows PySide6 environment; no Siemens launch needed.
"""
import os
import unittest
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
from PySide6.QtWidgets import QApplication, QLabel
from factory_desktop.ui.raw_browser import RawBrowser
from factory_desktop.ui.raw_preview import RawPreview
from factory_desktop.ui.theme import stylesheet
from factory_desktop.workers.tasks import Tasks
from factory_desktop.services.tia_smart import parse_document


class SmartBrowserQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def test_tree_groups_multiple_tables_and_unknown_ownership(self):
        browser=RawBrowser(Path('.'),Tasks());self.addCleanup(browser.close)
        project={'id':'p','name':'KM68','format':'TIA_PORTAL'}
        def raw(name,native,owner_id='plc',lineage=()):
            return {'id':name,'project_id':'p','name':name,'path':'C:/readonly/'+name+'.xml',
                'metadata':{'tia_native_type':native,'tia_inventory_status':'VERIFIED',
                    'tia_owner_name':'PLC_1' if owner_id else '',
                    'controller_or_hmi_id':owner_id,'tia_lineage':list(lineage)}}
        table_a={'object_id':'tbl_a','name':'Inputs','native_type':'Siemens.Engineering.SW.Tags.PlcTagTable'}
        table_b={'object_id':'tbl_b','name':'Outputs','native_type':'Siemens.Engineering.SW.Tags.PlcTagTable'}
        records=[raw('START','Siemens.Engineering.SW.Tags.PlcTag',lineage=[table_a]),
            raw('STOP','Siemens.Engineering.SW.Tags.PlcTag',lineage=[table_b]),
            raw('UNLINKED','Siemens.Engineering.SW.Tags.PlcTag'),
            raw('SYS','Siemens.Engineering.HW.Device',owner_id=None)]
        browser.set_catalog([project],records)
        labels=[node['name'] for node in browser._nodes.values()]
        # An inventory tag with a proven parent but without the table's own
        # exported XML cannot form an interactive table. Keep its exact file
        # accessible, without creating an empty table branch.
        for item in ('Контроллеры PLC','Таблицы тегов','Теги без установленной таблицы',
                     'Аппаратная конфигурация','Исходные файлы RAW (архив)'):
            self.assertIn(item,labels)
        self.assertNotIn('Inputs',labels)
        self.assertNotIn('Outputs',labels)
        self.assertTrue(browser.select_raw('START'))
        self.assertEqual(browser.selected_raw()['id'],'START')
        browser.search.setText('UNLINKED')
        self.assertEqual(browser.proxy.rowCount(),1)

    def test_engineering_and_original_xml_share_one_verified_raw(self):
        viewer=RawPreview();self.addCleanup(viewer.close)
        viewer.show();self.app.processEvents()
        text='<Document><SW.Tags.PlcTag><AttributeList><Name>STOP</Name></AttributeList></SW.Tags.PlcTag></Document>'
        record={'id':'stop','name':'STOP · PlcTag','path':'C:/sealed/STOP.xml',
                'metadata':{'tia_native_type':'Siemens.Engineering.SW.Tags.PlcTag','tia_inventory_status':'VERIFIED'}}
        viewer.show_artifact(record,{'format':'XML','text':text,'path':record['path'],
                                    'smart':parse_document(text,record['metadata']['tia_native_type'])})
        self.assertTrue(viewer._tia_engineering.isChecked())
        self.assertTrue(viewer._tia_header.isVisible())
        self.assertTrue(viewer._cards.isVisible())
        viewer._tia_xml.click();self.app.processEvents()
        self.assertTrue(viewer._tia_xml.isChecked())
        self.assertIn('<Document>',viewer._text.toPlainText())
        viewer._tia_engineering.click();self.app.processEvents()
        self.assertTrue(viewer._tia_engineering.isChecked())
        self.assertTrue(any(label.text()=='Имя' for label in viewer._cards.widget().findChildren(QLabel)))

    def test_light_theme_uses_white_mark_for_dark_teal_checked_box(self):
        style=stylesheet('light')
        self.assertIn('checkmark_light.svg',style)
        self.assertIn('background:#00675F',style)
        self.assertIn('image:url(',style)

if __name__=='__main__':unittest.main()
