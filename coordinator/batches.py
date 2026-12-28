"""One immutable, data-only intake envelope for a user-selected export batch."""
import hashlib
import json
import ntpath
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime,timezone
from .contracts import validate_request,uid,text,ACTIVE,TERMINAL
from .files import within,atomic_json,read_json,canonical
from .lock import ExecutionLock

MAX_BATCH_BYTES=8*1024*1024


class BatchSubmissionLock(ExecutionLock):
    """Serialize GUI submissions without taking the native execution lock."""
    def __init__(self,workspace):
        self.path=within(workspace,'state/jobs/batch_submission.lock');self.file=None


def require_no_active_batch(workspace, *, allow_waiting_demo=False):
    active=batch_status(workspace)
    pending = [row for row in active['jobs'] if row['state'] not in TERMINAL]
    if allow_waiting_demo and all(row['execution_kind'] == 'SIMULATED' and row['state'] in ('SUBMITTED', 'QUEUED')
                                  for row in pending):
        return
    if pending:
        raise ValueError('BATCH_ALREADY_ACTIVE: текущий пакет ещё не завершён. Ход выгрузки — в очереди.')


def running_native_job(workspace, rows=None):
    if rows is None:
        from .client import list_status
        rows = list_status(workspace)
    return next((row for row in rows if row.get('execution_kind') == 'NATIVE' and row['state'] in ACTIVE), None)


def require_no_running_native_job(workspace):
    if running_native_job(workspace):
        raise ValueError('BATCH_ALREADY_ACTIVE: уже выполняется выгрузка Siemens. Ход выгрузки — в очереди.')


def validate_batch(doc):
    if not isinstance(doc,dict) or set(doc)!={'schema','batch_id','name','created_utc','requests'} or doc['schema']!='factory-job-batch-v1':raise ValueError('BATCH_SCHEMA')
    uid(doc['batch_id']);text(doc['name'])
    stamp=datetime.fromisoformat(doc['created_utc'])
    if stamp.tzinfo is None:raise ValueError('BATCH_TIMEZONE')
    if not isinstance(doc['requests'],list) or not 1<=len(doc['requests'])<=500 or len(canonical(doc))>MAX_BATCH_BYTES:raise ValueError('BATCH_BOUND')
    requests=[validate_request(row) for row in doc['requests']]
    if len({r['request_id'] for r in requests})!=len(requests):raise ValueError('DUPLICATE_BATCH_REQUEST')
    return {**doc,'requests':requests}


def make_batch(requests,name='Выгрузка проектов'):
    return validate_batch({'schema':'factory-job-batch-v1','batch_id':str(uuid.uuid4()),'name':name,
        'created_utc':datetime.now(timezone.utc).isoformat(),'requests':requests})


def batch_metadata(doc):
    return {k:doc[k] for k in ('schema','batch_id','name','created_utc')}|{'jobs':[
        {'job_id':r['request_id'],'name':r['source'].get('display_name') or ntpath.basename(r['source']['path']) or r['source']['descriptor_id'],
         'execution_kind':r['execution_kind'],'source_format':r['source'].get('format','SIMULATED'),
         **({'classic_engine':r['source']['classic_engine']} if 'classic_engine' in r['source'] else {})}
        for r in doc['requests']]}


def submit_batch(doc,workspace):
    doc=validate_batch(doc)
    atomic_json(within(workspace,'state/jobs/batch_inbox/'+doc['batch_id']+'.json'),doc,immutable=True)
    atomic_json(within(workspace,'config/active_batch.json'),{'batch_id':doc['batch_id']})
    return {'batch_id':doc['batch_id'],'jobs':len(doc['requests']),'status':'SUBMITTED','native_launched':False}


def batch_status(workspace,batch_id=None):
    if batch_id is None:
        pointer=within(workspace,'config/active_batch.json')
        if not pointer.exists():return {'batch_id':None,'jobs':[],'total':0,'name':'Очередь не выбрана','pause':None}
        batch_id=read_json(pointer)['batch_id']
    uid(batch_id)
    metadata=within(workspace,'state/jobs/batches/'+batch_id+'.json')
    try:
        batch=read_json(metadata,MAX_BATCH_BYTES)
    except FileNotFoundError:
        inbox=within(workspace,'state/jobs/batch_inbox/'+batch_id+'.json')
        try:
            batch=batch_metadata(validate_batch(read_json(inbox,MAX_BATCH_BYTES)))
        except FileNotFoundError:
            database=within(workspace,'state/jobs/queue.sqlite')
            if not database.is_file():raise
            try:
                with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
                    record=db.execute('SELECT metadata FROM batches WHERE id=?',(batch_id,)).fetchone()
            except sqlite3.Error as error:
                raise RuntimeError('BATCH_METADATA_UNAVAILABLE') from error
            if record is None:raise
            batch=json.loads(record[0])
    rows=[]
    for job in batch['jobs']:
        path=within(workspace,'state/jobs/status/'+job['job_id']+'.json')
        status=read_json(path) if path.exists() else {'job_id':job['job_id'],'state':'SUBMITTED','execution_kind':job['execution_kind'],'details':{}}
        row = {**status,'name':job['name'],'source_format':job['source_format']}
        if 'classic_engine' in job:
            row['classic_engine'] = job['classic_engine']
        rows.append(row)
    pause_path=within(workspace,'state/jobs/pauses/'+batch_id+'.json')
    pause=read_json(pause_path) if pause_path.exists() else None
    if pause and not any(r['job_id']==pause['job_id'] and r['state']=='QUEUED' for r in rows):
        pause=None
    return {**batch,'jobs':rows,'total':len(rows),'pause':pause}


