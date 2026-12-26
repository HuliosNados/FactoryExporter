"""Export stored STEP 7 source objects without invoking Siemens."""
import csv
import hashlib
import io
import re
import struct

from .files import atomic_json, no_links, publish_bytes, relative_posix, shared_read, source_path, within

SOURCE_LIMIT = 16 * 1024 * 1024
CONTAINER_NAME = re.compile(r'[0-9a-fA-F]{8}')
SOURCE_NAME = re.compile(r'[0-9a-fA-F]{8}\.(?:SCL|AWL|STL)', re.IGNORECASE)


def _read_file(path):
    with shared_read(no_links(path)) as stream:
        data = stream.read(SOURCE_LIMIT + 1)
    if len(data) > SOURCE_LIMIT:
        raise ValueError('CLASSIC_STORED_SOURCE_SIZE')
    return data


def _active_rows(data, columns=('NAME', 'FILENAME')):
    if len(data) < 33:
        raise ValueError('CLASSIC_STORED_SOURCE_DBF_HEADER')
    count, header, size = struct.unpack_from('<IHH', data, 4)
    if (header < 33 or header > len(data) or (header - 33) % 32
            or data[header - 1] != 13 or size < 1 or header + count * size > len(data)):
        raise ValueError('CLASSIC_STORED_SOURCE_DBF_HEADER')
    fields = {}
    offset = 1
    for start in range(32, header - 1, 32):
        name = data[start:start + 11].split(b'\0', 1)[0].decode('ascii')
        width = data[start + 16]
        fields[name] = slice(offset, offset + width)
        offset += width
    if offset != size or not set(columns) <= fields.keys():
        raise ValueError('CLASSIC_STORED_SOURCE_DBF_FIELDS')
    for start in range(header, header + count * size, size):
        if data[start] == ord('*'):
            continue
        if data[start] != ord(' '):
            raise ValueError('CLASSIC_STORED_SOURCE_DBF_ROW')
        record = data[start:start + size]
        yield tuple(record[fields[name]].strip(b' \0') for name in columns)


