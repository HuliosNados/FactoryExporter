"""Single coordinator owns intake, lifecycle, audit and final publication."""
import uuid
from datetime import datetime, timezone
from .files import within,atomic_json,digest,read_json,canonical,relative_posix
from .lock import ExecutionLock,Busy
from .intake import ingest
from .recovery import reconcile_locked,require_native_ownership_locked
from .adapters.base import InterruptedExecution,StopRequested,NeedsUserAction,NativeQueuePause
from .store import now
from .contracts import STARTER_PROJECT_PROFILE, TIA_PROJECT_PROFILES, WINCC_FLEX_PROJECT_PROFILE


def _sync_backup_raw_job(workspace, job_id):
    """Update derived backup RAW status and clean temporary backup extract if ``job_id`` came from a backup."""
    try:
        from .backup_vault import on_job_terminal
        on_job_terminal(workspace, job_id)
    except Exception:
        pass


def run_next(store,adapter,*,retry_paused=False,ingest_inbox=True):
    try:
        with ExecutionLock(store.workspace):
            reconcile_locked(store)
            if ingest_inbox:ingest(store)
            identifier=store.next_job()
            if not identifier:
                store.clear_queue_pause()
                return None
            request=store.request(identifier)
            from .managed_queue import stop_requested
            stop=lambda:(within(store.workspace,'state/jobs/stop/'+identifier+'.json').exists()
                         or stop_requested(store.workspace,identifier))
            if stop():
                store.transition(identifier,'CANCELLED',cleanup_proven=True)
                store.clear_queue_pause()
                _sync_backup_raw_job(store.workspace, identifier)
                return None
            from .classic_native_reader import is_classic_direct_request, is_native_reader_request
            offline_classic = is_native_reader_request(request)
            pause = None if offline_classic else store.queue_pause()
            if (pause and pause['job_id']==identifier and not retry_paused and
                    (pause['retry_utc'] is None or datetime.fromisoformat(pause['retry_utc'])>datetime.now(timezone.utc))):
                return None
            if callable(adapter) and not hasattr(adapter,'kind'):
                adapter=adapter(request)
            if request['execution_kind']!=adapter.kind:
                store.transition(identifier,'BLOCKED',error='ADAPTER_KIND_MISMATCH')
                store.clear_queue_pause()
                _sync_backup_raw_job(store.workspace, identifier)
                return None
            # The in-process reader can run while a prior Siemens session
            # awaits cleanup. The coordinator execution lock still serializes jobs.
            if request['execution_kind']=='NATIVE' and not offline_classic:
                try:require_native_ownership_locked(store)
                except NativeQueuePause as error:
                    store.pause_queue(identifier,str(error),detail=error.detail,blocker_job_ids=error.blocker_job_ids)
                    return None
            from .classic_legacy import batch_timeout_blocker,is_legacy_request
            timeout=batch_timeout_blocker(store,request)
            if timeout:
                batch_id,blocker_jobs=timeout
                reason='CLASSIC_BATCH_TIMEOUT_LIMIT_REACHED'
                if (retry_paused and pause and pause['job_id']==identifier
                        and pause['reason']==reason and pause['detail']==batch_id):
                    store.acknowledge_classic_timeouts(batch_id)
                else:
                    store.pause_queue(identifier,reason,detail=batch_id,blocker_job_ids=blocker_jobs,auto_retry=False)
                    return None
            legacy=is_legacy_request(request)
            direct_classic=is_classic_direct_request(request)
            store.transition(identifier,'PREPARING',sealed=False,cleanup_proven=False,phase='PREPARING',
                started_utc=now(),finished_utc=None,processed=None,total=None,heartbeat_utc=now(),
                **({'native_launch_attempted':False} if legacy or request['profile'] in (*TIA_PROJECT_PROFILES, STARTER_PROJECT_PROFILE, WINCC_FLEX_PROJECT_PROFILE) else {}))
            try:
                admission=adapter.preflight(request)
                if admission.get('pause_reason'):
                    raise NativeQueuePause(admission['pause_reason'],admission.get('pause_detail'))
                if admission.get('eligible') is not True:
                    store.transition(identifier,'BLOCKED',admission=admission,error='PREFLIGHT_BLOCKED')
                    store.clear_queue_pause()
                    _sync_backup_raw_job(store.workspace, identifier)
                    return None
                if request['operation']=='continue':
                    checkpoint=request['checkpoint'];previous=store.status(checkpoint['job_id'])
                    ref=previous['details'].get('receipt')
                    if not ref or ref['sha256']!=checkpoint['receipt_sha256']:raise ValueError('CONTINUATION_RECEIPT_MISMATCH')
                    receipt_path=within(store.workspace,ref['path'])
                    if digest(receipt_path)!=ref['sha256']:raise ValueError('CONTINUATION_RECEIPT_CHANGED')
                    prior_request=store.request(checkpoint['job_id'])
                    for field in ('source','identity','profile','execution_kind'):
                        if prior_request[field]!=request[field]:raise ValueError('CONTINUATION_CONTEXT_CHANGED')
                store.transition(identifier,'RUNNING',phase='RUNNING')
                def emit(**details):
                    current=store.status(identifier)['details'];stamp=now()
                    details['heartbeat_utc']=stamp
                    fields=('processed','completed','total','phase','current_program','current_object')
                    if any(k in details and details[k]!=current.get(k) for k in fields):details['counter_updated_utc']=stamp
                    store.progress(identifier,**details)
                    if details.get('native_launch_attempted'):
                        store.clear_queue_pause()
                result=adapter.execute(request,emit,stop)
                store.transition(identifier,'VERIFYING',phase='VERIFYING',heartbeat_utc=now())
                store.clear_queue_pause()
                audit=adapter.audit(result,request)
                if audit.get('verified') is not True or audit.get('kind')!=request['execution_kind']:raise ValueError('AUDIT_NOT_VERIFIED')
                direct_legacy=direct_classic and result.get('schema')=='factory-classic-legacy-result-v1' and result.get('direct_output') is True
                receipt={'schema':'factory-job-receipt-v2','job_id':identifier,'execution_kind':request['execution_kind'],
                    'request':request,'result':result,'audit':audit,
                    'native_verified':adapter.kind=='NATIVE' and audit.get('native_verified') is True,'whole_project_complete':False}
                path=within(store.workspace,'state/jobs/receipts/'+identifier+'/'+uuid.uuid4().hex+'.json')
                atomic_json(path,receipt,immutable=True)
                ref={'path':relative_posix(path,store.workspace),'sha256':digest(path)}
                state='PARTIAL' if result['remaining'] or result.get('coverage_incomplete') else 'SUCCEEDED'
                from .settings import effective_settings_for_source
                settings=effective_settings_for_source(store.workspace, request['source'].get('path'))
                v_policy = settings.verification_policy
                defer_sha = v_policy.get('delivery_sha_recheck') == 'deferred'
                verification_summary = {
                    'source_protection': 'ENFORCED',
                    'completeness_check': v_policy.get('completeness_check', 'strict'),
                    'sha_recheck_status': 'DEFERRED' if (defer_sha and request.get('delivery') and not direct_legacy) else 'VERIFIED',
                    'source_freshness_checked': v_policy.get('source_freshness_check', 'strict') != 'skip',
                }
                work_done=result.get('processed',len(result.get('verified_objects',result['files'])))
                store.transition(identifier,state,sealed=True,cleanup_proven=True,receipt=ref,native_verified=receipt['native_verified'],
                    phase=state,completed=work_done,processed=work_done,remaining=result['remaining'],error=None,
                    outcome=result.get('outcome'),source_mode=result.get('source_mode'),classified=result.get('classified'),
                    limit_reason=result.get('limit_reason'),
                    verification_summary=verification_summary,
                    backup_status='PENDING' if settings.backup_destination else 'NOT_CONFIGURED',
                    delivery_status='PENDING' if request.get('delivery') and not direct_legacy else None,
                    backup_for_receipt_sha256=ref['sha256'],backup_receipt=None,backup_error=None)
                if direct_legacy:
                    store.progress(identifier,delivery_status='DIRECT_OUTPUT_VERIFIED',delivery_for_receipt_sha256=ref['sha256'],
                        delivery={'destination':result['output_path'],'source_mode':'ORIGINAL','copied':False},delivery_error=None)
                elif request.get('delivery'):
                    try:
                        from .delivery import publish_verified_output
                        store.progress(identifier,delivery_status='PENDING',delivery_for_receipt_sha256=ref['sha256'])
                        delivery=publish_verified_output(
                            receipt,
                            request['delivery']['destination'],
                            workspace=store.workspace,
                            defer_sha_recheck=defer_sha,
                        )
                        d_status = 'SAVED_SHA_DEFERRED' if delivery.get('sha_recheck_deferred') else 'VERIFIED'
                        store.progress(identifier,delivery_status=d_status,delivery=delivery,delivery_error=None)
                    except Exception as delivery_error:
                        store.progress(identifier,delivery_status='FAILED',delivery_error=str(delivery_error)[:512])
                if settings.backup_destination and direct_legacy:
                    # A journal-only zip is not a backup of externally written RAW.
                    store.progress(identifier,backup_status='DIRECT_OUTPUT_REQUIRES_INDEPENDENT_BACKUP',
                        backup_error='Legacy RAW находятся в выбранной папке; независимая копия здесь не создавалась.')
                elif settings.backup_destination:
                    try:
                        from .backup import backup_result
                        backup=backup_result(receipt,settings.backup_destination,workspace=store.workspace)
                        store.progress(identifier,backup_status='VERIFIED',backup_receipt=backup)
                    except Exception as backup_error:
                        store.progress(identifier,backup_status='FAILED',backup_error=str(backup_error)[:512])
                    try:
                        from .workspace_backup import create_snapshot_locked
                        store.progress(identifier,snapshot_status='PENDING',workspace_snapshot=None)
                        snapshot=create_snapshot_locked(store,settings.backup_destination/'workspace')
                        store.progress(identifier,snapshot_status='VERIFIED',workspace_snapshot=snapshot,snapshot_error=None)
                        atomic_json(within(store.workspace,'state/recovery/LATEST_SNAPSHOT.json'),snapshot)
                    except Exception as snapshot_error:
                        store.progress(identifier,snapshot_status='FAILED',snapshot_error=str(snapshot_error)[:512])
                store.progress(identifier,finished_utc=now(),heartbeat_utc=now())
                _sync_backup_raw_job(store.workspace, identifier)
                return result
            except NativeQueuePause as error:
                current=store.status(identifier)
                if (legacy and current['state'] in ('PREPARING','RUNNING')
                        and current['details'].get('native_launch_attempted') is False):
                    store.transition(identifier,'QUEUED',phase='QUEUED',cleanup_proven=True,
                                     started_utc=None,error=None,classic_legacy_job_path=None)
                    store.pause_queue(identifier,str(error),detail=error.detail,blocker_job_ids=error.blocker_job_ids)
                else:
                    store.transition(identifier,'FAILED',cleanup_proven=getattr(adapter,'cleanup_confirmed',False),
                                     sealed=False,error=str(error))
                    _sync_backup_raw_job(store.workspace, identifier)
                return None
            except InterruptedExecution as e:
                store.clear_queue_pause()
                store.transition(identifier,'INTERRUPTED',sealed=False,cleanup_proven=adapter.kind=='SIMULATED',finished_utc=now(),error=str(e))
                _sync_backup_raw_job(store.workspace, identifier)
                return None
            except StopRequested as e:
                store.clear_queue_pause()
                store.transition(identifier,'CANCELLED',sealed=False,cleanup_proven=adapter.kind=='SIMULATED' or getattr(adapter,'cleanup_confirmed',False),finished_utc=now(),error=str(e))
                _sync_backup_raw_job(store.workspace, identifier)
                return None
            except NeedsUserAction as e:
                store.clear_queue_pause()
                cleanup=adapter.kind=='SIMULATED' or getattr(adapter,'cleanup_confirmed',False)
                store.transition(identifier,'BLOCKED' if cleanup else 'FAILED',sealed=False,cleanup_proven=cleanup,
                    recoverable=False,error=str(e)[:512])
                _sync_backup_raw_job(store.workspace, identifier)
                return None
            except Exception as e:
                store.clear_queue_pause()
                cleanup=adapter.kind=='SIMULATED' or getattr(adapter,'cleanup_confirmed',False)
                store.transition(identifier,'FAILED',sealed=False,cleanup_proven=cleanup,
                    recoverable=isinstance(e,OSError) and cleanup and adapter.kind!='NATIVE',
                    finished_utc=now(),error=type(e).__name__+':'+str(e)[:512])
                _sync_backup_raw_job(store.workspace, identifier)
                return None
    except Busy:return None
