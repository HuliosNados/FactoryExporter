"""Experiment on documented FlgNet shapes; NOT validation on user's TIA projects."""
import unittest
import xml.etree.ElementTree as ET
from factory_desktop.services.tia_visual import extract_block_networks
from factory_desktop.services.tia_topology import analyze_lad_topology, topology_text
from factory_desktop.services.tia_smart import project_tree


# This example uses the exact documented Powerrail / NameCon / IdentCon
# relationship shape, with independent made-up variable names.
XML = '''<Document><SW.Blocks.FC><AttributeList><ProgrammingLanguage>LAD</ProgrammingLanguage></AttributeList>
<ObjectList><SW.Blocks.CompileUnit><AttributeList><NetworkSource>
<FlgNet xmlns="http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v5">
<Parts>
  <Access Scope="LocalVariable" UId="21"><Symbol><Component Name="StartButton"/></Symbol></Access>
  <Access Scope="LocalVariable" UId="22"><Symbol><Component Name="MotorEnabled"/></Symbol></Access>
  <Part Name="Contact" UId="23"/><Part Name="Coil" UId="24"/>
</Parts>
<Wires>
 <Wire UId="25"><Powerrail/><NameCon UId="23" Name="in"/></Wire>
 <Wire UId="26"><IdentCon UId="21"/><NameCon UId="23" Name="operand"/></Wire>
 <Wire UId="27"><NameCon UId="23" Name="out"/><NameCon UId="24" Name="in"/></Wire>
 <Wire UId="28"><IdentCon UId="22"/><NameCon UId="24" Name="operand"/></Wire>
</Wires></FlgNet></NetworkSource></AttributeList></SW.Blocks.CompileUnit></ObjectList>
</SW.Blocks.FC></Document>'''


def net(xml=XML, language='LAD'):
    return extract_block_networks(ET.fromstring(xml), language)[0]


class Tia05c5TopologyTests(unittest.TestCase):
    def test_simple_lad_can_be_displayed_from_true_pins(self):
        result = analyze_lad_topology(net())
        self.assertEqual(result['status'], 'linear')
        self.assertEqual([x['operand'] for x in result['rungs'][0]['elements']],
                         ['StartButton', 'MotorEnabled'])
        self.assertIn('—| |— StartButton', topology_text(net()))
        self.assertIn('—( )— MotorEnabled', topology_text(net()))

    def test_wire_order_is_not_treated_as_signal_order(self):
        xml=XML.replace('<NameCon UId="23" Name="out"/><NameCon UId="24" Name="in"/>',
                        '<NameCon UId="24" Name="in"/><NameCon UId="23" Name="out"/>')
        self.assertEqual(analyze_lad_topology(net(xml))['status'], 'linear')

    def test_no_claim_for_branch(self):
        xml=XML.replace('</Wires>', '<Wire UId="29"><NameCon UId="23" Name="out"/><NameCon UId="24" Name="in"/></Wire></Wires>')
        self.assertEqual(analyze_lad_topology(net(xml))['status'], 'unverified')

    def test_no_claim_if_powerrail_missing(self):
        xml=XML.replace('<Powerrail/><NameCon UId="23" Name="in"/>', '<NameCon UId="23" Name="in"/>')
        self.assertEqual(analyze_lad_topology(net(xml))['status'], 'unverified')

    def test_no_claim_if_operand_binding_missing(self):
        xml=XML.replace('<IdentCon UId="22"/><NameCon UId="24" Name="operand"/>', '<OpenCon/>')
        self.assertEqual(analyze_lad_topology(net(xml))['status'], 'unverified')

    def test_no_claim_for_fbd(self):
        self.assertEqual(analyze_lad_topology(net(XML, 'FBD'))['status'], 'unverified')

    def test_no_claim_if_incomplete_due_to_limits(self):
        item=net();item['limited']=True
        self.assertEqual(analyze_lad_topology(item)['status'], 'unverified')
        item=net();item['wire_count']+=1
        self.assertEqual(analyze_lad_topology(item)['status'], 'unverified')

    def test_extra_unsupported_operation_not_silently_ignored(self):
        xml=XML.replace('<Part Name="Coil" UId="24"/>', '<Part Name="Coil" UId="24"/><Part Name="Ton" UId="25"/>')
        self.assertEqual(analyze_lad_topology(net(xml))['status'], 'unverified')

    def test_generic_network_xml_moved_into_archive(self):
        raw={'id':'x1','name':'CPU317-PNDP','metadata':{'tia_native_type':'Hmi.Communication.Connection'},'path':'file.xml'}
        tree=project_tree([raw]); names=str(tree)
        self.assertIn('Исходные файлы RAW (архив)',names)
        self.assertNotIn("'name': 'Сети и интерфейсы'",names)
        raw['metadata']['ip_address']='10.0.0.5'
        names=str(project_tree([raw]))
        self.assertIn('Сети и интерфейсы',names)

if __name__=='__main__':unittest.main()
