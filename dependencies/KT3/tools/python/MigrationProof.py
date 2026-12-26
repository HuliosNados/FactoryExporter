"""Separate run origin for offline migration. Never impersonates a Phase1 export."""
from pathlib import Path
from datetime import datetime, timezone, timedelta
from pack_core import file_hash, load_json, safe_child, logical_path
from Step7RunSafety import require, run_id, instant, identity
from IdentitySnapshot import validate_snapshot


def migration_queue_proof(root, source_run):
    run_id(source_run)
    marker=load_json(root/'run_artifacts'/source_run/'STEP7_MIGRATION_COMPLETE.json',{})
    require(marker.get('Completed') is True and marker.get('Mode')=='OFFLINE_LEGACY_MIGRATION' and marker.get('RunId')==source_run,'MIGRATION_NOT_COMMITTED')
    require(type(marker.get('FullStep7Exports')) is int and marker['FullStep7Exports']==0 and
            type(marker.get('GenerateSourceCalls')) is int and marker['GenerateSourceCalls']==0,'MIGRATION_ORIGIN_INVALID')
    require(instant(marker.get('RunStartedUtc'))<=instant(marker.get('CompletedAt'))<=datetime.now(timezone.utc)+timedelta(seconds=5),'MIGRATION_TIME_INVALID')
    hashes=marker.get('InputHashes',{})
    require(all(name in hashes for name in ('BLOCK_METADATA.csv','STEP7_PROGRAM_INSTANCES.csv','MIGRATION_REPORT.json','legacy_inputs/BLOCK_METADATA.csv','identity_snapshot/STEP7_IDENTITY_COMPLETE.json')),'MIGRATION_PROOF_MISSING')
    for name,sha in hashes.items():
        if name=='BLOCK_EXPORT_STATUS.csv':continue # Phase2 is allowed to update current progress.
        path=safe_child(root,name)
        require(path.is_file() and file_hash(path)==sha,'MIGRATION_INPUT_CHANGED: '+name)
    capture=validate_snapshot(root/'identity_snapshot',marker.get('IdentityRunId'),marker.get('ProjectPath',''))
    queue_path=root/'STEP7_RECOVERY_QUEUE.json';require(queue_path.is_file() and file_hash(queue_path)==marker.get('RecoveryQueueSha256'),'MIGRATION_QUEUE_CHANGED')
    queue=load_json(queue_path,{})
    require(queue.get('Origin')=='OFFLINE_LEGACY_MIGRATION' and queue.get('RunId')==source_run,'MIGRATION_QUEUE_ORIGIN_MISMATCH')
    require(instant(queue.get('RunStartedUtc'))==instant(marker['RunStartedUtc']) and
            instant(marker['RunStartedUtc'])<=instant(queue.get('GeneratedAt'))<=instant(marker['CompletedAt']),'MIGRATION_QUEUE_TIME_INVALID')
    require(logical_path(queue.get('ProjectPath',''))==logical_path(marker.get('ProjectPath','')),'MIGRATION_QUEUE_PROJECT_MISMATCH')
    require(isinstance(queue.get('Items'),list) and type(marker.get('RecoveryQueueCount')) is int and len(queue['Items'])==marker['RecoveryQueueCount'],'MIGRATION_QUEUE_COUNT_MISMATCH')
    proven={(r['controller_id'],r['program_instance_id'],r['block']) for r in load_json(root/'MIGRATION_REPORT.json')['provenance']
            if r['identity_state']=='PROVEN' and r['source_state']=='TECHNICAL_UNRESOLVED'}
    captured={identity(b) for b in capture['blocks']}
    require(all(identity(item) in proven and identity(item) in captured for item in queue['Items']),'MIGRATION_TARGET_NOT_PROVEN')
    return queue
