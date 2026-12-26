"""Lazy WinCC flexible hierarchy. Only the summary is read while opening."""
import json
from pathlib import Path

from coordinator.classic_legacy import path_key
from coordinator.client import list_status, status_sort_key
from coordinator.files import read_json, within
from coordinator.winccflex_catalog import winccflex_parse_completeness
from coordinator.winccflex_export import RESULT, SUMMARY
from .pack_payloads import payload_index, _index_bytes, _logical_ref
from ..workers.cancellation import check_cancelled


def catalog_winccflex_summaries(workspace, projects):
    rows = [p for p in projects if p.get('format')=='WINCC_FLEXIBLE' or (p.get('metadata') or {}).get('has_wincc_flex')]
    if not rows:
        return
    by_path = {}
    for status in list_status(workspace,limit=10000):
        check_cancelled()
        d = status.get('details') or {}
        if not status.get('sealed') or not d.get('winccflex_counts'):
            continue
        try:
            ref = d['receipt']
            receipt = read_json(within(workspace,ref['path']),64*1024**2,expected_sha256=ref['sha256'])
            if (receipt['job_id'] != status['job_id'] or receipt['audit'].get('verified') is not True
                    or receipt.get('native_verified') is not True or receipt['result']['schema'] != RESULT):
                continue
            key = path_key(receipt['request']['source']['path'])
            stamp = d.get('finished_utc') or status['updated_utc']
            item = (status_sort_key(status),len(receipt['result']['files']),stamp,status['state'])
            if key not in by_path or item[0] > by_path[key][0]:
                by_path[key] = item
        except (OSError,ValueError,TypeError,KeyError):
            continue
    for p in rows:
        item = by_path.get(path_key(p.get('path','')))
        if item:
            _,count,stamp,state = item
            p.update(winccflex_raw_count=count,winccflex_export_date=stamp,winccflex_raw_export_state=state)
            if not p.get('raw_count'):
                p.update(raw_count=count,export_date=stamp,raw_export_state=state,raw_complete=state=='SUCCEEDED')


