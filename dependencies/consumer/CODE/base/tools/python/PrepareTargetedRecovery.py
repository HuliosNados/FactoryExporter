#!/usr/bin/env python3
"""Prepare a bounded exact recovery selection; default pilot is at most three blocks."""
from pathlib import Path
import argparse,json
from datetime import datetime, timezone
from pack_core import load_json,read_csv,file_hash,write_json,export_file,validate_awl,under
from Step7RunSafety import queue_proof,validate_target,require,identity,protected
from LegacyMigration import unique_symbols


def select(root,source_run,controller='',program='',block='',limit=3,all_technical=False):
    queue=queue_proof(root,source_run);metadata=read_csv(root/'BLOCK_METADATA.csv');programs=read_csv(root/'STEP7_PROGRAM_INSTANCES.csv')
    statuses=read_csv(root/'BLOCK_EXPORT_STATUS.csv');items=[]
    require(not any((controller,program,block)) or all((controller,program,block)), 'FULL_EXPLICIT_TARGET_IDENTITY_REQUIRED')
    require(all_technical or 1<=limit<=3,'PILOT_LIMIT_MUST_BE_1_TO_3')
    if controller:
        require((controller,program,block.upper().replace(' ','')) in {identity(i) for i in queue['Items']}, 'EXPLICIT_TARGET_NOT_QUEUED')
    for item in sorted(queue['Items'],key=identity):
        target=validate_target(root,item,metadata,programs)
        if controller and identity(target)!=(controller,program,block.upper().replace(' ','')):continue
        rows=[s for s in statuses if identity(s)==identity(target)]
        require(len(rows)==1,'TARGET_STATUS_NOT_UNIQUE')
        status=rows[0]
        if protected(status) or status.get('Status','').startswith('MANUAL_REQUIRED'):continue
        owner=next(p for p in programs if p.get('ControllerId')==target['ControllerId'] and p.get('ProgramInstanceId')==target['ProgramInstanceId'])
        source=export_file(root,target['File']);symbols=export_file(root,owner.get('SymbolFile',''))
        if source and validate_awl(source,target['Block'],unique_symbols(symbols))['ok']:continue
        items.append(target)
    if not all_technical:items=items[:limit]
    return dict(schema_version=1,mode='TARGETED_RECOVERY_SELECTION',allowed=True,source_run_id=source_run,
        generated_at=datetime.now(timezone.utc).isoformat(),queue_sha256=file_hash(root/'STEP7_RECOVERY_QUEUE.json'),
        full_step7_exports=0,pilot=not all_technical,
        input_hashes={n:file_hash(root/n) for n in ('BLOCK_METADATA.csv','STEP7_PROGRAM_INSTANCES.csv')},items=items)


def validate_selection(root,source_run,path,queue):
    result=load_json(path,{})
    require(result.get('mode')=='TARGETED_RECOVERY_SELECTION' and result.get('source_run_id')==source_run,'SELECTION_RUN_MISMATCH')
    require(result.get('queue_sha256')==file_hash(root/'STEP7_RECOVERY_QUEUE.json'),'SELECTION_QUEUE_CHANGED')
    for name in ('BLOCK_METADATA.csv','STEP7_PROGRAM_INSTANCES.csv'):
        require(result.get('input_hashes',{}).get(name)==file_hash(root/name),'SELECTION_INPUT_CHANGED')
    selected=result.get('items');require(isinstance(selected,list),'SELECTION_ITEMS_REQUIRED')
    require(len({identity(i) for i in selected})==len(selected),'DUPLICATE_SELECTION')
    if result.get('pilot') is True:require(len(selected)<=3,'PILOT_TOO_LARGE')
    queued={identity(i):i for i in queue['Items']}
    for item in selected:
        require(identity(item) in queued and item.get('File')==queued[identity(item)].get('File'),'SELECTION_TARGET_OUTSIDE_QUEUE')
    return selected


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out-dir',required=True);p.add_argument('--source-run-id',required=True)
    p.add_argument('--controller-id',default='');p.add_argument('--program-instance-id',default='');p.add_argument('--block',default='')
    p.add_argument('--limit',type=int,default=3);p.add_argument('--all-technical',action='store_true');p.add_argument('--report')
    a=p.parse_args(argv);root=Path(a.out_dir).resolve()
    result=select(root,a.source_run_id,a.controller_id,a.program_instance_id,a.block,a.limit,a.all_technical)
    if a.report:
        path=Path(a.report).resolve();require(not under(path,root) or path==root/'TARGETED_SELECTION.json','SELECTION_CANNOT_OVERWRITE_INPUTS')
        write_json(path,result)
    print(json.dumps(result,ensure_ascii=True,indent=2));return 0
if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,OSError,KeyError,TypeError) as e:print(json.dumps(dict(allowed=False,reason=str(e))));raise SystemExit(20)
