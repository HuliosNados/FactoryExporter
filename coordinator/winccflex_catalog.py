"""Convert one isolated Q01–Q22 snapshot to a GUID-preserving engineering graph."""
from collections import defaultdict
import csv
import hashlib
import io
import json
from pathlib import Path
import re

from .files import atomic_json, publish_bytes
from .winccflex_blob import binary, decode_blob, text_value

LIMITATIONS = ['MLFB отсутствует в базе', 'BusAddressHigh/Low без интерпретации IP/DP',
               'Имена слоёв LayerBlob', 'Пиксели OleStream', 'Оператор аналоговых аварий не подтверждён',
               'Сигнатура Sub/Function VBS не подтверждена', 'Адрес PLC требует сверки с программой партнёра']
TABLES = {'CONNECTIONS':'ObjName Driver FullS7Name Station Partner Subnet Rack Slot BusAddressHigh BusAddressLow Active Visible IsProxy OnlyRouting InterfaceId ProtocolId Id',
          'HMI_TAGS':'ObjName Folder dataType connectionName Address NormalizedAddress Resolution FullNsName NsAddr Comment StartValue Scaling Limits Multiplex Events Length ArrayCount CycleTime CycleUnit IsUpToDate AddressDetails TagId',
          'DISCRETE_ALARMS':'MessageNumber MessageClass TriggerTag TriggerBitNumber Texts AcknowledgeOnArrive AcknowledgementReadTag AcknowledgementReadBitNumber AcknowledgementWriteTag AcknowledgementWriteBitNumber UnassignedTexts Id',
          'ANALOG_ALARMS':'MessageNumber MessageClass TriggerTag LimitType InternalValue LowerLimit HysteresisType Texts UnassignedTexts Id',
          'TEXT_LISTS':'ObjName ListRange RangeFrom RangeTo Texts Id rangeId',
          'GRAPHIC_LISTS':'ObjName ListRange RangeFrom RangeTo Images Id rangeId'}
_EMPTY_GUID = '00000000-0000-0000-0000-000000000000'
_UNSET_BIT = 2147483647
ARTIFACTS = dict(zip(TABLES, ('Connections','Tags','DiscreteAlarms','AnalogAlarms','TextLists','GraphicLists')))
_GUID = re.compile(r'\{?([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\}?', re.I)
_VBS_TOKEN = re.compile(
    r'\$([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\$\.([A-Za-z0-9_.]+)\$(\d+)\$(\d+)\$',
    re.I,
)


def winccflex_index_artifact(hit):
    provenance = hit.get('provenance') or {}
    for value in (hit.get('logical_object_id'), provenance.get('member'), hit.get('object_id'), provenance.get('relative_path')):
        member = str(value or '').replace('\\','/')
        parts = member.lower().split('/')
        if 'winccflex' not in parts[:-1]:
            continue
        name = Path(member)
        if name.suffix.lower() == '.vbs':
            return member, 'VBScripts'
        if 'screens' in parts and name.suffix.lower() == '.json':
            return member, 'Screens'
        return member, ARTIFACTS.get(name.stem.upper(), 'Summary')
    return None


def winccflex_parse_completeness(doc):
    if doc.get('parse_errors') or doc.get('remaining') or doc.get('parse_errors_count'):
        return 'PARTIAL'
    return doc.get('parse_completeness','UNKNOWN')


