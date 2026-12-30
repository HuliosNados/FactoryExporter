"""Bounded hidden 32-bit PowerShell route for the preserved Classic exporter."""
import ctypes
import importlib.util
import os
import shutil
import subprocess
import time
import sys
import uuid
from datetime import datetime,timezone
from pathlib import Path
from .files import within,read_json,atomic_json,digest,canonical,relative_posix,no_links
from .classic_overlay import ENGINE,SUPPORT,build_overlay,normalize_progress,verify_engine
from .classic_context import load_classic,prepare_copy,registration
from .native_context import machine_fingerprint
from .adapters.base import StopRequested,NeedsUserAction


BRIDGE_FILES=('native/classic/ENGINE_PINS.json','native/classic/Progress.ps1','native/classic/TestDesktopClassic.ps1',
    'native/classic/TestDesktopClassicV4.ps1','native/classic/InvokeDesktopClassic.ps1','coordinator/classic_manager.py',
    'coordinator/classic_context.py','coordinator/classic_execution.py','coordinator/classic_overlay.py','coordinator/adapters/classic.py')


def bridge_pin(package_root=None):
    """Fingerprint current bridge code for run provenance, never admission."""
    root=Path(package_root) if package_root is not None else ENGINE.parents[1]
    if any(not (root/p).is_file() for p in BRIDGE_FILES):raise ValueError('CLASSIC_BRIDGE_RESOURCE_MISSING')
    import hashlib
    return hashlib.sha256(canonical({p:digest(root/p) for p in BRIDGE_FILES})).hexdigest()


def powershell(x86=True):
    if os.name!='nt':raise RuntimeError('CLASSIC_WINDOWS_REQUIRED')
    return Path(os.environ['SystemRoot'])/('SysWOW64' if x86 else 'System32')/'WindowsPowerShell/v1.0/powershell.exe'


def classic_processes(snapshot):
    rows=[]
    for row in snapshot['processes']:
        path=(row.get('ExecutablePath') or '').replace('\\','/').lower()
        name=(row.get('Name') or '').lower()
        if '/siemens/' in path or '/simatic/' in path or name.startswith(('s7','siemens.')):
            rows.append({k:row.get(k) for k in ('ProcessId','ParentProcessId','Name','ExecutablePath','CreationDate')})
    return {'processes':rows}


