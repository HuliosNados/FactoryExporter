"""Desktop bridge to the same data-only API used by the CLI."""
import json
import ntpath
import os
import re
import sqlite3
from urllib.parse import quote
import subprocess
import sys
import uuid
from contextlib import closing
from pathlib import Path
from coordinator.cli import demo_request,adapter_for
from coordinator.client import submit,list_status,request_stop
from coordinator.contracts import ACTIVE, STARTER_PROJECT_PROFILE, TIA_PROJECT_PROFILES, tia_project_suffix, validate_request
from coordinator.files import within,atomic_json,read_json,no_links,relative_posix
from coordinator.progress import PHASES, project_progress

PACKAGE_ROOT=Path(__file__).resolve().parents[3]


def submit_demo(workspace):return submit(demo_request(),workspace)


def submit_demo_batch(workspace,*,destination=None):
    from coordinator.batches import BatchSubmissionLock, make_batch, require_no_active_batch, require_no_running_native_job, submit_batch
    requests=[]
    for i in range(3):
        doc=demo_request(6);doc['source']['path']=f'ИМИТАЦИЯ_проект_{i+1}'
        if destination is not None:
            from coordinator.delivery import validate_destination
            target=validate_destination(destination,workspace)
            doc.update(schema='factory-job-request-v3',delivery={'destination':str(target)})
        requests.append(doc)
    with BatchSubmissionLock(workspace):
        require_no_running_native_job(workspace)
        require_no_active_batch(workspace)
        return submit_batch(make_batch(requests,'Проверка двух индикаторов · ИМИТАЦИЯ'),workspace)


def submit_projects(projects,workspace,*,destination=None,classic_mode=None,tia_mode=None):
    from coordinator.batches import BatchSubmissionLock, make_batch, require_no_active_batch, require_no_running_native_job, submit_batch
    if not projects:raise ValueError('SELECT_PROJECTS_FIRST')
    if any('ready' in p for p in projects):
        if any(not p.get('ready') for p in projects):raise ValueError('PROJECT_NOT_READY: '+ '; '.join(p.get('issues','') for p in projects if not p.get('ready')))
        if len(projects)>1 and any(p.get('readiness_code')=='READY_FOR_TRIAL' for p in projects):raise ValueError('Для первой контрольной выгрузки выберите один небольшой проект')
        if not destination:raise ValueError('Выберите папку выгрузки')
    if destination:
        from coordinator.delivery import validate_destination
        for p in projects:validate_destination(destination,workspace,p['path'])
    with BatchSubmissionLock(workspace):
        require_no_running_native_job(workspace)
        require_no_active_batch(workspace, allow_waiting_demo=True)
        requests=[]
        for project in projects:
            kwargs={'destination':destination}
            if classic_mode is not None:
                kwargs['classic_mode']=classic_mode if project.get('metadata',{}).get('classic_route') =='LEGACY_ORIGINAL' else None
            if tia_mode is not None and (project.get('metadata',{}).get('engineering_format') or project.get('format'))=='TIA_PORTAL':
                kwargs['tia_mode']=tia_mode
            requests.append(bound_project_request(project,workspace,**kwargs))
        return submit_batch(make_batch(requests,'Выгрузка '+str(len(requests))+' проектов'),workspace)


def project_request(project,operation='create',checkpoint=None):
    selection=project.get('native_selection')
    if not selection:raise ValueError('EXACT_NATIVE_SELECTION_REQUIRED; native admission awaits Windows')
    metadata=project.get('metadata',{})
    doc={'schema':'factory-job-request-v2','request_id':str(uuid.uuid4()),'operation':operation,
        'execution_kind':'NATIVE','profile':'DIAGNOSTIC_CORE',
        'source':{'descriptor_id':project.get('descriptor_id') or project.get('id'),
            'path':project.get('path'),'expected_sha256':project.get('source_hash'),
            'container_manifest_sha256':metadata.get('container_manifest_sha256'),
            'format':project.get('format'),'exact_version':project.get('version')},
        'identity':{'asset_uuid':project.get('asset_uuid'),'authoritative':metadata.get('authoritative') is True,
            'reviewed':str(project.get('identity_status','')).upper() in ('REVIEWED','REVIEWED_BINDING','VERIFIED_REVIEWED_BINDING')},
        'selection':selection,'checkpoint':checkpoint}
    return validate_request(doc)


