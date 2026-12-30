"""Original-project STEP7 route. The preserved supervisor owns skip/resume/export.

No COM runs on import. Its explicit catalog and execution boundaries are owned
Windows processes; tests replace those external boundaries, not the state logic.
"""
import copy
import csv
import hashlib
import io
import json
import ntpath
import os
import re
import sqlite3
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from .contracts import validate_request
from .files import within, no_links, read_json, atomic_json, digest, canonical, relative_posix, source_path
from .classic_overlay import ENGINE, SUPPORT
from .adapters.base import NativeQueuePause

LEGACY_SELECTION = [{'object_id':'CLASSIC_PROJECT_LEGACY_FULL','owner':'PROJECT_SCOPE','software':'STEP7_CLASSIC'}]


_CYRILLIC_TO_ASCII = str.maketrans({
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ё': 'e',
    'ж': 'zh', 'з': 'z', 'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm',
    'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u',
    'ф': 'f', 'х': 'h', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh', 'щ': 'sch',
    'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu', 'я': 'ya',
    'А': 'A', 'Б': 'B', 'В': 'V', 'Г': 'G', 'Д': 'D', 'Е': 'E', 'Ё': 'E',
    'Ж': 'Zh', 'З': 'Z', 'И': 'I', 'Й': 'Y', 'К': 'K', 'Л': 'L', 'М': 'M',
    'Н': 'N', 'О': 'O', 'П': 'P', 'Р': 'R', 'С': 'S', 'Т': 'T', 'У': 'U',
    'Ф': 'F', 'Х': 'H', 'Ц': 'Ts', 'Ч': 'Ch', 'Ш': 'Sh', 'Щ': 'Sch',
    'Ъ': '', 'Ы': 'Y', 'Ь': '', 'Э': 'E', 'Ю': 'Yu', 'Я': 'Ya',
})


def _readable_classic_asset_id(request, source, key):
    """Build a short, human-readable ASCII AssetId accepted by LegacyCommon.ps1.

    ``LegacyCommon.ps1`` requires ``AssetId`` to match ``^[A-Za-z0-9_-]{1,96}$``.
    Capping the readable stem at 28 characters keeps Classic ``assets/<AssetId>/``
    paths recognizable on disk while leaving plenty of headroom below MAX_PATH.
    """
    raw = str((request.get('source') or {}).get('display_name') or source.stem or '')
    translit = raw.translate(_CYRILLIC_TO_ASCII)
    stem = re.sub(r'[^A-Za-z0-9_-]+', '_', translit).strip('_-')[:28].rstrip('_-')
    suffix = str(key)[:8]
    if not stem:
        return f'project_{key}'
    return f'{stem}_{suffix}'


def path_key(value):
    value=ntpath.normpath(str(value).replace('/','\\'))
    if value.startswith('\\\\?\\UNC\\'):value='\\\\'+value[8:]
    elif value.startswith('\\\\?\\'):value=value[4:]
    return ntpath.normcase(value)


def is_legacy_request(request):
    return (isinstance(request,dict) and request.get('selection')==LEGACY_SELECTION
            and request.get('source',{}).get('format')=='STEP7_CLASSIC')


def _exact_com_source(source,log_path):
    if log_path:log_path=str(source_path(log_path))
    if not log_path or path_key(log_path) not in (path_key(source),path_key(source.parent)):
        raise ValueError('CLASSIC_LEGACY_COM_PATH_MISMATCH')
    if path_key(log_path)==path_key(source.parent):
        descriptors=[no_links(p) for p in source.parent.iterdir() if p.suffix.lower()=='.s7p' and p.is_file()]
        if len(descriptors)!=1 or path_key(descriptors[0])!=path_key(source):
            raise ValueError('CLASSIC_LEGACY_COM_DIRECTORY_AMBIGUOUS')


def legacy_request(project, *, destination, mode=None):
    meta=project.get('metadata',{})
    if meta.get('classic_route')!='LEGACY_ORIGINAL':raise ValueError('CLASSIC_LEGACY_COM_SELECTION_REQUIRED')
    source=source_path(project['path'])
    if source.suffix.lower()!='.s7p' or not source.is_file():raise ValueError('CLASSIC_LEGACY_SOURCE_REQUIRED')
    log_path=meta.get('com_log_path','')
    _exact_com_source(source,log_path)
    from .delivery import validate_destination
    target=validate_destination(destination,source.parent,source)
    # Physical identity is retained only when actually present and reviewed.
    physical=project.get('asset_uuid') and meta.get('authoritative') is True and str(project.get('identity_status','')).upper() in ('REVIEWED','REVIEWED_BINDING','VERIFIED_REVIEWED_BINDING')
    if physical:
        identity={'asset_uuid':project['asset_uuid'],'authoritative':True,'reviewed':True}
        identifier=project.get('descriptor_id') or project.get('id')
        if not identifier:raise ValueError('CLASSIC_LEGACY_DESCRIPTOR_REQUIRED')
    else:
        identifier_uuid=project.get('project_uuid') or str(uuid.uuid5(uuid.NAMESPACE_URL,'factory-classic-original:'+path_key(source)))
        identity={'scope':'PROJECT_ONLY','project_uuid':identifier_uuid}
        identifier='local_'+identifier_uuid
    name=str(project.get('name') or source.stem)
    document={'schema':'factory-job-request-v3','request_id':str(uuid.uuid4()),'operation':'create',
        'execution_kind':'NATIVE','profile':'DIAGNOSTIC_CORE',
        'source':{'descriptor_id':identifier,'path':str(source),'expected_sha256':digest(source),
                  'format':'STEP7_CLASSIC','exact_version':'CLASSIC_INSTALLED',
                  'display_name':name,'com_log_path':str(log_path)},
        'identity':identity,'selection':copy.deepcopy(LEGACY_SELECTION),'checkpoint':None,
        'delivery':{'destination':str(target)}}
    if mode is not None:
        document['source']['classic_mode'] = mode
    return validate_request(document)


def legacy_retry_request(document,status):
    if not is_legacy_request(document):raise ValueError('CLASSIC_LEGACY_ROUTE_REQUIRED')
    if status.get('state')!='PARTIAL':raise ValueError('CLASSIC_LEGACY_PARTIAL_REQUIRED')
    if status.get('cleanup_proven') is not True:raise ValueError('CLASSIC_LEGACY_CLEANUP_REVIEW_REQUIRED')
    ref=status.get('details',{}).get('receipt')
    if not ref:raise ValueError('CLASSIC_LEGACY_PRIOR_RECEIPT_REQUIRED')
    result=copy.deepcopy(document)
    result.update(request_id=str(uuid.uuid4()),operation='continue',checkpoint={'job_id':status['job_id'],'receipt_sha256':ref['sha256']})
    return validate_request(result)