def run_hidden(exe,args,cwd,workspace,emit,stop_requested,progress=None,timeout=1800,native=True,*,operation='export',source_path=None):
    """Run an owned job with an operation-specific cap and a 512 MiB OS reserve.

    Catalogue enumeration has a bounded 8 MiB JSON result and uses a 256 MiB
    process budget. Export remains the default with its existing 1 GiB minimum
    and 1.5 GiB maximum. Runtime reserve monitoring and cleanup apply to both.
    """
    if os.name!='nt':raise RuntimeError('CLASSIC_WINDOWS_REQUIRED')
    if operation not in ('export','catalog','check'):raise ValueError('CLASSIC_MEMORY_OPERATION')
    from .native_execution import helpers
    core,winjob,_,inspector,_=helpers()
    from resource_guard import system_memory
    from .settings import effective_settings_for_source
    ws_settings=effective_settings_for_source(workspace, source_path)
    options=ws_settings.resource_limits
    allow_low=ws_settings.allow_low_memory
    memory=system_memory()
    small_ram=0 < int(memory.get('total_bytes') or 0) <= 10*1024**3
    default_reserve=256*1024**2 if small_ram else 512*1024**2
    default_export_min=768*1024**2 if small_ram else 1024**3
    reserve=options.get('system_reserve_bytes',default_reserve)
    minimum=options.get('catalog_memory_bytes',256*1024**2) if operation in ('catalog','check') else options.get('classic_export_min_bytes',default_export_min)
    maximum=options.get('catalog_memory_bytes',256*1024**2) if operation in ('catalog','check') else options.get('classic_export_max_bytes',1536*1024**2)
    if minimum>maximum:raise ValueError('CLASSIC_MEMORY_BUDGET_INVALID')
    if operation=='export':timeout=options.get('classic_timeout_seconds',timeout)
    elif operation=='catalog':timeout=options.get('catalog_timeout_seconds',timeout)
    if not allow_low and memory['available_bytes']<minimum+reserve:
        raise RuntimeError('CLASSIC_MEMORY_HEADROOM_REQUIRED: '
            f"свободно {memory['available_bytes']//1024**2} МиБ, требуется {(minimum+reserve)//1024**2} МиБ; операция {operation}")
    class HiddenJob(winjob.WinJob):
        def start(self,executable,arguments,directory):
            si=winjob.STARTUPINFO();si.cb=ctypes.sizeof(si)
            command=ctypes.create_unicode_buffer(subprocess.list2cmdline([str(executable),*map(str,arguments)]))
            child_env=os.environ.copy()
            from .runtime import ensure_console_private_python
            ensure_console_private_python(child_env)
            if Path(executable).name.casefold()=='powershell.exe':
                # Windows PowerShell 5.1 must not inherit a PowerShell 7 module tree.
                system=Path(os.environ['SystemRoot'])/('SysWOW64' if 'syswow64' in str(executable).casefold() else 'System32')
                for key in list(child_env):
                    if key.casefold()=='psmodulepath':del child_env[key]
                child_env['PSModulePath']=str(system/'WindowsPowerShell/v1.0/Modules')+';'+str(Path(os.environ.get('ProgramFiles','C:/Program Files'))/'WindowsPowerShell/Modules')
            block=ctypes.create_unicode_buffer('\0'.join(k+'='+v for k,v in sorted(child_env.items(),key=lambda kv:kv[0].casefold()))+'\0\0')
            if not self.k.CreateProcessW(str(executable),command,None,None,False,0x4|0x08000000|0x400,block,str(directory),ctypes.byref(si),ctypes.byref(self.proc)):raise ctypes.WinError(ctypes.get_last_error())
            self.started=True
            if not self.k.AssignProcessToJobObject(self.handle,self.proc.hProcess):
                error=ctypes.get_last_error();self.k.TerminateProcess(self.proc.hProcess,90);raise OSError(error,'CLASSIC_JOB_ASSIGNMENT_FAILED')
            if self.k.ResumeThread(self.proc.hThread)==0xFFFFFFFF:raise ctypes.WinError(ctypes.get_last_error())
    job_budget = maximum if allow_low else min(maximum,memory['available_bytes']-reserve)
    guardian=HiddenJob(job_budget);cleanup=None;reason=None
    started=time.monotonic();last_tick=0;exit_code=None
    try:
        if stop_requested():raise StopRequested('STOP_BEFORE_CLASSIC_LAUNCH')
        if native:emit(native_launch_attempted=True)
        guardian.start(exe,args,cwd)
        while not guardian.exited():
            now=time.monotonic()
            if stop_requested():reason='STOP';break
            if now-started>timeout:reason='TIMEOUT';break
            if now-last_tick>=1:
                if not allow_low and system_memory()['available_bytes']<reserve:reason='MEMORY_STOP';break
                if progress:progress()
                emit(heartbeat_utc=datetime.now(timezone.utc).isoformat())
                last_tick=now
            time.sleep(.2)
        exit_code=guardian.exit_code() if guardian.exited() else 124
    finally:
        try:cleanup=guardian.terminate_and_verify(10)
        finally:guardian.close()
        atomic_json(Path(cwd)/'OWNED_PROCESS_CLEANUP.json',dict(cleanup or {},worker_exit=exit_code,stop_reason=reason,no_console_window=True))
    clean=cleanup.get('assigned_processes_terminated') is True and not cleanup.get('job_process_ids_after')
    emit(owned_cleanup_proven=clean)
    if not clean:raise RuntimeError('CLASSIC_OWNED_JOB_CLEANUP_UNKNOWN')
    if reason=='STOP':raise StopRequested('CLASSIC_OWNED_WORKER_STOPPED')
    if reason:raise RuntimeError('CLASSIC_'+reason)
    if progress:progress()
    return {'worker_exit':exit_code,'cleanup_proven':clean,'native_calls':int(native),'no_console_window':True}


