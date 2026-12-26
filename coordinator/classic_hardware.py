"""Read saved Classic engineering metadata without opening SIMATIC Manager."""
import hashlib
import re
from collections import Counter, defaultdict

from .classic_cpu_parameters import read_classic_cpu_parameters
from .classic_project_kind import (
    STATION_TYPES,
    _inspect_pvr_drives,
    _inspect_u7tdevcx,
    _merge_starter_drives,
)
from .classic_stored_sources import _active_rows, _DBF_ENCODINGS, _read_file
from .files import atomic_json, no_links, publish_bytes, within

OBJECT_FIELDS = ('ID', 'OBJTYP', 'UNITID', 'UNITTYP', 'NAME', 'CEXTTYPE',
                 'SUBSTATN', 'MODULN', 'SUBMODN')
RELATION_FIELDS = ('SOBJID', 'SOBJTYP', 'RELID', 'TOBJID', 'TOBJTYP', 'TUNITID', 'TUNITTYP')
NETWORK_TYPES = {
    ('s7hdpssx', 1314971): 'PROFIBUS_MASTER_SYSTEM',
    ('s7hslntx', 1314988): 'PROFIBUS_DEVICE',
    ('s7hssiox', 1316787): 'PROFINET_IO_SYSTEM',
    ('s7hdevnx', 1316803): 'PROFINET_DEVICE',
}
NETWORK_DOMAINS = {'s7hdpssx', 's7hslntx', 's7hssiox', 's7hdevnx'}


def _objects(data, domain):
    codec = _DBF_ENCODINGS.get(data[29], 'latin-1') if len(data) > 29 else 'latin-1'
    for values in _active_rows(data, OBJECT_FIELDS):
        oid, typ, unit, unit_type, name, ext, rack, slot, subslot = values
        obj_type = int(typ)
        kind = 'HARDWARE_OBJECT'
        if domain == 's7hstatx' and obj_type in STATION_TYPES:
            kind = 'STATION'
        if domain in NETWORK_DOMAINS:
            kind = NETWORK_TYPES.get((domain, obj_type), 'NETWORK_OBJECT')
        yield {'id': int(oid), 'type': obj_type, 'unit_id': int(unit or b'0'),
               'unit_type': int(unit_type or b'0'), 'name': name.decode(codec, errors='replace'),
               'external_type': ext.decode(codec, errors='replace'),
               'substation': int(rack) if rack else None, 'module_slot': int(slot) if slot else None,
               'submodule_slot': int(subslot) if subslot else None,
               'kind': kind, 'station_family': STATION_TYPES.get(obj_type) if kind == 'STATION' else None,
               'domain': domain}


def _relations(data, domain):
    for row in _active_rows(data, RELATION_FIELDS):
        source, source_type, relation, target, target_type, unit, unit_type = (int(v or b'0') for v in row)
        yield {'source': [source_type, source], 'target': [target_type, target],
               'target_unit': [unit_type, unit], 'relation_id': relation, 'domain': domain}


def station_hardware(objects, relations):
    """Return station ownership backed by reciprocal relations and parent IDs."""
    edges = {(r['relation_id'], tuple(r['source']), tuple(r['target']))
             for r in relations if r['resolution'] == 'EXACT'}
    by_parent = defaultdict(list)
    for row in objects:
        if row['kind'] in ('HARDWARE_OBJECT', 'NETWORK_OBJECT'):
            by_parent[row['unit_type'], row['unit_id']].append(row)

    def children(parent, forward, reverse, *, network_objects=False):
        identity = (parent['type'], parent['id'])
        return [row for row in by_parent[identity]
                if (network_objects or row['kind'] == 'HARDWARE_OBJECT')
                and (forward, identity, (row['type'], row['id'])) in edges
                and (reverse, (row['type'], row['id']), identity) in edges]

    def with_submodules(module):
        rows = children(module, 1315830, 1315831, network_objects=True)
        return {**module, 'submodules': rows} if rows else module

    return [{'station': station, 'racks': [
        {'rack': rack, 'modules': [with_submodules(module) for module in children(rack, 1315826, 1315827)]}
        for rack in children(station, 1315818, 1315819)
    ]} for station in objects if station['kind'] == 'STATION']


