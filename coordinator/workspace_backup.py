"""Consistent queue snapshots and content-addressed artifacts, never live DB copies."""
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import uuid
from datetime import datetime,timezone
from pathlib import Path
from contextlib import closing
from .files import within,no_links,digest,read_json,atomic_json,canonical,relative_posix
from .backup import copy_verified
from .lock import ExecutionLock
from .store import JobStore


def _object(root,pin):
    if not isinstance(pin,str) or len(pin)!=64 or any(c not in '0123456789abcdef' for c in pin):raise ValueError('SNAPSHOT_HASH')
    return within(root,'objects/'+pin[:2]+'/'+pin)


def _put(source,root,pin,size):
    path=_object(root,pin)
    if path.exists():
        if path.stat().st_size!=size or digest(path)!=pin:raise ValueError('SNAPSHOT_CAS_CORRUPT')
        return False
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.object_',dir=path.parent) as tmp:
        candidate=Path(tmp)/'bytes'
        copy_verified(source,candidate,pin,size)
        if digest(candidate)!=pin:raise ValueError('SNAPSHOT_COPY_HASH')
        try:os.link(candidate,path)
        except FileExistsError:
            if digest(path)!=pin:raise ValueError('SNAPSHOT_CAS_CONFLICT')
    return True


def create_snapshot_locked(store,destination):
    """Caller owns the coordinator lock for the entire consistent cut."""
    workspace=store.workspace;root=no_links(destination).resolve()
    if root.is_relative_to(workspace):raise ValueError('SNAPSHOT_MUST_BE_OUTSIDE_WORKSPACE')
    root.mkdir(parents=True,exist_ok=True)
    snapshot_id=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_')+uuid.uuid4().hex[:12]
    scratch=within(workspace,'work/snapshots');scratch.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='capture_',dir=scratch) as temp:
        db_path=Path(temp)/'queue.sqlite'
        with closing(sqlite3.connect(db_path)) as out:
            store.db.backup(out)
            if out.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('SNAPSHOT_SQLITE_INTEGRITY')
        refs={};metadata={}
        def add(relative,path=None,pin=None,size=None):
            within(workspace,relative)
            p=path or within(workspace,relative)
            row={'path':relative,'sha256':pin or digest(p),'bytes':p.stat().st_size if size is None else size}
            old=refs.get(relative)
            if old and old[1]!=row:raise ValueError('SNAPSHOT_REFERENCE_CONFLICT')
            refs[relative]=(p,row)
        add('state/jobs/queue.sqlite',db_path)
        # Capture the atomic inbox cutoff, including requests not yet ingested.
        for folder in ['state/jobs/inbox','state/jobs/batch_inbox','state/jobs/batches','state/jobs/stop','config','state/physical_identity']:
            p=within(workspace,folder)
            if not p.exists():continue
            for path in sorted(p.rglob('*')):
                if path.is_file():
                    if folder in ('state/jobs/inbox','state/jobs/batch_inbox','state/jobs/stop') and (path.name.startswith('.') or path.suffix!='.json'):continue
                    no_links(path)
                    if path.stat().st_size>16*1024*1024:raise ValueError('SNAPSHOT_METADATA_BOUND')
                    rel=relative_posix(path,workspace)
                    if rel=='config/tia_v17.json':continue
                    add(rel)
                    metadata[rel]=refs[rel][1]['sha256']
        # Profile references may live outside config/. Follow only explicit,
        # workspace-relative SHA-pinned references, never DLL/project paths.
        settings_path=within(workspace,'config/settings.json')
        settings=read_json(settings_path) if settings_path.exists() else {}
        visited=set()
        def profile(relative,expected=None):
            if relative in visited:return
            visited.add(relative);path=within(workspace,relative)
            if not path.is_file():raise ValueError('SNAPSHOT_PROFILE_MISSING')
            if path.stat().st_size>16*1024*1024:raise ValueError('SNAPSHOT_METADATA_BOUND')
            pin=digest(path)
            if expected and pin!=expected:raise ValueError('SNAPSHOT_PROFILE_PIN_CHANGED')
            add(relative,pin=pin);metadata[relative]=pin
            if path.suffix.lower()=='.json':
                def visit(value):
                    if isinstance(value,dict):
                        if set(value)=={'path','sha256'}:profile(value['path'],value['sha256'])
                        else:
                            for v in value.values():visit(v)
                    elif isinstance(value,list):
                        for v in value:visit(v)
                visit(read_json(path,16*1024*1024))
        for name in ('environment_profile','campaign_profile'):
            if settings.get(name):profile(settings[name])
        for path in within(workspace,'config').rglob('*.json'):
            relative=relative_posix(path,workspace)
            if relative!='config/tia_v17.json':profile(relative)
        with closing(sqlite3.connect(db_path)) as db:
            db.row_factory=sqlite3.Row
            jobs=list(db.execute('SELECT id,details FROM jobs'))
        for job in jobs:
            details=json.loads(job['details'])
            # Retain all immutable receipts, including earlier partial attempts.
            directory=within(workspace,'state/jobs/receipts/'+job['id'])
            if directory.exists():
                for path in sorted(directory.glob('*.json')):
                    rel=relative_posix(path,workspace);add(rel)
                    doc=read_json(path)
                    for row in doc['result'].get('files',[]):add(row['path'],pin=row['sha256'],size=row['bytes'])
            for name in ('receipt','previous_receipt'):
                ref=details.get(name)
                if ref and digest(within(workspace,ref['path']))!=ref['sha256']:raise ValueError('SNAPSHOT_RECEIPT_CHANGED')
            checkpoint=within(workspace,'work/jobs/'+job['id']+'/checkpoint.json')
            if checkpoint.exists():
                add(relative_posix(checkpoint,workspace))
                doc=read_json(checkpoint)
                for row in doc.get('completed',[]):add(row['path'],pin=row['sha256'],size=row['bytes'])
            # Failed native attempts are valuable forensic evidence too. Keep
            # journals and partial RAW, without certifying them as accepted RAW.
            native_roots={within(workspace,'work/jobs/'+job['id']+'/native')}
            if details.get('native_job_path'):
                relative=details['native_job_path']
                if not relative.startswith(('KT4_TIA_LAB/runs/','work/jobs/'+job['id']+'/native/')):raise ValueError('SNAPSHOT_NATIVE_JOB_BOUNDARY')
                native_roots.add(within(workspace,relative))
            if details.get('classic_job_path'):
                relative=details['classic_job_path']
                if not relative.startswith('work/classic/r'):raise ValueError('SNAPSHOT_CLASSIC_JOB_BOUNDARY')
                native_roots.add(within(workspace,relative))
            for native in native_roots:
                if not native.exists():continue
                for base,dirs,names in os.walk(native,followlinks=False):
                    dirs[:]=[name for name in dirs if name not in ('source_copy','retrieved_copy')]
                    for name in dirs:no_links(Path(base)/name)
                    for name in names:
                        path=no_links(Path(base)/name);add(relative_posix(path,workspace))
        rows=[];new=reused=0
        needed=sum(row['bytes'] for path,row in refs.values() if not _object(root,row['sha256']).exists())
        if shutil.disk_usage(root).free<needed+64*1024*1024:raise OSError('SNAPSHOT_DISK_RESERVE')
        for relative,(path,row) in sorted(refs.items()):
            created=_put(path,root,row['sha256'],row['bytes'])
            new+=int(created);reused+=int(not created);rows.append(row)
        # Metadata is cheap to recheck as a group; do not certify a changing config.
        for relative,pin in metadata.items():
            if digest(within(workspace,relative))!=pin:raise ValueError('SNAPSHOT_METADATA_CHANGED')
        manifest={'schema':'factory-workspace-snapshot-v1','snapshot_id':snapshot_id,
            'created_utc':datetime.now(timezone.utc).isoformat(),'jobs':len(jobs),'files':rows,
            'verification':'FULL_SHA256_INCLUDING_REUSED_CAS','native_auto_start':False,
            'excludes':['Windows and Siemens installation','program release','factory original project containers','unreferenced temporary files']}
        relative='manifests/'+snapshot_id+'.json';path=within(root,relative)
        atomic_json(path,manifest,immutable=True)
        pin=digest(path)
        return {'status':'SNAPSHOT_VERIFIED','manifest_path':relative,'manifest_sha256':pin,
            'destination':str(root),'files':len(rows),'jobs':len(jobs),'new_blobs':new,'reused_blobs':reused}