def _launch_catalog(workspace):
    if os.name!='nt':raise RuntimeError('CLASSIC_WINDOWS_REQUIRED')
    from .classic_execution import run_hidden,powershell
    from .lock import ExecutionLock
    # This script uses Windows COM directly and has no export-engine imports.
    # An unrelated missing export/Consumer module must not block COM diagnostics.
    if not (SUPPORT/'ReadClassicCatalog.ps1').is_file():
        raise FileNotFoundError('CLASSIC_COM_CATALOG_RESOURCE_MISSING')
    with ExecutionLock(workspace):
        job=within(workspace,'work/classic/catalog_'+uuid.uuid4().hex[:12]);job.mkdir(parents=True)
        output=job/'CATALOG.json'
        # STEP7 enumerates registered projects serially; the measured 148-entry
        # catalogue needs more than 90 seconds even with responsive COM calls.
        # Keep a bounded five-minute deadline and the existing job/memory guards.
        result=run_hidden(powershell(),['-NoLogo','-NoProfile','-NonInteractive','-STA','-ExecutionPolicy','Bypass',
             '-File',str(SUPPORT/'ReadClassicCatalog.ps1'),'-OutFile',str(output)],job,workspace,lambda **kw:None,lambda:False,timeout=300,native=True,operation='catalog')
        if result['worker_exit']!=0:raise RuntimeError('CLASSIC_COM_CATALOG_FAILED: '+str(job))
        return read_json(output,8*1024*1024)


def read_catalog(workspace):
    doc=_launch_catalog(workspace)
    rows=doc.get('projects')
    if (doc.get('schema')!='factory-classic-com-catalog-v1' or doc.get('complete') is not True
            or doc.get('errors') or not isinstance(rows,list) or type(doc.get('reported_count')) is not int
            or doc['reported_count']!=len(rows) or len(rows)>4096):
        raise ValueError('CLASSIC_COM_CATALOG_INCOMPLETE')
    for row in rows:
        if (not isinstance(row,dict) or not isinstance(row.get('Name'),str) or not isinstance(row.get('LogPath'),str)
                or type(row.get('Index')) is not int or row['Index']<1
                or any(ord(c)<32 for c in row['Name']+row['LogPath'])
                or len(row['Name'])>512 or len(row['LogPath'])>4096):
            raise ValueError('CLASSIC_COM_CATALOG_INCOMPLETE')
    return rows


def batch_timeout_blocker(store,request):
    """Pause after two distinct projects time out since the operator's last review."""
    if not is_legacy_request(request):return None
    batches=(store.db.execute('SELECT id,metadata FROM batches WHERE id=?',(store.batch_id,))
             if store.batch_id else store.db.execute('SELECT id,metadata FROM batches'))
    for record in batches:
        jobs=[r['job_id'] for r in json.loads(record['metadata'])['jobs'] if r['source_format']=='STEP7_CLASSIC']
        if request['request_id'] not in jobs:continue
        acknowledged=store.acknowledged_classic_timeout_seq(record['id'])
        params=','.join('?' for _ in jobs)
        timed_out=[row['job_id'] for row in store.db.execute(
            f"""SELECT DISTINCT job_id FROM events WHERE seq>? AND job_id IN ({params})
                AND (json_extract(payload,'$.legacy_timeout')=1
                OR substr(json_extract(payload,'$.legacy_status'),1,13)='TIMEOUT_STEP7')
                ORDER BY job_id""",(acknowledged,*jobs))]
        if len(timed_out)>=2:return record['id'],timed_out
    return None


def _state_rows(path):
    if not path.exists():return []
    if path.stat().st_size>16*1024*1024:raise ValueError('CLASSIC_LEGACY_STATE_SIZE')
    rows=list(csv.DictReader(io.StringIO(path.read_text('utf-8-sig'))))
    if len(rows)>100000:raise ValueError('CLASSIC_LEGACY_STATE_SIZE')
    keys=set();paths=set()
    for row in rows:
        key=row.get('ProjectKey');source=path_key(row.get('ProjectPath',''))
        if not key or not row.get('ProjectPath') or key in keys or source in paths:
            raise ValueError('CLASSIC_LEGACY_AMBIGUOUS_STATE')
        keys.add(key);paths.add(source)
    return rows


def _write_state(path,rows):
    if not rows:return
    fields=list(dict.fromkeys(k for r in rows for k in r))
    stream=io.StringIO();writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader();writer.writerows(rows)
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    temporary.write_text(stream.getvalue(),encoding='utf-8-sig')
    os.replace(temporary,path)


def _check_output_marker(folder, source):
    from .classic_execution import completion

    marker = read_json(within(folder, 'STEP7_EXPORT_COMPLETE.json'))
    phase = 'PHASE2' if marker.get('RecoveryPhase') == 'PHASE2_COMPLETE' else 'PHASE1'
    gate = completion(folder, marker['RunId'], marker['RunStartedUtc'], str(source),
                      phase=phase, source_run=marker.get('SourceRunId', ''))
    if not gate['allowed'] or gate['exit_code'] not in (0, 22):
        raise ValueError('COMPLETION')


def _verify_interrupted_refresh(output, source):
    """Prove a previous generation exists without making its marker current."""
    history = within(output, '.legacy_history')
    owner = read_json(within(history, 'HISTORY_OWNER.json'))
    if (owner.get('schema') != 'factory-classic-output-history-owner-v1'
            or path_key(owner['ProjectPath']) != path_key(source)):
        raise ValueError('CLASSIC_HISTORY_FOREIGN')
    required = {'STEP7_COM_TARGET.json', 'STEP7_EXPORT_COMPLETE.json', 'BLOCK_METADATA.csv',
                'BLOCK_EXPORT_STATUS.csv', 'STEP7_PROGRAM_INSTANCES.csv'}
    for directory in history.iterdir():
        if not directory.is_dir() or not re.fullmatch('[a-f0-9]{32}', directory.name):
            continue
        try:
            archive = within(history, directory.name)
            manifest = read_json(within(archive, 'HISTORY_MANIFEST.json'), 64 * 1024 * 1024)
            if (manifest.get('schema') != 'factory-classic-output-history-v1'
                    or manifest.get('completed') is not True or manifest.get('RunId') != directory.name
                    or path_key(manifest['ProjectPath']) != path_key(source)):
                continue
            files = {row['path']: row for row in manifest['files']}
            if len(files) != len(manifest['files']) or not required.issubset(files):
                continue
            for name in required:
                member = within(archive, name)
                if member.stat().st_size != files[name]['bytes'] or digest(member) != files[name]['sha256']:
                    raise ValueError('CLASSIC_HISTORY_MEMBER_CHANGED')
            target = read_json(within(archive, 'STEP7_COM_TARGET.json'))
            if path_key(target['ProjectPath']) != path_key(source):
                continue
            _check_output_marker(archive, source)
            for cached in (output/'source').rglob('*.awl'):
                relative = relative_posix(cached, output)
                member = files.get(relative)
                if member is None or cached.stat().st_size != member['bytes'] or digest(cached) != member['sha256']:
                    raise ValueError('CLASSIC_HISTORY_CACHE_CHANGED')
            return
        except (OSError, ValueError, KeyError, TypeError):
            continue
    raise ValueError('CLASSIC_HISTORY_NO_VERIFIED_GENERATION')


