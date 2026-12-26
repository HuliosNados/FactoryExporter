"""Pure service-level UX05c1 tests: no Siemens or Qt dependencies."""
import unittest
from factory_desktop.services.tia_smart import project_tree, parse_document

class TiaSmart05c1DataTests(unittest.TestCase):
    def raw(self, name, native_type, owner_id='opaque-271', owner_name=''):
        return {
            'id': name, 'name': name, 'path': 'C:/sealed/'+name+'.xml',
            'metadata': {
                'tia_native_type': native_type,
                'controller_or_hmi_id':owner_id,
                'tia_owner_name':owner_name,
                'tia_inventory_status':'VERIFIED'
            }
        }
    def walk(self, nodes):
        for node in nodes:
            yield node
            yield from self.walk(node.get('children',[]))

    def test_unknown_owner_id_is_not_presented_as_a_fake_controller(self):
        tree=project_tree([self.raw('START','Siemens.Engineering.SW.Tags.PlcTag')])
        labels=[n['name'] for n in self.walk(tree)]
        self.assertNotIn('Контроллер или панель · opaque-271', labels)
        self.assertNotIn('opaque-271', labels)
        self.assertIn('Контроллеры PLC', labels)
        self.assertIn('START',labels)

    def test_verified_owner_is_preserved(self):
        tree=project_tree([self.raw('START','Siemens.Engineering.SW.Tags.PlcTag',owner_name='CPU 1516')])
        labels=[n['name'] for n in self.walk(tree)]
        self.assertIn('CPU 1516',labels)

    def test_block_does_not_offer_unhelpful_network_subtree(self):
        tree=project_tree([self.raw('FB10','Siemens.Engineering.SW.Blocks.PlcFB')])
        block=next(n for n in self.walk(tree) if n['kind']=='block')
        self.assertNotIn('lazy',block)

    def test_clickable_table_has_no_extra_xml_overview_level(self):
        table={'object_id':'table-one','name':'Inputs','native_type':'Siemens.Engineering.SW.Tags.PlcTagTable'}
        root=self.raw('Inputs','Siemens.Engineering.SW.Tags.PlcTagTable',owner_id='plc-1',owner_name='CPU_1')
        root['object_id']='table-one'
        child=self.raw('START','Siemens.Engineering.SW.Tags.PlcTag',owner_id='plc-1',owner_name='CPU_1')
        child['metadata']['tia_lineage']=[table]
        tree=project_tree([child,root])
        nodes=list(self.walk(tree))
        names=[n['name'] for n in nodes]
        self.assertNotIn('Обзор таблицы · XML',names)
        table_node=next(n for n in nodes if n['name']=='Inputs')
        self.assertEqual(table_node['kind'],'block')
        self.assertEqual(table_node['preview']['id'],'Inputs')
        self.assertEqual(table_node['children'],[])
        self.assertNotIn('lazy',table_node)
        self.assertEqual(tree[0]['preview']['fields'][0][1],'1')
        sources=next(n for n in nodes if n['name']=='Исходные файлы RAW (архив)')
        self.assertEqual([n['name'] for n in sources['children']],['START'])

    def test_flgnet_contains_a_real_summary_only_if_parts_and_wires_exist(self):
        xml='''<Document><SW.Blocks.FB><AttributeList>
          <ProgrammingLanguage>LAD</ProgrammingLanguage></AttributeList>
          <ObjectList><SW.Blocks.CompileUnit><AttributeList><NetworkSource>
            <FlgNet><Parts><Part UId="1" Name="Contact"/></Parts><Wires><Wire UId="2"/></Wires></FlgNet>
          </NetworkSource></AttributeList></SW.Blocks.CompileUnit></ObjectList>
        </SW.Blocks.FB></Document>'''
        p=parse_document(xml,'Siemens.Engineering.SW.Blocks.PlcFB')
        self.assertEqual(p['network_rows'][0][3:], ['1','1'])
        self.assertEqual(p['network_columns'][0],'№')
        self.assertEqual(p['fields'][-1],('Сетей в XML','1'))

    def test_empty_network_does_not_make_a_fake_network_table(self):
        xml='''<Document><SW.Blocks.FB><ObjectList><SW.Blocks.CompileUnit>
          <AttributeList><NetworkSource><FlgNet><Parts/></FlgNet></NetworkSource></AttributeList>
          </SW.Blocks.CompileUnit></ObjectList></SW.Blocks.FB></Document>'''
        p=parse_document(xml,'Siemens.Engineering.SW.Blocks.PlcFB')
        self.assertNotIn('network_rows',p)
        self.assertEqual(len(p['children']),1) # raw extraction API retained

if __name__=='__main__': unittest.main()
