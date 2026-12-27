"""Verified lazy STARTER RAW viewer styled after the Siemens STARTER project tree.

Every JSON, CSV, and XML artifact is verified against the pinned SHA-256 and
byte size from the immutable job receipt (``workspace_legacy``) or portable
manifest (``portable_bundle``) before decoding.

Tree organization mirrors Siemens STARTER:
- Project root shows an all-drives summary card and table.
- Single-DO drives (e.g. SINAMICS G120C) collapse directly to
  ``Drive -> engineering sections`` so clicking the drive opens a complete
  1-screen Drive Passport (hardware/MLFB, power ratings, motor nameplate,
  encoder/sensor/brake, limits/ramps, bus/telegram, active I/O & BICO summary).
- Multi-DO drives (e.g. SINAMICS S120 CU320) organize as
  ``Drive (overview + MLFB topology) -> Drive Object (1-screen passport) -> sections``.
- Full per-drive ``Экспертный список`` (~6,000 params) stays lazily loaded on
  click and enriched with original English STARTER descriptions from
  ``coordinator.starter_catalog``.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import OrderedDict, defaultdict
from pathlib import Path
import threading
from types import MappingProxyType

from coordinator.classic_legacy import path_key
from coordinator.client import list_status, status_sort_key
from coordinator.contracts import STARTER_PROJECT_PROFILE
from coordinator.file_identity import change_signature
from coordinator.files import read_json, shared_read, within
from coordinator.starter_catalog import (
    CAT_COMM,
    CAT_CONTROL,
    CAT_HARDWARE,
    CAT_IO_BICO,
    CAT_SAFETY,
    bico_values_equivalent,
    decode_ascii_param_array,
    describe_bico_source,
    enrich_param_description,
    format_enum_value,
    format_firmware_version,
    format_ipv4_from_indexed,
    is_readonly_param,
    is_trivial_bico_target,
    lookup_param_info,
    param_base_key,
    parse_starter_device_xml_metadata,
    starter_parse_completeness,
)
from factory_desktop.workers.cancellation import check_cancelled

_CACHE = OrderedDict()
_LOCK = threading.RLock()
_BYTES = 0
_GENERATION = 0
_MAX_ENTRIES = 24
_MAX_BYTES = 128 * 1024 * 1024
_MAX_ENTRY_BYTES = 64 * 1024 * 1024
_READ_LIMIT = 64 * 1024 * 1024

def catalog_starter_summaries(workspace, projects):
    """Project sealed STARTER receipt counts and dates into the given rows.

    Discovery skips known non-STARTER jobs before reading pinned receipts.
    The receipts list the audited RAW members for the RAW viewer to verify.
    """
    rows = [row for row in projects if row.get('format') == 'STARTER'
            or (row.get('format') == 'STEP7_CLASSIC'
                and (row.get('metadata') or {}).get('has_starter') is True)]
    if not rows:
        return
    paths = {path_key(row['path']) for row in rows if row.get('path')}
    identifiers = {key for row in rows for key in (row.get('descriptor_id'), row.get('id')) if key}
    by_path, by_id = {}, {}
    for status in list_status(workspace, limit=10000):
        check_cancelled()
        details = status.get('details') or {}
        if (status.get('sealed') is not True
                or status.get('execution_kind') != 'NATIVE'
                or details.get('tia_native_run')
                or details.get('classic_legacy_job_path')
                or details.get('classic_job_path')):
            continue
        try:
            ref = details['receipt']
            if not isinstance(ref['sha256'], str) or not ref['sha256']:
                continue
            receipt = read_json(within(workspace, ref['path']), 128 * 1024**2,
                                expected_sha256=ref['sha256'])
            if (receipt['job_id'] != status['job_id'] or receipt['audit'].get('verified') is not True
                    or receipt['request']['profile'] != STARTER_PROJECT_PROFILE):
                continue
            source = receipt['request']['source']
            path = path_key(source['path']) if source.get('path') else ''
            identifier = source.get('descriptor_id')
            if path not in paths and identifier not in identifiers:
                continue
            prefix = f"state/jobs/starter/{status['job_id']}/"
            members = set()
            for entry in receipt['result']['files']:
                check_cancelled()
                if entry['path'].startswith(prefix):
                    members.add(entry['path'])
            if prefix + 'STARTER_SUMMARY.json' not in members:
                continue
            stamp = details.get('finished_utc') or status.get('updated_utc') or ''
            rank = status_sort_key(status)
            summary = (rank, len(members), stamp, status['state'])
            # Compare by parsed completion time + deterministic tie-breaks rather than raw strings or file mtime.
            if path in paths and (path not in by_path or rank > by_path[path][0]):
                by_path[path] = summary
            if identifier in identifiers and (identifier not in by_id or rank > by_id[identifier][0]):
                by_id[identifier] = summary
        except InterruptedError:
            raise
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue

    for row in rows:
        check_cancelled()
        summary = (by_path.get(path_key(row['path'])) if row.get('path') else None)
        summary = summary or by_id.get(row.get('descriptor_id')) or by_id.get(row.get('id'))
        if summary is None:
            continue
        _, count, stamp, state = summary
        if row['format'] == 'STEP7_CLASSIC':
            row.update(starter_raw_count=count, starter_export_date=stamp, starter_raw_export_state=state)
            if row.get('raw_count'):
                continue
        row.update(raw_count=count, export_date=stamp, raw_export_state=state,
                   raw_complete=state == 'SUCCEEDED')


_REPORT_LABELS = (
    ('STARTER_SUMMARY.json', 'Сводка приводов (JSON)'),
    ('STARTER_EXPORT_STATUS.json', 'Статус выгрузки STARTER (JSON)'),
    ('TOPOLOGY.json', 'Топология MLFB (JSON)'),
    ('DRIVE_PARAMS.csv', 'Параметры приводов (CSV)'),
    ('BICO_LINKS.csv', 'BICO-связи (CSV)'),
)

_SECTION_TITLES = {
    CAT_HARDWARE: 'Оборудование и двигатель',
    CAT_CONTROL: 'Управление, пределы и рампы',
    CAT_COMM: 'Связь и телеграмма (PZD)',
    CAT_SAFETY: 'Safety Integrated',
}

# Ordered key parameters featured in the 1-screen Drive Passport table.
_PASSPORT_TABLE_ORDER: tuple[tuple[str, str], ...] = (
    ('Hardware', 'r18'),
    ('Hardware', 'p107'),
    ('Hardware', 'p201'),
    ('Hardware', 'r200'),
    ('Hardware', 'r206'),
    ('Hardware', 'r207'),
    ('Hardware', 'r208'),
    ('Hardware', 'r209'),
    ('Hardware', 'p210'),
    ('Hardware', 'p219'),
    ('Motor', 'p100'),
    ('Motor', 'p300'),
    ('Motor', 'p301'),
    ('Motor', 'p304'),
    ('Motor', 'p305'),
    ('Motor', 'p307'),
    ('Motor', 'p308'),
    ('Motor', 'p310'),
    ('Motor', 'p311'),
    ('Motor', 'p335'),
    ('Motor', 'p601'),
    ('Encoder / Brake', 'p400'),
    ('Encoder / Brake', 'p404'),
    ('Encoder / Brake', 'p408'),
    ('Encoder / Brake', 'p1215'),
    ('Control & Limits', 'p1300'),
    ('Control & Limits', 'p1080'),
    ('Control & Limits', 'p1082'),
    ('Control & Limits', 'p640'),
    ('Control & Limits', 'p1520'),
    ('Control & Limits', 'p1521'),
    ('Control & Limits', 'p1120'),
    ('Control & Limits', 'p1121'),
    ('Control & Limits', 'p1135'),
    ('Communication', 'p918'),
    ('Communication', 'p922'),
    ('Communication', 'p2000'),
    ('Communication', 'p2040'),
    ('Safety', 'p9601'),
    ('Safety', 'p9501'),
)


def clear_cache() -> None:
    """Evict cached decoded STARTER tables and XML trees."""
    global _BYTES, _GENERATION
    with _LOCK:
        _CACHE.clear()
        _BYTES = 0
        _GENERATION += 1


def _strip_starter_prefix(relative_path: str) -> str:
    """Normalize a receipt or portable relative path to a job-local member name."""
    norm = str(relative_path or '').replace('\\', '/').lstrip('/')
    if norm.startswith('state/jobs/starter/'):
        parts = norm.split('/', 4)
        if len(parts) == 5:
            return parts[4]
    return norm


def _read_verified_bytes(ref: dict) -> bytes:
    """Read a receipt-pinned STARTER member and verify exact byte size + SHA-256."""
    check_cancelled()
    path = Path(ref['source'])
    expected_bytes = ref['bytes']
    expected_sha = ref['sha256']
    if type(expected_bytes) is not int or not 0 <= expected_bytes <= _READ_LIMIT:
        raise ValueError(f'Размер файла STARTER выходит за предел 64 МиБ: {path.name}')
    with shared_read(path) as stream:
        data = stream.read(_READ_LIMIT + 1)
    if len(data) != expected_bytes or hashlib.sha256(data).hexdigest() != expected_sha:
        raise ValueError(f'Файл STARTER изменился после выгрузки: {path.name}')
    return data


def _read_verified_json(ref: dict) -> dict:
    """Decode a verified STARTER JSON document using strict UTF-8 decoding."""
    data = _read_verified_bytes(ref)
    doc = json.loads(data.decode('utf-8-sig'))
    if not isinstance(doc, dict):
        raise ValueError('Ожидался JSON-объект STARTER.')
    return doc


def _read_verified_csv(ref: dict) -> tuple[list[str], list[dict]]:
    """Decode a verified STARTER CSV artifact into headers and row dictionaries."""
    data = _read_verified_bytes(ref)
    text = data.decode('utf-8-sig')
    reader = csv.DictReader(io.StringIO(text, newline=''))
    fieldnames = list(reader.fieldnames or ())
    rows = []
    for row in reader:
        check_cancelled()
        rows.append(row)
    return fieldnames, rows


def _estimate_bytes(obj) -> int:
    """Estimate memory footprint of cached STARTER tables without JSON serialization.

    Handles tuple-keyed dictionaries and deduplicates shared row dicts (e.g.
    ``all_params`` and ``params_by_do`` referencing the same normalized records).
    """
    seen: set[int] = set()
    total = 0
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, (str, bytes, bytearray)):
            total += len(cur) + 32
            continue
        if cur is None or isinstance(cur, (bool, int, float)):
            total += 24
            continue
        oid = id(cur)
        if oid in seen:
            continue
        seen.add(oid)
        if isinstance(cur, dict):
            total += 64 + 16 * len(cur)
            for k, v in cur.items():
                stack.append(k)
                stack.append(v)
        elif isinstance(cur, (list, tuple)):
            total += 48 + 8 * len(cur)
            stack.extend(cur)
        else:
            total += 64
    return total


def _cached(key, build):
    """Store decoded STARTER component payloads in a bounded in-memory LRU cache."""
    global _BYTES
    check_cancelled()
    if any(sig[2] is None for sig in key[-1]):
        value = build()
        check_cancelled()
        return value
    with _LOCK:
        generation = _GENERATION
        if key in _CACHE:
            value, size = _CACHE.pop(key)
            _CACHE[key] = (value, size)
            return value
    value = build()
    check_cancelled()
    size = _estimate_bytes(value)
    if size <= _MAX_ENTRY_BYTES:
        with _LOCK:
            if generation != _GENERATION:
                return value
            old = _CACHE.pop(key, None)
            if old:
                _BYTES -= old[1]
            _CACHE[key] = (value, size)
            _BYTES += size
            while len(_CACHE) > _MAX_ENTRIES or _BYTES > _MAX_BYTES:
                _, (_, removed) = _CACHE.popitem(last=False)
                _BYTES -= removed
    return value


def _member_signature(ctx: dict, member: str) -> tuple:
    """Build a cache invalidation key for one pinned STARTER member."""
    ref = ctx['members'].get(member)
    if ref is None:
        return (member, None, None)
    return (member, ref['sha256'], change_signature(Path(ref['source'])))


def _extract_device_xml_headers(members: dict, summary: dict) -> dict[str, dict]:
    """Read tiny ``XML_<Device>.xml`` headers (~1 KB each) for model/bus address display.

    Works seamlessly for older exports whose ``STARTER_SUMMARY.json`` did not yet
    store ``output_type_name`` / ``bus_address``.
    """
    headers: dict[str, dict] = {}
    for dev in summary.get('devices') or ():
        if dev.get('xml_directory_found') is False:
            continue
        dev_name = str(dev.get('name') or '')
        dev_folder = str(dev.get('folder') or '')
        info = {
            'output_type_name': str(dev.get('output_type_name') or ''),
            'package': str(dev.get('package') or ''),
            'bus_address': str(dev.get('bus_address') or ''),
            'type_name': str(dev.get('type_name') or ''),
            'external_type_name': str(dev.get('external_type_name') or ''),
        }
        if not info['output_type_name'] or not info['bus_address']:
            prefix = f'xml/{dev_folder}/' if dev_folder else 'xml/'
            for logical, ref in members.items():
                if not logical.startswith(prefix):
                    continue
                fname = Path(logical).name.lower()
                if fname.startswith('xml_') and fname.endswith('.xml') and ref['bytes'] <= 65536:
                    try:
                        parsed = parse_starter_device_xml_metadata(_read_verified_bytes(ref))
                    except (OSError, ValueError):
                        parsed = {}
                    for key in ('output_type_name', 'package', 'bus_address', 'type_name'):
                        if parsed.get(key) and not info.get(key):
                            info[key] = parsed[key]
                    break
        headers[dev_name] = info
    return headers


def starter_context(workspace, pack, version, projects=(), library_root=None) -> tuple[dict, dict]:
    """Resolve and cache verified STARTER member paths for a selected version.

    Works identically for both ``workspace_legacy`` receipts and
    ``portable_bundle`` packages, returning ``(project_record, starter_ctx)``.
    """
    from .pack_payloads import resolve_payloads
    from .pack_workspace import cached_version

    portable = version['locator'].get('kind') == 'portable_bundle'
    if library_root is None:
        raise ValueError('Выберите папку библиотеки этой версии STARTER.')
    if version.get('project_pack_id', pack['project_pack_id']) != pack['project_pack_id']:
        raise ValueError('Версия принадлежит другому проекту.')

    def build(catalog, selected, files):
        members = {}
        ordered_members = []
        source_meta = (selected.get('metadata') or {}).get('legacy_source') or {}
        for ref in resolve_payloads(catalog, selected, workspace, files=files):
            check_cancelled()
            rel = ref.get('relative_path') or ''
            if rel == 'RECEIPT.json':
                continue
            logical = _strip_starter_prefix(rel)
            entry = MappingProxyType({
                'logical': logical,
                'relative_path': rel,
                'original_member': ref.get('original_member', rel),
                'source': str(ref['source']),
                'sha256': ref['sha256'],
                'bytes': ref['bytes'],
            })
            members[logical] = entry
            ordered_members.append(logical)
        summary_ref = members.get('STARTER_SUMMARY.json')
        if summary_ref is None:
            raise ValueError('В сохранённой версии STARTER отсутствует STARTER_SUMMARY.json.')
        summary = _read_verified_json(summary_ref)
        coverage = starter_parse_completeness(summary)
        if selected.get('completeness') == 'PARTIAL' and coverage != 'FAILED':
            coverage = 'PARTIAL'
        device_headers = _extract_device_xml_headers(members, summary)
        return MappingProxyType({
            'portable': portable,
            'library_root': str(catalog.root),
            'version_id': selected['version_id'],
            'receipt_sha256': selected['receipt_sha256'],
            'exported_at': selected.get('exported_at', ''),
            'source_path': str(source_meta.get('path') or ''),
            'starter_version': str(source_meta.get('exact_version') or 'STARTER'),
            'members': MappingProxyType(members),
            'ordered_members': tuple(ordered_members),
            'summary': summary,
            'parse_completeness': coverage,
            'device_headers': MappingProxyType(device_headers),
        })

    ctx = cached_version(library_root, workspace, version['version_id'], 'starter', build, selected=version)
    matched = [
        p for p in projects
        if ctx['source_path'] and path_key(p.get('path', '')) == path_key(ctx['source_path'])
        and p.get('format') == 'STARTER'
    ]
    project = dict(matched[0]) if len(matched) == 1 else {
        'id': pack['project_pack_id'],
        'name': pack['display_name'],
        'path': ctx['source_path'],
        'format': 'STARTER',
        'version': ctx['starter_version'],
        'machine': '',
        'metadata': {},
    }
    return project, ctx


def _raw_record(project: dict, ctx: dict, member: str, owner: str, title: str) -> dict:
    """Create a RAW leaf record annotated for pinned SHA-256 preview and checks."""
    ref = ctx['members'][member]
    if ctx['portable']:
        meta = {
            'pack_library_root': ctx['library_root'],
            'pack_version_id': ctx['version_id'],
            'pack_member': ref['relative_path'],
            'pack_original_member': ref['original_member'],
            'starter_member': member,
            'evidence_status': 'VERIFIED',
        }
    else:
        meta = {
            'legacy_library_root': ctx['library_root'],
            'legacy_version_id': ctx['version_id'],
            'legacy_member': ref['relative_path'],
            'starter_member': member,
            'evidence_status': 'VERIFIED',
        }
    meta['starter_parse_completeness'] = ctx['parse_completeness']
    return {
        'id': f"{ctx['version_id']}:{member}",
        'project_id': project['id'],
        'project_name': project['name'],
        'name': title,
        'path': ref['source'],
        'owner': owner,
        'sha256': ref['sha256'],
        'size': ref['bytes'],
        'size_bytes': ref['bytes'],
        'acquired': str(ctx['exported_at'])[:10],
        'trust': 'VERIFIED',
        'metadata': meta,
    }


def _lazy_node(kind: str, identifier: str, name: str, *, children=None, lazy=None, lazy_preview=None, preview=None) -> dict:
    """Create a tree node compatible with RawBrowser."""
    node = {
        'id': identifier,
        'name': name,
        'kind': kind,
        'children': list(children or ()),
        'preview': preview or {'title': name},
    }
    if lazy:
        node['lazy'] = lazy
    if lazy_preview:
        node['lazy_preview'] = lazy_preview
    return node


def _do_tabs(dev_name: str, do_name: str, dcc_count: int) -> list[tuple[str, dict]]:
    """Describe deferred views for one DO using the existing STARTER loader specs."""
    scope = {'device': dev_name, 'do': do_name}
    tabs = [
        ('Паспорт', {**scope, 'kind': 'starter_do_passport'}),
        ('Железо и мотор', {**scope, 'kind': 'starter_section', 'category': CAT_HARDWARE}),
        ('Управление и рампы', {**scope, 'kind': 'starter_section', 'category': CAT_CONTROL}),
        ('Клеммы I/O и BICO', {**scope, 'kind': 'starter_do_bico'}),
        ('Связь PZD', {**scope, 'kind': 'starter_section', 'category': CAT_COMM}),
        ('Изменённые p*', {**scope, 'kind': 'starter_do_changed'}),
    ]
    if dcc_count:
        tabs.append((f'DCC-схемы ({dcc_count})', {**scope, 'kind': 'starter_device_dcc'}))
    tabs.append(('Экспертный список', {**scope, 'kind': 'starter_do_expert'}))
    return tabs


def _root_nodes(prefix: str, ctx: dict, project: dict) -> list[dict]:
    """Build the STARTER project tree with per-DO tabs and verified source links."""
    summary = ctx['summary']
    headers = ctx['device_headers']
    devices = summary.get('devices') or []
    dcc_by_dev: dict[str, list[dict]] = defaultdict(list)
    for unit in summary.get('dcc_units') or ():
        dcc_by_dev[str(unit.get('device') or '')].append(unit)

    roots = []
    for index, dev in enumerate(devices):
        if dev.get('xml_directory_found') is False:
            continue
        dev_name = str(dev.get('name') or dev.get('folder') or f'Drive_{index + 1}')
        dos = [str(x) for x in (dev.get('drive_objects') or ()) if str(x).strip()] or ['Control_Unit']
        dev_dcc = len(dcc_by_dev.get(dev_name, ()))
        hinfo = headers.get(dev_name) or {}
        model_tag = hinfo.get('output_type_name') or dev.get('external_type_name') or dev.get('type_name') or ''
        bus = hinfo.get('bus_address') or ''
        context = [part for part in (model_tag, f'Bus {bus}' if bus else '') if part]
        folder = str(dev.get('folder') or '')
        xml_members = sorted(
            member for member in ctx['members']
            if folder and member.startswith(f'xml/{folder}/') and member.lower().endswith('.xml')
            and Path(member).name.lower().startswith('xml_')
        )
        source = _raw_record(project, ctx, xml_members[0], dev_name, dev_name) if len(xml_members) == 1 else None

        def do_source(do_name):
            """Resolve the verified original, falling back to an unambiguous per-DO parameter XML."""
            if source or not folder:
                return source
            candidates = [member for member in ctx['members']
                          if member.startswith(f'xml/{folder}/') and
                          member.casefold().endswith(f'/{do_name.casefold()}/isymbol.xml')]
            if len(candidates) == 1:
                return _raw_record(project, ctx, candidates[0], dev_name, do_name)
            return None

        identity = {'name': dev_name, 'bus_address': bus, 'model': model_tag}

        if len(dos) == 1:
            tabs = _do_tabs(dev_name, dos[0], dev_dcc)
            node = _lazy_node(
                'drive', f'{prefix}:drive:{index}:{dev_name}', dev_name,
                lazy_preview=tabs[0][1],
                preview={'title': dev_name, 'chips': context},
            )
            node['tabs'] = tabs
            source = do_source(dos[0])
        else:
            do_nodes = []
            for do_idx, do_name in enumerate(dos):
                count = sum(1 for unit in dcc_by_dev[dev_name]
                            if unit.get('assigned_do') in (None, '', do_name))
                tabs = _do_tabs(dev_name, do_name, count)
                do_nodes.append(dict(_lazy_node(
                    'drive', f'{prefix}:drive:{index}:{dev_name}:do:{do_idx}:{do_name}',
                    do_name, lazy_preview=tabs[0][1],
                    preview={'title': f'{dev_name} / {do_name}', 'chips': context},
                ), tabs=tabs, source_raw=do_source(do_name)))
            node = _lazy_node(
                'drive', f'{prefix}:drive:{index}:{dev_name}', dev_name, children=do_nodes,
                lazy_preview={'kind': 'starter_device_overview', 'device': dev_name},
                preview={'title': dev_name, 'chips': context},
            )
            if dev_dcc:
                node['tabs'] = [
                    ('Обзор', node['lazy_preview']),
                    (f'DCC-схемы ({dev_dcc})', {'kind': 'starter_device_dcc', 'device': dev_name}),
                ]
        roots.append(dict(node, drive_identity=identity, source_raw=source))

    topo_count = int(summary.get('topology_components_total') or 0)
    if topo_count > 0:
        roots.append(_lazy_node(
            'drive', f'{prefix}:topology', f'Топология MLFB ({topo_count})',
            lazy_preview={'kind': 'starter_topology'},
        ))

    roots.append(_lazy_node(
        'drive', f'{prefix}:files', 'Исходные файлы и XML',
        lazy={'kind': 'starter_files'},
    ))
    return roots


def _project_overview_fields(ctx: dict) -> tuple[list[tuple[str, str]], list[str], list[list[str]]]:
    """Build project-level overview fields and the all-drives summary table."""
    summary = ctx['summary']
    headers = ctx['device_headers']
    devices = summary.get('devices') or []
    fields = [
        ('Полнота разбора XML', {
            'COMPLETE': 'Полный', 'PARTIAL': 'Частичный',
            'FAILED': 'Ошибка', 'UNKNOWN': 'Неизвестна',
        }[ctx['parse_completeness']]),
        ('Устройств (приводов)', str(summary.get('devices_total', len(devices)))),
        ('Приводных объектов (DO)', str(summary.get('drive_objects_total', 0))),
        ('DCC-схем', str(summary.get('dcc_units_total', 0))),
        ('Компонентов топологии MLFB', str(summary.get('topology_components_total', 0))),
        ('Файлов в проверенной квитанции', str(len(ctx['ordered_members']))),
    ]
    if 'parse_errors' in summary:
        errors = summary['parse_errors']
        fields.append(('Проблем при разборе XML', str(len(errors))))
        if errors:
            details = '\n'.join(f'{issue["relative_path"]} · {issue["message"]}' for issue in errors[:3])
            fields.append(('Разбор XML', details))
    columns = ['Привод', 'Семейство / модель', 'Адрес шины', 'DO', 'Параметров', 'XML']
    rows = []
    for dev in devices:
        dev_name = str(dev.get('name') or '')
        h = headers.get(dev_name) or {}
        model = h.get('output_type_name') or dev.get('external_type_name') or dev.get('type_name') or '—'
        bus = h.get('bus_address') or '—'
        rows.append([
            dev_name,
            model,
            bus,
            str(dev.get('drive_object_count', 0)),
            str(dev.get('parameters_total', 0)),
            str(dev.get('xml_files', 0)),
        ])
    return fields, columns, rows


def _build_files_branch(project: dict, ctx: dict, prefix: str) -> tuple[list[dict], list[dict]]:
    """Build verified report + XML file nodes and collect all RAW records."""
    raws = []
    report_children = []
    for member, label in _REPORT_LABELS:
        if member not in ctx['members']:
            continue
        raw = _raw_record(project, ctx, member, 'Отчёты STARTER', label)
        raws.append(raw)
        report_children.append({
            'id': raw['id'],
            'name': label,
            'kind': 'block',
            'children': [],
            'preview': raw,
        })

    xml_groups = defaultdict(lambda: defaultdict(list))
    for member in sorted(ctx['ordered_members']):
        if not member.startswith('xml/'):
            continue
        rel_xml = member[4:]
        parts = rel_xml.split('/')
        dev_folder = parts[0] if len(parts) >= 2 else 'XML'
        do_folder = parts[1] if len(parts) >= 3 else ''
        file_name = parts[-1]
        owner = f'STARTER XML · {dev_folder}' + (f' / {do_folder}' if do_folder else '')
        raw = _raw_record(project, ctx, member, owner, file_name)
        raws.append(raw)
        xml_groups[dev_folder][do_folder].append({
            'id': raw['id'],
            'name': file_name,
            'kind': 'block',
            'children': [],
            'preview': raw,
        })

    xml_children = []
    for dev_folder in sorted(xml_groups):
        sub_nodes = []
        for do_folder in sorted(xml_groups[dev_folder]):
            leaf_nodes = xml_groups[dev_folder][do_folder]
            if do_folder:
                sub_nodes.append({
                    'id': f'{prefix}:xml:{dev_folder}:{do_folder}',
                    'name': do_folder,
                    'kind': 'drive',
                    'children': leaf_nodes,
                    'preview': {
                        'title': f'{dev_folder} / {do_folder}',
                        'fields': [
                            ('Устройство', dev_folder),
                            ('Приводной объект / раздел', do_folder),
                            ('XML-файлов', str(len(leaf_nodes))),
                        ],
                    },
                })
            else:
                sub_nodes.extend(leaf_nodes)
        total_xml = sum(len(v) for v in xml_groups[dev_folder].values())
        xml_children.append({
            'id': f'{prefix}:xml:{dev_folder}',
            'name': dev_folder,
            'kind': 'drive',
            'children': sub_nodes,
            'preview': {
                'title': dev_folder,
                'fields': [('Каталог XML', dev_folder), ('Файлов', str(total_xml))],
            },
        })

    children = []
    if report_children:
        children.append({
            'id': f'{prefix}:reports',
            'name': 'Отчёты STARTER',
            'kind': 'drive',
            'children': report_children,
            'preview': {
                'title': 'Отчёты STARTER',
                'fields': [('Файлов отчётов', str(len(report_children)))],
                'message': 'Выберите файл для просмотра исходных данных и проверки SHA-256.',
            },
        })
    if xml_children:
        xml_total = sum(len(v) for dev in xml_groups.values() for v in dev.values())
        children.append({
            'id': f'{prefix}:xml_root',
            'name': f'Исходные XML ({xml_total})',
            'kind': 'drive',
            'children': xml_children,
            'preview': {
                'title': 'Исходные XML выгрузки STARTER',
                'fields': [('Устройств в XML', str(len(xml_children))), ('Всего XML-файлов', str(xml_total))],
                'message': 'Раскройте устройство и приводной объект для просмотра XML и проверки SHA-256.',
            },
        })
    return children, raws


def open_lazy_starter_version(workspace, pack, version, projects, library_root=None) -> dict:
    """Open a STARTER version lazily, verifying only summary + tiny XML headers upfront."""
    project, ctx = starter_context(workspace, pack, version, projects, library_root)
    prefix = f"{project['id']}:{version['version_id']}"
    overview_fields, overview_cols, overview_rows = _project_overview_fields(ctx)
    project.update(
        _raw_deferred=True,
        raw_count=len(ctx['ordered_members']),
        _starter_overview_fields=overview_fields,
        _starter_overview_columns=overview_cols,
        _starter_overview_rows=overview_rows,
    )
    return {
        'projects': [project],
        'raws': [],
        'artifacts': {project['id']: _root_nodes(prefix, ctx, project)},
        'deferred': True,
    }


def load_full_starter_version(workspace, pack, version, projects, library_root=None) -> dict:
    """Load a complete STARTER RAW snapshot (used by version comparison and index jump)."""
    project, ctx = starter_context(workspace, pack, version, projects, library_root)
    prefix = f"{project['id']}:{version['version_id']}"
    file_children, raws = _build_files_branch(project, ctx, prefix)
    roots = _root_nodes(prefix, ctx, project)
    for node in roots:
        if node.get('lazy', {}).get('kind') == 'starter_files':
            node.pop('lazy', None)
            node['children'] = file_children
            break
    project['raw_count'] = len(raws)
    return {
        'projects': [project],
        'raws': raws,
        'artifacts': {project['id']: roots},
    }


def _normalize_param_row(raw: dict) -> dict:
    """Enrich one ``DRIVE_PARAMS.csv`` row with catalog English name, unit, category, and clean Changed flag."""
    param = str(raw.get('Parameter') or '').strip()
    idx_raw = str(raw.get('Index') or '0').strip()
    idx = int(idx_raw) if idx_raw.isdigit() else 0
    val_raw = str(raw.get('Value') or '').strip()
    def_raw = str(raw.get('DefaultValue') or '').strip()
    xml_raw = str(raw.get('RawXmlValue') or '').strip()
    name, unit = enrich_param_description(param, raw.get('Name', ''), raw.get('Unit', ''))
    _, _, category = lookup_param_info(param)
    value = format_enum_value(param, val_raw)
    base = param_base_key(param)
    raw_changed = str(raw.get('Changed') or '').strip() == '1'

    if is_readonly_param(param):
        effective_changed = False
    elif raw_changed and bico_values_equivalent(val_raw, def_raw, xml_raw):
        effective_changed = False
    else:
        effective_changed = raw_changed

    return {
        'device': str(raw.get('Device') or '').strip(),
        'do': str(raw.get('DriveObject') or '').strip(),
        'param': param,
        'base': base,
        'index': idx,
        'name': name,
        'value': value,
        'raw_value': val_raw,
        'default': def_raw,
        'unit': unit,
        'changed': effective_changed,
        'source': str(raw.get('Source') or '').strip(),
        'raw_xml': xml_raw,
        'category': category,
    }


def _normalize_bico_row(raw: dict) -> dict:
    """Enrich one ``BICO_LINKS.csv`` row with English description and decoded BICO signal."""
    param = str(raw.get('Parameter') or '').strip()
    target = str(raw.get('Target') or '').strip()
    raw_xml = str(raw.get('RawXmlValue') or '').strip()
    name, _ = enrich_param_description(param, raw.get('Name', ''), '')
    decoded = describe_bico_source(target, raw_xml)
    trivial = is_trivial_bico_target(target, raw_xml)
    return {
        'device': str(raw.get('Device') or '').strip(),
        'do': str(raw.get('DriveObject') or '').strip(),
        'param': param,
        'base': param_base_key(param),
        'name': name,
        'target': target,
        'decoded': decoded,
        'raw_xml': raw_xml,
        'com': str(raw.get('DecodedByCom') or '').strip() == '1',
        'trivial': trivial,
    }


def _load_bico_table(ctx: dict) -> dict[tuple[str, str], list[dict]]:
    """Fast path: read and index only verified ``BICO_LINKS.csv`` (skips 100k-row ``DRIVE_PARAMS.csv``)."""
    sigs = (_member_signature(ctx, 'BICO_LINKS.csv'),)
    key = ('_starter_bico_only', ctx['library_root'], ctx['version_id'], ctx['receipt_sha256'], sigs)

    def build():
        bico_by_do: dict[tuple[str, str], list[dict]] = defaultdict(list)
        ref_b = ctx['members'].get('BICO_LINKS.csv')
        if ref_b is not None:
            _, rows = _read_verified_csv(ref_b)
            for raw in rows:
                norm = _normalize_bico_row(raw)
                bico_by_do[(norm['device'], norm['do'])].append(norm)
        return dict(bico_by_do)

    return _cached(key, build)


def _load_indexed_tables(ctx: dict) -> dict:
    """Read and index verified CSV/JSON tables once per version, cached by file signature."""
    sigs = (
        _member_signature(ctx, 'DRIVE_PARAMS.csv'),
        _member_signature(ctx, 'BICO_LINKS.csv'),
        _member_signature(ctx, 'TOPOLOGY.json'),
    )
    key = ('_starter_indexed', ctx['library_root'], ctx['version_id'], ctx['receipt_sha256'], sigs)

    def build():
        params_by_do: dict[tuple[str, str], list[dict]] = defaultdict(list)
        all_params: list[dict] = []
        ref_p = ctx['members'].get('DRIVE_PARAMS.csv')
        if ref_p is not None:
            _, rows = _read_verified_csv(ref_p)
            for raw in rows:
                norm = _normalize_param_row(raw)
                all_params.append(norm)
                params_by_do[(norm['device'], norm['do'])].append(norm)

        bico_by_do: dict[tuple[str, str], list[dict]] = defaultdict(list)
        all_bico: list[dict] = []
        ref_b = ctx['members'].get('BICO_LINKS.csv')
        if ref_b is not None:
            _, rows = _read_verified_csv(ref_b)
            for raw in rows:
                norm = _normalize_bico_row(raw)
                all_bico.append(norm)
                bico_by_do[(norm['device'], norm['do'])].append(norm)

        topo_components: list[dict] = []
        topo_by_dev: dict[str, list[dict]] = defaultdict(list)
        ref_t = ctx['members'].get('TOPOLOGY.json')
        if ref_t is not None:
            doc = _read_verified_json(ref_t)
            for comp in doc.get('components') or ():
                if isinstance(comp, dict):
                    topo_components.append(comp)
                    topo_by_dev[str(comp.get('device') or '')].append(comp)

        return {
            'all_params': all_params,
            'params_by_do': dict(params_by_do),
            'all_bico': all_bico,
            'bico_by_do': dict(bico_by_do),
            'topo_components': topo_components,
            'topo_by_dev': dict(topo_by_dev),
        }

    return _cached(key, build)


def _format_val_unit(row: dict | None) -> str:
    """Format a parameter value together with its unit if non-empty."""
    if not row:
        return ''
    val = str(row.get('value') or '').strip()
    unit = str(row.get('unit') or '').strip()
    if not val:
        return ''
    return f'{val} {unit}'.strip() if unit and unit.casefold() not in val.casefold() else val


def _build_do_passport(ctx: dict, tables: dict, dev_name: str, do_name: str) -> dict:
    """Project saved drive settings into four engineering cards and legacy rows."""
    do_params = tables['params_by_do'].get((dev_name, do_name), [])
    do_bicos = tables['bico_by_do'].get((dev_name, do_name), [])
    active_bicos = [b for b in do_bicos if not b['trivial']]
    dev_topo = tables['topo_by_dev'].get(dev_name, [])
    hinfo = ctx['device_headers'].get(dev_name) or {}

    # Index index-0 entries and indexed arrays by base parameter key.
    idx0: dict[str, dict] = {}
    indexed: dict[str, dict[int, str]] = defaultdict(dict)
    for row in do_params:
        base = row['base']
        indexed[base][row['index']] = row['raw_value']
        if row['index'] == 0 and base not in idx0:
            idx0[base] = row

    model_str = hinfo.get('output_type_name') or hinfo.get('external_type_name') or hinfo.get('type_name') or '—'
    pkg_str = hinfo.get('package') or ''
    if pkg_str and pkg_str.casefold() not in model_str.casefold():
        model_display = f'{model_str} ({pkg_str})'
    else:
        model_display = model_str

    # Firmware, Power Unit / MLFB, Ratings
    fw = format_firmware_version(idx0['r18']['raw_value']) if 'r18' in idx0 else ''
    mlfb_items = [str(c.get('order_number') or c.get('mlfb') or '') for c in dev_topo if c.get('order_number') or c.get('mlfb')]
    pu_code = _format_val_unit(idx0.get('p201')) or _format_val_unit(idx0.get('r200'))
    hw_id_parts = []
    if mlfb_items:
        hw_id_parts.append(', '.join(dict.fromkeys(mlfb_items[:6])))
    if pu_code and pu_code != '0':
        hw_id_parts.append(f'Power unit code: {pu_code}')
    pu_ratings = [
        _format_val_unit(idx0.get('r206')),
        _format_val_unit(idx0.get('r207')),
        _format_val_unit(idx0.get('r208')),
    ]
    pu_ratings = [x for x in pu_ratings if x and not x.startswith('0.0 ') and x != '0']

    # Motor nameplate summary
    motor_parts = []
    if 'p300' in idx0 and idx0['p300']['raw_value'] not in ('', '0'):
        motor_parts.append(idx0['p300']['value'])
    if 'p301' in idx0 and idx0['p301']['raw_value'] not in ('', '0'):
        motor_parts.append(f"code {idx0['p301']['value']}")
    for k in ('p307', 'p304', 'p305', 'p310', 'p311'):
        txt = _format_val_unit(idx0.get(k))
        if txt and not txt.startswith(('0 ', '0.0 ')):
            motor_parts.append(txt)
    if 'p308' in idx0 and idx0['p308']['raw_value'] not in ('', '0', '0.0'):
        motor_parts.append(f"cos φ {idx0['p308']['raw_value']}")

    # Encoder, thermal sensor & brake
    enc_parts = []
    if 'p400' in idx0 and idx0['p400']['raw_value'] not in ('', '0'):
        enc_txt = idx0['p400']['value']
        if 'p408' in idx0 and idx0['p408']['raw_value'] not in ('', '0'):
            enc_txt += f" ({idx0['p408']['raw_value']} ppr)"
        enc_parts.append(enc_txt)
    elif 'p400' in idx0:
        enc_parts.append('Без энкодера')
    if 'p601' in idx0 and idx0['p601']['raw_value'] not in ('', '0'):
        enc_parts.append(f"Temp sensor: {idx0['p601']['value']}")
    if 'p1215' in idx0 and idx0['p1215']['raw_value'] not in ('', '0'):
        enc_parts.append(f"Brake: {idx0['p1215']['value']}")

    # Control mode, limits, ramps
    ctrl_parts = []
    if 'p1300' in idx0:
        ctrl_parts.append(idx0['p1300']['value'])
    n_min = _format_val_unit(idx0.get('p1080'))
    n_max = _format_val_unit(idx0.get('p1082'))
    if n_max:
        ctrl_parts.append(f'Speed: {n_min or "0"} .. {n_max}')
    i_lim = _format_val_unit(idx0.get('p640'))
    if i_lim and not i_lim.startswith(('0 ', '0.0 ')):
        ctrl_parts.append(f'Imax: {i_lim}')
    t_up = _format_val_unit(idx0.get('p1120'))
    t_dn = _format_val_unit(idx0.get('p1121'))
    t_off3 = _format_val_unit(idx0.get('p1135'))
    if t_up or t_dn:
        ramp_txt = f'Ramp: {t_up or "—"} / {t_dn or "—"}'
        if t_off3:
            ramp_txt += f' (OFF3: {t_off3})'
        ctrl_parts.append(ramp_txt)

    # Communication: BusAddress / PROFIBUS / PROFINET IP / Telegram
    comm_parts = []
    bus_addr = hinfo.get('bus_address') or ''
    if bus_addr:
        comm_parts.append(f'Bus address: {bus_addr}')
    elif 'p918' in idx0 and idx0['p918']['raw_value'] not in ('', '0', '126'):
        comm_parts.append(f"PROFIBUS addr: {idx0['p918']['raw_value']}")
    ip_str = format_ipv4_from_indexed(indexed.get('p8921', {}))
    pn_name = decode_ascii_param_array(indexed.get('p8920', {}))
    if ip_str:
        comm_parts.append(f'IP: {ip_str}')
    if pn_name:
        comm_parts.append(f'PN: {pn_name}')
    if 'p922' in idx0:
        comm_parts.append(f"Telegram: {idx0['p922']['value']}")

    changed_p = [r for r in do_params if r['changed']]

    def value(key, *, skip_zero: bool = False):
        row = idx0.get(key)
        if skip_zero and row and str(row.get('raw_value') or '').strip() in ('', '0', '0.0'):
            return ''
        return _format_val_unit(row)

    def combine(*keys, skip_zero: bool = False):
        return ' · '.join(filter(None, (value(key, skip_zero=skip_zero) for key in keys)))

    def card(title, *rows, styles=None):
        entry = {'title': title, 'fields': [(label, val) for label, val in rows if val]}
        if styles:
            entry['styles'] = styles
        return entry

    bico_values = {}
    for link in active_bicos:
        bico_values.setdefault(link['base'], []).append(link['decoded'])
    def signals(*keys):
        return ' · '.join(dict.fromkeys(source for key in keys for source in bico_values.get(key, ())))

    motor_type_code = ' · '.join(filter(None, (
        value('p300', skip_zero=True),
        (f"code {value('p301', skip_zero=True)}" if value('p301', skip_zero=True) else ''),
    )))
    cards = [
        card('Силовая часть и ПЧ', ('Модель', model_display),
             ('MLFB / код ПЧ', ' · '.join(hw_id_parts)), ('Номиналы', ' · '.join(pu_ratings)),
             ('Макс. ток / сеть', combine('r209', 'p210', skip_zero=True)), ('Прошивка', fw),
             styles={'Модель': 'strong', 'MLFB / код ПЧ': 'mono', 'Номиналы': 'accent', 'Прошивка': 'mono'}),
        card('Двигатель, энкодер и тормоз', ('Тип двигателя (p300)', motor_type_code),
             ('Шильдик (P / U / I)', combine('p307', 'p304', 'p305', skip_zero=True)),
             ('Частота / обороты / cos φ', combine('p310', 'p311', 'p308', skip_zero=True)),
             ('Энкодер / t° / тормоз', ' · '.join(enc_parts)),
             styles={'Тип двигателя (p300)': 'strong', 'Шильдик (P / U / I)': 'strong'}),
        card('Управление, пределы и рампы', ('Режим (p1300)', value('p1300')),
             ('Скорость (мин / макс)', ' / '.join(filter(None, (n_min, n_max)))),
             ('Предел тока (p640)', i_lim), ('Моменты (p1520, p1521)', combine('p1520', 'p1521')),
             ('Разгон / торможение / OFF3', combine('p1120', 'p1121', 'p1135')),
             styles={'Режим (p1300)': 'strong', 'Разгон / торможение / OFF3': 'strong'}),
        card('Ключевые клеммы и шина', ('Шина / телеграмма', ' · '.join(comm_parts)),
             ('ON/OFF1 (p840)', signals('p840')), ('Задание (p1070)', signals('p1070')),
             ('Реверс / сброс аварии', signals('p1113', 'p2103')),
             ('Выходы DO/AO', signals('p730', 'p731', 'p771')),
             styles={'Шина / телеграмма': 'strong', 'ON/OFF1 (p840)': 'mono', 'Задание (p1070)': 'mono',
                     'Реверс / сброс аварии': 'mono', 'Выходы DO/AO': 'mono'}),
    ]
    if active_bicos:
        cards[-1]['link'] = (3, f'Все {len(active_bicos)} BICO →')
    chips = [part for part in (model_str if model_str != '—' else '',
                               f'Bus {bus_addr}' if bus_addr else ip_str,
                               next((rating for rating in pu_ratings if 'kw' in rating.casefold()), value('p307')))
             if part]
    tab_counts = {'starter_do_bico': len(active_bicos), 'starter_do_changed': len(changed_p),
                  'starter_do_expert': len(do_params)}

    fields = [
        ('Привод / объект', f'{dev_name} · {do_name}'),
        ('Семейство / модель', model_display),
    ]
    if fw:
        fields.append(('Прошивка (r18)', fw))
    if hw_id_parts:
        fields.append(('Заказник / код модуля', ' · '.join(hw_id_parts)))
    if pu_ratings:
        fields.append(('Номиналы ПЧ (r206–r208)', ' · '.join(pu_ratings)))
    if motor_parts:
        fields.append(('Двигатель (p300–p311)', ' · '.join(motor_parts)))
    fields.append(('Энкодер / датчики / тормоз', ' · '.join(enc_parts)))
    if ctrl_parts:
        fields.append(('Режим, пределы и рампы', ' · '.join(ctrl_parts)))
    if comm_parts:
        fields.append(('Связь и телеграмма', ' · '.join(comm_parts)))
    fields.append((
        'Сводка параметров',
        f'Изменено p*: {len(changed_p)} · Активных BICO: {len(active_bicos)} · Всего в экспертном списке: {len(do_params)}',
    ))

    # Compact engineering passport table: key parameters + active I/O & BICO summary.
    table_rows: list[list[str]] = []
    for comp in dev_topo:
        mlfb = str(comp.get('order_number') or comp.get('mlfb') or '')
        if mlfb:
            table_rows.append([
                'MLFB Topology',
                str(comp.get('name') or ''),
                str(comp.get('component_type') or comp.get('type') or 'Component'),
                mlfb,
                '',
            ])

    for group_lbl, base_key in _PASSPORT_TABLE_ORDER:
        row = idx0.get(base_key)
        if row is None:
            continue
        # Omit unconfigured optional items (like p400=0, p601=0, p1215=0, p9601=0) to keep passport crisp.
        if base_key in ('p301', 'p400', 'p404', 'p408', 'p601', 'p1215', 'p219', 'p9601', 'p9501') and row['raw_value'] in ('', '0', '0.0'):
            continue
        val_display = format_firmware_version(row['raw_value']) if base_key == 'r18' else row['value']
        table_rows.append([group_lbl, row['param'], row['name'], val_display, row['unit']])

    # Append active BICO connections (I/O terminals, ON/OFF1, Main Setpoint, DO/AO) right on the passport!
    for b in active_bicos[:25]:
        table_rows.append(['I/O & BICO', b['param'], b['name'], b['decoded'], ''])

    return {
        'preview': {
            'title': f'Паспорт привода · {dev_name}' + (f' / {do_name}' if do_name != 'Control_Unit' else ''),
            'fields': fields, 'passport_cards': cards, 'chips': chips, 'tab_counts': tab_counts,
            'columns': ['Раздел', 'Параметр', 'Описание (STARTER)', 'Значение', 'Ед.'],
            'rows': table_rows,
        }
    }


def _build_device_overview(ctx: dict, tables: dict, dev_name: str) -> dict:
    """Build overview card for a multi-DO drive device (e.g. SINAMICS S120 CU320)."""
    summary = ctx['summary']
    dev = next((d for d in (summary.get('devices') or ()) if str(d.get('name') or '') == dev_name), {})
    hinfo = ctx['device_headers'].get(dev_name) or {}
    dev_topo = tables['topo_by_dev'].get(dev_name, [])
    dos = [str(x) for x in (dev.get('drive_objects') or ())]
    fields = [
        ('Устройство', dev_name),
        ('Семейство / модель', hinfo.get('output_type_name') or dev.get('external_type_name') or dev.get('type_name') or '—'),
        ('Пакет SSP', hinfo.get('package') or '—'),
        ('Адрес шины', hinfo.get('bus_address') or '—'),
        ('Приводных объектов (DO)', f"{len(dos)} ({', '.join(dos)})"),
        ('Компонентов топологии MLFB', str(len(dev_topo))),
        ('Всего параметров устройства', str(dev.get('parameters_total', 0))),
    ]
    if dev_topo:
        cols = ['Компонент', 'Тип', 'MLFB / заказной номер']
        rows = [
            [str(c.get('name') or ''), str(c.get('component_type') or c.get('type') or ''), str(c.get('order_number') or c.get('mlfb') or '')]
            for c in dev_topo
        ]
    else:
        cols = ['Приводной объект (DO)', 'Всего параметров', 'Изменено p*', 'Активных BICO']
        rows = []
        for do_name in dos:
            do_p = tables['params_by_do'].get((dev_name, do_name), [])
            do_b = [b for b in tables['bico_by_do'].get((dev_name, do_name), []) if not b['trivial']]
            rows.append([do_name, str(len(do_p)), str(sum(1 for r in do_p if r['changed'])), str(len(do_b))])
    return {
        'preview': {
            'title': f'Устройство STARTER · {dev_name}',
            'fields': fields,
            'columns': cols,
            'rows': rows,
        }
    }


def _param_table_rows(rows: list[dict]) -> list[list[str]]:
    """Format normalized parameter dicts into table rows for ``RawPreview``."""
    return [
        [
            r['param'],
            r['name'],
            r['value'],
            r['default'],
            r['unit'],
            'Да' if r['changed'] else '',
            r['source'],
        ]
        for r in rows
    ]


def _internal_placeholder(row: dict, array_bases: set[str]) -> bool:
    """Identify unnamed read-only array entries with a reserved placeholder value."""
    parameter = row['param'].casefold()
    base = row['base']
    raw_labels = ('', parameter, base, f"{base}[{row['index']}]")
    return (parameter.startswith('r') and base in array_bases
            and row['name'].strip().casefold() in raw_labels
            and row['raw_value'] in ('65535', '65535.0', '0', '0.0', '255', '255.0'))


def load_starter_component(workspace, pack, version, projects, spec, library_root=None) -> dict:
    """Load and verify one deferred STARTER passport, section, expert list, or XML subtree."""
    check_cancelled()
    project, ctx = starter_context(workspace, pack, version, projects, library_root)
    kind = str(spec.get('kind') or '')
    prefix = f"{project['id']}:{version['version_id']}"

    if kind == 'starter_files':
        sigs = (_member_signature(ctx, 'STARTER_SUMMARY.json'),)
        cache_key = (ctx['library_root'], ctx['version_id'], ctx['receipt_sha256'], kind, sigs)

        def build_files():
            children, raws = _build_files_branch(project, ctx, prefix)
            return {
                'children': children,
                'raws': raws,
                'preview': {
                    'title': 'Исходные файлы и XML (STARTER)',
                    'fields': [('Файлов в проверенной квитанции', str(len(raws)))],
                    'message': 'Выберите файл для просмотра исходных данных и проверки SHA-256.',
                },
            }

        return _cached(cache_key, build_files)

    if kind in ('starter_dcc', 'starter_device_dcc'):
        dev_filter = str(spec.get('device') or '')
        dcc_units = [
            u for u in (ctx['summary'].get('dcc_units') or ())
            if (not dev_filter or str(u.get('device') or '') == dev_filter)
            and (not spec.get('do') or u.get('assigned_do') in (None, '', spec['do']))
        ]
        rows = [
            [
                str(u.get('device') or ''),
                str(u.get('name') or ''),
                str(u.get('type_name') or u.get('type') or ''),
                str(u.get('assigned_do') or ''),
                str(u.get('param_base') if u.get('param_base') is not None else ''),
            ]
            for u in dcc_units
        ]
        return {
            'preview': {
                'title': f'DCC-схемы · {dev_filter}' if dev_filter else 'DCC-схемы (Drive Control Charts)',
                'fields': [('Найдено DCC-схем', str(len(rows)))],
                'columns': ['Устройство', 'Имя DCC', 'Тип', 'Привязанный DO', 'База параметров'],
                'rows': rows,
            }
        }

    if kind == 'starter_do_bico':
        sigs = (_member_signature(ctx, 'BICO_LINKS.csv'),)
        key = ('starter_view_bico', ctx['library_root'], ctx['version_id'], ctx['receipt_sha256'],
               tuple(sorted((k, v) for k, v in spec.items() if k != 'project_pack_id')), sigs)
        return _cached(key, lambda: _build_starter_view(ctx, {'bico_by_do': _load_bico_table(ctx)}, spec))

    signatures = tuple(_member_signature(ctx, member) for member in
                       ('DRIVE_PARAMS.csv', 'BICO_LINKS.csv', 'TOPOLOGY.json'))
    key = ('starter_view', ctx['library_root'], ctx['version_id'], ctx['receipt_sha256'],
           tuple(sorted((k, v) for k, v in spec.items() if k != 'project_pack_id')), signatures)
    return _cached(key, lambda: _build_starter_view(ctx, _load_indexed_tables(ctx), spec))


def _build_starter_view(ctx: dict, tables: dict, spec: dict) -> dict:
    """Build a bounded preview projection from the verified per-version tables."""
    kind = spec['kind']

    if kind == 'starter_do_passport':
        return _build_do_passport(ctx, tables, str(spec['device']), str(spec['do']))

    if kind == 'starter_device_overview':
        return _build_device_overview(ctx, tables, str(spec['device']))

    if kind in ('starter_topology', 'starter_device_topology'):
        dev_filter = str(spec.get('device') or '')
        comps = tables['topo_by_dev'].get(dev_filter, []) if dev_filter else tables['topo_components']
        rows = [
            [
                str(c.get('device') or ''),
                str(c.get('name') or ''),
                str(c.get('component_type') or c.get('type') or ''),
                str(c.get('order_number') or c.get('mlfb') or ''),
            ]
            for c in comps
        ]
        return {
            'preview': {
                'title': f'Топология MLFB · {dev_filter}' if dev_filter else 'Топология MLFB (Siemens STARTER)',
                'fields': [
                    ('Компонентов с MLFB / топологией', str(len(rows))),
                    ('Устройств', str(len({r[0] for r in rows if r[0]}))),
                ],
                'columns': ['Устройство', 'Компонент', 'Тип', 'MLFB / заказной номер'],
                'rows': rows,
                'message': '' if rows else 'Компоненты топологии DRIVE-CLiQ не обнаружены (для моноблоков G120C см. паспорт привода).',
            }
        }

    if kind == 'starter_section':
        dev_name = str(spec['device'])
        do_name = str(spec['do'])
        cat = str(spec['category'])
        do_params = tables['params_by_do'].get((dev_name, do_name), [])
        # CSV stores the base name at index zero. Known internal arrays can
        # appear with only their first entry, so seed the array bases.
        array_bases = {'r2075', 'r2076'}
        array_bases.update(row['base'] for row in do_params if row['index'] or '[' in row['param'])
        filtered = [
            r for r in do_params
            if r['category'] == cat and not _internal_placeholder(r, array_bases)
            and (r['index'] == 0 or r['changed'] or r['raw_value'] not in ('', '0', '0.0', '255'))
        ]
        title = _SECTION_TITLES.get(cat, cat)
        return {
            'preview': {
                'title': f'{title} · {dev_name}' + (f' / {do_name}' if do_name != 'Control_Unit' else ''),
                'fields': [
                    ('Привод / объект', f'{dev_name} · {do_name}'),
                    ('Параметров в разделе', str(len(filtered))),
                    ('Изменённых уставок p*', str(sum(1 for r in filtered if r['changed']))),
                ],
                'columns': ['Параметр', 'Описание (STARTER)', 'Значение', 'По умолчанию', 'Ед.', 'Изм.', 'Источник'],
                'rows': _param_table_rows(filtered),
                'message': '' if filtered else 'Параметры этого раздела не найдены.',
            }
        }

    if kind == 'starter_do_bico':
        dev_name = str(spec['device'])
        do_name = str(spec['do'])
        all_do_bico = tables['bico_by_do'].get((dev_name, do_name), [])
        active = [b for b in all_do_bico if not b['trivial']]
        hidden_trivial = len(all_do_bico) - len(active)
        rows = [
            [
                b['param'],
                b['name'],
                b['decoded'],
                b['target'],
                'COM' if b['com'] else 'XML',
            ]
            for b in active
        ]
        return {
            'preview': {
                'title': f'Клеммы I/O и BICO-связи · {dev_name}' + (f' / {do_name}' if do_name != 'Control_Unit' else ''),
                'fields': [
                    ('Привод / объект', f'{dev_name} · {do_name}'),
                    ('Активных BICO-связей', str(len(active))),
                    ('Скрыто констант (= 0 / = 1)', str(hidden_trivial)),
                ],
                'columns': ['Параметр (приёмник)', 'Описание (STARTER)', 'Расшифровка источника', 'Код BICO', 'Декод.'],
                'rows': rows,
                'message': '' if rows else 'Активные BICO-связи (кроме заводских констант) не обнаружены.',
            }
        }

    if kind == 'starter_do_changed':
        dev_name = str(spec['device'])
        do_name = str(spec['do'])
        do_params = tables['params_by_do'].get((dev_name, do_name), [])
        changed = [r for r in do_params if r['changed']]
        return {
            'preview': {
                'title': f'Изменённые уставки (p*) · {dev_name}' + (f' / {do_name}' if do_name != 'Control_Unit' else ''),
                'fields': [
                    ('Привод / объект', f'{dev_name} · {do_name}'),
                    ('Изменённых уставок p*', str(len(changed))),
                    ('Всего параметров объекта', str(len(do_params))),
                ],
                'columns': ['Параметр', 'Описание (STARTER)', 'Значение', 'По умолчанию', 'Ед.', 'Изм.', 'Источник'],
                'rows': _param_table_rows(changed),
                'message': '' if changed else 'Записываемые уставки p*, отличающиеся от заводских, не обнаружены.',
            }
        }

    if kind == 'starter_do_expert':
        dev_name = str(spec['device'])
        do_name = str(spec['do'])
        do_params = tables['params_by_do'].get((dev_name, do_name), [])
        return {
            'preview': {
                'title': f'Экспертный список · {dev_name}' + (f' / {do_name}' if do_name != 'Control_Unit' else ''),
                'fields': [
                    ('Привод / объект', f'{dev_name} · {do_name}'),
                    ('Всего параметров (p* + r*)', str(len(do_params))),
                    ('Изменённых уставок p*', str(sum(1 for r in do_params if r['changed']))),
                ],
                'columns': ['Параметр', 'Описание (STARTER)', 'Значение', 'По умолчанию', 'Ед.', 'Изм.', 'Источник'],
                'rows': _param_table_rows(do_params),
            }
        }

    # Backwards-compatible project-wide table specs (kept for callers & Stage 3 tests).
    if kind in ('starter_params_changed', 'starter_params_all'):
        only_changed = (kind == 'starter_params_changed')
        selected = [r for r in tables['all_params'] if not only_changed or r['changed']]
        rows = [
            [
                r['device'], r['do'], r['param'], r['name'], r['value'],
                r['default'], r['unit'], 'Да' if r['changed'] else '', r['source'],
            ]
            for r in selected
        ]
        return {
            'preview': {
                'title': 'Изменённые уставки (p*)' if only_changed else 'Все параметры приводов',
                'fields': [
                    ('Показано строк', str(len(rows))),
                    ('Всего параметров в CSV', str(len(tables['all_params']))),
                ],
                'columns': ['Устройство', 'DO', 'Параметр', 'Описание', 'Значение', 'По умолчанию', 'Ед.', 'Изм.', 'Источник'],
                'rows': rows,
            }
        }

    if kind == 'starter_bico':
        active = [b for b in tables['all_bico'] if not b['trivial']]
        rows = [
            [b['device'], b['do'], b['param'], b['name'], b['target'], b['decoded'], 'COM' if b['com'] else 'XML']
            for b in active
        ]
        return {
            'preview': {
                'title': 'BICO-связи приводов (SINAMICS)',
                'fields': [
                    ('Активных BICO-связей', str(len(rows))),
                    ('Расшифровано через COM', str(sum(1 for b in active if b['com']))),
                ],
                'columns': ['Устройство', 'DO', 'Параметр', 'Описание', 'Код BICO', 'Расшифровка', 'Декод.'],
                'rows': rows,
            }
        }

    raise ValueError(f'Неизвестный раздел STARTER: {kind}')