def _open(workspace,pack,version,projects,library_root,lazy):
    from .pack_version import _source_project
    vid = version['version_id']
    if not library_root or version.get('project_pack_id',pack['project_pack_id']) != pack['project_pack_id']:
        raise ValueError('Выберите библиотеку и версию проекта WinCC flexible.')
    portable = version['locator']['kind']=='portable_bundle'
    refs,_ = payload_index(library_root,workspace,vid,selected=version,portable=portable)
    members = {}
    for name,ref in refs.items():
        if name=='RECEIPT.json':
            continue
        if not ref:
            raise ValueError('Неоднозначная ссылка RAW')
        member = _logical_ref(ref).removeprefix('winccflex/')
        if member in members:
            raise ValueError('Дубликат файла WinCC flexible')
        members[member] = ref
    summary = json.loads(_index_bytes(members['WINCCFLEX_SUMMARY.json']))
    if summary.get('schema') != SUMMARY:
        raise ValueError('Неверная схема WinCC flexible')
    source = dict(path='',format='WINCC_FLEXIBLE',exact_version='WINCC_FLEX_2008')
    source.update(version['metadata'].get('legacy_source') or {})
    project = _source_project(source,pack,projects)
    project.update(raw_count=len(members),_raw_deferred=lazy,project_pack_id=pack['project_pack_id'])
    coverage = winccflex_parse_completeness(summary)
    if version.get('completeness')=='PARTIAL':
        coverage = 'PARTIAL'
    raws = []

    def leaf(member, title, extra_meta=None):
        ref = members[member]
        # preview_raw validates membership and hashes the exact stream it displays.
        prefix = 'pack' if portable else 'legacy'
        meta = {prefix+'_library_root':str(library_root),prefix+'_version_id':vid,prefix+'_member':ref['relative_path'],
                'winccflex_member':member,'winccflex_parse_completeness':coverage,'evidence_status':'VERIFIED'}
        if portable:
            meta['pack_original_member'] = ref.get('original_member',ref['relative_path'])
        if extra_meta:
            meta.update(extra_meta)
        raw = dict(id=vid+':'+member,project_id=project['id'],project_name=project['name'],owner='WinCC flexible',
                   name=title,path=str(ref['source']),sha256=ref['sha256'],size=ref['bytes'],size_bytes=ref['bytes'],
                   acquired=version['exported_at'][:10],trust='VERIFIED',metadata=meta)
        raws.append(raw)
        return dict(id=raw['id'],name=title,kind='block',preview=raw,children=[])

    def branch(key,name,children,fields=()):
        return dict(id=vid+':'+key,kind='hmi',name=name,children=children,
                    preview=dict(title=name,fields=[(k,str(v)) for k,v in fields if v is not None]))

    panels = []
    for p in summary['panels']:
        base = 'panels/'+p['slug']+'/'
        dev = p.get('device') or {}
        screen_meta = {}
        if dev.get('ScreenSizeWidth') and dev.get('ScreenSizeHeight'):
            screen_meta = dict(screen_width=dev['ScreenSizeWidth'], screen_height=dev['ScreenSizeHeight'])
        screen_leaves = []
        seen_titles = {}
        for s in sorted(p.get('screens') or (), key=_screen_sort_key):
            label = _screen_title(s)
            seen_titles[label] = seen_titles.get(label, 0) + 1
            if seen_titles[label] > 1:
                label = f'{label} ({seen_titles[label]})'
            screen_leaves.append(leaf(base+s['file'], label, screen_meta))
        tree = [leaf(base+'CONNECTIONS.csv','Связи'),leaf(base+'HMI_TAGS.csv','Теги'),
                branch(base+'alarms','Аварии',[leaf(base+'DISCRETE_ALARMS.csv','Дискретные'),
                                               leaf(base+'ANALOG_ALARMS.csv','Аналоговые')]),
                branch(base+'screens','Экраны',screen_leaves),
                leaf(base+'TEXT_LISTS.csv','Текстовые списки'),leaf(base+'GRAPHIC_LISTS.csv','Графические списки'),
                branch(base+'scripts','VB-скрипты',[leaf(base+'SCRIPTS.json','Сохранённые тела и параметры')]+
                       [leaf(base+s['file'],s.get('name') or Path(s['file']).name) for s in p.get('scripts') or ()])]
        title = p.get('station') or dev.get('ObjName') or p['slug']
        panels.append(branch(base,title,tree,[('Модель',p.get('model')),('Профиль',p.get('device_profile')),
                      ('Версия',p.get('version')),('Языки',', '.join((p.get('languages') or {}).values())),
                      ('MDF',p.get('sql_db_version')),('Разбор',p.get('parse_completeness'))]))
    panels.extend([leaf('WINCCFLEX_SUMMARY.json','Сводка проекта'),leaf('WINCCFLEX_EXPORT_STATUS.json','Статус разбора')])
    root = branch('summary','WinCC flexible 2008 · '+project['name'],panels,[('Панелей',len(summary['panels'])),
                  ('Тегов',summary['counts']['tags']),('Аварий',summary['counts']['alarms']),('Разбор',coverage)])
    return dict(projects=[project],raws=[] if lazy else raws,artifacts={project['id']:[root]},deferred=lazy)


def _screen_sort_key(screen):
    name = str(screen.get('name') or '').casefold()
    try:
        num = int(screen.get('number'))
    except (TypeError, ValueError):
        return (1, 0, name)
    return (0, num, name) if num >= 0 else (1, num, name)


def _screen_title(screen):
    name = str(screen.get('name') or '')
    try:
        num = int(screen.get('number'))
    except (TypeError, ValueError):
        return name or 'Экран'
    if num < 0:
        return f'Шаблон · {name}' if name else 'Шаблон'
    return f'{num} · {name}' if name else f'Экран {num}'


def _parse_json_cell(value):
    text = str(value or '').strip()
    if not text or text[0] not in '{[':
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def _fmt_texts(value):
    doc = value if isinstance(value, dict) else _parse_json_cell(value)
    if not isinstance(doc, dict):
        return str(value or '')
    parts = []
    for lang, item in doc.items():
        if isinstance(item, str):
            txt = item.strip()
        elif isinstance(item, dict):
            txt = str(item.get('text') if item.get('text') is not None else item.get('preview', '')).strip()
        else:
            txt = ''
        if txt:
            parts.append(f'{lang}: {txt}')
    return ' / '.join(parts)


def _fmt_events_cell(value):
    from coordinator.ai_pack import _flex_events
    doc = value if isinstance(value, list) else _parse_json_cell(value)
    if not isinstance(doc, list):
        return str(value or '')
    return '; '.join(_flex_events(doc))


