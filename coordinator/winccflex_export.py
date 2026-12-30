"""WinCC flexible coordinator. Only the worker touches SQL and only on a fresh pair."""
import json
from collections import Counter
from pathlib import Path
import shutil
import time
import uuid

from .adapters.base import StopRequested
from .classic_project_kind import flex_panel, inspect_classic_project, is_embedded_hmies_hmi
from .contracts import WINCC_FLEX_PROJECT_PROFILE, WINCC_FLEX_PROJECT_SELECTION, uid, validate_request
from .delivery import validate_destination
from .files import atomic_json, digest, no_links, read_json, relative_posix, source_path, validate_source_workspace, within
from .native_context import source_manifest_pin
from .settings import load_settings, WINCCFLEX_EXPORT_MIN_BYTES, WINCCFLEX_EXPORT_MAX_BYTES
from .winccflex_catalog import export_panel, LIMITATIONS, TABLES, winccflex_parse_completeness
from .winccflex_readiness import PACKAGE_ROOT, BRIDGE, compatibility_issue, powershell, validate_winccflex_environment

RESULT = 'factory-winccflex-result-v1'
SUMMARY = 'factory-winccflex-summary-v1'
STATUS = 'factory-winccflex-export-status-v1'


def inventory(path):
    path = no_links(path)
    if path.suffix.lower() == '.s7p':
        info = inspect_classic_project(path)
        panels = info['wincc_flex_projects']
        skipped = [dict(panel=str(m['number']),stage='inventory',message=m['error'])
                   for m in info['wincc_flex_markers'] if m.get('error')]
    elif path.suffix.lower() == '.hmi' and not is_embedded_hmies_hmi(path):
        panels, skipped = [flex_panel(path)], []
    else:
        raise ValueError('WINCCFLEX_SOURCE_REQUIRED')
    active = []
    for panel in panels:
        slug = 'panel_'+str(panel['number'] or 'single')
        if not panel['sql_db_version'] or 'ambiguous_log' in panel['errors']:
            skipped.append(dict(panel=slug,stage='inventory',message=str(panel['errors'])))
        else:
            active.append(dict(panel,slug=slug))
    if not active or len({p['slug'] for p in active}) != len(active):
        raise ValueError('WINCCFLEX_NO_UNIQUE_PANELS')
    return active, skipped


def manifest(path, panels):
    if path.suffix.lower() == '.s7p':
        from .starter_export import starter_container_manifest
        return starter_container_manifest(path)[1]
    files = []
    for name in (panels[0]['path'], panels[0]['log_path']):
        if name:
            p = no_links(name)
            files.append(dict(relative_path=p.name,size_bytes=p.stat().st_size,sha256=digest(p)))
    return source_manifest_pin(dict(complete=True,files=files))


def winccflex_request(project, workspace, destination):
    path = source_path(project['path'])
    validate_source_workspace(workspace,path)
    if not destination:
        raise ValueError('Выберите папку выгрузки')
    target = validate_destination(destination,workspace,path)
    panels, _ = inventory(path)
    sha = digest(path)
    if project.get('source_hash') and project['source_hash'] != sha:
        raise ValueError('WINCCFLEX_SOURCE_CHANGED')
    meta = project.get('metadata') or {}
    if project.get('asset_uuid'):
        identity = dict(asset_uuid=project['asset_uuid'],authoritative=meta.get('authoritative') is True,
                        reviewed=project.get('identity_status') in ('REVIEWED','REVIEWED_BINDING','VERIFIED_REVIEWED_BINDING'))
        descriptor = project.get('descriptor_id') or project['id']
    else:
        from .source_identity import project_uuid
        key = project.get('project_uuid') or project_uuid(workspace,path)
        identity = dict(scope='PROJECT_ONLY',project_uuid=key)
        descriptor = 'local_'+key
    source = dict(descriptor_id=descriptor,path=str(path),display_name=str(project.get('name') or path.stem)[:512],
                  expected_sha256=sha,container_manifest_sha256=manifest(path,panels),
                  format='WINCC_FLEXIBLE',exact_version='WINCC_FLEX_2008')
    return validate_request(dict(schema='factory-job-request-v3',request_id=str(uuid.uuid4()),operation='create',
                                 execution_kind='NATIVE',profile=WINCC_FLEX_PROJECT_PROFILE,source=source,
                                 identity=identity,selection=[dict(WINCC_FLEX_PROJECT_SELECTION)],
                                 delivery=dict(destination=str(target)),checkpoint=None))