def _owned_output(row,source,destination, *, allow_interrupted=True):
    output=no_links(row.get('LastExportPath',''))
    if not row.get('LastExportPath') or not output.is_dir() or not output.resolve().is_relative_to(destination.resolve()):
        raise ValueError('CLASSIC_LEGACY_UNVERIFIED_OUTPUT')
    try:
        target=read_json(within(output,'STEP7_COM_TARGET.json'))
        if path_key(target['ProjectLogPath']) not in (path_key(source),path_key(source.parent)):
            raise ValueError('FOREIGN_SOURCE')
        try:
            _check_output_marker(output, source)
        except FileNotFoundError:
            if not allow_interrupted or path_key(target['ProjectPath']) != path_key(source):
                raise
            _verify_interrupted_refresh(output, source)
    except (OSError,KeyError,ValueError,TypeError) as error:
        raise ValueError('CLASSIC_LEGACY_UNVERIFIED_OUTPUT: '+str(error)) from error
    return output


def preview_legacy_missing(workspace, project, destination):
    """Read the last committed export and list unresolved source blocks."""
    from .classic_execution import read_csv
    from .delivery import validate_destination
    source = no_links(project['path'])
    target = validate_destination(destination, workspace, source)
    identifier = hashlib.sha256(path_key(target).encode('utf-8')).hexdigest()[:20]
    local = within(workspace, 'state/classic/legacy/' + identifier + '/state.csv')
    for state in (local, within(target, 'state.csv')):
        matching = [row for row in _state_rows(state)
                    if row.get('ProjectType') == 'STEP7_CLASSIC' and path_key(row['ProjectPath']) == path_key(source)]
        if matching:
            output = _owned_output(matching[0], source, target, allow_interrupted=False)
            rows = [row for row in read_csv(within(output, 'BLOCK_EXPORT_STATUS.csv'))
                    if not row['Status'].startswith('OK_')]
            return {'project': project['name'], 'export': str(output), 'blocks': [
                {key: row.get(key, '') for key in ('ControllerId', 'Program', 'ProgramInstanceId', 'Block', 'Status')}
                for row in rows]}
    return {'project': project['name'], 'export': None, 'blocks': []}


def _failed_phase1_seed(workspace, request, current_source, destination):
    """Recover a failed attempt's validated Phase 1 as an incremental cache."""
    from .classic_execution import verify_export

    source = request['source']
    database = within(workspace, 'state/jobs/queue.sqlite')
    if not database.is_file():
        return None
    from contextlib import closing
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro', uri=True, timeout=2)) as db:
        candidates = db.execute(
            """SELECT request, details FROM jobs WHERE state='FAILED'
               AND json_extract(request,'$.source.descriptor_id')=?
               AND json_extract(details,'$.cleanup_proven')=1 ORDER BY updated DESC LIMIT 16""",
            (source['descriptor_id'],)).fetchall()
    for raw_request, raw_details in candidates:
        try:
            prior, details = json.loads(raw_request), json.loads(raw_details)
            if (not is_legacy_request(prior) or prior['identity'] != request['identity']
                    or any(path_key(prior['source'][key]) != path_key(source[key]) for key in ('path','com_log_path'))
                    or prior['source']['expected_sha256'] != source['expected_sha256']
                    or path_key(prior['delivery']['destination']) != path_key(destination)):
                continue
            job = within(workspace, details['classic_legacy_job_path'])
            if not source_path(job).is_relative_to(source_path(workspace)/'work/classic') or read_json(job/'REQUEST.json') != prior:
                continue
            before = read_json(job/'SOURCE_BEFORE.json', 64 * 1024 * 1024)
            after = read_json(job/'SOURCE_AFTER.json', 64 * 1024 * 1024)
            if (after.get('source_unchanged') is not True
                    or not original_manifests_match(before, after['after'])
                    or not original_manifests_match(before, current_source)):
                continue
            manifest = read_json(job/'manifest.json')
            envelope = read_json(job/'LEGACY_RESULT.json')
            project = manifest['project']
            if (envelope.get('completed') is not True or envelope.get('project') != project
                    or path_key(project['ProjectPath']) != path_key(source['path'])):
                continue
            output = no_links(envelope['output'])
            dest_root = source_path(destination)
            if source_path(output) == dest_root or not source_path(output).is_relative_to(dest_root):
                continue
            marker = read_json(within(output, 'STEP7_EXPORT_COMPLETE.json'))
            if marker['RecoveryPhase'] != 'PHASE1_COMPLETE_RECOVERY_PENDING':
                continue
            run = no_links(envelope['supervisor_run_dir'])
            if not source_path(run).is_relative_to(dest_root/'runs'):
                continue
            logs = within(run, 'machines/'+project['AssetId']+'/project_logs/'+project['ProjectKey']+'_STEP7_CLASSIC')
            proof = read_json(within(logs, 'PHASE1_RUN_VERDICT.json'))
            if proof.get('allowed') is not True or proof.get('marker') != marker:
                continue
            counts = verify_export(output, request, marker['RunId'], marker['RunStartedUtc'], source['path'])
            if not counts['exported']:
                continue
            return {'ProjectKey':project['ProjectKey'], 'AssetId':project['AssetId'],
                    'ProjectType':'STEP7_CLASSIC', 'ProjectPath':source['path'],
                    'LastExportPath':str(output), 'LastStatus':'PARTIAL_STEP7'}
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return None


def prepare_state(workspace,request, *, current_source=None):
    request=validate_request(request)
    if not is_legacy_request(request):raise ValueError('CLASSIC_LEGACY_ROUTE_REQUIRED')
    source=no_links(request['source']['path'])
    from .delivery import validate_destination
    destination=validate_destination(request['delivery']['destination'],workspace,source)
    identifier=hashlib.sha256(path_key(destination).encode('utf-8')).hexdigest()[:20]
    root=within(workspace,'state/classic/legacy/'+identifier)
    state=root/'state.csv';current=_state_rows(state)
    matching=[r for r in current if path_key(r['ProjectPath'])==path_key(source)]
    origin=None
    if not matching:
        historical=destination/'state.csv'
        rows=_state_rows(historical)
        matching=[r for r in rows if r.get('ProjectType')=='STEP7_CLASSIC' and path_key(r['ProjectPath'])==path_key(source)]
        if matching:
            _owned_output(matching[0],source,destination)
            if any(r['ProjectKey']==matching[0]['ProjectKey'] for r in current):raise ValueError('CLASSIC_LEGACY_AMBIGUOUS_STATE')
            current.append(matching[0]);origin={'path':str(historical),'sha256':digest(historical),'project_key':matching[0]['ProjectKey']}
    if matching:_owned_output(matching[0],source,destination)
    if not matching and current_source and request['source'].get('classic_mode') == 'incremental':
        seed = _failed_phase1_seed(workspace, request, current_source, destination)
        if seed is not None:
            if any(r['ProjectKey']==seed['ProjectKey'] for r in current):raise ValueError('CLASSIC_LEGACY_AMBIGUOUS_STATE')
            matching = [seed]
            current.append(seed)
            _write_state(state,current)
    root.mkdir(parents=True,exist_ok=True)
    if origin:
        atomic_json(root/('IMPORT_'+uuid.uuid4().hex+'.json'),origin,immutable=True)
        _write_state(state,current)
    prior=matching[0] if matching else None
    key=prior['ProjectKey'] if prior else hashlib.sha256(('classic-original:'+path_key(source)).encode('utf-8')).hexdigest()[:16]
    if not prior and any(r['ProjectKey']==key for r in current):raise ValueError('CLASSIC_LEGACY_AMBIGUOUS_STATE')
    stat=source.stat()
    row={'ProjectKey':key,'AssetId':prior.get('AssetId') if prior else _readable_classic_asset_id(request,source,key),
         'AssetDisplay':request['source'].get('display_name') or source.stem,
         'Shop':'','SourcePackage':'','OEM':'','Family':'','Role':'PLC','ProjectType':'STEP7_CLASSIC',
         'ProjectName':request['source'].get('display_name') or source.stem,'Extension':'.s7p','OEMCode':'',
         'ArchiveCandidate':False,'Confidence':'PROJECT_ONLY' if request['identity'].get('scope')=='PROJECT_ONLY' else 'REVIEWED',
         'ProjectPath':str(source),'ProjectRoot':str(source.parent),'RelativePath':source.name,
         'LastWriteTimeUtc':datetime.fromtimestamp(stat.st_mtime,timezone.utc).isoformat(),'Bytes':stat.st_size}
    return {'project':row,'state_file':state,'root':root,'prior':prior,'destination':destination}


