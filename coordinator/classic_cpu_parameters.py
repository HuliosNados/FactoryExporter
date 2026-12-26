"""Read corroborated MPI dataset fields from saved Classic CPU records."""
import hashlib
import struct
from collections import defaultdict

from .classic_stored_sources import _active_rows, _read_file
from .files import shared_read, within


# Each saved dataset begins with two bytes: total length and dataset number.
# CFG exports for ZEN01_10, KM2 and KM5 corroborate the DS3 fields.
# The alternate 2364827 envelope preserves DS3 and uses DS2 in place of DS7.
_ZEN_LAYOUT = ((1, 10), (3, 28))
_CPU_LAYOUTS = {
    ('s7hk41ax', 1315180): (_ZEN_LAYOUT,),
    ('s7hk41ax', 1315500): (_ZEN_LAYOUT,),
    ('s7hkcomx', 2364784): (((3, 28), (7, 8), (13, 56), (21, 116)),),
    ('s7hk31ax', 2364827): (
        ((1, 10), (3, 28), (7, 8), (13, 56), (21, 116)),
        ((1, 10), (2, 10), (3, 28), (13, 56), (21, 116)),
    ),
    ('s7hk31ax', 2364798): (((3, 28), (7, 8), (13, 56), (15, 12), (21, 116)),),
}
_MEMO_ATTRIBUTE = 110717
_MEMO_ATTRIBUTE_BYTES = b'110717'
_MEMO_COLUMNS = ('IDM', 'ATTRIIDM', 'ATTFORMATM', 'MEMOARRAYM')
_DBT_BLOCK_SIZE = 512
_MEMO_HEADER = b'\xff\xff\x08\x00'
# CPU_classdef.xml defines DS3 MPI_Communication as a 26-byte dataset.
_MPI_FIELDS = {
    'MEDIUM_REDUNDANCY': 5, 'HIGHEST_MPI_ADDRESS': 6, 'MPI_ADDRESS': 7,
    'RETRY_COUNTER': 8, 'PHYSICAL_LAYER': 10, 'GAP_UPDATE_FACTOR': 13,
}


def _cpu_memo_rows(data, target_ids):
    if data[:1] != b'\x8b':
        raise ValueError('CLASSIC_CPU_PARAMETER_DBF_VERSION')
    rows = {object_id: [] for object_id in target_ids}
    for object_id, attribute, memo_format, block in _active_rows(data, _MEMO_COLUMNS):
        if attribute == _MEMO_ATTRIBUTE_BYTES and object_id.isdigit():
            target = int(object_id)
            if target in rows:
                rows[target].append((memo_format, block))
    return rows


def _dbt_size(stream, domain):
    header = stream.read(24)
    size = stream.seek(0, 2)
    # The KM5 S7HKCOMX DBT omits its embedded table name. Its reserved
    # bytes and block count distinguish it from an incomplete header.
    blank_name = (domain == 's7hkcomx'
                  and header[4:24] == bytes(14) + b'\x02\x01\x00\x02\x00\x00'
                  and int.from_bytes(header[:4], 'little') * _DBT_BLOCK_SIZE == size)
    if (len(header) != 24 or (header[8:16].upper() != b'HATTRME1' and not blank_name)
            or int.from_bytes(header[20:22], 'little') != _DBT_BLOCK_SIZE
            or size < _DBT_BLOCK_SIZE):
        raise ValueError('CLASSIC_CPU_PARAMETER_DBT_HEADER')
    return size