def remove_winccflex_work(workspace, job):
    try:
        root = within(workspace,'work/winccflex/'+uid(job))
        if root.exists():
            for child in root.rglob('*'):
                no_links(child)
            shutil.rmtree(root)
        return not root.exists()
    except (OSError,ValueError):
        return False


def _worker(work, pkg, settings, emit, stop):
    from .native_execution import helpers
    winjob = helpers()[1]
    from resource_guard import system_memory
    limits = settings.resource_limits
    free = system_memory()['available_bytes'] - limits.get('system_reserve_bytes', 512*1024**2)
    minimum = limits.get('winccflex_export_min_bytes', WINCCFLEX_EXPORT_MIN_BYTES)
    if free < minimum and not settings.allow_low_memory:
        raise RuntimeError('WINCCFLEX_MEMORY_HEADROOM_REQUIRED')
    budget = min(max(free,minimum),limits.get('winccflex_export_max_bytes',WINCCFLEX_EXPORT_MAX_BYTES))
    args = ['-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',str(pkg/BRIDGE[0]),
            '-SpecPath',str(work/'spec.json')]
    guardian = winjob.WinJob(budget)
    try:
        if stop():
            raise StopRequested('WINCCFLEX_STOP')
        emit(native_launch_attempted=True)
        guardian.start(powershell(), args, work)
        deadline = time.monotonic()+limits.get('winccflex_timeout_seconds',1800)
        stopped = None
        last = 0
        while not guardian.exited():
            now = time.monotonic()
            if now-last >= 0.6:
                last = now
                if stopped is None and (stop() or now > deadline):
                    (work/'stop.flag').touch()
                    stopped = now
                if stopped and now-stopped > 120:
                    guardian.terminate_and_verify(5)
                    raise RuntimeError('WINCCFLEX_DETACH_UNPROVEN')
                try:
                    progress = read_json(work/'worker_progress.json')
                except (OSError,ValueError):
                    progress = {}
                emit(**progress)
            time.sleep(.15)
        if guardian.pids():
            raise RuntimeError('WINCCFLEX_WORKER_STILL_RUNNING')
        if not (work/'worker_status.json').is_file():
            raise RuntimeError(f'WINCCFLEX_DETACH_UNPROVEN exit={guardian.exit_code()}')
        result = read_json(work/'worker_status.json',8*1024**2)
        if guardian.exit_code() and not result.get('error'):
            result['error'] = 'WINCCFLEX_WORKER_FAILED'
        if stopped and stopped > deadline:
            result['error'] = 'WINCCFLEX_TIMEOUT'
        return result
    finally:
        guardian.close()


def _queries(folder, state):
    for i in range(1,23):
        key = f'Q{i:02}'
        with no_links(folder/(key+'.jsonl')).open(encoding='utf-8-sig') as f:
            rows = [json.loads(line) for line in f]
        if len(rows) != state['rows'][key]:
            raise ValueError('WINCCFLEX_ROW_COUNT '+key)
        yield key, rows