def classic_path_labels(path):
    folders = ntpath.dirname(path).replace('/', '\\').split('\\')
    machines = {match[1].upper().replace('KM', 'КМ') + match[2] for folder in folders if
                (match := re.match(r'^(?:(?:NS|НС)\s+)?(KM|КМ|FIB|VS)\s*(\d+)(?![\w-])', folder, re.I))}
    stations = {match[1] for folder in folders if
                (match := re.match(r'^(?:NS|НС)\s*(\d{1,3})(?![\w-])', folder, re.I))}
    return (next(iter(machines)) if len(machines) == 1 else '',
            f'НС{next(iter(stations))}' if len(stations) == 1 else '')


def classic_display_name(name, path):
    """Prepend unique machine/station labels from a STEP 7 or STARTER source path."""
    base = str(name or '').strip()
    if not base or not path:
        return base
    machine, station = classic_path_labels(path)
    normalized = base.upper().replace('KM', 'КМ')
    parts = []
    if machine and not re.match(r'^' + re.escape(machine) + r'(?!\w)', normalized):
        parts.append(machine)
    if station and not re.search(r'(?:^|[·\s])(?:НС|NS)\s*' + re.escape(station[2:]) + r'(?!\d)', normalized):
        parts.append(station)
    return ' · '.join([*parts, base]) if parts else base


def _queue_metadata(workspace, identifiers):
    """Read display names and request formats for the selected queue IDs.

    Uses the read-only queue DB, then its active-batch projection when needed.
    Returns only records available without opening a native project.
    """
    if not identifiers:return {}
    metadata={};database=within(workspace,'state/jobs/queue.sqlite')
    try:
        with closing(sqlite3.connect('file:'+quote(str(database.absolute()),safe='/:')+'?mode=ro',uri=True,timeout=.1)) as connection:
            placeholders=','.join('?' for _ in identifiers)
            for identifier,payload in connection.execute('SELECT id,request FROM jobs WHERE id IN ('+placeholders+')',tuple(identifiers)):
                try:
                    request=json.loads(payload)
                    source=request['source']
                    source_format='STARTER' if request.get('profile')==STARTER_PROJECT_PROFILE else source.get('format')
                    name=source.get('display_name') or ntpath.basename(source['path'].rstrip('\\/'))
                    if source_format in ('STEP7_CLASSIC', 'STARTER'):
                        name = classic_display_name(name, source['path'])
                    if source_format == 'WINCC_FLEXIBLE':
                        name += ' · WinCC flexible'
                    if source_format == 'STARTER' and 'STARTER' not in name.upper():
                        name = name + ' · STARTER'
                    if name:metadata[identifier]={'name':name,'source_format':source_format}
                except (ValueError,KeyError,TypeError,AttributeError):continue
    except (OSError,sqlite3.Error):pass
    # An accepted active batch keeps immutable display names even if the queue
    # database is temporarily unavailable. Historical single jobs use the DB.
    if identifiers-metadata.keys():
        try:
            pointer=read_json(within(workspace,'config/active_batch.json'))
            batch=read_json(within(workspace,'state/jobs/batches/'+pointer['batch_id']+'.json'))
            for job in batch['jobs']:
                if job['job_id'] in identifiers and job['job_id'] not in metadata and isinstance(job.get('name'),str) and job['name'].strip():
                    metadata[job['job_id']]={'name':job['name'],'source_format':job.get('source_format')}
        except (OSError,ValueError,KeyError,TypeError):pass
    return metadata


def _queue_names(workspace, identifiers):
    """Return display names for callers that only need titles."""
    return {identifier: item['name'] for identifier, item in _queue_metadata(workspace, identifiers).items()}