def legacy_bridge_pin():
    """Current code fingerprint for provenance; not an environment admission lock."""
    from .classic_legacy_overlay import verify_engine
    verify_engine()
    package=ENGINE.parents[1]
    names={'coordinator/classic_legacy.py','coordinator/classic_legacy_overlay.py',
           'coordinator/classic_stored_sources.py','coordinator/classic_hardware.py',
           'coordinator/classic_project_kind.py',
           'coordinator/adapters/classic_legacy.py','native/classic/LegacyCommon.ps1',
           'native/classic/ReadClassicCatalog.ps1','native/classic/LEGACY_ENGINE_PINS.json',
           'coordinator/files.py','coordinator/contracts.py','coordinator/runner.py','coordinator/settings.py',
           'coordinator/native_execution.py','coordinator/native_context.py','coordinator/adapters/base.py','coordinator/runtime.py'}
    from .classic_execution import BRIDGE_FILES
    names.update(BRIDGE_FILES)
    names.update(p.relative_to(package).as_posix() for p in (package/'native/KT4_TIA_LAB/tools').rglob('*.py'))
    return hashlib.sha256(canonical({n:digest(package/n) for n in sorted(names)})).hexdigest()


def _qualified_canary(workspace,profile):
    if not profile.get('native_export_qualified'):return False
    try:
        ref=profile['native_canary'];path=within(workspace,ref['path'])
        if digest(path)!=ref['sha256']:raise ValueError('HASH')
        proof=read_json(path,64*1024*1024)
        if (proof.get('native_calls')!=1 or proof.get('cleanup_proven') is not True
                or proof.get('source_mode')!='ORIGINAL' or proof.get('exported',0)<1
                or proof.get('qualification_id')!=profile['qualification_id']):raise ValueError('PROOF')
    except (OSError,ValueError,TypeError,KeyError) as error:
        raise ValueError('CLASSIC_LEGACY_CANARY_CHANGED') from error
    return True


def reserve_legacy_canary(workspace,request):
    path=within(workspace,'config/classic/legacy_readiness.json');profile=read_json(path)
    # Informational trial bookkeeping is not an exclusive project reservation.
    try:
        if _qualified_canary(workspace,profile):return profile
    except ValueError:
        profile['native_export_qualified']=False
    profile['native_canary_still_required']=False
    profile['canary_descriptor_id']=request['source']['descriptor_id']
    atomic_json(path,profile)
    return profile


def record_legacy_canary(workspace,result):
    # A verified cache read never qualifies COM, but it must not reserve the
    # first actual native attempt for a project that will always be skipped.
    skipped=result.get('native_calls')==0 and result.get('legacy_status')=='UNCHANGED'
    if not skipped and (result.get('native_calls')!=1 or result.get('exported',0)<1):return False
    path=within(workspace,'config/classic/legacy_readiness.json');profile=read_json(path)
    if (result.get('cleanup_proven') is not True or result.get('source_mode')!='ORIGINAL'
            or result.get('qualification_id')!=profile.get('qualification_id')):
        raise ValueError('CLASSIC_LEGACY_CANARY_NOT_PROVEN')
    if _qualified_canary(workspace,profile):return False
    if result.get('source_descriptor_id')!=profile.get('canary_descriptor_id'):
        raise ValueError('CLASSIC_LEGACY_CANARY_NOT_PROVEN')
    proof=within(workspace,result['job_path']+'/EXECUTION_PROOF.json')
    committed=read_json(proof,64*1024*1024)
    for key in ('native_calls','exported','cleanup_proven','source_mode','bridge_sha256','qualification_id','source_descriptor_id'):
        if committed.get(key)!=result.get(key):raise ValueError('CLASSIC_LEGACY_CANARY_NOT_PROVEN')
    if skipped:
        if committed.get('legacy_status')!='UNCHANGED':raise ValueError('CLASSIC_LEGACY_CANARY_NOT_PROVEN')
        qualifier=str(uuid.UUID(profile['qualification_id']))
        atomic_json(within(workspace,'state/classic/legacy_canary/'+qualifier+'-skipped.json'),
                    {'qualification_id':qualifier,'source_descriptor_id':result['source_descriptor_id'],
                     'proof':{'path':relative_posix(proof,workspace),'sha256':digest(proof)}},immutable=True)
        profile['qualification_id']=str(uuid.uuid4())
        profile.pop('canary_descriptor_id',None)
        atomic_json(path,profile)
        return False
    profile.update(native_canary={'path':relative_posix(proof,workspace),'sha256':digest(proof)},
                   native_export_qualified=True,native_canary_still_required=False)
    atomic_json(path,profile)
    return True


def prepare_legacy_readiness(workspace,emit=lambda **kw:None):
    """Explicit static action. Never open a project or request a native export."""
    if os.name!='nt':raise RuntimeError('CLASSIC_WINDOWS_REQUIRED')
    from .lock import ExecutionLock
    from .classic_installation import classic_short_temp
    with ExecutionLock(workspace), classic_short_temp(workspace):
        return _prepare_legacy_readiness(workspace, emit)


