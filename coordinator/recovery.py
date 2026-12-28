"""A released OS lock is not proof that native processes have been cleaned up."""
import os
import subprocess
from datetime import datetime, timezone

from .contracts import ACTIVE,WINCC_FLEX_PROJECT_PROFILE,STARTER_PROJECT_PROFILE,TERMINAL,TIA_PROJECT_PROFILES
from .lock import ExecutionLock
from .adapters.base import NativeQueuePause


def windows_boot_time():
    if os.name != 'nt':
        return None
    from .classic_execution import powershell
    command = "(Get-CimInstance Win32_OperatingSystem -ErrorAction Stop).LastBootUpTime.ToUniversalTime().ToString('o')"
    try:
        result = subprocess.run([str(powershell(x86=False)), '-NoProfile', '-NonInteractive',
                                 '-Command', command], check=True, capture_output=True,
                                timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        raw = result.stdout
        text = raw.decode('utf-8-sig', errors='replace') if isinstance(raw, (bytes, bytearray)) else str(raw or '')
        boot = datetime.fromisoformat(text.strip())
        if boot.tzinfo is not None and boot <= datetime.now(timezone.utc):
            return boot
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        pass
    return None


def _requeue_after_reboot(store, row):
    details = row['details']
    if details.get('recovery') == 'CLASSIC_PRELAUNCH_RETRY_PENDING':
        return store.transition(row['job_id'],'QUEUED',phase='QUEUED',error=None,
                                recovery='CLASSIC_PRELAUNCH_REQUEUED',finished_utc=None)
    if details.get('recovery') != 'CLASSIC_REBOOT_RETRY_PENDING':
        return None
    return store.transition(row['job_id'], 'QUEUED', phase='QUEUED', error=None,
                            recovery='CLASSIC_REBOOT_REQUEUED', finished_utc=None,
                            interrupted_classic_job_path=details.get('classic_legacy_job_path'),
                            classic_legacy_job_path=None, native_launch_attempted=False)


def _store_workspace(store):
    """Resolve the active workspace root from a JobStore instance."""
    workspace = getattr(store, 'workspace', None)
    if workspace is not None:
        return workspace
    path = getattr(store, 'path', None)
    if path is not None:
        from pathlib import Path
        return Path(path).parents[2]
    return None


def _tia_v17_cleanup(request, row, workspace=None):
    """Recover proof only for the exact attempt identified in the durable queue."""
    from pathlib import Path
    from .files import read_json, within
    from .native_context import C3_WORKSPACE, native_job_relative, source_manifest_pin
    from .adapters.tia_v17 import completed_cleanup
    try:
        relative = row['details']['tia_native_run']
        if native_job_relative(relative.rsplit('/n', 1)[1]) != relative:
            return False
        root = Path(workspace) if workspace is not None else Path(C3_WORKSPACE)
        job = within(root, relative)
        payload = read_json(job / 'request.json')
        source = request['source']
        if payload.get('source_mode') == 'ORIGINAL':
            from .tia_v17 import direct_path_matches
            if not direct_path_matches(source['path'], payload):
                return False
        if (payload['descriptor_id'], payload['descriptor_sha256']) != (source['descriptor_id'], source['expected_sha256']):
            return False
        before = read_json(job / 'SOURCE_BEFORE.json', 128 * 1024**2)
        pin = source['container_manifest_sha256']
        if payload.get('source_mode') == 'ORIGINAL':
            from .tia_v17 import direct_source_matches
            if not direct_source_matches(before, pin):
                return False
        elif source_manifest_pin(before) != pin:
            return False
        cleanup = read_json(job / 'WATCHDOG_CLEANUP.json')
        if completed_cleanup(cleanup):
            return True
        if completed_cleanup(cleanup, os_quiescent=True):
            from .native_execution import helpers
            _, _, _, inspector, review = helpers()
            after_path = job / 'OS_AFTER.json'
            if after_path.is_file():
                review.assert_quiescent(read_json(after_path, 32 * 1024**2), set())
            if os.name == 'nt':
                review.assert_quiescent(inspector.processes(), set())
                return True
        return False
    except (IndexError, OSError, ValueError, KeyError, TypeError, RuntimeError):
        return False


def _review_tia_v17_cleanup_locked(store, request, row):
    if _tia_v17_cleanup(request, row, workspace=_store_workspace(store)):
        values = {}
    else:
        boot = windows_boot_time()
        if not boot or datetime.fromisoformat(row['updated_utc']) >= boot:
            return False
        values = {'recovery_windows_boot_utc': boot.isoformat()}
    store.progress(row['job_id'], cleanup_proven=True, recovery='TIA_V17_MANUAL_RETRY_AVAILABLE', **values)
    return True


def review_tia_v17_cleanup(workspace, identifier):
    from .store import JobStore
    with ExecutionLock(workspace), JobStore(workspace) as store:
        reconcile_locked(store)
        row = store.status(identifier)
        request = store.request(identifier)
        if request['profile'] not in TIA_PROJECT_PROFILES or row['state'] not in TERMINAL:
            raise ValueError('TIA_V17_CLEANUP_REVIEW_JOB_REQUIRED')
        return row['cleanup_proven'] or _review_tia_v17_cleanup_locked(store, request, row)


def review_winccflex_cleanup(workspace, identifier):
    """Only SQL metadata on the original instance can release an interrupted copy."""
    from .store import JobStore
    from .winccflex_readiness import check_instance
    from .winccflex_export import remove_winccflex_work
    with ExecutionLock(workspace), JobStore(workspace) as store:
        request = store.request(identifier)
        if request['profile'] != WINCC_FLEX_PROJECT_PROFILE:
            raise ValueError('WINCCFLEX_REVIEW_JOB_REQUIRED')
        if store.status(identifier)['state'] in ACTIVE:
            reconcile_locked(store)
        row = store.status(identifier)
        if row['state'] not in TERMINAL:
            raise ValueError('WINCCFLEX_REVIEW_JOB_REQUIRED')
        details = row['details']
        if not row['cleanup_proven'] and details.get('native_launch_attempted') is not False:
            instance = details.get('winccflex_sql_instance')
            if not instance:
                return False
            proof = check_instance(workspace,instance,review=identifier)
            if proof.get('cleanup_proven') is not True:
                return False
        pending = not remove_winccflex_work(workspace,identifier)
        store.progress(identifier,cleanup_proven=True,winccflex_work_cleanup_pending=pending,
                       recovery='WINCCFLEX_MANUAL_RETRY_AVAILABLE')
        return not pending


def review_starter_cleanup(workspace, identifier, *, inspector=None):
    """Review a terminal STARTER attempt under the coordinator's execution lock.

    The optional process inspector is read-only. Returns whether cleanup was
    proven, keeping the original export outcome. Raises for a non-STARTER or
    non-terminal job, or when the execution lock is already owned.
    """
    from .store import JobStore

    with ExecutionLock(workspace), JobStore(workspace) as store:
        row = store.status(identifier)
        request = store.request(identifier)
        if request['profile'] != STARTER_PROJECT_PROFILE:
            raise ValueError('STARTER_CLEANUP_REVIEW_JOB_REQUIRED')
        if row['state'] in ACTIVE:
            reconcile_locked(store, inspector=inspector)
            row = store.status(identifier)
        if row['state'] not in TERMINAL:
            raise ValueError('STARTER_CLEANUP_REVIEW_JOB_REQUIRED')
        return row['cleanup_proven'] or _review_starter_cleanup_locked(store, request, row, inspector=inspector)


def _owned_starter_termination_candidate(owned):
    """Identify an empty terminated Job Object caught in process-handle teardown."""
    if not (isinstance(owned, dict)
            and owned.get('basis') == 'OWN_JOB_HANDLE_ONLY_NO_IMAGE_NAME_KILL'
            and owned.get('assigned_processes_terminated') is False
            and owned.get('terminate_job_requested') is True
            and owned.get('job_process_ids_after') == []
            and 'error' not in owned):
        return False
    before_pids = owned.get('job_process_ids_before')
    return (isinstance(before_pids, list) and bool(before_pids)
            and all(type(pid) is int and pid > 0 for pid in before_pids))


def _owned_starter_termination_verified(owned, raw_snapshot):
    """Prove every pre-termination Job PID is absent from a valid OS process snapshot."""
    if not _owned_starter_termination_candidate(owned):
        return False
    if not isinstance(raw_snapshot, dict) or not isinstance(raw_snapshot.get('processes'), list):
        return False
    live_pids = set()
    for row in raw_snapshot['processes']:
        if not isinstance(row, dict) or type(row.get('ProcessId')) is not int:
            return False
        live_pids.add(row['ProcessId'])
    return not (set(owned['job_process_ids_before']) & live_pids)


def _review_starter_cleanup_locked(store, request, row, *, inspector=None):
    """Prove STARTER cleanup using reboot or a validated guardian observation.

    The caller holds the execution lock. A successful review pins an immutable
    proof to the exact attempt and releases its queue block. Unavailable or
    inconsistent observations leave the job blocked without modifying history.
    """
    from uuid import uuid4

    from .files import atomic_json, digest, read_json, relative_posix, within
    from .starter_export import owned_starter_cleanup_proven, remove_starter_work, starter_run_relative
    from .starter_readiness import starter_cleanup_processes, starter_processes
    from .store import now

    identifier = row['job_id']
    if request['profile'] != STARTER_PROJECT_PROFILE or request['request_id'] != identifier:
        return False
    workspace = store.workspace
    details = row['details']
    if details.get('native_launch_attempted') is False:
        store.progress(identifier, cleanup_proven=True, recovery='STARTER_PRELAUNCH_RETRY_AVAILABLE',
                       starter_work_cleanup_pending=not remove_starter_work(workspace, identifier))
        return True

    run_relative = starter_run_relative(identifier)
    if details.get('starter_run_path', run_relative) != run_relative:
        return False
    pending_since = details.get('starter_interrupted_utc') or row['updated_utc']
    boot = windows_boot_time()
    values = {}
    if boot is not None and boot > datetime.fromisoformat(pending_since):
        values['recovery_windows_boot_utc'] = boot.isoformat()
        evidence = {'basis': 'WINDOWS_REBOOT', 'last_attempt_update_utc': pending_since,
                    'windows_boot_utc': boot.isoformat()}
    else:
        try:
            files = {name: within(workspace, run_relative + '/' + name)
                     for name in ('OS_BEFORE.json', 'OWNED_CLEANUP.json')}
            pins = {name: digest(file) for name, file in files.items()}
            owned = read_json(files['OWNED_CLEANUP.json'], 256 * 1024)
            owned_proven = owned_starter_cleanup_proven(owned)
            if not owned_proven and not _owned_starter_termination_candidate(owned):
                return False
            baseline = read_json(files['OS_BEFORE.json'], 512 * 1024)
            before = starter_processes(baseline)
            before['registered_dcom_server'] = baseline.get('registered_dcom_server')
            if inspector is None:
                from .native_execution import helpers
                _, _, _, inspector, _ = helpers()
            raw_after = inspector.processes()
            if not owned_proven and not _owned_starter_termination_verified(owned, raw_after):
                return False
            after = starter_processes(raw_after)
            blocking, nonblocking = starter_cleanup_processes(before, after)
            if blocking or pins != {name: digest(file) for name, file in files.items()}:
                return False
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError):
            return False
        basis = ('OWNED_JOB_OBJECT_AND_PROCESS_INSPECTION' if owned_proven
                 else 'OWNED_JOB_EMPTY_AND_LIVE_PID_VERIFICATION')
        evidence = {'basis': basis, 'historical_sha256': pins,
                    'observation': after, 'nonblocking_siemens_processes': nonblocking}
        if not owned_proven:
            evidence['verified_absent_job_pids'] = list(owned['job_process_ids_before'])

    proof = within(workspace, run_relative + '/CLEANUP_REVIEW_' + uuid4().hex + '.json')
    atomic_json(proof, {'schema': 'factory-starter-cleanup-review-v1', 'job_id': identifier,
                        'reviewed_utc': now(), 'original_state': row['state'], 'original_status_seq': row['seq'],
                        'cleanup_proven': True, **evidence}, immutable=True)
    ref = {'path': relative_posix(proof, workspace), 'sha256': digest(proof)}
    store.progress(identifier, cleanup_proven=True, recovery='STARTER_MANUAL_RETRY_AVAILABLE',
                   native_cleanup_review=ref, starter_run_path=run_relative,
                   starter_work_cleanup_pending=not remove_starter_work(workspace, identifier), **values)
    return True