QUEUE_STATES = {
    'SUBMITTED': 'Постановка в очередь', 'QUEUED': 'В очереди',
    'PREPARING': 'Подготовка', 'RUNNING': 'Выполняется', 'VERIFYING': 'Проверяется',
    'SUCCEEDED': 'Завершено', 'PARTIAL': 'Частично выгружено', 'FAILED': 'Ошибка',
    'BLOCKED': 'Требуется действие', 'INTERRUPTED': 'Прервано', 'CANCELLED': 'Остановлено',
}

def queue_rows(workspace):
    """Project published queue statuses and show STARTER even before execution."""
    statuses=list_status(workspace);metadata=_queue_metadata(workspace,{row['job_id'] for row in statuses});rows=[]
    for row in statuses:
        d=row['details'];kind=row['execution_kind'];progress=project_progress(row)
        item=metadata.get(row['job_id'], {})
        source_format=None
        if d.get('winccflex_sql_instance') or item.get('source_format') == 'WINCC_FLEXIBLE':
            source_format='WINCC_FLEXIBLE'
        elif d.get('starter_job_path') or d.get('starter_run_path') or item.get('source_format') == 'STARTER':
            source_format='STARTER'
        elif d.get('classic_legacy_job_path') or d.get('classic_job_path'):
            source_format='STEP7_CLASSIC'
        label = QUEUE_STATES.get(row['state'], 'Статус неизвестен')
        if kind == 'SIMULATED':
            label += ' · имитация'
        elif kind == 'OFFLINE':
            label += ' · без запуска Siemens'
        rows.append({**row,'id':row['job_id'],'name':item.get('name',row['job_id']),'status':label,
            'stage':progress['error'] or progress['phase_label'], 'queue_stage':PHASES.get(progress['phase'], 'См. диагностику'),'completed':progress['processed'],'total':progress['total'],
            'remaining':progress['remaining'],'checkpoint':(d.get('receipt') or {}).get('path',''),
            'success':progress['success'],'skipped':1 if d.get('outcome')=='SKIPPED' else None,'backup':row['backup_status'],
            'classic':bool(d.get('classic_legacy_job_path')),'progress_unit':progress['unit'],
            'source_format':source_format,
            'percent':progress['percent'],
            'eta_seconds':None,'operation':kind})
    return rows


def run_local_once(workspace):
    from coordinator.runner import run_next
    from coordinator.store import JobStore
    with JobStore(workspace) as store:return run_next(store,lambda r:adapter_for(workspace,r))


def start_coordinator(workspace,simulation_delay=0,*,batch_id=None,job_id=None,retry_paused=False,managed_queue=False):
    if batch_id and job_id:raise ValueError("QUEUE_SCOPE_CONFLICT")
    if managed_queue and (batch_id or job_id):raise ValueError('QUEUE_SCOPE_CONFLICT')
    log=within(workspace,'logs/jobs/coordinator.log');log.parent.mkdir(parents=True,exist_ok=True)
    args=['--workspace',str(Path(workspace).absolute()),'run','--watch','--idle-seconds','60']
    if batch_id:args+=['--batch-id',batch_id]
    if job_id:args+=['--job-id',job_id]
    if managed_queue:args+=['--managed-queue']
    if retry_paused:args.append('--retry-paused')
    if simulation_delay:args+=['--simulation-delay',str(simulation_delay)]
    if getattr(sys,'frozen',False):command=[sys.executable,'--coordinator-mode',*args]
    else:command=[sys.executable,'-B','-m','coordinator.cli',*args]
    options={'creationflags':subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP} if os.name=='nt' else {'start_new_session':True}
    with log.open('ab') as out:
        child=subprocess.Popen(command,cwd=PACKAGE_ROOT,stdin=subprocess.DEVNULL,stdout=out,stderr=out,close_fds=True,**options)
    return {'pid':child.pid,'status':'COORDINATOR_START_REQUESTED'}


