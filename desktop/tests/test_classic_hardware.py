import hashlib
import struct
import tempfile
import unittest
from pathlib import Path

from coordinator.classic_hardware import OBJECT_FIELDS, RELATION_FIELDS, export_classic_hardware


def dbf(path, columns, records):
    width = 32
    data = bytearray(32)
    data[0] = 3
    struct.pack_into('<IHH', data, 4, len(records), 33 + len(columns) * 32, 1 + width * len(columns))
    for column in columns:
        field = bytearray(32)
        field[:len(column)] = column.encode()
        field[11] = ord('C')
        field[16] = width
        data.extend(field)
    data.append(13)
    for flag, values in records:
        data.extend(flag.encode())
        for value in values:
            data.extend(str(value).encode().ljust(width))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


class ClassicHardwareTests(unittest.TestCase):
    def test_relation_endpoints_include_only_referenced_rows_from_other_domains(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            descriptor = root / 'project' / 'test.s7p'
            hw = descriptor.parent / 'hOmSave7'
            dbf(hw / 's7hstatx/HOBJECT1.DBF', OBJECT_FIELDS,
                [(' ', (1, 1314969, 0, 0, 'Station', '', 0, 0, 0))])
            dbf(hw / 's7hstatx/HRELATI1.DBF', RELATION_FIELDS, [
                (' ', (9, 43, 1, 7, 42, 0, 0)),
                (' ', (9, 43, 2, 1, 1314969, 0, 0)),
                (' ', (9, 43, 3, 8, 42, 0, 0)),
            ])
            related = hw / 'u7tdevcx/HOBJECT1.DBF'
            dbf(related, OBJECT_FIELDS, [
                (' ', (7, 42, 0, 0, 'Related', '', 0, 0, 0)),
                (' ', (8, 77, 0, 0, 'Same ID only', '', 0, 0, 0)),
                ('*', (8, 42, 0, 0, 'Deleted', '', 0, 0, 0)),
            ])
            dbf(hw / 'p7vrimdx/HOBJECT1.DBF', OBJECT_FIELDS, [
                (' ', (1, 1314969, 0, 0, 'Duplicate station key', '', 0, 0, 0)),
                (' ', (9, 43, 0, 0, 'Other endpoint', '', 0, 0, 0)),
            ])
            dbf(hw / 'p7vrimdx/HRELATI1.DBF', RELATION_FIELDS,
                [(' ', (9, 43, 4, 8, 77, 0, 0))])
            dbf(hw / 'p7vrimdx/nested/HOBJECT1.DBF', OBJECT_FIELDS,
                [(' ', (8, 42, 0, 0, 'Nested', '', 0, 0, 0))])
            descriptor.touch()

            report = export_classic_hardware(descriptor, root / 'export')

            self.assertEqual(
                [(r['resolution'], r['source_domains'], r['target_domains']) for r in report['relations']],
                [('EXACT', ['p7vrimdx'], ['u7tdevcx']),
                 ('AMBIGUOUS', ['p7vrimdx'], ['s7hstatx', 'p7vrimdx']),
                 ('UNRESOLVED', ['p7vrimdx'], [])],
            )
            self.assertEqual(
                {(row['name'], row['kind']) for row in report['objects']},
                {('Station', 'STATION'), ('Related', 'RELATED_PROJECT_OBJECT'),
                 ('Other endpoint', 'RELATED_PROJECT_OBJECT'),
                 ('Duplicate station key', 'RELATED_PROJECT_OBJECT')},
            )
            table = next(row for row in report['tables'] if row['source'] == 'hOmSave7/u7tdevcx/HOBJECT1.DBF')
            self.assertEqual(table['sha256'], hashlib.sha256(related.read_bytes()).hexdigest())
            self.assertEqual((table['active_rows'], table['exported_rows']), (2, 1))

    def test_station_and_network_relation_keep_exact_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            descriptor = root / 'project' / 'test.s7p'
            hw = descriptor.parent / 'hOmSave7'
            columns = ('ID','OBJTYP','UNITID','UNITTYP','NAME','CEXTTYPE','SUBSTATN','MODULN','SUBMODN')
            dbf(hw/'s7hstatx/HOBJECT1.DBF', columns, [(' ',(1,1314969,0,0,'Station','',0,0,0))])
            dbf(hw/'s7hssiox/HOBJECT1.DBF', columns, [(' ',(2,1316787,0,0,'PN system','',0,0,0)),
                                                      ('*',(3,1316787,0,0,'Deleted','',0,0,0))])
            dbf(hw/'s7hssiox/HRELATI1.DBF', ('SOBJID','SOBJTYP','RELID','TOBJID','TOBJTYP','TUNITID','TUNITTYP'),
                [(' ',(2,1316787,1,1,1314969,0,0)), (' ',(2,1316787,2,7,1314969,0,0))])
            descriptor.touch()
            net = descriptor.parent/'S7Netze/S7NONFGX.tab'
            net.parent.mkdir()
            net.write_bytes(b'native network')
            report = export_classic_hardware(descriptor, root/'export')
            self.assertEqual(len(report['objects']), 2)
            self.assertEqual(report['objects'][1]['kind'], 'STATION')
            self.assertEqual(report['relations'][0]['resolution'], 'EXACT')
            self.assertEqual(report['relations'][1]['resolution'], 'UNRESOLVED')
            self.assertFalse(report['complete'])


            native, = report['native_files']
            self.assertEqual((root/'export'/native['output']).read_bytes(), b'native network')
            with self.assertRaisesRegex(ValueError, 'CLASSIC_HARDWARE_OUTPUT_OVERLAPS_SOURCE'):
                export_classic_hardware(descriptor, descriptor.parent/'out')

    def test_station_tree_requires_both_relation_directions_and_matching_parent(self):
        from coordinator.classic_hardware import station_hardware

        def row(obj_type, obj_id, unit_type, unit_id, kind='HARDWARE_OBJECT'):
            return dict(type=obj_type, id=obj_id, unit_type=unit_type, unit_id=unit_id, kind=kind)

        def relation(relation_id, source, target):
            return dict(relation_id=relation_id, source=source, target=target, resolution='EXACT')

        station = row(1314969, 1, 0, 0, 'STATION')
        rack = row(1314866, 2, 1314969, 1)
        module = row(1314874, 3, 1314866, 2)
        missing_inverse = row(1315180, 4, 1314866, 2)
        edges = [
            relation(1315818, (1314969, 1), (1314866, 2)),
            relation(1315819, (1314866, 2), (1314969, 1)),
            relation(1315826, (1314866, 2), (1314874, 3)),
            relation(1315827, (1314874, 3), (1314866, 2)),
            relation(1315826, (1314866, 2), (1315180, 4)),
        ]
        self.assertEqual(station_hardware([station, rack, module, missing_inverse], edges),
                         [{'station': station, 'racks': [{'rack': rack, 'modules': [module]}]}])

    def test_netpro_subnet_requires_serialized_type_and_name_fields(self):
        from coordinator.classic_hardware import netpro_subnets

        flags = bytes.fromhex('01000100010000000000')
        zero = bytes(7)
        name_field = bytes.fromhex('0110000001100000') + b'\x07ObjName' + flags
        type_field = bytes.fromhex('0210000002100000') + b'\x0eObjectTypeName' + flags
        type_values = b'\x03MPI\x07NewType\x07NewType'
        subnet = b'\x08MPI-Net1\x08MPI-Net1\x06MPI(1)'
        unrelated = b'\x03MPI\x08MPI-Net1\x08MPI-Net1'
        header = b'\x00' * 20 + b'SubnetV0'
        for record in (type_values + zero + name_field + subnet + zero,
                       name_field + subnet + zero + type_field + type_values + zero):
            rows = netpro_subnets(header + unrelated + record)
            self.assertEqual([(row['type'], row['name']) for row in rows], [('MPI', 'MPI-Net1')])
        self.assertEqual(netpro_subnets(header + unrelated), [])
        self.assertEqual(netpro_subnets(header + type_values + zero + name_field + subnet[:-4]), [])

    def test_netpro_connections_preserve_distinct_storage_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'project' / 'test.s7p'
            fields = ('ID', 'TYPE', 'LFDNR', 'SDBNR', 'LOCALID', 'LINKID')
            for location in ('CO_1', 'CO_2'):
                dbf(source.parent / 'CONN' / location / 'HOMOVERB.DBF', fields,
                    [(' ', (1, 1332225, 16, 701, 1, 512)), ('*', (2, 1332225, 17, 702, 1, 512))])
            source.touch()
            result = export_classic_hardware(source, root / 'output')
            self.assertEqual(len(result['netpro_connections']), 2)
            self.assertEqual({row['source'] for row in result['netpro_connections']},
                             {'CONN/CO_1/HOMOVERB.DBF', 'CONN/CO_2/HOMOVERB.DBF'})
            self.assertEqual({(row['sdb_number'], row['connection_number'], row['local_id'])
                              for row in result['netpro_connections']}, {(701, 16, 1)})

    def test_catalog_order_numbers_require_unique_exact_type_entry(self):
        from coordinator.classic_hardware import catalog_order_numbers

        catalog = (
            b'[1315180]\r\nKatEntryName = 6ES7 414-1XG01-0AB0\r\n'
            b'[1314874]\r\nKatEntryName=PS 407 10A\r\n'
            b'[42]\r\nKatEntryName=6ES7 416-1XJ01-0AB0\r\n'
            b'[42]\r\nKatEntryName=6ES7 414-1XG01-0AB0\r\n'
        )
        self.assertEqual(catalog_order_numbers(catalog), {1315180: '6ES7 414-1XG01-0AB0'})

    def test_project_article_is_read_only_from_unique_typed_module_attribute(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            descriptor = root / 'project' / 'test.s7p'
            hw = descriptor.parent / 'hOmSave7' / 's7hk40ax'
            dbf(hw / 'HOBJECT1.DBF', OBJECT_FIELDS,
                [(' ', (1, 1314874, 0, 0, 'Power', '', 0, 1, 0))])
            dbf(hw / 'HATTRIB1.DBF', ('IDA', 'ATTRIID', 'ATTFORMAT', 'STRINGVAL'), [
                (' ', (1, 4098, 3, '_S7H_6ES7_407_0KA00_0AA0_CT')),
                (' ', (1, 4102, 3, '_S7H_6ES7_416_1XJ01_0AB0_CT')),
                ('*', (1, 4098, 3, '_S7H_6ES7_416_1XJ01_0AB0_CT')),
            ])
            descriptor.touch()
            report = export_classic_hardware(descriptor, root / 'output')
            module, = report['objects']
            self.assertEqual(module['catalog_order_number'], '6ES7 407-0KA00-0AA0')
            self.assertEqual(module['catalog_order_number_source']['attribute_id'], 4098)

    def test_netpro_network_id_requires_tagged_native_field(self):
        from coordinator.classic_hardware import netpro_network_ids

        value = b'002200000001'
        field = bytes.fromhex('0bb000000bb00000') + b'\x0dLOC_SUBNET_NB'
        field += bytes.fromhex('01000100010000000000') + b'\x0c' + value + bytes(9)
        header = b'\0' * 20 + b'SubnetV0'
        rows = netpro_network_ids(header + value + field + field)
        self.assertEqual([r['network_id'] for r in rows], [value.decode()] * 2)
        self.assertNotEqual(rows[0]['value_offset'], rows[1]['value_offset'])
        self.assertEqual(netpro_network_ids(header + value + field[:-1]), [])
        repeated = field[:-9] + b'\x0c' + value + bytes(9)
        conflicting = field[:-9] + b'\x0c002200000002' + bytes(9)
        self.assertEqual([r['network_id'] for r in netpro_network_ids(header + repeated)], [value.decode()])
        self.assertEqual(netpro_network_ids(header + conflicting), [])

