"""Project read-only Classic RAW trees from the latest sealed export receipt."""
import csv
import io
import json
import ntpath
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from coordinator.classic_legacy import path_key
from coordinator.files import within
from factory_desktop.workers.cancellation import check_cancelled

from .classic_history import _csv_text, _latest, _program_folder, _project_scope, _read_pinned


ARTIFACT_LIMIT = 64 * 1024 * 1024
TABLE_ROW_LIMIT = 2000
PROGRAMS = 'STEP7_PROGRAM_INSTANCES.csv'
BLOCK_STATUS = 'BLOCK_EXPORT_STATUS.csv'
DERIVED_SYMBOLS = 'derived/SYMBOLS_PARSED.csv'
HARDWARE = 'STEP7_HARDWARE_NETWORK.json'
STORED_SYMBOLS = 'STEP7_STORED_SYMBOLS.json'
_ID = re.compile(r'[a-z0-9_-]+', re.I | re.ASCII)
_BLOCK_ADDRESS = re.compile(r'(OB|S?FB|S?FC|S?DB|UDT|VAT)([0-9]+)')
_DRIVE = re.compile(r'SINAMICS|SIMODRIVE|MICROMASTER|S120[_ -]?CU3|CU3[12]0|G120|\b6SL3', re.I | re.ASCII)
_CP343 = re.compile(r'\bCP[ _-]*343[ _-]*1\b', re.I | re.ASCII)
_CPU = re.compile(r'(?<![A-Z0-9])CPU(?![A-Z])', re.I | re.ASCII)
_NETWORK_RELATIONS = {
    # station→system, system→station, system→master interface, reverse, system→device
    'PROFIBUS_MASTER_SYSTEM': ('PROFIBUS', 1315824, 1315825, 1315834, 1315835, 1315832),
    'PROFINET_IO_SYSTEM': ('PROFINET', 1315877, 1315876, 1315878, 1315879, 1315880),
}
_DEVICE_PROTOCOL = {'PROFIBUS_DEVICE': 'PROFIBUS', 'PROFINET_DEVICE': 'PROFINET'}

_XREF = (('Block', 'Блок'), ('Network', 'Сеть'), ('Line', 'Строка'), ('Opcode', 'Команда'),
         ('Access', 'Доступ'), ('ReferenceType', 'Тип'), ('Reference', 'Ссылка'),
         ('ResolvedAddress', 'Абсолютный адрес'), ('SourceLine', 'Строка AWL'))
_CALLS = (('Caller', 'Блок'), ('Network', 'Сеть'), ('Line', 'Строка'), ('CallType', 'Команда'),
          ('TargetRaw', 'Вызов'), ('InstanceRaw', 'Экземпляр'), ('SourceLine', 'Строка AWL'))
_SYMBOLS = (('Symbol', 'Символ'), ('Address', 'Адрес'), ('DataType', 'Тип данных'), ('Comment', 'Комментарий'))
_STORED = (('symbol', 'Символ'), ('address_iec', 'Адрес IEC'), ('address_local', 'Локальный адрес'),
           ('data_type', 'Тип данных'), ('comment', 'Комментарий'))
_HW_FIELDS = (('station_family', 'Семейство'), ('catalog_order_number', 'Артикул'),
              ('substation', 'Стойка'), ('module_slot', 'Слот'), ('submodule_slot', 'Подслот'),
              ('external_type', 'Внешний тип'), ('domain', 'Домен'), ('type', 'Тип объекта'), ('id', 'ID объекта'))
_PROGRAM_FIELDS = (('ProgramInstanceId', 'ID программы'), ('ProgramLogPath', 'Путь программы STEP 7'),
                   ('BlockInventoryStatus', 'Инвентаризация блоков'), ('ExpectedBlockCount', 'Блоков в инвентаризации'))
_OWNER_FIELDS = (('ControllerId', 'ID устройства'), ('StationName', 'Станция'), ('OrderNumber', 'Артикул'),
                 ('ModuleLogPath', 'Путь модуля STEP 7'), ('IdentityStatus', 'Привязка'))


def _member_bytes(prior, relative, *, expected_hash=None):
    check_cancelled()
    member = prior['members'][path_key(prior['output'] / relative)]
    path = within(prior['output'], relative)
    if expected_hash is not None and member['sha256'] != expected_hash:
        raise ValueError('CLASSIC_RAW_ARTIFACT_HASH_MISMATCH')
    data = _read_pinned(path, member['sha256'], ARTIFACT_LIMIT)
    if len(data) != member['bytes']:
        raise ValueError('CLASSIC_RAW_ARTIFACT_SIZE_MISMATCH')
    return data


