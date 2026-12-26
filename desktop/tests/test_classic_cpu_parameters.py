import hashlib
import struct
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from coordinator.classic_cpu_parameters import read_classic_cpu_parameters


DOMAIN = 's7hk41ax'
KM2_DOMAIN = 's7hkcomx'
FIELDS = ('IDM', 'ATTRIIDM', 'ATTFORMATM', 'MEMOARRAYM')


def memo_record(address):
    startup = bytes.fromhex('0a 01 00 16 00 64 fd e8 00 00')
    mpi = bytearray.fromhex(
        '1c 03 00 00 01 01 00 00 1f 00 02 04 00 01 21 05 00 14 00 00 01 9f 00 3c 01 90 00 27'
    )
    mpi[9] = address
    return bytes.fromhex('ff ff 08 00 2f 00 00 00') + startup + mpi + b'\0'


def km2_memo_record(address):
    mpi = memo_record(address)[18:46]
    extras = b'\x08\x07' + b'Q' * 6 + b'\x38\x0d' + b'R' * 54 + b'\x74\x15' + b'S' * 114
    return bytes.fromhex('ff ff 08 00 d9 00 00 00') + mpi + extras + b'\0'


def cpu_tables(root, rows, memos, *, domain=DOMAIN):
    folder = root / 'hOmSave7' / domain
    folder.mkdir(parents=True)
    dbf = bytearray(32)
    dbf[0] = 0x8B
    struct.pack_into('<IHH', dbf, 4, len(rows), 33 + len(FIELDS) * 32, 44)
    for name, kind, width in zip(FIELDS, 'NNNM', (11, 11, 11, 10)):
        field = bytearray(32)
        field[:len(name)] = name.encode('ascii')
        field[11] = ord(kind)
        field[16] = width
        dbf.extend(field)
    dbf.append(13)
    for flag, values in rows:
        dbf.extend(flag)
        for value, width in zip(values, (11, 11, 11, 10)):
            dbf.extend(str(value).encode('ascii').rjust(width))
    dbf.append(26)
    dbt = bytearray(512 * (1 + max(memos, default=0)))
    dbt[8:16] = b'HATTRME1'
    struct.pack_into('<H', dbt, 20, 512)
    for block, record in memos.items():
        start = block * 512
        dbt[start:start + len(record)] = record
    (folder / 'HATTRME1.DBF').write_bytes(dbf)
    (folder / 'HATTRME1.DBT').write_bytes(dbt)
    return folder