def batch_for_job(workspace, job_id):
    uid(job_id)
    for path in within(workspace, 'state/jobs/batches').glob('*.json'):
        try:
            batch = read_json(within(path.parent, path.name), MAX_BATCH_BYTES)
            if any(job['job_id'] == job_id for job in batch['jobs']):
                return batch_status(workspace, batch['batch_id'])
        except (OSError, KeyError, ValueError):
            continue
    return None


def _batch_stop_path(workspace, batch_id):
    return within(workspace, 'state/jobs/batch_stops/'+uid(batch_id)+'.json')


def _job_stop_path(workspace, job_id):
    return within(workspace, 'state/jobs/stop/'+uid(job_id)+'.json')


def stop_batch(workspace,batch_id=None):
    with BatchSubmissionLock(workspace):
        batch=batch_status(workspace,batch_id)
        identifier=batch['batch_id']
        if identifier is None:
            raise ValueError('BATCH_NOT_FOUND')
        path=_batch_stop_path(workspace,identifier)
        if path.exists():
            stopped=read_json(path)['jobs']
        else:
            rows=sorted(batch['jobs'],key=lambda job:job['state'] in ACTIVE)
            stopped=[row['job_id'] for row in rows if row['state'] not in TERMINAL
                     and not _job_stop_path(workspace,row['job_id']).exists()]
            atomic_json(path,{'batch_id':identifier,'jobs':stopped},immutable=True)
        for job_id in stopped:
            atomic_json(_job_stop_path(workspace,job_id),
                        {'schema':'factory-job-stop-v1','job_id':job_id},immutable=True)
    return {'status':'BATCH_STOP_REQUESTED','batch_id':identifier}


def _legacy_batch_stop_ids(workspace, batch):
    """Recognize a complete group of stop files from versions without a batch marker."""
    queued = [row['job_id'] for row in batch['jobs'] if row['state'] in ('SUBMITTED','QUEUED')]
    if not queued:
        return []
    try:
        times = [_job_stop_path(workspace, identifier).stat().st_mtime for identifier in queued]
    except FileNotFoundError:
        return []
    first, last = min(times), max(times)
    if last-first > 2:
        return []
    result = list(queued)
    for row in batch['jobs']:
        if row['state'] != 'CANCELLED':
            continue
        try:
            stamp = _job_stop_path(workspace,row['job_id']).stat().st_mtime
        except FileNotFoundError:
            continue
        if first-2 <= stamp <= last+2:
            result.append(row['job_id'])
    return result


def resume_stopped_batch(workspace, batch_id=None):
    from .store import JobStore

    with BatchSubmissionLock(workspace):
        batch=batch_status(workspace,batch_id)
        identifier=batch['batch_id']
        if identifier is None:
            return None
        marker=_batch_stop_path(workspace,identifier)
        if marker.exists():
            document=read_json(marker)
            if document['batch_id']!=identifier:
                raise ValueError('BATCH_STOP_ID_MISMATCH')
            jobs=set(document['jobs'])
        else:
            jobs=set(_legacy_batch_stop_ids(workspace,batch))
            if not jobs:
                return None
        if not jobs.issubset({row['job_id'] for row in batch['jobs']}):
            raise ValueError('BATCH_STOP_JOB_MISMATCH')
        with ExecutionLock(workspace), JobStore(workspace,batch_id=identifier) as store:
            from .recovery import reconcile_locked
            from .intake import ingest
            reconcile_locked(store)
            ingest(store)
            resumed=0
            for row in batch['jobs']:
                job_id=row['job_id']
                if job_id not in jobs:
                    continue
                status=store.status(job_id)
                if status['state']=='CANCELLED' and status['cleanup_proven']:
                    store.transition(job_id,'QUEUED',phase='QUEUED',finished_utc=None,started_utc=None,
                                     error=None,classic_legacy_job_path=None,native_launch_attempted=False,
                                     recovery='BATCH_STOP_RESUMED')
                elif status['state']!='QUEUED':
                    continue
                _job_stop_path(workspace,job_id).unlink(missing_ok=True)
                resumed+=1
            marker.unlink(missing_ok=True)
        return {'status':'BATCH_RESUMED','batch_id':identifier,'jobs_resumed':resumed}

