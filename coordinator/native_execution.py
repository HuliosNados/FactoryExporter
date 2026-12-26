"""Candidate new coordinator route, reusing preserved copy/guardian/audit functions."""
import contextlib
import ctypes
import hashlib
import importlib
import os
import shutil
import sys
import uuid
from pathlib import Path
from .files import within,read_json,atomic_json,canonical,digest,no_links,relative_posix
from .native_context import load_binding,compose_worker_request,source_manifest_pin,source_manifest_matches,native_job_relative


def helpers():
    tools=Path(__file__).resolve().parents[1]/'native/KT4_TIA_LAB/tools'
    sys.dont_write_bytecode=True
    existing=sys.modules.get('core')
    if existing and Path(existing.__file__).resolve()!=tools/'core.py':raise RuntimeError('NATIVE_MODULE_NAMESPACE_COLLISION')
    sys.path.insert(0,str(tools))
    try:return tuple(importlib.import_module(name) for name in ('core','winjob','audit_native_run','inspect_portals','cleanup_review'))
    finally:sys.path.pop(0)


@contextlib.contextmanager
def worker_lease(path, expected_sha256=None):
    if os.name!='nt':raise RuntimeError('WINDOWS_REQUIRED')
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.CreateFileW.argtypes=[ctypes.c_wchar_p,ctypes.c_uint32,ctypes.c_uint32,ctypes.c_void_p,ctypes.c_uint32,ctypes.c_uint32,ctypes.c_void_p]
    k.CreateFileW.restype=ctypes.c_void_p;k.CloseHandle.argtypes=[ctypes.c_void_p]
    handle=k.CreateFileW(str(path),0x80000000,1,None,3,0x80,None)
    if handle==ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    try:
        if expected_sha256 is not None and digest(path)!=expected_sha256:raise ValueError('C3_CHANGED_BEFORE_LAUNCH')
        yield
    finally:k.CloseHandle(handle)


def execute_bound(request,workspace,emit,stop_requested,*,qualification=False):
    binding=load_binding(workspace,request,require_qualification=False)
    modules=helpers()
    with modules[0].execution_lock(within(workspace,'KT4_TIA_LAB/logs/execution.lock')):
        return _execute_bound_locked(request,workspace,emit,stop_requested,binding,modules,qualification=qualification)