# SubnetV0 property records corroborated against the two ZEN01_10 CFGs.
# Unknown layouts remain available as the original binary artifact.
_NETPRO_FLAGS = rb'\x01\x00[\x00\x01]\x00[\x00\x01]\x00{5}'
_NETPRO_NAME = rb'(?:\x01\x10\x00\x00){2}(?:\x07ObjName|\x00)' + _NETPRO_FLAGS
_NETPRO_TYPE = rb'(\x03MPI|\x08PROFIBUS|\x13Industrial Ethernet)\x07NewType\x07NewType\x00{7}'
_NETPRO_TYPE_FIRST = re.compile(_NETPRO_TYPE + _NETPRO_NAME)
_NETPRO_NAME_FIRST = re.compile(_NETPRO_NAME)
_NETPRO_TYPE_FIELD = re.compile(
    rb'(?:\x02\x10\x00\x00){2}(?:\x0eObjectTypeName|\x00)' + _NETPRO_FLAGS + _NETPRO_TYPE
)


def _netpro_names(data, offset):
    fields = []
    for _ in range(3):
        if offset >= len(data):
            return None
        size = data[offset]
        name = data[offset + 1:offset + 1 + size]
        if not name or len(name) != size or any(not 32 <= ch <= 126 for ch in name):
            return None
        fields.append(name.decode('ascii'))
        offset += size + 1
    if fields[0] != fields[1] or data[offset:offset + 7] != bytes(7):
        return None
    return fields[0], fields[2], offset + 7


def netpro_subnets(data):
    """Extract recognizable subnet declarations without inferring endpoint bindings."""
    if b'SubnetV0' not in data[:64]:
        return []
    by_name_offset = {}
    for match in _NETPRO_TYPE_FIRST.finditer(data):
        fields = _netpro_names(data, match.end())
        if fields:
            by_name_offset[match.end()] = (match[1], fields)
    for match in _NETPRO_NAME_FIRST.finditer(data):
        if match.end() in by_name_offset:
            continue
        fields = _netpro_names(data, match.end())
        if fields and (protocol := _NETPRO_TYPE_FIELD.match(data, fields[2])):
            by_name_offset[match.end()] = (protocol[1], fields)
    return [{'type': protocol[1:].decode('ascii').replace(' ', '_').upper(),
             'name': fields[0], 'default_name': fields[1], 'name_offset': offset}
            for offset, (protocol, fields) in sorted(by_name_offset.items())]


_NETPRO_NETWORK_ID = re.compile(
    rb'(?:\x0b\xb0\x00\x00){2}\x0dLOC_SUBNET_NB' + _NETPRO_FLAGS
    + rb'\x0c([0-9A-Fa-f]{12})(?:\x0c([0-9A-Fa-f]{12}))?(?:\x00{9}|\x00{8}(?=(?:\x06\xb0\x00\x00){2}))'
)


def netpro_network_ids(data):
    if b'SubnetV0' not in data[:64]:
        return []
    return [{'network_id': match[1].decode('ascii').upper(), 'value_offset': match.start(1)}
            for match in _NETPRO_NETWORK_ID.finditer(data)
            if match[2] is None or match[1].upper() == match[2].upper()]


def _netpro_connections(project, errors):
    root = within(project, 'CONN')
    rows = []
    fields = ('ID', 'TYPE', 'LFDNR', 'SDBNR', 'LOCALID', 'LINKID')
    if not root.is_dir():
        return rows
    for folder in sorted(root.iterdir()):
        if not re.fullmatch(r'CO_[0-9A-F]+', folder.name, re.I | re.ASCII):
            continue
        relative = f'CONN/{folder.name}/HOMOVERB.DBF'
        try:
            table = within(project, relative)
            if not table.is_file():
                continue
            data = _read_file(table)
            parsed = [tuple(int(value) for value in row) for row in _active_rows(data, fields)]
        except (OSError, ValueError) as error:
            errors.append({'source': relative, 'reason': str(error)})
            continue
        sha256 = hashlib.sha256(data).hexdigest()
        for record_id, record_type, connection, sdb, local, link in parsed:
            rows.append({'source': relative, 'source_sha256': sha256, 'record_id': record_id,
                         'record_type': record_type, 'connection_number': connection,
                         'sdb_number': sdb, 'local_id': local, 'link_id': link})
    return rows