def _fmt_limits(value):
    doc = value if isinstance(value, list) else _parse_json_cell(value)
    if not isinstance(doc, list):
        return str(value or '')
    parts = []
    for item in doc:
        if not isinstance(item, dict):
            continue
        val = item.get('InternalValue')
        lbl = item.get('ObjName') or item.get('LimitType') or ''
        if val not in (None, ''):
            parts.append(f'{lbl}={val}' if lbl else str(val))
    return '; '.join(parts)


def _fmt_multiplex(value):
    doc = value if isinstance(value, list) else _parse_json_cell(value)
    if not isinstance(doc, list):
        return str(value or '')
    parts = []
    for item in doc:
        if not isinstance(item, dict):
            continue
        idx = item.get('ListIndex')
        target = item.get('tagName') or item.get('HmiTagId') or ''
        parts.append(f'[{idx}]→{target}' if idx is not None else str(target))
    return '; '.join(parts)


def _fmt_scaling(value):
    doc = value if isinstance(value, dict) else _parse_json_cell(value)
    if not isinstance(doc, dict):
        return str(value or '')
    slope = doc.get('slope')
    intercept = doc.get('intercept')
    if slope is None and intercept is None:
        return ''
    return f'k={slope:g}, b={intercept:g}' if isinstance(slope, (int, float)) and isinstance(intercept, (int, float)) else str(doc)


def _fmt_images(value):
    doc = value if isinstance(value, dict) else _parse_json_cell(value)
    if not isinstance(doc, dict):
        return str(value or '')
    parts = []
    for lang, item in doc.items():
        if not isinstance(item, dict):
            continue
        ext = item.get('FileExtension') or item.get('ImageType') or 'img'
        size = (item.get('Image') or item.get('OleStream') or {}).get('bytes')
        parts.append(f'{lang}: {ext}' + (f' ({size} Б)' if size else ''))
    return ' / '.join(parts)


def _fmt_folder(value):
    text = str(value or '').strip()
    if not text:
        return ''
    parts = [p for p in text.replace('\\', '/').split('/') if p]
    for idx, seg in enumerate(parts):
        if seg.lower() == 'hmitagfolder':
            return '/'.join(parts[idx + 1:])
    return text


def _fmt_bit(value):
    text = str(value or '').strip()
    return '' if text == '2147483647' else text


def _fmt_resolution(value):
    return {
        'direct': 'Прямой',
        'internal': 'Внутренний',
        'symbol_snapshot': 'Символ',
        'block_candidate': 'Кандидат DB',
        'verified_field': 'Подтверждён',
        'ambiguous': 'Неоднозначен',
        'unresolved': 'Не разрешён',
    }.get(str(value or ''), str(value or ''))