def _prepare_legacy_readiness(workspace, emit):
    from .classic_execution import prepare_readiness,run_hidden,powershell
    from .classic_legacy_overlay import write_runtime_scripts
    from .classic_context import registration
    from .native_context import machine_fingerprint
    base=prepare_readiness(workspace,emit)
    job=within(workspace,'work/classic/legacy_check_'+uuid.uuid4().hex[:12]);job.mkdir(parents=True)
    runtime=write_runtime_scripts(job)
    scripts=[str(p) for p in job.glob('*.ps1')]
    scripts.extend(str(SUPPORT/n) for n in ('LegacyCommon.ps1','ReadClassicCatalog.ps1'))
    controls=job/'SYNTAX.json';inputs=job/'SYNTAX_INPUTS.json'
    atomic_json(inputs,{'scripts':scripts,'result':str(controls)})
    from .classic_readiness import check_syntax
    control_ref=check_syntax(workspace,job,[Path(p) for p in scripts],emit)
    profile={'schema':'factory-classic-legacy-readiness-v1','status':'WINDOWS_STATIC_CHECKS_PASS','qualification_id':str(uuid.uuid4()),
        'machine_fingerprint':machine_fingerprint(),'registration':registration(),
        'legacy_bridge_sha256':legacy_bridge_pin(),'source_mode':'ORIGINAL',
        'controls':control_ref,'base_self_test':base['self_test'],
        'base_self_test_sha256':base['self_test_sha256'],'native_export_qualified':False,
        'native_canary_still_required':False}
    atomic_json(within(workspace,'config/classic/legacy_readiness.json'),profile)
    return profile


def _legacy_environment_readiness(workspace):
    """Validate the installed environment and evidence, independent of code revisions.

    Self-test InputHashes describe code used for that historical test only.
    Reports themselves, machine/COM identity and canary evidence stay protected.
    """
    if os.name!='nt':raise RuntimeError('CLASSIC_WINDOWS_REQUIRED')
    from .settings import load_settings
    if not load_settings(workspace).classic_enabled:raise ValueError('CLASSIC_NATIVE_DISABLED')
    from .classic_context import registration
    from .native_context import machine_fingerprint
    profile=read_json(within(workspace,'config/classic/legacy_readiness.json'))
    if profile.get('schema')!='factory-classic-legacy-readiness-v1':
        raise ValueError('CLASSIC_LEGACY_FRESH_READINESS_REQUIRED')
    from .classic_legacy_overlay import verify_engine
    from .classic_readiness import validate_environment
    verify_engine()
    validate_environment(workspace,profile,registration(),machine_fingerprint(),legacy=True)
    try:qualified=_qualified_canary(workspace,profile)
    except ValueError as error:
        qualified=False;profile={**profile,'diagnostic_warning':str(error)}
    return profile,qualified


def load_legacy_readiness(workspace,request):
    if not is_legacy_request(validate_request(request)):raise ValueError('CLASSIC_LEGACY_ROUTE_REQUIRED')
    try:
        profile,qualified=_legacy_environment_readiness(workspace)
    except (OSError,ValueError,RuntimeError,KeyError,TypeError) as error:
        detail=str(error)[:512]
        reason=detail.split(':',1)[0]
        if not reason.startswith(('CLASSIC_','LEGACY_ENGINE_')):
            reason='CLASSIC_LEGACY_FRESH_READINESS_REQUIRED'
        raise NativeQueuePause(reason,detail) from error
    from .classic_context import validate_identity
    validate_identity(workspace,request)
    source=no_links(request['source']['path'])
    if source.suffix.lower()!='.s7p' or digest(source)!=request['source']['expected_sha256']:raise ValueError('CLASSIC_SOURCE_CHANGED')
    _exact_com_source(source,request['source']['com_log_path'])
    from .files import validate_source_workspace
    validate_source_workspace(workspace,source)
    from .classic_project_kind import inspect_classic_project
    try:
        composition = inspect_classic_project(source)
    except (OSError, ValueError):
        composition = {}
    if composition.get('kind') == 'STARTER_ONLY':
        raise ValueError('CLASSIC_STARTER_ADAPTER_REQUIRED: Для автономного проекта требуется адаптер STARTER.')
    return profile


def inspect_classic_processes(inspector):
    try:
        snapshot=inspector.processes()
        rows=snapshot['processes']
        if not isinstance(rows,list) or any(not isinstance(row,dict) for row in rows):
            raise ValueError('CLASSIC_PROCESS_SNAPSHOT_INVALID')
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
        raise NativeQueuePause('CLASSIC_PROCESS_INSPECTION_UNAVAILABLE',str(error)[:512]) from error
    return snapshot


def classic_exporter_active(snapshot):
    competitors=('ExportStep7Fast.ps1','ExportStep7Desktop.ps1','ExportStep7RecoveryController.ps1','ExportStep7BatchWorker.ps1',
                 'LegacySupervisor.ps1','LegacyPhase1.ps1','LegacyRecovery.ps1','LegacyBatchWorker.ps1')
    return any(any(name in (row.get('CommandLine') or '') for name in competitors)
               for row in snapshot['processes'])


def _run_supervisor(runtime,manifest_path,workspace,emit,stop_requested,*,retry_incomplete=False):
    from .classic_execution import run_hidden,powershell,classic_processes
    from .native_execution import helpers
    from .adapters.base import StopRequested
    job=manifest_path.parent;manifest=read_json(manifest_path)
    core,_,_,inspector,_=helpers()
    before=inspect_classic_processes(inspector)
    if classic_exporter_active(before):raise NativeQueuePause('CLASSIC_OTHER_EXPORTER_ACTIVE')
    old=classic_processes(before);atomic_json(job/'OS_BEFORE.json',old)
    args=['-NoLogo','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(runtime['supervisor']),
          '-Root',manifest['project']['ProjectRoot'],'-ExporterHome',str(ENGINE),
          '-OutputRoot',str(Path(read_json(job/'REQUEST.json')['delivery']['destination'])),
          '-GuiManifest',str(manifest_path)]
    if retry_incomplete:args.append('-RetryIncomplete')
    def progress():
        path=Path(manifest['progress_file'])
        doc=_read_legacy_progress(path)
        if doc is None:return
        selected=doc.get('project',{})
        if (selected.get('ProjectKey')!=manifest['project']['ProjectKey']
                or path_key(selected.get('ProjectPath',''))!=path_key(manifest['project']['ProjectPath'])):
            raise ValueError('CLASSIC_LEGACY_PROGRESS_SOURCE_MISMATCH')
        phase=doc.get('phase','')
        phase='CLASSIC_PHASE2' if phase in ('PHASE2','CLASSIC_PHASE2') else 'CLASSIC_PHASE1' if phase in ('PHASE1','CLASSIC_PHASE1') else 'CLASSIC_LEGACY_RESUME'
        emit(phase=phase,current_program=str(doc.get('current_program',''))[:512],
             current_object=str(doc.get('current_object',''))[:128],worker_run_id=doc.get('run_id'),
             exported=doc.get('exported'),protected=doc.get('protected'),remaining=doc.get('remaining'),
             processed=doc.get('processed'),total=doc.get('total'),progress_unit='блоков STEP7')
    clean=False
    try:
        timeout = 9000 if manifest.get('export_mode') else 3000
        result=run_hidden(powershell(False),args,job,workspace,emit,stop_requested,progress,timeout=timeout,native=True,
                          source_path=(manifest.get('project') or {}).get('ProjectPath'))
        return result
    finally:
        try:
            cleanup=read_json(job/'OWNED_PROCESS_CLEANUP.json')
            owned=(cleanup.get('basis')=='OWN_JOB_HANDLE_ONLY_NO_IMAGE_NAME_KILL'
                   and cleanup.get('assigned_processes_terminated') is True and cleanup.get('job_process_ids_after')==[])
            try:
                after,unexpected=_wait_for_classic_cleanup(
                    inspector, old, owned, stop_requested=stop_requested,
                    on_wait=lambda:emit(phase='CLASSIC_LEGACY_CLEANUP_WAIT'))
            except NativeQueuePause as error:
                atomic_json(job/'NATIVE_CLEANUP.json', {
                    'cleanup_proven':False,'inspection_error':str(error),'detail':error.detail,
                })
            else:
                atomic_json(job/'OS_AFTER.json',after)
                clean=owned and not unexpected
                observed = _classic_process_identities(after) - _classic_process_identities(old)
                atomic_json(job/'NATIVE_CLEANUP.json', {
                    'cleanup_proven': clean,
                    'unexpected_siemens_processes': sorted(observed),
                    'blocking_siemens_processes': sorted(unexpected),
                    'nonblocking_siemens_processes': sorted(observed-unexpected),
                })
        finally:emit(native_cleanup_proven=clean)
        if not clean:raise RuntimeError('CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN')


