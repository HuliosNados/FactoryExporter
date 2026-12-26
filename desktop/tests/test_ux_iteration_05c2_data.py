"""Pure, safe projection tests; synthetic XML, not a claim of Siemens rendering parity."""
import unittest
from factory_desktop.services.tia_smart import parse_document
from factory_desktop.services.tia_visual import extract_block_networks, extract_hmi_screen
import xml.etree.ElementTree as ET


BLOCK = '''<Document><SW.Blocks.FC><AttributeList>
<ProgrammingLanguage>LAD</ProgrammingLanguage><Name>Motor</Name></AttributeList>
<ObjectList><SW.Blocks.CompileUnit><AttributeList><Name>Start motor</Name>
<NetworkSource><FlgNet xmlns="http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v5">
<Parts><Access Scope="GlobalVariable" UId="1"><Symbol><Component Name="Start"/></Symbol></Access>
<Part UId="2" Name="Contact"/></Parts>
<Wires><Wire UId="7"><IdentCon UId="1"/><NameCon UId="2" Name="operand"/></Wire>
<Wire UId="8"><NameCon UId="2" Name="in"/><NameCon UId="999" Name="out"/></Wire></Wires>
</FlgNet></NetworkSource></AttributeList></SW.Blocks.CompileUnit>
</ObjectList></SW.Blocks.FC></Document>'''

SCREEN = '''<Document><Hmi.Screen.Screen><AttributeList><Name>Overview</Name>
<Width>800</Width><Height>480</Height></AttributeList><ObjectList>
<Hmi.Screen.Button><AttributeList><Name>StartButton</Name><Left>32</Left><Top>24</Top>
<Width>100</Width><Height>40</Height><Text>Start</Text></AttributeList></Hmi.Screen.Button>
<Hmi.Screen.TextField><AttributeList><Name>Title</Name><Left>30</Left><Top>90</Top>
<Width>160</Width><Height>30</Height></AttributeList></Hmi.Screen.TextField>
<Hmi.Screen.Polygon><AttributeList><Name>NoDimensions</Name></AttributeList></Hmi.Screen.Polygon>
</ObjectList></Hmi.Screen.Screen></Document>'''

class TiaVisualEvidenceTests(unittest.TestCase):
    def test_lad_reports_only_evidenced_wires(self):
        p=parse_document(BLOCK,'Siemens.Engineering.SW.Blocks.PlcFC')
        nets=p['network_graphs']
        self.assertEqual(len(nets),1)
        self.assertEqual(nets[0]['title'],'Start motor')
        self.assertEqual([n['name'] for n in nets[0]['nodes']],['Start','Contact'])
        self.assertEqual(nets[0]['wire_count'],2)
        self.assertEqual(len(nets[0]['links']),1)
        self.assertEqual([e['uid'] for e in nets[0]['links'][0]['endpoints']],['1','2'])
    def test_no_lad_view_for_stl_or_scl_or_unknown(self):
        root=ET.fromstring(BLOCK)
        node=next(n for n in root.iter() if n.tag=='SW.Blocks.FC')
        self.assertEqual(extract_block_networks(node,'SCL'),[])
        self.assertEqual(extract_block_networks(node,''),[])
    def test_hmi_preview_only_if_complete_geometry(self):
        p=parse_document(SCREEN,'Siemens.Engineering.Hmi.Screen.Screen')
        self.assertEqual([r[0] for r in p['rows']],['StartButton','Title','NoDimensions'])
        canvas=p['hmi_canvas']
        self.assertEqual((canvas['screen_width'],canvas['screen_height']),(800.,480.))
        self.assertEqual(len(canvas['items']),2)
        self.assertEqual(canvas['items'][0]['left'],32)
        self.assertEqual(canvas['items'][0]['text'],'Start')
        self.assertEqual(canvas['missing_geometry'],1)
    def test_absent_or_invalid_geometry_does_not_create_fake_canvas(self):
        xml='<Document><Hmi.Screen.Screen><ObjectList><Hmi.Screen.Button><AttributeList><Name>Unknown</Name><Left>bad</Left><Top>2</Top><Width>40</Width><Height>20</Height></AttributeList></Hmi.Screen.Button></ObjectList></Hmi.Screen.Screen></Document>'
        p=parse_document(xml,'Siemens.Engineering.Hmi.Screen.Screen')
        self.assertNotIn('hmi_canvas',p)
    def test_hmi_without_coordinate_information_preserves_list(self):
        xml='<Document><Hmi.Screen.Screen><ObjectList><Hmi.Screen.Button><AttributeList><Name>B1</Name></AttributeList></Hmi.Screen.Button></ObjectList></Hmi.Screen.Screen></Document>'
        p=parse_document(xml,'Siemens.Engineering.Hmi.Screen.Screen')
        self.assertEqual(p['rows'],[['B1','Hmi.Screen.Button']])
        self.assertNotIn('hmi_canvas',p)
    def test_dtd_entities_rejected_upstream(self):
        p=parse_document('<!DOCTYPE x [<!ENTITY foo "wrong">]><Document>&foo;</Document>')
        self.assertNotIn('network_graphs',p)
        self.assertNotIn('hmi_canvas',p)
        self.assertIn('DTD/ENTITY',p['message'])

if __name__=='__main__': unittest.main()
