"""Synthetic tests for STARTER Stage 4 (diff + Copilot AI pack), readable delivery folders, and Classic long-path fix."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from coordinator.ai_pack import (
    export_ai_pack,
    parse_starter_bico_csv,
    parse_starter_drive_params_csv,
    parse_starter_summary_json,
    parse_starter_topology_json,
)
from coordinator.classic_legacy_overlay import write_runtime_scripts
from coordinator.contracts import STARTER_PROJECT_PROFILE, STARTER_PROJECT_SELECTION
from coordinator.delivery import delivery_folder_name, find_delivery_dir, publish_verified_output
from coordinator.files import canonical, digest
from coordinator.pack_catalog import initialise
from coordinator.pack_index import activate_index, build_index
from coordinator.starter_catalog import (
    bico_values_equivalent,
    decode_ascii_param_array,
    describe_bico_source,
    enrich_param_description,
    format_enum_value,
    format_firmware_version,
    format_ipv4_from_indexed,
    is_readonly_param,
    is_trivial_bico_target,
    parse_starter_device_xml_metadata,
)
from coordinator.starter_export import (
    STARTER_RESULT_SCHEMA,
    parse_starter_xml_export,
    publish_starter_artifacts,
)
from coordinator.store import JobStore
from factory_desktop.services.pack_compare import compare_members, starter_semantic_diff
from factory_desktop.services.pack_deletion import execute_project_deletion, inspect_project_deletion
from factory_desktop.services.pack_payloads import index_objects
from factory_desktop.services.pack_sources import register_saved_packs, scan_saved_packs
from factory_desktop.services.pack_version import load_saved_version
from factory_desktop.services.raw_lazy import clear_cache
from factory_desktop.ui.version_compare import VersionComparison

from desktop.tests.test_starter_stage3_catalog_and_viewer import (
    _SyncTasks,
    _seed_classic_receipt,
    _seed_starter_receipt,
)

_APP = QApplication.instance() or QApplication([])


class StarterStage4CompareAndAiPackTests(unittest.TestCase):
    def tearDown(self):
        clear_cache()

    def test_starter_version_comparison_semantic_diff_and_dialog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / 'workspace'
            lib = root / 'library'
            s7p = root / 'projects' / 'DriveCabinet_01' / 'DriveCabinet_01.s7p'
            s7p.parent.mkdir(parents=True)
            s7p.write_bytes(b's7p-compare')

            _seed_starter_receipt(
                ws, lib, s7p,
                display_name='DriveCabinet_01',
                stamp='2026-12-08T10:00:00+00:00',
                ramp_up='4.5',
                bico_target='2090:0 (r2090.0)',
            )
            _seed_starter_receipt(
                ws, lib, s7p,
                display_name='DriveCabinet_01',
                stamp='2026-12-08T12:00:00+00:00',
                ramp_up='8.0',
                bico_target='2090:1 (r2090.1)',
            )

            catalog = initialise(lib, allow_existing=True)
            register_saved_packs(catalog, scan_saved_packs(ws, lib))
            pack = catalog.list_projects_with_versions()[0]
            versions = sorted(pack['versions'], key=lambda v: v['exported_at'])
            self.assertEqual(len(versions), 2)

            v1_data = load_saved_version(ws, pack, versions[0], [], library_root=catalog.root, lazy=False)
            v2_data = load_saved_version(ws, pack, versions[1], [], library_root=catalog.root, lazy=False)
            rows = compare_members(v1_data['raws'], v2_data['raws'], after_complete=True)

            by_member = {row['key'][1]: row for row in rows if row['key'][0] == 'STARTER'}
            self.assertEqual(by_member['DRIVE_PARAMS.csv']['state'], 'CHANGED')
            self.assertEqual(by_member['BICO_LINKS.csv']['state'], 'CHANGED')
            self.assertEqual(by_member['TOPOLOGY.json']['state'], 'SAME')

            # Offscreen Qt VersionComparison dialog renders semantic diffs cleanly.
            dialog = VersionComparison(ws, _SyncTasks(), v1_data['raws'], v2_data['raws'], True)
            params_item = next(
                dialog.tree.topLevelItem(i)
                for i in range(dialog.tree.topLevelItemCount())
                if (dialog.tree.topLevelItem(i).data(0, 0x0100)['key'][1] == 'DRIVE_PARAMS.csv')
            )
            dialog.select(params_item)
            diff_text = dialog.diff.toPlainText()
            self.assertIn('Изменено параметров: 2', diff_text)
            self.assertIn('- p1120 (Ramp-up time) = 4.5 s', diff_text)
            self.assertIn('+ p1120 (Ramp-up time) = 8.0 s', diff_text)
            self.assertFalse(dialog.raw_diff_toggle.isHidden())

            # Switching to raw text diff shows the underlying CSV unified diff.
            dialog.raw_diff_toggle.setChecked(True)
            raw_diff_text = dialog.diff.toPlainText()
            self.assertIn('--- Предыдущая версия', raw_diff_text)
            self.assertIn('+++ Выбранная версия', raw_diff_text)
            self.assertNotIn('Изменено параметров:', raw_diff_text)
            dialog.raw_diff_toggle.setChecked(False)

            bico_item = next(
                dialog.tree.topLevelItem(i)
                for i in range(dialog.tree.topLevelItemCount())
                if (dialog.tree.topLevelItem(i).data(0, 0x0100)['key'][1] == 'BICO_LINKS.csv')
            )
            dialog.select(bico_item)
            bico_diff = dialog.diff.toPlainText()
            self.assertIn('Изменено BICO-связей: 1', bico_diff)
            self.assertIn('- p840 (ON / OFF1) <- 2090:0 (r2090.0)', bico_diff)
            self.assertIn('+ p840 (ON / OFF1) <- 2090:1 (r2090.1)', bico_diff)

    def test_starter_dialog_uses_selected_coverage_and_can_show_raw_diff(self):
        """Check catalog and STARTER coverage through both views of the selected file."""
        header = 'Device,DriveObject,Parameter,Index,Name,Value,Unit\n'
        missing_row = 'D1,Axis1,p1080,0,Min speed,10,rpm\n'
        before_text = header + missing_row + 'D1,Axis1,p1120,0,Ramp-up,5,s\n'
        after_text = header + 'D1,Axis1,p1120,0,Ramp-up,8,s\n'
        metadata = {'starter_member': 'DRIVE_PARAMS.csv', 'starter_parse_completeness': 'COMPLETE'}
        before = {'name': 'DRIVE_PARAMS.csv', 'sha256': 'before', 'metadata': metadata}
        cases = (
            (False, 'COMPLETE', 'Нет наблюдения (неполная выгрузка): 1'),
            (True, 'PARTIAL', 'Нет наблюдения (неполная выгрузка): 1'),
            (True, 'COMPLETE', 'Удалено: 1'),
        )
        for version_complete, starter_coverage, absence in cases:
            with self.subTest(version_complete=version_complete, starter_coverage=starter_coverage):
                after = dict(before, sha256='after', metadata=dict(metadata, starter_parse_completeness=starter_coverage))
                dialog = VersionComparison('.', _SyncTasks(), [before], [after], version_complete)
                self.addCleanup(dialog.close)
                with patch('factory_desktop.ui.version_compare.preview_raw', side_effect=[
                    {'text': before_text}, {'text': after_text},
                ] * 3):
                    dialog.select(dialog.tree.topLevelItem(0))
                    semantic = dialog.diff.toPlainText()
                    self.assertIn(absence, semantic)
                    self.assertIn('- p1120 (Ramp-up) = 5 s', semantic)
                    self.assertIn('+ p1120 (Ramp-up) = 8 s', semantic)
                    self.assertFalse(dialog.raw_diff_toggle.isHidden())
                    self.assertEqual(dialog.raw_diff_toggle.text(), 'Исходный diff')

                    dialog.raw_diff_toggle.click()
                    self.assertIn('-' + missing_row.rstrip(), dialog.diff.toPlainText())
                    self.assertNotIn(absence, dialog.diff.toPlainText())
                    self.assertEqual(dialog.raw_diff_toggle.text(), 'Семантический diff')
                    if not (version_complete and starter_coverage == 'COMPLETE'):
                        self.assertIn('Новая выгрузка неполная', dialog.selection_state.text())

                    dialog.raw_diff_toggle.click()
                    self.assertEqual(dialog.diff.toPlainText(), semantic)

    def test_starter_semantic_diff_topology_summary_and_order_independence(self):
        csv_a = (
            'Device,DriveObject,Parameter,Index,Name,Value,DefaultValue,Changed,Unit,Source,RawXmlValue\n'
            'Drive1,Axis1,p1120[0],0,RampUp,5.0,10.0,1,s,COM,5.0\n'
            'Drive1,Axis1,p1082[0],0,MaxSpeed,1500,1500,0,rpm,XML,1500\n'
        )
        csv_b_reordered = (
            'Device,DriveObject,Parameter,Index,Name,Value,DefaultValue,Changed,Unit,Source,RawXmlValue\n'
            'Drive1,Axis1,p1082[0],0,MaxSpeed,1500,1500,0,rpm,XML,1500\n'
            'Drive1,Axis1,p1120[0],0,RampUp,5.0,10.0,1,s,COM,5.0\n'
        )
        diff_same = starter_semantic_diff('DRIVE_PARAMS.csv', csv_a, csv_b_reordered)
        self.assertIn('Изменено параметров: 0', diff_same)

        topo_old = json.dumps({'components': [{'device': 'D1', 'name': 'CU', 'component_type': 'CU240', 'order_number': '6SL3 244-0BB12-1FA0'}]})
        topo_new = json.dumps({'components': [
            {'device': 'D1', 'name': 'CU', 'component_type': 'CU240', 'order_number': '6SL3 244-0BB12-1FA0'},
            {'device': 'D1', 'name': 'PM', 'component_type': 'PM240', 'order_number': '6SL3 210-1PE21-8UL0'},
        ]})
        topo_diff = starter_semantic_diff('TOPOLOGY.json', topo_old, topo_new)
        self.assertIn('добавлено 1', topo_diff)
        self.assertIn('+ D1 / PM (PM240) [6SL3 210-1PE21-8UL0]', topo_diff)

        sum_old = json.dumps({'devices_total': 1, 'drive_objects_total': 1, 'parameters_changed': 2, 'bico_links_total': 1, 'dcc_units': []})
        sum_new = json.dumps({'devices_total': 1, 'drive_objects_total': 1, 'parameters_changed': 5, 'bico_links_total': 2, 'dcc_units': [{'device': 'D1', 'name': 'Chart1'}]})
        sum_diff = starter_semantic_diff('STARTER_SUMMARY.json', sum_old, sum_new)
        self.assertIn('- Изменённых параметров: 2', sum_diff)
        self.assertIn('+ Изменённых параметров: 5', sum_diff)
        self.assertIn('+ DCC-схема: D1 / Chart1', sum_diff)

        missing_summary = starter_semantic_diff('STARTER_SUMMARY.json', sum_new, '')
        self.assertIn('? Изменённых параметров: Нет наблюдения (неполная выгрузка)', missing_summary)
        self.assertIn('? DCC-схема: D1 / Chart1 | Нет наблюдения (неполная выгрузка)', missing_summary)
        self.assertFalse(any(line.startswith('- ') for line in missing_summary.splitlines()))

    def test_starter_semantic_diff_separates_defaults_sources_and_duplicate_key_conflicts(self):
        csv_old = (
            'Device,DriveObject,Parameter,Index,Name,Value,DefaultValue,Changed,Unit,Source,RawXmlValue\n'
            'Drive1,Axis1,p1120,0,RampUp,5.0,5.0,0,s,XML,5.0\n'
        )
        csv_new_default = (
            'Device,DriveObject,Parameter,Index,Name,Value,DefaultValue,Changed,Unit,Source,RawXmlValue\n'
            'Drive1,Axis1,p1120,0,RampUp,5.0,6.0,0,s,COM+XML,5.0\n'
        )
        meta_diff = starter_semantic_diff('DRIVE_PARAMS.csv', csv_old, csv_new_default)
        self.assertIn('Изменено параметров: 0', meta_diff)
        self.assertIn('Заводские/служебные: 1', meta_diff)
        self.assertIn('DefaultValue: 5.0 -> 6.0', meta_diff)
        self.assertIn('Source: XML -> COM+XML', meta_diff)
        self.assertNotIn('Инженерные значения параметров совпадают', meta_diff)

        csv_dup = (
            'Device,DriveObject,Parameter,Index,Name,Value,DefaultValue,Changed,Unit,Source,RawXmlValue\n'
            'Drive1,Axis1,p1080,0,MinSpeed,10,0,1,rpm,XML,10\n'
            'Drive1,Axis1,p1080,0,MinSpeed,20,0,1,rpm,XML,20\n'
        )
        dup_diff = starter_semantic_diff('DRIVE_PARAMS.csv', csv_old, csv_dup)
        self.assertIn('Конфликты ключей: 1', dup_diff)
        self.assertIn('КОНФЛИКТ КЛЮЧА (выбранная версия): p1080', dup_diff)
        self.assertIn('10, 20', dup_diff)

        bico_old = (
            'Device,DriveObject,Parameter,Index,Name,Target,RawXmlValue,DecodedByCom\n'
            'Drive1,Axis1,p840,0,ON,2090:0,137034752,1\n'
        )
        bico_dup = (
            'Device,DriveObject,Parameter,Index,Name,Target,RawXmlValue,DecodedByCom\n'
            'Drive1,Axis1,p840,0,ON,2090:0,137034752,1\n'
            'Drive1,Axis1,p840,0,ON,2090:1,137034753,1\n'
        )
        bico_conflict = starter_semantic_diff('BICO_LINKS.csv', bico_old, bico_dup)
        self.assertIn('Конфликты ключей: 1', bico_conflict)
        self.assertIn('КОНФЛИКТ КЛЮЧА (выбранная версия): p840', bico_conflict)

    def test_unified_classic_and_starter_system_pack_copilot_index_and_ai_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / 'workspace'
            lib = root / 'library'
            s7p = root / 'projects' / 'ConveyorLine_01' / 'ConveyorLine_01.s7p'
            s7p.parent.mkdir(parents=True)
            s7p.write_bytes(b's7p-unified')

            _seed_classic_receipt(ws, lib, s7p, display_name='ConveyorLine_01')
            _seed_starter_receipt(ws, lib, s7p, display_name='ConveyorLine_01', ramp_up='7.5', bico_target='2090:0 (r2090.0)')

            catalog = initialise(lib, allow_existing=True)
            register_saved_packs(catalog, scan_saved_packs(ws, lib))

            # Auto-linked unified System Pack must contain both Classic PLC and STARTER drives.
            systems = catalog.list_systems()
            self.assertEqual(len(systems), 1)
            sys_rec = systems[0]
            self.assertEqual(sys_rec['display_name'], 'ConveyorLine_01')
            self.assertEqual(len(sys_rec['member_project_pack_ids']), 2)

            # Build and activate a real Copilot index over both members.
            projects_with_vers = catalog.list_projects_with_versions()
            selections = [
                {'project_pack_id': p['project_pack_id'], 'version_id': p['versions'][0]['version_id']}
                for p in projects_with_vers
            ]
            indexed = list(index_objects(catalog, selections, ws))
            logical_ids = {obj['logical_object_id'] for obj in indexed}
            self.assertIn('starter/DRIVE_PARAMS.csv', logical_ids)
            self.assertIn('starter/BICO_LINKS.csv', logical_ids)
            self.assertIn('starter/TOPOLOGY.json', logical_ids)

            snap = build_index(catalog, selections, indexed)
            activate_index(catalog, snap['index_id'])

            # Full mode AI Knowledge Pack contains PLC logic + unified drives + STARTER layer.
            full_res = export_ai_pack(catalog, root / 'ai_full', system=sys_rec['system_id'], mode='full')
            out_full = Path(full_res['destination'])
            self.assertTrue((out_full / '00_ИНСТРУКЦИЯ_И_ПРОМПТ.md').is_file())
            self.assertTrue((out_full / '01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md').is_file())
            self.assertTrue((out_full / '03_ЛОГИКА_ПЛК.md').is_file())
            self.assertTrue((out_full / '05b_ПРИВОДА_STARTER.md').is_file())

            prompt_txt = (out_full / '00_ИНСТРУКЦИЯ_И_ПРОМПТ.md').read_text(encoding='utf-8')
            self.assertIn('05b_ПРИВОДА_STARTER.md', prompt_txt)
            self.assertIn('Siemens STARTER', prompt_txt)

            hw_txt = (out_full / '01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md').read_text(encoding='utf-8')
            self.assertIn('MainDrive', hw_txt)
            self.assertIn('6SL3 244-0BB12-1FA0', hw_txt)

            starter_txt = (out_full / '05b_ПРИВОДА_STARTER.md').read_text(encoding='utf-8')
            self.assertIn('`p1120`', starter_txt)
            self.assertIn('7.5', starter_txt)
            self.assertIn('2090:0 (r2090.0)', starter_txt)
            self.assertIn('SpeedControl_DCC', starter_txt)

            plc_txt = (out_full / '03_ЛОГИКА_ПЛК.md').read_text(encoding='utf-8')
            self.assertIn('ORGANIZATION_BLOCK OB1', plc_txt)

            # Light single-file mode also embeds STARTER parameters, BICO, and PLC logic cleanly.
            light_res = export_ai_pack(catalog, root / 'ai_light', system=sys_rec['system_id'], mode='light')
            light_file = Path(light_res['destination']) / light_res['files'][0]['file']
            light_txt = light_file.read_text(encoding='utf-8')
            self.assertIn('Привода Siemens STARTER', light_txt)
            self.assertIn('2090:0 (r2090.0)', light_txt)
            self.assertIn('ORGANIZATION_BLOCK OB1', light_txt)

    def test_ai_pack_starter_csv_parser_filters_default_noise(self):
        csv_text = (
            'Device,DriveObject,Parameter,Index,Name,Value,DefaultValue,Changed,Unit,Source,RawXmlValue\n'
            'D1,Axis1,p1082[0],0,MaxSpeed,1500,1500,0,rpm,XML,1500\n'
            'D1,Axis1,p1120[0],0,RampUp,6.0,10.0,1,s,COM,6.0\n'
            'D1,Axis1,p9999[0],0,UnusedDefault,0,0,0,,XML,0\n'
            'D1,Axis1,p4321[0],0,CustomLimit,42,10,1,A,XML,42\n'
        )
        parsed = parse_starter_drive_params_csv(csv_text)
        self.assertEqual(parsed['total_count'], 4)
        passport_names = [r['parameter'] for r in parsed['passport_rows']]
        changed_names = [r['parameter'] for r in parsed['changed_rows']]
        self.assertEqual(passport_names, ['p1082[0]', 'p1120[0]'])
        self.assertEqual(changed_names, ['p4321[0]'])
        self.assertNotIn('p9999[0]', passport_names + changed_names)

        self.assertIsNone(parse_starter_summary_json('{"schema":"other"}'))
        self.assertEqual(parse_starter_topology_json('{"schema":"other"}'), [])
        self.assertEqual(len(parse_starter_bico_csv(
            'Device,DriveObject,Parameter,Index,Name,Target,RawXmlValue,DecodedByCom\n'
            'D1,Axis1,p840[0],0,ON,2090:0,137034752,1\n'
        )), 1)

    def test_starter_catalog_descriptions_bico_decoding_and_xml_metadata(self):
        name, unit = enrich_param_description('p1120[0]', 'p1120[0]', '')
        self.assertEqual(name, 'Ramp-function generator ramp-up time')
        self.assertEqual(unit, 's')
        # Existing descriptive COM text is preserved verbatim.
        kept_name, kept_unit = enrich_param_description('p1120[0]', 'Custom Ramp Time', 's')
        self.assertEqual(kept_name, 'Custom Ramp Time')
        self.assertEqual(kept_unit, 's')

        self.assertTrue(is_readonly_param('r7801[12]'))
        self.assertFalse(is_readonly_param('p1120[0]'))
        self.assertTrue(bico_values_equivalent('1', '65536'))
        self.assertTrue(bico_values_equivalent('722:0:.', '47316992'))
        self.assertFalse(bico_values_equivalent('722:0:.', '0'))
        self.assertTrue(is_trivial_bico_target('1', '65536'))
        self.assertTrue(is_trivial_bico_target('0', '0'))
        self.assertFalse(is_trivial_bico_target('722:0:.', '47316992'))

        self.assertEqual(describe_bico_source('722:0:.'), 'r722.0 — CU Digital Input DI 0')
        self.assertEqual(describe_bico_source('755:0:.'), 'r755[0] — CU Analog Input AI 0')
        self.assertEqual(describe_bico_source('52:3:.'), 'r52.3 — ZSW1.3 Fault present')
        self.assertIn('STW1.0 ON/OFF1', describe_bico_source('2090:0:.'))

        self.assertEqual(format_firmware_version('4602102'), 'V4.60.21.02')
        self.assertEqual(format_ipv4_from_indexed({0: '192', 1: '168', 2: '10', 3: '25'}), '192.168.10.25')
        self.assertEqual(format_ipv4_from_indexed({0: '0', 1: '0', 2: '0', 3: '0'}), '')
        self.assertEqual(decode_ascii_param_array({0: '100', 1: '114', 2: '118', 3: '49', 4: '0'}), 'drv1')
        self.assertIn('Standard telegram 1', format_enum_value('p922', '1'))

        meta = parse_starter_device_xml_metadata(
            b'<Device OutputTypeName="SINAMICS CUG120C V4.6" Package="SSP Sinamics G120 V4.6">'
            b'<BusAddress Value="5"/></Device>'
        )
        self.assertEqual(meta['output_type_name'], 'SINAMICS CUG120C V4.6')
        self.assertEqual(meta['bus_address'], '5')

    def test_ai_pack_starter_drops_readonly_noise_trivial_bico_and_builds_passports(self):
        # Simulate an older STARTER CSV containing read-only r* noise, false packed BICO diffs,
        # empty p2051 zero tails, PROFINET byte arrays, and a noisy internal OEM array.
        rows = [
            'Device,DriveObject,Parameter,Index,Name,Value,DefaultValue,Changed,Unit,Source,RawXmlValue',
            'Drive_01,Control_Unit,r18[0],0,r18,4602102,0,1,,XML,4602102',
            'Drive_01,Control_Unit,r206[0],0,r206,1.5,0,1,,XML,1.5',
            'Drive_01,Control_Unit,p304[0],0,p304,380,400,1,,XML,380',
            'Drive_01,Control_Unit,p305[0],0,p305,3.65,0,1,,XML,3.65',
            'Drive_01,Control_Unit,p307[0],0,p307,1.5,0,1,,XML,1.5',
            'Drive_01,Control_Unit,p311[0],0,p311,1420,0,1,,XML,1420',
            'Drive_01,Control_Unit,p844[0],0,p844,1,65536,1,,COM,65536',
            'Drive_01,Control_Unit,p2051[0],0,p2051,52:0,52:0,0,,XML,3407872',
            'Drive_01,Control_Unit,p2051[1],1,p2051,0,0,0,,XML,0',
            'Drive_01,Control_Unit,p2051[2],2,p2051,0,0,0,,XML,0',
            'Drive_01,Control_Unit,p8921[0],0,p8921,10,0,1,,XML,10',
            'Drive_01,Control_Unit,p8921[1],1,p8921,0,0,0,,XML,0',
            'Drive_01,Control_Unit,p8921[2],2,p8921,1,0,1,,XML,1',
            'Drive_01,Control_Unit,p8921[3],3,p8921,55,0,1,,XML,55',
        ]
        # Add 25 noisy read-only r7801 rows and 10 internal p7766 OEM buffer rows.
        for i in range(25):
            rows.append(f'Drive_01,Control_Unit,r7801[{i}],{i},r7801,255,0,1,,XML,255')
        for i in range(10):
            rows.append(f'Drive_01,Control_Unit,p7766[{i}],{i},p7766,{100 + i},0,1,,XML,{100 + i}')

        parsed = parse_starter_drive_params_csv('\n'.join(rows) + '\n')
        all_kept_params = [r['parameter'] for r in parsed['passport_rows'] + parsed['changed_rows']]
        self.assertFalse(any(p.startswith('r7801') for p in all_kept_params))
        self.assertNotIn('p844[0]', all_kept_params)  # 1 == 65536 false-positive eliminated
        self.assertNotIn('p2051[1]', all_kept_params)  # zero indexed tail skipped
        self.assertNotIn('p2051[2]', all_kept_params)
        self.assertIn('p7766[0..9]', all_kept_params)  # 10 OEM array rows collapsed to 1
        self.assertEqual(parsed['omitted_readonly_count'], 27)
        self.assertEqual(len(parsed['passports']), 1)
        pp = parsed['passports'][0]
        self.assertEqual(pp['firmware'], 'V4.60.21.02')
        self.assertEqual(pp['ip_address'], '10.0.1.55')
        self.assertIn('1.5 kW', pp['power_unit'])
        self.assertIn('1420 rpm', pp['motor_nameplate'])

        # BICO parser hides trivial = 0 / = 1 links and decodes real terminal links.
        bico_rows = parse_starter_bico_csv(
            'Device,DriveObject,Parameter,Index,Name,Target,RawXmlValue,DecodedByCom\n'
            'Drive_01,Control_Unit,p844[0],0,p844,1,65536,1\n'
            'Drive_01,Control_Unit,p840[0],0,p840,722:0:.,47316992,1\n'
        )
        self.assertEqual(len(bico_rows), 1)
        self.assertEqual(bico_rows[0]['name'], 'BI: ON / OFF (OFF1)')
        self.assertEqual(bico_rows[0]['decoded'], 'r722.0 — CU Digital Input DI 0')

    def test_readable_delivery_folder_naming_compat_and_deletion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / 'workspace'
            lib = root / 'library'
            s7p = root / 'projects' / 'PressUnit_03' / 'PressUnit_03.s7p'
            s7p.parent.mkdir(parents=True)
            s7p.write_bytes(b's7p-deliv')

            seeded = _seed_starter_receipt(ws, lib, s7p, display_name='PressUnit_03')
            receipt_path = ws / 'state/jobs/receipts' / f"{seeded['job_id']}.json"
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))

            folder_name = delivery_folder_name(receipt)
            self.assertTrue(folder_name.startswith('PressUnit_03_STARTER_'))
            self.assertLessEqual(len(folder_name), 56)

            # Reserved Windows name is sanitized safely.
            reserved_receipt = json.loads(json.dumps(receipt))
            reserved_receipt['request']['source']['display_name'] = 'CON'
            self.assertTrue(delivery_folder_name(reserved_receipt).startswith('export_STARTER_'))

            # Publish creates readable folder and is idempotent.
            pub1 = publish_verified_output(receipt, lib, workspace=ws)
            delivered_dir = Path(pub1['path'])
            self.assertEqual(delivered_dir.name, folder_name)
            self.assertTrue((delivered_dir / 'MANIFEST.json').is_file())
            pub2 = publish_verified_output(receipt, lib, workspace=ws)
            self.assertEqual(pub2['path'], pub1['path'])
            self.assertEqual(find_delivery_dir(lib, seeded['job_id'], receipt).resolve(), delivered_dir.resolve())

            # Pack deletion finds and removes BOTH readable delivery folder and workspace starter job folder.
            catalog = initialise(lib, allow_existing=True)
            register_saved_packs(catalog, scan_saved_packs(ws, lib))
            pid = catalog.list_projects()[0]['project_pack_id']
            plan = inspect_project_deletion(catalog, pid, workspace=ws)
            deletable = {Path(p).resolve() for p in plan['deletable_paths']}
            self.assertIn(delivered_dir.resolve(), deletable)
            self.assertIn(seeded['output_dir'].resolve(), deletable)

            report = execute_project_deletion(catalog, pid, delete_files=True, workspace=ws)
            self.assertFalse(delivered_dir.exists())
            self.assertFalse(seeded['output_dir'].exists())
            self.assertGreater(report['deleted_files_count'], 0)

    def test_classic_recovery_overlay_short_attempt_paths_and_longpath_json_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            scripts = write_runtime_scripts(td)
            recovery_ps1 = scripts['recovery'].read_text(encoding='utf-8-sig')
            worker_ps1 = scripts['worker'].read_text(encoding='utf-8-sig')
            self.assertNotIn('(SafeName $Program)', recovery_ps1)
            self.assertIn('Ensure-LegacyDirectory $attemptDir', recovery_ps1)
            self.assertIn('Ensure-LegacyDirectory $phaseRoot', recovery_ps1)
            self.assertIn('Ensure-LegacyDirectory $TempDir', worker_ps1)

            ps32 = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'SysWOW64/WindowsPowerShell/v1.0/powershell.exe'
            if os.name == 'nt' and ps32.is_file():
                legacy_common = Path(__file__).resolve().parents[2] / 'native/classic/LegacyCommon.ps1'
                deep_target = td / ('d' * 85) / ('e' * 85) / ('f' * 85) / 'INPUT.json'
                self.assertGreater(len(str(deep_target)), 275)
                probe = td / 'probe_lp.ps1'
                probe.write_text(
                    f". '{legacy_common}'\n"
                    f"$p = '{deep_target}'\n"
                    f"Write-Step7JsonAtomic ([PSCustomObject]@{{ok=$true;len=$p.Length}}) $p 4\n"
                    f"$doc = Read-LegacySharedJson $p\n"
                    f"if (-not $doc.ok -or $doc.len -ne $p.Length) {{ throw 'LP_MISMATCH' }}\n",
                    encoding='utf-8-sig',
                )
                try:
                    proc = subprocess.run(
                        [str(ps32), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(probe)],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                finally:
                    subprocess.run(
                        [str(ps32), '-NoProfile', '-NonInteractive', '-Command',
                         f"if ([IO.Directory]::Exists('\\\\?\\{td / ('d' * 85)}')) {{ [IO.Directory]::Delete('\\\\?\\{td / ('d' * 85)}', $true) }}"],
                        capture_output=True, check=False,
                    )


if __name__ == '__main__':
    unittest.main()