def _csv_rows(prior, relative, required, *, expected_hash=None):
    try:
        data = _member_bytes(prior, relative, expected_hash=expected_hash)
        reader = csv.DictReader(io.StringIO(_csv_text(data), newline=''), strict=True)
        if not reader.fieldnames or not set(required).issubset(reader.fieldnames):
            return None
        if len(set(reader.fieldnames)) != len(reader.fieldnames):
            return None
        rows=list(reader)
    except InterruptedError:
        raise
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        return None
    # A rejected portable mapping is contradictory evidence, not a missing
    # legacy inventory. Propagate it so callers cannot invent fallback owners.
    return [prior['remap_csv_row'](relative,row) for row in rows] if prior.get('remap_csv_row') else rows


def _document(prior, relative, schema, scope):
    try:
        doc = json.loads(_member_bytes(prior, relative).decode('utf-8-sig'))
        if isinstance(doc, dict) and doc.get('schema') == schema and doc.get('scope') == scope:
            return doc
    except InterruptedError:
        raise
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return {}


def _fields(row, fields):
    return [(label, str(row[key])) for key, label in fields if row.get(key) not in ('', None)]


def _node(identifier, name, kind, *, fields=(), columns=(), rows=(), children=(), raw=None):
    return {'id': identifier, 'name': name, 'kind': kind, 'children': list(children),
            'preview': raw if raw is not None else {'title': name, 'fields': list(fields),
                                                   'columns': list(columns), 'rows': list(rows)}}


def _table(identifier, name, artifact, columns, rows, *, fields=(), total=None):
    total = len(rows) if total is None else total
    fields = [('Файл выгрузки', artifact), *fields]
    fields.append(('Всего строк',str(total)))
    return _node(identifier, name, 'table', fields=fields,
                 columns=[label for _, label in columns],
                 rows=[[str(row[key]) if row.get(key) is not None else '' for key, _ in columns]
                       for row in rows])


def _program_rows(prior):
    rows = _csv_rows(prior, PROGRAMS, ('ControllerId', 'ProgramInstanceId', 'ProgramName')) or []
    programs = {}
    for row in rows:
        check_cancelled()
        try:
            controller, identifier, _ = _program_folder(prior['output'], row)
        except ValueError:
            continue
        if not _ID.fullmatch(identifier) or not _ID.fullmatch(controller):
            continue
        key = (controller, identifier)
        if key in programs:
            programs[key] = None
        else:
            programs[key] = row
    return {key: row for key, row in programs.items() if row is not None}


def _program_symbol_relative(prior, key, row):
    controller, program = key
    relative = f'source/controllers/{controller}/programs/{program}/SYMBOL_TABLE.asc'
    symbol_file = row.get('SymbolFile')
    if symbol_file and path_key(symbol_file) != path_key(prior['output'] / relative):
        raise ValueError('CLASSIC_RAW_PROGRAM_SYMBOL_SCOPE')
    return relative


def _relative_source(value):
    if not value or ntpath.isabs(value):
        return ''
    path = value.replace('\\', '/').split('/')
    if any(not part or part in ('.', '..') for part in path):
        return ''
    if path[0].casefold() == 'controllers':
        path.insert(0, 'source')
    return '/'.join(path).casefold()


def _scoped_derived_rows(prior, relative, owners, block_column=None):
    scoped = defaultdict(list)
    if not owners:
        return scoped
    required = ('SourceFile', block_column or 'Symbol')
    for row in _csv_rows(prior, relative, required) or ():
        check_cancelled()
        source = _relative_source(row['SourceFile'])
        owner = owners.get(source)
        if owner is None or (block_column and (row[block_column] or '').casefold() != PurePosixPath(source).stem):
            continue
        scoped[owner].append(row)
    return scoped


def _derived_tables(prior, prefix, block_owners, symbol_owners,*,filenames=None):
    result = defaultdict(list)
    definitions = (
        ('CROSS_REFERENCE_DERIVED.csv', 'Перекрёстные ссылки', _XREF, block_owners, 'Block'),
        ('PROGRAM_STRUCTURE.csv', 'Вызовы блоков', _CALLS, block_owners, 'Caller'),
        ('SYMBOLS_PARSED.csv', 'Таблица символов', _SYMBOLS, symbol_owners, None),
    )
    for filename, title, columns, owners, block_column in definitions:
        if filenames is not None and filename not in filenames:continue
        relative = 'derived/' + filename
        for owner, rows in _scoped_derived_rows(prior, relative, owners, block_column).items():
            if filename == 'CROSS_REFERENCE_DERIVED.csv':
                for row in rows:
                    check_cancelled()
                    if row.get('ReferenceType') != 'ABSOLUTE':
                        # KT3 resolves symbols with a project-wide map. Keep the original symbolic operand.
                        row['ResolvedAddress'] = ''
            controller, program = owner
            identifier = f'{prefix}:program:{controller}:{program}:{filename}'
            result[owner].append(_table(identifier, title, relative, columns, rows))
    return result


