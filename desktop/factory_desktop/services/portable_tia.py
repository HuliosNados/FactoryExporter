"""Receipt-bound TIA object projection from owned portable metadata only.

XML/AML bytes are checked when selected for preview. Opening a version reads
only its manifest, receipts, audit and object inventory; old paths are keys.
"""
import json
from pathlib import PurePosixPath

from coordinator.contracts import TIA_PROJECT_PROFILES, sha
from coordinator.files import canonical, within
from factory_desktop.workers.cancellation import check_cancelled
from .classic_history import _read_pinned

LIMIT = 128 * 1024 * 1024


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('В описи TIA повторяется поле JSON.')
        result[key] = value
    return result


def _relative(value):
    if (not isinstance(value, str) or not value or '\\' in value or ':' in value
            or value.startswith('/') or any(part in ('', '.', '..') or part.endswith((' ', '.'))
                or any(ord(char) < 32 for char in part) for part in value.split('/'))):
        raise ValueError('Недопустимый путь в описи TIA.')
    return value


def _size(value):
    if type(value) is not int or value < 0:
        raise ValueError('Недопустимый размер файла TIA.')
    return value


def _json(path, pin):
    value = json.loads(_read_pinned(path, pin, LIMIT).decode('utf-8-sig'), object_pairs_hook=_pairs)
    if not isinstance(value, dict):
        raise ValueError('Вместо описи TIA требуется объект JSON.')
    return value


def _context(catalog, pack, version):
    saved = catalog.get_version(version['version_id'])
    if (saved['project_pack_id'] != pack['project_pack_id'] or version['project_pack_id'] != pack['project_pack_id']
            or saved['receipt_sha256'] != version['receipt_sha256']
            or canonical(saved['locator']) != canonical(version['locator'])
            or saved['metadata'].get('receipt_reference') != version['metadata'].get('receipt_reference')
            or pack['environment'] != 'TIA_PORTAL' or version['locator'].get('kind') != 'portable_bundle'):
        raise ValueError('Выбранная версия TIA принадлежит другому проекту или каталогу.')
    locator = version['locator']
    manifest_path = within(catalog.root, locator['manifest_path'])
    manifest = _json(manifest_path, locator['manifest_sha256'])
    if manifest.get('schema') != 'factory-portable-raw-v1' or manifest.get('version_id') != version['version_id']:
        raise ValueError('Опись TIA принадлежит другой версии.')
    reference = version['metadata']['receipt_reference']
    if reference['sha256'] != version['receipt_sha256']:
        raise ValueError('Ссылка на квитанцию TIA изменилась.')
    receipt = _json(within(catalog.root, reference['path']), version['receipt_sha256'])
    if (receipt.get('schema') != 'factory-job-receipt-v2' or receipt.get('execution_kind') != 'NATIVE'
            or receipt.get('native_verified') is not True or receipt.get('audit', {}).get('verified') is not True
            or receipt.get('audit', {}).get('kind') != 'NATIVE'
            or receipt['request']['source']['format'] != 'TIA_PORTAL'
            or not str(receipt['result'].get('schema', '')).startswith('factory-tia-')):
        raise ValueError('Квитанция TIA не подтверждена.')
    expected = {}
    for ref in receipt['result']['files']:
        check_cancelled()
        original = _relative(ref['path'])
        if original in expected:
            raise ValueError('В квитанции TIA повторяется файл.')
        sha(ref['sha256']); _size(ref['bytes'])
        expected[original] = ref
    mapping = {}; stored = set(); included = []
    for ref in manifest['files']:
        check_cancelled()
        relative = _relative(ref['relative_path'])
        if ref['path'] != 'payload/' + relative or relative.casefold() in stored:
            raise ValueError('Противоречивая карта файлов переносимой версии TIA.')
        stored.add(relative.casefold())
        path = within(manifest_path.parent, ref['path'])
        sha(ref['sha256']); _size(ref['bytes'])
        if relative == 'RECEIPT.json':
            if ref.get('original_member') != 'RECEIPT.json' or ref['sha256'] != version['receipt_sha256']:
                raise ValueError('Вложенная квитанция TIA не соответствует версии.')
            data = _read_pinned(path, ref['sha256'], LIMIT)
            if len(data) != ref['bytes']:
                raise ValueError('Размер вложенной квитанции TIA изменился.')
            included.append(ref)
            continue
        original = _relative(ref['original_member'])
        source = expected.get(original)
        if original in mapping or source is None or (ref['sha256'], ref['bytes']) != (source['sha256'], source['bytes']):
            raise ValueError('Файл TIA не соответствует исходной квитанции.')
        mapping[original] = dict(ref, source=path)
    if len(included) != 1 or set(mapping) != set(expected):
        raise ValueError('Карта файлов TIA неполна или содержит чужие файлы.')
    return receipt, mapping