def _netpro_sdb_candidates(project, errors):
    """Index saved STEP 7 SDB type 700 rows without assigning endpoints."""
    root = within(project, 'sdb')
    candidates = []
    if not root.is_dir():
        return candidates
    for folder in sorted(root.iterdir()):
        if not re.fullmatch(r'[0-9A-F]{8}', folder.name, re.I | re.ASCII):
            continue
        relative = f'sdb/{folder.name}/list/{folder.name}.DBF'
        try:
            table = within(project, relative)
            if not table.is_file():
                continue
            data = _read_file(table)
            rows = [(int(number), int(size)) for number, kind, size, producer in
                    _active_rows(data, ('NUMBER', 'TYPE', 'SIZE', 'PRODUCER'))
                    if kind == b'700' and producer.upper().replace(b' ', b'') == b'STEP7']
        except (OSError, ValueError) as error:
            errors.append({'source': relative, 'reason': str(error)})
            continue
        sha256 = hashlib.sha256(data).hexdigest()
        candidates.extend({'source': relative, 'source_sha256': sha256,
                           'sdb_type': 700, 'sdb_number': number, 'size': size}
                          for number, size in rows)
    return candidates


def catalog_order_numbers(data):
    """Map saved type IDs to unambiguous Siemens catalog article entries."""
    values = defaultdict(set)
    section = None
    for raw_line in data.splitlines():
        line = raw_line.strip()
        if line.startswith(b'['):
            header = re.fullmatch(rb'\[([0-9]+)\]', line)
            section = int(header[1]) if header else None
        elif section is not None and (entry := re.fullmatch(
            rb'KatEntryName\s*=\s*((?:6ES7|6SL3|6SE6|6SE7|6RA8|6AU1)\s+[0-9A-Z]{3}-[0-9A-Z]{5}-[0-9A-Z]{4})',
            line,
            re.I,
        )):
            values[section].add(' '.join(entry[1].decode('ascii').upper().split()))
    return {key: next(iter(numbers)) for key, numbers in values.items() if len(numbers) == 1}


def read_hardware_catalog(path):
    path = no_links(path)
    data = _read_file(path)
    numbers = catalog_order_numbers(data)
    if not numbers:
        raise ValueError('CLASSIC_HARDWARE_CATALOG_EMPTY')
    return numbers, {'path': str(path), 'sha256': hashlib.sha256(data).hexdigest()}


# Match stored STEP 7 hardware article attributes for S7 PLCs (6ES7) and Siemens
# drive/motion families (SINAMICS 6SL3, MICROMASTER 6SE6, MASTERDRIVES 6SE7,
# SINAMICS DCM 6RA8, SIMOTION 6AU1).
_STORED_ARTICLE = re.compile(
    rb'_S7H_(6ES7|6SL3|6SE6|6SE7|6RA8|6AU1)_([0-9A-Z]{3})_([0-9A-Z]{5})_([0-9A-Z]{4})_CT',
    re.I,
)
_STORED_ARTICLE_HINT = re.compile(
    rb'_?S7H_(?:HSP_)?(?:6ES7|6SL3|6SE6|6SE7|6RA8|6AU1)_[0-9A-Z_]+~',
    re.I,
)


def _stored_order_numbers(project, hardware_folders, objects, errors):
    by_domain = defaultdict(list)
    for obj in objects:
        if obj['kind'] == 'HARDWARE_OBJECT':
            by_domain[obj['domain']].append(obj)
    for folder in sorted(hardware_folders):
        domain_objects = by_domain[folder.name.lower()]
        if not domain_objects:
            continue
        relative = f'hOmSave7/{folder.name}/HATTRIB1.DBF'
        try:
            table = within(project, relative)
            if not table.is_file():
                continue
            data = _read_file(table)
            values = defaultdict(set)
            hints = defaultdict(set)
            fields = ('IDA', 'ATTRIID', 'ATTFORMAT', 'STRINGVAL')
            for object_id, attribute, fmt, value in _active_rows(data, fields):
                if attribute != b'4098' or fmt != b'3':
                    continue
                if entry := _STORED_ARTICLE.fullmatch(value):
                    prefix, g1, g2, g3 = (part.decode('ascii').upper() for part in entry.groups())
                    values[int(object_id)].add(f'{prefix} {g1}-{g2}-{g3}')
                elif _STORED_ARTICLE_HINT.fullmatch(value):
                    hints[int(object_id)].add(value.decode('ascii'))
        except (OSError, ValueError) as error:
            errors.append({'source': relative, 'reason': str(error)})
            continue
        sha256 = hashlib.sha256(data).hexdigest()
        object_ids = Counter(obj['id'] for obj in domain_objects)
        for obj in domain_objects:
            if object_ids[obj['id']] != 1:
                continue
            numbers = values[obj['id']]
            provenance = {'path': relative, 'sha256': sha256, 'attribute_id': 4098, 'object_id': obj['id']}
            if len(numbers) == 1:
                obj['catalog_order_number'] = next(iter(numbers))
                obj['catalog_order_number_source'] = provenance
            elif hints[obj['id']]:
                obj['catalog_label_hints'] = {'values': sorted(hints[obj['id']]), 'source': provenance}


