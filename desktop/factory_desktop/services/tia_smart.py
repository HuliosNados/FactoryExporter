"""Read-only TIA engineering projection over authenticated export inventory.

It does not infer parentage from filenames, construct unsupported network links,
or mutate XML. Any XML bytes are read only on demand via the sealed RAW reader.
"""
from __future__ import annotations

import re
import json
from collections import defaultdict
import xml.etree.ElementTree as ET

MAX_XML_STRUCTURE_BYTES = 16 * 1024 * 1024
MAX_EMBEDDED_CHILDREN = 3000


def _tail(value):
    return str(value or '').split('.')[-1]


def _kind(raw):
    meta = raw.get('metadata') or {}
    native = str(meta.get('tia_native_type') or '')
    low = native.casefold()
    role = str(meta.get('tia_role') or '').casefold()
    if 'communication' in low or 'subnet' in low or 'network' in low or '.connection' in low:
        return 'network'
    if role == 'native_hardware_export' or '.hw.' in low or '.hardware.' in low:
        return 'hardware'
    if 'plctagtable' in low or ('.tagtable' in low and '.hmi.' not in low):
        return 'plc_tag_table'
    if 'plctag' in low and 'table' not in low:
        return 'plc_tag'
    if '.sw.types.' in low or low.endswith(('.plctype','.plcudt','.udt')):
        return 'udt'
    if '.blocks.' in low or 'codeblock' in low:
        if any(part in low for part in ('globaldb','instancedb','arraydb','datablock')):
            return 'db'
        if any(part in low for part in ('plcudt','datatype','udt')):
            return 'udt'
        if any(low.endswith('.' + part) for part in ('plcob','plcfb','plcfc','plcsfb','plcsfc','ob','fb','fc')):
            return 'block'
        return 'block'
    if '.hmi.' in low or 'screen' in low and 'hmi' in str(raw.get('owner') or '').lower():
        if 'screen' in low or '.window' in low:return 'hmi_screen'
        if 'tagtable' in low:return 'hmi_tag_table'
        if '.tag' in low:return 'hmi_tag'
        if 'script' in low:return 'hmi_script'
        if 'textlist' in low:return 'hmi_text_list'
        if 'connection' in low:return 'network'
        return 'hmi_other'
    if 'hmi' in str(raw.get('owner') or '').casefold() and meta.get('tia_inventory_status') == 'VERIFIED':
        return 'hmi_other'
    return 'other'



def inventory_provenance(obj, objects):
    """Record only owner ancestors established by the authenticated inventory."""
    lineage=[];seen={obj.get('object_id')};parent=obj.get('parent_id')
    while parent is not None and len(lineage)<64:
        if parent in seen or parent not in objects:
            break
        seen.add(parent);record=objects[parent]
        lineage.append({'object_id':parent,'name':record.get('name') or '',
                        'native_type':record.get('native_type') or ''})
        parent=record.get('parent_id')
    return list(reversed(lineage))


def _node(kind, identifier, name, children=None, fields=None, **extras):
    return {'kind': kind,'id':identifier,'name':str(name),
            'children':children if children is not None else [],
            'preview':dict(title=str(name),fields=list(fields or [])),**extras}


def _leaf(raw, *, expandable=False, label=None):
    meta=raw.get('metadata') or {}
    native=meta.get('tia_native_type') or ''
    fields=[('Тип объекта', _tail(native)), ('Источник',raw.get('name',''))]
    if meta.get('tia_native_path'):fields.append(('Путь в TIA',meta['tia_native_path']))
    if raw.get('sha256'):fields.append(('SHA-256',raw['sha256']))
    item=_node('block',raw['id'],label or raw['name'],fields=fields)
    item['preview']=raw
    if expandable and str(raw.get('path') or '').lower().endswith('.xml'):
        item['lazy']={'kind':'tia_xml_members','raw':raw}
    return item