def completion(out,run_id,started,copy_path,phase='PHASE1',source_run=''):
    verify_engine()
    spec=importlib.util.spec_from_file_location('factory_classic_completion_gate',ENGINE/'tools/python/Step7RunSafety.py')
    module=importlib.util.module_from_spec(spec)
    expected=ENGINE/'tools/python/pack_core.py';existing=sys.modules.get('pack_core')
    if existing and Path(existing.__file__).resolve()!=expected.resolve():raise RuntimeError('CLASSIC_GATE_MODULE_NAMESPACE_COLLISION')
    sys.path.insert(0,str(ENGINE/'tools/python'))
    try:spec.loader.exec_module(module)
    finally:sys.path.pop(0)
    return module.completion(out,run_id,started,copy_path,phase=phase,source_run=source_run)


def read_csv(path):
    import csv,io
    data=no_links(path).read_bytes()
    text=data.decode('utf-16') if data.startswith((b'\xff\xfe',b'\xfe\xff')) else data.decode('utf-8-sig')
    return list(csv.DictReader(io.StringIO(text)))


def program_output_folder(out,program):
    controller=program.get('ControllerId','');identifier=program.get('ProgramInstanceId','')
    if not identifier:raise ValueError('CLASSIC_PROGRAM_OWNER_REQUIRED')
    if not controller:
        if (program.get('IdentityStatus')!='CONTROLLER_UNRESOLVED' or str(program.get('ModulePresent')).casefold()!='false'
                or program.get('ModuleReadStatus')!='NULL_OR_UNASSIGNED'):
            raise ValueError('CLASSIC_UNASSIGNED_OWNER_NOT_PROVEN')
        controller='unresolved_'+identifier
    relative='source/controllers/'+controller+'/programs/'+identifier
    return within(out,relative)


def verify_export(out,request,run_id,started,copy_path,phase='PHASE1',source_run=''):
    verdict=completion(out,run_id,started,copy_path,phase=phase,source_run=source_run)
    if not verdict['allowed'] or verdict['exit_code'] not in (0,22):raise ValueError('CLASSIC_CURRENT_RUN_NOT_COMMITTED:'+verdict.get('reason',''))
    target=read_json(out/'STEP7_COM_TARGET.json')
    import ntpath
    actual=ntpath.normcase(ntpath.normpath(target['ProjectLogPath']))
    expected=ntpath.normcase(ntpath.normpath(copy_path))
    if actual not in (expected,ntpath.dirname(expected)):raise ValueError('CLASSIC_RETURNED_FOREIGN_PROJECT')
    programs=read_csv(out/'STEP7_PROGRAM_INSTANCES.csv');rows=read_csv(out/'BLOCK_EXPORT_STATUS.csv')
    scopes={}
    for program in programs:
        key=(program['ControllerId'],program['ProgramInstanceId'])
        if key in scopes:raise ValueError('CLASSIC_DUPLICATE_PROGRAM_OWNER')
        scopes[key]=program_output_folder(out,program)
        if program.get('SourceDirectory') and Path(program['SourceDirectory']).absolute()!=scopes[key].absolute():raise ValueError('CLASSIC_PROGRAM_OWNER_PATH_MISMATCH')
    keys=set();exported=protected=missing=0
    for row in rows:
        key=(row['ControllerId'],row['ProgramInstanceId'],row['Block'])
        if not all(key[1:]) or key[:2] not in scopes or key in keys:raise ValueError('CLASSIC_BLOCK_OWNER_OR_DUPLICATE')
        keys.add(key)
        path=no_links(row['File'])
        relative=relative_posix(path,out);within(out,relative)
        expected=scopes[key[:2]]/'blocks'/(row['Block']+'.awl')
        if path!=expected.absolute():raise ValueError('CLASSIC_RAW_OWNER_PATH_MISMATCH')
        if row['Status'].startswith('OK_'):
            if not path.is_file() or path.stat().st_size<=0 or path.stat().st_size!=int(row['Bytes']):raise ValueError('CLASSIC_RAW_MISSING_OR_SIZE_CHANGED')
            exported+=1
        elif row['Status']=='PROTECTED':protected+=1
        else:missing+=1
    if len(rows)!=verdict['marker']['ExpectedUserBlocks']:raise ValueError('CLASSIC_EXPECTED_BLOCK_COUNT_MISMATCH')
    incomplete=any(r.get('BlockInventoryStatus')!='READ' for r in programs)
    return {'programs':len(programs),'exported':exported,'protected':protected,'missing':missing,
        'remaining':missing+protected+int(incomplete),'processed':len(programs),'gate':verdict}


