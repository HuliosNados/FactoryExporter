"""Compare one STEP 7 HW Config station export with saved offline metadata."""

import argparse
import hashlib
import json
from pathlib import Path
import re


# Readable CFG declarations from Siemens PCS 7 Engineering System,
# A5E39219444-AA, section 10.6.2, and STEP 7 V5.6 SP1 laboratory exports.
DECLARATION = re.compile(r'(STATION|SUBNET)\s+([A-Z0-9_]*)\s*,\s*"([^"\x00-\x1f]+)"')
CFG_VERSION = re.compile(r'FILEVERSION\s+"(2\.4|3\.2)"')
QUOTED = r'"((?:[^"\x00-\x1f]|"")*)"'
CONNECTION_DECLARATION = re.compile(
    r'COMM_CONNECTION\s+([A-Z0-9_]+)\s*,\s*' + r'\s*,\s*'.join([QUOTED] * 3)
)
RACK_DECLARATION = re.compile(
    r'RACK\s+([0-9]+)\s*,\s*(?:SLOT\s+([0-9]+)\s*,\s*(?:SUBSLOT\s+([0-9]+)\s*,\s*)?)?'
    + QUOTED + r'(?:\s+' + QUOTED + r')?\s*,\s*' + QUOTED
)
MPI_PARAMETER = re.compile(
    r'(MPI_ADDRESS|HIGHEST_MPI_ADDRESS|RETRY_COUNTER|MEDIUM_REDUNDANCY|PHYSICAL_LAYER|'
    r'GAP_UPDATE_FACTOR|TRANSMISSION_RATE),\s+"([0-9A-Z_.]+)"'
)
SUBNET_KEY = re.compile(r'NET_ID\s+"([0-9A-Fa-f]{12})"')
CONNECTION_KEY = re.compile(r'(SDB_NO|LFD_NO|LOCAL_ID)\s+"([0-9]+)"')
CONNECTION_FIELDS = {'SDB_NO': 'sdb_number', 'LFD_NO': 'connection_number', 'LOCAL_ID': 'local_id'}
STATION_FAMILIES = {'S7300': 'S7-300', 'S7400': 'S7-400'}
SCOPE = 'One CFG station by exact name and recognized family, plus corroborated rack and slot names.'


def parse_cfg(source):
    lines = ((number, line.strip()) for number, line in enumerate(source.splitlines(), 1))
    lines = ((number, line) for number, line in lines if line and not line.startswith('#'))
    version = CFG_VERSION.fullmatch(next(lines, (0, ''))[1])
    if not version:
        raise ValueError('Expected a readable HW Config FILEVERSION "2.4" or "3.2" export.')

    stations, subnets, hardware, connections = [], [], [], []
    unparsed_racks, unparsed_connections = [], []
    depth = 0
    pending = None
    pending_rack = False
    connection = None
    subnet = None
    module = None
    for number, line in lines:
        keyword = line.split(maxsplit=1)[0]
        if pending_rack and (line == 'AUTOCREATED' or line.startswith((
            'MASTER DPSUBSYSTEM ', 'CONTROLLER IOSUBSYSTEM ',
        ))):
            continue
        if pending is not None and line != 'BEGIN':
            raise ValueError(f'Expected BEGIN after the declaration at line {pending}.')
        pending = None
        pending_rack = False
        if line == 'BEGIN':
            depth += 1
        elif line == 'END':
            if depth == 1:
                connection = None
                subnet = None
                module = None
            depth -= 1
            if depth < 0:
                raise ValueError(f'Unexpected END at line {number}.')
        elif depth != 0:
            if depth == 1 and module is not None and (parameter := MPI_PARAMETER.fullmatch(line)):
                fields = module.setdefault('mpi_parameters', {})
                key, value = parameter.groups()
                fields[key] = None if key in fields else int(value) if value.isdigit() else value
            if depth == 1 and subnet is not None and (key := SUBNET_KEY.fullmatch(line)):
                subnet['network_id'] = key[1].upper() if 'network_id' not in subnet else None
            if depth == 1 and connection is not None and (key := CONNECTION_KEY.fullmatch(line)):
                ids = connection.setdefault('saved_ids', {})
                field = CONNECTION_FIELDS[key[1]]
                ids[field] = int(key[2]) if field not in ids else None
            continue
        elif keyword in ('STATION', 'SUBNET'):
            match = DECLARATION.fullmatch(line)
            if not match:
                raise ValueError(f'Unsupported station or subnet declaration at line {number}.')
            kind, token, name = match.groups()
            if kind == 'SUBNET' and not token:
                raise ValueError(f'Expected a subnet type at line {number}.')
            entry = {'type': token, 'name': name}
            if kind == 'STATION':
                stations.append(entry)
            else:
                subnet = entry
                subnets.append(subnet)
            pending = number
        elif keyword == 'COMM_CONNECTION':
            match = CONNECTION_DECLARATION.fullmatch(line)
            if not match:
                unparsed_connections.append(number)
                continue
            token, *arguments = match.groups()
            connection = {'type': token, 'arguments': [value.replace('""', '"') for value in arguments]}
            connections.append(connection)
            pending = number
        elif keyword == 'RACK':
            match = RACK_DECLARATION.fullmatch(line)
            if not match:
                unparsed_racks.append(number)
                continue
            rack, slot, subslot, identifier, catalog_version, name = match.groups()
            module = {
                'rack': int(rack), 'slot': int(slot) if slot is not None else None,
                'subslot': int(subslot) if subslot is not None else None,
                'catalog_identifier': identifier.replace('""', '"'),
                'catalog_version': catalog_version.replace('""', '"') if catalog_version is not None else None,
                'name': name.replace('""', '"'),
            }
            hardware.append(module)
            pending = number
            pending_rack = True
    if depth or pending is not None:
        raise ValueError('Unterminated HW Config block or declaration.')
    if len(stations) != 1:
        raise ValueError(f'Expected one top-level STATION declaration, found {len(stations)}.')
    return version[1], stations[0], subnets, (hardware, unparsed_racks), (connections, unparsed_connections)