def _ancestor(raw, native_part):
    """Only the inventory's verified ancestor chain may establish a table owner."""
    for row in reversed((raw.get('metadata') or {}).get('tia_lineage') or []):
        if native_part in str(row.get('native_type') or '').casefold():
            return row
    return None


def _named_group(parent, label, key, icon=None):
    groups=parent.setdefault('_groups',{})
    if key not in groups:
        group=_node('tia_group',key,label)
        groups[key]=group
        parent['children'].append(group)
    return groups[key]


def _cleanup(nodes):
    for node in nodes:
        node.pop('_groups',None)
        _cleanup(node['children'])


def project_tree(raws):
    """Build a virtual project hierarchy with no file I/O or parent guesses.

    Calling this for an imported TIA version uses the same pinned inventory
    fields as the direct workspace version. Every RAW remains addressable.
    """
    roots={}
    archive=[]
    # A generic Connection XML without an IP, protocol, subnet or partner in
    # its verified inventory is NOT a useful network engineering overview.
    # Keep it in miscellaneous originals until more detailed export evidence
    # is available; no XML is discarded or reclassified as an actual link.
    NETWORK_META_KEYS = ('ip_address', 'ipv4', 'tia_ip_address',
                         'tia_subnet', 'network_name', 'tia_protocol',
                         'tia_partner', 'partner_name', 'tia_interfaces')
    def has_network_evidence(meta):
        return any(str(meta.get(key) or '').strip() for key in NETWORK_META_KEYS)

    def section(name, key, icon):
        return roots.setdefault(key,_node('tia_section',key,name,fields=[('Раздел',name)]))
    for raw in raws:
        meta=raw.get('metadata') or {}
        kind=_kind(raw)
        owner_id=meta.get('controller_or_hmi_id')
        owner_name=str(meta.get('tia_owner_name') or '').strip()
        is_hmi=kind.startswith('hmi_') or (kind=='network' and 'Hmi.' in str(meta.get('tia_native_type') or ''))
        if kind=='hardware':
            top=section('Аппаратная конфигурация','tia:hardware','cpu')
            grouping='Устройства и аппаратные экспорты'
        elif kind=='network':
            if has_network_evidence(meta):
                top=section('Сети и интерфейсы','tia:networks','network')
                grouping='Объекты с подтверждёнными параметрами'
            else:
                archive.append(raw)
                continue
        elif is_hmi:
            top=section('HMI','tia:hmi','monitor')
            grouping=None
        elif kind in ('plc_tag','plc_tag_table','block','db','udt'):
            top=section('Контроллеры PLC','tia:plc','cpu')
            grouping=None
        else:
            top=section('Прочие объекты','tia:others','folder')
            grouping='Без установленной принадлежности'
        # A machine-generated owner ID is not an engineer-readable device name.
        # Keep the source in its real engineering section until an actual owner
        # label is exported.  Never synthesize a device from its identifier.
        if owner_id and owner_name:
            top=_named_group(top,owner_name,'tia:owner:'+str(owner_id))
        if kind in ('plc_tag','plc_tag_table'):
            table=_ancestor(raw,'plctagtable') if kind=='plc_tag' else None
            if table:
                # The tag is present in its table, so it doesn't need a
                # redundant navigation child. Its original file remains
                # accessible in a collapsed source group below.
                archive.append(raw)
                continue
            top=_named_group(top,'Таблицы тегов','tia:plc:tags')
            if kind=='plc_tag_table':
                top=_named_group(top,raw['name'], 'tia:table:'+str(raw.get('object_id') or raw['id']))
                top['_table_raw']=raw
                # The table itself is clickable; no extra 'Overview XML' level.
                continue
            top=_named_group(top,'Теги без установленной таблицы','tia:tags:unassigned')
        elif kind in ('block','db','udt'):
            group={'block':'Программные блоки · OB/FB/FC', 'db':'Блоки данных · DB','udt':'Типы данных · UDT'}[kind]
            top=_named_group(top,group,'tia:'+kind)
            # A proven Openness BlockGroup is preserved as a real subgroup.
            ancestor=_ancestor(raw,'plcblockgroup')
            if ancestor and ancestor.get('name'):
                top=_named_group(top,ancestor['name'],'tia:blockgroup:'+str(ancestor.get('object_id')))
        elif kind in ('hmi_screen','hmi_tag','hmi_tag_table','hmi_script','hmi_text_list','hmi_other'):
            if kind=='hmi_tag' and _ancestor(raw,'hmi.tag.tagtable'):
                archive.append(raw)
                continue
            native_low = str(meta.get('tia_native_type') or '').casefold()
            if kind == 'hmi_other' and (
                native_low.endswith('.cycle')
                or '.cycle.' in native_low
                or 'multilingualgraphic' in native_low
                or native_low.endswith('.graphiclist')
            ):
                # WinCC clock cycles and graphic asset definitions are routine
                # boilerplate rather than engineering navigation items; keep
                # their verified XMLs addressable inside the RAW archive.
                archive.append(raw)
                continue
            group={
                'hmi_screen':'Экраны',
                'hmi_tag':'Таблицы тегов HMI',
                'hmi_tag_table':'Таблицы тегов HMI',
                'hmi_script':'Скрипты (VBScript)',
                'hmi_text_list':'Списки текстов',
                'hmi_other':'Прочие HMI-объекты',
            }[kind]
            top=_named_group(top,group,'tia:'+group)
            if kind=='hmi_tag_table':
                top=_named_group(top,raw['name'],'tia:hmi:table:'+str(raw.get('object_id') or raw['id']))
                top['_table_raw']=raw
                continue
            elif kind=='hmi_tag':
                top=_named_group(top,'Без установленной таблицы','tia:hmi:unassigned')
        elif grouping:
            top=_named_group(top,grouping,'tia:group:'+kind)
        # DB/UDT fields and HMI controls are rendered directly in the right-hand
        # engineering table; avoid spawning hundreds of raw XML elements in the tree.
        top['children'].append(_leaf(raw,expandable=False))
    result=[roots[key] for key in ('tia:plc','tia:hardware','tia:networks','tia:hmi','tia:others')
            if key in roots and roots[key]['children']]
    if archive:
        result.append(_node('tia_archive', 'tia:archive', 'Исходные файлы RAW (архив)',
                            children=[_leaf(raw) for raw in archive],
                            fields=[('Сохранённых файлов RAW', str(len(archive)))]))

    def upgrade_tables(nodes):
        for node in nodes:
            raw=node.pop('_table_raw',None)
            if raw is not None:
                node['kind']='block'
                node['id']=raw['id']
                node['preview']=raw
                # Tag table contents are already shown as searchable rows.
                # Standalone originals are available from the RAW archive.
            upgrade_tables(node['children'])
    upgrade_tables(result)
    _cleanup(result)
    def count(node):
        """Populate clickable inventory summaries without reading the XML members."""
        if node['kind']=='block':
            return 1
        children = node.get('children', ())
        total = sum(count(child) for child in children)
        if node['kind'] in ('tia_section','tia_group'):
            preview = node['preview']
            preview['fields'] = [('Сохранённых файлов RAW', str(total))]
            preview['columns'] = ['Имя', 'Тип', 'Группа / владелец']
            preview['rows'] = []
            preview['row_targets'] = []
            for child in children:
                meta = child['preview'].get('metadata') or {}
                owner = meta.get('tia_owner_name') or child['preview'].get('owner') or node['name']
                kind = _tail(meta.get('tia_native_type')) or 'Группа'
                preview['rows'].append([child['name'], kind, owner])
                preview['row_targets'].append({key: child[key] for key in ('id', 'kind')})
        return total
    for node in result:
        count(node)
    return result


