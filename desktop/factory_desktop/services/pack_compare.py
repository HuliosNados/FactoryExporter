"""Evidence-only RAW member comparison; partial absence is never deletion."""
import csv
import difflib
import io
import json
import re
from collections import defaultdict
from pathlib import Path

from coordinator.starter_catalog import describe_bico_source, enrich_param_description

STARTER_SEMANTIC_MEMBERS = frozenset({
    'DRIVE_PARAMS.csv',
    'BICO_LINKS.csv',
    'TOPOLOGY.json',
    'STARTER_SUMMARY.json',
})
_STARTER_NO_OBSERVATION = 'Нет наблюдения (неполная выгрузка)'
_TIA_CREATED_RE = re.compile(r'<Created>[^<]*</Created>')


def _key(raw):
    meta=raw.get('metadata') or {}
    if meta.get('winccflex_member'):return ('WINCC_FLEX',meta['winccflex_member'])
    if meta.get('starter_member'):return ('STARTER',meta['starter_member'])
    if meta.get('tia_job_id') or meta.get('tia_native_type'):
        fname=Path(raw.get('path','')).name.casefold()
        npath=meta.get('tia_native_path') or ''
        if npath:
            return ('TIA',npath,fname)
        return ('TIA',raw.get('object_id'),meta.get('controller_or_hmi_id'),fname or Path(raw.get('path','')).suffix.casefold())
    return ('CLASSIC',raw.get('owner'),raw.get('software_id'),raw.get('name'))


def is_tia_xml_raw(raw):
    """Return True when a RAW record represents an exported TIA Portal XML file."""
    if not isinstance(raw, dict):
        return False
    meta = raw.get('metadata') or {}
    if not (meta.get('tia_job_id') or meta.get('tia_native_type')):
        return False
    return Path(raw.get('path', '')).suffix.casefold() == '.xml'


def strip_tia_export_metadata(xml_text):
    """Normalize transient TIA export timestamp ``<Created>`` while preserving all engineering XML."""
    return _TIA_CREATED_RE.sub('<Created/>', xml_text or '')


def tia_xml_semantic_diff(old_text, new_text, *, old_label='Предыдущая версия', new_label='Выбранная версия'):
    """Diff two TIA Portal XML exports without transient ``<Created>`` timestamp noise."""
    norm_old = strip_tia_export_metadata(old_text)
    norm_new = strip_tia_export_metadata(new_text)
    if norm_old == norm_new:
        return 'Инженерное содержимое XML совпадает (различается только дата экспорта <Created>).\n'
    return text_diff(norm_old, norm_new, old_label=old_label, new_label=new_label)


def _tia_tag_table_coverage(rows):
    """Collect exported PLC/HMI TagTable native paths and (owner, name) pairs for a version."""
    paths = set()
    names = set()
    for raw in rows:
        meta = raw.get('metadata') or {}
        nt = str(meta.get('tia_native_type') or '').casefold()
        if 'tagtable' not in nt:
            continue
        if meta.get('tia_native_path'):
            paths.add(str(meta['tia_native_path']))
        owner = str(meta.get('tia_owner_name') or '').casefold()
        tname = str(raw.get('name') or '').split(' · ')[0].casefold()
        if tname:
            names.add((owner, tname))
    return paths, names


def is_tia_compact_excluded(raw, counterpart_tables=None):
    """Return True when a TIA RAW member is intentionally omitted by the COMPACT profile."""
    meta = raw.get('metadata') or {}
    nt = str(meta.get('tia_native_type') or '').casefold()
    if not nt:
        return False
    if 'multilingualgraphic' in nt or nt.endswith('.cycle') or '.cycle.' in nt or nt.endswith('.graphiclist'):
        return True
    if nt in ('siemens.engineering.hmi.tag.tag', 'siemens.engineering.sw.tags.plctag') or nt.endswith(('.hmi.tag.tag', '.sw.tags.plctag')):
        table_paths, table_names = counterpart_tables or (set(), set())
        npath = str(meta.get('tia_native_path') or '')
        if '/Tags[' in npath and npath.rsplit('/Tags[', 1)[0] in table_paths:
            return True
        owner = str(meta.get('tia_owner_name') or '').casefold()
        for anc in (meta.get('tia_lineage') or ()):
            if 'tagtable' in str(anc.get('native_type') or '').casefold():
                aname = str(anc.get('name') or '').casefold()
                if aname and (owner, aname) in table_names:
                    return True
    return False


