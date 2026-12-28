"""Data-only local CLI. Run results always carry an explicit execution kind."""
import argparse
import json
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from .client import submit,get_status,list_status,request_stop
from .contracts import STARTER_PROJECT_PROFILE, TIA_PROJECT_PROFILES
from .contracts import validate_request
from .files import read_json


def demo_request(objects=3):
    if not 1<=objects<=100:raise ValueError('DEMO_OBJECT_LIMIT')
    return {'schema':'factory-job-request-v2','request_id':str(uuid.uuid4()),'operation':'create',
        'execution_kind':'SIMULATED','profile':'DIAGNOSTIC_CORE',
        'source':{'descriptor_id':'SIMULATED_DEMO','path':'SIMULATED','expected_sha256':'a'*64,'container_manifest_sha256':'b'*64},
        'identity':{'asset_uuid':'1605a869-f576-548b-8899-d3fb46396af3','authoritative':True,'reviewed':True},
        'selection':[{'owner':'DEMO_CPU','software':'DEMO_PLC','object_id':f'FB{i+1}'} for i in range(objects)],'checkpoint':None}


def adapter_for(workspace,request,scenario='success',delay=0):
    if request['execution_kind']=='OFFLINE':
        from .index_rebuild import IndexRebuildAdapter
        return IndexRebuildAdapter(workspace)
    if request['execution_kind']=='SIMULATED':
        from .adapters.simulated import SimulatedAdapter
        return SimulatedAdapter(workspace,scenario,delay)
    if request['source'].get('format')=='STEP7_CLASSIC':
        from .classic_native_reader import is_native_reader_request
        if is_native_reader_request(request):
            from .adapters.classic_native import NativeClassicAdapter
            return NativeClassicAdapter(workspace)
        from .classic_legacy import is_legacy_request
        if is_legacy_request(request):
            from .adapters.classic_legacy import LegacyClassicAdapter
            return LegacyClassicAdapter(workspace)
        from .adapters.classic import ClassicAdapter
        return ClassicAdapter(workspace)
    if request['source'].get('format') == 'WINCC_FLEXIBLE':
        from .adapters.winccflex import WinCCFlexAdapter
        return WinCCFlexAdapter(workspace)
    if request['profile'] == STARTER_PROJECT_PROFILE or request['source'].get('format') == 'STARTER':
        from .adapters.starter import StarterAdapter
        return StarterAdapter(workspace)
    if request['profile'] in TIA_PROJECT_PROFILES:
        from .adapters.tia_v17 import TiaV17Adapter
        return TiaV17Adapter(workspace)
    from .adapters.tia import TiaAdapter
    return TiaAdapter(workspace)