def _local(tag):
    return tag.rsplit('}',1)[-1] if isinstance(tag,str) else ''


def _attrs(element):
    section=next((e for e in element if _local(e.tag)=='AttributeList'),None)
    if section is None:return {}
    result={}
    for child in section:
        if len(child)==0 and child.text and child.text.strip():
            result.setdefault(_local(child.tag),[]).append(child.text.strip()[:2000])
    return {key:val[0] for key,val in result.items() if len(val)==1}


def _find_root(document, selector):
    for node in document.iter():
        if _local(node.tag).casefold().endswith(selector.casefold()):return node
    return None


def _aml_view(xml_text):
    """Reuse the AutomationML parser to display stations, modules and saved subnets."""
    from coordinator.ai_pack import parse_hardware_aml

    hardware = parse_hardware_aml(xml_text)
    rows = []
    for station in hardware['stations']:
        rows.append([station['name'], '', '', station['type_id'], ', '.join(station['ips']), '', ''])
        for module in station['modules']:
            rows.append([station['name'], module['slot'], module['name'], module['type_id'],
                         ', '.join(module['addresses']), module['io_range'], ', '.join(module['params'])])
    for subnet in hardware['subnets']:
        rows.append([subnet['name'], '', '', subnet['type'], '', '', 'Подсеть'])
    return {'fields': [('Станций', str(len(hardware['stations']))),
                       ('Подсетей', str(len(hardware['subnets'])))],
            'columns': ['Станция / подсеть', 'Слот', 'Модуль', 'MLFB / тип', 'IP', 'Адреса I/O', 'Параметры'],
            'rows': rows[:MAX_EMBEDDED_CHILDREN], 'children': [],
            'message': hardware.get('error') or ('' if rows else 'Станции и подсети в AutomationML не обнаружены.')}