def _asc_rows(data):
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        text = data.decode('utf-16')
    else:
        try:
            text = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            cyrillic = data.decode('cp1251', errors='replace')
            text = cyrillic if len(re.findall(r'[\u0400-\u04ff]{3,}', cyrillic)) >= 3 else data.decode('cp1252', errors='replace')
    symbols = []
    for line in text.splitlines():
        check_cancelled()
        if len(line) < 40 or not re.match(r'^\d{3}', line):
            continue
        symbol, address = line[4:28].strip(), line[28:40].strip()
        if symbol and address:
            symbols.append({'Symbol': symbol, 'Address': address,
                            'DataType': line[40:50].strip(), 'Comment': line[50:].strip()})
    return symbols


def _block_address(value):
    address = (value or '').strip().strip('"')
    match = _BLOCK_ADDRESS.fullmatch(''.join(address.upper().split()))
    if not match:
        return ''
    return match[1] + (match[2].lstrip('0') or '0')


def block_title(raw):
    """Keep the original address available for verification and use the symbol in the UI."""
    name = raw.get('name') or ''
    symbol = (raw.get('metadata') or {}).get('block_symbol')
    return f'{name} · {symbol}' if symbol and symbol.casefold() != name.casefold() else name


def _block_symbols(rows):
    symbols = {}
    for row in rows:
        check_cancelled()
        address = _block_address(row.get('Address'))
        symbol = (row.get('Symbol') or '').strip()
        if address and symbol:
            symbols.setdefault(address, {'block_symbol': symbol, 'block_comment': (row.get('Comment') or '').strip()})
    return symbols


def _unavailable_blocks(prior, programs):
    """Scope failed status rows to known programs, with no reference to a file."""
    rows = _csv_rows(prior, BLOCK_STATUS, ('ControllerId', 'ProgramInstanceId', 'Block', 'Status')) or ()
    result = defaultdict(dict)
    for row in rows:
        check_cancelled()
        status = (row['Status'] or '').strip()
        address = _block_address(row['Block'])
        program, controller = row['ProgramInstanceId'], row['ControllerId']
        if status.startswith('OK_') or not address or not program or controller is None:
            continue
        key = (controller or 'unresolved_' + program, program)
        if key in programs and programs[key].get('ControllerId') == controller:
            result[key].setdefault(address, row)
    return result


_UNAVAILABLE_STATUS = {
    'MANUAL_REQUIRED_SCL_SOURCE_UNAVAILABLE': (
        'Нет SCL', 'Блок скомпилирован из SCL, исходник SCL отсутствует в проекте.',
        'Добавьте исходник SCL в STEP 7 и повторите довыгрузку.'),
    'MANUAL_REQUIRED_TRUNCATED_SOURCE': (
        'Неполный', 'Исходник получен не полностью при генерации в STEP 7.',
        'Проверьте блок в Simatic Manager и повторите довыгрузку.'),
    'NOT_FOUND': (
        'Не найден', 'Блок заявлен в инвентаризации, но не найден при выгрузке.',
        'Проверьте наличие блока в проекте STEP 7 и повторите довыгрузку.'),
}


def _unavailable_block(receipt_id, key, address, row, symbol_metadata):
    status = (row['Status'] or '').strip()
    if 'PROTECTED' in status:
        badge = 'Защищён'
        reason = 'Блок защищён Know-How Protect в STEP 7. COM API Siemens не предоставляет исходный код защищённых блоков.'
        action = 'Запросите исходник у владельца проекта.'
    elif status in _UNAVAILABLE_STATUS:
        badge, reason, action = _UNAVAILABLE_STATUS[status]
    elif address.startswith(('SFB', 'SFC', 'SDB')):
        badge = 'Системный'
        reason = 'Системный блок или данные CPU Siemens не имеют текстового исходника AWL.'
        action = 'Сведения о системных блоках и данных доступны в документации CPU Siemens.'
    else:
        badge = 'Нет AWL'
        reason = f'В выгрузке отсутствует подтверждённый AWL. Статус в BLOCK_EXPORT_STATUS.csv: {status or "не указан"}.'
        action = 'Проверьте журнал выгрузки и повторите довыгрузку блока в STEP 7.'
    controller, program = key
    metadata = dict(symbol_metadata, source_unavailable=True, source_reason=reason)
    preview = {'name': address, 'metadata': metadata}
    title = block_title(preview)
    fields = [('Блок', address)]
    if symbol := metadata.get('block_symbol'):
        fields.append(('Символ', symbol))
    fields.extend([
        ('Язык', row.get('Language') or 'Не указан'),
        ('Статус выгрузки', f'{badge} · {status}' if status else badge),
        ('Почему исходник недоступен', reason),
        ('Что можно сделать', action),
    ])
    preview.update(title=title, fields=fields)
    return _node(f'{receipt_id}:program:{controller}:{program}:unavailable:{address}',
                 f'{title} · {badge}', 'block_unavailable', raw=preview)