def _mpi_memo(stream, size, block, layouts):
    offset = block * _DBT_BLOCK_SIZE
    if not block or offset + 8 > size:
        raise ValueError('CLASSIC_CPU_PARAMETER_DBT_BLOCK')
    stream.seek(offset)
    header = stream.read(8)
    if len(header) != 8 or header[:4] != _MEMO_HEADER:
        raise ValueError('CLASSIC_CPU_PARAMETER_MEMO_HEADER')
    length, = struct.unpack_from('<I', header, 4)
    matching_layouts = [layout for layout in layouts
                        if 9 + sum(dataset_length for _, dataset_length in layout) == length]
    if len(matching_layouts) != 1:
        raise ValueError('CLASSIC_CPU_PARAMETER_MEMO_HEADER')
    if offset + length > size:
        raise ValueError('CLASSIC_CPU_PARAMETER_DBT_BLOCK')
    layout, = matching_layouts

    # Preserve the existing memo digest for the older two-dataset layout.
    # For the newer layouts, skip bodies of datasets other than MPI_Communication.
    legacy_record = bytearray(header) if layout == _ZEN_LAYOUT else None
    next_offset = offset + len(header)
    for number, dataset_length in layout:
        stream.seek(next_offset)
        prefix = stream.read(2)
        if prefix != bytes((dataset_length, number)):
            raise ValueError('CLASSIC_CPU_PARAMETER_DATASET_LAYOUT')
        if number == 3 or legacy_record is not None:
            body = stream.read(dataset_length - len(prefix))
            if len(body) != dataset_length - len(prefix):
                raise ValueError('CLASSIC_CPU_PARAMETER_DATASET_LAYOUT')
            if legacy_record is not None:
                legacy_record.extend(prefix + body)
            if number == 3:
                mpi = body
                dataset_offset = next_offset + len(prefix)
        next_offset += dataset_length
    stream.seek(next_offset)
    terminator = stream.read(1)
    if terminator != b'\0':
        raise ValueError('CLASSIC_CPU_PARAMETER_DATASET_LAYOUT')

    if mpi[_MPI_FIELDS['MPI_ADDRESS']] > 126:
        raise ValueError('CLASSIC_CPU_PARAMETER_MPI_ADDRESS_RANGE')
    values = {name: (mpi[byte], byte) for name, byte in _MPI_FIELDS.items()}
    if mpi[9] == 4:
        values['TRANSMISSION_RATE'] = ('187.5_KBPS', 9)

    evidence = {
        'memo_offset': offset,
        'memo_length': length,
        'dataset_offset': dataset_offset,
        'dataset_length': len(mpi),
        'dataset_number': 3,
        'dataset_sha256': hashlib.sha256(mpi).hexdigest(),
    }
    if legacy_record is not None:
        evidence['memo_record_sha256'] = hashlib.sha256(legacy_record + terminator).hexdigest()
    return values, evidence


def _read_domain_parameters(project_root, domain, targets, errors):
    dbf_path = f'hOmSave7/{domain}/HATTRME1.DBF'
    dbt_path = f'hOmSave7/{domain}/HATTRME1.DBT'

    def report(source, reason, object_ids):
        if errors is not None:
            errors.extend({'source': source, 'reason': str(reason), 'object_id': object_id}
                          for object_id in object_ids)

    try:
        data = _read_file(within(project_root, dbf_path))
        rows = _cpu_memo_rows(data, targets)
    except (OSError, ValueError) as error:
        report(dbf_path, error, targets)
        return {}

    blocks = {}
    for object_id, matches in rows.items():
        if len(matches) != 1:
            report(dbf_path, 'CLASSIC_CPU_PARAMETER_ATTRIBUTE_MISSING_OR_AMBIGUOUS', (object_id,))
            continue
        memo_format, raw_block = matches[0]
        if memo_format != b'4' or not raw_block.isdigit():
            report(dbf_path, 'CLASSIC_CPU_PARAMETER_MEMO_POINTER', (object_id,))
            continue
        blocks[object_id] = int(raw_block)
    if not blocks:
        return {}

    result = {}
    dbf_sha256 = hashlib.sha256(data).hexdigest()
    try:
        with shared_read(within(project_root, dbt_path)) as file:
            # Use the unbuffered file to prevent read-ahead into skipped datasets.
            stream = getattr(file, 'raw', file)
            size = _dbt_size(stream, domain)
            for object_id, block in blocks.items():
                try:
                    layouts = _CPU_LAYOUTS[domain, targets[object_id]]
                    values, evidence = _mpi_memo(stream, size, block, layouts)
                except (OSError, ValueError) as error:
                    report(dbt_path, error, (object_id,))
                    continue
                result[domain, object_id] = {name: {
                    'value': value,
                    'provenance': {
                        **evidence,
                        'dbf_path': dbf_path,
                        'dbf_sha256': dbf_sha256,
                        'dbt_path': dbt_path,
                        'value_offset': evidence['dataset_offset'] + dataset_byte,
                        'attribute_id': _MEMO_ATTRIBUTE,
                        'object_id': object_id,
                        'object_type': targets[object_id],
                        'dataset_byte_offset': dataset_byte,
                    },
                } for name, (value, dataset_byte) in values.items()}
    except (OSError, ValueError) as error:
        report(dbt_path, error, blocks.keys() - {object_id for _, object_id in result})
    return result


def read_classic_cpu_parameters(project_root, cpu_objects, *, errors=None):
    """Return verified parameters keyed by (domain, object ID)."""
    targets_by_domain = defaultdict(dict)
    for (domain, object_id), object_type in sorted(cpu_objects.items()):
        if (domain, object_type) in _CPU_LAYOUTS:
            targets_by_domain[domain][object_id] = object_type
    result = {}
    for domain, targets in targets_by_domain.items():
        result.update(_read_domain_parameters(project_root, domain, targets, errors))
    return result