def _interface_view(sections):
    """Format the shared parser's flattened nested fields and explicit S7 offsets."""
    fields = ('name', 'data_type', 'section', 'offset', 'start_value', 'remanence', 'comment')
    rows = [[section if field == 'section' else member.get(field, '') for field in fields]
            for section, members in sections.items() for member in members]
    return (['Имя', 'Тип данных', 'Раздел', 'Адрес S7', 'Начальное значение', 'Retain', 'Комментарий'],
            rows[:MAX_EMBEDDED_CHILDREN])


def parse_document(xml_text, native_type=''):
    """Extract a bounded engineering projection. Never executes network logic.

    Returns fields, tables and virtual descendants; preserves raw XML separately.
    """
    if len(xml_text.encode('utf-8'))>MAX_XML_STRUCTURE_BYTES:
        return {'message':'XML слишком велик для структурированного просмотра; исходный файл доступен отдельно.','fields':[], 'children':[]}
    # Refuse document type declarations/entities: no external resolution or entity expansion.
    if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', xml_text, re.I):
        return {'message':'XML с DTD/ENTITY недоступен для структурного просмотра. Оригинал сохранён.', 'fields':[], 'children':[]}
    try:doc=ET.fromstring(xml_text)
    except (ET.ParseError,ValueError) as exc:
        return {'message':'XML не удалось разобрать: '+str(exc), 'fields':[], 'children':[]}
    kind=_tail(native_type).casefold()
    if _local(doc.tag) == 'CAEXFile':
        return _aml_view(xml_text)
    header=_find_root(doc,native_type.rsplit('.',1)[-1]) if native_type else None
    if header is None:
        header=next((e for e in doc.iter() if _local(e.tag).startswith(('SW.','Hmi.'))),None)
    if header is None:return {'fields':[], 'children':[], 'message':'Поддерживаемые инженерные поля в этом XML не обнаружены.'}
    attrs=_attrs(header)
    fields=[(label,attrs[key]) for key,label in (
        ('Name','Имя'),('Number','Номер блока'),('ProgrammingLanguage','Язык'),
        ('DataTypeName','Тип данных'),('LogicalAddress','Адрес PLC'),
        ('Comment','Комментарий'),('Author','Автор'),
        ('Address','Адрес'),('IpAddress','IPv4-адрес'),('SubnetMask','Маска сети'),
        ('PortNumber','Номер порта'),('ConnectionType','Тип соединения'),
        ('NetworkName','Сеть'),('DeviceName','Устройство'),('OrderNumber','Артикул'),
        ('InterfaceName','Интерфейс')) if key in attrs]
    children=[];columns=[];rows=[];network_rows=[]
    visual_extras={}
    is_tag_table='tagtable' in kind or 'tagtable' in _local(header.tag).casefold()
    if is_tag_table:
        for e in header.iter():
            typ=_local(e.tag).casefold()
            if typ not in ('sw.tags.plctag','hmi.tag.tag','sw.controllertag'):continue
            vals=_attrs(e)
            if len(rows)>=MAX_EMBEDDED_CHILDREN:break
            rows.append([vals.get('Name',''),vals.get('LogicalAddress',''),vals.get('DataTypeName',''),vals.get('Comment','')])
            label=vals.get('Name') or 'Тег '+str(len(rows))
            children.append(_node('tia_tag',f'tia:embedded:{len(rows)}',label,
                fields=[('Имя',label),('Адрес PLC',vals.get('LogicalAddress') or 'Не указан'),('Тип данных',vals.get('DataTypeName') or 'Не указан'),
                        ('Комментарий',vals.get('Comment') or 'Нет комментария')]))
        columns=['Имя','Адрес PLC','Тип данных','Комментарий']
    if 'hmi.screen' in _local(header.tag).casefold() or ('screen' in kind and 'hmi' in native_type.casefold()):
        visual_extras['hmi_screen'] = True
        elements=[]
        lists=[e for e in header.iter() if _local(e.tag)=='ObjectList']
        for listing in lists:
            for element in listing:
                typ=_local(element.tag)
                if not (typ.startswith('Hmi.') or typ.startswith('HMI.')):continue
                if len(elements)>=MAX_EMBEDDED_CHILDREN:break
                properties=_attrs(element)
                name=properties.get('Name') or typ.rsplit('.',1)[-1]+' '+str(len(elements)+1)
                elements.append([name,typ])
                children.append(_node('tia_hmi_element','tia:hmi-element:'+str(len(elements)),name,
                    fields=[('Тип элемента',typ),('Имя',name),
                            ('XML-источник','Сохранённый экспорт экрана')]))
        if elements:
            fields.append(('Элементов экрана в XML',str(len(elements))))
        from .tia_visual import extract_hmi_screen
        hmi_canvas = extract_hmi_screen(header)
        if hmi_canvas:
            visual_extras['hmi_canvas'] = hmi_canvas
        if elements and not columns:
            columns=['Элемент','Тип'];rows=elements

    if 'block' in _local(header.tag).casefold() or kind in ('plcfb','plcfc','plcob','globaldb','instancedb','plcudt'):
        from .tia_visual import extract_block_networks
        network_graphs = extract_block_networks(header, attrs.get('ProgrammingLanguage',''))
        if network_graphs:
            visual_extras['network_graphs'] = network_graphs
        units=[e for e in header.iter() if _local(e.tag).endswith('CompileUnit')]
        if units:
            fields.append(('Сетей в XML',str(len(units))))
            for ix,unit in enumerate(units[:MAX_EMBEDDED_CHILDREN],1):
                unit_attrs=_attrs(unit)
                source=next((e for e in unit.iter() if _local(e.tag)=='NetworkSource'),None)
                formats=list(dict.fromkeys(_local(e.tag) for e in source)) if source is not None else []
                names=unit_attrs.get('Name') or unit_attrs.get('Title') or 'Сеть '+str(ix)
                # Count only explicit FlgNet objects, never inferred ladder wiring.
                parts=sum(1 for e in source.iter() if _local(e.tag)=='Part') if source is not None else 0
                accesses=sum(1 for e in source.iter() if _local(e.tag)=='Access') if source is not None else 0
                wires=sum(1 for e in source.iter() if _local(e.tag)=='Wire') if source is not None else 0
                evidence=bool(parts or accesses or wires)
                if evidence:
                    network_rows.append([str(ix),names,', '.join(formats) or 'XML',
                                         str(parts + accesses),str(wires)])
                children.append(_node('tia_network',f'tia:network:{ix}',names,
                    fields=[('Номер',str(ix)),('Формат',', '.join(formats) or 'Не определён'),
                            ('Операции/операнды в XML',str(parts + accesses) if evidence else 'Не установлены'),
                            ('Соединения в XML',str(wires) if evidence else 'Не установлены'),
                            ('Источник', 'XML блока; логика не интерпретирована')]))
        declarations=[]
        for section in header.iter():
            if _local(section.tag)!='Section':continue
            for member in section:
                if _local(member.tag)!='Member':continue
                if len(declarations)>=MAX_EMBEDDED_CHILDREN:break
                declarations.append([member.get('Name',''),member.get('Datatype',''),section.get('Name','')])
        if declarations:
            fields.append(('Объявлений интерфейса',str(len(declarations))))
            if not columns:columns=['Имя','Тип данных','Раздел'];rows=declarations
    # Reuse the same engineering parsers as AI Knowledge Pack. The XML
    # inventory remains available for object navigation and source verification.
    from coordinator.ai_pack import (
        parse_db_block, parse_hmi_screen, parse_hmi_tag, parse_hmi_textlist,
        parse_hmi_vbscript, parse_logic_block, parse_plc_tag,
    )
    header_type = _local(header.tag)
    if header_type in ('SW.Blocks.OB', 'SW.Blocks.FB', 'SW.Blocks.FC'):
        logic = parse_logic_block(xml_text)
        if logic:
            visual_extras['logic'] = logic
            if logic['interface']:
                columns, rows = _interface_view(logic['interface'])
    elif header_type in ('SW.Blocks.GlobalDB', 'SW.Blocks.InstanceDB', 'SW.Types.PlcStruct',
                         'SW.Types.PlcType', 'SW.Types.UDT'):
        block = parse_db_block(xml_text)
        if block and block['sections']:
            columns, rows = _interface_view(block['sections'])
            fields.append(('Компоновка памяти', block['memory_layout']))
    elif header_type in ('SW.Tags.PlcTag', 'Hmi.Tag.Tag'):
        tag = (parse_hmi_tag if header_type == 'Hmi.Tag.Tag' else parse_plc_tag)(xml_text)
        if tag:
            labels = {'name': 'Имя', 'address': 'Адрес PLC', 'data_type': 'Тип данных',
                      'comment': 'Комментарий', 'connection': 'Соединение', 'scaling': 'Масштабирование',
                      'start_value': 'Начальное значение', 'persistency': 'Сохранение',
                      'multiplex': 'Мультиплексирование'}
            extra = dict(fields)
            extra.update((label, tag[key]) for key, label in labels.items() if tag.get(key))
            fields = list(extra.items())
    elif header_type.startswith('Hmi.Screen.'):
        visual_extras['hmi_screen'] = True
        screen = parse_hmi_screen(xml_text)
        if screen and screen['controls']:
            raw_columns = ['Элемент', 'Подпись', 'Теги', 'События', 'Анимации']
            raw_rows = [[item['kind'], item['label'], ', '.join(map(str, item['tags'])),
                         ' · '.join(map(str, item['events'])), ' · '.join(map(str, item['animations']))]
                        for item in screen['controls'][:MAX_EMBEDDED_CHILDREN]]
            keep = [idx for idx, name in enumerate(raw_columns)
                    if idx == 0 or any(str(row[idx]).strip() for row in raw_rows)]
            columns = [raw_columns[idx] for idx in keep]
            rows = [[row[idx] for idx in keep] for row in raw_rows]
            fields = [(k, v) for k, v in fields if k != 'Элементов экрана в XML']
            fields.append(('Активных элементов', str(len(rows))))
    elif header_type in ('Hmi.RuntimeScripting.VBScript', 'Hmi.Script.VBScript') or 'vbscript' in header_type.casefold():
        parsed_script = parse_hmi_vbscript(xml_text) or {}
        code = parsed_script.get('code') if parsed_script.get('code') is not None else attrs.get('Code', '')
        pre_code = attrs.get('PreCode', '')
        if pre_code and pre_code.strip():
            code = f"{pre_code.strip()}\n\n{code}" if code else pre_code.strip()
        script_type = attrs.get('Type', '')
        visual_extras['vbscript'] = {
            'name': parsed_script.get('name') or attrs.get('Name', ''),
            'type': script_type,
            'code': code,
        }
        if script_type:
            fields.append(('Тип', script_type))
    elif header_type == 'Hmi.TextGraphicList.TextList':
        textlist = parse_hmi_textlist(xml_text)
        if textlist:
            if textlist.get('range'):
                fields.append(('Диапазон', textlist['range']))
            if textlist.get('entries'):
                columns = ['Значение / диапазон', 'Текст']
                rows = [[rng, txt] for rng, txt in textlist['entries'][:MAX_EMBEDDED_CHILDREN]]
    if not fields and not columns and not children and not visual_extras:
        return {'fields':[], 'children':[], 'message':'Структурированные свойства отсутствуют. Исходный XML доступен.'}
    result={'fields':fields,'columns':columns,'rows':rows,'children':children,'message':''}
    result.update(visual_extras)
    if network_rows:
        result['network_rows']=network_rows
        result['network_columns']=['№','Сеть','Формат','Операции/операнды','Соединения']
    return result



