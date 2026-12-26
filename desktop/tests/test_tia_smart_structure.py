"""05c: TIA Smart Browser projection must never invent project membership."""
import unittest

from factory_desktop.services.tia_smart import parse_document, project_tree, _kind


class TiaSmartStructureTests(unittest.TestCase):
    def raw(self, key, native, owner='PLC_1', owner_id='plc', lineage=(), **kw):
        return {'id': key, 'object_id':key,'name':key, 'path':'C:/pinned/'+key+'.xml',
                'metadata':{'tia_inventory_status':'VERIFIED','tia_native_type':native,
                            'tia_owner_name':owner, 'controller_or_hmi_id':owner_id,
                            'tia_lineage':list(lineage),**kw}}

    def names(self,node):
        return [node['name'],*(n for child in node.get('children',[]) for n in self.names(child))]

    def test_plc_tag_tables_and_separate_tags_have_matching_verified_owner(self):
        table={'object_id':'tableA','name':'Inputs','native_type':'Siemens.Engineering.SW.Tags.PlcTagTable'}
        a=self.raw('Inputs','Siemens.Engineering.SW.Tags.PlcTagTable')
        a['object_id']='tableA'
        b=self.raw('START','Siemens.Engineering.SW.Tags.PlcTag',lineage=[table])
        c=self.raw('STOP','Siemens.Engineering.SW.Tags.PlcTag',lineage=[table])
        result=project_tree([a,b,c]);names=self.names(result[0])
        self.assertEqual(names.count('Inputs'),1)
        self.assertNotIn('START',names);self.assertNotIn('STOP',names)
        self.assertEqual(result[0]['preview']['fields'][0][1],'1')
        self.assertEqual(result[-1]['name'],'Исходные файлы RAW (архив)')
        self.assertEqual(result[-1]['preview']['fields'][0][1],'2')
        self.assertIn('START',self.names(result[-1]))
        self.assertIn('STOP',self.names(result[-1]))

    def test_unverified_table_membership_never_guessed_from_matching_names(self):
        known=self.raw('Inputs','Siemens.Engineering.SW.Tags.PlcTagTable')
        unrelated=self.raw('STOP','Siemens.Engineering.SW.Tags.PlcTag')
        result=project_tree([known,unrelated]);names=self.names(result[0])
        self.assertIn('Теги без установленной таблицы',names)
        self.assertNotEqual(result[0]['preview']['fields'][0][1],'3')

    def test_hardware_network_hmi_and_unknown_are_separate(self):
        raws=[self.raw('CPU','Siemens.Engineering.HW.Device',owner='',owner_id=None),
              self.raw('PN','Siemens.Engineering.HW.Communication.Connection',owner='',owner_id=None,ip_address='192.0.2.1'),
              self.raw('Home','Siemens.Engineering.Hmi.Screen.Screen',owner='HMI_1',owner_id='hmi'),
              self.raw('Opaque','Unrecognized.Custom.NativeType',owner='',owner_id=None)]
        roots=project_tree(raws)
        self.assertEqual([n['name'] for n in roots],['Аппаратная конфигурация','Сети и интерфейсы','HMI','Прочие объекты'])
        self.assertTrue(all(n['preview']['fields'][0][1]=='1' for n in roots))
        self.assertEqual({n['id'] for n in roots},{'tia:hardware','tia:networks','tia:hmi','tia:others'})

    def test_hmi_tables_group_their_confirmed_tags(self):
        table={'object_id':'T','name':'Motor HMI tags','native_type':'Siemens.Engineering.Hmi.Tag.TagTable'}
        rows=[self.raw('Motor HMI tags',table['native_type'],owner='Panel',owner_id='hmi'),
              self.raw('Speed','Siemens.Engineering.Hmi.Tag.Tag',owner='Panel',owner_id='hmi',lineage=[table])]
        rows[0]['object_id']='T'
        roots=project_tree(rows)
        self.assertEqual(self.names(roots[0]).count('Motor HMI tags'),1)
        self.assertNotIn('Speed',self.names(roots[0]))
        self.assertIn('Speed',self.names(roots[-1]))

    def test_xml_tag_table_produces_real_fields_and_virtual_members(self):
        xml='''<Document><SW.Tags.PlcTagTable><ObjectList>
            <SW.Tags.PlcTag><AttributeList><Name>START</Name><LogicalAddress>%I1.0</LogicalAddress><DataTypeName>Bool</DataTypeName></AttributeList></SW.Tags.PlcTag>
            <SW.Tags.PlcTag><AttributeList><Name>STOP</Name><LogicalAddress>%Q140.0</LogicalAddress></AttributeList></SW.Tags.PlcTag>
            </ObjectList></SW.Tags.PlcTagTable></Document>'''
        parsed=parse_document(xml,'Siemens.Engineering.SW.Tags.PlcTagTable')
        self.assertEqual([r[0] for r in parsed['rows']],['START','STOP'])
        self.assertEqual(parsed['rows'][1][1],'%Q140.0')
        self.assertEqual(len(parsed['children']),2)

    def test_block_networks_and_interface_are_separate_without_semantic_inference(self):
        xml='''<Document><SW.Blocks.FB><AttributeList><Name>Motor</Name><Number>7</Number><ProgrammingLanguage>LAD</ProgrammingLanguage>
          <Interface><Sections><Section Name="Static"><Member Name="Enable" Datatype="Bool"/></Section></Sections></Interface></AttributeList>
          <ObjectList><SW.Blocks.CompileUnit><AttributeList><NetworkSource><FlgNet xmlns="urn:siemens"><Parts/></FlgNet></NetworkSource></AttributeList></SW.Blocks.CompileUnit></ObjectList>
          </SW.Blocks.FB></Document>'''
        p=parse_document(xml,'Siemens.Engineering.SW.Blocks.PlcFB')
        self.assertEqual(p['rows'][0][:3],['Enable','Bool','Static'])
        self.assertEqual(p['logic']['networks'][0]['number'], 1)
        self.assertEqual(p['children'][0]['name'],'Сеть 1')
        self.assertIn('FlgNet',str(p['children'][0]['preview']['fields']))

    def test_hmi_elements_hardware_summary_and_entity_rejection(self):
        screen='<Document><Hmi.Screen.Screen><ObjectList><Hmi.Screen.Polygon><AttributeList><Name>Indicator</Name></AttributeList></Hmi.Screen.Polygon></ObjectList></Hmi.Screen.Screen></Document>'
        self.assertEqual(parse_document(screen,'Siemens.Engineering.Hmi.Screen.Screen')['rows'][0][0],'Indicator')
        aml = """<CAEXFile><InstanceHierarchy><InternalElement Name="Project">
          <InternalElement Name="MainStation_01"><InternalElement Name="CPU">
          <Attribute Name="PositionNumber"><Value>2</Value></Attribute>
          <Attribute Name="TypeIdentifier"><Value>OrderNumber:6ES7 515-2AM02-0AB0</Value></Attribute>
          <Attribute Name="IPAddress"><Value>192.0.2.1</Value></Attribute>
          </InternalElement></InternalElement></InternalElement></InstanceHierarchy></CAEXFile>"""
        rows = parse_document(aml, 'Siemens.Engineering.HW.Device')['rows']
        self.assertTrue(any(row[:5] == ['MainStation_01', '2', 'CPU', '6ES7 515-2AM02-0AB0', '192.0.2.1'] for row in rows))
        unsafe='<!DOCTYPE x [<!ENTITY a "boom">]><Document>&a;</Document>'
        self.assertIn('DTD/ENTITY',parse_document(unsafe)['message'])

    def test_db_fields_preserve_calculated_offsets_and_remanence(self):
        xml = """<Document><SW.Blocks.GlobalDB><AttributeList><Number>10</Number>
          <MemoryLayout>Standard</MemoryLayout><Interface><Sections><Section Name="Static">
          <Member Name="Enable" Datatype="Bool" Remanence="Retain"><StartValue>true</StartValue></Member>
          <Member Name="Speed" Datatype="Int"><StartValue>42</StartValue></Member>
          </Section></Sections></Interface></AttributeList></SW.Blocks.GlobalDB></Document>"""
        rows = parse_document(xml, 'Siemens.Engineering.SW.Blocks.GlobalDB')['rows']
        self.assertEqual(rows[0][:6], ['Enable', 'Bool', 'Static', 'DB10.DBX0.0', 'true', 'Retain'])
        self.assertEqual(rows[1][3], 'DB10.DBW2')

    def test_wincc_cycles_and_graphics_archive_while_textlists_and_flat_screens_remain(self):
        raws = [
            self.raw('MainScreen', 'Siemens.Engineering.Hmi.Screen.Screen', owner='Panel_1', owner_id='hmi'),
            self.raw('5 s', 'Siemens.Engineering.Hmi.Cycle.Cycle', owner='Panel_1', owner_id='hmi'),
            self.raw('Icon_1', 'Siemens.Engineering.Hmi.Globalization.MultiLingualGraphic', owner='Panel_1', owner_id='hmi'),
            self.raw('FaultTexts', 'Siemens.Engineering.Hmi.TextGraphicList.TextList', owner='Panel_1', owner_id='hmi'),
        ]
        roots = project_tree(raws)
        hmi_root = next(n for n in roots if n['id'] == 'tia:hmi')
        archive_root = next(n for n in roots if n['id'] == 'tia:archive')
        hmi_names = self.names(hmi_root)
        archive_names = self.names(archive_root)
        self.assertIn('MainScreen', hmi_names)
        self.assertIn('FaultTexts', hmi_names)
        self.assertNotIn('5 s', hmi_names)
        self.assertNotIn('Icon_1', hmi_names)
        self.assertIn('5 s', archive_names)
        self.assertIn('Icon_1', archive_names)
        # Screens must not spawn lazy 200+ TextField tree children.
        screens_group = next(g for g in hmi_root['children'][0]['children'] if g['name'] == 'Экраны')
        self.assertNotIn('lazy', screens_group['children'][0])

    def test_hmi_screen_controls_drop_empty_columns_and_flag_hmi_screen(self):
        xml = """<Document><Hmi.Screen.Screen ID="0">
          <AttributeList><Name>IO_Screen</Name><Number>9</Number></AttributeList>
          <ObjectList><Hmi.Screen.ScreenLayer ID="1" CompositionName="Layers"><ObjectList>
            <Hmi.Screen.IOField ID="2" CompositionName="ScreenItems">
              <AttributeList><Name>IO_1</Name></AttributeList>
              <ObjectList>
                <Hmi.Dynamic.TagElementTrigger ID="5" CompositionName="ProcessValueTag">
                  <LinkList><Tag TargetID="@OpenLink"><Name>Tag_Run</Name></Tag></LinkList>
                </Hmi.Dynamic.TagElementTrigger>
              </ObjectList>
            </Hmi.Screen.IOField>
          </ObjectList></Hmi.Screen.ScreenLayer></ObjectList>
        </Hmi.Screen.Screen></Document>"""
        parsed = parse_document(xml, 'Siemens.Engineering.Hmi.Screen.Screen')
        self.assertTrue(parsed.get('hmi_screen'))
        self.assertEqual(parsed['columns'], ['Элемент', 'Теги'])
        self.assertEqual(parsed['rows'], [['IOField', 'Tag_Run']])

    def test_hmi_scripts_and_textlists_have_dedicated_folders_and_engineering_parsers(self):
        raws = [
            self.raw('MainScreen', 'Siemens.Engineering.Hmi.Screen.Screen', owner='Panel_1', owner_id='hmi'),
            self.raw('ResetTotals', 'Siemens.Engineering.Hmi.RuntimeScripting.VBScript', owner='Panel_1', owner_id='hmi'),
            self.raw('MachineState', 'Siemens.Engineering.Hmi.TextGraphicList.TextList', owner='Panel_1', owner_id='hmi'),
        ]
        roots = project_tree(raws)
        panel = next(n for n in roots if n['id'] == 'tia:hmi')['children'][0]
        groups = {g['name']: [c['name'] for c in g['children']] for g in panel['children']}
        self.assertEqual(groups['Экраны'], ['MainScreen'])
        self.assertEqual(groups['Скрипты (VBScript)'], ['ResetTotals'])
        self.assertEqual(groups['Списки текстов'], ['MachineState'])
        self.assertNotIn('Прочие HMI-объекты', groups)

        script_xml = """<Document><Hmi.RuntimeScripting.VBScript ID="0">
          <AttributeList>
            <Code>' Reset counter
Dim ok
SmartTags("Line\\Total") = 0
If ok Then Call StopLogging(1, "Log")</Code>
            <Name>ResetTotals</Name>
            <Type>Sub</Type>
          </AttributeList>
        </Hmi.RuntimeScripting.VBScript></Document>"""
        parsed_script = parse_document(script_xml, 'Siemens.Engineering.Hmi.RuntimeScripting.VBScript')
        self.assertEqual(parsed_script['vbscript']['name'], 'ResetTotals')
        self.assertEqual(parsed_script['vbscript']['type'], 'Sub')
        self.assertIn('SmartTags("Line\\Total") = 0', parsed_script['vbscript']['code'])

        textlist_xml = """<Document><Hmi.TextGraphicList.TextList ID="0">
          <AttributeList><ListRange>Decimal</ListRange><Name>MachineState</Name></AttributeList>
          <ObjectList>
            <Hmi.TextGraphicList.TextListEntry ID="1" CompositionName="Entries">
              <AttributeList><From>0</From><To>0</To></AttributeList>
              <ObjectList><MultilingualText ID="2" CompositionName="Text"><ObjectList>
                <MultilingualTextItem ID="3" CompositionName="Items">
                  <AttributeList><Culture>en-US</Culture><Text>Stopped</Text></AttributeList>
                </MultilingualTextItem>
              </ObjectList></MultilingualText></ObjectList>
            </Hmi.TextGraphicList.TextListEntry>
          </ObjectList>
        </Hmi.TextGraphicList.TextList></Document>"""
        parsed_tl = parse_document(textlist_xml, 'Siemens.Engineering.Hmi.TextGraphicList.TextList')
        self.assertEqual(parsed_tl['columns'], ['Значение / диапазон', 'Текст'])
        self.assertEqual(parsed_tl['rows'], [['0', 'Stopped']])
        self.assertIn(('Диапазон', 'Decimal'), parsed_tl['fields'])

    def test_raw_preview_renders_tia_vbscript_with_syntax_highlighting_and_xml_toggle(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        import qt_cleanup  # noqa: F401
        from PySide6.QtWidgets import QApplication
        from factory_desktop.ui.raw_preview import RawPreview, _VbsHighlighter

        app = QApplication.instance() or QApplication([])
        preview = RawPreview()
        self.addCleanup(preview.close)
        script_xml = """<Document><Hmi.RuntimeScripting.VBScript ID="0">
          <AttributeList>
            <Code>' Comment with "quote"
Dim cnt
SmartTags("Motor\\Run") = True
cnt = 42</Code>
            <Name>StartMotor</Name>
            <Type>Sub</Type>
          </AttributeList>
        </Hmi.RuntimeScripting.VBScript></Document>"""
        smart = parse_document(script_xml, 'Siemens.Engineering.Hmi.RuntimeScripting.VBScript')
        raw = self.raw('StartMotor', 'Siemens.Engineering.Hmi.RuntimeScripting.VBScript', owner='Panel_1', owner_id='hmi')
        preview.show_artifact(raw, {'format': 'XML', 'text': script_xml, 'smart': smart, 'path': raw['path']})
        app.processEvents()

        self.assertFalse(preview._vbs.isHidden())
        self.assertTrue(preview._text.isHidden())
        self.assertIsInstance(preview._vbs._highlighter, _VbsHighlighter)
        self.assertIn('SmartTags("Motor\\Run") = True', preview._vbs.toPlainText())
        # Verify syntax highlighter applied distinct formats across comment/keyword/hmi_api/string/number.
        colors = set()
        block = preview._vbs.document().begin()
        while block.isValid():
            for fmt_range in block.layout().formats():
                colors.add(fmt_range.format.foreground().color().name())
            block = block.next()
        self.assertGreaterEqual(len(colors), 5)

        # Toggle to Source XML and back to Engineering view.
        preview._show_tia_mode('xml')
        app.processEvents()
        self.assertTrue(preview._vbs.isHidden())
        self.assertFalse(preview._text.isHidden())
        self.assertIn('<Hmi.RuntimeScripting.VBScript', preview._text.toPlainText())


if __name__=='__main__':unittest.main()