_CSV_SPECS = {
    'HMI_TAGS.CSV': (
        ('ObjName', 'Имя тега', None),
        ('Folder', 'Папка', _fmt_folder),
        ('dataType', 'Тип', None),
        ('connectionName', 'Связь', None),
        ('Address', 'Адрес', None),
        ('NormalizedAddress', 'Норм. адрес', None),
        ('Resolution', 'Статус', _fmt_resolution),
        ('FullNsName', 'Символ ПЛК', None),
        ('Comment', 'Комментарий', None),
        ('StartValue', 'Нач. знач.', None),
        ('Scaling', 'Масштаб', _fmt_scaling),
        ('Limits', 'Пределы', _fmt_limits),
        ('Multiplex', 'Мультиплекс', _fmt_multiplex),
        ('Events', 'События', _fmt_events_cell),
        ('ArrayCount', 'Массив', lambda v: '' if str(v or '') in ('', '1') else str(v)),
        ('CycleTime', 'Цикл', None),
    ),
    'CONNECTIONS.CSV': (
        ('ObjName', 'Связь', None),
        ('Driver', 'Драйвер', None),
        ('FullS7Name', 'Партнёр S7', None),
        ('Station', 'Станция', None),
        ('Partner', 'Партнёр', None),
        ('Subnet', 'Подсеть', None),
        ('Rack', 'Rack', None),
        ('Slot', 'Slot', None),
        ('BusAddressHigh', 'Адрес (ст.)', None),
        ('BusAddressLow', 'Адрес (мл.)', None),
        ('Active', 'Активна', None),
        ('OnlyRouting', 'Маршрутизация', None),
    ),
    'DISCRETE_ALARMS.CSV': (
        ('MessageNumber', '№', None),
        ('MessageClass', 'Класс', None),
        ('TriggerTag', 'Тег триггера', None),
        ('TriggerBitNumber', 'Бит', _fmt_bit),
        ('Texts', 'Текст аварии', _fmt_texts),
        ('AcknowledgeOnArrive', 'Квитирование', None),
        ('AcknowledgementReadTag', 'Тег квит. ПЛК', None),
        ('AcknowledgementReadBitNumber', 'Бит квит. ПЛК', _fmt_bit),
        ('AcknowledgementWriteTag', 'Тег квит. HMI', None),
        ('AcknowledgementWriteBitNumber', 'Бит квит. HMI', _fmt_bit),
    ),
    'ANALOG_ALARMS.CSV': (
        ('MessageNumber', '№', None),
        ('MessageClass', 'Класс', None),
        ('TriggerTag', 'Тег триггера', None),
        ('LimitType', 'Тип предела', None),
        ('InternalValue', 'Порог', None),
        ('LowerLimit', 'Нижний предел', None),
        ('HysteresisType', 'Гистерезис', None),
        ('Texts', 'Текст аварии', _fmt_texts),
    ),
    'TEXT_LISTS.CSV': (
        ('ObjName', 'Список', None),
        ('ListRange', 'Тип диапазона', None),
        ('RangeFrom', 'От', None),
        ('RangeTo', 'До', None),
        ('Texts', 'Тексты', _fmt_texts),
    ),
    'GRAPHIC_LISTS.CSV': (
        ('ObjName', 'Список', None),
        ('ListRange', 'Тип диапазона', None),
        ('RangeFrom', 'От', None),
        ('RangeTo', 'До', None),
        ('Images', 'Графика', _fmt_images),
    ),
}


def format_winccflex_csv(member, columns, rows):
    """Curate WinCC flexible CSV tables for human reading: drop raw SQL GUIDs and empty columns."""
    name = Path(str(member or '')).name.upper()
    spec = _CSV_SPECS.get(name)
    if not spec:
        return columns, rows, 0
    col_index = {col: idx for idx, col in enumerate(columns)}
    selected = []
    for raw_key, label, formatter in spec:
        if raw_key not in col_index:
            continue
        idx = col_index[raw_key]
        values = []
        has_value = False
        for row in rows:
            cell = row[idx] if idx < len(row) else ''
            formatted = formatter(cell) if formatter else str(cell or '')
            if formatted == '[]' or formatted == '{}':
                formatted = ''
            if formatted:
                has_value = True
            values.append(formatted)
        if has_value or len(selected) == 0:
            selected.append((label, values))
    if not selected:
        return columns, rows, 0
    clean_cols = [label for label, _ in selected]
    clean_rows = [[col_vals[r] for _, col_vals in selected] for r in range(len(rows))]
    hidden = max(0, len(columns) - len(clean_cols))
    return clean_cols, clean_rows, hidden


def _control_caption_translations(captions):
    """Extract per-language visible captions and first default text from a WinCC flexible control."""
    translations = {}
    first_text = ''
    for role in ('Text', 'TextOn', 'TextOff'):
        block = (captions or {}).get(role)
        if not isinstance(block, dict):
            continue
        for lang, item in block.items():
            if isinstance(item, str):
                txt = item.strip()
            elif isinstance(item, dict):
                txt = str(item.get('text') if item.get('text') is not None else item.get('preview', '')).strip()
            else:
                txt = ''
            if txt:
                translations.setdefault(lang, txt)
                if not first_text:
                    first_text = txt
    return first_text, translations