def _metadata(mapping, original):
    ref = mapping[original]
    data = _read_pinned(ref['source'], ref['sha256'], LIMIT)
    if len(data) != ref['bytes']:
        raise ValueError('Размер описи TIA изменился.')
    return data


def _inventory(data):
    result = {}
    for line in data.decode('utf-8-sig').splitlines():
        check_cancelled()
        if not line.strip():
            continue
        row = json.loads(line, object_pairs_hook=_pairs)
        if not isinstance(row, dict) or not isinstance(row.get('object_id'), str) or not row['object_id']:
            raise ValueError('В описи TIA отсутствует идентификатор объекта.')
        if row['object_id'] in result:
            raise ValueError('В описи TIA повторяется идентификатор объекта.')
        result[row['object_id']] = row
    return result


def _export_row(exported, objects):
    obj = objects[exported['object_id']]
    fields = ('object_id', 'parent_id', 'controller_or_hmi_id', 'program_instance_id', 'native_type', 'native_path', 'role')
    if obj.get('status') != 'EXPORTED' or any(obj.get(key) != exported.get(key) for key in fields):
        raise ValueError('Запись успешного экспорта TIA противоречит описи объектов.')
    ancestry = set(); current = obj['object_id']
    while current is not None:
        if current in ancestry or current not in objects:
            raise ValueError('Не подтверждена цепочка владельцев объекта TIA.')
        ancestry.add(current); current = objects[current].get('parent_id')
    for field, roles in (('controller_or_hmi_id', ('CONTROLLER', 'HMI')), ('program_instance_id', ('PROGRAM_INSTANCE',))):
        owner = obj.get(field)
        if owner is not None and (owner not in ancestry or objects[owner].get('role') not in roles):
            raise ValueError('Владелец объекта TIA не подтверждён его цепочкой принадлежности.')
    claims = {}
    for claim in obj['raw_exports']:
        relative = _relative(claim['relative_path'])
        if not relative.startswith('raw/') or relative in claims:
            raise ValueError('Недопустимая ссылка на RAW объекта TIA.')
        sha(claim['sha256']); _size(claim['size_bytes'])
        claims[relative] = claim
    audited = {}
    for member in exported['files']:
        relative = _relative(member['relative_path'])
        claim = claims.get(relative)
        if (relative in audited or claim is None or member.get('xml', {}).get('well_formed') is False
                or (member['sha256'], member['size_bytes']) != (claim['sha256'], claim['size_bytes'])):
            raise ValueError('Аудит TIA не подтверждает точные файлы объекта.')
        audited[relative] = member
    if not claims or set(audited) != set(claims):
        raise ValueError('Аудит TIA содержит неполный набор файлов объекта.')
    return obj, audited


