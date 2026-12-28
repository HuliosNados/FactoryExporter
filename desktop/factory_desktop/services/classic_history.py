"""Read previously accepted Classic block outputs without assessing source freshness."""
import csv
import hashlib
import io
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from coordinator.classic_legacy import LEGACY_SELECTION, path_key
from coordinator.classic_native_reader import is_classic_direct_request
from coordinator.contracts import sha, uid
from coordinator.delivery import validate_destination
from coordinator.files import canonical, no_links, read_json, relative_posix, shared_read, within
from coordinator.file_identity import change_signature
from factory_desktop.workers.cancellation import check_cancelled


def previous_export_label(prior):
    date = prior.get('export_date')
    return f'Последняя выгрузка: {date}' if date else 'Дата последней выгрузки неизвестна'

RECEIPT_LIMIT=64*1024*1024
STATUS_LIMIT=16*1024*1024
ACCEPTED=("SUCCEEDED","PARTIAL")


def _scope(request):
    if not is_classic_direct_request(request):
        return None
    return (path_key(request['source']['path']),path_key(request['delivery']['destination']),
            canonical(request['identity']),request['profile'])


def _project_scope(project,destination):
    identity=({'asset_uuid':project['asset_uuid'],'authoritative':True,'reviewed':True}
              if project.get('asset_uuid') else {'scope':'PROJECT_ONLY','project_uuid':project['project_uuid']})
    return _scope({'source':{'format':'STEP7_CLASSIC','path':project['path']},
                   'selection':LEGACY_SELECTION,'delivery':{'destination':destination},
                   'identity':identity,'profile':'DIAGNOSTIC_CORE'})


def _read_pinned(path,pin,limit):
    sha(pin)
    with shared_read(path) as stream:
        data=stream.read(limit+1)
    if len(data)>limit or hashlib.sha256(data).hexdigest()!=pin:
        raise ValueError('RAW-файл не соответствует сохранённой версии: '+str(path)+'; ожидаемый SHA-256: '+pin+'. Выберите другую подтверждённую версию или восстановите RAW из её архива; текущие файлы не изменены.')
    return data


@lru_cache(maxsize=64)
def _cached_json(path,pin,limit,signature):
    return json.loads(_read_pinned(path,pin,limit).decode('utf-8-sig'))


def _pinned_json(path,pin,limit,*,cached):
    if cached:
        signature=change_signature(path)
        if signature is not None:return _cached_json(path,pin,limit,signature)
    return json.loads(_read_pinned(path,pin,limit).decode('utf-8-sig'))


def _receipt(workspace,row,request,*,cached,path_map=None,document=None,files=None):
    """Validate Classic metadata and marker using an optional already pinned receipt."""
    identifier,state,_,payload,updated=row
    details=json.loads(payload)
    if state not in ACCEPTED or details.get('sealed') is not True or details.get('cleanup_proven') is not True:
        return None
    ref=details['receipt']
    if document is None:
        document=_pinned_json(within(workspace,ref['path']),ref['sha256'],RECEIPT_LIMIT,cached=cached)
    audit,result=document['audit'],document['result']
    if (document['schema']!='factory-job-receipt-v2' or document['job_id']!=identifier
            or document['execution_kind']!='NATIVE' or document['request']!=request
            or audit.get('kind')!='NATIVE' or audit.get('verified') is not True
            or result['schema']!='factory-classic-legacy-result-v1' or result.get('direct_output') is not True
            or result.get('source_unchanged') is not True or result.get('cleanup_proven') is not True
            or result.get('source_mode')!='ORIGINAL' or path_key(result['source_path'])!=path_key(request['source']['path'])):
        return None
    destination=validate_destination(request['delivery']['destination'],workspace,request['source']['path'])
    output=no_links(result['output_path']).resolve()
    output=within(destination,relative_posix(output,destination))
    members={path_key(item['path']):item for item in result['raw_files']}
    if len(members)!=len(result['raw_files']):
        return None
    marker_path=within(output,'STEP7_EXPORT_COMPLETE.json')
    actual_marker=path_map(marker_path) if path_map else marker_path
    if files is not None:files.watch(actual_marker)
    marker=_pinned_json(actual_marker,members[path_key(marker_path)]['sha256'],256*1024,cached=cached)
    if (marker['RunId']!=result['run_id'] or marker['RunStartedUtc']!=result['run_started_utc']
            or path_key(marker['ProjectPath'])!=path_key(request['source']['path'])):
        return None
    total,exported,protected,remaining=(marker['ExpectedUserBlocks'],result['exported'],
                                       result['protected'],result['remaining'])
    if not all(type(value) is int and value>=0 for value in (total,exported,protected,remaining)):
        return None
    unavailable=total-exported-protected-remaining
    if unavailable<0 or marker['BlocksOk']!=exported or marker['BlocksProtected']!=protected:
        return None
    summary=dict(total=total,exported=exported,protected=protected,remaining=remaining,unavailable=unavailable)
    errors=marker.get('BlocksFailed')
    if type(errors) is int and errors>=0:
        summary['errors']=errors
    try:
        started = datetime.fromisoformat(marker['RunStartedUtc'].replace('Z', '+00:00'))
        export_date = started.astimezone().strftime('%d.%m.%Y') if started.tzinfo is not None else None
    except (TypeError, ValueError, AttributeError):
        export_date = None
    if path_map:
        output=path_map(output);members={}
        for member in result['raw_files']:
            path=path_map(member['path'])
            members[path_key(path)]=dict(member,path=str(path))
    return {'job_id':identifier,'updated_utc':updated,'export_date':export_date,
            'receipt_sha256':ref['sha256'],'summary':summary,
            'output':output,'members':members}


