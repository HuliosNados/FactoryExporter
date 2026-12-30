"""Mutable operator queue; immutable jobs, receipts and historical batches stay intact.

Only the managed runner dispatches entries. The existing ExecutionLock still owns
every adapter invocation. All UI commands are durable before acknowledgement.
"""
import copy
import json
import ntpath
import time
import uuid
from contextlib import closing
from pathlib import Path
from .contracts import ACTIVE, TERMINAL, validate_request
from .files import canonical, within
from .lock import ExecutionLock, Busy
from .store import JobStore, now


def path_key(path):
    return ntpath.normpath(str(path).replace('/', '\\')).casefold()


def queue_source_key(doc):
    """Build queue deduplication key allowing PLC + STARTER sibling jobs on one ``.s7p``."""
    base = path_key(doc['source']['path'])
    if doc['source'].get('format') == 'WINCC_FLEXIBLE':
        return 'winccflex:' + base
    if doc['source'].get('format') == 'STARTER':
        return 'starter:' + base
    return base


def ensure_schema(store):
    store.db.executescript('''
        CREATE TABLE IF NOT EXISTS operator_queue(
          entry_id TEXT PRIMARY KEY, job_id TEXT UNIQUE NOT NULL,
          position INTEGER NOT NULL, source_root TEXT NOT NULL,
          source_key TEXT NOT NULL, removed INTEGER NOT NULL DEFAULT 0,
          command TEXT NOT NULL DEFAULT '', pending_resume INTEGER NOT NULL DEFAULT 0,
          outcome TEXT NOT NULL DEFAULT '', previous_jobs TEXT NOT NULL DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS operator_control(
          singleton INTEGER PRIMARY KEY CHECK(singleton=1),
          mode TEXT NOT NULL, current_job_id TEXT, started_utc TEXT,
          finished_utc TEXT, error TEXT, legacy_imported INTEGER NOT NULL DEFAULT 0);
        INSERT OR IGNORE INTO operator_control(singleton,mode) VALUES(1,'idle');
    ''')
    if 'requested_utc' not in {r[1] for r in store.db.execute('PRAGMA table_info(operator_control)')}:
        try:store.db.execute('ALTER TABLE operator_control ADD COLUMN requested_utc TEXT')
        except __import__('sqlite3').OperationalError as error:
            if 'duplicate column' not in str(error):raise


def insert_entries(db, documents, roots):
    """Called inside JobStore's acceptance transaction, before job inserts."""
    if len(documents) != len(roots):raise ValueError('QUEUE_SOURCE_COUNT')
    accepted = []
    position = db.execute('SELECT COALESCE(MAX(position),0) FROM operator_queue WHERE removed=0').fetchone()[0]
    for doc, root in zip(documents, roots):
        key = queue_source_key(doc)
        duplicate = db.execute('''SELECT 1 FROM operator_queue q LEFT JOIN jobs j ON j.id=q.job_id
          WHERE q.removed=0 AND q.source_key=? AND
          (q.pending_resume=1 OR j.state IN ('QUEUED','PREPARING','RUNNING','VERIFYING') OR j.id IS NULL)''', (key,)).fetchone()
        if duplicate:continue
        if db.execute('SELECT 1 FROM operator_queue WHERE job_id=?', (doc['request_id'],)).fetchone():continue
        position += 1
        db.execute('''INSERT INTO operator_queue(entry_id,job_id,position,source_root,source_key)
                      VALUES(?,?,?,?,?)''', (str(uuid.uuid4()), doc['request_id'], position, str(root), key))
        accepted.append(doc)
    return accepted


def append_requests(workspace, documents, roots=None):
    docs = [validate_request(d) for d in documents]
    roots = roots if roots is not None else ['']*len(docs)
    with JobStore(workspace) as store:
        return store.accept_many(docs, queue_roots=roots)


def _open(workspace):
    store = JobStore(workspace)
    ensure_schema(store)
    return store