def _load(catalog, pack, version):
    receipt, mapping = _context(catalog, pack, version)
    inventory_members = [key for key in mapping if key.endswith(('/RAW_AUDIT.json', '/objects.jsonl'))]
    if not inventory_members:
        # Historical minimal bundles have pinned bytes but no object inventory.
        # Keep their generic file view explicit; do not invent native ownership.
        from .pack_payloads import portable_records
        result = portable_records(catalog, pack, version)
        message = 'В пакете нет описи объектов TIA. Доступен просмотр файлов без подтверждённой привязки к устройствам.'
        result.update(inventory_status='UNAVAILABLE', warnings=[message])
        result['projects'][0].update(raw_inventory_status='UNAVAILABLE', raw_inventory_message=message)
        for raw in result['raws']:
            raw['metadata']['tia_inventory_status'] = 'UNAVAILABLE'
        return result
    request = receipt['request']; job = receipt['job_id']
    if request.get('request_id') != job or request.get('profile') not in TIA_PROJECT_PROFILES:
        raise ValueError('Опись TIA не связана с заданием выбранной квитанции.')
    base = 'state/jobs/tia_v17/' + job + '/'
    reports = receipt['result'].get('reports') or [dict(directory=base[:-1])]
    prefixes = []
    for report in reports:
        directory = _relative(report['directory'])
        if directory + '/' in prefixes or not (directory + '/').startswith(base):
            raise ValueError('Отчёт TIA относится к другому заданию.')
        prefixes.append(directory + '/')
    if any(not any(key == prefix + name for prefix in prefixes for name in ('RAW_AUDIT.json', 'objects.jsonl'))
           for key in inventory_members):
        raise ValueError('В пакете присутствует чужая опись TIA.')
    from .tia_smart import inventory_provenance
    rows = []; warnings = []; components = {}; verified_ids = set()
    for prefix in prefixes:
        check_cancelled()
        audit = json.loads(_metadata(mapping, prefix + 'RAW_AUDIT.json').decode('utf-8-sig'), object_pairs_hook=_pairs)
        objects = _inventory(_metadata(mapping, prefix + 'objects.jsonl'))
        jobs = audit.get('jobs') if isinstance(audit, dict) else None
        if (not isinstance(jobs, list) or len(jobs) != 1 or not isinstance(jobs[0], dict)
                or not isinstance(jobs[0].get('verified_successful_exports'), list)):
            warnings.append('Формат описи TIA не поддерживается. Объекты этого отчёта не показаны.')
            continue
        evidence = jobs[0]
        if evidence.get('descriptor_id') != request['source'].get('descriptor_id'):
            raise ValueError('Аудит TIA принадлежит другому исходному проекту.')
        exported_ids = set()
        for exported in evidence['verified_successful_exports']:
            check_cancelled()
            obj, members = _export_row(exported, objects)
            if obj['object_id'] in exported_ids:
                raise ValueError('В аудите TIA повторяется успешный объект.')
            exported_ids.add(obj['object_id']); verified_ids.add(obj['object_id'])
            owner_id = obj.get('controller_or_hmi_id'); native = obj['native_type']
            owner = ('Аппаратная конфигурация' if obj['role'] == 'NATIVE_HARDWARE_EXPORT' else
                     'HMI' if '.Hmi.' in native else 'PLC' if owner_id else 'Объекты проекта')
            owner_name = (objects.get(owner_id) or {}).get('name')
            if owner_name:
                owner += ' · ' + owner_name
            for relative, member in members.items():
                original = prefix + relative; ref = mapping[original]
                if (ref['sha256'], ref['bytes']) != (member['sha256'], member['size_bytes']):
                    raise ValueError('Контрольная сумма аудита TIA не совпадает с квитанцией.')
                if not ref['source'].is_file() or ref['source'].stat().st_size != ref['bytes']:
                    raise ValueError('Файл RAW TIA отсутствует или изменил размер.')
                label = obj.get('name') or obj['native_path'].rsplit('/', 1)[-1]
                name = PurePosixPath(original).name if obj['role'] == 'NATIVE_HARDWARE_EXPORT' else label
                if owner_id:
                    name += ' · ' + native.rsplit('.', 1)[-1]
                rows.append(dict(id=version['version_id'] + ':' + ref['relative_path'], project_id=pack['project_pack_id'],
                    project_name=pack['display_name'], name=name, path=str(ref['source']), owner=owner,
                    sha256=ref['sha256'], size=ref['bytes'], size_bytes=ref['bytes'], acquired=version['exported_at'][:10],
                    trust='VERIFIED', object_id=obj['object_id'], metadata=dict(evidence_status='VERIFIED',
                        tia_job_id=job, tia_member=original, controller_or_hmi_id=owner_id,
                        program_instance_id=obj.get('program_instance_id'), tia_inventory_status='VERIFIED',
                        tia_native_type=native, tia_native_path=obj.get('native_path'),
                        tia_role=obj.get('role'), tia_parent_id=obj.get('parent_id'),
                        tia_owner_name=(objects.get(owner_id) or {}).get('name') or '',
                        tia_lineage=inventory_provenance(obj,objects),
                        pack_library_root=str(catalog.root), pack_version_id=version['version_id'],
                        pack_member=ref['relative_path'], pack_original_member=original)))
        from .component_metadata import tia_component
        for obj in objects.values():
            owner = obj.get('controller_or_hmi_id')
            if owner and owner == obj['object_id']:
                component = tia_component(obj, objects, prefix + 'objects.jsonl')
                component.update(export_date=version['exported_at'], raw_count=sum(
                    raw['metadata']['controller_or_hmi_id'] == owner for raw in rows))
                components[owner] = component
    expected_ids = receipt['result'].get('verified_objects')
    if not warnings and expected_ids is not None and set(expected_ids) != verified_ids:
        raise ValueError('Состав успешных объектов TIA не совпадает с квитанцией.')
    status = 'PARTIAL' if rows and warnings else 'UNSUPPORTED' if warnings else 'VERIFIED'
    message = ' '.join(warnings)
    project = dict(id=pack['project_pack_id'], name=pack['display_name'], format='TIA_PORTAL', path='', machine='',
        components=list(components.values()), raw_count=len(rows), raw_inventory_status=status, raw_inventory_message=message)
    return dict(projects=[project], raws=rows, artifacts={}, inventory_status=status, warnings=warnings)


def load_portable_tia(catalog, pack, version):
    """Return only receipt/audit/inventory-bound objects, with owned previews."""
    try:
        return _load(catalog, pack, version)
    except InterruptedError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeError, RecursionError) as error:
        raise ValueError('Версия TIA не прошла проверку описи: ' + str(error)) from error