def _group_cp_programs(owners, hardware):
    stations = defaultdict(list)
    for root in hardware:
        if root['kind'] == 'hardware':
            for station in root['children']:
                if station['kind'] == 'station':
                    stations[station['name'].casefold()].append(station)
    mounted = defaultdict(list)
    for station_name, matching in stations.items():
        if len(matching) != 1:
            continue
        for rack in matching[0]['children']:
            if rack['kind'] != 'rack':
                continue
            for cpu in rack['children']:
                if cpu['kind'] == 'controller':
                    for module in cpu['children']:
                        if _CP343.search(module['name']):
                            mounted[station_name, module['name'].casefold()].append(cpu['name'].casefold())

    identities = {}
    indexed = defaultdict(list)
    for row, node in owners:
        station, module = row.get('StationName'), row.get('ModuleName')
        station_path, module_path = row.get('StationLogPath'), row.get('ModuleLogPath')
        if row.get('IdentityStatus') != 'PROVEN' or not all((station, module, station_path, module_path)):
            continue
        station_path = ntpath.normcase(station_path)
        if (ntpath.basename(station_path) != station.casefold()
                or ntpath.normcase(module_path) != ntpath.normcase(ntpath.join(station_path, module))):
            continue
        identities[node['id']] = (station.casefold(), station_path, module.casefold())
        indexed[station_path, module.casefold()].append(node)

    grouped = set()
    for _, node in owners:
        if not _CP343.search(node['name']) or node['id'] not in identities:
            continue
        station, station_path, module = identities[node['id']]
        cpu = mounted[station, module]
        if len(cpu) != 1:
            continue
        targets = indexed[station_path, cpu[0]]
        if len(targets) == 1:
            node['kind'] = 'module'
            targets[0]['children'].append(node)
            grouped.add(node['id'])

    duplicates = Counter(node['name'] for _, node in owners if node['id'] not in grouped)
    for row, node in owners:
        if duplicates[node['name']] > 1 and row.get('StationName') and node['id'] not in grouped:
            node['name'] = f"{row['StationName']} · {node['name']}"
            node['preview']['title'] = node['name']
    return [node for _, node in owners if node['id'] not in grouped]


