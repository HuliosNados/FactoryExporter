"""GUI bridge for the operator queue. Admission never launches an idle queue."""
from coordinator import managed_queue as queue
from coordinator.store import JobStore
from coordinator.contracts import ACTIVE
from coordinator.files import source_path
from .coordinator_jobs import bound_project_request, _queue_names


def integrated_starter(project):
    """Identify integrated Classic rows, including older rows with only a drive flag."""
    meta = project.get('metadata') or {}
    kind = meta.get('classic_kind')
    return project.get('format') == 'STEP7_CLASSIC' and (
        kind == 'PLC_AND_STARTER' or (kind is None and meta.get('has_starter') is True))


def routes(project, scope):
    """Expand a scope into native siblings. Standalone projects keep their own route."""
    meta = project.get('metadata') or {}
    fmt = project.get('format')
    if not scope or not (integrated_starter(project) or
                         (meta.get('has_wincc_flex') and fmt in ('STEP7_CLASSIC','STARTER'))):
        return (fmt,)
    requested = scope.removesuffix('_only').split('_and_')
    formats = {'plc':'STEP7_CLASSIC','starter':'STARTER','winccflex':'WINCC_FLEXIBLE'}
    choices = tuple(formats[k] for k in formats if k in requested)
    if not choices:
        raise ValueError('Выберите состав выгрузки')
    return choices


def project_queue_issue(project, starter_scope, *, allow_legacy_starter=False):
    meta = project.get('metadata') or {}
    issues = []
    for fmt in routes(project, starter_scope):
        if fmt == 'WINCC_FLEXIBLE' and project.get('format') != fmt:
            if not meta.get('winccflex_ready') or not project.get('source_hash'):
                issues.append(meta.get('winccflex_issues') or 'Проект WinCC flexible не готов к выгрузке.')
        elif fmt == 'STARTER' and project.get('format') != fmt:
            legacy = allow_legacy_starter and starter_scope == 'starter_only' and meta.get('starter_ready') is None
            if meta.get('starter_ready') is not True and not legacy:
                issues.append(meta.get('starter_issues') or 'Проект STARTER не готов к выгрузке.')
            elif not project.get('source_hash') or meta.get('source_state') == 'MISSING':
                issues.append('Нужен доступный файл проекта STARTER (.s7p)')
        elif project.get('ready') is False:
            issues.append(project.get('issues') or 'Проект не готов к выгрузке.')
        elif (fmt == 'STEP7_CLASSIC' and starter_scope and (integrated_starter(project) or meta.get('has_wincc_flex'))
              and meta.get('classic_route') not in ('LEGACY_ORIGINAL', 'NATIVE_READER')):
            issues.append('Для выгрузки ПЛК выберите проект из списка COM Simatic Manager.')
    return '\n'.join(issues)


def add_projects(workspace, projects, *, destination=None, classic_mode=None, tia_mode=None, sources=()):
    """Validate scoped requests and append them atomically to the operator queue."""
    from .project_sources import source_for_project
    from .project_browser import output_issue
    if not projects:raise ValueError('Выберите проекты для добавления.')
    if len(projects)>1 and any(p.get('readiness_code')=='READY_FOR_TRIAL'
                              and (p.get('format') != 'STEP7_CLASSIC' or 'STEP7_CLASSIC' in routes(p,(p.get('metadata') or {}).get('starter_scope')))
                              for p in projects):
        raise ValueError('Для первой контрольной выгрузки выберите один небольшой проект')
    if any('ready' in p for p in projects) and not destination:
        raise ValueError('Выберите папку выгрузки')
    if destination:
        from coordinator.delivery import validate_destination
        for source in [*(p['path'] for p in projects),*sources]:
            validate_destination(destination,workspace,source)
    documents=[];roots=[];sibling_paths=[]
    for project in projects:
        meta = project.get('metadata') or {}
        starter_scope = meta.get('starter_scope')
        if issue := project_queue_issue(project, starter_scope, allow_legacy_starter=True):
            raise ValueError(issue)
        source_root = source_for_project(project['path'],sources)
        siblings = []
        for fmt in routes(project, starter_scope):
            member = project
            if fmt != project.get('format'):
                path = source_path(project['path'])
                if not path.is_file() or path.stat().st_size == 0:
                    raise ValueError(f'Нужен доступный непустой файл проекта {fmt} (.s7p)')
                sibling_paths.append(path)
                family, version = ('STARTER','STARTER') if fmt=='STARTER' else ('WINCC_FLEX','WINCC_FLEX_2008')
                member = dict(project,family=family,format=fmt,version=version,
                              metadata=dict(meta,classic_route=None,engineering_format=fmt))
            mode = classic_mode if fmt=='STEP7_CLASSIC' and meta.get('classic_route')=='LEGACY_ORIGINAL' else None
            kwargs = {'destination':destination}
            if member is project:
                kwargs['classic_mode'] = mode
                if fmt == 'TIA_PORTAL' and tia_mode is not None:
                    kwargs['tia_mode'] = tia_mode
            siblings.append(bound_project_request(member,workspace,**kwargs))
            roots.append(source_root)
        if any(s['source'].get('format')=='WINCC_FLEXIBLE' for s in siblings):
            for field in ('expected_sha256','container_manifest_sha256'):
                hashes = {s['source'][field] for s in siblings if s['source'].get(field)}
                if len(hashes)>1:
                    raise ValueError('WINCCFLEX_SOURCE_CHANGED')
                if hashes:
                    for s in siblings:
                        s['source'][field] = next(iter(hashes))
        documents.extend(siblings)
    if sibling_paths and (issue := output_issue(destination, workspace, [*sibling_paths, *sources])):
        raise ValueError(issue)
    queue.import_legacy(workspace)
    rows=queue.append_requests(workspace,documents,roots)
    return {'status':'QUEUE_APPENDED','added':len(rows),'duplicates':len(documents)-len(rows)}


