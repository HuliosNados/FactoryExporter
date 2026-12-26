import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import json, tempfile, unittest
from pathlib import Path
from coordinator.files import digest
from factory_desktop.services.tia_raw import _receipt_components
from factory_desktop.ui.projects import project_rows, ProjectModel
from PySide6.QtCore import Qt

class EquipmentTests(unittest.TestCase):
    def test_owner_attributes_and_exact_hardware_ancestry(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); path=root/'objects.jsonl'
            rows=[{'object_id':'hw','attributes':{'TypeName':'TP700 Comfort','OrderNumber':'6AV-test','FirmwareVersion':'1.2'}},
                  {'object_id':'hmi','controller_or_hmi_id':'hmi','parent_id':'hw','role':'HMI',
                   'native_type':'Siemens.Engineering.HW.DeviceItemImpl','attributes':{'Name':'HMI_RT_1'}},
                  {'object_id':'plc','controller_or_hmi_id':'plc','name':'PLC_1','role':'PLC','attributes':{}},
                  {'object_id':'plc2','controller_or_hmi_id':'plc2','name':'PLC_1','role':'PLC','attributes':{}}]
            path.write_text('\n'.join(json.dumps(r) for r in rows),encoding='utf-8')
            receipt={'result':{'files':[{'path':'objects.jsonl','bytes':path.stat().st_size,'sha256':digest(path)}]}}
            # Production receipts use nested report folders.
            receipt['result']['files'][0]['path']='inv/objects.jsonl'
            (root/'inv').mkdir(); path.rename(root/'inv/objects.jsonl')
            result=_receipt_components(root,receipt,{'state':'PARTIAL','details':{}})
            self.assertEqual(len(result),3)
            hmi=next(c for c in result if c['id']=='hmi')
            self.assertEqual((hmi['kind'],hmi['project_name'],hmi['model'],hmi['article'],hmi['firmware']),
                             ('HMI','HMI_RT_1','TP700 Comfort','6AV-test','1.2'))

    def test_unknown_internal_owner_is_neutral_and_ids_deduplicate_only(self):
        p={'id':'p','path':'C:/p.ap17','family':'TIA','components':[
            {'id':'a','name':'PLC','kind':'PLC','model':'CPU 1511','confidence':'VERIFIED'},
            {'id':'b','name':'PLC','kind':'PLC','model':'CPU 1511','confidence':'VERIFIED'},
            {'id':'a','name':'PLC','kind':'PLC','model':'CPU 1511','confidence':'VERIFIED'}]}
        raws=[{'project_id':'p','owner':'c4_64b13099aa2ca2562a450c20','device':'PLC'}]
        row=project_rows([p],raws)[0]
        self.assertEqual(len(row['components']),3)
        model=ProjectModel(); model.replace([row]); model.toggle_expanded(model.index(0,1))
        self.assertEqual(model.visible_rows[1]['display_name'],'CPU 1511')
        self.assertEqual(model.visible_rows[3]['display_name'],'Контроллер')
        self.assertEqual(model.visible_rows[3]['subtitle'],'Модель CPU не определена')
        for i in range(1,4):
            self.assertIsNone(model.data(model.index(i,0),Qt.ItemDataRole.CheckStateRole))

    def test_presentation_never_decodes_article_or_trusts_unverified_model(self):
        from factory_desktop.services.component_metadata import present_component
        self.assertEqual(present_component({'kind':'PLC','article':'6ES7-test','confidence':'VERIFIED'})['title'],
                         'CPU · артикул 6ES7-test')
        view=present_component({'kind':'PLC','project_name':'PLC_1','model':'CPU invented','confidence':'UNKNOWN'})
        self.assertEqual((view['title'],view['subtitle']),('PLC_1','Модель CPU не определена'))

    def test_classic_components_require_pinned_csv_and_preserve_controller_ids(self):
        from factory_desktop.services.component_metadata import classic_components
        from coordinator.classic_legacy import path_key
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); path=root/'STEP7_PROGRAM_INSTANCES.csv'
            path.write_text('ControllerId,ControllerDisplay,ModuleName,OrderNumber,IdentityStatus\na,PLC_1,CPU 313-2 PN/DP,6ES7-test,PROVEN\na,PLC_1,CPU 313-2 PN/DP,6ES7-test,PROVEN\nb,PLC_1,CPU 313-2 PN/DP,6ES7-test,PROVEN\n',encoding='utf-8')
            prior={'output':root,'members':{path_key(path):{'sha256':digest(path),'bytes':path.stat().st_size}}}
            result=classic_components(prior)
            self.assertEqual([c['id'] for c in result],['a','b'])
            self.assertEqual(result[0]['model'],'CPU 313-2 PN/DP')
            path.write_text('changed',encoding='utf-8')
            with self.assertRaises(ValueError):classic_components(prior)

    def test_utf16_classic_four_cpu_identities_with_cpu_suffix_hardware_label(self):
        from factory_desktop.services.component_metadata import classic_components
        from coordinator.classic_legacy import path_key
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); path=root/'STEP7_PROGRAM_INSTANCES.csv'
            path.write_text('ControllerId,ControllerDisplay,ModuleName,OrderNumber,IdentityStatus\na,PLC_1,CPU 315-2 PN/DP,,PROVEN\nb,PLC_1,CPU 315-2 PN/DP,,PROVEN\nc,PLC_3,IM151-8F PN/DP CPU,,PROVEN\nd,PLC_4,CPU 313-2 PN/DP,,PROVEN\na,PLC_1,CPU 315-2 PN/DP,,PROVEN\n',encoding='utf-16')
            prior={'output':root,'members':{path_key(path):{'sha256':digest(path),'bytes':path.stat().st_size}}}
            result=classic_components(prior)
            self.assertEqual([c['id'] for c in result],['a','b','c','d'])
            self.assertEqual(result[2]['model'],'IM151-8F PN/DP CPU')
            self.assertEqual(result[2]['article'],'')

    def test_four_plcs_and_two_hmis_stay_in_one_parent_pack(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);path=root/'inv/objects.jsonl';path.parent.mkdir()
            records=[]
            for identifier,kind,model in (('cpu1','PLC','CPU 1511'),('cpu2','PLC','CPU 1511'),
                                           ('cpu3','PLC','CPU 1512'),('cpu4','PLC','CPU 1513'),
                                           ('hmi1','HMI','TP700 Comfort'),('hmi2','HMI','TP700 Comfort')):
                records.append({'object_id':identifier,'controller_or_hmi_id':identifier,'role':kind,
                                'attributes':{'Name':'Shared name','Model':model}})
            records.append(dict(records[0]))
            path.write_text('\n'.join(json.dumps(r) for r in records),encoding='utf-8')
            receipt={'result':{'files':[{'path':'inv/objects.jsonl','bytes':path.stat().st_size,'sha256':digest(path)}]}}
            components=_receipt_components(root,receipt,{'state':'SUCCEEDED','details':{}})
            row=project_rows([{'id':'pack','path':'C:/pack.ap17','family':'TIA','ready':False,'components':components}])[0]
            self.assertEqual(len(row['components']),6)
            self.assertFalse(row['ready'])
            model=ProjectModel();model.replace([row]);model.toggle_expanded(model.index(0,1))
            self.assertEqual(model.rowCount(),7)
            model.setData(model.index(0,0),Qt.CheckState.Checked,Qt.ItemDataRole.CheckStateRole)
            self.assertEqual(len(model.checked_projects()),1)
            for child in range(1,7):
                self.assertIsNone(model.data(model.index(child,0),Qt.ItemDataRole.CheckStateRole))
                self.assertFalse(model.setData(model.index(child,0),Qt.CheckState.Checked,Qt.ItemDataRole.CheckStateRole))