def parse_json_document(text, native_type=''):
    """Expose verified JSON hardware/network records without invented semantics."""
    if len(text.encode('utf-8'))>MAX_XML_STRUCTURE_BYTES:
        return {'fields':[],'children':[], 'message':'JSON слишком велик для структурного просмотра.'}
    try:document=json.loads(text)
    except (ValueError,TypeError) as exc:
        return {'fields':[], 'children':[], 'message':'Не удалось разобрать JSON: '+str(exc)}
    rows=[];stack=[('',document)]
    while stack and len(rows)<MAX_EMBEDDED_CHILDREN:
        path,value=stack.pop()
        if isinstance(value,dict):
            stack.extend((path+'/'+str(k),v) for k,v in reversed(list(value.items())))
        elif isinstance(value,list):
            stack.extend((path+'/'+str(i+1),v) for i,v in reversed(list(enumerate(value))))
        else:
            rows.append([path or 'Значение', '' if value is None else str(value)[:4000]])
    return {'fields':[('Тип выгрузки',_tail(native_type) or 'JSON'),('Записей в обозримой части',str(len(rows)))],
            'columns':['Параметр / путь','Значение'], 'rows':rows,'children':[],
            'message':'Данные из сохранённого JSON. Исходник доступен отдельно.' +
                      (' Показана только часть полей.' if stack else '')}


def load_children(raw, workspace):
    """Worker-only expansion of embedded XML members through pinned source read."""
    from .preview import preview_raw
    result=preview_raw(raw,limit=MAX_XML_STRUCTURE_BYTES,workspace=workspace,expanded=True)
    if result.get('error'):raise ValueError(result['error'])
    if result.get('binary') or result.get('truncated'):
        return {'preview':{'message':'XML слишком велик или недоступен для анализа. Исходник можно открыть.'},'children':[]}
    data=parse_document(result.get('text') or '',(raw.get('metadata') or {}).get('tia_native_type',''))
    return {'preview':{'smart':data, 'message':data.get('message','')},'children':data['children']}