def execute_classic(workspace,request,emit,stop_requested):
    profile=load_classic(workspace,request)
    context=prepare_copy(workspace,request,emit,stop_requested)
    job=within(workspace,'work/classic/r'+uuid.uuid4().hex[:8]);job.mkdir(parents=True)
    out=job/'export';out.mkdir();script=job/'ExportStep7Desktop.ps1'
    script.write_text(build_overlay(),encoding='utf-8-sig')
    for name in ('Step7ComCommon.ps1','Step7RunSafety.ps1'):shutil.copyfile(ENGINE/'scripts'/name,job/name)
    run_id=uuid.uuid4().hex;started=datetime.now(timezone.utc).isoformat()
    atomic_json(job/'CONTEXT.json',context)
    emit(classic_job_path=relative_posix(job,workspace),classic_copy_path=relative_posix(context['copy_path'],workspace),
        worker_run_id=run_id,phase='CLASSIC_CONNECTING',processed=None,total=None,progress_unit='программ STEP7')
    def progress():
        path=out/'DESKTOP_PROGRESS.json'
        if path.exists():emit(**normalize_progress(read_json(path),run_id))
    args=['-NoLogo','-NoProfile','-NonInteractive','-STA','-ExecutionPolicy','Bypass','-File',str(script),
        '-ProjectPath',context['copy_path'],'-ProjectName',Path(request['source']['path']).stem,'-OutDir',str(out),
        '-BuilderScript',str(ENGINE/'scripts/BuildDerivedIndexes.ps1'),'-RunId',run_id,'-RunStartedUtc',started]
    from .native_execution import helpers
    core,_,_,inspector,_=helpers()
    raw_processes=inspector.processes()
    if any(any(name in (p.get('CommandLine') or '') for name in ('ExportStep7Fast.ps1','ExportStep7Desktop.ps1','ExportStep7RecoveryController.ps1','ExportStep7BatchWorker.ps1')) for p in raw_processes['processes']):raise RuntimeError('CLASSIC_OTHER_EXPORTER_ACTIVE')
    atomic_json(job/'OS_BEFORE_MANAGER.json',classic_processes(raw_processes))
    if stop_requested():raise StopRequested('STOP_BEFORE_CLASSIC_MANAGER')
    from .classic_manager import open_working_copy
    def siemens_pids(snapshot):
        result=set()
        for p in snapshot['processes']:
            result.add((p['ProcessId'],str(p.get('CreationDate'))))
        return result
    proof=None;launched=False;manager_attempted=False;manager_recorded=False;before_os=None;manager_preparation=None
    def monitored_emit(**details):
        nonlocal launched
        if details.get('native_launch_attempted'):launched=True
        emit(**details)
    try:
        atomic_json(job/'MANAGER_LAUNCH_INTENT.json',{'copy_path':context['copy_path'],'mode':'OFFLINE','persistent_session_retained':True})
        manager_attempted=True
        emit(native_manager_launch_attempted=True,phase='CLASSIC_OPEN_COPY',processed=None,total=None)
        manager_preparation=open_working_copy(workspace,context['copy_path'])
        atomic_json(job/'MANAGER_PREPARATION.json',manager_preparation);manager_recorded=True
        raw_processes=inspector.processes()
        before_os=classic_processes(raw_processes);atomic_json(job/'OS_BEFORE.json',before_os)
        payload_index=args.index('-File')+1
        payload_args=args[payload_index+1:]
        arguments=job/'WORKER_ARGUMENTS.json';atomic_json(arguments,{payload_args[i].lstrip('-'):payload_args[i+1] for i in range(0,len(payload_args),2)})
        args=args[:payload_index]+[str(SUPPORT/'InvokeDesktopClassic.ps1'),'-PayloadPath',str(script),'-ArgumentsPath',str(arguments),'-FailurePath',str(job/'WORKER_FAILURE.json')]
        if stop_requested():raise StopRequested('STOP_AFTER_CLASSIC_COPY')
        proof=run_hidden(powershell(),args,job,workspace,monitored_emit,stop_requested,progress)
    finally:
        # Broker-created processes cannot be claimed by an owned-client exit.
        clean=False
        try:
            after=core.verify_source(context['source_manifest'],'PROJECT');atomic_json(job/'SOURCE_AFTER.json',after)
            if not manager_attempted and not launched:clean=True
            elif manager_recorded and before_os is not None:
                after_os=classic_processes(inspector.processes());atomic_json(job/'OS_AFTER.json',after_os)
                no_unexpected=not (siemens_pids(after_os)-siemens_pids(before_os))
                if not launched:clean=no_unexpected
                else:
                    cleanup=read_json(job/'OWNED_PROCESS_CLEANUP.json')
                    clean=cleanup.get('assigned_processes_terminated') is True and not cleanup.get('job_process_ids_after') and no_unexpected
        finally:emit(native_cleanup_proven=clean)
    if not clean:raise RuntimeError('CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN')
    if not after['source_unchanged']:raise ValueError('CLASSIC_ORIGINAL_CHANGED')
    if proof['worker_exit']==12:raise NeedsUserAction('CLASSIC_COPY_NOT_VISIBLE: открой рабочую копию в Simatic Manager и повтори задание')
    if proof['worker_exit'] not in (0,22):
        failure=read_json(job/'WORKER_FAILURE.json') if (job/'WORKER_FAILURE.json').exists() else {}
        raise RuntimeError('CLASSIC_WORKER_FAILED: exit '+str(proof['worker_exit'])+'; '+str(failure.get('message',''))+'; '+str(failure.get('location',''))[:1200])
    counts=verify_export(out,request,run_id,started,context['copy_path'])
    from .classic_context import verify_copy
    verify_copy(Path(context['copy_path']).parent,context['source_manifest'])
    proof.update(source_unchanged=True,run_id=run_id,run_started_utc=started,copy_path=context['copy_path'],bridge_sha256=bridge_pin(),manager_preparation=manager_preparation)
    atomic_json(job/'EXECUTION_PROOF.json',proof)
    files=[]
    for path in sorted(job.rglob('*')):
        if path.is_file():files.append({'path':relative_posix(path,workspace),'sha256':digest(path),'bytes':path.stat().st_size})
    emit(processed=counts['programs'],total=counts['programs'],exported=counts['exported'],protected=counts['protected'],remaining=counts['remaining'])
    return {'schema':'factory-classic-result-v1','execution_kind':'NATIVE','files':files,**counts,
        'source_unchanged':True,'cleanup_proven':True,'native_calls':1,'job_path':relative_posix(job,workspace)}