def compare_station(cfg_station, manifest):
    if not isinstance(manifest, dict) or manifest.get('schema') != 'factory-classic-hardware-v1':
        raise ValueError('Expected manifest schema factory-classic-hardware-v1.')
    objects, errors = manifest.get('objects'), manifest.get('errors')
    if not isinstance(objects, list) or not all(isinstance(row, dict) for row in objects):
        raise ValueError('Manifest objects must be an array of objects.')
    if not isinstance(errors, list) or not all(isinstance(row, dict) for row in errors):
        raise ValueError('Manifest errors must be an array of objects.')
    stations = [row for row in objects if row.get('kind') == 'STATION']
    names = [row.get('name') for row in stations]
    if not all(isinstance(name, str) for name in names):
        raise ValueError('Manifest station names must be strings.')

    cfg_family = STATION_FAMILIES.get(cfg_station['type'])
    matches = [row for row in stations if row['name'] == cfg_station['name']]
    station = {
        'cfg': {**cfg_station, 'family': cfg_family},
        'manifest_station_names': sorted(names),
        'manifest_family': None,
        'name_status': 'UNAVAILABLE',
        'family_status': 'UNAVAILABLE',
    }
    if not cfg_station['type']:
        station['reason'] = 'The CFG station has no PLC family token.'
    elif len(matches) > 1:
        station['name_status'] = 'AMBIGUOUS'
    elif any('\ufffd' in name or not name for name in (*names, cfg_station['name'])):
        station['reason'] = 'A station name is empty or contains a decoding replacement character.'
    elif any(str(row.get('source', '')).replace('\\', '/').lower().startswith('homsave7/s7hstatx/')
             for row in errors):
        station['reason'] = 'The manifest reports a station table read error.'
    elif len(matches) == 1:
        manifest_family = matches[0].get('station_family')
        station.update(name_status='MATCH', manifest_family=manifest_family)
        if cfg_family and manifest_family in STATION_FAMILIES.values():
            station['family_status'] = 'MATCH' if cfg_family == manifest_family else 'DIFFERENT'
        else:
            station['reason'] = 'At least one station family lacks a verified CFG-to-manifest mapping.'
    elif stations:
        station['name_status'] = 'DIFFERENT'
    else:
        station['reason'] = 'The manifest contains no decoded station rows.'
    return station