def compare_members(before,after,*,after_complete=False,before_profile=None,after_profile=None):
    left={};right={}
    for collection,rows in ((left,before),(right,after)):
        for raw in rows:
            key=_key(raw)
            if key in collection:raise ValueError('В версии неоднозначные ключи объектов; автоматическое сопоставление остановлено.')
            collection[key]=raw
    bp = str(before_profile or '').strip().upper()
    ap = str(after_profile or '').strip().upper()
    right_tables = _tia_tag_table_coverage(after) if ap == 'COMPACT' else (set(), set())
    left_tables = _tia_tag_table_coverage(before) if bp == 'COMPACT' else (set(), set())
    result=[]
    for key in sorted(left.keys()|right.keys(),key=repr):
        old=left.get(key);new=right.get(key)
        if new is None:
            if ap == 'COMPACT' and is_tia_compact_excluded(old, right_tables):
                state = 'EXCLUDED_BY_PROFILE'
            else:
                state = 'ABSENT' if after_complete else 'MISSING_UNKNOWN'
        elif old is None:
            if bp == 'COMPACT' and is_tia_compact_excluded(new, left_tables):
                state = 'EXCLUDED_BY_PROFILE'
            else:
                state = 'ADDED'
        elif old.get('sha256') and old['sha256']==new.get('sha256'):
            state = 'SAME'
        else:
            state = 'CHANGED'
        result.append(dict(key=key,name=(new or old).get('name',''),state=state,before=old,after=new))
    return result


def refine_tia_xml_comparison(rows, workspace):
    """Upgrade TIA XML pairs that differ only by ``<Created>`` timestamp to ``SAME_CONTENT``."""
    from factory_desktop.services.pack_payloads import _index_bytes, payload_index
    from factory_desktop.services.preview import MAX_SELECTED_BYTES, preview_raw
    from factory_desktop.workers.cancellation import check_cancelled

    index_cache = {}

    def _read_verified_xml(raw):
        meta = raw.get('metadata') or {}
        if meta.get('legacy_library_root') and meta.get('legacy_version_id') and meta.get('legacy_member'):
            key = (meta['legacy_library_root'], meta['legacy_version_id'], False)
            if key not in index_cache:
                index_cache[key] = payload_index(key[0], workspace, key[1], portable=False)[0]
            ref = index_cache[key].get(meta['legacy_member'])
            if ref is None or ref['sha256'] != raw.get('sha256'):
                return None
            return _index_bytes(ref).decode('utf-8-sig')
        if meta.get('pack_library_root') and meta.get('pack_version_id') and meta.get('pack_member'):
            key = (meta['pack_library_root'], meta['pack_version_id'], True)
            if key not in index_cache:
                index_cache[key] = payload_index(key[0], workspace, key[1], portable=True)[0]
            ref = index_cache[key].get(meta['pack_member'])
            if ref is None or ref['sha256'] != raw.get('sha256'):
                return None
            return _index_bytes(ref).decode('utf-8-sig')
        val = preview_raw(raw, MAX_SELECTED_BYTES, workspace=workspace, expanded=True)
        if val.get('error') or val.get('binary') or val.get('truncated'):
            return None
        return val.get('text') or ''

    for row in rows:
        check_cancelled()
        if row.get('state') != 'CHANGED':
            continue
        before, after = row.get('before'), row.get('after')
        if not (is_tia_xml_raw(before) and is_tia_xml_raw(after)):
            continue
        try:
            t1 = _read_verified_xml(before)
            t2 = _read_verified_xml(after)
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if t1 is not None and t2 is not None and strip_tia_export_metadata(t1) == strip_tia_export_metadata(t2):
            row['state'] = 'SAME_CONTENT'
    return rows