def _database(workspace):
    path=within(workspace,'state/jobs/queue.sqlite')
    return sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.2)


def _latest(workspace,scopes,*,cached):
    if not scopes or not within(workspace,'state/jobs/queue.sqlite').is_file():
        return {}
    results={}
    with closing(_database(workspace)) as db:
        rows=db.execute("""SELECT id,state,request,details,updated FROM jobs
            WHERE state IN ('SUCCEEDED','PARTIAL') AND json_extract(details,'$.sealed')=1
            AND json_extract(request,'$.source.format')='STEP7_CLASSIC' ORDER BY updated DESC,id""")
        for row in rows:
            check_cancelled()
            try:
                request=json.loads(row[2])
                key=_scope(request)
                if key in scopes and key not in results:
                    prior=_receipt(workspace,row,request,cached=cached)
                    if prior is not None:
                        results[key]=prior
                        if len(results)==len(scopes):
                            break
            except (OSError,ValueError,KeyError,TypeError,AttributeError):
                continue
    return results


def _csv_text(data):
    return data.decode('utf-16') if data.startswith((b'\xff\xfe',b'\xfe\xff')) else data.decode('utf-8-sig')


def _program_folder(output, row):
    controller, program = row['ControllerId'] or '', row['ProgramInstanceId'] or ''
    if not program or any('/' in part or '\\' in part for part in (controller, program)):
        raise ValueError('CLASSIC_HISTORY_PROGRAM_SCOPE')
    if not controller:
        if (row.get('IdentityStatus') != 'CONTROLLER_UNRESOLVED'
                or (row.get('ModulePresent') or '').casefold() != 'false'
                or row.get('ModuleReadStatus') != 'NULL_OR_UNASSIGNED'):
            raise ValueError('CLASSIC_HISTORY_UNASSIGNED_PROGRAM_SCOPE')
        controller = 'unresolved_' + program
    relative = f'source/controllers/{controller}/programs/{program}'
    if row.get('SourceDirectory') and path_key(row['SourceDirectory']) != path_key(output / relative):
        raise ValueError('CLASSIC_HISTORY_PROGRAM_PATH')
    return controller, program, relative


def _unassigned_programs(prior):
    output, members = prior['output'], prior['members']
    path = within(output, 'STEP7_PROGRAM_INSTANCES.csv')
    data = _read_pinned(path, members[path_key(path)]['sha256'], STATUS_LIMIT)
    result = {}
    for row in csv.DictReader(io.StringIO(_csv_text(data), newline='')):
        if prior.get('remap_csv_row'):row=prior['remap_csv_row']('STEP7_PROGRAM_INSTANCES.csv',row)
        if row['ControllerId'] == '':
            _, program, folder = _program_folder(output, row)
            if program in result:
                raise ValueError('CLASSIC_HISTORY_DUPLICATE_UNASSIGNED_PROGRAM')
            result[program] = folder
    return result


def _block_rows(prior,project):
    output,members=prior['output'],prior['members']
    path=within(output,'BLOCK_EXPORT_STATUS.csv')
    data=_read_pinned(path,members[path_key(path)]['sha256'],STATUS_LIMIT)
    text=_csv_text(data)
    records={}
    unassigned = None
    for block in csv.DictReader(io.StringIO(text)):
        if prior.get('remap_csv_row'):block=prior['remap_csv_row']('BLOCK_EXPORT_STATUS.csv',block)
        if not block['Status'].startswith('OK_'):
            continue
        controller,program,name=(block['ControllerId'],block['ProgramInstanceId'],block['Block'])
        if controller is None or not program or not name or any('/' in part or '\\' in part for part in (controller,program,name)):
            raise ValueError('CLASSIC_HISTORY_BLOCK_SCOPE')
        if controller:
            folder = f'source/controllers/{controller}/programs/{program}'
        else:
            if unassigned is None:
                unassigned = _unassigned_programs(prior)
            folder = unassigned[program]
        member = f'{folder}/blocks/{name}.awl'
        path=output/member
        key=path_key(path)
        info=members[key]
        if key!=path_key(block['File']) or key in records or int(block['Bytes'])!=info['bytes']:
            raise ValueError('CLASSIC_HISTORY_BLOCK_MEMBER')
        records[key]={'id':f"{prior['job_id']}:{member}",'project_id':project['id'],'project_name':project['name'],
            'name':name,'object_id':name,'owner':controller,'software_id':program,'device':'PLC' if controller else '',
            'language':block.get('Language') or 'AWL','type':'Блок STEP 7','format':'AWL',
            'version':project['version'],'path':str(path),'size':info['bytes'],'sha256':sha(info['sha256']),
            'acquired':prior['export_date'],'trust':'Предыдущая выгрузка','verification':'Квитанция подтверждена',
            'metadata':{'classic_receipt_job_id':prior['job_id'],'classic_receipt_sha256':prior['receipt_sha256'],
                        'program':block.get('Program') or program}}
    if len(records)!=prior['summary']['exported']:
        raise ValueError('CLASSIC_HISTORY_BLOCK_COUNT')
    return list(records.values())


