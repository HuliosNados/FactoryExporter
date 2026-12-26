"""Synthetic localized HMI and schematic evidence tests for UX05c3."""
import unittest
import xml.etree.ElementTree as ET
from factory_desktop.services.tia_visual import extract_hmi_screen, extract_block_networks
from factory_desktop.services.tia_smart import parse_document


SCREEN = '''<Document><Hmi.Screen.Screen><AttributeList><Name>Motors</Name>
<Width>800</Width><Height>480</Height></AttributeList><ObjectList>
<Hmi.Screen.Button><AttributeList><Name>MotorButton</Name><Left>20</Left><Top>30</Top>
<Width>180</Width><Height>50</Height><Text>电机</Text></AttributeList><ObjectList>
<MultilingualText ID="5" CompositionName="Text"><ObjectList>
<MultilingualTextItem><AttributeList><Culture>ru-RU</Culture><Text>Двигатель</Text></AttributeList></MultilingualTextItem>
<MultilingualTextItem><AttributeList><Culture>zh-CN</Culture><Text>电机</Text></AttributeList></MultilingualTextItem>
</ObjectList></MultilingualText>
<MultilingualText ID="6" CompositionName="ToolTipText"><ObjectList>
<MultilingualTextItem><AttributeList><Culture>fr-FR</Culture><Text>Avertissement</Text></AttributeList></MultilingualTextItem>
</ObjectList></MultilingualText>
</ObjectList></Hmi.Screen.Button>
<Hmi.Screen.TextField><AttributeList><Name>StartField</Name><Left>20</Left><Top>130</Top><Width>120</Width><Height>40</Height><Text>开始</Text></AttributeList></Hmi.Screen.TextField>
</ObjectList></Hmi.Screen.Screen></Document>'''

class LocaleEvidenceTests(unittest.TestCase):
    def test_multilingual_screen_labels_only(self):
        root = ET.fromstring(SCREEN)
        model = extract_hmi_screen(next(e for e in root.iter() if e.tag == 'Hmi.Screen.Screen'))
        self.assertEqual(model['languages'], ['ru-RU','zh-CN'])
        self.assertEqual(model['items'][0]['translations']['ru-RU'], 'Двигатель')
        self.assertEqual(model['items'][1]['text'], '开始')
        self.assertEqual(model['items'][1]['translations'], {})
        self.assertNotIn('fr-FR', model['languages'])

    def test_inline_multilanguagetext_under_caption(self):
        xml = '''<Hmi.Screen.Screen><ObjectList><Hmi.Screen.TextField><AttributeList>
        <Left>0</Left><Top>0</Top><Width>80</Width><Height>24</Height>
        <Text><MultiLanguageText Lang="en-US">Hello</MultiLanguageText>
        <MultiLanguageText Lang="ru-RU">Привет</MultiLanguageText></Text>
        </AttributeList></Hmi.Screen.TextField></ObjectList></Hmi.Screen.Screen>'''
        model = extract_hmi_screen(ET.fromstring(xml))
        self.assertEqual(model['items'][0]['translations']['ru-RU'], 'Привет')
        self.assertEqual(model['languages'], ['en-US','ru-RU'])

    def test_invalid_lang_does_not_create_language(self):
        xml = SCREEN.replace('<Culture>ru-RU</Culture>', '<Culture>../../ru-RU</Culture>')
        model = extract_hmi_screen(next(e for e in ET.fromstring(xml).iter() if e.tag == 'Hmi.Screen.Screen'))
        self.assertNotIn('ru-RU', model['languages'])

    def test_smart_parser_keeps_localizations_in_hmi_canvas(self):
        data = parse_document(SCREEN, 'Siemens.Engineering.Hmi.Screen.Screen')
        self.assertEqual(data['hmi_canvas']['items'][0]['translations']['ru-RU'],'Двигатель')
        self.assertEqual(len(data['rows']),2)

    def test_network_endpoint_labels_untouched(self):
        xml = '''<SW.Blocks.FC><AttributeList><ProgrammingLanguage>LAD</ProgrammingLanguage>
        <ObjectList><SW.Blocks.CompileUnit><AttributeList><NetworkSource><FlgNet>
        <Parts><Access UId="7" Scope="GlobalVariable"/><Part UId="8" Name="Contact"/></Parts>
        <Wires><Wire UId="9"><IdentCon UId="7"/><NameCon UId="8" Name="in"/></Wire></Wires>
        </FlgNet></NetworkSource></AttributeList></SW.Blocks.CompileUnit></ObjectList>
        </AttributeList></SW.Blocks.FC>'''
        net=extract_block_networks(ET.fromstring(xml),'LAD')
        self.assertEqual(net[0]['links'][0]['endpoints'][1]['pin'], 'in')
        self.assertEqual(net[0]['wire_count'],1)

if __name__=='__main__': unittest.main()
