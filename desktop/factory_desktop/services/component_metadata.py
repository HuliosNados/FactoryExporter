"""Receipt-backed component facts and their human presentation; no Siemens calls."""
import csv
import io
import re

_INTERNAL = re.compile(r'^(?:[cop]\d*_[0-9a-f]{16,}|[0-9a-f]{24,})$', re.I)
_CPU_MODEL = re.compile(r'(?:CPU\s+\d[\w ./+-]*|IM\d[\w ./+-]*\sCPU)', re.I)


def text_value(value):
    return value.strip() if isinstance(value, str) else ''


def present_component(component):
    kind = component.get('kind', 'PLC')
    plc = kind == 'PLC'
    trusted = component.get('confidence') in ('VERIFIED', 'PROVEN')
    name = text_value(component.get('project_name') or component.get('name'))
    if name == component.get('id') or _INTERNAL.fullmatch(name):
        name = ''
    model = text_value(component.get('model')) if trusted else ''
    article = text_value(component.get('article')) if trusted else ''
    family = text_value(component.get('family')) if trusted else ''
    title = model or (('CPU' if plc else 'HMI') + ' · артикул ' + article if article else '')
    title = title or name or ('Контроллер' if plc else 'HMI' if kind == 'HMI' else 'Компонент')
    subtitle = ' · '.join(v for v in (name, family) if v and v != title) if model else (
        'Модель CPU не определена' if plc else 'Модель не определена')
    tips = ['Компонент входит в Project Pack родительского проекта.']
    if article: tips.append('Артикул Siemens: ' + article)
    if trusted and component.get('firmware'): tips.append('Прошивка: ' + component['firmware'])
    if component.get('provenance'): tips.append('Источник: ' + str(component['provenance']))
    if component.get('id'): tips.append('ID: ' + str(component['id']))
    return {'title': title, 'subtitle': subtitle, 'tooltip': '\n'.join(tips)}


def tia_component(obj, objects, provenance):
    identifier = obj['object_id']
    native = str(obj.get('software_native_type') or obj.get('native_type') or '')
    role = obj.get('role')
    kind = 'HMI' if role == 'HMI' or '.Hmi.' in native else 'Drive' if 'Drive' in native else 'PLC'
    attrs = obj.get('attributes') or {}
    name = text_value(obj.get('name')) or text_value(attrs.get('Name'))
    facts = {'id': identifier, 'name': name, 'project_name': name, 'kind': kind,
             'model': '', 'family': '', 'article': '', 'firmware': '',
             'provenance': provenance, 'confidence': 'VERIFIED'}
    # Only the owner and its exact hardware ancestry, never another unit on a station.
    seen = set()
    current = obj
    while current and current.get('object_id') not in seen:
        seen.add(current.get('object_id'))
        attrs = current.get('attributes') or {}
        for target, keys in (('model', ('Model', 'TypeName')), ('family', ('Family',)),
                             ('article', ('OrderNumber',)), ('firmware', ('FirmwareVersion',))):
            if not facts[target]:
                facts[target] = next((text_value(attrs.get(k)) for k in keys if text_value(attrs.get(k))), '')
        type_id = text_value(attrs.get('TypeIdentifier'))
        if not facts['article'] and type_id.startswith('OrderNumber:'):
            facts['article'] = type_id[len('OrderNumber:'):].split('/', 1)[0]
        parent = objects.get(current.get('parent_id'))
        # Device/station siblings are not evidence for a CPU or HMI model.
        if parent and parent.get('role') in ('STATION_DEVICE', 'PROJECT'):
            break
        current = parent
    return facts


def classic_components(prior):
    from pathlib import Path
    from coordinator.classic_legacy import path_key
    from coordinator.files import within
    from .classic_history import _read_pinned, _csv_text, STATUS_LIMIT
    path = within(prior['output'], 'STEP7_PROGRAM_INSTANCES.csv')
    ref = (prior['members'].get(path_key(path))
           or prior['members'].get(path_key(Path(prior['output']) / 'STEP7_PROGRAM_INSTANCES.csv')))
    if not ref:
        return []
    data = _read_pinned(path, ref['sha256'], STATUS_LIMIT)
    if len(data) != ref['bytes']:
        raise ValueError('CLASSIC_COMPONENT_SIZE_CHANGED')
    components = {}
    for row in csv.DictReader(io.StringIO(_csv_text(data), newline='')):
        identifier = row.get('ControllerId')
        if not identifier or row.get('IdentityStatus') != 'PROVEN':
            continue
        name = row.get('ControllerDisplay') or row.get('ModuleName') or ''
        hardware_name = text_value(row.get('ModuleName'))
        model = hardware_name if _CPU_MODEL.fullmatch(hardware_name) else ''
        components.setdefault(identifier, {'id': identifier, 'name': name, 'project_name': name,
            'kind': 'PLC', 'model': model, 'family': '', 'article': row.get('OrderNumber') or '',
            'firmware': '', 'confidence': 'VERIFIED', 'provenance': 'STEP7_PROGRAM_INSTANCES.csv'})
    return list(components.values())