def text_diff(old,new,*,old_label='Предыдущая версия',new_label='Выбранная версия'):
    return ''.join(difflib.unified_diff(old.splitlines(keepends=True),new.splitlines(keepends=True),fromfile=old_label,tofile=new_label))


def _parse_csv_rows(text):
    """Parse UTF-8 CSV text into a list of row dicts without modifying originals."""
    reader = csv.DictReader(io.StringIO(text or '', newline=''))
    return list(reader)


def _format_param_line(row):
    """Format one SINAMICS parameter row into a compact engineering diff line."""
    param = str(row.get('Parameter') or '').strip()
    raw_name = str(row.get('Name') or '').strip()
    val = str(row.get('Value') or '').strip()
    raw_unit = str(row.get('Unit') or '').strip()
    changed = str(row.get('Changed') or '').strip()
    name, unit = enrich_param_description(param, raw_name, raw_unit)
    title = f'{param} ({name})' if name and name.lower() != param.lower() else param
    val_unit = f'{val} {unit}'.strip() if unit else val
    return f'{title} = {val_unit} [Changed={changed or "0"}]'


def _index_starter_csv_rows(raw_text):
    """Group STARTER CSV rows by ``(Device, DriveObject, Parameter, Index)`` without clobbering duplicates.

    Returns ``(unique_map, duplicate_map)`` where ``unique_map`` holds keys that
    appear exactly once and ``duplicate_map`` holds every key that appears two
    or more times along with all colliding rows in file order.
    """
    grouped = defaultdict(list)
    for row in _parse_csv_rows(raw_text):
        key = (
            str(row.get('Device') or '').strip(),
            str(row.get('DriveObject') or '').strip(),
            str(row.get('Parameter') or '').strip(),
            str(row.get('Index') or '0').strip(),
        )
        grouped[key].append(row)
    unique_map = {}
    duplicate_map = {}
    for key, rows in grouped.items():
        if len(rows) == 1:
            unique_map[key] = rows[0]
        else:
            duplicate_map[key] = rows
    return unique_map, duplicate_map


