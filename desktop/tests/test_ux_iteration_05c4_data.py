"""Regression tests: verified HMI tag links and unchanged FlgNet source relationships."""
import unittest
import xml.etree.ElementTree as ET
from factory_desktop.services.tia_visual import extract_hmi_screen, extract_block_networks


class Iteration05c4Tests(unittest.TestCase):
    def test_hmi_io_field_direct_link(self):
        xml = '''<Hmi.Screen.Screen><ObjectList><Hmi.Screen.IOField>
        <AttributeList><Name>LineSpeed</Name><Left>10</Left><Top>30</Top>
        <Width>180</Width><Height>32</Height><Text>Line Speed</Text></AttributeList>
        <LinkList><ProcessValue TargetID="@OpenLink"><Name>tag.SetSpeed</Name></ProcessValue></LinkList>
        </Hmi.Screen.IOField></ObjectList></Hmi.Screen.Screen>'''
        result = extract_hmi_screen(ET.fromstring(xml))
        self.assertEqual(result['items'][0]['tag_binding'], 'tag.SetSpeed')
        self.assertEqual(result['items'][0]['text'], 'Line Speed')

    def test_no_binding_from_unrelated_nested_object(self):
        xml = '''<Hmi.Screen.Screen><ObjectList><Hmi.Screen.IOField>
        <AttributeList><Name>LineSpeed</Name><Left>10</Left><Top>30</Top>
        <Width>180</Width><Height>32</Height></AttributeList>
        <ObjectList><Hmi.Screen.Other><LinkList><ProcessValue><Name>WRONG</Name>
        </ProcessValue></LinkList></Hmi.Screen.Other></ObjectList>
        </Hmi.Screen.IOField></ObjectList></Hmi.Screen.Screen>'''
        result = extract_hmi_screen(ET.fromstring(xml))
        self.assertEqual(result['items'][0]['tag_binding'], '')

    def test_random_link_is_not_claimed_as_tag(self):
        xml = '''<Hmi.Screen.Screen><ObjectList><Hmi.Screen.IOField>
        <AttributeList><Left>10</Left><Top>30</Top><Width>180</Width>
        <Height>32</Height></AttributeList>
        <LinkList><Connection TargetID="@OpenLink"><Name>HMI_Connection</Name>
        </Connection></LinkList></Hmi.Screen.IOField></ObjectList></Hmi.Screen.Screen>'''
        result = extract_hmi_screen(ET.fromstring(xml))
        self.assertEqual(result['items'][0]['tag_binding'], '')

    def test_flgnet_preserves_exact_uids_and_names(self):
        xml = '''<SW.Blocks.FC><ObjectList><SW.Blocks.CompileUnit><AttributeList>
        <NetworkSource><FlgNet><Parts>
        <Access UId="21" Scope="GlobalVariable"><Symbol><Component Name="SP_JOG"/></Symbol></Access>
        <Part UId="24" Name="Contact"/><Part UId="25" Name="Coil"/>
        </Parts><Wires><Wire UId="30"><IdentCon UId="21"/>
        <NameCon UId="24" Name="operand"/></Wire></Wires></FlgNet></NetworkSource>
        </AttributeList></SW.Blocks.CompileUnit></ObjectList></SW.Blocks.FC>'''
        net = extract_block_networks(ET.fromstring(xml), 'LAD')[0]
        self.assertEqual(net['nodes'][0]['name'], 'SP_JOG')
        self.assertEqual(net['nodes'][1]['name'], 'Contact')
        self.assertEqual(net['links'][0]['endpoints'][1], {'uid':'24','pin':'operand'})

if __name__ == '__main__': unittest.main()