def execute_winccflex(workspace, request, emit, stop_requested, *, package_root=None):
    pkg = Path(package_root or PACKAGE_ROOT)
    ws = Path(workspace).absolute()
    job = uid(request['request_id'])
    source = request['source']
    path = no_links(source['path'])
    validate_source_workspace(ws,path)
    validate_destination(request['delivery']['destination'],ws,path)
    profile = validate_winccflex_environment(ws,package_root=pkg)
    from .settings import effective_settings_for_source
    settings = effective_settings_for_source(ws, path)
    check_freshness = settings.verification_policy.get('source_freshness_check', 'strict') != 'skip'
    emit(phase='WINCCFLEX_SOURCE',progress_unit='панелей')
    panels, errors = inventory(path)
    if issue := compatibility_issue(panels,profile['major']):
        raise ValueError(issue)
    pin = source['container_manifest_sha256']
    size = 0
    for p in panels:
        p['sha256'] = digest(p['path'])
        p['log_sha256'] = digest(p['log_path']) if p['log_path'] else None
        size += sum(Path(name).stat().st_size for name in (p['path'],p['log_path']) if name)
    actual_pin = manifest(path,panels)
    actual_sha = digest(path)
    if check_freshness and (actual_pin != pin or actual_sha != source['expected_sha256']):
        raise RuntimeError('WINCCFLEX_SOURCE_CHANGED')
    pin = actual_pin
    before_sha = actual_sha
    if shutil.disk_usage(ws).free < size*2+settings.resource_limits.get('disk_reserve_bytes',256*1024**2):
        raise RuntimeError('WINCCFLEX_DISK_RESERVE')
    work = within(ws,'work/winccflex/'+job)
    output = within(ws,'state/jobs/winccflex/'+job)
    if output.exists():
        raise ValueError('WINCCFLEX_JOB_EXISTS')
    work.mkdir(parents=True)
    cleanup = True
    try:
        (work/'copy').mkdir()
        atomic_json(work/'spec.json',dict(job_id=job,panels=panels,instance=profile['instance'],version=profile['version']))
        if stop_requested():
            raise StopRequested('WINCCFLEX_STOP')
        emit(winccflex_sql_instance=profile['instance'], processed=0, total=len(panels), remaining=len(panels), progress_unit='панелей')

        def worker_progress(**details):
            nonlocal cleanup
            if details.get('native_launch_attempted'):
                cleanup = False
            emit(**details)

        try:
            status = _worker(work,pkg,settings,worker_progress,stop_requested)
            cleanup = status.get('cleanup_proven') is True
            emit(native_cleanup_proven=cleanup)
        finally:
            # Even a failed attach, cancelled job or killed worker requires a post hash.
            current, _ = inventory(path)
            if manifest(path,current) != pin or digest(path) != before_sha:
                raise RuntimeError('WINCCFLEX_SOURCE_CHANGED_DURING_EXPORT')
            emit(source_unchanged=True)
        if not cleanup:
            raise RuntimeError('WINCCFLEX_DETACH_UNPROVEN '+str(status.get('error','')))
        if stop_requested() or ((work/'stop.flag').exists() and not status.get('error')):
            raise StopRequested('WINCCFLEX_STOP')
        if status.get('error'):
            raise RuntimeError(status['error'])
        passports = []
        counts = Counter()
        for i,p in enumerate(panels):
            if stop_requested():
                raise StopRequested('WINCCFLEX_STOP')
            emit(phase='WINCCFLEX_PARSING',processed=i,total=len(panels),remaining=len(panels)-i,current_object=p['slug'],progress_unit='панелей')
            state = status['panels'][i] if i < len(status['panels']) else {}
            if not state.get('ok') or state.get('slug') != p['slug']:
                errors.append(dict(panel=p['slug'],stage='SQL',message=state.get('error','missing_panel')))
                continue
            rows = dict(_queries(work/'copy'/str(i),state))
            if not rows['Q01'] or not rows['Q02']:
                errors.append(dict(panel=p['slug'],stage='SQL',message='missing_device_or_project'))
                continue
            passport = export_panel(rows,p,state,output/'panels'/p['slug'])
            del rows
            errors.extend(passport.pop('parse_errors'))
            counts.update(passport['counts'])
            passports.append(passport)
        if not passports:
            raise RuntimeError('WINCCFLEX_NO_PANELS_EXPORTED '+str(errors[:1]))
        remaining = sorted({e['panel'] for e in errors})
        summary = dict(schema=SUMMARY,panels=passports,counts=dict(counts),remaining=remaining,
                       parse_completeness='PARTIAL' if errors else 'COMPLETE',parse_errors_count=len(errors),
                       known_limitations=LIMITATIONS,panels_expected=len(panels)+sum(e['stage']=='inventory' for e in errors))
        atomic_json(output/'WINCCFLEX_SUMMARY.json',summary,immutable=True)
        evidence = dict(summary,schema=STATUS,parse_errors=errors,source_unchanged=True,cleanup_proven=True,
                        source_manifest_before_sha256=pin,source_manifest_after_sha256=pin,
                        sql_version=profile['version'],bridge_pin=profile['bridge_pin'],worker=status)
        atomic_json(output/'WINCCFLEX_EXPORT_STATUS.json',evidence,immutable=True)
        files = [dict(path=relative_posix(f,ws),bytes=f.stat().st_size,sha256=digest(f))
                 for f in sorted(output.rglob('*')) if f.is_file()]
        emit(processed=len(panels),exported=len(passports),errors=len(errors),winccflex_counts=dict(counts))
        return dict(schema=RESULT,execution_kind='NATIVE',source_mode='ISOLATED_COPY',source_unchanged=True,
                    cleanup_proven=True,files=files,summary=summary,remaining=remaining,processed=len(panels),
                    exported=len(passports),outcome='PARTIAL' if errors else 'SUCCEEDED')
    finally:
        if not cleanup or not remove_winccflex_work(ws,job):
            emit(winccflex_work_cleanup_pending=True)