def reconcile_locked(store, inspector=None):
    """Reconcile abandoned attempts while the caller owns the execution lock.

    STARTER stays interrupted and can be retried manually once process
    ownership is settled. Retain the last active timestamp for reboot proof.
    """
    from .classic_legacy import is_legacy_request
    store.replay_projections()
    changed=[]
    for row in store.list_jobs(100000):
        identifier = row['job_id']
        if row['state'] == 'INTERRUPTED':
            resumed = _requeue_after_reboot(store, row)
            if resumed is not None:
                changed.append(resumed)
                continue
        if row['state'] in TERMINAL:
            pending={key:'INTERRUPTED' for key in ('backup_status','snapshot_status','delivery_status') if row['details'].get(key)=='PENDING'}
            if pending:
                # Preserve the accepted export and reconcile the interrupted copy.
                pending.update(postprocessing_interrupted=True, finished_utc=row['updated_utc'],
                               postprocessing_error='POSTPROCESSING_INTERRUPTED')
            if row['cleanup_proven'] and row['details'].get('winccflex_work_cleanup_pending'):
                from .winccflex_export import remove_winccflex_work
                if remove_winccflex_work(store.workspace,identifier):
                    pending['winccflex_work_cleanup_pending'] = False
            if row['cleanup_proven'] and row['details'].get('starter_work_cleanup_pending'):
                from .starter_export import remove_starter_work
                if remove_starter_work(store.workspace, identifier):
                    pending['starter_work_cleanup_pending'] = False
            if pending:
                changed.append(store.progress(identifier, **pending))
            continue
        if row['state'] not in ACTIVE:continue
        native = row['execution_kind'] == 'NATIVE'
        reboot = None
        prelaunch = False
        tia_cleanup = False
        if native:
            request = store.request(identifier)
            from .classic_native_reader import is_native_reader_request
            if is_native_reader_request(request):
                # The offline reader owns no Siemens process or external session.
                changed.append(store.transition(identifier, 'INTERRUPTED', sealed=False,
                    cleanup_proven=True, error='COORDINATOR_INTERRUPTED', recovery='RESUME_AVAILABLE'))
                continue
            if request['profile'] == WINCC_FLEX_PROJECT_PROFILE:
                changed.append(store.transition(identifier,'INTERRUPTED',sealed=False,
                    cleanup_proven=row['details'].get('native_launch_attempted') is False,
                    winccflex_work_cleanup_pending=True,error='COORDINATOR_INTERRUPTED',
                    recovery='WINCCFLEX_SQL_REVIEW_REQUIRED'))
                continue
            if request['profile'] == STARTER_PROJECT_PROFILE:
                interrupted = store.transition(identifier, 'INTERRUPTED', sealed=False,
                    cleanup_proven=False, error='COORDINATOR_INTERRUPTED',
                    recovery='WINDOWS_OWNERSHIP_REVIEW_REQUIRED', starter_interrupted_utc=row['updated_utc'])
                if _review_starter_cleanup_locked(store, request, interrupted, inspector=inspector):
                    interrupted = store.status(identifier)
                changed.append(interrupted)
                continue
            prelaunch = is_legacy_request(request) and row['details'].get('native_launch_attempted') is False
            if request['profile'] in TIA_PROJECT_PROFILES:
                tia_cleanup = (row['details'].get('native_launch_attempted') is False or
                               _tia_v17_cleanup(request, row, workspace=_store_workspace(store)))
            if not prelaunch and is_legacy_request(request) and request['source'].get('classic_mode') == 'incremental':
                boot = windows_boot_time()
                if boot is not None and datetime.fromisoformat(row['updated_utc']) < boot:
                    reboot = boot.isoformat()
        recovery = ('CLASSIC_PRELAUNCH_RETRY_PENDING' if prelaunch else 'CLASSIC_REBOOT_RETRY_PENDING' if reboot else
                    'TIA_V17_MANUAL_RETRY_AVAILABLE' if tia_cleanup else
                    'WINDOWS_OWNERSHIP_REVIEW_REQUIRED' if native else 'RESUME_AVAILABLE')
        interrupted = store.transition(identifier, 'INTERRUPTED', sealed=False,
            cleanup_proven=not native or prelaunch or tia_cleanup or reboot is not None, error='COORDINATOR_INTERRUPTED',
            recovery=recovery, recovery_windows_boot_utc=reboot)
        changed.append(_requeue_after_reboot(store, interrupted) if prelaunch or reboot else interrupted)
    return changed