def _diff_drive_params(old_text, new_text, *, after_complete):
    """Compute a semantic diff of ``DRIVE_PARAMS.csv`` keyed by ``(Device, DriveObject, Parameter, Index)``.

    Separates setpoint changes (``Value``, ``Changed``, ``Unit``), factory/source
    metadata changes (``DefaultValue``, ``Source``, ``Name``), unconfirmed absences when
    ``after_complete`` is False, and duplicate-key conflicts within either file.
    """
    old_map, old_dups = _index_starter_csv_rows(old_text)
    new_map, new_dups = _index_starter_csv_rows(new_text)

    all_keys = sorted(old_map.keys() | new_map.keys() | old_dups.keys() | new_dups.keys())
    grouped = defaultdict(list)
    changed_n = added_n = removed_n = same_n = meta_changed_n = conflicts_n = 0
    for key in all_keys:
        scope = (key[0], key[1])
        if key in old_dups or key in new_dups:
            conflicts_n += 1
            if key in old_dups:
                vals = ', '.join(str(r.get('Value') or '').strip() for r in old_dups[key])
                grouped[scope].append(
                    f'! КОНФЛИКТ КЛЮЧА (предыдущая версия): {key[2]} [Index={key[3]}] '
                    f'встречается {len(old_dups[key])} раз(а) (Value: {vals})'
                )
            if key in new_dups:
                vals = ', '.join(str(r.get('Value') or '').strip() for r in new_dups[key])
                grouped[scope].append(
                    f'! КОНФЛИКТ КЛЮЧА (выбранная версия): {key[2]} [Index={key[3]}] '
                    f'встречается {len(new_dups[key])} раз(а) (Value: {vals})'
                )
            continue

        old_r = old_map.get(key)
        new_r = new_map.get(key)
        if old_r is None:
            added_n += 1
            grouped[scope].append('+' + ' ' + _format_param_line(new_r))
        elif new_r is None:
            removed_n += 1
            prefix = '- ' if after_complete else '? '
            grouped[scope].append(prefix + _format_param_line(old_r))
        else:
            old_sig = (
                str(old_r.get('Value') or '').strip(),
                str(old_r.get('Changed') or '').strip(),
                str(old_r.get('Unit') or '').strip(),
            )
            new_sig = (
                str(new_r.get('Value') or '').strip(),
                str(new_r.get('Changed') or '').strip(),
                str(new_r.get('Unit') or '').strip(),
            )
            setpoint_changed = old_sig != new_sig
            if setpoint_changed:
                changed_n += 1
                grouped[scope].append('- ' + _format_param_line(old_r))
                grouped[scope].append('+ ' + _format_param_line(new_r))

            # A row can change in both categories, so compare metadata independently.
            meta_diffs = []
            for field in ('DefaultValue', 'Source', 'Name'):
                old_value = str(old_r.get(field) or '').strip()
                new_value = str(new_r.get(field) or '').strip()
                if old_value != new_value:
                    meta_diffs.append(f'{field}: {old_value or "—"} -> {new_value or "—"}')
            if meta_diffs:
                meta_changed_n += 1
                grouped[scope].append(
                    f'~ {_format_param_line(new_r)} | заводские/служебные: {"; ".join(meta_diffs)}'
                )
            elif not setpoint_changed:
                same_n += 1

    absence = 'Удалено' if after_complete else _STARTER_NO_OBSERVATION
    summary_parts = [
        f'Изменено параметров: {changed_n}',
        f'Добавлено: {added_n}',
        f'{absence}: {removed_n}',
        f'Без изменений: {same_n}',
    ]
    if meta_changed_n:
        summary_parts.append(f'Заводские/служебные: {meta_changed_n}')
    if conflicts_n:
        summary_parts.append(f'Конфликты ключей: {conflicts_n}')
    lines = [
        '--- Предыдущая версия (DRIVE_PARAMS.csv)',
        '+++ Выбранная версия (DRIVE_PARAMS.csv)',
        ' | '.join(summary_parts),
    ]
    if not grouped:
        lines.append(
            'Инженерные значения параметров совпадают. Изменений заводских и служебных полей не найдено.'
            if after_complete else 'Изменений в наблюдаемых строках параметров не найдено.'
        )
        return '\n'.join(lines) + '\n'
    for (dev, do_name), entries in sorted(grouped.items()):
        lines.append(f'@@ Привод: {dev} / {do_name} @@')
        lines.extend(entries)
    return '\n'.join(lines) + '\n'


def _format_bico_line(row):
    """Format one SINAMICS BICO row for unified semantic diff display."""
    param = str(row.get('Parameter') or '').strip()
    raw_name = str(row.get('Name') or '').strip()
    target = str(row.get('Target') or '').strip()
    raw_xml = str(row.get('RawXmlValue') or '').strip()
    name, _ = enrich_param_description(param, raw_name, '')
    decoded = describe_bico_source(target, raw_xml)
    title = f'{param} ({name})' if name and name.lower() != param.lower() else param
    desc_tail = f' [{decoded}]' if decoded and decoded != target else ''
    xml_tail = f' [XML={raw_xml}]' if raw_xml and raw_xml != target else ''
    return f'{title} <- {target}{desc_tail}{xml_tail}'