def catalog_raws(workspace,projects,destination,*,summary_only=False):
    if not destination:
        return []
    keys=[_project_scope(project,destination) for project in projects]
    try:
        history=_latest(workspace,set(keys),cached=False)
    except sqlite3.Error:
        return []
    rows=[]
    for project,key in zip(projects,keys):
        prior=history.get(key)
        if prior is None:
            continue
        if summary_only:blocks=None
        else:
            try:blocks=_block_rows(prior,project)
            except (OSError,ValueError,KeyError,TypeError):continue
        from .component_metadata import classic_components
        try:
            project['components'] = classic_components(prior)
        except (OSError, ValueError, KeyError, TypeError, csv.Error):
            project['components'] = []
        project['raw_count']=prior['summary']['exported'] if summary_only else len(blocks)
        project['_raw_catalog_deferred']=summary_only
        project['export_date']=prior['updated_utc']
        project['raw_complete']=prior['summary']['remaining']==0
        if blocks is not None:rows.extend(blocks)
    return rows


def add_queue_history(workspace,batch):
    waiting={row['job_id']:row for row in batch['jobs'] if row['state'] in ('SUBMITTED','QUEUED')
             and row.get('source_format')=='STEP7_CLASSIC'}
    completed={row['job_id']:row for row in batch['jobs'] if row['state'] in ACCEPTED and row.get('sealed')
               and row.get('source_format')=='STEP7_CLASSIC' and row.get('worker_block_summary') is None}
    targets=waiting.keys()|completed.keys()
    if not targets:
        return
    requests={}
    if within(workspace,'state/jobs/queue.sqlite').is_file():
        with closing(_database(workspace)) as db:
            params=','.join('?' for _ in targets)
            rows=db.execute(f'SELECT id,state,request,details,updated FROM jobs WHERE id IN ({params})',tuple(targets))
            for row in rows:
                identifier=row[0]
                request=json.loads(row[2])
                if identifier in waiting:
                    requests[identifier]=request
                elif _scope(request):
                    try:
                        proof=_receipt(workspace,row,request,cached=True)
                    except (OSError,ValueError,KeyError,TypeError):
                        continue
                    if proof:
                        completed[identifier]['worker_block_summary']=proof['summary']
    if len(requests)<len(waiting) and batch['batch_id']:
        try:
            inbox=within(workspace,'state/jobs/batch_inbox/'+batch['batch_id']+'.json')
            requests.update((doc['request_id'],doc) for doc in read_json(inbox,8*1024*1024)['requests']
                            if doc['request_id'] in waiting and doc['request_id'] not in requests)
        except FileNotFoundError:
            pass
    keys={identifier:_scope(doc) for identifier,doc in requests.items()}
    history=_latest(workspace,set(keys.values())-{None},cached=True)
    for identifier,key in keys.items():
        prior=history.get(key)
        if prior is not None and prior['job_id']!=identifier:
            waiting[identifier]['previous_classic_export']={name:prior[name] for name in ('job_id','summary','export_date')}


def verify_preview_member(workspace,raw):
    """Recheck the receipt and exact member, then return the expected AWL hash."""
    metadata=raw['metadata']
    identifier=uid(metadata['classic_receipt_job_id'])
    with closing(_database(workspace)) as db:
        row=db.execute('SELECT id,state,request,details,updated FROM jobs WHERE id=?',(identifier,)).fetchone()
    request=json.loads(row[2]) if row else None
    prior=_receipt(workspace,row,request,cached=False) if request and _scope(request) else None
    if prior is None or metadata['classic_receipt_sha256']!=prior['receipt_sha256']:
        raise ValueError('Квитанция предыдущей выгрузки не подтверждена')
    original=no_links(raw['path'])
    rel=relative_posix(original,prior['output'])
    path=within(prior['output'],rel)
    parts=tuple(rel.split('/'))
    member=prior['members'].get(path_key(path))
    if (len(parts)!=7 or parts[:2]!=('source','controllers') or parts[3]!='programs' or parts[5]!='blocks'
            or path.suffix.lower()!='.awl' or member is None or member['sha256']!=raw['sha256'] or member['bytes']!=raw['size']):
        raise ValueError('Файл отсутствует в квитанции предыдущей выгрузки')
    return path,sha(member['sha256']),member['bytes']
