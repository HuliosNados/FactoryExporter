"""Validate one explicitly selected, committed identity-only capture (offline)."""
from pathlib import Path
from pack_core import read_csv, load_json, file_hash, logical_path
from Step7RunSafety import require, run_id, instant
from datetime import datetime, timezone, timedelta

SNAPSHOT_FILES=('STEP7_PROGRAM_INSTANCES.csv','STEP7_HIERARCHY.json','STEP7_IDENTITY_BLOCKS.csv','STEP7_IDENTITY_CONFLICTS.csv')


def validate_snapshot(root, expected_run, project_path=''):
    root=Path(root).resolve();run_id(expected_run)
    marker=load_json(root/'STEP7_IDENTITY_COMPLETE.json',{})
    require(marker.get('Completed') is True and marker.get('RunId')==expected_run, 'IDENTITY_RUN_NOT_COMMITTED')
    require(marker.get('Mode')=='STEP7_IDENTITY_ONLY' and marker.get('Status')=='DONE_STEP7_IDENTITY_ONLY', 'IDENTITY_MODE_MISMATCH')
    require(type(marker.get('GenerateSourceCalls')) is int and marker['GenerateSourceCalls']==0 and
            type(marker.get('FullStep7Exports')) is int and marker['FullStep7Exports']==0, 'IDENTITY_ONLY_EXPORTED_SOURCE')
    require(instant(marker.get('RunStartedUtc'))<=instant(marker.get('CompletedAt'))<=datetime.now(timezone.utc)+timedelta(seconds=5), 'IDENTITY_TIME_INVALID')
    require(marker.get('ProjectPath'), 'IDENTITY_PROJECT_REQUIRED')
    if project_path: require(logical_path(project_path)==logical_path(marker['ProjectPath']), 'IDENTITY_PROJECT_MISMATCH')
    for name in SNAPSHOT_FILES:
        require((root/name).is_file() and marker.get('InputHashes',{}).get(name)==file_hash(root/name), 'IDENTITY_INPUT_CHANGED: '+name)
    programs=read_csv(root/SNAPSHOT_FILES[0]);hierarchy=load_json(root/SNAPSHOT_FILES[1]);blocks=read_csv(root/SNAPSHOT_FILES[2])
    require(hierarchy.get('Complete') is True and hierarchy.get('Mode')=='STEP7_IDENTITY_ONLY', 'IDENTITY_HIERARCHY_INCOMPLETE')
    require(len(programs)==len(hierarchy.get('Programs',[])), 'IDENTITY_PROGRAM_COUNT_MISMATCH')
    key=lambda p:(p.get('ControllerId',''),p.get('ProgramInstanceId',''))
    require(all(p.get('ProgramInstanceId') for p in programs) and len({key(p) for p in programs})==len(programs), 'IDENTITY_PROGRAM_COLLISION')
    require({key(p) for p in programs}=={key(p) for p in hierarchy['Programs']}, 'IDENTITY_HIERARCHY_CONFLICT')
    require(len({(*key(b),b.get('Block','')) for b in blocks})==len(blocks), 'IDENTITY_BLOCK_COLLISION')
    require(all(key(b) in {key(p) for p in programs} for b in blocks), 'IDENTITY_BLOCK_OWNER_MISSING')
    require(not read_csv(root/SNAPSHOT_FILES[3]), 'IDENTITY_CONFLICTS_PRESENT')
    return dict(root=root,marker=marker,programs=programs,blocks=blocks,hierarchy=hierarchy)