def resume_job(job_id,workspace):
    from coordinator.lock import ExecutionLock
    from coordinator.store import JobStore
    from coordinator.recovery import reconcile_locked
    with ExecutionLock(workspace),JobStore(workspace) as store:
        reconcile_locked(store)
        return store.resume(job_id)


def configure_backup(workspace,destination):
    root=no_links(workspace).resolve();target=no_links(destination).resolve()
    if target.is_relative_to(root):raise ValueError('BACKUP_MUST_BE_OUTSIDE_WORKSPACE')
    path=within(root,'config/settings.json')
    settings=read_json(path) if path.exists() else {'schema':'factory-settings-v1','native_enabled':False}
    settings['backup_destination']=str(target)
    atomic_json(path,settings)
    return {'status':'BACKUP_CONFIGURED','destination':str(target)}


def snapshot_now(workspace):
    from coordinator.settings import load_settings
    from coordinator.workspace_backup import create_workspace_snapshot
    destination=load_settings(workspace).backup_destination
    if destination is None:raise ValueError('BACKUP_DESTINATION_NOT_CONFIGURED')
    return create_workspace_snapshot(workspace,destination/'workspace')


def configure_consumer(workspace,root,seal):
    from coordinator.index_rebuild import validate_source
    catalog=validate_source(root,seal,full=False)
    path=within(workspace,'config/consumer.json')
    folder=no_links(root).resolve();base=no_links(workspace).resolve()
    if folder.is_relative_to(base):
        location=relative_posix(folder,base);mode='WORKSPACE_RELATIVE'
        if location=='.':raise ValueError('CONSUMER_MUST_HAVE_OWN_SUBDIRECTORY')
    else:location=str(folder);mode='EXTERNAL_ABSOLUTE'
    config={'schema':'factory-consumer-binding-v1','root':location,'root_mode':mode,'catalog_sha256':seal}
    atomic_json(path,config)
    return {'status':'CONSUMER_BOUND','assets':[{'asset_uuid':a['asset_uuid'],'name':a['canonical_name']} for a in catalog['assets']],**config}


def consumer_binding(workspace):
    config=read_json(within(workspace,'config/consumer.json'))
    if config.get('schema')!='factory-consumer-binding-v1':raise ValueError('CONSUMER_BINDING_SCHEMA')
    if config.get('root_mode')=='WORKSPACE_RELATIVE':config['root']=str(within(workspace,config['root']))
    elif config.get('root_mode','EXTERNAL_ABSOLUTE')!='EXTERNAL_ABSOLUTE' or not Path(config['root']).is_absolute():raise ValueError('CONSUMER_BINDING_PATH')
    return config


def consumer_assets(workspace):
    config=consumer_binding(workspace)
    from coordinator.index_rebuild import validate_source
    catalog=validate_source(config['root'],config['catalog_sha256'],full=False)
    return [{'asset_uuid':a['asset_uuid'],'name':a['canonical_name']} for a in catalog['assets']]


def query_consumer(workspace,operation='verify',asset=None,**filters):
    from coordinator.consumer_bridge import ConsumerBridge,CODE
    config=consumer_binding(workspace)
    return ConsumerBridge(config['root'],CODE/'base',config['catalog_sha256']).query(operation,asset,**filters)


def submit_rebuild(workspace,asset_uuid):
    config=consumer_binding(workspace)
    from coordinator.index_rebuild import rebuild_request,IndexRebuildAdapter
    doc=rebuild_request(config['root'],config['catalog_sha256'],asset_uuid,workspace=workspace)
    verdict=IndexRebuildAdapter(workspace).preflight(doc)
    if not verdict['eligible']:raise ValueError(str(verdict['reasons']))
    return submit(doc,workspace)