def audit_winccflex(workspace, result, request):
    if (result.get('schema') != RESULT or result.get('source_unchanged') is not True
            or result.get('cleanup_proven') is not True):
        raise ValueError('WINCCFLEX_AUDIT_PROOF')
    prefix = 'state/jobs/winccflex/'+uid(request['request_id'])+'/'
    members = set()
    for ref in result['files']:
        rel = ref['path']
        if not rel.startswith(prefix) or rel[len(prefix):] in members:
            raise ValueError('WINCCFLEX_AUDIT_PATH')
        file = within(workspace,rel)
        if not file.is_file() or file.stat().st_size != ref['bytes'] or digest(file) != ref['sha256']:
            raise ValueError('WINCCFLEX_AUDIT_HASH')
        members.add(rel[len(prefix):])
    required = {'WINCCFLEX_SUMMARY.json','WINCCFLEX_EXPORT_STATUS.json'}
    if not required <= members:
        raise ValueError('WINCCFLEX_AUDIT_REQUIRED')
    summary = read_json(within(workspace,prefix+'WINCCFLEX_SUMMARY.json'),32*1024**2)
    status = read_json(within(workspace,prefix+'WINCCFLEX_EXPORT_STATUS.json'),64*1024**2)
    pin = request['source']['container_manifest_sha256']
    errors = status.get('parse_errors')
    if not isinstance(errors,list) or not all(isinstance(e,dict) and e.get('panel') for e in errors):
        raise ValueError('WINCCFLEX_AUDIT_ERRORS')
    expected_state = 'PARTIAL' if errors else 'COMPLETE'
    if (summary.get('schema') != SUMMARY or status.get('schema') != STATUS or not summary.get('panels')
            or result.get('outcome') != ('PARTIAL' if errors else 'SUCCEEDED')
            or result.get('exported') != len(summary['panels'])
            or status.get('remaining') != sorted({err['panel'] for err in errors})
            or status.get('remaining') != result.get('remaining')
            or status.get('worker',{}).get('cleanup_proven') is not True
            or summary.get('parse_completeness') != expected_state
            or status.get('parse_completeness') != expected_state
            or status.get('counts') != summary.get('counts')
            or status.get('parse_errors_count') != len(errors)
            or result.get('summary') != summary or status.get('source_unchanged') is not True
            or status.get('cleanup_proven') is not True or status.get('source_manifest_before_sha256') != pin
            or status.get('source_manifest_after_sha256') != pin or status.get('panels') != summary['panels']
            or len(status['parse_errors']) != summary['parse_errors_count']
            or result['remaining'] != summary['remaining']
            or winccflex_parse_completeness(status) != summary['parse_completeness']):
        raise ValueError('WINCCFLEX_AUDIT_SCHEMA')
    counted = Counter()
    seen = set()
    for panel in summary['panels']:
        slug = panel['slug']
        if (slug in seen or panel.get('parse_completeness') != ('PARTIAL' if slug in result['remaining'] else 'COMPLETE')
                or panel['counts']['screens'] != len(panel['screens'])
                or panel['counts']['scripts'] != len(panel['scripts'])):
            raise ValueError('WINCCFLEX_AUDIT_PANEL')
        seen.add(slug)
        counted.update(panel['counts'])
        root = 'panels/'+panel['slug']+'/'
        required.add(root+'SCRIPTS.json')
        required.update(root+name+'.csv' for name in TABLES)
        required.update(root+entry['file'] for entry in panel['screens']+panel['scripts'])
    if dict(counted) != summary['counts'] or counted['panels'] != len(seen):
        raise ValueError('WINCCFLEX_AUDIT_COUNTS')
    if required != members:
        raise ValueError('WINCCFLEX_AUDIT_REQUIRED')
    return dict(verified=True,kind='NATIVE',native_verified=True,files_integrity='VERIFIED',files_verified=len(members),
                parse_completeness=summary['parse_completeness'],parse_errors_count=len(status['parse_errors']),
                **summary['counts'])