def _read_legacy_progress(path):
    # File.Replace can briefly deny opening the published snapshot on Windows.
    # Missing one progress tick cannot invalidate a still-running export.
    try:return read_json(path)
    except FileNotFoundError:return None
    except OSError as error:
        if getattr(error,'winerror',None) in (32,33):return None
        raise


def _wait_for_classic_cleanup(inspector,before,owned,*,grace_seconds=20,
                              stop_requested=lambda:False,on_wait=lambda:None):
    from .classic_execution import classic_processes
    import time
    baseline=_classic_process_identities(before)
    started=time.monotonic()
    next_notice=started
    while True:
        snapshot=inspect_classic_processes(inspector)
        after=classic_processes(snapshot)
        unexpected=classic_cleanup_blockers(after, baseline)
        if owned and unexpected and not classic_exporter_active(snapshot):
            unexpected -= qualified_s7_processes(after)
        if not owned or not unexpected or stop_requested():
            return after,unexpected
        helpers={ (row['ProcessId'], str(row['CreationDate'])) for row in after['processes']
                  if row['Name'].casefold()=='s7kafapx.exe' }
        # This out-of-process STEP 7 COM server has an observed idle lifetime
        # of several minutes after the owned worker exits.
        allowed=max(grace_seconds,480) if unexpected <= helpers else grace_seconds
        now=time.monotonic()
        if now-started>=allowed:
            return after,unexpected
        if now>=next_notice:
            on_wait()
            next_notice=now+5
        time.sleep(.5)


def _classic_process_identities(snapshot):
    return {(p['ProcessId'],str(p['CreationDate'])) for p in snapshot['processes']}


# Registered Siemens STEP 7 COM server CLSID (version-independent across SP/hotfixes).
S7_SERVER_CLSID = '{AAF82EEA-A253-11CE-A376-0020AF4C8E06}'


def qualified_s7_server_path():
    if os.name != 'nt':
        return None
    import winreg
    for flags in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, f'CLSID\\{S7_SERVER_CLSID}\\LocalServer32',
                                0, winreg.KEY_READ | flags) as key:
                registered = winreg.QueryValueEx(key, None)[0]
            raw = str(registered or '').strip()
            if raw.startswith('"'):
                raw = raw[1:].split('"', 1)[0]
            else:
                raw = re.split(r'\s+/', raw, maxsplit=1)[0].strip()
            if not raw:
                continue
            path = no_links(Path(raw))
            if path.is_file() and path.name.casefold() == 's7kafapx.exe':
                return path
        except (OSError, ValueError, AttributeError):
            continue
    return None


def qualified_s7_processes(snapshot):
    rows = [row for row in snapshot['processes'] if (row.get('Name') or '').casefold() == 's7kafapx.exe']
    if len(rows) != 1:
        return set()
    row = rows[0]
    path = qualified_s7_server_path() if row.get('ExecutablePath') and row.get('CreationDate') else None
    if path is not None and path_key(path) == path_key(row['ExecutablePath']):
        return {(row['ProcessId'], str(row['CreationDate']))}
    return set()

def classic_cleanup_blockers(snapshot, baseline):
    """Keep the ALM notification process in evidence without waiting on it."""
    name = 'almsrvbubble64x.exe'
    common_folders = (os.environ.get('CommonProgramW6432'), os.environ.get('CommonProgramFiles'))
    known_paths = {
        path_key(ntpath.join(folder, 'Siemens', 'SWS', 'almsrv', name))
        for folder in common_folders if folder and ntpath.isabs(folder)
    }
    notifications = {
        (row['ProcessId'], str(row['CreationDate']))
        for row in snapshot['processes']
        if (row.get('Name') or '').casefold() == name
        and row.get('ExecutablePath') and path_key(row['ExecutablePath']) in known_paths
    }
    return _classic_process_identities(snapshot) - baseline - notifications

def _output_files(output):
    def raise_walk_error(error):
        raise error

    result=[]
    # Keep the long-path type on every descendant and fail the audit if any
    # directory cannot be enumerated.
    for directory,dirs,files in no_links(output).walk(on_error=raise_walk_error):
        dirs[:]=[d for d in dirs if d!='.legacy_history']
        for name in dirs:no_links(directory/name)
        for name in sorted(files):
            path=no_links(directory/name)
            result.append({'path':str(path),'bytes':path.stat().st_size,'sha256':digest(path)})
    return sorted(result,key=lambda row:row['path'])


def legacy_counts(output,request,marker):
    """Use the supervisor's committed supported-scope completion semantics.

    Classified/protected exclusions are visible; they are not a newly missing
    technical tail. This does not declare whole-project engineering completeness.
    """
    from .classic_execution import verify_export
    phase='PHASE2' if marker.get('RecoveryPhase')=='PHASE2_COMPLETE' else 'PHASE1'
    counts=verify_export(output,request,marker['RunId'],marker['RunStartedUtc'],request['source']['path'],
        phase=phase,source_run=marker.get('SourceRunId',''))
    unresolved=marker.get('BlocksUnresolved')
    classified=marker.get('ClassifiedBlocks',0)
    if type(classified) is not int or classified<0:raise ValueError('CLASSIC_LEGACY_CLASSIFIED_COUNT')
    if counts['gate']['exit_code']==0:
        counts['remaining']=0
    else:
        counts['remaining']=unresolved if type(unresolved) is int and unresolved>0 else max(1,counts['remaining'])
    counts['classified']=classified
    return counts