def adopt_rebuilt_index(workspace,job_id):
    from coordinator.client import get_status
    from coordinator.files import digest
    from coordinator.consumer_bridge import ConsumerBridge,CODE
    status=get_status(job_id,workspace)
    if status['state']!='SUCCEEDED' or not status['sealed'] or status['execution_kind']!='OFFLINE':raise ValueError('VERIFIED_REBUILD_JOB_REQUIRED')
    ref=status['details']['receipt'];path=within(workspace,ref['path'])
    if digest(path)!=ref['sha256']:raise ValueError('REBUILD_RECEIPT_CHANGED')
    receipt=read_json(path)
    if receipt['request']['operation']!='rebuild' or receipt['audit'].get('verified') is not True:raise ValueError('REBUILD_AUDIT_REQUIRED')
    result=receipt['result'];root=within(workspace,result['release_path'])
    ConsumerBridge(root,CODE/'base',result['catalog_sha256']).query('verify')
    return configure_consumer(workspace,root,result['catalog_sha256'])


def bound_project_request(project,workspace,*,destination=None,classic_mode=None,tia_mode=None):
    kind=project.get('metadata',{}).get('engineering_format') or project.get('format')
    if tia_mode is not None and kind!='TIA_PORTAL':
        raise ValueError('TIA_EXPORT_MODE')
    if kind=='WINCC_FLEXIBLE':
        from coordinator.winccflex_export import winccflex_request
        return winccflex_request(project,workspace,destination)
    if kind=='STARTER':
        from coordinator.starter_export import starter_request
        return starter_request(project,workspace,destination)
    if project.get('metadata',{}).get('classic_route')=='NATIVE_READER':
        from coordinator.classic_native_reader import native_reader_request
        return native_reader_request(project,destination=destination,mode=classic_mode)
    if project.get('metadata',{}).get('classic_route')=='LEGACY_ORIGINAL':
        from coordinator.classic_legacy import legacy_request
        return legacy_request(project,destination=destination,mode=classic_mode)
    if kind in ('STEP7','STEP7_CLASSIC'):
        if classic_mode is not None:
            raise ValueError('CLASSIC_EXPORT_MODE')
        raise ValueError('Выберите исходный проект из списка SIMATIC Manager (CLASSIC_COM_SELECTION_REQUIRED)')
    if classic_mode is not None:
        raise ValueError('CLASSIC_EXPORT_MODE')
    if kind=='TIA_PORTAL' and Path(str(project.get('path'))).suffix.lower() == tia_project_suffix(str(project.get('version'))):
        from coordinator.tia_v17 import project_request_v17
        return project_request_v17(project,workspace,destination,tia_mode=tia_mode)
    from coordinator.settings import load_settings
    from coordinator.files import digest
    settings=load_settings(workspace)
    if not settings.campaign_profile:raise ValueError('NEW_WINDOWS_CONTEXT_REQUIRED')
    campaign=read_json(settings.campaign_profile)
    meta=project.get('metadata',{})
    descriptor=project.get('descriptor_id') or meta.get('descriptor_id') or meta.get('descriptor',{}).get('descriptor_id') or project.get('id')
    ref=campaign['contexts'].get(descriptor)
    if not ref:raise ValueError('EXACT_NATIVE_CONTEXT_REQUIRED')
    path=within(workspace,ref['path'])
    if digest(path)!=ref['sha256']:raise ValueError('NATIVE_CONTEXT_CHANGED')
    ctx=read_json(path,16*1024*1024)
    import ntpath
    selected=project.get('path');selected_hash=project.get('source_hash');selected_version=str(project.get('version',''))
    if (not selected or ntpath.normcase(ntpath.normpath(selected))!=ntpath.normcase(ntpath.normpath(ctx['full_path']))
            or selected_hash!=ctx['source_sha256'] or selected_version!=ctx['exact_version']):raise ValueError('SELECTED_SOURCE_CONTEXT_MISMATCH')
    if digest(no_links(selected))!=selected_hash:raise ValueError('SELECTED_SOURCE_CONTEXT_CHANGED')
    if ctx['asset_uuid']!=project.get('asset_uuid'):raise ValueError('NATIVE_PHYSICAL_OWNER_MISMATCH')
    selection=project.get('native_selection') or ctx.get('export_selection')
    if not selection:raise ValueError('EXACT_NATIVE_SELECTION_REQUIRED')
    doc={'schema':'factory-job-request-v2','request_id':str(uuid.uuid4()),'operation':'create','execution_kind':'NATIVE',
        'profile':'DIAGNOSTIC_CORE','source':{'descriptor_id':descriptor,'path':ctx['full_path'],
            'expected_sha256':ctx['source_sha256'],'container_manifest_sha256':ctx['container_manifest_sha256'],
            'format':'TIA_PORTAL','exact_version':ctx['exact_version']},
        'identity':{'asset_uuid':ctx['asset_uuid'],'authoritative':True,'reviewed':True},'selection':selection,'checkpoint':None}
    from coordinator.native_context import validate_context
    if destination is not None:doc.update(schema='factory-job-request-v3',delivery={'destination':str(Path(destination).absolute())})
    validate_request(doc);validate_context(doc,ctx)
    return doc


