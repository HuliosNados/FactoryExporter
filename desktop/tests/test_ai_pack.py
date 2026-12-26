"""Unit and offscreen GUI tests for portable AI chat export (`coordinator.ai_pack`, `ChatExportDialog`)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from coordinator.ai_pack import (
    CHAT_SUBDIR,
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_FILES,
    PACK_SCHEMA,
    export_ai_pack,
    list_snapshot_chat_targets,
    parse_classic_hardware_json,
    parse_classic_hierarchy_json,
    parse_classic_manual_required_csv,
    parse_classic_program_instances_csv,
    parse_classic_protected_csv,
    parse_classic_symbols_csv,
    parse_db_block,
    parse_hardware_aml,
    parse_hmi_screen,
    parse_hmi_tag,
    parse_logic_block,
    parse_plc_tag,
    parse_tia_objects_jsonl,
    safe_folder_name,
)
from coordinator.pack_catalog import Catalog, CatalogError, initialise
from coordinator.pack_documents import Documents
from coordinator import pack_index


_SYNTHETIC_AML = '''<?xml version="1.0" encoding="utf-8"?>
<CAEXFile FileName="hardware.aml" SchemaVersion="2.15">
  <InstanceHierarchy Name="Demo">
    <InternalElement ID="p1" Name="SyntheticLine">
      <InternalElement ID="s1" Name="PN/IE_1">
        <Attribute Name="Type"><Value>Ethernet</Value></Attribute>
      </InternalElement>
      <InternalElement ID="d1" Name="Station_1">
        <Attribute Name="TypeIdentifier"><Value>System:Device.S7300</Value></Attribute>
        <InternalElement ID="r1" Name="Rail_0">
          <Attribute Name="PositionNumber"><Value>0</Value></Attribute>
          <Attribute Name="TypeIdentifier"><Value>OrderNumber:6ES7 390-1AE80-0AA0</Value></Attribute>
          <InternalElement ID="m1" Name="CPU_1">
            <Attribute Name="PositionNumber"><Value>2</Value></Attribute>
            <Attribute Name="TypeIdentifier"><Value>OrderNumber:6ES7 314-6EH04-0AB0</Value></Attribute>
            <InternalElement ID="if1" Name="PROFINET">
              <InternalElement ID="ie1" Name="IE1">
                <Attribute Name="NetworkAddress"><Value>192.168.10.5</Value></Attribute>
              </InternalElement>
            </InternalElement>
          </InternalElement>
        </InternalElement>
      </InternalElement>
    </InternalElement>
  </InstanceHierarchy>
</CAEXFile>
'''

_SYNTHETIC_PLC_TAG = '''<?xml version="1.0" encoding="utf-8"?>
<Document>
  <SW.Tags.PlcTag ID="0">
    <AttributeList>
      <DataTypeName>Bool</DataTypeName>
      <LogicalAddress>%Q10.0</LogicalAddress>
      <Name>Heater_Out</Name>
    </AttributeList>
    <ObjectList>
      <MultilingualText ID="1" CompositionName="Comment">
        <ObjectList>
          <MultilingualTextItem ID="2" CompositionName="Items">
            <AttributeList>
              <Culture>ru-RU</Culture>
              <Text>Включение нагревателя</Text>
            </AttributeList>
          </MultilingualTextItem>
        </ObjectList>
      </MultilingualText>
    </ObjectList>
  </SW.Tags.PlcTag>
</Document>
'''

_SYNTHETIC_DB = '''<?xml version="1.0" encoding="utf-8"?>
<Document>
  <SW.Blocks.GlobalDB ID="0">
    <AttributeList>
      <Interface><Sections xmlns="http://www.siemens.com/automation/Openness/SW/Interface/v3">
        <Section Name="Static">
          <Member Datatype="Real" Name="GearRatio" Remanence="Retain">
            <StartValue>0.5</StartValue>
          </Member>
          <Member Datatype="Bool" Name="Fault" Remanence="NonRetain" />
          <Member Datatype="Int" Name="ModeCode" Remanence="NonRetain" />
        </Section>
      </Sections></Interface>
      <Name>DriveData</Name>
      <Number>10</Number>
    </AttributeList>
  </SW.Blocks.GlobalDB>
</Document>
'''

_SYNTHETIC_OB = '''<?xml version="1.0" encoding="utf-8"?>
<Document>
  <SW.Blocks.OB ID="0">
    <AttributeList>
      <Name>Main</Name>
      <Number>1</Number>
      <ProgrammingLanguage>LAD</ProgrammingLanguage>
    </AttributeList>
    <ObjectList>
      <SW.Blocks.CompileUnit ID="3" CompositionName="CompileUnits">
        <AttributeList>
          <NetworkSource>
            <FlgNet xmlns="http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v2">
              <Parts>
                <Access Scope="GlobalVariable" UId="21"><Symbol><Component Name="Temp_Req" /></Symbol></Access>
                <Access Scope="GlobalVariable" UId="22"><Symbol><Component Name="Service_Override" /></Symbol></Access>
                <Access Scope="GlobalVariable" UId="23"><Symbol><Component Name="Heater_Out" /></Symbol></Access>
                <Part Name="Contact" UId="24" />
                <Part Name="Contact" UId="25" />
                <Part Name="O" UId="26" />
                <Part Name="Coil" UId="27" />
              </Parts>
              <Wires>
                <Wire UId="30"><Powerrail /><NameCon UId="24" Name="in" /><NameCon UId="25" Name="in" /></Wire>
                <Wire UId="31"><IdentCon UId="21" /><NameCon UId="24" Name="operand" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="33"><NameCon UId="24" Name="out" /><NameCon UId="26" Name="in1" /></Wire>
                <Wire UId="34"><NameCon UId="25" Name="out" /><NameCon UId="26" Name="in2" /></Wire>
                <Wire UId="35"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="36"><IdentCon UId="23" /><NameCon UId="27" Name="operand" /></Wire>
              </Wires>
            </FlgNet>
          </NetworkSource>
          <ProgrammingLanguage>LAD</ProgrammingLanguage>
        </AttributeList>
        <ObjectList>
          <MultilingualText ID="4" CompositionName="Title">
            <ObjectList>
              <MultilingualTextItem ID="5" CompositionName="Items">
                <AttributeList><Culture>ru-RU</Culture><Text>Управление нагревом</Text></AttributeList>
              </MultilingualTextItem>
            </ObjectList>
          </MultilingualText>
        </ObjectList>
      </SW.Blocks.CompileUnit>
      <SW.Blocks.CompileUnit ID="9" CompositionName="CompileUnits">
        <AttributeList>
          <NetworkSource>
            <FlgNet xmlns="http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v2">
              <Parts>
                <Access Scope="LiteralConstant" UId="41"><Constant><ConstantType>Any</ConstantType><ConstantValue>P#DB10.DBX0.0 WORD 4</ConstantValue></Constant></Access>
                <Access Scope="GlobalVariable" UId="42"><Symbol><Component Name="RetCode" /></Symbol></Access>
                <Access Scope="LiteralConstant" UId="43"><Constant><ConstantType>Any</ConstantType><ConstantValue>P#M100.0 WORD 4</ConstantValue></Constant></Access>
                <Part Name="BLKMOV" UId="44" Version="1.1" />
              </Parts>
              <Wires>
                <Wire UId="45"><Powerrail /><NameCon UId="44" Name="en" /></Wire>
                <Wire UId="46"><IdentCon UId="41" /><NameCon UId="44" Name="SRCBLK" /></Wire>
                <Wire UId="47"><NameCon UId="44" Name="RET_VAL" /><IdentCon UId="42" /></Wire>
                <Wire UId="48"><NameCon UId="44" Name="DSTBLK" /><IdentCon UId="43" /></Wire>
              </Wires>
            </FlgNet>
          </NetworkSource>
          <ProgrammingLanguage>LAD</ProgrammingLanguage>
        </AttributeList>
      </SW.Blocks.CompileUnit>
    </ObjectList>
  </SW.Blocks.OB>
</Document>
'''

_SYNTHETIC_HMI_TAG = '''<?xml version="1.0" encoding="utf-8"?>
<Document>
  <Hmi.Tag.Tag ID="0">
    <AttributeList>
      <LinearScaling>true</LinearScaling>
      <LogicalAddress>%DB10.DBD0</LogicalAddress>
      <Name>HMI_GearRatio</Name>
      <Persistency>false</Persistency>
      <ScalingHmiHigh>100</ScalingHmiHigh>
      <ScalingHmiLow>0</ScalingHmiLow>
      <ScalingPlcHigh>10</ScalingPlcHigh>
      <ScalingPlcLow>0</ScalingPlcLow>
    </AttributeList>
    <LinkList>
      <Connection TargetID="@OpenLink"><Name>PLC_Conn</Name></Connection>
      <DataType TargetID="@OpenLink"><Name>Real</Name></DataType>
    </LinkList>
    <ObjectList>
      <Hmi.Event.Event ID="9" CompositionName="Events">
        <AttributeList><Name>ChangeValue</Name></AttributeList>
        <ObjectList>
          <Hmi.Event.FunctionListEventHandler ID="A" CompositionName="EventHandler">
            <ObjectList>
              <Hmi.Event.FunctionListEntry ID="B" CompositionName="FunctionListEntries">
                <AttributeList><Name>ActivateScreen</Name></AttributeList>
                <ObjectList>
                  <Hmi.Event.FunctionListEntryParameter ID="C" CompositionName="Parameters">
                    <AttributeList><Name>Screen name</Name></AttributeList>
                    <LinkList><Value TargetID="@OpenLink"><Name>Service_Screen</Name></Value></LinkList>
                  </Hmi.Event.FunctionListEntryParameter>
                </ObjectList>
              </Hmi.Event.FunctionListEntry>
            </ObjectList>
          </Hmi.Event.FunctionListEventHandler>
        </ObjectList>
      </Hmi.Event.Event>
    </ObjectList>
  </Hmi.Tag.Tag>
</Document>
'''

_SYNTHETIC_OBJECTS_JSONL = '\n'.join([
    json.dumps({
        'object_id': 'o_1111111111111111',
        'parent_id': None,
        'native_type': 'Siemens.Engineering.Hmi.Tag.TagTable',
        'attributes': {'Name': 'Drive_Group'},
    }),
    json.dumps({
        'object_id': 'o_2222222222222222',
        'parent_id': 'o_1111111111111111',
        'native_type': 'Siemens.Engineering.Hmi.Tag.Tag',
        'attributes': {'Name': 'HMI_GearRatio'},
    }),
])

_SYNTHETIC_HMI_UNUSED_TAG = '''<?xml version="1.0" encoding="utf-8"?>
<Document>
  <Hmi.Tag.Tag ID="0">
    <AttributeList>
      <LogicalAddress>%DB99.DBW0</LogicalAddress>
      <Name>Unused_Template_Tag</Name>
      <Persistency>false</Persistency>
    </AttributeList>
    <LinkList>
      <Connection TargetID="@OpenLink"><Name>PLC_Conn</Name></Connection>
      <DataType TargetID="@OpenLink"><Name>Int</Name></DataType>
    </LinkList>
  </Hmi.Tag.Tag>
</Document>
'''

_SYNTHETIC_HMI_SCREEN = '''<?xml version="1.0" encoding="utf-8"?>
<Document>
  <Hmi.Screen.Screen ID="0">
    <AttributeList>
      <Name>Service_Screen</Name>
      <Number>3</Number>
    </AttributeList>
    <ObjectList>
      <Hmi.Screen.ScreenLayer ID="1" CompositionName="Layers">
        <ObjectList>
          <Hmi.Screen.TextField ID="10" CompositionName="ScreenItems">
            <AttributeList><Left>20</Left><Top>100</Top><Width>200</Width><Height>30</Height></AttributeList>
            <ObjectList>
              <MultilingualText ID="11" CompositionName="Text">
                <ObjectList>
                  <MultilingualTextItem ID="12" CompositionName="Items">
                    <AttributeList><Culture>ru-RU</Culture><Text><body><p>Передаточное<br />число</p></body></Text></AttributeList>
                  </MultilingualTextItem>
                </ObjectList>
              </MultilingualText>
            </ObjectList>
          </Hmi.Screen.TextField>
          <Hmi.Screen.IOField ID="2" CompositionName="ScreenItems">
            <AttributeList><Left>240</Left><Top>100</Top><Width>120</Width><Height>30</Height></AttributeList>
            <ObjectList>
              <Hmi.Dynamic.TagElementTrigger ID="5" CompositionName="ProcessValueTag">
                <LinkList>
                  <Tag TargetID="@OpenLink"><Name>HMI_GearRatio</Name></Tag>
                </LinkList>
              </Hmi.Dynamic.TagElementTrigger>
              <Hmi.Dynamic.SingleBitObjectEnablingAnimation ID="6" CompositionName="Animations">
                <AttributeList><BitPosition>0</BitPosition><ObjectEnabled>false</ObjectEnabled></AttributeList>
                <ObjectList>
                  <Hmi.Dynamic.TagElementTrigger ID="7" CompositionName="ObjectEnablingTag">
                    <LinkList><Tag TargetID="@OpenLink"><Name>Line_In_Motion</Name></Tag></LinkList>
                  </Hmi.Dynamic.TagElementTrigger>
                </ObjectList>
              </Hmi.Dynamic.SingleBitObjectEnablingAnimation>
              <Hmi.Dynamic.RangeAppearanceAnimation ID="8" CompositionName="Animations">
                <ObjectList>
                  <Hmi.Dynamic.TagElementTrigger ID="9" CompositionName="RangeTag">
                    <LinkList><Tag TargetID="@OpenLink"><Name>Guard_Open</Name></Tag></LinkList>
                  </Hmi.Dynamic.TagElementTrigger>
                  <Hmi.Dynamic.Range ID="10" CompositionName="RangeValues">
                    <AttributeList><LowerLimit>1</LowerLimit><UpperLimit>1</UpperLimit><BackColor>255, 0, 0</BackColor></AttributeList>
                  </Hmi.Dynamic.Range>
                </ObjectList>
              </Hmi.Dynamic.RangeAppearanceAnimation>
            </ObjectList>
          </Hmi.Screen.IOField>
        </ObjectList>
      </Hmi.Screen.ScreenLayer>
    </ObjectList>
  </Hmi.Screen.Screen>
</Document>
'''


_TIA_ROWS = [
    ('tia/objects.jsonl', 'JSONL', _SYNTHETIC_OBJECTS_JSONL),
    ('hw.aml', 'AML', _SYNTHETIC_AML),
    ('tag1.xml', 'XML', _SYNTHETIC_PLC_TAG),
    ('db10.xml', 'XML', _SYNTHETIC_DB),
    ('ob1.xml', 'XML', _SYNTHETIC_OB),
    ('raw/o_2222222222222222/native.xml', 'XML', _SYNTHETIC_HMI_TAG),
    ('htag2.xml', 'XML', _SYNTHETIC_HMI_UNUSED_TAG),
    ('scr3.xml', 'XML', _SYNTHETIC_HMI_SCREEN),
]


def synthetic_index_version(
    catalog: Catalog,
    project_id: str,
    rows: list[tuple[str, str, str | bytes]],
    *,
    exported_at: str = '2026-01-01T00:00:00Z',
    completeness: str = 'COMPLETE',
) -> tuple[dict, list[dict]]:
    """Register a synthetic version and return its exact selection and input objects.

    The fixture pins the SHA of each member in catalog metadata so both the
    builder and subsequent consumers can use the normal index verification path.
    Versions carry distinct receipt hashes when dates or members differ.
    """
    objects = []
    for member, kind, value in rows:
        data = value.encode('utf-8') if isinstance(value, str) else value
        objects.append({
            'object_id': member, 'kind': kind, 'content': data,
            'raw_sha256': hashlib.sha256(data).hexdigest(),
            'provenance': {'member': member},
        })
    receipt = json.dumps([exported_at, [(obj['object_id'], obj['raw_sha256']) for obj in objects]]).encode()
    version = catalog.add_version(
        project_id, hashlib.sha256(receipt).hexdigest(), {}, exported_at,
        sum(len(obj['content']) for obj in objects), 'VERIFIED', completeness,
        metadata={'raw_files': [
            {'path': obj['object_id'], 'sha256': obj['raw_sha256']} for obj in objects
        ]},
    )
    choice = {'project_pack_id': project_id, 'version_id': version['version_id']}
    return choice, [dict(obj, **choice) for obj in objects]


class AiPackParserTests(unittest.TestCase):
    def test_parsers_extract_clean_siemens_structures_blkmov_offsets_and_spatial_hmi(self):
        hw = parse_hardware_aml(_SYNTHETIC_AML)
        self.assertEqual(len(hw['stations']), 1)
        self.assertIn('192.168.10.5', hw['stations'][0]['ips'])

        tag = parse_plc_tag(_SYNTHETIC_PLC_TAG)
        self.assertEqual(tag['address'], '%Q10.0')

        db = parse_db_block(_SYNTHETIC_DB)
        members = db['sections']['Static']
        self.assertEqual(members[0]['offset'], 'DB10.DBD0')
        self.assertEqual(members[1]['offset'], 'DB10.DBX4.0')
        self.assertEqual(members[2]['offset'], 'DB10.DBW6')

        ob = parse_logic_block(_SYNTHETIC_OB)
        self.assertEqual(len(ob['networks']), 2)
        self.assertTrue(any('Heater_Out :=' in s for s in ob['networks'][0]['statements']))
        blkmov_stmt = ' '.join(ob['networks'][1]['statements'])
        self.assertIn('BLKMOV(', blkmov_stmt)
        self.assertIn('P#DB10.DBX0.0 WORD 4', blkmov_stmt)
        self.assertIn('P#M100.0 WORD 4', blkmov_stmt)

        htag = parse_hmi_tag(_SYNTHETIC_HMI_TAG)
        self.assertIn('PLC[0..10]->HMI[0..100]', htag['scaling'])
        self.assertTrue(any('ChangeValue: ActivateScreen(Service_Screen)' in e for e in htag['events']))

        obj_meta = parse_tia_objects_jsonl(_SYNTHETIC_OBJECTS_JSONL)
        self.assertEqual(obj_meta['o_2222222222222222']['parent_name'], 'Drive_Group')

        scr = parse_hmi_screen(_SYNTHETIC_HMI_SCREEN)
        self.assertEqual(len(scr['controls']), 1)
        self.assertEqual(scr['controls'][0]['label'], 'Передаточное число')
        self.assertIn('HMI_GearRatio', scr['controls'][0]['tags'])
        self.assertTrue(any('Line_In_Motion' in a and 'enabled=false' in a for a in scr['controls'][0]['animations']))
        self.assertTrue(any('Guard_Open' in a and 'bg(255, 0, 0)' in a for a in scr['controls'][0]['animations']))
        self.assertEqual(safe_folder_name('Line: 01 / Main?'), 'Line 01 Main')


class AiPackExportIntegrationTests(unittest.TestCase):
    def _build_synthetic_library(self, root: Path) -> tuple[Catalog, str, str, str, str]:
        """Activate a verified TIA snapshot with one intentionally uncovered system member."""
        lib_root = root / 'library'
        initialise(lib_root)
        catalog = Catalog(lib_root)
        p1 = catalog.register_project('Demo PLC', 'TIA_PORTAL', {'kind': 'synthetic', 'id': 'plc-1'})
        p2 = catalog.register_project('Demo Missing Classic', 'STEP7_CLASSIC', {'kind': 'synthetic', 'id': 'classic-2'})
        sys_rec = catalog.create_system('DemoLine', [p1['project_pack_id'], p2['project_pack_id']])

        p1_id = p1['project_pack_id']
        choice, objects = synthetic_index_version(catalog, p1_id, _TIA_ROWS)
        snapshot = pack_index.build_index(catalog, [choice], objects)
        index_id = snapshot['index_id']
        pack_index.activate_index(catalog, index_id)
        return catalog, index_id, sys_rec['system_id'], p1_id, p2['project_pack_id']

    def test_corrupt_snapshot_blocks_preview_and_preserves_chat(self):
        """A damaged index fails before destination writes, including on overwrite."""
        with tempfile.TemporaryDirectory() as tmp:
            catalog, index_id, system_id, _, _ = self._build_synthetic_library(Path(tmp))
            previous = export_ai_pack(catalog, system=system_id, write_manifest=True)
            out = Path(previous['destination'])
            contents = {entry.name: entry.read_bytes() for entry in out.iterdir()}
            index_path = catalog.root / pack_index.get_index(catalog, index_id)['relative_path']
            index_path.write_bytes(b'changed database')

            with self.assertRaisesRegex(CatalogError, 'INDEX_BYTES_CHANGED'):
                list_snapshot_chat_targets(catalog, index_id)
            with self.assertRaisesRegex(CatalogError, 'INDEX_BYTES_CHANGED'):
                export_ai_pack(catalog, system=system_id, mode='full', overwrite=True)
            self.assertEqual({entry.name: entry.read_bytes() for entry in out.iterdir()}, contents)

    def test_snapshot_changed_during_staging_preserves_chat(self):
        """Mutating the verified database during staging must abort before replacing the package."""
        with tempfile.TemporaryDirectory() as tmp:
            catalog, index_id, system_id, _, _ = self._build_synthetic_library(Path(tmp))
            previous = export_ai_pack(catalog, system=system_id)
            out = Path(previous['destination'])
            (out / 'My notes.md').write_bytes(b'keep user notes on snapshot change')
            contents = {entry.name: entry.read_bytes() for entry in out.iterdir()}
            registry_path = catalog.root / 'Catalog' / 'chat_exports.json'
            old_registry = registry_path.read_bytes()
            index_path = catalog.root / pack_index.get_index(catalog, index_id)['relative_path']
            write_bytes = Path.write_bytes
            mutated = False

            def mutate_after_staging(path, data):
                """Write the staged file and simulate a concurrent change to the index."""
                nonlocal mutated
                size = write_bytes(path, data)
                if not mutated and path.parent.name == 'package' and path.parent.parent.name.startswith('.staging_chat_'):
                    mutated = True
                    write_bytes(index_path, b'changed during staging')
                return size

            with patch.object(Path, 'write_bytes', mutate_after_staging):
                with self.assertRaisesRegex(CatalogError, 'INDEX_BYTES_CHANGED'):
                    export_ai_pack(catalog, system=system_id, mode='full', overwrite=True)
            self.assertTrue(mutated)
            self.assertEqual({entry.name: entry.read_bytes() for entry in out.iterdir()}, contents)
            self.assertEqual(registry_path.read_bytes(), old_registry)
            self.assertEqual(list(out.parent.glob('.staging_chat_*')), [])

    def test_partial_snapshot_keeps_retained_tag_and_starter_out_of_current_tables(self):
        """Keep current and retained versions separate in both output layouts."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = initialise(root / 'Library')
            pid = catalog.register_project('Synthetic PLC', 'TIA_PORTAL', {'fixture': 'coverage'})['project_pack_id']
            schema = 'factory-starter-summary-v1'
            old, old_objects = synthetic_index_version(catalog, pid, [
                ('raw/RetainedTag.xml', 'XML', _SYNTHETIC_PLC_TAG.replace('Heater_Out', 'RetainedTag')),
                ('old/STARTER_SUMMARY.json', 'JSON', json.dumps({'schema': schema, 'devices_total': 8})),
            ])
            first = pack_index.build_index(catalog, [old], old_objects)
            current, current_objects = synthetic_index_version(catalog, pid, [
                ('raw/CurrentTag.xml', 'XML', _SYNTHETIC_PLC_TAG.replace('Heater_Out', 'CurrentTag')),
                ('new/STARTER_SUMMARY.json', 'JSON', json.dumps({'schema': schema, 'devices_total': 1})),
                ('raw/skipped.xml', 'XML', b'\xff\x00'),
            ], exported_at='2026-01-02T00:00:00Z', completeness='PARTIAL')
            snapshot = pack_index.build_index(catalog, [current], current_objects, first['index_id'])
            self.assertEqual(snapshot['retained_source_selections'][0]['version_id'], old['version_id'])
            selected = {'projects': [pid], 'index_id': snapshot['index_id']}
            full = export_ai_pack(catalog, root / 'full', **selected, mode='full')
            self.assertEqual(full['coverage_status'], 'GAPS_PRESENT')
            self.assertEqual(full['retained_missing_count'], 2)
            self.assertEqual(full['skipped_objects_count'], 1)
            self.assertEqual(full['source_versions'][pid]['version_id'], current['version_id'])
            self.assertEqual(full['source_versions'][pid]['completeness'], 'PARTIAL')

            tags = (root / 'full' / '02_ТЕГИ_И_СИМВОЛЫ.md').read_text(encoding='utf-8')
            self.assertIn('CurrentTag', tags)
            self.assertNotIn('RetainedTag', tags)
            starter = (root / 'full' / '05b_ПРИВОДА_STARTER.md').read_text(encoding='utf-8')
            self.assertIn('**Устройств:** 1', starter)
            self.assertNotIn('**Устройств:** 8', starter)
            prompt = (root / 'full' / '00_ИНСТРУКЦИЯ_И_ПРОМПТ.md').read_text(encoding='utf-8')
            light = export_ai_pack(catalog, root / 'light', **selected)
            light_text = (root / 'light' / light['files'][0]['file']).read_text(encoding='utf-8')
            heading = 'Исторические объекты из прошлых снимков (не подтверждены в последней выгрузке)'
            for text in (prompt, light_text):
                self.assertIn('GAPS_PRESENT', text)
                self.assertIn('PARTIAL', text)
                self.assertIn('skipped_objects **1**', text)
                self.assertNotIn('полностью верифицировано', text)
                _, history = text.split(heading, 1)
                row = next(line for line in history.splitlines() if 'raw/RetainedTag.xml' in line)
                self.assertIn(old['version_id'], row)
                self.assertIn('2026-01-01T00:00:00', row)
                self.assertIn('MISSING_NOT_DELETED', row)
                self.assertIn('не подтверждает удаление', row)
            self.assertNotIn('RetainedTag', light_text.split('\n\n---\n\n', 1)[1])

            retained_only = pack_index.build_index(catalog, [current], [], snapshot['index_id'])
            summary = export_ai_pack(catalog, root / 'retained', projects=[pid], index_id=retained_only['index_id'])
            self.assertEqual(summary['indexed_projects'], [])
            self.assertEqual(summary['missing_projects'], [pid])
            text = (root / 'retained' / summary['files'][0]['file']).read_text(encoding='utf-8')
            self.assertIn('ТОЛЬКО ИСТОРИЧЕСКИЕ ОБЪЕКТЫ', text)
            target = list_snapshot_chat_targets(catalog, retained_only['index_id'])['projects'][0]
            self.assertEqual(target['object_count'], 0)
            self.assertEqual(target['retained_object_count'], retained_only['retained_missing'])

    def test_two_requested_versions_for_one_project_abort_before_publication(self):
        """Reject ambiguous current versions even when both contain valid STARTER summaries."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = initialise(root / 'Library')
            pid = catalog.register_project('Synthetic STARTER', 'SIEMENS_STARTER', {'fixture': 'ambiguity'})['project_pack_id']
            member = 'starter/STARTER_SUMMARY.json'
            old, old_objects = synthetic_index_version(catalog, pid, [
                (member, 'JSON', '{"schema":"factory-starter-summary-v1","devices_total":3}'),
            ])
            new, new_objects = synthetic_index_version(catalog, pid, [
                (member, 'JSON', '{"schema":"factory-starter-summary-v1","devices_total":2}'),
            ], exported_at='2026-01-02T00:00:00Z')
            snapshot = pack_index.build_index(catalog, [old, new], old_objects + new_objects)
            dest = root / 'ambiguous'
            with self.assertRaisesRegex(CatalogError, 'AI_PACK_MULTIPLE_CURRENT_VERSIONS'):
                export_ai_pack(catalog, dest, projects=[pid], index_id=snapshot['index_id'])
            self.assertFalse(dest.exists())

    def test_chat_folder_light_and_full_presets_without_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog, index_id, _, p1_id, p2_id = self._build_synthetic_library(root)

            # Default destination goes into <library>/Chat/<CleanName>/ without hashes or manifest.json
            light = export_ai_pack(catalog, None, system='DemoLine', mode='light')
            expected_dir = catalog.root / CHAT_SUBDIR / 'DemoLine'
            self.assertEqual(Path(light['destination']), expected_dir)
            self.assertEqual([f['file'] for f in light['files']], ['DemoLine.md'])
            self.assertFalse((expected_dir / 'manifest.json').exists())

            light_text = (expected_dir / 'DemoLine.md').read_text(encoding='utf-8')
            self.assertIn('Demo Missing Classic', light_text)
            self.assertIn('BLKMOV(SRCBLK := P#DB10.DBX0.0 WORD 4', light_text)
            self.assertIn('[IOField] "Передаточное число" → теги: `HMI_GearRatio`', light_text)
            self.assertIn('Unused_Template_Tag', light_text)  # full HMI tags now preserved within 50 MiB budget
            self.assertEqual(light['max_bytes'], DEFAULT_MAX_BYTES)

            # Switching same folder to 'full' with overwrite=True removes stale single file and writes 3-layer v4 files
            full = export_ai_pack(catalog, None, system='DemoLine', mode='full', overwrite=True)
            self.assertEqual(full['schema'], PACK_SCHEMA)
            self.assertEqual(full['max_files'], DEFAULT_MAX_FILES)
            self.assertLessEqual(full['file_count'], DEFAULT_MAX_FILES)
            self.assertEqual(full['indexed_projects'], [p1_id])
            self.assertEqual(full['missing_projects'], [p2_id])
            self.assertFalse((expected_dir / 'DemoLine.md').exists())
            prompt_text = (expected_dir / '00_ИНСТРУКЦИЯ_И_ПРОМПТ.md').read_text(encoding='utf-8')
            self.assertIn('Инструкция для ИИ (System Prompt)', prompt_text)
            self.assertIn('Помещается в окно 1M токенов целиком', prompt_text)
            self.assertTrue((expected_dir / '01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md').is_file())
            self.assertTrue((expected_dir / '02_ТЕГИ_И_СИМВОЛЫ.md').is_file())
            self.assertTrue((expected_dir / '03_ЛОГИКА_ПЛК.md').is_file())
            self.assertTrue((expected_dir / '04_БЛОКИ_ДАННЫХ_DB.md').is_file())
            self.assertTrue((expected_dir / '05_СВЯЗИ_XREF_СВОДКА.md').is_file())
            screens_text = (expected_dir / '07_HMI_ЭКРАНЫ_И_СКРИПТЫ.md').read_text(encoding='utf-8')
            self.assertIn('Разрешение: `Line_In_Motion`', screens_text)
            hmi_tags_text = (expected_dir / '08_HMI_ВСЕ_ТЕГИ.md').read_text(encoding='utf-8')
            self.assertIn('Unused_Template_Tag', hmi_tags_text)
            self.assertIn('### Таблица тегов: `Drive_Group`', hmi_tags_text)

            # Safety guards: forbidden inside Catalog/ or Indexes/ or library root directly
            for bad in (catalog.root, catalog.root / 'Catalog' / 'Demo', catalog.root / 'Indexes' / 'Demo', catalog.root / CHAT_SUBDIR):
                with self.assertRaises(CatalogError):
                    export_ai_pack(catalog, bad, system='DemoLine')

            # Target listing for GUI
            targets = list_snapshot_chat_targets(catalog, index_id)
            self.assertEqual([s['display_name'] for s in targets['systems']], ['DemoLine'])
            self.assertEqual([p['display_name'] for p in targets['projects']], ['Demo PLC'])

    def test_overwrite_preserves_user_files_and_edited_export(self):
        """Only unchanged managed files can disappear when changing presets."""
        with tempfile.TemporaryDirectory() as tmp:
            catalog, _, sys_id, _, _ = self._build_synthetic_library(Path(tmp))
            full = export_ai_pack(catalog, system=sys_id, mode='full')
            dest = Path(full['destination'])
            edited = '01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md'
            user_files = {
                'My notes.md': b'my notes',
                'User.csv': b'name,value\nuser,1\n',
                'Manual.pdf': b'%PDF-1.4 personal copy',
                'Read me.txt': b'my text',
                edited: b'edited generated Markdown',
            }
            for name, data in user_files.items():
                (dest / name).write_bytes(data)

            light = export_ai_pack(catalog, system=sys_id, mode='light', overwrite=True)
            self.assertEqual(Path(light['destination']), dest)
            self.assertEqual({p.name for p in dest.iterdir()}, {*user_files, 'DemoLine.md'})
            for name, data in user_files.items():
                self.assertEqual((dest / name).read_bytes(), data)

            # The edited filename conflicts with the full preset. An explicit
            # target refuses it and a default target publishes to a sibling.
            with self.assertRaisesRegex(FileExistsError, 'AI_PACK_DEST_CONFLICT'):
                export_ai_pack(catalog, dest, system=sys_id, mode='full', overwrite=True)
            alternate = export_ai_pack(catalog, system=sys_id, mode='full', overwrite=True)
            self.assertNotEqual(Path(alternate['destination']), dest)
            self.assertEqual((dest / edited).read_bytes(), user_files[edited])

    def test_same_project_and_system_name_get_stable_distinct_folders(self):
        """A project and a system with the same label retain distinct ownership."""
        with tempfile.TemporaryDirectory() as tmp:
            catalog, _, _, project_id, _ = self._build_synthetic_library(Path(tmp))
            system = catalog.create_system('Demo PLC', [project_id])
            project = export_ai_pack(catalog, projects=[project_id])
            project_dir = Path(project['destination'])
            original = (project_dir / 'Demo PLC.md').read_bytes()

            system_first = export_ai_pack(catalog, system=system['system_id'], overwrite=True)
            system_dir = Path(system_first['destination'])
            self.assertEqual(project_dir.name, 'Demo PLC')
            self.assertEqual(system_dir.parent, project_dir.parent)
            self.assertTrue(system_dir.name.startswith('Demo PLC_'))
            self.assertEqual(system_first['folder_name'], system_dir.name)
            self.assertEqual({p.name for p in system_dir.iterdir()}, {'Demo PLC.md'})
            with self.assertRaisesRegex(FileExistsError, 'belongs to another export'):
                export_ai_pack(catalog, project_dir, system=system['system_id'], overwrite=True)

            system_again = export_ai_pack(catalog, system=system['system_id'], overwrite=True, mode='full')
            self.assertEqual(Path(system_again['destination']), system_dir)
            self.assertEqual((project_dir / 'Demo PLC.md').read_bytes(), original)

    def test_unregistered_nonempty_destination_is_preserved(self):
        """Existing exports from before the registry and user folders are foreign."""
        with tempfile.TemporaryDirectory() as tmp:
            catalog, _, sys_id, _, _ = self._build_synthetic_library(Path(tmp))
            dest = catalog.root / CHAT_SUBDIR / 'DemoLine'
            dest.mkdir(parents=True)
            legacy = dest / 'DemoLine.md'
            legacy.write_bytes(b'old package without ownership records')
            with self.assertRaisesRegex(FileExistsError, 'nonempty folder has no export owner'):
                export_ai_pack(catalog, dest, system=sys_id, overwrite=True)
            alternate = export_ai_pack(catalog, system=sys_id, overwrite=True)
            self.assertNotEqual(Path(alternate['destination']), dest)
            self.assertEqual(legacy.read_bytes(), b'old package without ownership records')

    def test_staging_failure_leaves_previous_export_and_registry_intact(self):
        """Partial writes and silently corrupted bytes are rejected before publication."""
        with tempfile.TemporaryDirectory() as tmp:
            catalog, _, sys_id, _, _ = self._build_synthetic_library(Path(tmp))
            original = export_ai_pack(catalog, system=sys_id, mode='full')
            dest = Path(original['destination'])
            registry = catalog.root / 'Catalog' / 'chat_exports.json'
            old_files = {p.name: p.read_bytes() for p in dest.iterdir()}
            old_registry = registry.read_bytes()
            write_bytes = Path.write_bytes

            for failure in ('write', 'verify'):
                with self.subTest(failure=failure):
                    def broken_write(path, data):
                        if path.name == '02_ТЕГИ_И_СИМВОЛЫ.md':
                            if failure == 'write':
                                write_bytes(path, data[:17])
                                raise OSError('synthetic write failure')
                            # Same length, different hash.
                            data = bytes([data[0] ^ 1]) + data[1:]
                        return write_bytes(path, data)

                    error_type, message = (
                        (OSError, 'synthetic write failure') if failure == 'write'
                        else (CatalogError, 'AI_PACK_STAGE_VERIFY_FAILED')
                    )
                    with patch.object(Path, 'write_bytes', broken_write):
                        with self.assertRaisesRegex(error_type, message):
                            export_ai_pack(catalog, system=sys_id, mode='full', overwrite=True)
                    self.assertEqual({p.name: p.read_bytes() for p in dest.iterdir()}, old_files)
                    self.assertEqual(registry.read_bytes(), old_registry)
                    self.assertEqual(list(dest.parent.glob('.staging_chat_*')), [])

    def test_publication_failures_restore_previous_folder_and_registry(self):
        """A failed directory swap or registry write restores generated and user files."""
        with tempfile.TemporaryDirectory() as tmp:
            catalog, _, sys_id, _, _ = self._build_synthetic_library(Path(tmp))
            original = export_ai_pack(catalog, system=sys_id)
            dest = Path(original['destination'])
            (dest / 'My notes.md').write_bytes(b'keep across a rollback')
            before = {p.name: p.read_bytes() for p in dest.iterdir()}
            registry_path = catalog.root / 'Catalog' / 'chat_exports.json'
            previous_registry = registry_path.read_bytes()
            rename = Path.rename

            def blocked_rename(path, target):
                if path.name == 'package' and target == dest:
                    raise OSError('synthetic directory swap error')
                return rename(path, target)

            failures = (
                patch.object(Path, 'rename', blocked_rename),
                patch('coordinator.chat_publication.atomic_json', side_effect=OSError('synthetic registry error')),
            )
            for failure in failures:
                with self.subTest(failure=failure.attribute):
                    with failure, self.assertRaisesRegex(OSError, 'synthetic .* error'):
                        export_ai_pack(catalog, system=sys_id, mode='full', overwrite=True)
                    self.assertEqual({p.name: p.read_bytes() for p in dest.iterdir()}, before)
                    self.assertEqual(registry_path.read_bytes(), previous_registry)
                    self.assertEqual(list(dest.parent.glob('.staging_chat_*')), [])

    def test_mode_round_trip_cleans_managed_files_and_records_exact_ownership(self):
        """A preset change cleans stale generated files including an opt-in manifest."""
        with tempfile.TemporaryDirectory() as tmp:
            catalog, index_id, sys_id, _, _ = self._build_synthetic_library(Path(tmp))
            light = export_ai_pack(catalog, system=sys_id)
            dest = Path(light['destination'])
            (dest / 'Notes.md').write_bytes(b'keep my notes')

            full = export_ai_pack(catalog, system=sys_id, mode='full', overwrite=True, write_manifest=True)
            self.assertEqual(Path(full['destination']), dest)
            self.assertEqual(
                {p.name for p in dest.iterdir()},
                {f['file'] for f in full['files']} | {'Notes.md', 'manifest.json'},
            )
            again = export_ai_pack(catalog, system=sys_id, mode='light', overwrite=True)
            self.assertEqual(Path(again['destination']), dest)
            self.assertEqual({p.name for p in dest.iterdir()}, {'DemoLine.md', 'Notes.md'})
            self.assertEqual((dest / 'Notes.md').read_bytes(), b'keep my notes')

            registry = json.loads((catalog.root / 'Catalog' / 'chat_exports.json').read_text(encoding='utf-8'))
            self.assertEqual(registry['library_id'], catalog.library_id)
            [entry] = registry['exports']
            self.assertEqual((entry['scope_kind'], entry['scope_id']), ('system', sys_id))
            self.assertEqual(entry['destination'], 'DemoLine')
            self.assertEqual(entry['index_id'], index_id)
            self.assertEqual(entry['timestamp'], again['generated_at'])
            contents = (dest / 'DemoLine.md').read_bytes()
            self.assertEqual(entry['files'], [
                {'file': 'DemoLine.md', 'bytes': len(contents), 'sha256': hashlib.sha256(contents).hexdigest()},
            ])

    def test_project_set_scope_is_order_independent_and_distinct_from_library(self):
        """A project set keeps its owner across reordered arguments and duplicates."""
        with tempfile.TemporaryDirectory() as tmp:
            catalog, _, _, p1, p2 = self._build_synthetic_library(Path(tmp))
            root = Path(tmp)
            project_set = root / 'selected'
            export_ai_pack(catalog, project_set, projects=[p1, p2])
            registry_path = catalog.root / 'Catalog' / 'chat_exports.json'
            first = json.loads(registry_path.read_text(encoding='utf-8'))['exports'][0]
            self.assertEqual(first['scope_kind'], 'projects')

            export_ai_pack(catalog, project_set, projects=[p2, p1, p2], overwrite=True)
            export_ai_pack(catalog, root / 'all')
            selected, library = json.loads(registry_path.read_text(encoding='utf-8'))['exports']
            self.assertEqual(selected['scope_id'], first['scope_id'])
            self.assertEqual(Path(selected['destination']), project_set)
            self.assertEqual((library['scope_kind'], library['scope_id']), ('library', catalog.library_id))
            with self.assertRaisesRegex(FileExistsError, 'belongs to another export'):
                export_ai_pack(catalog, project_set, overwrite=True)

    def test_chat_export_dialog_single_selection_pdf_toggle_and_clean_path_preview(self):
        from PySide6.QtWidgets import QApplication
        from factory_desktop.ui.chat_export_dialog import ChatExportDialog

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog, index_id, sys_id, p1_id, _ = self._build_synthetic_library(root)
            targets = list_snapshot_chat_targets(catalog, index_id)
            dlg = ChatExportDialog(targets, preselect=('project', p1_id))
            self.addCleanup(dlg.close)
            app.processEvents()
            sel = dlg.selection()
            self.assertIsNotNone(sel)
            self.assertEqual(sel['kind'], 'project')
            self.assertEqual(sel['id'], p1_id)
            self.assertEqual(sel['mode'], 'full')
            self.assertFalse(sel['attach_source_pdfs'])
            self.assertTrue(dlg.attach_pdfs.isEnabled())
            self.assertIn('00_ИНСТРУКЦИЯ_И_ПРОМПТ.md', dlg.destination_preview.text())

            dlg.attach_pdfs.setChecked(True)
            app.processEvents()
            self.assertTrue(dlg.selection()['attach_source_pdfs'])
            self.assertIn('+ оригиналы .pdf', dlg.destination_preview.text())

            dlg.mode_light.setChecked(True)
            app.processEvents()
            self.assertFalse(dlg.attach_pdfs.isEnabled())
            self.assertEqual(dlg.selection()['mode'], 'light')
            self.assertFalse(dlg.selection()['attach_source_pdfs'])
            self.assertIn('Demo PLC.md', dlg.destination_preview.text())

    def test_classic_hardware_symbols_awl_dedup_and_budget_packing(self):
        """Check Classic parsing and output budgets against an authenticated snapshot."""
        hw_json = json.dumps({
            'netpro_subnets': [{'name': 'Ethernet(1)', 'type': 'INDUSTRIAL_ETHERNET'}],
            'network_systems': [{'name': 'PN-System', 'kind': 'PROFINET_IO_SYSTEM'}],
            'station_hardware': [{
                'station': {'name': 'CPU 317', 'station_family': 'S7-300'},
                'racks': [{
                    'rack': {'name': 'UR'},
                    'modules': [{'module_slot': 2, 'name': 'CPU 317-2 PN/DP', 'order_number': '6ES7 317-2EK14-0AB0'}],
                }],
            }],
        })
        chw = parse_classic_hardware_json(hw_json)
        self.assertEqual(chw['stations'][0]['racks'][0]['modules'][0]['name'], 'CPU 317-2 PN/DP')

        hier = parse_classic_hierarchy_json(json.dumps({
            'Programs': [{'StationName': 'CPU 317', 'ControllerDisplay': 'S120', 'ProgramName': 'Drive1', 'OrderNumber': '6SL3040', 'ProgramLogPath': 'P/Drive1', 'ModuleReadStatus': 'PRESENT'}],
        }))
        self.assertEqual(hier[0]['order_number'], '6SL3040')

        syms = parse_classic_symbols_csv('symbol,address_iec,address_local,data_type,comment\nPump_Run,Q 10.0,A 10.0,BOOL,Main pump\n', '5245')
        self.assertEqual(syms[0]['symbol'], 'Pump_Run')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib_root = root / 'library'
            initialise(lib_root)
            catalog = Catalog(lib_root)
            p_cls = catalog.register_project('ClassicDemo', 'STEP7_CLASSIC', {'kind': 'synthetic', 'id': 'cls-1'})
            big_xref = 'Block,Network,Line\n' + ('OB1,1,10\n' * 500)
            # Classic metadata, human CPU names, protected blocks, isolated 09 CSV, and STDOUT exclusion
            prog_inst_csv = (
                'ProgramInstanceId,ControllerId,ControllerDisplay,ProgramName,StationName,OrderNumber,ProgramLogPath,SymbolFile\n'
                'p4_abc123,c4_xyz789,CPU 317-2 PN/DP,MainProg,Station1,6ES7 317-2EK14-0AB0,P/MainProg,stored_symbols/5245/SYMBOLS.csv\n'
            )
            prot_csv = (
                'ControllerDisplay,Program,Block,Language,Status,KnowHowProtection,Message\n'
                'IM154-8F PN/DP CPU,SafeProg,FB1637,F-FB,PROTECTED,True,Safety block\n'
            )
            manual_csv = (
                'ControllerDisplay,Block,Language,Status,Message\n'
                'CPU 317-2 PN/DP,DB1002,DB,MANUAL_REQUIRED_TRUNCATED_SOURCE,Truncated\n'
            )
            tree_txt = 'OB1\n  FC10 MainPump\n'
            addr_usage_csv = 'Address,Total,Blocks\nQ10.0,3,OB1\n'

            self.assertEqual(parse_classic_program_instances_csv(prog_inst_csv)['p4_abc123']['human_label'], 'CPU 317-2 PN/DP / MainProg')
            self.assertEqual(parse_classic_protected_csv(prot_csv)[0]['block'], 'FB1637')
            self.assertEqual(parse_classic_manual_required_csv(manual_csv)[0]['block'], 'DB1002')

            rows = [
                ('proj/STEP7_HARDWARE_NETWORK.json', 'JSON', hw_json),
                ('proj/stored_symbols/5245/SYMBOLS.csv', 'CSV', 'symbol,address_iec,address_local,data_type,comment\nPump_Run,Q 10.0,A 10.0,BOOL,Main pump\n'),
                ('proj/source/controllers/c4_xyz789/programs/p4_abc123/blocks/DB1.awl', 'AWL', 'DATA_BLOCK DB 1\nSTRUCT\n Speed : REAL;\nEND_STRUCT;\nEND_DATA_BLOCK\n'),
                ('proj/recovery_phase2/p4_abc123/GENERATED_DB1.awl', 'AWL', 'DATA_BLOCK DB 1\nSTRUCT\n Speed : REAL;\nEND_STRUCT;\nEND_DATA_BLOCK\n'),
                ('proj/source/ALL_BLOCKS.awl', 'AWL', 'ORGANIZATION_BLOCK OB 1\nBEGIN\nEND_ORGANIZATION_BLOCK\n'),
                ('proj/source/controllers/c4_xyz789/programs/p4_abc123/blocks/OB1.awl', 'AWL', 'ORGANIZATION_BLOCK OB 1\nBEGIN\n CALL FC 10;\nEND_ORGANIZATION_BLOCK\n'),
                ('proj/derived/PROGRAM_STRUCTURE.csv', 'CSV', 'Caller,Network,NetworkTitle,Line,CallType,TargetRaw,Target,InstanceRaw,InstanceDB,SourceFile,SourceLine\nOB1,1,Main,1,CALL,FC10,FC10,,,OB1.awl,CALL FC10\n'),
                ('proj/derived/CROSS_REFERENCE_DERIVED.csv', 'CSV', big_xref),
                ('proj/STEP7_PROGRAM_INSTANCES.csv', 'CSV', prog_inst_csv),
                ('proj/STEP7_PROTECTED.csv', 'CSV', prot_csv),
                ('proj/STEP7_MANUAL_REQUIRED.csv', 'CSV', manual_csv),
                ('proj/derived/PROGRAM_STRUCTURE_TREE.txt', 'TXT', tree_txt),
                ('proj/derived/ADDRESS_USAGE_SUMMARY.csv', 'CSV', addr_usage_csv),
                ('proj/recovery_phase2/STDOUT.txt', 'TXT', 'INTERNAL_NOISE_STDOUT_DO_NOT_EXPORT'),
            ]
            choice, objects = synthetic_index_version(catalog, p_cls['project_pack_id'], rows)
            snapshot = pack_index.build_index(catalog, [choice], objects)
            pack_index.activate_index(catalog, snapshot['index_id'])

            # Multi-file v4 pack: human CPU name, protected block note, isolated 09 CSV, STDOUT excluded
            res_full = export_ai_pack(catalog, None, projects=['ClassicDemo'], mode='full', max_bytes=DEFAULT_MAX_BYTES)
            out_dir = catalog.root / CHAT_SUBDIR / 'ClassicDemo'
            self.assertTrue((out_dir / '09_XREF_ПОСТРОЧНЫЙ.csv').is_file())
            prompt_md = (out_dir / '00_ИНСТРУКЦИЯ_И_ПРОМПТ.md').read_text(encoding='utf-8')
            self.assertIn('FB1637', prompt_md)
            self.assertIn('DB1002', prompt_md)
            logic_md = (out_dir / '03_ЛОГИКА_ПЛК.md').read_text(encoding='utf-8')
            self.assertIn('CPU 317-2 PN/DP / MainProg / OB1', logic_md)
            self.assertNotIn('INTERNAL_NOISE_STDOUT_DO_NOT_EXPORT', logic_md)
            xref_md = (out_dir / '05_СВЯЗИ_XREF_СВОДКА.md').read_text(encoding='utf-8')
            self.assertIn('FC10 MainPump', xref_md)
            self.assertIn('Pump_Run', xref_md)

            # With 100 MiB budget in single-file mode: hardware, symbols, deduplicated DB1 (once!), OB1, and full XREF all included
            res = export_ai_pack(catalog, None, projects=['ClassicDemo'], mode='light', max_bytes=DEFAULT_MAX_BYTES, overwrite=True)
            out_md = (out_dir / 'ClassicDemo.md').read_text(encoding='utf-8')
            self.assertIn('CPU 317-2 PN/DP', out_md)
            self.assertIn('Pump_Run', out_md)
            self.assertEqual(out_md.count('DATA_BLOCK DB 1'), 1)  # recovery duplicate & ALL_BLOCKS skipped!
            self.assertIn('CALL FC 10', out_md)
            self.assertIn('CROSS_REFERENCE_DERIVED.csv', out_md)

            # With tiny budget: core stays intact, oversized CROSS_REFERENCE_DERIVED.csv is gracefully omitted with notice
            res_tight = export_ai_pack(catalog, None, projects=['ClassicDemo'], mode='light', max_bytes=20000, overwrite=True)
            out_tight = (out_dir / 'ClassicDemo.md').read_text(encoding='utf-8')
            self.assertIn('CPU 317-2 PN/DP', out_tight)
            self.assertIn('пропущен из-за лимита', out_tight)
            self.assertLess(res_tight['total_bytes'], res['total_bytes'])

    def test_max_files_cap_pdf_attachment_and_cross_linked_schematic_pages(self):
        """PDF text, cross-references, and attachments stay on pinned revisions."""
        from factory_desktop.services.pack_payloads import index_objects
        from test_pack_index_sources import pdf_pages

        if not Documents.capabilities()['pdfium']:
            self.skipTest('PDFium is required to build the synthetic PDF snapshot')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog, _, sys_id, p1_id, _ = self._build_synthetic_library(root)
            docs = Documents(catalog)
            choice, objects = synthetic_index_version(catalog, p1_id, _TIA_ROWS)
            selections = [choice]
            revisions = []
            for idx in range(1, 6):
                pdf_path = root / f'Schem_{idx}.pdf'
                text = (
                    'Sheet title Diagram 1 Drive 6SL3040-1MA01-0AA0 Output A10.0 -KM1'
                    if idx == 1 else f'Sheet title Diagram {idx} Relay -K{idx}'
                )
                pdf_path.write_bytes(pdf_pages([''] * 6 + [text]))
                revision = docs.import_pdf(pdf_path, display_name=f'Diagram_{idx}', system_ids=[sys_id])
                revisions.append(revision)
                # The first revision also has a selected page with no embedded text.
                doc_choice = {'system_id': sys_id, 'revision_id': revision['revision_id'],
                              'pages': [5, 6] if idx == 1 else [6]}
                selections.append(doc_choice)
                objects.extend(index_objects(catalog, [doc_choice], root))

            snapshot = pack_index.build_index(catalog, selections, objects)
            pack_index.activate_index(catalog, snapshot['index_id'])
            changed_pdf = root / 'Changed.pdf'
            changed_pdf.write_bytes(pdf_pages(['UnindexedNewPrimary']))
            new_revision = docs.import_pdf(changed_pdf, document_id=revisions[0]['document_id'])
            docs.set_primary_revision(document_id=revisions[0]['document_id'], revision_id=new_revision['revision_id'], system_id=sys_id)

            # 1) Strict max_files=11 forces overflow merge of 5 PDFs into <= 11 files total
            capped = export_ai_pack(
                catalog, None, system='DemoLine', mode='full', max_files=11, attach_source_pdfs=False, overwrite=True,
            )
            self.assertLessEqual(capped['file_count'], 11)
            self.assertEqual(capped['coverage_status'], 'GAPS_PRESENT')
            self.assertEqual(capped['document_gaps_count'], 1)
            out_dir = Path(capped['destination'])
            fnames = [f['file'] for f in capped['files']]
            self.assertTrue(any('ДОП_ДОКУМЕНТЫ_PDF.md' in n or 'ТЕКСТ_СХЕМ_PDF.md' in n for n in fnames))
            # Pre-linked PDF page 7 appears directly in 05_СВЯЗИ_XREF_СВОДКА.md for %Q10.0 (via German A10.0 match!)
            xref_txt = (out_dir / '05_СВЯЗИ_XREF_СВОДКА.md').read_text(encoding='utf-8')
            self.assertIn('Diagram_1: стр. 7', xref_txt)
            # Drive order number from PDF appears in 01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md unified summary!
            hw_txt = (out_dir / '01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md').read_text(encoding='utf-8')
            self.assertIn('6SL3040-1MA01-0AA0', hw_txt)

            # 2) With attach_source_pdfs=True and max_files=15: copies real .pdf files cleanly while obeying <= 15 files
            with_pdfs = export_ai_pack(
                catalog, None, system='DemoLine', mode='full', max_files=15, attach_source_pdfs=True, overwrite=True,
            )
            self.assertLessEqual(with_pdfs['file_count'], 15)
            self.assertTrue(with_pdfs['attach_source_pdfs'])
            pdf_out_files = [f['file'] for f in with_pdfs['files'] if f['file'].endswith('.pdf')]
            self.assertGreaterEqual(len(pdf_out_files), 1)
            for pf in pdf_out_files:
                self.assertTrue((out_dir / pf).read_bytes().startswith(b'%PDF-1.4'))
            idx_txt = (out_dir / '06_СХЕМЫ_ОГЛАВЛЕНИЕ_И_ИНДЕКС.md').read_text(encoding='utf-8')
            self.assertIn('Оригинальный PDF', idx_txt)
            attached_sha = {item['sha256'] for item in with_pdfs['files'] if item['file'].endswith('.pdf')}
            self.assertIn(revisions[0]['sha256'], attached_sha)
            self.assertNotIn(new_revision['sha256'], attached_sha)
            prompt = (out_dir / '00_ИНСТРУКЦИЯ_И_ПРОМПТ.md').read_text(encoding='utf-8')
            self.assertIn(revisions[0]['revision_id'], prompt)
            self.assertIn('NO_EMBEDDED_TEXT', prompt)
            self.assertNotIn(new_revision['revision_id'], prompt)
            self.assertFalse(any('UnindexedNewPrimary' in md.read_text(encoding='utf-8') for md in out_dir.glob('*.md')))


if __name__ == '__main__':
    unittest.main()