def reconcile(store, inspector=None):
    with ExecutionLock(store.workspace):return reconcile_locked(store,inspector)


def restore_unstarted_classic_admission(store):
    """Restore only pre-COM admission refusals from old batch coordinators."""
    from .classic_legacy import is_legacy_request
    from .files import within

    if store.batch_id is None:
        raise ValueError('CLASSIC_RESTORE_BATCH_REQUIRED')
    allowed = {
        'CLASSIC_FIRST_PROJECT_ACCEPTANCE_PENDING', 'CLASSIC_LEGACY_FRESH_READINESS_REQUIRED',
        'CLASSIC_LEGACY_READINESS_CHANGED', 'CLASSIC_WINDOWS_SELF_TEST_REQUIRED',
        'CLASSIC_WINDOWS_SELF_TEST_STALE',
    }
    with ExecutionLock(store.workspace):
        row = store.db.execute('SELECT metadata FROM batches WHERE id=?', (store.batch_id,)).fetchone()
        if row is None:
            raise ValueError('BATCH_NOT_FOUND')
        import json
        restored = []
        for item in json.loads(row['metadata'])['jobs']:
            identifier = item['job_id']
            status = store.status(identifier)
            details = status['details']
            admission = details.get('admission') or {}
            reasons = admission.get('reasons') or []
            if (status['state'] == 'BLOCKED' and status['execution_kind'] == 'NATIVE'
                    and details.get('error') == 'PREFLIGHT_BLOCKED'
                    and details.get('native_launch_attempted') is not True
                    and admission.get('native_calls') == 0 and reasons and set(reasons) <= allowed
                    and is_legacy_request(store.request(identifier))
                    and not within(store.workspace, 'state/jobs/stop/'+identifier+'.json').exists()):
                store.transition(identifier, 'QUEUED', phase='QUEUED', cleanup_proven=True,
                                 started_utc=None, finished_utc=None, admission=None, error=None,
                                 recovery='CLASSIC_UNSTARTED_ADMISSION_RESTORED')
                restored.append(identifier)
        return restored