def verified_previous_output(workspace, request, current_source):
    """Return a sealed native result only when source and output bytes still match."""
    if request['operation'] != 'create' or request['source'].get('classic_mode') != 'incremental':
        return None
    from .store import JobStore
    destination = Path(request['delivery']['destination'])
    source = request['source']
    with JobStore(workspace) as store:
        candidates = store.db.execute(
            """SELECT id FROM jobs WHERE state='SUCCEEDED'
               AND json_extract(request,'$.source.descriptor_id')=?
               ORDER BY updated DESC LIMIT 16""", (source['descriptor_id'],)).fetchall()
        for row in candidates:
            status = store.status(row['id'])
            ref = status['details'].get('receipt')
            if not status['sealed'] or not ref:
                continue
            try:
                receipt_path = within(workspace, ref['path'])
                if digest(receipt_path) != ref['sha256']:
                    continue
                receipt = read_json(receipt_path, 64 * 1024 * 1024)
                prior = receipt['request']
                result = receipt['result']
                if (receipt['job_id'] != row['id'] or receipt['execution_kind'] != 'NATIVE'
                        or receipt['audit']['verified'] is not True or result['native_calls'] != 1
                        or result['cleanup_proven'] is not True or result['source_unchanged'] is not True
                        or result['schema'] != 'factory-classic-legacy-result-v1'
                        or result['remaining'] != 0 or not result['legacy_status'].startswith('DONE')
                        or prior['identity'] != request['identity'] or prior['profile'] != request['profile']
                        or prior['selection'] != request['selection']
                        or path_key(prior['source']['path']) != path_key(source['path'])
                        or prior['source']['expected_sha256'] != source['expected_sha256']
                        or path_key(prior['delivery']['destination']) != path_key(destination)):
                    continue
                member = result['job_path'] + '/SOURCE_BEFORE.json'
                proof = next((file for file in result['files'] if file['path'] == member), None)
                manifest = within(workspace, member)
                if proof is None or digest(manifest) != proof['sha256']:
                    continue
                old_source = read_json(manifest, 64 * 1024 * 1024)
                if not original_manifests_match(old_source, current_source):
                    continue
                output = no_links(result['output_path'])
                if not output.is_dir() or not output.resolve().is_relative_to(destination.resolve()):
                    continue
                reports = ('STEP7_HARDWARE_NETWORK.json', 'STEP7_STORED_SOURCES.json', 'STEP7_STORED_SYMBOLS.json')
                recorded = {path_key(item['path']) for item in result['raw_files']}
                if not all(path_key(output/name) in recorded for name in reports):
                    continue
                if _output_files(output) == result['raw_files']:
                    return result, ref
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
    return None


def original_manifests_match(before, after):
    if not before.get('complete') or not after.get('complete'):
        return False
    fields = ('relative_path', 'size_bytes', 'sha256', 'file_attributes')
    before_files = sorted(tuple(row[field] for field in fields) for row in before['files'])
    after_files = sorted(tuple(row[field] for field in fields) for row in after['files'])
    return (path_key(before['root']) == path_key(after['root'])
            and all(row[2] for row in before_files)
            and before_files == after_files
            and sorted(before['directories']) == sorted(after['directories']))


def _reuse_verified_output(workspace, request, emit, job, profile, previous):
    result, ref = previous
    result = {**result, 'native_calls': 0, 'outcome': 'SKIPPED', 'legacy_status': 'UNCHANGED',
              'previous_status': result['legacy_status'], 'reused_receipt': ref,
              'qualification_id': profile['qualification_id'],
              'job_path': relative_posix(job, workspace), 'bridge_sha256': legacy_bridge_pin()}
    result.pop('files')
    atomic_json(job/'EXECUTION_PROOF.json', result, immutable=True)
    result['files'] = [{'path': relative_posix(p, workspace), 'bytes': p.stat().st_size, 'sha256': digest(p)}
                       for p in sorted(job.iterdir()) if p.is_file()]
    emit(classic_legacy_job_path=result['job_path'], outcome='SKIPPED', exported=result['exported'],
         protected=result['protected'], remaining=0, processed=0, source_mode='ORIGINAL')
    return result


def require_original_integrity(before, job):
    from .native_execution import helpers
    result = helpers()[0].verify_source(before, 'PROJECT')
    after = result.get('after', {})
    result['predicate'] = 'FILE_AND_DIRECTORY_SET_SHA256_SIZE_ATTRIBUTES'
    result['last_write_time_excluded'] = True
    result['source_unchanged'] = original_manifests_match(before, after)
    atomic_json(job/'SOURCE_AFTER.json',result,immutable=True)
    if result.get('source_unchanged') is not True:
        raise ValueError('CLASSIC_ORIGINAL_CHANGED')


