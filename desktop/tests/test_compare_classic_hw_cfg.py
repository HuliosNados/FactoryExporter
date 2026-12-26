import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / 'tools' / 'compare_classic_hw_cfg.py'
CFG = (
    'FILEVERSION "3.2"\n'
    'STATION S7400 , "Line ä, PLC"\nBEGIN\nEND\n'
    'SUBNET INDUSTRIAL_ETHERNET , "Ethernet(1)"\nBEGIN\nEND\n'
)
STATION = {'kind': 'STATION', 'station_family': 'S7-400', 'name': 'Line ä, PLC'}


class CompareClassicHardwareTests(unittest.TestCase):
    def compare(self, cfg=CFG, objects=None, errors=(), relations=(), **extra):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg_path = root / 'station.cfg'
            manifest_path = root / 'STEP7_HARDWARE_NETWORK.json'
            cfg_path.write_bytes(cfg.encode('cp1252'))
            manifest_path.write_text(json.dumps({
                'schema': 'factory-classic-hardware-v1',
                'objects': [STATION] if objects is None else objects,
                'relations': list(relations),
                'network_systems': [{'name': 'Ethernet(1)', 'kind': 'PROFINET_IO_SYSTEM'}],
                'errors': list(errors),
                **extra,
            }), encoding='utf-8')
            result = subprocess.run(
                [sys.executable, str(SCRIPT), '--cfg', str(cfg_path), '--manifest', str(manifest_path),
                 '--cfg-encoding', 'cp1252'],
                capture_output=True, text=True, encoding='utf-8',
            )
            self.assertTrue(result.stdout, result.stderr)
            return result.returncode, json.loads(result.stdout)

    def test_station_match_leaves_even_identically_named_subnet_unavailable(self):
        code, result = self.compare()
        self.assertEqual((code, result['status']), (2, 'PARTIAL_MATCH'))
        self.assertEqual(result['station']['name_status'], 'MATCH')
        self.assertEqual(result['station']['family_status'], 'MATCH')
        self.assertEqual(result['subnets']['status'], 'UNAVAILABLE')
        self.assertEqual(result['subnets']['cfg_declarations'],
                         [{'type': 'INDUSTRIAL_ETHERNET', 'name': 'Ethernet(1)'}])
        self.assertEqual(result['inputs']['cfg']['sha256'], hashlib.sha256(CFG.encode('cp1252')).hexdigest())
        self.assertEqual(len(result['inputs']['manifest']['sha256']), 64)

    def test_station_family_difference_requires_an_exact_unique_name(self):
        code, result = self.compare(objects=[{**STATION, 'station_family': 'S7-300'}])
        self.assertEqual((code, result['status']), (1, 'DIFFERENCE'))
        self.assertEqual(result['station']['family_status'], 'DIFFERENT')

    def test_connection_declarations_are_inventory_separate_from_subnets(self):
        cfg = CFG + 'COMM_CONNECTION S7_CONNECTION , "1", "Local", "Other"\nBEGIN\nEND\n'
        code, result = self.compare(cfg=cfg)
        self.assertEqual((code, result['status']), (2, 'PARTIAL_MATCH'))
        self.assertEqual(result['connections']['status'], 'UNAVAILABLE')
        self.assertEqual(result['connections']['cfg_declarations'],
                         [{'type': 'S7_CONNECTION', 'arguments': ['1', 'Local', 'Other']}])
        self.assertEqual(len(result['subnets']['cfg_declarations']), 1)

    def test_native_version_24_reports_rack_and_module_declarations(self):
        cfg = (
            'FILEVERSION "2.4"\n'
            'STATION S7400 , "Line ä, PLC"\nBEGIN\nEND\n'
            'RACK 0, "6ES7 400-1TA00-0AA0", "UR1"\nBEGIN\nEND\n'
            'RACK 0, SLOT 1, "6ES7 407-0KA00-0AA0", "PS407 10A"\nBEGIN\nEND\n'
            'RACK 0, SLOT 3, "6ES7 414-1XG01-0AB0", "CPU414-1(1)"\nBEGIN\nEND\n'
        )
        code, result = self.compare(cfg=cfg)
        self.assertEqual((code, result['status'], result['cfg_fileversion']), (2, 'PARTIAL_MATCH', '2.4'))
        self.assertEqual(result['hardware']['status'], 'UNAVAILABLE')
        self.assertEqual(
            [(row['rack'], row['slot'], row['catalog_identifier'], row['name'])
             for row in result['hardware']['cfg_declarations']],
            [(0, None, '6ES7 400-1TA00-0AA0', 'UR1'),
             (0, 1, '6ES7 407-0KA00-0AA0', 'PS407 10A'),
             (0, 3, '6ES7 414-1XG01-0AB0', 'CPU414-1(1)')],
        )

    def test_rack_subslot_and_catalog_version_are_kept_separately(self):
        cfg = (
            CFG
            + 'RACK 0, SLOT 2, SUBSLOT 1, "_S7H_SUBMODULE" "V2.0", "MPI/DP"\n'
            'AUTOCREATED\nBEGIN\nEND\n'
        )
        code, result = self.compare(cfg=cfg)
        self.assertEqual((code, result['status'], result['cfg_fileversion']), (2, 'PARTIAL_MATCH', '3.2'))
        row, = result['hardware']['cfg_declarations']
        self.assertEqual((row['rack'], row['slot'], row['subslot'], row['catalog_version']),
                         (0, 2, 1, 'V2.0'))

    def test_rack_and_slot_match_only_through_corroborated_station_links(self):
        cfg = CFG + (
            'RACK 0, "rack-order-number", "Rack"\nBEGIN\nEND\n'
            'RACK 0, SLOT 3, "module-order-number", "CPU"\nBEGIN\nEND\n'
            'RACK 0, SLOT 4, "other-order-number", "Unlinked"\nBEGIN\nEND\n'
        )
        station = {**STATION, 'type': 10, 'id': 1}
        rack = {'kind': 'HARDWARE_OBJECT', 'type': 11, 'id': 2, 'unit_type': 10, 'unit_id': 1,
                'substation': 0, 'module_slot': 0, 'submodule_slot': 0, 'name': 'Rack'}
        cpu = {'kind': 'HARDWARE_OBJECT', 'type': 12, 'id': 3, 'unit_type': 11, 'unit_id': 2,
               'substation': 0, 'module_slot': 3, 'submodule_slot': 0, 'name': 'CPU'}
        unlinked = {**cpu, 'id': 4, 'module_slot': 4, 'name': 'Unlinked'}
        relations = [
            {'relation_id': code, 'source': source, 'target': target, 'resolution': 'EXACT'}
            for code, source, target in (
                (1315818, [10, 1], [11, 2]), (1315819, [11, 2], [10, 1]),
                (1315826, [11, 2], [12, 3]), (1315827, [12, 3], [11, 2]),
                (1315826, [11, 2], [12, 4]),
            )
        ]
        code, result = self.compare(cfg=cfg, objects=[station, rack, cpu, unlinked], relations=relations)
        self.assertEqual((code, result['status']), (2, 'PARTIAL_MATCH'))
        evidence = result['hardware']['comparisons']
        self.assertEqual([(row['position_status'], row['name_status']) for row in evidence],
                         [('MATCH', 'MATCH'), ('MATCH', 'MATCH'), ('UNAVAILABLE', 'UNAVAILABLE')])
        self.assertEqual([row['catalog_identifier_status'] for row in evidence], ['UNAVAILABLE'] * 3)

    def test_duplicate_station_name_is_ambiguous(self):
        code, result = self.compare(objects=[STATION, STATION])
        self.assertEqual((code, result['status']), (2, 'INCONCLUSIVE'))
        self.assertEqual(result['station']['name_status'], 'AMBIGUOUS')

    def test_missing_station_with_table_read_error_is_unavailable(self):
        code, result = self.compare(objects=[], errors=[{'source': 'hOmSave7/s7hstatx/HOBJECT1.DBF'}])
        self.assertEqual((code, result['status']), (2, 'INCONCLUSIVE'))
        self.assertEqual(result['station']['name_status'], 'UNAVAILABLE')

    def test_truncated_declaration_block_is_an_input_error(self):
        code, result = self.compare(cfg=CFG.rsplit('END', 1)[0])
        self.assertEqual((code, result['status']), (2, 'INPUT_ERROR'))


    def test_subnet_name_does_not_imply_network_id_match(self):
        cfg = CFG.rsplit('END', 1)[0] + 'NET_ID "002200000001"\nEND\n'
        kwargs = {'netpro_subnets': [{'type': 'INDUSTRIAL_ETHERNET', 'name': 'Ethernet(1)'}]}
        code, result = self.compare(cfg=cfg, netpro_network_id_references=[
            {'network_id': '002200000002', 'value_offset': 20},
            {'network_id': '002200000001', 'value_offset': 30},
        ], **kwargs)
        self.assertEqual((code, result['status']), (2, 'PARTIAL_MATCH'))
        subnet, = result['subnets']['matches']
        self.assertTrue(subnet['found_in_project'])
        self.assertEqual(subnet['native_reference_offsets'], [30])