def _starter_hardware(project, errors):
    """Extract offline STARTER/SINAMICS drive hardware metadata when confirmed.

    Reads ``hOmSave7/u7tdevcx`` and ``pvr/S7RESOFF.DBF`` strictly read-only into
    a dedicated report section so ``objects``/``relations``/``tables`` remain
    scoped to ``s7h*`` hardware domains and their explicit relation endpoints.
    Returns ``None`` when the project contains no confirmed STARTER markers.
    """
    u7_devices, u7_confirmed, u7_tables = _inspect_u7tdevcx(project, errors)
    pvr_markers, pvr_drives, pvr_tables = _inspect_pvr_drives(project, errors)
    markers = list(pvr_markers)
    tables_meta = []
    if pvr_markers:
        tables_meta.extend(pvr_tables)
    if u7_confirmed:
        markers.append('U7TDEVCX')
        tables_meta.extend(u7_tables)
    if not markers:
        return None
    drives = _merge_starter_drives(pvr_drives, u7_devices)
    return {
        'schema': 'factory-classic-starter-hardware-v1',
        'markers': list(dict.fromkeys(markers)),
        'drives': drives,
        'tables': tables_meta,
    }


def export_classic_hardware(descriptor, output, *, hardware_catalog=None):
    descriptor = no_links(descriptor)
    if descriptor.suffix.lower() != '.s7p' or not descriptor.is_file():
        raise ValueError('CLASSIC_HARDWARE_SOURCE_REQUIRED')
    project = descriptor.parent
    output = no_links(output)
    if output.resolve().is_relative_to(project.resolve()):
        raise ValueError('CLASSIC_HARDWARE_OUTPUT_OVERLAPS_SOURCE')
    storage = within(project, 'hOmSave7')
    objects, relations, tables, errors, native = [], [], [], [], []
    subnets = []
    network_ids = []

    def load_table(folder, filename, parser, records, *, endpoints=None):
        relative = f'hOmSave7/{folder.name}/{filename}'
        try:
            path = within(project, relative)
            if not path.is_file():
                return
            data = _read_file(path)
            rows = list(parser(data, folder.name.lower()))
        except (OSError, ValueError) as error:
            errors.append({'source': relative, 'reason': str(error)})
            return
        table = {'source': relative, 'sha256': hashlib.sha256(data).hexdigest(), 'active_rows': len(rows)}
        if endpoints is not None:
            rows = [row for row in rows if (row['type'], row['id']) in endpoints]
            for row in rows:
                row['kind'] = 'RELATED_PROJECT_OBJECT'
            table['exported_rows'] = len(rows)
        tables.append(table)
        records.extend(rows)

    folders = sorted(p for p in storage.iterdir()
                     if re.fullmatch(r'[a-z0-9_-]+', p.name, re.ASCII | re.I) and p.is_dir()) if storage.is_dir() else []
    hardware_folders = {p for p in folders if re.fullmatch(r's7h[a-z0-9]+', p.name, re.ASCII | re.I)}
    for folder in sorted(hardware_folders):
        load_table(folder, 'HOBJECT1.DBF', _objects, objects)
        load_table(folder, 'HRELATI1.DBF', _relations, relations)

    endpoints = {tuple(relation[key]) for relation in relations for key in ('source', 'target')}
    if endpoints:
        for folder in folders:
            if folder not in hardware_folders:
                load_table(folder, 'HOBJECT1.DBF', _objects, objects, endpoints=endpoints)

    by_identity = defaultdict(list)
    for obj in objects:
        by_identity[obj['type'], obj['id']].append(obj['domain'])
    for relation in relations:
        left = by_identity[tuple(relation['source'])]
        right = by_identity[tuple(relation['target'])]
        relation['resolution'] = ('UNRESOLVED' if not left or not right else
                                  'EXACT' if len(left) == len(right) == 1 else 'AMBIGUOUS')
        relation['source_domains'] = left
        relation['target_domains'] = right
    station_storage = within(project, 'hOmSave7/s7hstatx')
    candidates = [(f'hOmSave7/s7hstatx/{path.name}', 'HW_STATION_NATIVE')
                  for path in sorted(station_storage.iterdir())
                  if re.fullmatch(r'[0-9a-fA-F]+\.s7h', path.name, re.I)] if station_storage.is_dir() else []
    candidates += [(f'S7Netze/S7NONFGX.{suffix}', 'NETPRO_NATIVE') for suffix in ('tab', 'lnk', 'id')]
    for relative, kind in candidates:
        try:
            source = within(project, relative)
            if not source.is_file():
                continue
            data = _read_file(source)
            if relative == 'S7Netze/S7NONFGX.tab':
                subnets = netpro_subnets(data)
                network_ids = netpro_network_ids(data)
            target = f'classic_hardware_native/{relative}.bin'
            publish_bytes(within(output, target), data, immutable=True)
            native.append({'source': relative, 'output': target, 'kind': kind,
                           'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
        except (OSError, ValueError) as error:
            errors.append({'source': relative, 'reason': str(error)})
    systems = [obj for obj in objects if obj['kind'] in ('PROFIBUS_MASTER_SYSTEM', 'PROFINET_IO_SYSTEM')]
    memberships = []
    for device in (obj for obj in objects if obj['kind'] in ('PROFIBUS_DEVICE', 'PROFINET_DEVICE')):
        expected = 'PROFIBUS_MASTER_SYSTEM' if device['kind'] == 'PROFIBUS_DEVICE' else 'PROFINET_IO_SYSTEM'
        matches = [system for system in systems if system['kind'] == expected
                   and system['id'] == device['unit_id'] and system['type'] == device['unit_type']]
        memberships.append({'device': [device['type'], device['id']], 'domain': device['domain'],
                            'system': [device['unit_type'], device['unit_id']],
                            'resolution': 'EXACT' if len(matches) == 1 else 'AMBIGUOUS' if matches else 'UNRESOLVED'})
    connections = _netpro_connections(project, errors)
    sdb_candidates = _netpro_sdb_candidates(project, errors)
    object_keys = Counter((obj['domain'], obj['id']) for obj in objects)
    cpu_objects = {(obj['domain'], obj['id']): obj['type'] for obj in objects
                   if obj['kind'] == 'HARDWARE_OBJECT' and object_keys[obj['domain'], obj['id']] == 1}
    cpu_parameters = read_classic_cpu_parameters(project, cpu_objects, errors=errors)
    for obj in objects:
        if parameters := cpu_parameters.get((obj['domain'], obj['id'])):
            obj['parameters'] = parameters
    _stored_order_numbers(project, hardware_folders, objects, errors)
    if hardware_catalog is not None:
        numbers, catalog_source = hardware_catalog
        for obj in objects:
            if obj['kind'] == 'HARDWARE_OBJECT' and obj['type'] in numbers:
                catalog_number = numbers[obj['type']]
                if 'catalog_order_number' not in obj:
                    obj['catalog_order_number'] = catalog_number
                elif obj['catalog_order_number'] != catalog_number:
                    obj['catalog_order_number_conflict'] = {
                        'stored': obj.pop('catalog_order_number'), 'catalog': catalog_number,
                    }
    starter_hw = _starter_hardware(project, errors)
    report = {'schema': 'factory-classic-hardware-v1', 'scope': 'SAVED_OFFLINE_METADATA',
              'complete': False, 'objects': objects, 'relations': relations, 'tables': tables,
              'native_files': native, 'errors': errors,
              'network_systems': systems, 'device_memberships': memberships,
              'netpro_subnets': subnets, 'netpro_connections': connections,
              'netpro_network_id_references': network_ids, 'netpro_sdb_candidates': sdb_candidates,
              'station_hardware': station_hardware(objects, relations),
              'limits': ['STATION_PARAMETERS_NOT_FULLY_DECODED', 'NETPRO_NOT_FULLY_DECODED']}
    if starter_hw is not None:
        report['starter_hardware'] = starter_hw
    if hardware_catalog is not None:
        report['hardware_catalog'] = catalog_source
    atomic_json(within(output, 'STEP7_HARDWARE_NETWORK.json'), report, immutable=True)
    return report