def normalize_address(raw, symbol='', *, blocks=(), fields=()):
    """Preserve indirect expressions and unsupported ANY encodings verbatim."""
    s = str(raw or '').upper().strip()
    out = dict(raw=raw, normalized='', status='unresolved', indices=re.findall(r'\[([^]]+)\]', str(raw or '')))
    if '[' in s or ']' in s:
        return out
    if re.fullmatch(r'(?:[0-9A-F]{2}-){9}[0-9A-F]{2}', s):
        data = bytes.fromhex(s.replace('-',''))
        kind = {1:'X',2:'B',3:'B',4:'W',5:'W',6:'D',7:'D',8:'D'}.get(data[1])
        area = {129:'I',130:'Q',131:'M',132:'DB'}.get(data[6])
        db = int.from_bytes(data[4:6])
        byte, bit = divmod(int.from_bytes(data[7:]),8)
        out['count'] = int.from_bytes(data[2:4])
        if (data[0] != 16 or not kind or not area or not out['count'] or (kind != 'X' and bit)
                or (area != 'DB' and db)):
            return out
        start = f'DB{db}.DB{kind}' if area == 'DB' else area + ('' if kind=='X' else kind)
        address = start+str(byte)+(f'.{bit}' if kind=='X' else '')
    else:
        match = re.fullmatch(r'(?:DB\s*(\d+)\s*\.?\s*DB([XBWD])|([IQM])([BWD]?))\s*(\d+)(?:\.([0-7]))?', s)
        if not match:
            return dict(out,status='symbol_snapshot') if symbol else out
        db, kind, area, size, offset, bit = match.groups()
        if bool(kind == 'X' or (area and not size)) != (bit is not None):
            return out
        start = f'DB{int(db)}.DB{kind}' if db else area+size
        address = start+str(int(offset))+('.'+bit if bit is not None else '')
    out.update(normalized=address, status='symbol_snapshot' if symbol else 'direct')
    if db and int(db) in blocks:
        out['status'] = 'block_candidate'
    matches = [f for f in fields if f == address]
    if matches:
        out['status'] = 'verified_field' if len(matches)==1 else 'ambiguous'
    return out


def _resolve_vbs_line(line, lookup):
    """Decode WinCC flexible length-prefixed IdCode tokens and bare GUIDs on one line."""
    out = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "'":
            out.append(line[i:])
            break
        if ch == '"':
            j = i + 1
            while j < n:
                if line[j] == '"':
                    if j + 1 < n and line[j + 1] == '"':
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            lit = line[i:j]
            out.append(_GUID.sub(lambda g: lookup[g[1].lower()].replace('"', '""') if g[1].lower() in lookup else g[0], lit))
            i = j
            continue
        if ch == '$':
            m = _VBS_TOKEN.match(line, i)
            if m:
                guid = m.group(1).lower()
                kind = int(m.group(3))
                length = int(m.group(4))
                pstart = m.end()
                pend = pstart + length
                if pend < n and line[pend] == '$':
                    payload = line[pstart:pend]
                    live = lookup.get(guid)
                    if live:
                        display = f"{payload.rsplit('\\', 1)[0]}\\{live}" if '\\' in payload else live
                    else:
                        display = payload
                    if display:
                        # Kind 1 denotes callable VBS identifiers (system functions, user scripts);
                        # other kinds (2=screen, 4=tag, etc.) denote quoted HMI object references.
                        out.append(display if kind == 1 else '"' + display.replace('"', '""') + '"')
                        i = pend + 1
                        continue
            # Preserve unrecognized '$' and continue scanning; bare GUIDs after it still resolve.
            out.append('$')
            i += 1
            continue
        j = i + 1
        while j < n and line[j] not in ("'", '"', '$'):
            j += 1
        chunk = line[i:j]
        out.append(_GUID.sub(lambda g: lookup.get(g[1].lower(), g[0]), chunk))
        i = j
    return ''.join(out)


def resolve_vbs(body, names):
    """Make a readable view, keeping quoting and the exact stored body separately."""
    lookup = {str(k).lower(): v for k, v in (names or {}).items() if v}
    parts = re.split(r'(\r\n|\r|\n)', body)
    return ''.join(_resolve_vbs_line(p, lookup) if idx % 2 == 0 else p for idx, p in enumerate(parts))


def _is_empty_call(call):
    """Ignore WinCC flexible's blank trailing FunctionListEntry placeholder row."""
    return (call.get('FunctionId') is None and not call.get('functionName')
            and call.get('HmiSystemFunctionNumber') is None
            and call.get('userScriptId') is None and not call.get('arguments'))


