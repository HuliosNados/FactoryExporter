"""Iteration 05c.1a: tables remain compact without losing exact tag sources."""
import unittest
from factory_desktop.services.tia_smart import project_tree, parse_document

class TiaCompactTreeTests(unittest.TestCase):
    def test_verified_members_not_nested_under_plc_table(self):
        owner='Siemens.Engineering.SW.Tags.PlcTagTable'
        table={'id':'t','object_id':'table-1','name':'I/O','path':'C:/raw/table.xml',
               'metadata':{'tia_native_type':owner,'tia_inventory_status':'VERIFIED'}}
        tag={'id':'tag','name':'START','path':'C:/raw/tag.xml',
             'metadata':{'tia_native_type':'Siemens.Engineering.SW.Tags.PlcTag',
                         'tia_lineage':[{'object_id':'table-1','name':'I/O','native_type':owner}],
                         'tia_inventory_status':'VERIFIED'}}
        roots=project_tree([tag,table])
        def walk(rows):
            for row in rows:
                yield row
                yield from walk(row.get('children',()))
        nodes=list(walk(roots))
        main=next(n for n in nodes if n['id']=='t')
        self.assertEqual(main['children'],[])
        self.assertNotIn('lazy',main)
        self.assertEqual(sum(n['id']=='tag' for n in nodes),1)
        source=next(n for n in nodes if n['name']=='Исходные файлы RAW (архив)')
        self.assertEqual(source['children'][0]['preview']['id'],'tag')

    def test_xml_network_count_preserved_without_guessed_meanings(self):
        xml=('<Document><SW.Blocks.FC><AttributeList>'
             '<ProgrammingLanguage>LAD</ProgrammingLanguage></AttributeList>'
             '<ObjectList><SW.Blocks.CompileUnit/><SW.Blocks.CompileUnit/>'
             '</ObjectList></SW.Blocks.FC></Document>')
        parsed=parse_document(xml,'Siemens.Engineering.SW.Blocks.PlcFC')
        self.assertIn(('Сетей в XML','2'),parsed['fields'])
        self.assertNotIn('network_rows',parsed)

if __name__=='__main__':unittest.main()