def compare_hardware(declarations, unparsed_lines, station, manifest):
    # These reciprocal relation pairs and UNITTYPE/UNITID agreed on both
    # laboratory stations. Treat them as corroboration for individual rows.
    station_to_rack, rack_to_station = 1315818, 1315819
    rack_to_module, module_to_rack = 1315826, 1315827
    relations = manifest.get('relations', [])
    if not isinstance(relations, list) or not all(isinstance(row, dict) for row in relations):
        raise ValueError('Manifest relations must be an array of objects.')
    edges = set()
    for row in relations:
        relation_id = row.get('relation_id')
        if row.get('resolution') != 'EXACT' or relation_id not in (
            station_to_rack, rack_to_station, rack_to_module, module_to_rack, 1315830, 1315831,
        ):
            continue
        source, target = row.get('source'), row.get('target')
        if not all(isinstance(pair, list) and len(pair) == 2 and all(isinstance(value, int) for value in pair)
                   for pair in (source, target)):
            raise ValueError('Manifest rack and module relations must have numeric endpoint pairs.')
        edges.add((relation_id, tuple(source), tuple(target)))

    objects = manifest['objects']

    def children(parent, forward, reverse, *, network_objects=False):
        return [
            row for row in objects
            if (row.get('kind') == 'HARDWARE_OBJECT' or network_objects and row.get('kind') == 'NETWORK_OBJECT')
            and (row.get('unit_type'), row.get('unit_id')) == parent
            and (forward, parent, (row.get('type'), row.get('id'))) in edges
            and (reverse, (row.get('type'), row.get('id')), parent) in edges
        ]

    racks = []
    if station['name_status'] == 'MATCH':
        owner = next(row for row in objects if row.get('kind') == 'STATION' and row['name'] == station['cfg']['name'])
        racks = children((owner.get('type'), owner.get('id')), station_to_rack, rack_to_station)
    comparisons = []
    for declaration in declarations:
        matches = [row for row in racks if row.get('substation') == declaration['rack']]
        if declaration['slot'] is not None and len(matches) == 1:
            rack, = matches
            matches = [
                row for row in children((rack['type'], rack['id']), rack_to_module, module_to_rack)
                if row.get('substation') == declaration['rack'] and row.get('module_slot') == declaration['slot']
                and row.get('submodule_slot') == 0
            ]
            if declaration['subslot'] is not None and len(matches) == 1:
                module, = matches
                matches = [
                    row for row in children((module['type'], module['id']), 1315830, 1315831, network_objects=True)
                    if row.get('substation') == declaration['rack'] and row.get('module_slot') == declaration['slot']
                    and row.get('submodule_slot') == declaration['subslot']
                ]
        position = {0: 'UNAVAILABLE', 1: 'MATCH'}.get(len(matches), 'AMBIGUOUS')
        row = matches[0] if position == 'MATCH' else {}
        name = row.get('name')
        name_status = 'UNAVAILABLE'
        if isinstance(name, str) and name and '\ufffd' not in name and '\ufffd' not in declaration['name']:
            name_status = 'MATCH' if name == declaration['name'] else 'DIFFERENT'
        catalog_number = row.get('catalog_order_number')
        catalog_status = 'UNAVAILABLE'
        if isinstance(catalog_number, str) and catalog_number:
            actual = ''.join(catalog_number.upper().split())
            expected = ''.join(declaration['catalog_identifier'].upper().split())
            catalog_status = 'MATCH' if actual == expected else 'DIFFERENT'
        saved_parameters = row.get('parameters', {})
        mpi_comparisons = {}
        for key, expected in declaration.get('mpi_parameters', {}).items():
            observed = saved_parameters.get(key, {}).get('value')
            status = ('UNAVAILABLE' if observed is None or expected is None
                      else 'MATCH' if observed == expected else 'DIFFERENT')
            mpi_comparisons[key] = {'status': status, 'cfg': expected, 'manifest': observed}
        address_comparison = mpi_comparisons.get('MPI_ADDRESS', {})
        comparisons.append({
            'mpi_address_status': address_comparison.get('status', 'UNAVAILABLE'),
            'manifest_mpi_address': address_comparison.get('manifest'),
            'mpi_parameters': mpi_comparisons,
            'position_status': position, 'name_status': name_status,
            'manifest_name': name, 'manifest_object': [row.get('type'), row.get('id')] if row else None,
            'catalog_identifier_status': catalog_status, 'manifest_catalog_order_number': catalog_number,
        })
    return {
        'status': 'PARTIAL' if any(row['position_status'] == 'MATCH' for row in comparisons) else 'UNAVAILABLE',
        'cfg_declarations': declarations,
        'comparisons': comparisons,
        'unparsed_cfg_lines': unparsed_lines,
        'reason': 'Position and name require reciprocal exact relations and matching parent unit fields. '
                  'Catalog numbers are compared where a Siemens type entry is available. Versions are unverified.',
    }