def prepare_readiness(workspace,emit=lambda **kw:None):
    if os.name!='nt':raise RuntimeError('CLASSIC_WINDOWS_REQUIRED')
    verify_engine();reg=registration();job=within(workspace,'work/classic/check_'+uuid.uuid4().hex[:8]);job.mkdir(parents=True)
    # Readiness checks only runtime syntax and COM registration. Release
    # regression tests are an explicit developer action, never startup state.
    from .classic_readiness import check_syntax
    overlay=job/'ExportStep7Desktop.ps1';overlay.write_text(build_overlay(),encoding='utf-8-sig')
    reference=check_syntax(workspace,job,[overlay,ENGINE/'scripts/Step7ComCommon.ps1',
        ENGINE/'scripts/Step7RunSafety.ps1'],emit)
    profile={'schema':'factory-classic-readiness-v1','status':'WINDOWS_STATIC_CHECKS_PASS','machine_fingerprint':machine_fingerprint(),
        'registration':reg,'self_test_sha256':reference['sha256'],'self_test':reference,'bridge_sha256':bridge_pin(),
        'desktop_self_test':reference,
        'native_export_qualified':False,'native_canary_still_required':False}
    atomic_json(within(workspace,'config/classic/readiness.json'),profile)
    settings=within(workspace,'config/settings.json');doc=read_json(settings) if settings.exists() else {'schema':'factory-settings-v1'}
    doc['classic_enabled']=True;atomic_json(settings,doc)
    return profile