def _program_nodes(prior, prefix, raws, hardware,*,defer_tables=False):
    programs = _program_rows(prior)
    blocks, block_owners = defaultdict(list), {}
    for raw in raws:
        program = raw['software_id']
        controller = raw['owner'] or 'unresolved_' + program
        key = (controller, program)
        source = f"source/controllers/{controller}/programs/{program}/blocks/{raw['name']}.awl"
        member = prior['members'].get(path_key(raw['path']))
        if (path_key(raw['path']) != path_key(prior['output'] / source) or member is None
                or member['sha256'] != raw['sha256'] or member['bytes'] != raw['size']):
            continue
        block_owners[source.casefold()] = key
        blocks[key].append(raw)
        # Older receipts can have block status without a usable program inventory.
        programs.setdefault(key, {'ControllerId': raw['owner'], 'ProgramInstanceId': program,
                                  'ProgramName': raw['metadata']['program']})
    unavailable = _unavailable_blocks(prior, programs)
    programs = {key: row for key, row in programs.items() if key in blocks or key in unavailable}
    if not programs:
        return []
    asc_tables, fallback_owners = {}, {}
    for key, row in programs.items():
        try:
            relative = _program_symbol_relative(prior, key, row)
            if path_key(prior['output'] / relative) not in prior['members']:
                continue
            data = _member_bytes(prior, relative)
            rows = _asc_rows(data)
        except InterruptedError:
            raise
        except (OSError, ValueError, KeyError, TypeError):
            continue
        asc_tables[key] = (relative, bool(data), rows)
        if not rows:
            fallback_owners[relative.casefold()] = key
    fallback = _scoped_derived_rows(prior, DERIVED_SYMBOLS, fallback_owners)
    tables = defaultdict(list) if defer_tables else _derived_tables(prior, prefix, block_owners, {})
    controllers = defaultdict(list)
    for key, row in programs.items():
        controller, program = key
        name = row.get('ProgramName') or program
        children = tables[key]
        relative, nonempty, asc_rows = asc_tables.get(key, ('', False, []))
        derived_rows = fallback[key]
        symbols = _block_symbols(asc_rows or derived_rows)
        symbol_artifact = DERIVED_SYMBOLS if derived_rows else relative if asc_rows or not nonempty else ''
        if defer_tables:
            from .raw_lazy import lazy_program_tables
            children = lazy_program_tables(prior, prefix, key, has_sources=key in blocks,
                                           symbol_artifact=symbol_artifact)
        elif derived_rows:
            identifier = f'{prefix}:program:{controller}:{program}:SYMBOLS_PARSED.csv'
            children.append(_table(identifier, 'Таблица символов', symbol_artifact, _SYMBOLS, derived_rows))
        elif symbol_artifact:
            identifier = f'{prefix}:program:{controller}:{program}:symbols'
            children.insert(0, _table(identifier, 'Таблица символов', symbol_artifact, _SYMBOLS, asc_rows))

        # Labels belong to the projection. Keep the catalog's file records and
        # their identity/pin fields independent of the symbol table.
        leaves, exported = [], set()
        for raw in blocks[key]:
            check_cancelled()
            address = _block_address(raw['name'])
            exported.add(address)
            if address in symbols:
                raw = dict(raw, metadata={**raw['metadata'], **symbols[address]})
            leaves.append(_node(raw['id'], block_title(raw), 'block', raw=raw))
        for address, status_row in unavailable[key].items():
            check_cancelled()
            if address not in exported:
                leaves.append(_unavailable_block(prior['job_id'], key, address, status_row, symbols.get(address, {})))
        children.extend(sorted(leaves, key=lambda block: block['name'].casefold()))
        program_node = _node(f'{prefix}:program:{controller}:{program}', name, 'program',
                             fields=_fields(row, _PROGRAM_FIELDS), children=children)
        controllers[controller].append((row, program_node))

    unassigned, owners = [], []
    for controller, records in controllers.items():
        row = records[0][0]
        children = [node for _, node in records]
        if not row.get('ControllerId'):
            unassigned.extend(children)
            continue
        name = row.get('ControllerDisplay') or row.get('ModuleName') or controller
        drive = any(_DRIVE.search(' '.join((name, item.get('ProgramName') or '', item.get('OrderNumber') or '')))
                    for item, _ in records)
        node = _node(f'{prefix}:controller:{controller}', name, 'drive' if drive else 'controller',
                     fields=_fields(row, _OWNER_FIELDS), children=children)
        owners.append((row, node))
    roots = _group_cp_programs(owners, hardware)
    if unassigned:
        roots.append(_node(f'{prefix}:controller:unassigned', 'Контроллер не определён', 'group',
                           children=unassigned))
    return roots


def _records(doc, key):
    value = doc.get(key)
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _hardware_object(prefix, row, kind, children=()):
    identity = f"{row.get('domain', '')}:{row.get('type', '')}:{row.get('id', '')}"
    name = row.get('name') or row.get('kind') or identity
    fields = _fields(row, _HW_FIELDS)
    parameters = row.get('parameters')
    if isinstance(parameters, dict):
        fields.extend((key, str(value['value'])) for key, value in parameters.items()
                      if isinstance(value, dict) and 'value' in value)
    return _node(f'{prefix}:{identity}', name, kind, fields=fields, children=children)


def _object_key(row):
    return row.get('type'), row.get('id')


def _parent_key(row):
    return row.get('unit_type'), row.get('unit_id')


def _mounted_hardware(doc, prefix):
    stations, mounts, interfaces = [], defaultdict(list), defaultdict(set)
    for station_group in _records(doc, 'station_hardware'):
        station = station_group.get('station')
        if not isinstance(station, dict):
            continue
        station_key = _object_key(station)
        racks = []
        for rack_group in _records(station_group, 'racks'):
            rack = rack_group.get('rack')
            if not isinstance(rack, dict):
                continue
            modules = []
            for module in _records(rack_group, 'modules'):
                check_cancelled()
                submodules = _records(module, 'submodules')
                module_key = _object_key(module)
                for item in submodules:
                    interfaces[_object_key(item)].add(module_key)
                kind = 'controller' if _CPU.search(module.get('name') or '') or module.get('parameters') else 'module'
                node = _hardware_object(prefix, module, kind,
                                        [_hardware_object(prefix, item, 'module') for item in submodules])
                modules.append(node)
                mounts[module_key].append((node, station_key))
            node = _hardware_object(prefix, rack, 'rack', modules)
            racks.append(node)
            mounts[_object_key(rack)].append((node, station_key))
        node = _hardware_object(prefix, station, 'station', racks)
        stations.append(node)
        mounts[station_key].append((node, station_key))
    return stations, {key: items[0] for key, items in mounts.items() if len(items) == 1}, interfaces