def start(workspace):
    from .coordinator_jobs import start_coordinator
    # Old-version batch watchers cannot obey the new durable operator controls.
    from .classic_readiness import _live_batch_watcher
    from coordinator.batches import batch_status
    legacy=batch_status(workspace)
    if legacy.get('batch_id') and _live_batch_watcher(workspace,legacy['batch_id']):
        raise ValueError('Предыдущая версия координатора ещё работает. Дождитесь её завершения или остановите старую очередь.')
    queue.start(workspace)
    result=start_coordinator(workspace,managed_queue=True)
    return {'status':'QUEUE_START_REQUESTED',**result}


_history_cache={}


def read(workspace,*,include_history=False):
    from .export_progress import observe
    from .job_metrics import counts_from_status
    from .tia_metrics import enrich_tia_metrics
    queue.import_legacy(workspace)
    snapshot=queue.snapshot(workspace)
    control=snapshot['control']
    if control['mode'] in ('running','pausing') and not queue.runner_active(workspace):
        from datetime import datetime,timezone
        try:starting=(datetime.now(timezone.utc)-datetime.fromisoformat(control.get('requested_utc'))).total_seconds()<5
        except (TypeError,ValueError):starting=False
        if not starting:
            control.update(mode='paused',error='RUNNER_INTERRUPTED')
            for row in snapshot['rows']:
                if row['job_id']==control.get('current_job_id') and row['state'] in (*ACTIVE,'CANCELLED','INTERRUPTED'):
                    # Display-only pending flag enables explicit recovery.
                    # start() reconciles under the execution lock before retry.
                    row['pending_resume']=True
    names=_queue_names(workspace,{r['job_id'] for r in snapshot['rows']})
    for row in snapshot['rows']:row['name']=names.get(row['job_id'],row['name'])
    progress=observe(workspace,coordinator_rows=snapshot['rows'],batch_override={
        'batch_id':None,'name':'Очередь выгрузки','jobs':snapshot['rows']})
    progress.update(managed=True,operator=snapshot)
    if control.get('current_job_id'):
        with JobStore(workspace,job_id=control['current_job_id']) as scoped:
            pause=scoped.queue_pause()
        if pause:
            from .export_progress import queue_pause_status
            progress.update(queue_pause=pause,queue_pause_message=queue_pause_status(pause,snapshot['rows'],''))
    # Suspended rows are terminal attempts until explicit resume creates the
    # next immutable attempt. They are not processed queue entries yet.
    pending={r['job_id'] for r in snapshot['rows'] if r['pending_resume']}
    done_rows=[r for r in snapshot['rows'] if r['state'] not in (*ACTIVE,'QUEUED') and r['job_id'] not in pending]
    progress['done']=len(done_rows)
    progress['percent']=100*len(done_rows)/len(snapshot['rows']) if snapshot['rows'] else 0
    summaries={r['job_id']:r for r in progress['rows']}
    enrich_tia_metrics(workspace,snapshot['rows'])
    for row in snapshot['rows']:
        observed=summaries.get(row['job_id'],{})
        for key in ('worker_status','worker_block','worker_program','worker_group_size','worker_attempt','worker_block_summary'):
            if observed.get(key) is not None:row[key]=observed[key]
        summary=observed.get('worker_block_summary')
        prior=observed.get('previous_classic_export')
        if summary is None and row['state']=='QUEUED' and prior:summary=prior['summary']
        row['counts']=counts_from_status(row,summary)
        if prior:row['previous_classic_export']=prior
        if observed.get('skipped_block_tooltip'):row['skipped_block_tooltip']=observed['skipped_block_tooltip']
    history=[]
    if include_history:
      with JobStore(workspace) as store:
        # Running heartbeats must not rebuild tens of thousands of history
        # rows every second. History lists processed immutable attempts only.
        revision=tuple(store.db.execute("SELECT COUNT(*),MAX(updated) FROM jobs WHERE state NOT IN ('QUEUED','PREPARING','RUNNING','VERIFYING')").fetchone())
        key=str(store.workspace)
        cached=_history_cache.get(key)
        if cached and cached[0]==revision:
            enrich_tia_metrics(workspace,cached[1])
            for row in cached[1]:row['counts']=counts_from_status(row,row.get('worker_block_summary'))
            return snapshot,progress,cached[1]
        ids=[r[0] for r in store.db.execute("SELECT id FROM jobs WHERE state NOT IN ('QUEUED','PREPARING','RUNNING','VERIFYING') ORDER BY updated DESC")]
        history=[store.status(identifier) for identifier in ids]
        # Queue order has no meaning for independent historical attempts.
        ids={r['job_id'] for r in history}
        names=_queue_names(workspace,ids)
        for row in history:
            source=store.request(row['job_id'])['source']
            row.update(name=names.get(row['job_id'],row['job_id']),source_path=source['path'],
                       source_format=source.get('format'),exact_version=source.get('exact_version'),
                       classic_engine=source.get('classic_engine'))
            row['counts']=counts_from_status(row)
        from .classic_history import add_queue_history
        try:add_queue_history(workspace,{'jobs':history,'batch_id':None})
        except (OSError,ValueError,KeyError,TypeError):pass
        enrich_tia_metrics(workspace,history)
        for row in history:row['counts']=counts_from_status(row,row.get('worker_block_summary'))
        _history_cache[key]=(revision,history)
    return snapshot,progress,history
