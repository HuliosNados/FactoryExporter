"""Append-only job backups with authenticated restore manifests."""
import hashlib
import os
import shutil
import tempfile
from pathlib import Path
from .files import within,no_links,atomic_json,read_json,digest,canonical


def copy_verified(source,target,pin,size):
    source=no_links(source);target=no_links(target)
    target.parent.mkdir(parents=True,exist_ok=True)
    before=source.stat();h=hashlib.sha256();count=0
    with source.open('rb') as src,target.open('xb') as dst:
        while True:
            chunk=src.read(min(1024*1024,size-count+1))
            if not chunk:break
            count+=len(chunk)
            if count>size:raise ValueError('BACKUP_SOURCE_SIZE_CHANGED')
            h.update(chunk);dst.write(chunk)
        dst.flush();os.fsync(dst.fileno())
    after=source.stat()
    if count!=size or h.hexdigest()!=pin or (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
        raise ValueError('BACKUP_SOURCE_CHANGED')


def verify_backup(path,expected_manifest_sha256):
    path=no_links(path);manifest=within(path,'MANIFEST.json')
    if digest(manifest)!=expected_manifest_sha256:raise ValueError('BACKUP_MANIFEST_PIN')
    doc=read_json(manifest,8*1024*1024)
    if doc.get('schema')!='factory-job-backup-v1':raise ValueError('BACKUP_SCHEMA')
    rows=doc['files'];names={r['path'] for r in rows}
    if len(names)!=len(rows):raise ValueError('BACKUP_DUPLICATE_MEMBER')
    actual={p.relative_to(path).as_posix() for p in path.rglob('*') if p.is_file()}
    if actual!=names|{'MANIFEST.json'}:raise ValueError('BACKUP_MEMBER_SET')
    for row in rows:
        f=within(path,row['path'])
        if f.stat().st_size!=row['bytes'] or digest(f)!=row['sha256']:raise ValueError('BACKUP_FILE_CHANGED')
    return doc


def backup_result(receipt,destination,*,workspace):
    root=no_links(workspace).resolve();destination=no_links(destination).resolve()
    if destination.is_relative_to(root):raise ValueError('BACKUP_MUST_BE_OUTSIDE_WORKSPACE')
    if (receipt.get('schema')!='factory-job-receipt-v2' or receipt.get('audit',{}).get('verified') is not True or
            receipt['audit'].get('kind')!=receipt.get('execution_kind') or
            receipt['result'].get('source_unchanged') is not True or receipt['result'].get('cleanup_proven') is not True):
        raise ValueError('BACKUP_REQUIRES_VERIFIED_RECEIPT')
    job=receipt['job_id'];identifier=receipt['request']['request_id']
    if job!=identifier:raise ValueError('RECEIPT_JOB_MISMATCH')
    from .contracts import uid
    uid(job)
    receipt_pin=hashlib.sha256(canonical(receipt)+b'\n').hexdigest()
    destination.mkdir(parents=True,exist_ok=True)
    target=within(destination,'job_'+job+'_'+receipt_pin[:16])
    files=[dict(row) for row in receipt['result']['files']]
    if len(files)>4096:raise ValueError('BACKUP_FILE_BOUND')
    if target.exists():
        manifest_pin=digest(target/'MANIFEST.json');doc=verify_backup(target,manifest_pin)
        if doc.get('receipt_sha256')!=receipt_pin:raise ValueError('BACKUP_RECEIPT_CONFLICT')
        return {'status':'VERIFIED','path':str(target),'manifest_sha256':manifest_pin,'files':len(doc['files']),'receipt_sha256':receipt_pin}
    needed=sum(row['bytes'] for row in files)+64*1024*1024
    if shutil.disk_usage(destination).free<needed:raise OSError('BACKUP_DISK_RESERVE')
    staging=Path(tempfile.mkdtemp(prefix='.pending_',dir=destination))
    try:
        rows=[]
        for row in files:
            source=within(root,row['path']);out=within(staging,row['path'])
            copy_verified(source,out,row['sha256'],row['bytes'])
            rows.append({k:row[k] for k in ('path','sha256','bytes')})
        rel='state/jobs/restored/'+job+'.receipt.json'
        proof=within(staging,rel);atomic_json(proof,receipt)
        rows.append({'path':rel,'sha256':digest(proof),'bytes':proof.stat().st_size})
        manifest={'schema':'factory-job-backup-v1','job_id':job,'receipt_sha256':receipt_pin,
            'execution_kind':receipt['execution_kind'],'native_verified':False,'files':rows,
            'scope':'VERIFIED_JOB_OUTPUTS_AND_RECEIPT_NOT_ENTIRE_VM_OR_ACTIVE_QUEUE'}
        atomic_json(staging/'MANIFEST.json',manifest)
        pin=digest(staging/'MANIFEST.json');verify_backup(staging,pin)
        staging.rename(target)
        return {'status':'VERIFIED','path':str(target),'manifest_sha256':pin,'files':len(rows),'receipt_sha256':receipt_pin}
    finally:
        if staging.exists():shutil.rmtree(staging)


def restore_backup(path,target,expected_manifest_sha256):
    path=no_links(path).resolve();target=no_links(target).resolve()
    if target.exists() and any(target.iterdir()):raise ValueError('RESTORE_TARGET_NOT_EMPTY')
    if target==path or target.is_relative_to(path) or path.is_relative_to(target):raise ValueError('RESTORE_OVERLAPS_BACKUP')
    doc=verify_backup(path,expected_manifest_sha256)
    target.mkdir(parents=True,exist_ok=True)
    for row in doc['files']:
        copy_verified(within(path,row['path']),within(target,row['path']),row['sha256'],row['bytes'])
    return {'status':'RESTORED_VERIFIED_FILES','files':len(doc['files']),
        'scope':doc['scope'],'native_enabled':False}


def backup_job(job_id,workspace,destination):
    from .lock import ExecutionLock
    from .store import JobStore
    with ExecutionLock(workspace),JobStore(workspace) as store:
        status=store.status(job_id)
        if not status['sealed']:raise ValueError('BACKUP_JOB_NOT_SEALED')
        ref=status['details']['receipt'];path=within(store.workspace,ref['path'])
        if digest(path)!=ref['sha256']:raise ValueError('RECEIPT_CHANGED')
        store.progress(job_id,backup_status='PENDING',backup_for_receipt_sha256=ref['sha256'],backup_receipt=None)
        try:
            result=backup_result(read_json(path),destination,workspace=store.workspace)
            store.progress(job_id,backup_status='VERIFIED',backup_receipt=result,backup_error=None)
            return result
        except Exception as error:
            store.progress(job_id,backup_status='FAILED',backup_error=str(error)[:512]);raise