def _execute_bound_locked(request,workspace,emit,stop_requested,binding,modules,*,qualification=False):
    core,guard,auditor,inspector,review=modules;ctx=binding['context'];limits=binding['limits']
    # Validate current resource policy, never copy thresholds from an old VM.
    from resource_guard import validate_limits
    from resource_guard import system_memory
    from .adapters.tia_v17 import native_limits
    from .settings import load_settings
    options=load_settings(workspace).resource_limits
    limits=native_limits(system_memory()['total_bytes'],supplementary=False,overrides=options)
    validate_limits(limits)
    reserve=options.get('disk_reserve_bytes',256*1024**2)
    if shutil.disk_usage(workspace).free<reserve:raise ValueError('NATIVE_DISK_RESERVE')
    for key in ('worker_total_timeout_seconds','worker_open_timeout_seconds','worker_operation_timeout_seconds','cleanup_timeout_seconds'):
        if type(limits.get(key)) is not int or limits[key]<1:raise ValueError('BOUNDED_NATIVE_TIMEOUT_REQUIRED')
    if stop_requested():
        from .adapters.base import StopRequested
        raise StopRequested('STOP_BEFORE_NATIVE_LAUNCH')
    job=within(workspace,native_job_relative(uuid.uuid4().hex[:12]));job.mkdir(parents=True)
    retained=0
    for base,dirs,names in os.walk(within(workspace,'KT4_TIA_LAB/runs'),followlinks=False):
        for name in list(dirs):
            path=no_links(Path(base)/name)
            if name in ('source_copy','retrieved_copy'):
                dirs.remove(name)
                retained+=sum(no_links(p).stat().st_size for p in path.rglob('*') if p.is_file())
    copy_budget=options.get('classic_copy_max_bytes',max(1,shutil.disk_usage(workspace).free-reserve))
    entry={'full_path':ctx['full_path'],'container_root':ctx['container_root'],'sha256':ctx['source_sha256'],
        'kind':ctx['kind'],'descriptor_id':ctx['descriptor_id'],'asset_uuid':ctx['asset_uuid'],
        'project_key':ctx['project_key'],'authoritative':True}
    before=None;cleanup=None
    snapshot=inspector.processes();review.assert_quiescent(snapshot,set());atomic_json(job/'OS_BEFORE.json',snapshot)
    emit(native_job_path=relative_posix(job,workspace))
    with worker_lease(binding['worker'],binding['environment']['worker']['sha256']):
        try:
            copy,before=core.stage_source(entry,job,Path(ctx['projects_root']),copy_budget)
            if not source_manifest_matches(before,ctx['container_manifest_sha256']):raise ValueError('FULL_SOURCE_CONTAINER_CHANGED')
            if shutil.disk_usage(workspace).free<reserve:raise ValueError('NATIVE_DISK_RESERVE_AFTER_COPY')
            payload=compose_worker_request(request,ctx,copy);payload['workspace_root']=str(workspace)
            if qualification:payload.pop('campaign');payload['open_only']=True
            atomic_json(job/'BOUND_CONTEXT.json',ctx)
            if stop_requested():
                from .adapters.base import StopRequested
                emit(native_cleanup_proven=True)
                raise StopRequested('STOP_AFTER_COPY_BEFORE_NATIVE_LAUNCH')
            emit(phase='NATIVE_OPEN_ONLY' if qualification else 'NATIVE_SELECTED_EXPORT',native_launch_attempted=True)
            cleanup=guard.run_guarded(binding['worker'],job,payload,limits)
        finally:
            if before:
                after=core.verify_source(before,ctx['kind']);atomic_json(job/'SOURCE_AFTER.json',after)
    if not cleanup:raise RuntimeError('NATIVE_LAUNCH_DID_NOT_COMPLETE')
    source_ok=read_json(job/'SOURCE_AFTER.json')['source_unchanged']
    clean=bool(cleanup.get('portal_cleanup_proven') and cleanup.get('assigned_processes_terminated')
        and not cleanup.get('job_process_ids_after') and not cleanup.get('pre_registration_portal_cleanup_unknown'))
    proof={'source_unchanged':source_ok,'cleanup_proven':clean,'worker_exit':cleanup.get('worker_exit_code'),
        'worker_sha256':digest(binding['worker']),'native_calls':1,'qualification':qualification}
    if qualification:
        open_proof=read_json(job/'open_only_proof.json') if (job/'open_only_proof.json').is_file() else {}
        proof['open_only_proven']=bool(open_proof.get('project_opened') is True and open_proof.get('enumeration_calls')==0 and open_proof.get('export_calls')==0)
    atomic_json(job/'EXECUTION_PROOF.json',proof)
    emit(native_cleanup_proven=clean)
    if not(source_ok and clean and proof['worker_exit']==0) or cleanup.get('timed_out') or cleanup.get('resource_abort_reason'):
        raise RuntimeError('NATIVE_SOURCE_CLEANUP_OR_PROCESS_FAILED')
    snapshot=inspector.processes();review.assert_quiescent(snapshot,set());atomic_json(job/'OS_AFTER.json',snapshot)
    if qualification:
        if not proof['open_only_proven']:raise ValueError('OPEN_ONLY_PROJECT_PROOF_MISSING')
        return {'proof':proof,'proof_path':relative_posix(job/'EXECUTION_PROOF.json',workspace),'binding':binding}
    admitted,exports=collect_verified(job,workspace,request,auditor)
    for name in ('EXECUTION_PROOF.json','BOUND_CONTEXT.json','SOURCE_BEFORE.json','SOURCE_AFTER.json','WATCHDOG_CLEANUP.json','request.json','objects.jsonl','worker_result.json','OS_BEFORE.json','OS_AFTER.json'):
        path=job/name
        if path.is_file():exports.append({'path':relative_posix(path,workspace),'sha256':digest(path),'bytes':path.stat().st_size})
    return {'schema':'factory-native-result-v2','execution_kind':'NATIVE','files':exports,'verified_objects':admitted,
        'remaining':len(request['selection'])-len(set(admitted)),'source_unchanged':True,'cleanup_proven':True,'native_calls':1,
        'execution_proof':relative_posix(job/'EXECUTION_PROOF.json',workspace),'source_context_sha256':hashlib.sha256(canonical(ctx)).hexdigest()}


def collect_verified(job,workspace,request,auditor):
    rows=list(auditor.rows(job/'objects.jsonl'));files={}
    for row in rows:
        for raw in row.get('raw_exports',[]):
            path=within(job,raw['relative_path'])
            if not path.is_relative_to(job/'raw'):raise ValueError('NATIVE_RAW_BOUNDARY')
            actual=digest(path);size=path.stat().st_size
            record=files.setdefault(raw['relative_path'],{'relative_path':raw['relative_path'],'sha256':actual,'size_bytes':size,
                'integrity_verified':True,'claims':[],'xml':auditor.xml_check(path) if path.suffix.lower() in ('.xml','.aml') else {}})
            record['integrity_verified'] &= actual==raw['sha256'] and size==raw['size_bytes']
            record['claims'].append({'object_id':row['object_id']})
    verified=auditor.verified_exports(rows,list(files.values()));wanted={r['object_id']:r for r in request['selection']};admitted=[];exports=[]
    for row in verified:
        expected=wanted.get(row['object_id'])
        if not expected:continue
        if (row['controller_or_hmi_id'],row['program_instance_id'])!=(expected['owner'],expected['software']):raise ValueError('NATIVE_RETURNED_FOREIGN_OWNER')
        admitted.append(row['object_id'])
        for raw in row['files']:
            path=within(job,raw['relative_path']);exports.append({'path':relative_posix(path,workspace),'sha256':raw['sha256'],'bytes':raw['size_bytes']})
    return admitted,exports