def snapshot(workspace, *, include_removed=False):
    with _open(workspace) as store:
        control = dict(store.db.execute('SELECT * FROM operator_control WHERE singleton=1').fetchone())
        rows = []
        for entry in store.db.execute('SELECT * FROM operator_queue '+('' if include_removed else 'WHERE removed=0 ')+'ORDER BY position,entry_id').fetchall():
            status = store.status(entry['job_id'])
            source = store.request(entry['job_id'])['source']
            row = {**status, **dict(entry), 'source_path':source['path'], 'source_format':source.get('format'),
                   'name':source.get('display_name') or ntpath.splitext(ntpath.basename(source['path']))[0],
                   'exact_version':source.get('exact_version'), 'classic_engine':source.get('classic_engine'),
                   'queue_result':entry['outcome']}
            if not row['queue_result'] and status['state'] in TERMINAL:
                row['queue_result'] = ('skipped' if status['details'].get('outcome')=='SKIPPED' else
                    {'SUCCEEDED':'success','PARTIAL':'partial'}.get(status['state'], 'error'))
            rows.append(row)
        return {'managed':True, 'control':control, 'rows':rows}


def _guard(workspace):
    guard = ExecutionLock(workspace)
    guard.path = within(workspace,'state/jobs/operator_runner.lock')
    return guard


def runner_active(workspace):
    try:
        with _guard(workspace):return False
    except Busy:return True


def recover(workspace):
    """Never resume a dead runner implicitly. Inspect only under the native lock."""
    if runner_active(workspace):return False
    from .recovery import reconcile_locked
    with _guard(workspace), ExecutionLock(workspace), _open(workspace) as store:
        reconcile_locked(store)
        with store.db:
            store.db.execute('BEGIN IMMEDIATE')
            control = store.db.execute('SELECT * FROM operator_control').fetchone()
            if control['mode'] in ('running','pausing'):
                store.db.execute("UPDATE operator_queue SET pending_resume=1,command='' WHERE removed=0 AND job_id=? AND command<>'skip' AND job_id IN (SELECT id FROM jobs WHERE state IN ('INTERRUPTED','CANCELLED'))", (control['current_job_id'],))
                store.db.execute("UPDATE operator_control SET mode='paused',current_job_id=NULL,error='RUNNER_INTERRUPTED' WHERE singleton=1")
    return True


def start(workspace):
    if not runner_active(workspace):recover(workspace)
    with _open(workspace) as store, store.db:
        store.db.execute('BEGIN IMMEDIATE')
        control = store.db.execute('SELECT * FROM operator_control').fetchone()
        if control['mode']=='pausing':raise ValueError('QUEUE_STILL_PAUSING')
        if control['mode']=='running':return dict(control)
        stamp=now()
        store.db.execute("UPDATE operator_control SET mode='running',finished_utc=NULL,error=NULL,requested_utc=?,started_utc=CASE WHEN finished_utc IS NOT NULL OR started_utc IS NULL THEN ? ELSE started_utc END WHERE singleton=1", (stamp,stamp))
    return snapshot(workspace)['control']


def pause(workspace):
    with _open(workspace) as store, store.db:
        store.db.execute('BEGIN IMMEDIATE')
        control = store.db.execute('SELECT * FROM operator_control').fetchone()
        current = control['current_job_id']
        if control['mode']!='running':return
        if current:
            store.db.execute("UPDATE operator_queue SET command='pause' WHERE job_id=? AND removed=0", (current,))
        store.db.execute('UPDATE operator_control SET mode=? WHERE singleton=1', ('pausing' if current else 'paused',))


def stop_requested(workspace, identifier):
    # A short read connection avoids sharing SQLite across GUI/adapter threads.
    import sqlite3
    try:
        with closing(sqlite3.connect(within(workspace,'state/jobs/queue.sqlite'), timeout=1)) as db:
            row = db.execute('SELECT command FROM operator_queue WHERE job_id=? AND removed=0', (identifier,)).fetchone()
            return bool(row and row[0] in ('pause','skip'))
    except sqlite3.OperationalError as error:
        if 'no such table' in str(error):return False
        raise


def skip_current(workspace):
    with _open(workspace) as store, store.db:
        store.db.execute('BEGIN IMMEDIATE')
        control = store.db.execute('SELECT * FROM operator_control').fetchone()
        identifier = control['current_job_id']
        if control['mode']!='running' or not identifier:raise ValueError('NO_EXECUTING_PROJECT')
        # current is claimed before preflight: skip also cancels prelaunch waits.
        store.db.execute("UPDATE operator_queue SET command='skip' WHERE job_id=? AND removed=0", (identifier,))