def create_workspace_snapshot(workspace,destination):
    with ExecutionLock(workspace),JobStore(workspace) as store:
        return create_snapshot_locked(store,destination)


def verify_workspace_snapshot(root,manifest_path,expected_sha256):
    root=no_links(root).resolve();path=within(root,manifest_path)
    if digest(path)!=expected_sha256:raise ValueError('SNAPSHOT_MANIFEST_PIN')
    doc=read_json(path,32*1024*1024)
    if doc.get('schema')!='factory-workspace-snapshot-v1':raise ValueError('SNAPSHOT_SCHEMA')
    rows=doc['files'];seen=set()
    for row in rows:
        within(root,row['path'])
        if row['path'] in seen:raise ValueError('SNAPSHOT_DUPLICATE_PATH')
        seen.add(row['path']);blob=_object(root,row['sha256'])
        if blob.stat().st_size!=row['bytes'] or digest(blob)!=row['sha256']:raise ValueError('SNAPSHOT_OBJECT_CHANGED')
    if 'state/jobs/queue.sqlite' not in seen:raise ValueError('SNAPSHOT_QUEUE_MISSING')
    return doc


def restore_workspace(root,manifest_path,expected_sha256,target):
    root=no_links(root).resolve();target=no_links(target).resolve()
    if target==root or target.is_relative_to(root) or root.is_relative_to(target):raise ValueError('RESTORE_OVERLAP')
    if target.exists() and (not target.is_dir() or any(target.iterdir())):raise ValueError('RESTORE_TARGET_NOT_EMPTY')
    doc=verify_workspace_snapshot(root,manifest_path,expected_sha256)
    target.parent.mkdir(parents=True,exist_ok=True)
    pending=Path(tempfile.mkdtemp(prefix='.restore_',dir=target.parent))
    try:
        for row in doc['files']:
            copy_verified(_object(root,row['sha256']),within(pending,row['path']),row['sha256'],row['bytes'])
        settings_path=within(pending,'config/settings.json')
        settings=read_json(settings_path) if settings_path.exists() else {'schema':'factory-settings-v1'}
        atomic_json(within(pending,'state/recovery/original_settings.json'),settings)
        settings['native_enabled']=False;settings['classic_enabled']=False;atomic_json(settings_path,settings)
        tia_profile=within(pending,'config/tia_v17.json')
        if tia_profile.is_file():
            tia_profile.replace(within(pending,'state/recovery/original_tia_v17.json'))
        from .recovery import reconcile_locked
        with JobStore(pending) as store:
            if store.db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('RESTORED_SQLITE_INVALID')
            interrupted=reconcile_locked(store)
            for row in store.list_jobs(100000):store.publish(row['job_id'])
        receipt={'status':'RESTORED_WITH_NATIVE_DISABLED','source_manifest_sha256':expected_sha256,
            'files':len(doc['files']),'jobs':doc['jobs'],'interrupted':len(interrupted),
            'mutations':['native_enabled=false','classic_enabled=false','active jobs reconciled','GUI status regenerated'],'auto_started':False}
        atomic_json(within(pending,'state/recovery/RESTORE_RECEIPT.json'),receipt)
        if target.exists():target.rmdir()
        pending.rename(target)
        return receipt
    finally:
        if pending.exists():shutil.rmtree(pending)