def grouped(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[row.get(key)].append(row)
    return groups


def _compact_texts(translations):
    """Store concise per-culture strings in CSVs while preserving embedded fields when present."""
    if not isinstance(translations, dict):
        return None
    compact = {}
    for culture, item in translations.items():
        if isinstance(item, str):
            if item:
                compact[culture] = item
        elif isinstance(item, dict):
            text = item.get('text')
            if text is None:
                text = item.get('preview')
            fields = item.get('fields') or []
            if fields:
                compact[culture] = dict(text=text or '', fields=fields)
            elif text is not None:
                compact[culture] = text
            elif item.get('raw'):
                compact[culture] = dict(raw=item['raw'])
    return compact or None


def _clean_tag_folder(parts):
    """Trim redundant WinCC flexible project/Communication/HmiTagFolder prefix."""
    cleaned = [p for p in parts if p]
    for idx, seg in enumerate(cleaned):
        if seg.lower() == 'hmitagfolder':
            return '/'.join(cleaned[idx + 1:])
    return '/'.join(cleaned)


def _clean_bit(value):
    return '' if value in (None, '', _UNSET_BIT, str(_UNSET_BIT)) else value


def write_csv(path, rows, header):
    fields = header.split()
    buf = io.StringIO(newline='')
    writer = csv.DictWriter(buf, fields, extrasaction='ignore')
    writer.writeheader()
    for row in rows:
        out_row = {}
        for k in fields:
            v = row.get(k)
            if v is None or v == [] or v == {}:
                out_row[k] = ''
            elif isinstance(v, (dict, list)):
                out_row[k] = json.dumps(v, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
            else:
                out_row[k] = v
        writer.writerow(out_row)
    publish_bytes(path,buf.getvalue().encode('utf-8-sig'),immutable=True)


def _without(row, *exclude):
    return {k:v for k,v in row.items() if k not in exclude}


def _slug(row):
    name = re.sub(r'[^\w-]+','_',str(row.get('ObjName') or 'object'))[:32]
    return name+'_'+str(row['Id']).replace('-','')


def export_panel(q, panel, meta, out):
    """Each BLOB fails independently. Only the live session is interpreted."""
    errors = []

    def issue(stage, obj, message):
        errors.append(dict(panel=panel['slug'],stage=stage,object_id=obj,message=str(message)[:512]))

    for error in panel['errors']:
        issue('DBF',None,error)
    if meta['sessions'] != [-1]:
        issue('SessionId',None,meta['sessions'])
    if meta['attach_mode'] != 'ATTACH':
        issue('SQL',None,meta['attach_mode'])
    device = q['Q01'][0]
    profile = re.search(r'DeviceProxy_(.+)_V\d+$', str(device.get('DeviceType')))
    if not profile or (panel.get('profile') and profile[1] != panel['profile']):
        issue('Q01',device.get('Id'),'DeviceProxy / 111315')
    objects = {r['ObjId']:r for r in q['Q19']}
    names = {k:r.get('ObjName') for k,r in objects.items()}
    refs = grouped(q['Q20'],'consumer')
    languages = {str(r['LanguageNumber']):r['culture'] for r in q['Q04']}

    def properties(row, key='ByteBlob', marker=5):
        raw = row.get(key)
        # SQL NULL denotes an object without an optional property bag (e.g. default Rectangle).
        # Non-null empty or malformed byte arrays still go through decode_blob and record parse_errors.
        if raw is None:
            return {}
        try:
            return decode_blob(raw, marker)
        except (ValueError,TypeError,OverflowError) as exc:
            issue(key,row.get('Id') or row.get('dynamicId'),exc)
            return {}

    texts = {}
    for row in q['Q06']:
        translations = {}
        if row.get('TextHashtable'):
            for culture, raw in properties(row,'TextHashtable',17).items():
                try:
                    translations[culture] = text_value(raw)
                except ValueError as exc:
                    issue('XML',row['Id'],exc)
                    translations[culture] = dict(raw=raw)
        for slot, culture in languages.items():
            preview = row.get('Language'+slot)
            if preview is not None:
                translations.setdefault(culture,{})['preview'] = preview
        texts[row['Id']] = translations

    # Group by entry identity, not by function, so repeated calls remain distinct.
    calls = defaultdict(dict)
    for row in q['Q18']:
        if not row.get('entryId'):
            continue
        call = calls[row['dynamicId']].setdefault(row['entryId'], dict(
            entryId=row['entryId'], listId=row.get('listId'), Position=row.get('callPos'),
            FunctionId=row.get('FunctionId'), functionName=row.get('functionName') or names.get(row.get('FunctionId')),
            FunctionType=row.get('FunctionType'), HmiSystemFunctionNumber=row.get('HmiSystemFunctionNumber'),
            userScriptId=row.get('userScriptId'), arguments=[]))
        target = row.get('HmiObjectValueId')
        if target or row.get('argPos') is not None or row.get('NativeValueByteBlob'):
            arg = dict(Position=row.get('argPos'),Id=target,name=names.get(target),type=row.get('HmiObjectValueType'))
            if row.get('NativeValueByteBlob'):
                arg['NativeValue'] = properties(row,'NativeValueByteBlob').get('NativeValue')
            call['arguments'].append(arg)

    dynamics = defaultdict(lambda:dict(events=[],bindings=[],animations=[]))
    for ident, rows in grouped(q['Q17'],'Id').items():
        row = rows[0]
        subtype = (row.get('HmiSubType') or '').split('.')[-1]
        props = properties(row)
        sources = {r['referenced'] for r in refs.get(ident,())}
        tags = {r['tagId'] for r in rows if r.get('tagId')}
        for guid in props.get('Triggers') or ():
            # Guid.Empty with no SQL tag reference denotes an unbound trigger.
            if guid == '00000000-0000-0000-0000-000000000000' and not tags:
                continue
            if guid not in sources or guid not in tags:
                issue('Triggers',ident,guid)
        item = dict(_without(row,'ByteBlob','tagId','ObjName'),type=subtype,properties=props,tags=[dict(Id=g,name=names.get(g)) for g in sorted(tags)])
        owner = dynamics[row['ownerId']]
        if subtype == 'EventScript':
            events = props.get('ParentProperties') or []
            mapping = {'OnButtonDown':'Press','OnButtonUp':'Release','OnClick':'Click'}
            item['events'] = [mapping.get(s,s) for s in events if isinstance(s,str)]
            item['calls'] = sorted(
                (c for c in calls[ident].values() if not _is_empty_call(c)),
                key=lambda x:(x.get('listId') or '',x['Position'] or 0),
            )
            for call in item['calls']:
                call['arguments'].sort(key=lambda x:x['Position'] or 0)
            # WinCC flexible creates inactive unattached EventScript stubs with no owner,
            # no calls, and no tags; only report missing ParentProperties on live/active events.
            has_activity = bool(row.get('ownerId') is not None or item['calls'] or tags)
            if not events and row.get('ByteBlob') and has_activity:
                issue('ParentProperties',ident,'EventScript has no event name')
            if has_activity or item['events']:
                owner['events'].append(item)
        else:
            owner['bindings' if subtype=='PropertyTag' else 'animations'].append(item)

    def control(row):
        ident = row['Id']
        props = properties(row)
        captions = {}
        for role in ('Text','TextOn','TextOff'):
            target = props.get(role)
            if isinstance(target,dict) and target.get('ObjId'):
                guid = target['ObjId']
                if guid in texts and objects.get(guid,{}).get('ObjTypeCode') == target.get('ObjTypeCode'):
                    captions[role] = texts[guid]
                else:
                    issue('Caption',ident,role)
        return dict(_without(row,'ByteBlob','LayerBlob'), properties=props, captions=captions,
                    references=[r['referenced'] for r in refs.get(ident,())], **dynamics[ident])

    children = grouped(q['Q16'],'ParentId')
    reached = set()

    def tree(parent, screen, depth=0):
        result = []
        for child in sorted(children.get(parent,()),key=lambda x:x['Id']):
            ident = child['Id']
            if depth >= 120 or ident in reached or child.get('screenId') != screen:
                issue('Q16',ident,'cycle, duplicate or wrong screen')
                continue
            reached.add(ident)
            item = control(child)
            item['controls'] = tree(ident,screen,depth+1)
            result.append(item)
        return result

    screens = []
    for row in q['Q15']:
        item = control(row)
        props = item['properties']
        for field in ('HmiSubType','UsingTemplate','ActiveLayer','LayerVisible'):
            item[field] = props.get(field)
        item['controls'] = tree(row['Id'],row['Id'])
        file = 'screens/'+_slug(row)+'.json'
        atomic_json(out/file,item,immutable=True)
        screens.append(dict(file=file, name=row.get('ObjName'), number=row.get('Number')))
    if len(reached) != meta['expected_items'] or len(reached) != len(q['Q16']):
        issue('Q16',None,f"{len(reached)} reached / {meta['expected_items']} expected")

    scripts = []
    for ident, rows in grouped(q['Q14'],'Id').items():
        row = rows[0]
        params = [dict(Position=r['Position'],ParameterName=r.get('ParameterName'),Direction=r.get('Direction'))
                  for r in rows if r.get('Position') is not None]
        params.sort(key=lambda p:p['Position'])
        header = "' WinCC flexible 2008 | Position ParameterName Direction\r\n"
        for p in params:
            header += "' "+' '.join(str(v).replace('\r',' ').replace('\n',' ') for v in p.values())+'\r\n'
        file = 'scripts/'+_slug(row)+'.vbs'
        body = row.get('body')
        publish_bytes(out/file,(header+resolve_vbs(body or '', names)).encode('utf-8-sig'),immutable=True)
        scripts.append(dict(_without(row,'body','Position','ParameterName','Direction'),file=file,IdCode=body,parameters=params))
    atomic_json(out/'SCRIPTS.json',scripts,immutable=True)

    tables = {name:[] for name in TABLES}
    tables['CONNECTIONS'] = [
        dict(r, Driver=r.get('Driver') or r.get('refDriver'))
        for r in q['Q07']
    ]
    limits = grouped(q['Q09'],'TagId')
    multiplex = grouped(q['Q10'],'ownerTag')
    for row in q['Q08']:
        ident = row['TagId']
        parent = row.get('ParentId')
        seen, folder = set(), []
        while parent in objects:
            if parent in seen:
                issue('Folder',ident,'cycle')
                break
            seen.add(parent)
            if names.get(parent):
                folder.append(names[parent])
            parent = objects[parent].get('ParentId')
        is_internal = (
            not row.get('ConnectionId')
            and not row.get('connectionName')
            and not str(row.get('Address') or '').strip()
            and not str(row.get('FullNsName') or '').strip()
            and not str(row.get('NsAddr') or '').strip()
        )
        if is_internal:
            address = dict(raw=row.get('Address'), normalized='', status='internal', indices=[])
        else:
            address = normalize_address(row.get('Address'), row.get('FullNsName'))
        address['references'] = sorted({r['referenced'] for r in refs.get(row.get('AddressId'),())})
        symbol = normalize_address(row.get('NsAddr'))
        if not is_internal and symbol['normalized'] and address['normalized'] and symbol['normalized'] != address['normalized']:
            address['status'] = 'ambiguous'
        clean_limits = [
            {k: lv[k] for k in ('ObjName','InternalValue','LimitType','LowerLimit','HysteresisType')
             if lv.get(k) not in (None, '')}
            for lv in limits[ident]
        ]
        clean_mux = [
            {k: v for k, v in dict(ListIndex=mv.get('ListIndex'), HmiTagId=mv.get('HmiTagId'),
                                   tagName=names.get(mv.get('HmiTagId'))).items() if v is not None}
            for mv in multiplex[ident]
        ]
        details_payload = address if (address.get('indices') or address.get('references') or address.get('count')) else ''
        tag = dict(_without(row,'ByteBlob'), Folder=_clean_tag_folder(list(reversed(folder))),
                   NormalizedAddress=address['normalized'], Resolution=address['status'],
                   AddressDetails=details_payload, Limits=clean_limits, Multiplex=clean_mux,
                   Events=dynamics[ident]['events'])
        if row.get('LinearScaling'):
            try:
                low, high, a, b = [float(row['Scaling'+field]) for field in ('OSLow','OSHigh','ASLow','ASHigh')]
                slope = (high-low)/(b-a)
                tag['Scaling'] = dict(slope=slope, intercept=low-a*slope)
            except (TypeError,KeyError,ValueError,ZeroDivisionError):
                issue('Scaling',ident,'invalid AS/OS range')
        tables['HMI_TAGS'].append(tag)
    by_parent = grouped(q['Q06'],'ParentId')
    for key, table in [('Q11','DISCRETE_ALARMS'),('Q12','ANALOG_ALARMS')]:
        for row in q[key]:
            target = row.get('DefaultTextId')
            alarm = dict(row, Texts=_compact_texts(texts.get(target)), MessageClass=row.get('ObjName'),
                         AcknowledgementReadBitNumber=_clean_bit(row.get('AcknowledgementReadBitNumber')),
                         AcknowledgementWriteBitNumber=_clean_bit(row.get('AcknowledgementWriteBitNumber')))
            if target not in texts:
                unassigned = [_compact_texts(texts[t['Id']]) for t in by_parent.get(row['Id'],())]
                unassigned = [u for u in unassigned if u]
                # Guid.Empty or NULL DefaultTextId without child texts is an alarm with no text configured.
                if (target and target != _EMPTY_GUID) or unassigned:
                    issue('DefaultTextId',row['Id'],target)
                if unassigned:
                    alarm['UnassignedTexts'] = unassigned
            for field in ('TriggerTag','AcknowledgementReadTag','AcknowledgementWriteTag'):
                alarm[field] = names.get(row.get(field+'Id'))
            tables[table].append(alarm)

    graphics = {}
    for row in q['Q22']:
        item = _without(row,'Image','OleStream')
        for field in ('Image','OleStream'):
            if row.get(field):
                data = binary(row[field])
                item[field] = dict(bytes=len(data),sha256=hashlib.sha256(data).hexdigest())
        graphics[row['basicId']] = item
    for row in q['Q13']:
        if row['kind'] == 'text':
            tables['TEXT_LISTS'].append(dict(row,Texts=_compact_texts(texts.get(row.get('textId')))))
        else:
            images = {culture:graphics.get(row.get('Language'+slot))
                      for slot,culture in languages.items() if graphics.get(row.get('Language'+slot)) is not None}
            default_img = graphics.get(row.get('DefaultInternalImageHandle'))
            if default_img is not None:
                images['default'] = default_img
            tables['GRAPHIC_LISTS'].append(dict(row,Images=images))
    for table, rows in tables.items():
        write_csv(out/(table+'.csv'), rows, TABLES[table])
    # Keep project-level events and dynamics on other owners even when their
    # parent does not occur in the Q16 tree. Never assign them to a guessed screen.
    displayed = reached | {r['Id'] for r in q['Q15']} | {r['TagId'] for r in q['Q08']}
    others = [dict(ownerId=key, ownerName=names.get(key), **value)
              for key,value in dynamics.items()
              if key not in displayed and (value['events'] or value['bindings'] or value['animations'])]
    return dict(_without(panel,'path','log_path','errors'), sql=meta, device=device, mlfb=None,
                other_dynamics=others,
                device_profile=profile[1] if profile else None, project=q['Q02'], history=q['Q03'], languages=languages,
                editing=q['Q05'], online=q['Q21'], screens=screens,
                scripts=[dict(file=r['file'],name=r.get('ObjName')) for r in scripts],
                counts=dict(panels=1,tags=len(q['Q08']),alarms=len(q['Q11'])+len(q['Q12']),screens=len(screens),
                            controls=len(reached),scripts=len(scripts),connections=len(q['Q07'])),
                parse_errors=errors, parse_completeness='PARTIAL' if errors else 'COMPLETE')