def _renumber(db):
    for position, row in enumerate(db.execute('SELECT entry_id FROM operator_queue WHERE removed=0 ORDER BY position,entry_id').fetchall(), 1):
        db.execute('UPDATE operator_queue SET position=? WHERE entry_id=?', (position,row[0]))


def _hide(store, identifier):
    row = store.db.execute('''SELECT q.*,j.state,j.request,j.details FROM operator_queue q JOIN jobs j ON j.id=q.job_id
                             WHERE q.job_id=? AND q.removed=0''', (identifier,)).fetchone()
    if not row:raise ValueError('QUEUE_ENTRY_NOT_FOUND')
    control = store.db.execute('SELECT mode,current_job_id FROM operator_control').fetchone()
    current = control['current_job_id']
    if row['state'] in ACTIVE or current==identifier:raise ValueError('CANNOT_REMOVE_EXECUTING_PROJECT')
    if row['pending_resume']:
        if control['mode'] in ('running','pausing'):raise ValueError('CANNOT_REMOVE_EXECUTING_PROJECT')
        doc = json.loads(row['request'])
        details = json.loads(row['details'] or '{}')
        if doc.get('execution_kind')=='NATIVE' and not details.get('cleanup_proven'):
            raise ValueError('NATIVE_CLEANUP_REVIEW_REQUIRED')
    if row['state']=='QUEUED':
        # Same transaction as hiding: no orphan runnable job after a crash.
        details = {'cleanup_proven':True,'finished_utc':now(),'outcome':'REMOVED_FROM_QUEUE'}
        stamp = now()
        store.db.execute("UPDATE jobs SET state='CANCELLED',details=?,updated=? WHERE id=?", (canonical(details).decode(),stamp,identifier))
        store.db.execute("INSERT INTO events(job_id,state,payload,timestamp) VALUES(?,?,?,?)", (identifier,'CANCELLED',canonical(details).decode(),stamp))
        store._queue_projection('status',identifier)
    store.db.execute('UPDATE operator_queue SET removed=1,pending_resume=0 WHERE job_id=?', (identifier,))
    if control['mode']=='paused':
        left = store.db.execute('''SELECT 1 FROM operator_queue q JOIN jobs j ON j.id=q.job_id
                                   WHERE q.removed=0 AND (q.pending_resume=1 OR j.state='QUEUED') LIMIT 1''').fetchone()
        if not left:
            store.db.execute("UPDATE operator_control SET mode='idle',error=NULL WHERE singleton=1")


def remove(workspace, identifier):
    with _open(workspace) as store:
        with store.db:
            store.db.execute('BEGIN IMMEDIATE');_hide(store, identifier);_renumber(store.db)
        store.replay_projections()


def clear_processed(workspace):
    with _open(workspace) as store, store.db:
        store.db.execute('BEGIN IMMEDIATE')
        store.db.execute('''UPDATE operator_queue SET removed=1 WHERE removed=0 AND pending_resume=0
          AND job_id IN (SELECT id FROM jobs WHERE state IN ('BLOCKED','SUCCEEDED','PARTIAL','FAILED','INTERRUPTED','CANCELLED'))
          AND job_id<>COALESCE((SELECT current_job_id FROM operator_control),'')''')
        _renumber(store.db)


def reorder(workspace, identifiers):
    with _open(workspace) as store, store.db:
        store.db.execute('BEGIN IMMEDIATE')
        waiting = store.db.execute('''SELECT q.job_id,q.position FROM operator_queue q JOIN jobs j ON j.id=q.job_id
          WHERE q.removed=0 AND q.pending_resume=0 AND j.state='QUEUED'
          AND q.job_id<>COALESCE((SELECT current_job_id FROM operator_control),'') ORDER BY q.position''').fetchall()
        if len(identifiers)!=len(waiting) or set(identifiers)!={r['job_id'] for r in waiting}:raise ValueError('REORDER_WAITING_ONLY')
        for row, identifier in zip(waiting,identifiers):
            store.db.execute('UPDATE operator_queue SET position=? WHERE job_id=?', (row['position'],identifier))