def retry_job(job_id,workspace):
    """Retry supported jobs after reconciling and proving native cleanup."""
    from coordinator.client import get_status
    from coordinator.store import JobStore
    with JobStore(workspace) as store:
        doc=store.request(job_id)
    # resume_job reconciles under the same OS lock before looking at the state.
    # A dead coordinator may still have a published RUNNING snapshot.
    if doc['execution_kind']=='SIMULATED':return resume_job(job_id,workspace)
    status=get_status(job_id,workspace)
    from coordinator.batches import batch_status
    from coordinator.classic_legacy import is_legacy_request
    from coordinator.recovery import reconcile
    if doc['profile'] in (STARTER_PROJECT_PROFILE,'WINCC_FLEX_PROJECT') and status['state'] in ACTIVE:
        with JobStore(workspace) as store:
            reconcile(store)
            status = store.status(job_id)
    active = batch_status(workspace)
    if (is_legacy_request(doc) and status['state']=='QUEUED' and active.get('pause')
            and any(row['job_id']==job_id for row in active['jobs'])):
        return {'batch_id':active['batch_id'],'status':'BATCH_RETRY_REQUESTED','retry_paused':True}
    if (is_legacy_request(doc) and any(row['job_id'] == job_id for row in active['jobs'])
            and (status['state'] in ('PREPARING', 'RUNNING', 'VERIFYING')
                 or status['details'].get('recovery') in
                 ('CLASSIC_REBOOT_RETRY_PENDING', 'CLASSIC_REBOOT_REQUEUED'))):
        with JobStore(workspace, batch_id=active['batch_id']) as store:
            reconcile(store)
            status = store.status(job_id)
        if status['state'] == 'QUEUED' and status['details'].get('recovery') == 'CLASSIC_REBOOT_REQUEUED':
            return {'batch_id':active['batch_id'], 'status':'CLASSIC_REBOOT_REQUEUED'}

    if status['state'] not in ('BLOCKED','FAILED','CANCELLED','INTERRUPTED','PARTIAL'):raise ValueError('RETRY_ONLY_FAILED_OR_BLOCKED_PROJECT')
    if doc['execution_kind']!='NATIVE':return resume_job(job_id,workspace)
    from coordinator.classic_legacy import legacy_retry_request
    from coordinator.classic_native_reader import is_native_reader_request
    if is_native_reader_request(doc):
        doc['request_id']=str(uuid.uuid4());doc=validate_request(doc)
        from coordinator.batches import BatchSubmissionLock, make_batch, require_no_running_native_job, submit_batch
        with BatchSubmissionLock(workspace):
            require_no_running_native_job(workspace)
            return submit_batch(make_batch([doc],'Повтор выгрузки STEP 7 Classic (NativeReader)'),workspace)
    if is_legacy_request(doc):
        if (status['details'].get('native_launch_attempted') or status['details'].get('native_manager_launch_attempted')) and not status.get('cleanup_proven'):raise ValueError('NATIVE_CLEANUP_REVIEW_REQUIRED')
        if status['state']=='PARTIAL':doc=legacy_retry_request(doc,status)
        else:
            doc['request_id']=str(uuid.uuid4());doc=validate_request(doc)
        from coordinator.batches import BatchSubmissionLock, make_batch, require_no_running_native_job, submit_batch
        with BatchSubmissionLock(workspace):
            require_no_running_native_job(workspace)
            return submit_batch(make_batch([doc],'Продолжение Simatic Manager проекта'),workspace)
    if doc['source'].get('format')=='STEP7_CLASSIC':
        raise ValueError('Выберите исходный проект из списка SIMATIC Manager (CLASSIC_COM_SELECTION_REQUIRED)')
    if doc['profile'] in (STARTER_PROJECT_PROFILE,'WINCC_FLEX_PROJECT'):
        if not status.get('cleanup_proven') and (status['state'] == 'INTERRUPTED' or status['details'].get('native_launch_attempted')):
            from coordinator.recovery import review_starter_cleanup
            from coordinator.recovery import review_winccflex_cleanup
            if doc['profile'] == 'WINCC_FLEX_PROJECT':
                if not review_winccflex_cleanup(workspace,job_id):
                    raise ValueError('WINCCFLEX_DETACH_UNPROVEN')
            elif not review_starter_cleanup(workspace, job_id):
                raise ValueError('STARTER_CLEANUP_UNPROVEN')
        doc['request_id'] = str(uuid.uuid4())
        from coordinator.batches import BatchSubmissionLock, make_batch, require_no_active_batch, require_no_running_native_job, submit_batch
        with BatchSubmissionLock(workspace):
            require_no_running_native_job(workspace)
            require_no_active_batch(workspace)
            return submit_batch(make_batch([validate_request(doc)], 'Повтор выгрузки '+doc['source']['format']), workspace)
    if doc['profile'] in TIA_PROJECT_PROFILES:
        if not status.get('cleanup_proven') and (status['state']=='INTERRUPTED' or status['details'].get('native_launch_attempted')):
            from coordinator.recovery import review_tia_v17_cleanup
            if not review_tia_v17_cleanup(workspace,job_id):
                raise ValueError('TIA_V17_CLEANUP_UNPROVEN')
        doc['request_id']=str(uuid.uuid4())
        from coordinator.batches import BatchSubmissionLock, make_batch, require_no_active_batch, require_no_running_native_job, submit_batch
        with BatchSubmissionLock(workspace):
            require_no_running_native_job(workspace)
            require_no_active_batch(workspace)
            return submit_batch(make_batch([validate_request(doc)],'Повтор выгрузки TIA Portal V' + doc['source']['exact_version']),workspace)
    if status['state']=='PARTIAL':raise ValueError('NATIVE_TAIL_PLAN_REQUIRED: полученные данные сохранены; повтор всей выгрузки не выполняется')
    raise ValueError('TIA_REQUIRES_EXACT_NEW_TAIL_SELECTION')


def configure_classic_identity(workspace,registry,bindings):
    import csv,io,hashlib
    from coordinator.files import publish_bytes,digest
    refs={}
    for name,path,required in [('registry',registry,{'AssetUuid','Status'}),('bindings',bindings,{'AssetUuid','ProjectKey','ProjectPath','BindingStatus'})]:
        data=no_links(path).read_bytes()
        if len(data)>16*1024*1024:raise ValueError('IDENTITY_FILE_BOUND')
        rows=csv.DictReader(io.StringIO(data.decode('utf-8-sig')))
        if not required.issubset(set(rows.fieldnames or [])):raise ValueError('IDENTITY_CSV_FIELDS')
        pin=hashlib.sha256(data).hexdigest();relative='config/classic/'+name+'_'+pin[:16]+'.csv'
        target=within(workspace,relative);publish_bytes(target,data,immutable=True)
        refs[name]={'path':relative,'sha256':digest(target)}
    atomic_json(within(workspace,'config/classic/identity.json'),refs)
    return {'status':'CLASSIC_IDENTITY_BOUND'}