def _diff_bico_links(old_text, new_text, *, after_complete):
    """Compute a semantic diff of ``BICO_LINKS.csv`` keyed by ``(Device, DriveObject, Parameter, Index)``.

    Reports duplicate-key conflicts explicitly instead of silently overwriting
    earlier rows, and marks absences as unconfirmed when ``after_complete`` is False.
    """
    old_map, old_dups = _index_starter_csv_rows(old_text)
    new_map, new_dups = _index_starter_csv_rows(new_text)

    all_keys = sorted(old_map.keys() | new_map.keys() | old_dups.keys() | new_dups.keys())
    grouped = defaultdict(list)
    changed_n = added_n = removed_n = same_n = conflicts_n = 0
    for key in all_keys:
        scope = (key[0], key[1])
        if key in old_dups or key in new_dups:
            conflicts_n += 1
            if key in old_dups:
                targets = ', '.join(str(r.get('Target') or '').strip() for r in old_dups[key])
                grouped[scope].append(
                    f'! КОНФЛИКТ КЛЮЧА (предыдущая версия): {key[2]} [Index={key[3]}] '
                    f'встречается {len(old_dups[key])} раз(а) (Target: {targets})'
                )
            if key in new_dups:
                targets = ', '.join(str(r.get('Target') or '').strip() for r in new_dups[key])
                grouped[scope].append(
                    f'! КОНФЛИКТ КЛЮЧА (выбранная версия): {key[2]} [Index={key[3]}] '
                    f'встречается {len(new_dups[key])} раз(а) (Target: {targets})'
                )
            continue

        old_r = old_map.get(key)
        new_r = new_map.get(key)
        if old_r is None:
            added_n += 1
            grouped[scope].append('+ ' + _format_bico_line(new_r))
        elif new_r is None:
            removed_n += 1
            prefix = '- ' if after_complete else '? '
            grouped[scope].append(prefix + _format_bico_line(old_r))
        else:
            old_sig = (str(old_r.get('Target') or '').strip(), str(old_r.get('RawXmlValue') or '').strip())
            new_sig = (str(new_r.get('Target') or '').strip(), str(new_r.get('RawXmlValue') or '').strip())
            if old_sig != new_sig:
                changed_n += 1
                grouped[scope].append('- ' + _format_bico_line(old_r))
                grouped[scope].append('+ ' + _format_bico_line(new_r))
            else:
                same_n += 1

    absence = 'Удалено' if after_complete else _STARTER_NO_OBSERVATION
    summary_parts = [
        f'Изменено BICO-связей: {changed_n}',
        f'Добавлено: {added_n}',
        f'{absence}: {removed_n}',
        f'Без изменений: {same_n}',
    ]
    if conflicts_n:
        summary_parts.append(f'Конфликты ключей: {conflicts_n}')
    lines = [
        '--- Предыдущая версия (BICO_LINKS.csv)',
        '+++ Выбранная версия (BICO_LINKS.csv)',
        ' | '.join(summary_parts),
    ]
    if not grouped:
        lines.append(
            'BICO-связи совпадают.' if after_complete else 'Изменений в наблюдаемых BICO-связях не найдено.'
        )
        return '\n'.join(lines) + '\n'
    for (dev, do_name), entries in sorted(grouped.items()):
        lines.append(f'@@ Привод: {dev} / {do_name} @@')
        lines.extend(entries)
    return '\n'.join(lines) + '\n'


def _diff_topology_json(old_text, new_text, *, after_complete):
    """Compute a semantic diff of ``TOPOLOGY.json`` MLFB components."""
    old_doc = json.loads(old_text or '{}')
    new_doc = json.loads(new_text or '{}')

    def _index(doc):
        mapping = {}
        for comp in doc.get('components') or ():
            dev = str(comp.get('device') or '').strip()
            name = str(comp.get('name') or '').strip()
            mlfb = str(comp.get('order_number') or comp.get('mlfb') or '').strip()
            ctype = str(comp.get('component_type') or comp.get('type') or '').strip()
            mapping[(dev, name, mlfb)] = (dev, name, ctype, mlfb)
        return mapping

    old_map = _index(old_doc)
    new_map = _index(new_doc)
    added = sorted(new_map.keys() - old_map.keys())
    removed = sorted(old_map.keys() - new_map.keys())
    common = sorted(old_map.keys() & new_map.keys())
    changed = [k for k in common if old_map[k] != new_map[k]]

    absence = 'удалено' if after_complete else _STARTER_NO_OBSERVATION
    missing_prefix = '-' if after_complete else '?'
    lines = [
        '--- Предыдущая версия (TOPOLOGY.json)',
        '+++ Выбранная версия (TOPOLOGY.json)',
        f'Компоненты топологии MLFB: изменено {len(changed)} | добавлено {len(added)} | {absence}: {len(removed)}',
    ]
    for key in removed:
        dev, name, ctype, mlfb = old_map[key]
        lines.append(f'{missing_prefix} {dev} / {name} ({ctype}) [{mlfb}]')
    for key in added:
        dev, name, ctype, mlfb = new_map[key]
        lines.append(f'+ {dev} / {name} ({ctype}) [{mlfb}]')
    for key in changed:
        dev, name, ctype_o, mlfb = old_map[key]
        _, _, ctype_n, _ = new_map[key]
        lines.append(f'- {dev} / {name} ({ctype_o}) [{mlfb}]')
        lines.append(f'+ {dev} / {name} ({ctype_n}) [{mlfb}]')
    if not (added or removed or changed):
        lines.append(
            'Состав топологии MLFB совпадает.'
            if after_complete else 'Изменений в наблюдаемых компонентах топологии MLFB не найдено.'
        )
    return '\n'.join(lines) + '\n'


