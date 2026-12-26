import struct
import tempfile
import unittest
from pathlib import Path

from coordinator.classic_stored_sources import export_stored_sources


class StoredClassicSourcesTests(unittest.TestCase):
    def test_exports_active_sources_and_records_missing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / 'project'
            container = project / 's7asrcom' / '00000001'
            container.mkdir(parents=True)
            source = project / 'project.s7p'
            source.write_bytes(b'fixture')
            fields = [('NAME', 24), ('FILENAME', 12)]
            header_size = 32 + 32 * len(fields) + 1
            record_size = 1 + sum(width for _, width in fields)
            records = [(' ', 'Live', '00000001.SCL'), ('*', 'Deleted', '00000002.SCL'),
                       (' ', 'Missing', '00000003.SCL')]
            header = bytearray(32)
            header[0] = 3
            struct.pack_into('<IHH', header, 4, len(records), header_size, record_size)
            for name, width in fields:
                field = bytearray(32)
                field[:len(name)] = name.encode('ascii')
                field[11] = ord('C')
                field[16] = width
                header.extend(field)
            header.append(13)
            body = b''.join((flag + name.ljust(24) + filename.ljust(12)).encode('ascii')
                            for flag, name, filename in records)
            (container / 'S7CONTAI.DBF').write_bytes(header + body)
            payload = b'FUNCTION_BLOCK FB80\r\nEND_FUNCTION_BLOCK\r\n'
            (container / '00000001.SCL').write_bytes(payload)
            (container / '00000002.SCL').write_bytes(b'deleted')
            output = root / 'export'
            report = export_stored_sources(source, output)
            self.assertEqual([item['state'] for item in report['entries']], ['EXPORTED', 'FILE_MISSING'])
            self.assertEqual((output / report['entries'][0]['output']).read_bytes(), payload)
            self.assertFalse(list(output.rglob('00000002.SCL')))
            self.assertEqual(report, export_stored_sources(source, output))

    def test_exports_active_symbols_with_native_table_and_parent_ids(self):
        import csv
        from coordinator.classic_stored_sources import export_stored_symbols

        def table(path, fields, records):
            header = bytearray(32)
            header[0] = 3
            struct.pack_into('<IHH', header, 4, len(records), 33 + 32 * len(fields),
                             1 + sum(width for _, width in fields))
            for name, width in fields:
                field = bytearray(32)
                field[:len(name)] = name.encode('ascii')
                field[11] = ord('C')
                field[16] = width
                header.extend(field)
            header.append(13)
            for flag, *values in records:
                header.extend(flag.encode('ascii'))
                for value, (_, width) in zip(values, fields, strict=True):
                    header.extend(value.ljust(width).encode('ascii'))
            path.write_bytes(header)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / 'project' / 'YDBs'
            symbols = db / '11049'
            symbols.mkdir(parents=True)
            descriptor = root / 'project' / 'project.s7p'
            descriptor.touch()
            table(db / 'SYMLISTS.DBF', [('_ID', 10), ('_PARID', 10), ('_DBPATH', 10),
                                       ('_UNAME', 12), ('_DELETED', 1)],
                  [(' ', '11049', '110', '11049', 'Symbols', '')])
            native = symbols / 'SYMLIST.DBF'
            table(native, [('_PARID', 10), ('_SKZ', 24), ('_OPIEC', 12), ('_OPHIST', 12),
                           ('_DATATYP', 10), ('_COMMENT', 40)],
                  [(' ', '11049', 'Start', 'I 0.0', 'E 0.0', 'BOOL', 'Start input'),
                   ('*', '11049', 'Old', 'I 0.1', 'E 0.1', 'BOOL', 'Deleted')])
            out = root / 'out'
            report = export_stored_symbols(descriptor, out)
            item, = report['entries']
            self.assertEqual((item['table_id'], item['parent_id'], item['rows']), ('11049', '110', 1))
            self.assertEqual((out / item['raw']).read_bytes(), native.read_bytes())
            with (out / item['csv']).open(encoding='utf-8-sig', newline='') as stream:
                row, = csv.DictReader(stream)
            self.assertEqual((row['symbol'], row['address_iec'], row['comment']),
                             ('Start', 'I 0.0', 'Start input'))

    def test_original_integrity_accepts_timestamp_only_and_rejects_changed_bytes(self):
        import os
        from coordinator.classic_legacy import require_original_integrity
        from coordinator.native_execution import helpers

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            project = root / 'project'
            job = root / 'job'
            project.mkdir()
            job.mkdir()
            stamp = project / 'sdblast.id'
            stamp.write_bytes(b'unchanged bytes')
            before = helpers()[0].tree_manifest(project, do_hash=True)
            info = stamp.stat()
            os.utime(stamp, ns=(info.st_atime_ns, info.st_mtime_ns + 3_000_000_000))
            require_original_integrity(before, job)
            self.assertTrue((job / 'SOURCE_AFTER.json').is_file())

            changed_job = root / 'changed'
            changed_job.mkdir()
            stamp.write_bytes(b'altered__ bytes')
            os.utime(stamp, ns=(info.st_atime_ns, info.st_mtime_ns))
            with self.assertRaisesRegex(ValueError, 'CLASSIC_ORIGINAL_CHANGED'):
                require_original_integrity(before, changed_job)
            self.assertTrue((changed_job / 'SOURCE_AFTER.json').is_file())