def _parse_winccflex_screen(doc, metadata=None):
    from coordinator.ai_pack import _flex_events
    metadata = metadata or {}
    name = str(doc.get('ObjName') or doc.get('Id') or 'Экран')
    number = doc.get('Number')
    subtype = str(doc.get('HmiSubType') or 'Screen')
    controls_rows = []
    canvas_items = []
    discovered_langs = set()
    missing_geom = 0
    total_controls = 0

    screen_events = _flex_events(doc.get('events') or ())
    if screen_events:
        controls_rows.append([name, 'Экран', '', '', '; '.join(screen_events), '', ''])

    stack = list(reversed(doc.get('controls') or ()))
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        stack.extend(reversed(node.get('controls') or ()))
        total_controls += 1
        cname = str(node.get('ObjName') or node.get('Id') or 'Элемент')
        ctype = str(node.get('HmiSubType') or 'Object')
        caption, translations = _control_caption_translations(node.get('captions'))
        discovered_langs.update(translations)
        caption_str = ' / '.join(f'{k}: {v}' for k, v in translations.items())
        bindings = node.get('bindings') or []
        anims = node.get('animations') or []
        tags = sorted({t.get('name') or t.get('Id') for d in (*bindings, *anims)
                       for t in (d.get('tags') or ()) if t.get('name') or t.get('Id')})
        events = _flex_events(node.get('events') or ())
        anim_names = [str(a.get('type') or '') for a in anims if a.get('type')]
        x, y = node.get('LocationX'), node.get('LocationY')
        w = node.get('SizeX') if node.get('SizeX') is not None else node.get('SizeWidth')
        h = node.get('SizeY') if node.get('SizeY') is not None else node.get('SizeHeight')
        geom_parts = []
        if x is not None and y is not None:
            geom_parts.append(f'x={x}, y={y}')
        if w is not None and h is not None:
            geom_parts.append(f'{w}×{h}')
        geom = ' · '.join(geom_parts)
        controls_rows.append([
            cname, ctype, caption_str, ', '.join(tags), '; '.join(events), ', '.join(anim_names), geom,
        ])
        if (isinstance(x, (int, float)) and isinstance(y, (int, float))
                and isinstance(w, (int, float)) and isinstance(h, (int, float))
                and w > 0 and h > 0 and x >= 0 and y >= 0 and len(canvas_items) < 250):
            canvas_items.append({
                'name': cname[:120],
                'type': ctype[:128],
                'text': caption[:200],
                'translations': translations,
                'tag_binding': ', '.join(tags)[:200],
                'left': float(x), 'top': float(y), 'width': float(w), 'height': float(h),
            })
        else:
            missing_geom += 1

    fields = [('Экран', name)]
    if number is not None:
        fields.append(('Номер блока', str(number)))
    fields.append(('Тип', subtype))
    fields.append(('Элементов управления', str(total_controls)))
    if doc.get('UsingTemplate') is not None:
        fields.append(('Использует шаблон', 'Да' if doc.get('UsingTemplate') else 'Нет'))

    result = {
        'hmi_screen': True,
        'fields': fields,
        'columns': ['Элемент', 'Тип', 'Подписи', 'Привязанные теги', 'События', 'Анимации', 'Геометрия'] if controls_rows else [],
        'rows': controls_rows,
        'message': '' if controls_rows else 'На этом экране нет элементов управления и событий.',
    }
    if canvas_items:
        sw = metadata.get('screen_width')
        sh = metadata.get('screen_height')
        result['hmi_canvas'] = {
            'items': canvas_items,
            'screen_width': float(sw) if isinstance(sw, (int, float)) and sw > 0 else None,
            'screen_height': float(sh) if isinstance(sh, (int, float)) and sh > 0 else None,
            'languages': sorted(discovered_langs),
            'missing_geometry': missing_geom,
            'limited': total_controls > len(canvas_items) + missing_geom,
        }
    return result