def _source_waiting(store, source):
    key=path_key(source).rstrip('\\')
    return [row['job_id'] for row in store.db.execute('''SELECT q.job_id,j.request FROM operator_queue q JOIN jobs j ON j.id=q.job_id
      WHERE q.removed=0 AND q.pending_resume=0 AND j.state='QUEUED'
      AND q.job_id<>COALESCE((SELECT current_job_id FROM operator_control),'')''')
      if (value:=path_key(json.loads(row['request'])['source']['path']))==key or value.startswith(key+'\\')]


def source_waiting_count(workspace, source):
    with _open(workspace) as store:return len(_source_waiting(store, source))


def remove_source_waiting(workspace, source):
    with _open(workspace) as store:
        with store.db:
            store.db.execute('BEGIN IMMEDIATE')
            identifiers=_source_waiting(store, source)
            for identifier in identifiers:_hide(store,identifier)
            _renumber(store.db)
        store.replay_projections()
    return len(identifiers)


def _timeout_limit_key(doc, old):
    """Return the primary timeout resource_limits key for a request/status."""
    fmt = doc.get('source', {}).get('format')
    err = str((old.get('details') or {}).get('error') or '')
    if fmt == 'TIA_PORTAL':
        if 'PORTAL_START' in err or 'OPEN' in err:
            return 'tia_open_timeout_seconds'
        return 'tia_total_timeout_seconds'
    if fmt == 'STARTER':
        return 'starter_timeout_seconds'
    if fmt == 'WINCC_FLEXIBLE':
        return 'winccflex_timeout_seconds'
    return 'classic_timeout_seconds'


def _refresh_request_source_pins(doc):
    """Recompute read-only source SHA-256 and container manifest pins for an explicit retry."""
    from .files import digest, source_path
    source = doc['source']
    path = source_path(source['path'])
    if not path.is_file():
        raise ValueError('SOURCE_FILE_MISSING')
    source['expected_sha256'] = digest(path)
    fmt = source.get('format')
    if fmt == 'TIA_PORTAL' and source.get('container_manifest_sha256'):
        from .tia_v17 import direct_source_manifest
        source['container_manifest_sha256'] = direct_source_manifest(path)['direct_source_sha256']
    elif fmt == 'STARTER' and source.get('container_manifest_sha256'):
        from .starter_export import starter_container_manifest
        _, pin = starter_container_manifest(path)
        source['container_manifest_sha256'] = pin
    elif fmt == 'WINCC_FLEXIBLE' and source.get('container_manifest_sha256'):
        from .winccflex_export import inventory, manifest
        panels, _ = inventory(path)
        source['container_manifest_sha256'] = manifest(path, panels)