def export_stored_sources(descriptor, output):
    project = source_path(no_links(descriptor).parent)
    catalog = within(project, 's7asrcom')
    entries = []
    errors = []
    containers = sorted(p for p in catalog.iterdir() if CONTAINER_NAME.fullmatch(p.name)) if catalog.is_dir() else []
    for container in containers:
        try:
            table = within(project, f's7asrcom/{container.name}/S7CONTAI.DBF')
            table_bytes = _read_file(table)
            rows = list(_active_rows(table_bytes))
        except (OSError, ValueError) as error:
            errors.append({'container': container.name, 'reason': str(error)})
            continue
        for raw_name, raw_filename in rows:
            name = raw_name.decode('cp1252', errors='replace')
            filename = raw_filename.decode('ascii', errors='replace')
            item = {'name': name, 'filename': filename, 'catalog': relative_posix(table, project),
                    'catalog_sha256': hashlib.sha256(table_bytes).hexdigest()}
            entries.append(item)
            if not SOURCE_NAME.fullmatch(filename):
                item['state'] = 'UNSUPPORTED_FILENAME'
                continue
            relative = f's7asrcom/{container.name}/{filename}'
            item['source'] = relative
            try:
                data = _read_file(within(project, relative))
            except FileNotFoundError:
                item['state'] = 'FILE_MISSING'
                continue
            except (OSError, ValueError) as error:
                item.update(state='READ_ERROR', reason=str(error))
                continue
            destination = f'stored_sources/{container.name}/{filename}'
            publish_bytes(within(output, destination), data, immutable=True)
            item.update(state='EXPORTED', output=destination, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    report = {'schema': 'factory-classic-stored-sources-v1', 'scope': 'PROJECT_SOURCE_CONTAINERS',
              'catalog_present': catalog.is_dir(), 'containers': len(containers), 'entries': entries, 'errors': errors}
    atomic_json(within(output, 'STEP7_STORED_SOURCES.json'), report, immutable=True)
    return report


_SYMBOL_COLUMNS = {'symbol': '_SKZ', 'address_iec': '_OPIEC', 'address_local': '_OPHIST',
                   'data_type': '_DATATYP', 'comment': '_COMMENT'}
_DBF_ENCODINGS = {0x01: 'cp437', 0x02: 'cp850', 0x03: 'cp1252', 0x64: 'cp852',
                  0x65: 'cp866', 0xC9: 'cp1251'}


def _write_symbol_table(project, output, table_id, parent_id, raw_path):
    relative = f'YDBs/{raw_path}/SYMLIST.DBF'
    data = _read_file(within(project, relative))
    rows = list(_active_rows(data, ('_PARID', *_SYMBOL_COLUMNS.values())))
    if any(parent != table_id.encode('ascii') for parent, *_ in rows):
        raise ValueError('CLASSIC_SYMBOL_TABLE_PARENT_MISMATCH')
    encoding = _DBF_ENCODINGS.get(data[29], 'ascii' if all(r.isascii() for _, *cols in rows for r in cols) else 'latin-1')
    buffer = io.StringIO(newline='')
    writer = csv.writer(buffer)
    writer.writerow(_SYMBOL_COLUMNS)
    for _, *columns in rows:
        writer.writerow(value.decode(encoding, errors='replace') for value in columns)
    prefix = f'stored_symbols/{table_id}'
    raw = f'{prefix}/SYMLIST.DBF'
    csv_path = f'{prefix}/SYMBOLS.csv'
    csv_bytes = buffer.getvalue().encode('utf-8-sig')
    publish_bytes(within(output, raw), data, immutable=True)
    publish_bytes(within(output, csv_path), csv_bytes, immutable=True)
    return {'state': 'EXPORTED', 'table_id': table_id, 'parent_id': parent_id,
            'source': relative, 'raw': raw, 'csv': csv_path, 'rows': len(rows),
            'dbf_language_driver': data[29], 'csv_decoding': encoding,
            'encoding_declared': data[29] in _DBF_ENCODINGS,
            'raw_sha256': hashlib.sha256(data).hexdigest(), 'csv_sha256': hashlib.sha256(csv_bytes).hexdigest()}


def export_stored_symbols(descriptor, output):
    project = source_path(no_links(descriptor).parent)
    catalog = within(project, 'YDBs/SYMLISTS.DBF')
    entries = []
    report = {'schema': 'factory-classic-stored-symbols-v1', 'scope': 'PROJECT_SYMBOL_TABLES',
              'catalog_present': catalog.is_file(), 'entries': entries}
    if catalog.is_file():
        try:
            catalog_bytes = _read_file(catalog)
            report['catalog_sha256'] = hashlib.sha256(catalog_bytes).hexdigest()
            rows = list(_active_rows(catalog_bytes, ('_ID', '_PARID', '_DBPATH', '_UNAME', '_DELETED')))
        except (OSError, ValueError) as error:
            report['catalog_error'] = str(error)
            rows = []
        for table, parent, path, name, deleted in rows:
            if deleted.upper() in (b'T', b'Y', b'1'):
                continue
            table_id, parent_id, raw_path = (part.decode('ascii', errors='replace') for part in (table, parent, path))
            try:
                if not all(re.fullmatch(r'[0-9]{1,10}', part) for part in (table_id, parent_id, raw_path)):
                    raise ValueError('CLASSIC_SYMBOL_TABLE_ID')
                item = _write_symbol_table(project, output, table_id, parent_id, raw_path)
            except (OSError, ValueError) as error:
                item = {'state': 'READ_ERROR', 'table_id': table_id, 'parent_id': parent_id, 'reason': str(error)}
            item['name'] = name.decode('cp1252', errors='replace')
            entries.append(item)
    atomic_json(within(output, 'STEP7_STORED_SYMBOLS.json'), report, immutable=True)
    return report