def main(argv=None):
    for stream in (sys.stdout,sys.stderr):
        if hasattr(stream,'reconfigure'):stream.reconfigure(encoding='utf-8')
    from .runtime import ensure_console_private_python
    ensure_console_private_python()
    parser=argparse.ArgumentParser(description='Factory Exporter Next: coordinator and explicit simulator')
    parser.add_argument('--workspace',type=Path,required=True)
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('init')
    s=sub.add_parser('check-tia-v17',help='Pin the installed V17 Openness DLLs without starting Portal')
    s.add_argument('--api-dir',type=Path,required=True)
    sub.add_parser('check-classic',help='Fresh static Windows/STEP7 checks; no native project export')
    s=sub.add_parser('check-classic-legacy',help='Static checks for the original-project legacy route; no export');s.add_argument('--if-needed',action='store_true')
    sub.add_parser('check-classic-native',help='Read-only status check for the bundled NativeReader Classic v1 engine')
    sub.add_parser('check-winccflex',help='Check local SQL and detach a disposable WinCC flexible test database')
    sub.add_parser('review-winccflex-cleanup').add_argument('job_id')
    sub.add_parser('check-starter',help='Explicit 32-bit COM smoke check for Siemens STARTER; no project opened')
    s=sub.add_parser('submit');s.add_argument('request',type=Path)
    s=sub.add_parser('demo');s.add_argument('--objects',type=int,default=3)
    s=sub.add_parser('status');s.add_argument('job_id',nargs='?')
    s=sub.add_parser('batch-status');s.add_argument('batch_id',nargs='?')
    s=sub.add_parser('stop');s.add_argument('job_id')
    s=sub.add_parser('resume');s.add_argument('job_id')
    sub.add_parser('reconcile')
    s=sub.add_parser('review-classic-cleanup',help='Verify an unresolved Classic worker has exited; keep its export status')
    s.add_argument('job_id')
    s=sub.add_parser('review-starter-cleanup',help='Verify STARTER process cleanup; keep its export status')
    s.add_argument('job_id')
    s=sub.add_parser('diagnostic');s.add_argument('job_id');s.add_argument('--output',type=Path)
    s=sub.add_parser('backup');s.add_argument('job_id');s.add_argument('--destination',type=Path,required=True)
    s=sub.add_parser('restore');s.add_argument('backup',type=Path);s.add_argument('--target',type=Path,required=True);s.add_argument('--manifest-sha',required=True)
    s=sub.add_parser('snapshot');s.add_argument('--destination',type=Path,required=True)
    s=sub.add_parser('verify-snapshot');s.add_argument('--root',type=Path,required=True);s.add_argument('--manifest',required=True);s.add_argument('--manifest-sha',required=True)
    s=sub.add_parser('restore-workspace');s.add_argument('--root',type=Path,required=True);s.add_argument('--manifest',required=True);s.add_argument('--manifest-sha',required=True);s.add_argument('--target',type=Path,required=True)
    s=sub.add_parser('rebuild-index');s.add_argument('--root',type=Path,required=True);s.add_argument('--catalog-sha',required=True);s.add_argument('--asset',required=True)
    s=sub.add_parser('qualify-native');s.add_argument('request',type=Path)
    s=sub.add_parser('gaps');s.add_argument('input',type=Path)
    s=sub.add_parser('consumer');s.add_argument('--root',type=Path,required=True);s.add_argument('--catalog-sha');s.add_argument('--asset');s.add_argument('--operation',choices=['verify','summary','controllers','coverage'],default='verify')
    s=sub.add_parser('run');g=s.add_mutually_exclusive_group();g.add_argument('--once',action='store_true');g.add_argument('--watch',action='store_true')
    s.add_argument('--idle-seconds',type=float,default=60);s.add_argument('--simulation-delay',type=float,default=0)
    s.add_argument('--simulation-scenario',default='success')
    s.add_argument('--retry-paused',action='store_true',help='Check paused prerequisites immediately')
    s.add_argument('--restore-classic-admission',action='store_true',help='Requeue unstarted Classic admission refusals from the selected legacy batch')
    scope=s.add_mutually_exclusive_group()
    scope.add_argument('--batch-id',help='Run only jobs in this submitted batch')
    scope.add_argument('--job-id',help='Run only this job')
    scope.add_argument('--managed-queue',action='store_true',help='Run the manually started operator queue')
    args=parser.parse_args(argv);workspace=args.workspace
    try:
        if args.command=='init':
            from tools.prepare_workspace import prepare_workspace
            result=prepare_workspace(workspace,[])
        elif args.command=='check-tia-v17':
            from .tia_v17 import configure_environment
            result=configure_environment(workspace,args.api_dir)
        elif args.command=='check-classic':
            from .runtime import configure_workspace_temp
            from .lock import ExecutionLock
            configure_workspace_temp(workspace)
            from .classic_execution import prepare_readiness
            with ExecutionLock(workspace):
                result=prepare_readiness(workspace)
        elif args.command=='check-classic-legacy':
            from .runtime import configure_workspace_temp
            configure_workspace_temp(workspace)
            from .classic_legacy import prepare_legacy_readiness
            if args.if_needed:
                from .classic_installation import initialize_classic_installation
                result={'initialized':initialize_classic_installation(workspace)}
            else:
                result=prepare_legacy_readiness(workspace)
        elif args.command=='check-classic-native':
            from .classic_native_reader import probe_native_reader_status
            result=probe_native_reader_status(workspace)
        elif args.command=='check-winccflex':
            from .winccflex_readiness import prepare_winccflex_readiness
            from .lock import ExecutionLock
            with ExecutionLock(workspace):
                result=prepare_winccflex_readiness(workspace)
        elif args.command=='review-winccflex-cleanup':
            from .recovery import review_winccflex_cleanup
            if not review_winccflex_cleanup(workspace,args.job_id):
                raise ValueError('WINCCFLEX_DETACH_UNPROVEN')
            result={'job_id':args.job_id,'cleanup_proven':True}
        elif args.command=='check-starter':
            from .runtime import configure_workspace_temp
            configure_workspace_temp(workspace)
            from .starter_readiness import prepare_starter_readiness
            result=prepare_starter_readiness(workspace)
        elif args.command=='submit':result=submit(read_json(args.request,256*1024),workspace)
        elif args.command=='demo':result=submit(demo_request(args.objects),workspace)
        elif args.command=='status':result=get_status(args.job_id,workspace) if args.job_id else list_status(workspace)
        elif args.command=='batch-status':
            from .batches import batch_status
            result=batch_status(workspace,args.batch_id)
        elif args.command=='stop':result=request_stop(args.job_id,workspace)
        elif args.command=='snapshot':
            from .workspace_backup import create_workspace_snapshot
            result=create_workspace_snapshot(workspace,args.destination)
        elif args.command in ('verify-snapshot','restore-workspace'):
            from .workspace_backup import verify_workspace_snapshot,restore_workspace
            if args.command=='restore-workspace':result=restore_workspace(args.root,args.manifest,args.manifest_sha,args.target)
            else:
                doc=verify_workspace_snapshot(args.root,args.manifest,args.manifest_sha)
                result={'status':'SNAPSHOT_VERIFIED','jobs':doc['jobs'],'files':len(doc['files'])}
        elif args.command=='rebuild-index':
            from .index_rebuild import rebuild_request,IndexRebuildAdapter
            doc=rebuild_request(args.root,args.catalog_sha,args.asset,workspace=workspace)
            admission=IndexRebuildAdapter(workspace).preflight(doc)
            if not admission['eligible']:raise ValueError(str(admission['reasons']))
            result=submit(doc,workspace)
        elif args.command=='qualify-native':
            from .native_qualification import qualify_native
            result=qualify_native(workspace,read_json(args.request,256*1024))
        elif args.command=='review-classic-cleanup':
            from .recovery import review_classic_cleanup
            result=review_classic_cleanup(workspace,args.job_id)
        elif args.command=='review-starter-cleanup':
            from .recovery import review_starter_cleanup
            if not review_starter_cleanup(workspace,args.job_id):
                raise ValueError('STARTER_CLEANUP_UNPROVEN')
            result={'job_id':args.job_id,'cleanup_proven':True}
        elif args.command=='gaps':
            from .gaps import plan_gaps
            data=read_json(args.input);data['evidence']['workspace']=str(workspace.absolute())
            result=plan_gaps(data['requirements'],data['evidence'],data['capabilities'])
        elif args.command=='diagnostic':
            from .diagnostics import build_diagnostic
            result={'path':str(build_diagnostic(args.job_id,workspace,args.output or workspace/'logs/jobs'/('diagnostic_'+args.job_id+'.zip')))}
        elif args.command=='restore':
            from .backup import restore_backup
            result=restore_backup(args.backup,args.target,args.manifest_sha)
        elif args.command=='backup':
            from .backup import backup_job
            result=backup_job(args.job_id,workspace,args.destination)
        elif args.command=='consumer':
            from .consumer_bridge import ConsumerBridge,CODE,TRUSTED_SEAL
            result=ConsumerBridge(args.root,CODE/'base',args.catalog_sha or TRUSTED_SEAL).query(args.operation,args.asset)
        elif args.command=='run' and args.managed_queue:
            from .managed_queue import run_loop
            result=run_loop(workspace,lambda r:adapter_for(workspace,r,args.simulation_scenario,args.simulation_delay),once=args.once)
        else:
            from .store import JobStore
            from .lock import ExecutionLock
            with JobStore(workspace,batch_id=getattr(args,'batch_id',None),job_id=getattr(args,'job_id',None)) as store:
                if args.command=='resume':
                    from .recovery import reconcile_locked
                    with ExecutionLock(workspace):
                        reconcile_locked(store);result=store.resume(args.job_id)
                elif args.command=='reconcile':
                    from .recovery import reconcile
                    result=reconcile(store)
                elif args.command=='run':
                    from .runner import run_next
                    if not 0<args.idle_seconds<=3600:raise ValueError('IDLE_BOUND_REQUIRED')
                    last_work=time.monotonic()
                    first_seq=store.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
                    if args.restore_classic_admission:
                        from .recovery import restore_unstarted_classic_admission
                        restore_unstarted_classic_admission(store)
                    retry_paused=args.retry_paused
                    while True:
                        before_seq=store.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
                        previous_pause=store.queue_pause() if retry_paused else None
                        run_next(store,lambda r:adapter_for(workspace,r,args.simulation_scenario,args.simulation_delay),
                                 retry_paused=retry_paused)
                        after_seq=store.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
                        changed=after_seq!=before_seq
                        if changed:last_work=time.monotonic()
                        pending=store.next_job() is not None
                        pause=store.queue_pause() if pending else None
                        retry_paused=bool(retry_paused and previous_pause and previous_pause==pause)
                        if args.once or (not args.watch and (not pending or pause)):break
                        if pause:
                            last_work=time.monotonic()
                            delay=5
                            if pause['retry_utc']:
                                delay=(datetime.fromisoformat(pause['retry_utc'])-datetime.now(timezone.utc)).total_seconds()
                            time.sleep(max(.25,min(delay,5)))
                            continue
                        if args.watch and time.monotonic()-last_work>=args.idle_seconds:break
                        if not changed:time.sleep(.25)
                    ids=[r[0] for r in store.db.execute('SELECT DISTINCT job_id FROM events WHERE seq>? ORDER BY job_id',(first_seq,))]
                    result={'status':'COORDINATOR_PAUSED' if pause else 'COORDINATOR_FINISHED',
                            'jobs':[store.status(i) for i in ids],'native_verified':False,'pause':pause}
        print(json.dumps(result,ensure_ascii=False,sort_keys=True))
        if args.command=='run' and any(s['state'] in ('FAILED','BLOCKED') or s['backup_status']=='FAILED' or s['details'].get('snapshot_status')=='FAILED' for s in result['jobs']):return 2
        return 0
    except (ValueError,OSError,KeyError,RuntimeError) as e:
        print(json.dumps({'status':'ERROR','error':type(e).__name__+':'+str(e)},ensure_ascii=False))
        return 2


if __name__=='__main__':raise SystemExit(main())