def execute_legacy(workspace,request,emit,stop_requested):
    profile=load_legacy_readiness(workspace,request)
    from .adapters.base import StopRequested
    if stop_requested():raise StopRequested('STOP_BEFORE_LEGACY_PROJECT')
    job=within(workspace,'work/classic/legacy_r'+uuid.uuid4().hex[:12]);job.mkdir(parents=True)
    atomic_json(job/'REQUEST.json',request,immutable=True)
    from .native_execution import helpers
    descriptor=no_links(request['source']['path'])
    before=helpers()[0].tree_manifest(descriptor.parent,do_hash=True)
    if not before.get('complete') or digest(descriptor)!=request['source']['expected_sha256']:
        raise ValueError('CLASSIC_ORIGINAL_MANIFEST_REQUIRED')
    atomic_json(job/'SOURCE_BEFORE.json',before,immutable=True)
    previous=verified_previous_output(workspace,request,before)
    if stop_requested():raise StopRequested('STOP_BEFORE_LEGACY_PROJECT')
    if previous is not None:
        return _reuse_verified_output(workspace,request,emit,job,profile,previous)
    profile=reserve_legacy_canary(workspace,request)
    state=prepare_state(workspace,request,current_source=before)
    from .classic_legacy_overlay import write_runtime_scripts
    runtime=write_runtime_scripts(job)
    manifest={'schema':'factory-classic-legacy-manifest-v1','project':state['project'],
              'expected_log_path':request['source']['com_log_path'],'state_file':str(state['state_file']),
              'stop_file':str(within(workspace,'state/jobs/stop/'+request['request_id']+'.json')),
              'progress_file':str(job/'progress.json')}
    mode = request['source'].get('classic_mode')
    if mode:
        manifest['export_mode'] = mode
    path=job/'manifest.json';atomic_json(path,manifest,immutable=True)
    emit(phase='CLASSIC_LEGACY_RESUME',classic_legacy_job_path=relative_posix(job,workspace),
         source_mode='ORIGINAL',processed=None,total=None)
    try:
        proof=_run_supervisor(runtime,path,workspace,emit,stop_requested,retry_incomplete=request['operation']=='continue')
    except RuntimeError as error:
        if str(error)=='CLASSIC_TIMEOUT':emit(legacy_timeout=True)
        raise
    require_original_integrity(before,job)
    if proof.get('worker_exit')!=0 or proof.get('cleanup_proven') is not True:
        failure=read_json(job/'LEGACY_RESULT.json') if (job/'LEGACY_RESULT.json').is_file() else {}
        detail=str(failure.get('message','')).strip()
        if not detail and (job/'SUPERVISOR_ERROR.txt').is_file():
            detail=(job/'SUPERVISOR_ERROR.txt').read_text(encoding='utf-8',errors='replace').strip()
        raise RuntimeError('CLASSIC_LEGACY_SUPERVISOR_FAILED: '+str(proof.get('worker_exit'))+'; '+detail[:1600])
    envelope=read_json(job/'LEGACY_RESULT.json')
    if (envelope.get('completed') is not True or envelope.get('project',{}).get('ProjectKey')!=state['project']['ProjectKey']
            or path_key(envelope.get('project',{}).get('ProjectPath',''))!=path_key(request['source']['path'])):
        raise ValueError('CLASSIC_LEGACY_RESULT_SOURCE_MISMATCH')
    status=envelope.get('legacy_status','');previous=envelope.get('previous_status','')
    emit(legacy_status=status,legacy_timeout=status.startswith('TIMEOUT_STEP7'))
    effective=previous if status=='UNCHANGED' else status
    if not effective.startswith(('DONE','PARTIAL')):raise RuntimeError('CLASSIC_LEGACY_RESULT: '+str(status)+'; '+str(envelope.get('message','')))
    output=no_links(envelope['output'])
    if not output.is_dir() or not output.resolve().is_relative_to(state['destination'].resolve()):raise ValueError('CLASSIC_LEGACY_OUTPUT_BOUNDARY')
    marker=read_json(output/'STEP7_EXPORT_COMPLETE.json')
    phase='PHASE2' if marker.get('RecoveryPhase')=='PHASE2_COMPLETE' else 'PHASE1'
    skipped=status=='UNCHANGED'
    if not skipped and (marker.get('RunId')!=envelope.get('run_id') or marker.get('RunStartedUtc')!=envelope.get('run_started_utc')):
        raise ValueError('CLASSIC_LEGACY_CURRENT_RUN_REQUIRED')
    counts=legacy_counts(output,request,marker)
    # A retained PARTIAL must never become a complete result just because no
    # numbered rows expose the missing inventory scope.
    if effective.startswith('PARTIAL') and not counts['remaining']:counts['remaining']=1
    outcome='SKIPPED' if skipped and not counts['remaining'] else 'PARTIAL' if counts['remaining'] else 'EXPORTED'
    native_calls=int(not skipped and envelope.get('native_attempted') is True)
    if not skipped and not native_calls:raise ValueError('CLASSIC_LEGACY_NATIVE_ATTEMPT_NOT_RECORDED')
    if not skipped:
        from .classic_hardware import export_classic_hardware
        from .classic_stored_sources import export_stored_sources, export_stored_symbols
        export_stored_sources(request['source']['path'],output)
        export_stored_symbols(request['source']['path'],output)
        export_classic_hardware(request['source']['path'],output)
    final={'schema':'factory-classic-legacy-result-v1','execution_kind':'NATIVE','source_mode':'ORIGINAL',
        'source_path':request['source']['path'],'cleanup_proven':True,'source_unchanged':True,
        'qualification_id':profile.get('qualification_id'),'source_descriptor_id':request['source']['descriptor_id'],
        'native_calls':native_calls,'outcome':outcome,'legacy_status':status,'previous_status':previous,
        'output_path':str(output),'direct_output':True,'job_path':relative_posix(job,workspace),
        'run_id':marker['RunId'],'run_started_utc':marker['RunStartedUtc'],'phase':phase,
        'source_run_id':marker.get('SourceRunId',''),'bridge_sha256':legacy_bridge_pin(),
        'raw_files':_output_files(output),'whole_project_complete':False,**{k:v for k,v in counts.items() if k!='gate'}}
    atomic_json(job/'EXECUTION_PROOF.json',final,immutable=True)
    final['files']=[{'path':relative_posix(p,workspace),'bytes':p.stat().st_size,'sha256':digest(p)} for p in sorted(job.rglob('*')) if p.is_file()]
    emit(outcome=outcome,exported=counts['exported'],remaining=counts['remaining'],protected=counts['protected'],
         processed=0 if skipped else counts['processed'],total=None,source_mode='ORIGINAL')
    return final


def audit_legacy(workspace,result,request):
    if not is_legacy_request(validate_request(request)) or result.get('schema')!='factory-classic-legacy-result-v1':raise ValueError('CLASSIC_LEGACY_RESULT_REQUIRED')
    if (result.get('cleanup_proven') is not True or result.get('source_unchanged') is not True
            or result.get('source_mode')!='ORIGINAL'
            or path_key(result.get('source_path',''))!=path_key(request['source']['path'])):raise ValueError('CLASSIC_LEGACY_PROOF_CHANGED')
    for item in result['files']:
        p=within(workspace,item['path'])
        if p.stat().st_size!=item['bytes'] or digest(p)!=item['sha256']:raise ValueError('CLASSIC_LEGACY_RESULT_CHANGED')
    from .delivery import validate_destination
    target=validate_destination(request['delivery']['destination'],workspace,request['source']['path'])
    output=no_links(result['output_path'])
    if not output.resolve().is_relative_to(target.resolve()):raise ValueError('CLASSIC_LEGACY_OUTPUT_BOUNDARY')
    for item in result['raw_files']:
        p=no_links(item['path'])
        if not p.resolve().is_relative_to(output.resolve()) or p.stat().st_size!=item['bytes'] or digest(p)!=item['sha256']:raise ValueError('CLASSIC_LEGACY_RAW_CHANGED')
    if _output_files(output)!=result['raw_files']:raise ValueError('CLASSIC_LEGACY_RAW_MEMBER_SET')
    marker=read_json(output/'STEP7_EXPORT_COMPLETE.json')
    if marker.get('RunId')!=result['run_id'] or marker.get('RunStartedUtc')!=result['run_started_utc']:raise ValueError('CLASSIC_LEGACY_RUN_CHANGED')
    counts=legacy_counts(output,request,marker)
    effective=result['previous_status'] if result['legacy_status']=='UNCHANGED' else result['legacy_status']
    if effective.startswith('PARTIAL') and not counts['remaining']:counts['remaining']=1
    if any(result[k]!=counts[k] for k in ('exported','protected','missing','processed','remaining','classified')):raise ValueError('CLASSIC_LEGACY_COUNTS_CHANGED')
    if result.get('reused_receipt'):
        ref=result['reused_receipt']
        if result['native_calls']!=0 or result['outcome']!='SKIPPED' or digest(within(workspace,ref['path']))!=ref['sha256']:
            raise ValueError('CLASSIC_REUSED_RECEIPT_CHANGED')
    else:
        record_legacy_canary(workspace,result)
    return {'verified':True,'kind':'NATIVE','native_verified':result['native_calls']>0,
            'scope':'CLASSIC_ORIGINAL_LEGACY_PHASE1_PHASE2' if result['native_calls'] else 'CLASSIC_VERIFIED_PREVIOUS_OUTPUT_SKIP',
            'whole_project_complete':False,'outcome':result['outcome']}