def _repeat_document(store, identifier, *, overrides=None):
    old=store.status(identifier);doc=copy.deepcopy(store.request(identifier))
    if old['state'] not in TERMINAL:raise ValueError('REPEAT_PROCESSED_ONLY')
    d=old['details']
    if doc['execution_kind']=='NATIVE' and (d.get('native_launch_attempted') or d.get('native_manager_launch_attempted') or d.get('native_job_path') or d.get('tia_native_run') or d.get('classic_job_path') or old['state']=='INTERRUPTED') and not old['cleanup_proven']:
        raise ValueError('NATIVE_CLEANUP_REVIEW_REQUIRED')
    opts = dict(overrides or {})
    from .classic_legacy import is_legacy_request,legacy_retry_request
    from .classic_native_reader import CLASSIC_NATIVE_SELECTION, is_classic_direct_request
    if opts.get('classic_engine') in ('native_reader', 'com_legacy') and doc['source'].get('format') == 'STEP7_CLASSIC':
        target_engine = opts['classic_engine']
        if target_engine == 'native_reader':
            doc['selection'] = copy.deepcopy(CLASSIC_NATIVE_SELECTION)
            doc['operation'] = 'create'
            doc['checkpoint'] = None
            doc['source']['classic_engine'] = 'native_reader'
            doc['source']['classic_mode'] = 'full'
            doc['source'].pop('com_log_path', None)
        else:
            com_log = opts.get('com_log_path') or doc['source'].get('com_log_path') or str(Path(doc['source']['path']).parent)
            doc['selection'] = [{'object_id': 'CLASSIC_PROJECT_LEGACY_FULL', 'owner': 'PROJECT_SCOPE', 'software': 'STEP7_CLASSIC'}]
            doc['operation'] = 'create'
            doc['checkpoint'] = None
            doc['source']['classic_engine'] = 'com_legacy'
            doc['source']['classic_mode'] = opts.get('classic_mode') or 'full'
            doc['source']['com_log_path'] = str(com_log)
    if opts.get('tia_mode') in ('compact', 'full') and doc['source'].get('format') == 'TIA_PORTAL':
        doc['source']['tia_mode'] = opts['tia_mode']
    if opts.get('refresh_source_hash'):
        _refresh_request_source_pins(doc)
    if doc['execution_kind']=='NATIVE' and doc['source'].get('format')=='STEP7_CLASSIC' and not is_classic_direct_request(doc):
        raise ValueError('Выберите исходный проект из списка Simatic Manager. Повтор прежнего маршрута с копией не поддерживается.')
    retry_stage = opts.get('retry_stage')
    if retry_stage == 'full' and is_legacy_request(doc):
        doc['operation'] = 'create'
        doc['checkpoint'] = None
        doc['source']['classic_mode'] = 'full'
    elif is_legacy_request(doc) and (old['state']=='PARTIAL' or retry_stage == 'recovery'):
        return legacy_retry_request(doc,old)
    doc.update(request_id=str(uuid.uuid4()))
    # Interrupted partial native runs have no sealed checkpoint. Reusing their
    # original request preserves engine cache behaviour, never invents a seal.
    return validate_request(doc)


def repeat(workspace, identifier, *, overrides=None):
    opts = dict(overrides or {})
    with _open(workspace) as store:
        old = store.status(identifier)
        base_doc = store.request(identifier)
        source_path_str = (base_doc.get('source') or {}).get('path', '')
        display_name = (base_doc.get('source') or {}).get('display_name', '')
        if opts.get('timeout_multiplier') or opts.get('resource_limits') or opts.get('scratch_directory') is not None:
            from .settings import (
                DEFAULT_TIMEOUT_LIMITS,
                effective_settings_for_source,
                save_project_override,
                set_resource_limits,
                set_scratch_directory,
            )
            eff = effective_settings_for_source(workspace, source_path_str)
            new_limits = dict(eff.resource_limits)
            if opts.get('timeout_multiplier'):
                mult = float(opts['timeout_multiplier'])
                key = _timeout_limit_key(base_doc, old)
                current_val = int(new_limits.get(key, DEFAULT_TIMEOUT_LIMITS.get(key, 1800)))
                new_limits[key] = min(86400, max(current_val + 60, int(round(current_val * mult))))
            if opts.get('resource_limits'):
                new_limits.update(opts['resource_limits'])
            if opts.get('save_for_project', True) and source_path_str:
                save_kwargs = dict(display_name=display_name, resource_limits=new_limits)
                if 'scratch_directory' in opts:
                    save_kwargs['scratch_directory'] = opts['scratch_directory']
                if opts.get('classic_engine'):
                    save_kwargs['classic_engine'] = opts['classic_engine']
                if opts.get('tia_mode'):
                    save_kwargs['tia_mode'] = opts['tia_mode']
                save_project_override(workspace, source_path_str, **save_kwargs)
            else:
                if new_limits:
                    set_resource_limits(workspace, new_limits)
                if 'scratch_directory' in opts:
                    set_scratch_directory(workspace, opts['scratch_directory'])
        elif opts.get('save_for_project') and source_path_str and (opts.get('classic_engine') or opts.get('tia_mode')):
            from .settings import save_project_override
            save_project_override(
                workspace, source_path_str, display_name=display_name,
                classic_engine=opts.get('classic_engine', ...),
                tia_mode=opts.get('tia_mode', ...),
            )
        if opts.get('allow_low_memory'):
            from .settings import set_allow_low_memory
            set_allow_low_memory(workspace, True)
        doc=_repeat_document(store,identifier,overrides=opts)
        entry=store.db.execute('SELECT source_root FROM operator_queue WHERE job_id=?',(identifier,)).fetchone()
    return append_requests(workspace,[doc],[entry[0] if entry else ''])