def parse_winccflex_json(text, member, metadata=None):
    """Build structured engineering cards and tables for WinCC flexible JSON artifacts."""
    try:
        doc = json.loads((text or '').lstrip('\ufeff'))
    except (ValueError, TypeError) as exc:
        return {'fields': [], 'columns': [], 'rows': [], 'message': f'Не удалось разобрать JSON: {exc}'}

    path = Path(str(member or ''))
    upper = path.name.upper()
    if 'screens' in [p.lower() for p in path.parts[:-1]] and isinstance(doc, dict):
        return _parse_winccflex_screen(doc, metadata)

    if upper == 'WINCCFLEX_SUMMARY.JSON' and isinstance(doc, dict):
        counts = doc.get('counts') or {}
        fields = [
            ('Полнота разбора', str(doc.get('parse_completeness') or '—')),
            ('Панелей', str(counts.get('panels', len(doc.get('panels') or ())))),
            ('Связей', str(counts.get('connections', 0))),
            ('Тегов', str(counts.get('tags', 0))),
            ('Аварий', str(counts.get('alarms', 0))),
            ('Экранов', str(counts.get('screens', 0))),
            ('Элементов на экранах', str(counts.get('controls', 0))),
            ('VB-скриптов', str(counts.get('scripts', 0))),
            ('Ошибок разбора', str(doc.get('parse_errors_count', len(doc.get('parse_errors') or ())))),
        ]
        rows = []
        for p in doc.get('panels') or ():
            dev = p.get('device') or {}
            pc = p.get('counts') or {}
            rows.append([
                str(p.get('slug') or ''),
                str(p.get('station') or dev.get('ObjName') or ''),
                str(p.get('device_profile') or ''),
                str(p.get('model') or ''),
                str(p.get('version') or ''),
                ', '.join((p.get('languages') or {}).values()),
                str(p.get('sql_db_version') or ''),
                str(pc.get('connections', '')),
                str(pc.get('tags', '')),
                str(pc.get('alarms', '')),
                str(pc.get('screens', '')),
                str(pc.get('scripts', '')),
                str(p.get('parse_completeness') or ''),
            ])
        return {
            'fields': fields,
            'columns': ['Панель', 'Станция / имя', 'Профиль', 'Модель', 'Версия', 'Языки', 'MDF',
                        'Связи', 'Теги', 'Аварии', 'Экраны', 'Скрипты', 'Полнота'] if rows else [],
            'rows': rows,
            'message': '',
        }

    if upper == 'WINCCFLEX_EXPORT_STATUS.JSON' and isinstance(doc, dict):
        errors = doc.get('parse_errors') or []
        fields = [
            ('Полнота разбора', str(doc.get('parse_completeness') or ('PARTIAL' if errors else 'COMPLETE'))),
            ('SQL Server', str(doc.get('sql_version') or '—')),
            ('Очистка SQL подтверждена', 'Да' if doc.get('cleanup_proven') else 'Нет'),
            ('Исходник не изменён', 'Да' if doc.get('source_unchanged') else 'Нет'),
            ('Ошибок разбора', str(doc.get('parse_errors_count', len(errors)))),
        ]
        if doc.get('remaining'):
            fields.append(('Панели с замечаниями', ', '.join(str(x) for x in doc['remaining'])))
        if doc.get('known_limitations'):
            fields.append(('Ограничения схемы', '; '.join(str(x) for x in doc['known_limitations'])))
        rows = [
            [str(e.get('panel') or ''), str(e.get('stage') or ''), str(e.get('object_id') or ''), str(e.get('message') or '')]
            for e in errors if isinstance(e, dict)
        ]
        return {
            'fields': fields,
            'columns': ['Панель', 'Этап', 'Объект', 'Сообщение'] if rows else [],
            'rows': rows,
            'message': '' if rows else 'Ошибок разбора не обнаружено.',
        }

    if upper == 'SCRIPTS.JSON' and isinstance(doc, list):
        rows = []
        for s in doc:
            if not isinstance(s, dict):
                continue
            params = ', '.join(
                f"{p.get('ParameterName') or ''} ({p.get('Direction') or ''})".strip()
                for p in (s.get('parameters') or ())
            )
            rows.append([str(s.get('ObjName') or ''), str(s.get('file') or ''), params])
        return {
            'fields': [('VB-скриптов', str(len(rows)))],
            'columns': ['Скрипт', 'Файл', 'Параметры'] if rows else [],
            'rows': rows,
            'message': '' if rows else 'В этой панели VB-скрипты отсутствуют.',
        }

    # Generic fallback for any other WinCC flexible JSON artifact (e.g. PANEL_PASSPORT.json)
    pending = [('', doc)]
    rows = []
    while pending and len(rows) < 5000:
        key_path, val = pending.pop()
        if isinstance(val, dict) and val:
            pending.extend((f'{key_path}/{k}' if key_path else str(k), v) for k, v in reversed(list(val.items())))
        elif isinstance(val, list) and val:
            pending.extend((f'{key_path}[{i + 1}]', v) for i, v in reversed(list(enumerate(val))))
        else:
            rows.append([key_path or 'Значение', '' if val is None else 'Да' if val is True else 'Нет' if val is False else str(val)])
    return {'fields': [], 'columns': ['Параметр', 'Значение'], 'rows': rows, 'message': ''}


def open_lazy_winccflex_version(workspace,pack,version,projects,library_root=None):
    return _open(workspace,pack,version,projects,library_root,True)


def load_full_winccflex_version(workspace,pack,version,projects,library_root=None):
    return _open(workspace,pack,version,projects,library_root,False)