def _exact_relations(doc):
    outgoing, incoming = defaultdict(set), defaultdict(set)
    for row in _records(doc, 'relations'):
        source, target, kind = row.get('source'), row.get('target'), row.get('relation_id')
        if (row.get('resolution') != 'EXACT' or not isinstance(source, list) or not isinstance(target, list)
                or len(source) != 2 or len(target) != 2 or not all(type(part) is int for part in (*source, *target, kind))):
            continue
        outgoing[kind, tuple(source)].add(tuple(target))
        incoming[kind, tuple(target)].add(tuple(source))
    return outgoing, incoming


def _network_owner(system, relations, mounts, interfaces):
    _, station_forward, station_reverse, master_forward, master_reverse, _ = _NETWORK_RELATIONS[system['kind']]
    system_key, station_key = _object_key(system), _parent_key(system)
    station = mounts.get(station_key)
    if (station is None or station[0]['kind'] != 'station'
            or relations[station_reverse, system_key] != {station_key}
            or system_key not in relations[station_forward, station_key]):
        station = None
    owners = set()
    for interface in relations[master_forward, system_key]:
        if system_key not in relations[master_reverse, interface] or len(interfaces[interface]) != 1:
            continue
        owner = next(iter(interfaces[interface]))
        if owner in mounts and mounts[owner][1] == station_key:
            owners.add(owner)
    if len(owners) == 1:
        node = mounts[next(iter(owners))][0]
        return node, node['kind']
    return (station[0], 'station') if station is not None else (None, None)


def _network_memberships(doc, systems, objects, relations):
    memberships = defaultdict(set)
    for member in _records(doc, 'device_memberships'):
        device, system = member.get('device'), member.get('system')
        if (member.get('resolution') == 'EXACT' and isinstance(device, list) and len(device) == 2
                and isinstance(system, list) and len(system) == 2 and all(type(part) is int for part in (*device, *system))):
            row = objects.get(tuple(device))
            if (row is not None and row.get('kind') in _DEVICE_PROTOCOL and row.get('domain') == member.get('domain')
                    and tuple(system) in systems
                    and _DEVICE_PROTOCOL[row['kind']] == _NETWORK_RELATIONS[systems[tuple(system)]['kind']][0]):
                memberships[tuple(device)].add(tuple(system))
    for key, system in systems.items():
        member_relation = _NETWORK_RELATIONS[system['kind']][-1]
        for device in relations[member_relation, key]:
            row = objects.get(device)
            if (row is not None and _parent_key(row) == key and row.get('kind') in
                    ('HARDWARE_OBJECT', 'NETWORK_OBJECT', 'RELATED_PROJECT_OBJECT', *_DEVICE_PROTOCOL)):
                memberships[device].add(key)
    result = defaultdict(list)
    for device, parents in memberships.items():
        if len(parents) == 1:
            result[next(iter(parents))].append(objects[device])
    return result


def _cp_owner(row, mounts, outgoing, incoming):
    key, rack_key = _object_key(row), _parent_key(row)
    rack = mounts.get(rack_key)
    stations = incoming[1315838, key]
    if rack is not None and rack[0]['kind'] == 'rack' and key in outgoing[1315826, rack_key]:
        if not stations or stations == {rack[1]}:
            return rack[0]
        return None
    if len(stations) == 1:
        station = mounts.get(next(iter(stations)))
        if station is not None and station[0]['kind'] == 'station':
            return station[0]
    return None


def _device_node(prefix, row):
    kind = 'drive' if _DRIVE.search(' '.join(str(row.get(key) or '') for key in
                                              ('name', 'catalog_order_number'))) else 'device'
    node = _hardware_object(prefix, row, kind)
    node['preview']['fields'].extend(_fields(row, (('address', 'Адрес'), ('bus_address', 'Адрес шины'),
                                                  ('ip_address', 'IP'), ('pn_name', 'Имя PROFINET'),
                                                  ('order_number', 'Заказной номер'))))
    return node