def compare_netpro(subnets, connections, manifest):
    saved_subnets = {(row['type'], row['name']) for row in manifest.get('netpro_subnets', [])}
    saved_refs = manifest.get('netpro_network_id_references', [])
    subnet_matches = [{'type': row['type'], 'name': row['name'],
                       'network_id': row.get('network_id'),
                       'native_reference_offsets': [ref['value_offset'] for ref in saved_refs
                                                    if row.get('network_id') == ref['network_id']],
                       'found_in_project': (row['type'], row['name']) in saved_subnets}
                      for row in subnets]
    saved_connections = manifest.get('netpro_connections', [])
    connection_matches = []
    for declaration in connections:
        ids = declaration.get('saved_ids', {})
        matching = [row['source'] for row in saved_connections
                    if len(ids) == 3 and None not in ids.values()
                    and all(row.get(field) == value for field, value in ids.items())]
        connection_matches.append({'saved_ids': ids, 'matching_source_rows': matching})
    return subnet_matches, connection_matches


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog='Exit 1 reports a station difference. Exit 2 reports partial, inconclusive, or invalid input.',
    )
    parser.add_argument('--cfg', type=Path, required=True, help='Readable HW Config 2.4 or 3.2 station export')
    parser.add_argument('--manifest', type=Path, required=True, help='STEP7_HARDWARE_NETWORK.json')
    parser.add_argument('--cfg-encoding', default='utf-8-sig', help='CFG text encoding (default: utf-8-sig)')
    args = parser.parse_args()
    result = {'scope': SCOPE, 'complete': False, 'inputs': {}, 'status': 'INPUT_ERROR'}
    try:
        cfg = args.cfg.read_bytes()
        result['inputs']['cfg'] = {'path': str(args.cfg), 'sha256': hashlib.sha256(cfg).hexdigest(),
                                   'encoding': args.cfg_encoding}
        manifest_bytes = args.manifest.read_bytes()
        result['inputs']['manifest'] = {
            'path': str(args.manifest), 'sha256': hashlib.sha256(manifest_bytes).hexdigest(),
        }
        version, cfg_station, subnets, hardware, connections = parse_cfg(cfg.decode(args.cfg_encoding))
        manifest = json.loads(manifest_bytes)
        station = compare_station(cfg_station, manifest)
        rack_declarations, unparsed_racks = hardware
        connection_declarations, unparsed_connections = connections
        hardware_comparison = compare_hardware(rack_declarations, unparsed_racks, station, manifest)
        subnet_matches, connection_matches = compare_netpro(subnets, connection_declarations, manifest)
        result.update(
            cfg_fileversion=version,
            station=station,
            hardware=hardware_comparison,
            subnets={
                'status': 'PARTIAL' if any(row['found_in_project'] for row in subnet_matches) else 'UNAVAILABLE',
                'cfg_declarations': subnets, 'matches': subnet_matches,
                'reason': 'Name, type and network-ID references are compared at project scope. Station bindings are unverified.',
            },
            connections={
                'status': 'PARTIAL' if any(row['matching_source_rows'] for row in connection_matches) else 'UNAVAILABLE',
                'cfg_declarations': connection_declarations, 'matches': connection_matches,
                'unparsed_cfg_lines': unparsed_connections,
                'reason': 'Storage identifiers can corroborate a declaration. Station ownership and remote endpoints are unverified.',
            },
            other_unavailable_mappings=[
                'Module parameters and I/O addresses',
                'Subnet IDs and interface bindings', 'Device topology',
            ],
        )
        statuses = (station['name_status'], station['family_status'])
        if 'DIFFERENT' in statuses or any(
            'DIFFERENT' in (row['name_status'], row['catalog_identifier_status'])
            or any(p['status'] == 'DIFFERENT' for p in row['mpi_parameters'].values())
            for row in hardware_comparison['comparisons']
        ):
            result['status'] = 'DIFFERENCE'
        elif statuses == ('MATCH', 'MATCH'):
            result['status'] = 'PARTIAL_MATCH'
        else:
            result['status'] = 'INCONCLUSIVE'
    except (OSError, ValueError, LookupError) as error:
        result['error'] = str(error)
    print(json.dumps(result, indent=2))
    return 1 if result['status'] == 'DIFFERENCE' else 2


if __name__ == '__main__':
    raise SystemExit(main())