def _diff_summary_json(old_text, new_text, *, after_complete):
    """Compute a semantic diff of ``STARTER_SUMMARY.json`` devices, counts, and DCC charts."""
    old_doc = json.loads(old_text or '{}')
    new_doc = json.loads(new_text or '{}')
    missing_prefix = '-' if after_complete else '?'
    lines = [
        '--- Предыдущая версия (STARTER_SUMMARY.json)',
        '+++ Выбранная версия (STARTER_SUMMARY.json)',
    ]
    metrics = (
        ('devices_total', 'Устройств (приводов)'),
        ('drive_objects_total', 'Приводных объектов (DO)'),
        ('parameters_total', 'Всего параметров'),
        ('parameters_changed', 'Изменённых параметров'),
        ('bico_links_total', 'BICO-связей'),
        ('dcc_units_total', 'DCC-схем'),
        ('topology_components_total', 'Компонентов топологии MLFB'),
    )
    diffs = False
    for key, label in metrics:
        ov = old_doc.get(key)
        nv = new_doc.get(key)
        if ov != nv:
            diffs = True
            if nv is None and not after_complete:
                lines.append(f'? {label}: {_STARTER_NO_OBSERVATION}')
            else:
                lines.append(f'- {label}: {ov}')
                lines.append(f'+ {label}: {nv}')

    old_devs = {str(d.get('name') or ''): d for d in old_doc.get('devices') or ()}
    new_devs = {str(d.get('name') or ''): d for d in new_doc.get('devices') or ()}
    for name in sorted(old_devs.keys() | new_devs.keys()):
        od = old_devs.get(name)
        nd = new_devs.get(name)
        if od is None:
            diffs = True
            lines.append(f'+ Устройство: {name} ({nd.get("type_name") or ""})')
        elif nd is None:
            diffs = True
            missing = f'{missing_prefix} Устройство: {name} ({od.get("type_name") or ""})'
            lines.append(missing if after_complete else f'{missing} | {_STARTER_NO_OBSERVATION}')
        elif (od.get('parameters_changed'), od.get('bico_links'), od.get('drive_object_count')) != (
            nd.get('parameters_changed'), nd.get('bico_links'), nd.get('drive_object_count')
        ):
            diffs = True
            lines.append(f'@@ Устройство: {name} @@')
            lines.append(f'- DO={od.get("drive_object_count")} | Изменено={od.get("parameters_changed")} | BICO={od.get("bico_links")}')
            lines.append(f'+ DO={nd.get("drive_object_count")} | Изменено={nd.get("parameters_changed")} | BICO={nd.get("bico_links")}')

    old_dcc = {(str(u.get('device') or ''), str(u.get('name') or '')): u for u in old_doc.get('dcc_units') or ()}
    new_dcc = {(str(u.get('device') or ''), str(u.get('name') or '')): u for u in new_doc.get('dcc_units') or ()}
    for key in sorted(old_dcc.keys() - new_dcc.keys()):
        diffs = True
        missing = f'{missing_prefix} DCC-схема: {key[0]} / {key[1]}'
        lines.append(missing if after_complete else f'{missing} | {_STARTER_NO_OBSERVATION}')
    for key in sorted(new_dcc.keys() - old_dcc.keys()):
        diffs = True
        lines.append(f'+ DCC-схема: {key[0]} / {key[1]}')

    if not diffs:
        lines.append('Сводные показатели STARTER совпадают.')
    return '\n'.join(lines) + '\n'