def _hardware_nodes(prior, prefix):
    doc = _document(prior, HARDWARE, 'factory-classic-hardware-v1', 'SAVED_OFFLINE_METADATA')
    hardware_prefix = f'{prefix}:hw'
    stations, mounts, interfaces = _mounted_hardware(doc, hardware_prefix)
    outgoing, incoming = _exact_relations(doc)
    object_rows = _records(doc, 'objects')
    counts = Counter(map(_object_key, object_rows))
    objects = {_object_key(row): row for row in object_rows if counts[_object_key(row)] == 1}
    systems = [row for row in _records(doc, 'network_systems') if row.get('kind') in _NETWORK_RELATIONS]
    system_counts = Counter(map(_object_key, systems))
    unique_systems = {_object_key(row): row for row in systems if system_counts[_object_key(row)] == 1}
    members = _network_memberships(doc, unique_systems, objects, outgoing)
    topology_nodes, topology_edges, edge_kinds = {}, [], []
    networks, memberships, unassigned, unlinked_devices = [], [], [], []

    def graph_node(node, role, protocol=None):
        value = {'id': node['id'], 'label': node['name'], 'role': role}
        if protocol:
            value['protocol'] = protocol
        if node['kind'] == 'drive':
            value['device_kind'] = 'drive'
        if role == 'device':
            fields = dict(node['preview']['fields'])
            engineering = {'address': fields.get('IP') or fields.get('Адрес шины') or fields.get('Адрес'),
                           'mlfb': fields.get('Артикул') or fields.get('Заказной номер')}
            value.update((key, detail) for key, detail in engineering.items() if detail)
        topology_nodes[node['id']] = value

    def graph_edge(left, right, kind):
        topology_edges.append((left['id'], right['id']))
        edge_kinds.append(kind)

    for node, _ in mounts.values():
        if node['kind'] == 'controller':
            graph_node(node, 'controller')

    netpro_rows = []
    subnet_fields = (('ip_address', 'IP'), ('subnet_mask', 'Маска'), ('network_address', 'Адрес сети'),
                     ('default_name', 'Имя по умолчанию'))
    for index, row in enumerate(_records(doc, 'netpro_subnets')):
        if row.get('name'):
            fields = _fields(row, subnet_fields)
            netpro_rows.append(['Подсеть', row['name'], row.get('type') or '',
                                ' · '.join(f'{label}: {value}' for label, value in fields)])
            if any(row.get(key) for key, _ in subnet_fields[:-1]):
                networks.append(_node(f'{prefix}:subnet:{index}', row['name'], 'network',
                                      fields=_fields(row, (('type', 'Протокол'),)) + fields))

    linked_devices = set()
    for system in systems:
        check_cancelled()
        key = _object_key(system)
        protocol = _NETWORK_RELATIONS[system['kind']][0]
        device_rows = members[key] if key in unique_systems else []
        children = [_device_node(prefix, row) for row in device_rows]
        network = _hardware_object(prefix, system, 'network', children)
        networks.append(network)
        graph_node(network, 'system', protocol)
        owner, role = _network_owner(system, outgoing, mounts, interfaces) if key in unique_systems else (None, None)
        if owner is not None:
            owner['preview']['fields'].append(('Мастер-шина', network['name']))
            graph_node(owner, role)
            graph_edge(owner, network, 'owns')
        for device in children:
            graph_node(device, 'device', protocol)
            graph_edge(network, device, 'membership')
            memberships.append([network['name'], device['name']])
        ids = {network['id'], *(child['id'] for child in children)}
        if owner is not None:
            ids.add(owner['id'])
        pairs = [(edge, relation) for edge, relation in zip(topology_edges, edge_kinds)
                 if edge[0] in ids and edge[1] in ids]
        network['preview']['topology'] = {
            'nodes': [node for identifier, node in topology_nodes.items() if identifier in ids],
            'edges': [edge for edge, _ in pairs], 'edge_kinds': [relation for _, relation in pairs],
        }
        network['preview']['chips'] = [protocol, f'Ведомых: {len(children)}']
        linked_devices.update(map(_object_key, device_rows))

    for row in object_rows:
        key, name, kind = _object_key(row), row.get('name') or '', row.get('kind')
        if _CP343.search(name):
            mounted = mounts.get(key)
            owner = _cp_owner(row, mounts, outgoing, incoming) if key in objects else None
            node = mounted[0] if mounted is not None else _hardware_object(hardware_prefix, row, 'module')
            if owner is not None and owner['kind'] == 'rack' and (mounted is None or node in owner['children']):
                node['preview']['fields'].append(('Стойка STEP 7', owner['name']))
                cpus = [child for child in owner['children'] if child['kind'] == 'controller']
                if len(cpus) == 1:
                    if node in owner['children']:
                        owner['children'].remove(node)
                    cpus[0]['children'].append(node)
                    graph_node(node, 'module')
                    continue
            if mounted is None:
                (owner['children'] if owner is not None else unassigned).append(node)
            graph_node(node, 'module')
        elif key not in linked_devices and (kind in _DEVICE_PROTOCOL or _parent_key(row) in unique_systems
                                             and key not in interfaces and key not in mounts):
            node = _device_node(prefix, row)
            unlinked_devices.append(node)
            protocol = _DEVICE_PROTOCOL.get(kind)
            graph_node(node, 'device', protocol)

    connections = _records(doc, 'netpro_connections')
    if connections:
        for record in connections:
            detail = _fields(record, (('sdb_number', 'SDB'), ('local_id', 'Локальный ID'),
                                      ('link_id', 'ID связи'), ('source', 'Таблица')))
            netpro_rows.append(['Соединение', str(record.get('connection_number') or ''), '',
                                ' · '.join(f'{label}: {value}' for label, value in detail)])
        networks.append(_table(f'{prefix}:connections', 'Записи соединений NetPro', HARDWARE,
                               (('connection_number', 'Соединение'), ('sdb_number', 'SDB'),
                                ('local_id', 'Локальный ID'), ('link_id', 'ID связи'), ('source', 'Таблица проекта')),
                               connections))
    if unlinked_devices:
        networks.append(_node(f'{prefix}:unassigned-network', 'Участники без подтверждённой привязки',
                              'group', children=unlinked_devices))
    roots = []
    if unassigned:
        stations.append(_node(f'{prefix}:unassigned-hardware', 'Без подтверждённой привязки', 'hardware', children=unassigned))
    if stations:
        roots.append(_node(f'{prefix}:hardware', 'Аппаратная конфигурация', 'hardware', children=stations,
                           fields=[('Файл выгрузки', HARDWARE)]))
    if networks or topology_nodes or netpro_rows:
        network = _node(f'{prefix}:networks', 'Сети и шины', 'network', children=networks,
                        fields=[('Файл выгрузки', HARDWARE)], columns=['Система', 'Устройство'] if memberships else [],
                        rows=memberships)
        netpro = {'columns': ['Тип записи', 'Имя / номер', 'Протокол', 'Параметры'], 'rows': netpro_rows}
        network['preview']['topology'] = {'nodes': list(topology_nodes.values()), 'edges': topology_edges,
                                          'edge_kinds': edge_kinds, 'netpro': netpro}
        for child in networks:
            if child['preview'].get('topology'):
                child['preview']['topology']['netpro'] = netpro
        roots.append(network)
    return roots


