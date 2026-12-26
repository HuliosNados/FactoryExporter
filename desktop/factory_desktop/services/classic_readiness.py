"""Run the static check and hand back only the original readiness-paused batch."""
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from coordinator.contracts import uid
from coordinator.files import read_json, within


READINESS_PAUSES={
    'CLASSIC_LEGACY_FRESH_READINESS_REQUIRED',
    'CLASSIC_LEGACY_READINESS_CHANGED',
    'CLASSIC_LEGACY_STATIC_CHECKS_REQUIRED',
    'CLASSIC_WINDOWS_SELF_TEST_REQUIRED',
    'CLASSIC_WINDOWS_SELF_TEST_STALE',
    'CLASSIC_LEGACY_CANARY_CHANGED',
    'CLASSIC_FIRST_PROJECT_ACCEPTANCE_PENDING',
    'CLASSIC_NATIVE_DISABLED',
}


def _paused_readiness_batch(workspace):
    from coordinator.classic_legacy import is_legacy_request

    try:
        batch_id=uid(read_json(within(workspace,'config/active_batch.json'))['batch_id'])
    except FileNotFoundError:
        return None
    database=within(workspace,'state/jobs/queue.sqlite')
    if not database.is_file():
        return None
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='queue_pauses'").fetchone() is None:
            return None
        row=db.execute("""SELECT pause.payload,job.request
            FROM queue_pauses AS pause JOIN jobs AS job ON job.id=json_extract(pause.payload,'$.job_id')
            WHERE pause.scope=? AND job.state='QUEUED'""",(batch_id,)).fetchone()
    if row is None:
        return None
    pause,request=map(json.loads,row)
    if (pause['reason'] in READINESS_PAUSES and is_legacy_request(request)
            and not within(workspace,'state/jobs/stop/'+uid(pause['job_id'])+'.json').exists()):
        return batch_id
    return None


def _check_static_readiness(workspace, *, if_needed):
    from coordinator.classic_installation import installation_matches
    from .coordinator_jobs import PACKAGE_ROOT

    if if_needed:
        settings=within(workspace,'config/settings.json')
        if settings.exists() and read_json(settings).get('classic_enabled') is False:
            return False,False
        if installation_matches(workspace):
            return False,True
    command=([sys.executable,'--coordinator-mode'] if getattr(sys,'frozen',False)
             else [sys.executable,'-B','-m','coordinator.cli'])
    command+=['--workspace',str(Path(workspace).resolve()),'check-classic-legacy']
    if if_needed:
        command.append('--if-needed')
    result=subprocess.run(command,cwd=PACKAGE_ROOT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),
                          timeout=900,capture_output=True,encoding='utf-8',errors='replace')
    lines=result.stdout.strip().splitlines()
    try:
        report=json.loads(lines[-1]) if lines else {}
    except ValueError:
        report={}
    if not isinstance(report,dict):
        report={}
    if result.returncode:
        detail=report.get('error') or result.stderr.strip() or 'CLASSIC_FIRST_LAUNCH_CHECK_FAILED'
        raise RuntimeError(detail[:2000])
    checked=report.get('initialized') is True if if_needed else report.get('status')=='WINDOWS_STATIC_CHECKS_PASS'
    if (not if_needed and not checked) or not installation_matches(workspace):
        raise ValueError('CLASSIC_STATIC_REPORT_REQUIRED')
    return checked,True


def _coordinator_arguments(command):
    if '--coordinator-mode' in command:
        return command[command.index('--coordinator-mode')+1:]
    for index in range(1,len(command)-1):
        if command[index:index+2]==['-m','coordinator.cli']:
            return command[index+2:]
    return []


def _live_batch_watcher(workspace,batch_id):
    import psutil

    for process in psutil.process_iter(['cmdline']):
        try:
            args=_coordinator_arguments(process.info.get('cmdline') or [])
            if len(args)>=3 and args[0]=='--workspace':
                root,mode,*options=args[1:]
            elif len(args)>=2 and args[0].startswith('--workspace='):
                root,mode,*options=(args[0].split('=',1)[1],*args[1:])
            else:
                continue
            if mode!='run' or '--watch' not in options:
                continue
            named_scope=f'--batch-id={batch_id}' in options or any(
                options[index:index+2]==['--batch-id',batch_id] for index in range(len(options)-1))
            if named_scope and Path(root).is_absolute() and Path(root).resolve()==Path(workspace).resolve() and process.is_running():
                return True
        except (OSError,ValueError,psutil.Error):
            continue
    return False


def run_classic_readiness(workspace, *, if_needed, auto_resume_legacy=True):
    from coordinator.batches import BatchSubmissionLock
    from .coordinator_jobs import start_coordinator

    result={'checked':False,'resume':None,'resume_error':None}
    batch_id=None
    try:
        batch_id=_paused_readiness_batch(workspace)
    except (OSError,ValueError,KeyError,sqlite3.Error) as error:
        result['resume_error']=str(error)
    result['checked'],verified=_check_static_readiness(workspace,if_needed=if_needed)
    if not verified or not batch_id or not auto_resume_legacy:
        return result
    try:
        with BatchSubmissionLock(workspace):
            if _paused_readiness_batch(workspace)!=batch_id:
                return result
            if _live_batch_watcher(workspace,batch_id):
                result['resume']='watching'
            else:
                # Ordinary watch keeps any later stop or timeout pause in force.
                start_coordinator(workspace,batch_id=batch_id)
                result['resume']='started'
    except (OSError,RuntimeError,ValueError,KeyError,sqlite3.Error) as error:
        result['resume_error']=str(error)
    return result