def starter_semantic_diff(member, old_text, new_text, *, after_complete: bool = True):
    """Return a structured engineering diff for supported STARTER CSV/JSON artifacts.

    Question marks identify missing rows in incomplete exports. A blank
    artifact provides no coverage even when the version is marked complete.
    """
    if member in STARTER_SEMANTIC_MEMBERS and not (new_text or '').strip():
        after_complete = False
        new_text = ''
    try:
        if member == 'DRIVE_PARAMS.csv':
            return _diff_drive_params(old_text, new_text, after_complete=after_complete)
        if member == 'BICO_LINKS.csv':
            return _diff_bico_links(old_text, new_text, after_complete=after_complete)
        if member == 'TOPOLOGY.json':
            return _diff_topology_json(old_text, new_text, after_complete=after_complete)
        if member == 'STARTER_SUMMARY.json':
            return _diff_summary_json(old_text, new_text, after_complete=after_complete)
    except (ValueError, KeyError, TypeError, csv.Error):
        if not after_complete:
            return 'Структурированное сравнение недоступно. Удаление строк не подтверждено.\n'
    return text_diff(old_text, new_text)


def winccflex_comparable(member):
    path = Path(member or '')
    return (path.name in {'HMI_TAGS.csv','DISCRETE_ALARMS.csv','ANALOG_ALARMS.csv','CONNECTIONS.csv',
                          'TEXT_LISTS.csv','GRAPHIC_LISTS.csv'} or (path.parent.name=='screens' and path.suffix=='.json'))


def winccflex_semantic_diff(member, old_text, new_text, *, after_complete=True):
    """Match GUIDs and list ranges. Preserve duplicate rows as explicit conflicts."""
    path = Path(member)
    if not winccflex_comparable(member):
        return text_diff(old_text,new_text)
    def index(text):
        result = defaultdict(list)
        if not (text or '').strip():
            return result
        if path.suffix=='.json':
            stack = [json.loads(text.lstrip('\ufeff'))]
            while stack:
                node = stack.pop()
                stack.extend(node.get('controls') or ())
                result[node.get('Id') or node.get('ObjName') or '?'].append(
                    {k:v for k,v in node.items() if k!='controls'})
        else:
            for row in _parse_csv_rows(text.lstrip('\ufeff')):
                key = row.get('TagId') or row.get('Id') or row.get('MessageNumber') or row.get('ObjName') or '?'
                if path.name.endswith('_LISTS.csv'):
                    key += '/'+(row.get('rangeId') or str((row.get('RangeFrom'),row.get('RangeTo'))))
                result[key].append(row)
        return result

    try:
        before, after = index(old_text), index(new_text)
    except (ValueError,TypeError,AttributeError,csv.Error):
        return 'Не удалось сопоставить строки. Удаление не подтверждено.\n'+text_diff(old_text,new_text)
    changes, service, conflicts = [], [], []
    def show(value):
        return json.dumps(value,ensure_ascii=False,sort_keys=True)
    for key in sorted(before.keys() | after.keys()):
        old, new = before[key], after[key]
        if len(old)>1 or len(new)>1 or key=='?':
            conflicts.append(f'КОНФЛИКТ КЛЮЧА {key}\n− {show(old)}\n+ {show(new)}')
        elif not new:
            mark = '−' if after_complete and new_text.strip() else _STARTER_NO_OBSERVATION
            changes.append(f'{mark} {key} {show(old[0])}')
        elif not old:
            changes.append(f'+ {key} {show(new[0])}')
        else:
            a,b = old[0],new[0]
            for field in sorted(a.keys() | b.keys()):
                if a.get(field) != b.get(field):
                    target = service if field in ('IsUpToDate','CompileState','depth','SessionId','s7id','Internal') else changes
                    target.append(f'{key} · {b.get("ObjName","")} · {field}  {show(a.get(field))} → {show(b.get(field))}')
    if not (changes or service or conflicts):
        return 'Инженерные и служебные поля совпадают.'
    return '\n'.join([*conflicts,'Инженерные изменения',*changes,'Служебные изменения',*service])