def _resume_entry(store, entry):
    doc=_repeat_document(store,entry['job_id']);identifier=doc['request_id'];stamp=now();data=canonical(doc).decode()
    import hashlib
    previous=json.loads(entry['previous_jobs']);previous.append(entry['job_id'])
    store.db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,?)',(identifier,data,hashlib.sha256(data.encode()).hexdigest(),'QUEUED','{}',stamp,stamp))
    store.db.execute("INSERT INTO events(job_id,state,payload,timestamp) VALUES(?,?,?,?)",(identifier,'QUEUED',canonical({'previous_attempt':entry['job_id']}).decode(),stamp))
    store.db.execute("UPDATE operator_queue SET job_id=?,pending_resume=0,command='',outcome='',previous_jobs=? WHERE entry_id=?", (identifier,json.dumps(previous),entry['entry_id']))
    store._queue_projection('status',identifier)
    return identifier


def run_step(workspace, adapter, *, expected_job_id=None):
    """One dispatch; caller run_loop holds runner guard, run_next native lock."""
    from .runner import run_next
    with _open(workspace) as store:
        with store.db:
            store.db.execute('BEGIN IMMEDIATE')
            control=store.db.execute('SELECT * FROM operator_control').fetchone()
            if control['mode']=='pausing':
                current=control['current_job_id']
                status=store.status(current) if current else None
                if status and status['state']=='QUEUED':
                    stamp=now();details={**status['details'],'cleanup_proven':True,'finished_utc':stamp}
                    store.db.execute("UPDATE jobs SET state='CANCELLED',details=?,updated=? WHERE id=?",(canonical(details).decode(),stamp,current))
                    store.db.execute('INSERT INTO events(job_id,state,payload,timestamp) VALUES(?,?,?,?)',(current,'CANCELLED',canonical(details).decode(),stamp))
                    store._queue_projection('status',current)
                    store.db.execute("UPDATE operator_queue SET pending_resume=1,command='' WHERE job_id=?",(current,))
                if not status or status['state'] not in ACTIVE:
                    store.db.execute("UPDATE operator_control SET mode='paused',current_job_id=NULL WHERE singleton=1")
                store.db.commit()
                store.replay_projections()
                return False
            if control['mode']!='running':return False
            entry=store.db.execute('''SELECT q.* FROM operator_queue q JOIN jobs j ON j.id=q.job_id
              WHERE q.removed=0 AND (q.pending_resume=1 OR j.state='QUEUED') ORDER BY q.position LIMIT 1''').fetchone()
            if expected_job_id is not None and (entry is None or entry['job_id']!=expected_job_id or entry['pending_resume']):
                raise ValueError('SELECTED_RETRY_NEXT_PROJECT_CHANGED')
            if entry is None:
                store.db.execute("UPDATE operator_control SET mode='idle',current_job_id=NULL,finished_utc=? WHERE singleton=1", (now(),))
                return False
            try:identifier=_resume_entry(store,entry) if entry['pending_resume'] else entry['job_id']
            except ValueError as error:
                store.db.execute("UPDATE operator_control SET mode='paused',error=? WHERE singleton=1", (str(error),))
                return False
            store.db.execute('UPDATE operator_control SET current_job_id=? WHERE singleton=1',(identifier,))
        store.replay_projections()
    with JobStore(workspace,job_id=identifier) as scope:
        run_next(scope,adapter,ingest_inbox=False)
        status=scope.status(identifier)
    with _open(workspace) as store, store.db:
        store.db.execute('BEGIN IMMEDIATE')
        entry=store.db.execute('SELECT * FROM operator_queue WHERE job_id=?',(identifier,)).fetchone()
        command=entry['command'];terminal=status['state'] in TERMINAL
        if terminal:
            d=status['details']
            prelaunch=(status['state']=='BLOCKED' and d.get('admission',{}).get('eligible') is False
                       and not d.get('native_launch_attempted') and not d.get('native_manager_launch_attempted'))
            safe=status['execution_kind']!='NATIVE' or status['cleanup_proven'] or prelaunch
            pending=command=='pause' and status['state'] in ('CANCELLED','INTERRUPTED')
            outcome='skipped' if command=='skip' and status['state']=='CANCELLED' and safe else ''
            if outcome:
                stamp=now();details={**d,'operator_outcome':'SKIPPED'}
                store.db.execute('UPDATE jobs SET details=?,updated=? WHERE id=?',(canonical(details).decode(),stamp,identifier))
                store.db.execute('INSERT INTO events(job_id,state,payload,timestamp) VALUES(?,?,?,?)',(identifier,status['state'],canonical({'operator_outcome':'SKIPPED'}).decode(),stamp))
                store._queue_projection('status',identifier)
            store.db.execute("UPDATE operator_queue SET command='',pending_resume=?,outcome=? WHERE job_id=?",(int(pending),outcome,identifier))
            store.db.execute('UPDATE operator_control SET current_job_id=NULL WHERE singleton=1')
            if command=='pause' or not safe:
                store.db.execute("UPDATE operator_control SET mode='paused',error=? WHERE singleton=1", (None if safe else 'NATIVE_CLEANUP_REVIEW_REQUIRED',))
        elif status['state']=='QUEUED' and command in ('pause','skip'):
            # Prelaunch pause/skip raced the runner's initial stop check.
            stamp=now();details={**status['details'],'cleanup_proven':True,'finished_utc':stamp,
                                **({'operator_outcome':'SKIPPED'} if command=='skip' else {})}
            store.db.execute("UPDATE jobs SET state='CANCELLED',details=?,updated=? WHERE id=?",(canonical(details).decode(),stamp,identifier))
            store.db.execute("INSERT INTO events(job_id,state,payload,timestamp) VALUES(?,?,?,?)",(identifier,'CANCELLED',canonical(details).decode(),stamp))
            store._queue_projection('status',identifier)
            store.db.execute("UPDATE operator_queue SET command='',pending_resume=?,outcome=? WHERE job_id=?",(int(command=='pause'),'skipped' if command=='skip' else '',identifier))
            store.db.execute("UPDATE operator_control SET current_job_id=NULL,mode=? WHERE singleton=1",('paused' if command=='pause' else 'running',))
    with _open(workspace) as store:store.replay_projections()
    return terminal