def _reviewable_classic_cleanup(row):
    return (row['state'] in ('FAILED','CANCELLED') and
            row['details'].get('error')=='RuntimeError:CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN')


def require_native_ownership_locked(store):
    """Block new native work until every previous attempt has cleanup proof."""
    blockers=store.native_recovery_blockers()
    for row in blockers:
        identifier=row['job_id']
        request=store.request(identifier)
        if request['profile'] == STARTER_PROJECT_PROFILE:
            if _review_starter_cleanup_locked(store, request, row):
                continue
            raise NativeQueuePause('NATIVE_RECOVERY_REQUIRES_OWNERSHIP_REVIEW', blocker_job_ids=[identifier])
        if request['profile'] in TIA_PROJECT_PROFILES and _review_tia_v17_cleanup_locked(store,request,row):
            continue
        if not _reviewable_classic_cleanup(row):
            raise NativeQueuePause('NATIVE_RECOVERY_REQUIRES_OWNERSHIP_REVIEW',blocker_job_ids=[identifier])
        try:
            _review_classic_cleanup_locked(store,identifier)
        except (ValueError,OSError,KeyError,TypeError) as error:
            reason=str(error)
            if reason not in ('CLASSIC_CLEANUP_STILL_UNPROVEN','CLASSIC_OTHER_EXPORTER_ACTIVE',
                              'CLASSIC_PROCESS_INSPECTION_UNAVAILABLE'):
                reason='NATIVE_RECOVERY_REQUIRES_OWNERSHIP_REVIEW'
            raise NativeQueuePause(reason,str(error)[:512],blocker_job_ids=[identifier]) from error