class ClassicCpuParametersTests(unittest.TestCase):
    def test_only_supported_cpu_memo_rows_are_read_and_hashed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = cpu_tables(root, [
                (b' ', (2, 110717, 4, 1)),
                (b' ', (1, 110717, 4, 6)),
                (b' ', (2, 110983, 4, 2)),
                (b' ', (3, 110717, 4, 3)),
                (b'*', (2, 110717, 4, 4)),
            ], {1: memo_record(11), 6: memo_record(15)})
            errors = []
            reads = []

            def track_read(stream, size):
                reads.append((stream.tell(), size))
                return stream.read(size)

            class TrackedStream:
                def __init__(self, stream):
                    self.stream = stream

                def read(self, size=-1):
                    return track_read(self.stream, size)

                def seek(self, *args):
                    return self.stream.seek(*args)

            @contextmanager
            def monitored_open(path):
                with path.open('rb') as stream:
                    yield TrackedStream(stream)

            with patch('coordinator.classic_cpu_parameters.shared_read', monitored_open):
                result = read_classic_cpu_parameters(
                    root, {(DOMAIN, 1): 1315500, (DOMAIN, 2): 1315180,
                           (DOMAIN, 3): 1314874, ('s7hk40ax', 2): 1315180},
                    errors=errors,
                )

            self.assertEqual(errors, [])
            self.assertEqual(set(result), {(DOMAIN, 1), (DOMAIN, 2)})
            self.assertTrue(all((offset == 0 and 0 < size <= 512) or
                                (512 <= offset and offset + size <= 559) or
                                (3072 <= offset and offset + size <= 3119)
                                for offset, size in reads))
            for object_id, address, block in ((1, 15, 6), (2, 11, 1)):
                parameter = result[DOMAIN, object_id]['MPI_ADDRESS']
                self.assertEqual(parameter['value'], address)
                fields = result[DOMAIN, object_id]
                self.assertEqual(fields['HIGHEST_MPI_ADDRESS']['value'], 31)
                self.assertEqual(fields['RETRY_COUNTER']['value'], 2)
                self.assertEqual(fields['TRANSMISSION_RATE']['value'], '187.5_KBPS')
                source = parameter['provenance']
                self.assertEqual(source['attribute_id'], 110717)
                self.assertEqual(source['object_id'], object_id)
                self.assertEqual(source['dbf_sha256'],
                                 hashlib.sha256((folder / 'HATTRME1.DBF').read_bytes()).hexdigest())
                self.assertEqual(source['memo_record_sha256'],
                                 hashlib.sha256(memo_record(address)).hexdigest())
                self.assertEqual(source['value_offset'], block * 512 + 27)

    def test_refuses_ambiguous_rows_and_unproven_record_shapes(self):
        valid = memo_record(9)
        variants = {
            'wrong dataset length': ([(b' ', (1, 110717, 4, 1))],
                                     {1: valid[:18] + b'\x1b' + valid[19:]}),
            'wrong dataset identity': ([(b' ', (1, 110717, 4, 1))],
                                       {1: valid[:19] + b'\x04' + valid[20:]}),
            'wrong memo size': ([(b' ', (1, 110717, 4, 1))],
                                {1: valid[:4] + struct.pack('<I', 511) + valid[8:]}),
            'wrong memo format': ([(b' ', (1, 110717, 3, 1))], {1: valid}),
            'out-of-range memo block': ([(b' ', (1, 110717, 4, 8))], {1: valid}),
            'duplicate attribute': ([(b' ', (1, 110717, 4, 1)),
                                     (b' ', (1, 110717, 4, 2))], {1: valid, 2: valid}),
            'missing attribute': ([(b' ', (1, 110983, 4, 1))], {1: valid}),
        }
        for name, (rows, memos) in variants.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                cpu_tables(root, rows, memos)
                errors = []
                self.assertEqual(
                    read_classic_cpu_parameters(root, {(DOMAIN, 1): 1315500}, errors=errors), {}
                )
                error, = errors
                self.assertEqual(error['object_id'], 1)
                self.assertTrue(error['reason'])

    def test_km2_reads_only_mpi_dataset_and_structure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            legacy_record = memo_record(9)
            cpu_tables(root, [(b' ', (1, 110717, 4, 1))], {1: legacy_record})
            record = km2_memo_record(2)
            cpu_tables(root, [(b' ', (1, 110717, 4, 1))], {1: record}, domain=KM2_DOMAIN)
            reads = []

            class TrackedStream:
                def __init__(self, stream):
                    self.stream = stream

                def read(self, size):
                    reads.append((self.stream.tell(), size))
                    return self.stream.read(size)

                def seek(self, *args):
                    return self.stream.seek(*args)

            @contextmanager
            def monitored_open(path):
                with path.open('rb', buffering=0) as stream:
                    yield TrackedStream(stream) if path.parent.name == KM2_DOMAIN else stream

            errors = []
            with patch('coordinator.classic_cpu_parameters.shared_read', monitored_open):
                result = read_classic_cpu_parameters(
                    root, {(DOMAIN, 1): 1315500, (KM2_DOMAIN, 1): 2364784,
                           (KM2_DOMAIN, 2): 1315500, (DOMAIN, 3): 2364784},
                    errors=errors,
                )

            self.assertEqual(errors, [])
            self.assertEqual(set(result), {(DOMAIN, 1), (KM2_DOMAIN, 1)})
            self.assertEqual(result[DOMAIN, 1]['MPI_ADDRESS']['value'], 9)
            self.assertEqual(reads, [(0, 24), (512, 8), (520, 2), (522, 26),
                                     (548, 2), (556, 2), (612, 2), (728, 1)])
            parameters = result[KM2_DOMAIN, 1]
            self.assertEqual({key: field['value'] for key, field in parameters.items()}, {
                'MEDIUM_REDUNDANCY': 0, 'HIGHEST_MPI_ADDRESS': 31, 'MPI_ADDRESS': 2,
                'RETRY_COUNTER': 2, 'PHYSICAL_LAYER': 0, 'GAP_UPDATE_FACTOR': 5,
                'TRANSMISSION_RATE': '187.5_KBPS',
            })
            source = parameters['MPI_ADDRESS']['provenance']
            self.assertEqual(source['memo_length'], 217)
            self.assertEqual(source['value_offset'], 529)
            self.assertEqual(source['dataset_offset'], 522)
            self.assertEqual(source['dataset_length'], 26)
            self.assertEqual(source['dataset_sha256'], hashlib.sha256(record[10:36]).hexdigest())
            self.assertNotIn('memo_record_sha256', source)

    def test_km2_rejects_unverified_dataset_sequence(self):
        valid = km2_memo_record(2)
        for offset in (36, 45, 101, 216):
            with self.subTest(offset=offset), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                malformed = valid[:offset] + b'\xff' + valid[offset + 1:]
                cpu_tables(root, [(b' ', (1, 110717, 4, 1))], {1: malformed}, domain=KM2_DOMAIN)
                errors = []
                result = read_classic_cpu_parameters(root, {(KM2_DOMAIN, 1): 2364784}, errors=errors)
                self.assertEqual(result, {})
                error, = errors
                self.assertEqual(error['object_id'], 1)
                self.assertEqual(error['reason'], 'CLASSIC_CPU_PARAMETER_DATASET_LAYOUT')

    def test_km5_layouts_are_tied_to_exact_cpu_types(self):
        km2 = km2_memo_record(4)
        startup = memo_record(4)[8:18]
        im154_payload = startup + km2[8:]
        im154 = km2[:4] + struct.pack('<I', len(im154_payload) + 8) + im154_payload
        ds15 = bytes((12, 15)) + b'T' * 10
        cpu317_payload = km2[8:100] + ds15 + km2[100:]
        cpu317 = km2[:4] + struct.pack('<I', len(cpu317_payload) + 8) + cpu317_payload
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            domain = 's7hk31ax'
            cpu_tables(root, [(b' ', (1, 110717, 4, 1)), (b' ', (2, 110717, 4, 2))],
                       {1: cpu317, 2: im154}, domain=domain)
            errors = []
            result = read_classic_cpu_parameters(
                root, {(domain, 1): 2364798, (domain, 2): 2364827}, errors=errors
            )
            self.assertEqual(errors, [])
            for object_id, length, dataset_offset in ((1, 229, 522), (2, 227, 1044)):
                field = result[domain, object_id]['MPI_ADDRESS']
                self.assertEqual(field['value'], 4)
                self.assertEqual(field['provenance']['memo_length'], length)
                self.assertEqual(field['provenance']['dataset_offset'], dataset_offset)
                self.assertNotIn('memo_record_sha256', field['provenance'])

            result = read_classic_cpu_parameters(
                root, {(domain, 1): 2364827, (domain, 2): 2364798}, errors=errors
            )
            self.assertEqual(result, {})
            self.assertEqual([error['object_id'] for error in errors], [1, 2])

    def test_type_2364827_reads_alternate_startup_record(self):
        existing = km2_memo_record(2)
        startup = memo_record(2)[8:18]
        ds2 = b'\x0a\x02' + b'V' * 8
        payload = startup + ds2 + existing[8:36] + existing[44:]
        alternate = existing[:4] + struct.pack('<I', len(payload) + 8) + payload
        malformed = alternate[:19] + b'\x04' + alternate[20:]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            domain = 's7hk31ax'
            cpu_tables(root, [(b' ', (1, 110717, 4, 1)), (b' ', (2, 110717, 4, 2))],
                       {1: alternate, 2: malformed}, domain=domain)
            errors = []
            result = read_classic_cpu_parameters(
                root, {(domain, 1): 2364827, (domain, 2): 2364827}, errors=errors
            )

            self.assertEqual(set(result), {(domain, 1)})
            address = result[domain, 1]['MPI_ADDRESS']
            self.assertEqual(address['value'], 2)
            self.assertEqual(address['provenance']['dataset_offset'], 542)
            self.assertEqual(address['provenance']['memo_length'], 229)
            self.assertEqual([error['reason'] for error in errors],
                             ['CLASSIC_CPU_PARAMETER_DATASET_LAYOUT'])

    def test_blank_dbt_name_requires_km2_domain_and_corroborated_header(self):
        variants = (
            (KM2_DOMAIN, 2364784, 2, 1, True),
            (KM2_DOMAIN, 2364784, 3, 1, False),
            (KM2_DOMAIN, 2364784, 2, 0, False),
            ('s7hk31ax', 2364798, 2, 1, False),
        )
        for domain, cpu_type, block_count, version, accepted in variants:
            with self.subTest(domain=domain, block_count=block_count, version=version):
                with tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    folder = cpu_tables(
                        root, [(b' ', (1, 110717, 4, 1))], {1: km2_memo_record(2)}, domain=domain
                    )
                    dbt_path = folder / 'HATTRME1.DBT'
                    dbt = bytearray(dbt_path.read_bytes())
                    dbt[:24] = struct.pack('<I', block_count) + bytes(14) + bytes((2, version, 0, 2, 0, 0))
                    dbt_path.write_bytes(dbt)
                    errors = []
                    result = read_classic_cpu_parameters(root, {(domain, 1): cpu_type}, errors=errors)
                    if accepted:
                        self.assertEqual(errors, [])
                        self.assertEqual(result[domain, 1]['MPI_ADDRESS']['value'], 2)
                    else:
                        self.assertEqual(result, {})
                        error, = errors
                        self.assertEqual(error['reason'], 'CLASSIC_CPU_PARAMETER_DBT_HEADER')

    def test_truncated_tables_fail_with_visible_errors(self):
        for name in ('HATTRME1.DBF', 'HATTRME1.DBT'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                folder = cpu_tables(root, [(b' ', (1, 110717, 4, 1))], {1: memo_record(9)})
                table = folder / name
                data = table.read_bytes()
                table.write_bytes(data[:17] if name.endswith('DBF') else data[:550])
                errors = []
                self.assertEqual(
                    read_classic_cpu_parameters(root, {(DOMAIN, 1): 1315500}, errors=errors), {}
                )
                error, = errors
                self.assertEqual(error['object_id'], 1)
                self.assertTrue(error['source'].endswith(name))


if __name__ == '__main__':
    unittest.main()