def run_loop(workspace, adapter, *, once=False):
    jobs=[]
    try:
        with _guard(workspace):
            while True:
                changed=run_step(workspace,adapter)
                snap=snapshot(workspace)
                if once or snap['control']['mode']!='running':break
                if not changed:time.sleep(.25)
            jobs=[r for r in snap['rows'] if r['state'] in TERMINAL]
    except Busy:
        return {'status':'OPERATOR_RUNNER_ALREADY_ACTIVE','jobs':[]}
    return {'status':'OPERATOR_QUEUE_'+snap['control']['mode'].upper(),'jobs':jobs}


def import_legacy(workspace):
    """One-time adoption; never edits historical batch documents or receipts."""
    from .batches import batch_status
    with _open(workspace) as store:
        if store.db.execute('SELECT legacy_imported FROM operator_control').fetchone()[0]:return
        prior=batch_status(workspace)
        if prior.get('batch_id') and any(r['state']=='SUBMITTED' for r in prior.get('jobs',[])):
            from .files import read_json
            store.accept_batch(read_json(within(workspace,'state/jobs/batch_inbox/'+prior['batch_id']+'.json'),8*1024*1024))
        _import_rows(store,prior)


def _import_rows(store,prior):
    with store.db:
        store.db.execute('BEGIN IMMEDIATE')
        if store.db.execute('SELECT legacy_imported FROM operator_control').fetchone()[0]:return
        existing=store.db.execute('SELECT COUNT(*) FROM operator_queue').fetchone()[0]
        if not existing:
            for position,row in enumerate(prior.get('jobs',[]),1):
                try:source=store.request(row['job_id'])['source']
                except FileNotFoundError:continue
                store.db.execute('INSERT OR IGNORE INTO operator_queue(entry_id,job_id,position,source_root,source_key) VALUES(?,?,?,?,?)',
                    (str(uuid.uuid4()),row['job_id'],position,'',path_key(source['path'])))
        store.db.execute('UPDATE operator_control SET legacy_imported=1 WHERE singleton=1')