def wait_for_batch_classic_cleanup(store):
    """Keep waiting jobs queued while a known Classic cleanup is pending."""
    from .files import within
    from .lock import Busy

    identifier = store.next_job()
    if (identifier is None or store.request(identifier)['execution_kind'] != 'NATIVE'
            or within(store.workspace, 'state/jobs/stop/'+identifier+'.json').exists()):
        return False
    blockers = store.native_recovery_blockers()
    if not blockers or any(not _reviewable_classic_cleanup(row) for row in blockers):
        return False
    for row in blockers:
        try:
            review_classic_cleanup(store.workspace, row['job_id'])
        except Busy:
            return True
        except ValueError as error:
            if str(error) in ('CLASSIC_CLEANUP_STILL_UNPROVEN', 'CLASSIC_OTHER_EXPORTER_ACTIVE', 'CLASSIC_PROCESS_INSPECTION_UNAVAILABLE'):
                return True
            raise
    return False


def review_classic_cleanup(workspace, identifier, *, inspector=None):
    """Clear only a proved Classic cleanup block; retain the failed export."""
    from .store import JobStore

    with ExecutionLock(workspace), JobStore(workspace) as store:
        return _review_classic_cleanup_locked(store, identifier, inspector=inspector)


def _review_classic_cleanup_locked(store, identifier, *, inspector=None):
    import uuid
    from .classic_execution import classic_processes
    from .classic_legacy import (
        _classic_process_identities, classic_cleanup_blockers, classic_exporter_active,
        inspect_classic_processes, is_legacy_request, qualified_s7_processes,
    )
    from .files import atomic_json, digest, read_json, within
    from .store import now

    workspace=store.workspace
    job=store.status(identifier)
    details=job['details']
    request=store.request(identifier)
    if (not is_legacy_request(request) or job['state'] not in ('FAILED','CANCELLED')
            or details.get('native_launch_attempted') is not True
            or details.get('error')!='RuntimeError:CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN'):
        raise ValueError('CLASSIC_CLEANUP_REVIEW_NOT_APPLICABLE')
    if details.get('native_cleanup_review'):
        ref=details['native_cleanup_review']
        if digest(within(workspace,ref['path']))!=ref['sha256']:
            raise ValueError('CLASSIC_CLEANUP_REVIEW_CHANGED')
        return {'status':'CLASSIC_CLEANUP_ALREADY_REVIEWED','job_id':identifier,**ref}
    if job['cleanup_proven']:raise ValueError('CLASSIC_CLEANUP_REVIEW_NOT_APPLICABLE')
    path=details['classic_legacy_job_path']
    import re
    if not re.fullmatch(r'work/classic/legacy_r[0-9a-f]{12}',path):
        raise ValueError('CLASSIC_CLEANUP_WORKER_PATH')
    files={name:within(workspace,path+'/'+name) for name in
        ('REQUEST.json','OWNED_PROCESS_CLEANUP.json','NATIVE_CLEANUP.json','OS_BEFORE.json')}
    after_path=within(workspace,path+'/OS_AFTER.json')
    if after_path.exists():files['OS_AFTER.json']=after_path
    pins={name:digest(file) for name,file in files.items()}
    docs={name:read_json(file,16*1024*1024) for name,file in files.items()}
    owned=docs['OWNED_PROCESS_CLEANUP.json']
    native=docs['NATIVE_CLEANUP.json']
    before=_classic_process_identities(docs['OS_BEFORE.json'])
    unexpected=set()
    if 'OS_AFTER.json' in docs:
        unexpected=_classic_process_identities(docs['OS_AFTER.json'])-before
        observed=bool(unexpected and native.get('unexpected_siemens_processes')==[list(x) for x in sorted(unexpected)])
    else:
        observed=native.get('inspection_error')=='CLASSIC_PROCESS_INSPECTION_UNAVAILABLE'
    if (docs['REQUEST.json']!=request or owned.get('basis')!='OWN_JOB_HANDLE_ONLY_NO_IMAGE_NAME_KILL'
            or owned.get('assigned_processes_terminated') is not True or owned.get('job_process_ids_after')!=[]
            or native.get('cleanup_proven') is not False or not observed):
        raise ValueError('CLASSIC_CLEANUP_HISTORICAL_PROOF_REQUIRED')
    if inspector is None:
        from .native_execution import helpers
        _,_,_,inspector,_=helpers()
    observations=[]
    reused=set()
    for _ in range(2):
        try:
            snapshot = inspect_classic_processes(inspector)
        except NativeQueuePause as error:
            raise ValueError('CLASSIC_PROCESS_INSPECTION_UNAVAILABLE') from error
        if classic_exporter_active(snapshot):
            raise ValueError('CLASSIC_OTHER_EXPORTER_ACTIVE')
        current=classic_processes(snapshot)
        allow_reuse = unexpected & qualified_s7_processes(current)
        if classic_cleanup_blockers(current, before) - allow_reuse:
            raise ValueError('CLASSIC_CLEANUP_STILL_UNPROVEN')
        observations.append(current)
        reused.update(allow_reuse)
    if {name:digest(file) for name,file in files.items()}!=pins:
        raise ValueError('CLASSIC_CLEANUP_HISTORICAL_PROOF_CHANGED')
    proof=within(workspace,path+'/CLEANUP_REVIEW_'+uuid.uuid4().hex+'.json')
    atomic_json(proof,{'schema':'factory-classic-cleanup-review-v1','job_id':identifier,
        'reviewed_utc':now(),'original_state':job['state'],'original_status_seq':job['seq'],
        'historical_sha256':pins,'observations':observations,'reused_s7_processes':sorted(reused),'cleanup_proven':True},immutable=True)
    from .files import relative_posix
    ref={'path':relative_posix(proof,store.workspace),'sha256':digest(proof)}
    store.progress(identifier,cleanup_proven=True,native_cleanup_review=ref)
    return {'status':'CLASSIC_CLEANUP_REVIEWED','job_id':identifier,**ref}