def _stored_symbol_nodes(prior, prefix,*,table_id=None):
    doc = _document(prior, STORED_SYMBOLS, 'factory-classic-stored-symbols-v1', 'PROJECT_SYMBOL_TABLES')
    result = []
    for row in _records(doc, 'entries'):
        identifier = row.get('table_id')
        if table_id is not None and identifier!=table_id:continue
        if row.get('state') != 'EXPORTED' or not isinstance(identifier, str) or not re.fullmatch(r'[0-9]{1,10}', identifier):
            continue
        relative = f'stored_symbols/{identifier}/SYMBOLS.csv'
        if row.get('csv') != relative or not row.get('csv_sha256'):
            continue
        symbols = _csv_rows(prior, relative, (key for key, _ in _STORED), expected_hash=row['csv_sha256'])
        if symbols is not None and len(symbols) == row.get('rows'):
            fields = _fields(row, (('name', 'Имя'), ('parent_id', 'ID владельца в проекте')))
            result.append(_table(f'{prefix}:symbols:{identifier}', f'Таблица символов {identifier}',
                                 relative, _STORED, symbols, fields=fields))
    return result


def artifacts_for_prior(prior,project,raws):
    """Build exactly one already-validated historical version."""
    prefix=f"{project['id']}:{prior['job_id']}"
    children=_hardware_nodes(prior,prefix)
    programs=_program_nodes(prior,prefix,raws,children)
    if programs:children.append(_node(f'{prefix}:programs','Программы','programs',children=programs))
    symbols=_stored_symbol_nodes(prior,prefix)
    if symbols:children.append(_node(f'{prefix}:project-symbols','Таблицы символов проекта','tables',children=symbols))
    return children


def catalog_artifacts(workspace, projects, destination, raw_records):
    """Return the receipt-backed tree for each Classic project in this destination."""
    if not destination:
        return {}
    scopes = [_project_scope(project, destination) for project in projects]
    try:
        history = _latest(workspace, set(scopes) - {None}, cached=False)
    except sqlite3.Error:
        return {}
    project_raws = defaultdict(list)
    for raw in raw_records:
        metadata = raw.get('metadata') or {}
        key = (raw['project_id'], metadata.get('classic_receipt_job_id'), metadata.get('classic_receipt_sha256'))
        project_raws[key].append(raw)
    result = {}
    for project, scope in zip(projects, scopes):
        check_cancelled()
        prior = history.get(scope)
        if prior is None:
            continue
        project_id = project['id']
        prefix = f"{project_id}:{prior['job_id']}"
        raws = project_raws[project_id, prior['job_id'], prior['receipt_sha256']]
        children = _hardware_nodes(prior, prefix)
        programs = _program_nodes(prior, prefix, raws, children)
        if programs:
            children.append(_node(f'{prefix}:programs', 'Программы', 'programs', children=programs))
        project_symbols = _stored_symbol_nodes(prior, prefix)
        if project_symbols:
            children.append(_node(f'{prefix}:project-symbols', 'Таблицы символов проекта', 'tables', children=project_symbols))
        if children:
            result[project_id] = children
    return result
