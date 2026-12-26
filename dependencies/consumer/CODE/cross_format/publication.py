"""Staging-only, no-overwrite publication; no AccessDenied retry or ACL changes.

The exclusive Windows handle serializes cooperating writers through crashes.
The persistent lock file is harmless: ownership is the OS handle, not existence.
"""
import contextlib,ctypes,json,os,sqlite3,time
from pathlib import Path
from .common import canonical,sha,load,safe

class PublicationError(ValueError):pass

@contextlib.contextmanager
def writer_lock(target):
    target=Path(target);lock=target.with_name(target.name+'.writer')
    if os.name!='nt':raise PublicationError('WINDOWS_LOCK_REQUIRED')
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.CreateFileW.argtypes=[ctypes.c_wchar_p,ctypes.c_uint32,ctypes.c_uint32,ctypes.c_void_p,ctypes.c_uint32,ctypes.c_uint32,ctypes.c_void_p];k.CreateFileW.restype=ctypes.c_void_p
    k.CloseHandle.argtypes=[ctypes.c_void_p]
    h=k.CreateFileW(str(lock),0x80000000|0x40000000,0,None,4,0x80,None)
    if h==ctypes.c_void_p(-1).value:raise PublicationError('WRITER_LOCKED:'+str(ctypes.get_last_error()))
    try:yield
    finally:k.CloseHandle(h)

def diagnostic(stage,target,error=None):
    def info(p):
        try:
            s=p.stat();return dict(exists=True,is_directory=p.is_dir(),size=s.st_size,attributes=getattr(s,'st_file_attributes',None),parent_writable=os.access(p.parent,os.W_OK),utf16_units=len(str(p).encode('utf-16-le'))//2)
        except FileNotFoundError:return dict(exists=False,parent_exists=p.parent.exists(),parent_writable=os.access(p.parent,os.W_OK))
    return dict(pid=os.getpid(),source=str(stage),destination=str(target),source_state=info(stage),destination_state=info(target),error=repr(error) if error else None,winerror=getattr(error,'winerror',None),errno=getattr(error,'errno',None),cause='ROOT_CAUSE_UNKNOWN' if error else None)

def validate(stage,seal):
    from . import SCHEMA,VERSION
    from .build import inventory
    if sha(stage/'CATALOG.json')!=seal:raise PublicationError('PUBLICATION_CATALOG_HASH')
    c=load(stage/'CATALOG.json')
    if c.get('schema')!=SCHEMA or c.get('consumer_version')!=VERSION or c.get('production_activation') is not False:raise PublicationError('PUBLICATION_SCHEMA')
    if load(stage/'COMMIT.json')!=dict(schema=SCHEMA,catalog_sha256=seal):raise PublicationError('PUBLICATION_COMMIT')
    if sha(stage/'view.sqlite')!=c['index_sha256']:raise PublicationError('PUBLICATION_INDEX_HASH')
    # Read-only connection closes BEFORE any directory rename.
    from .common import ro
    db=ro(stage/'view.sqlite')
    try:
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise PublicationError('PUBLICATION_INDEX_INTEGRITY')
    finally:db.close()
    for prefix,pins in c['backend_files'].items():
        if prefix not in ('step7','tia'):raise PublicationError('PUBLICATION_BACKEND')
        for relative in pins:safe(stage,prefix+'/'+relative)
        if inventory(stage/prefix)!=pins:raise PublicationError('PUBLICATION_SOURCE_HASH_OR_MEMBERSHIP')
    return c

def publish(stage,target,seal,fault=None):
    """Caller holds writer_lock across construction and this call.

    fault is an explicit test hook, never selected by environment/user CLI.
    A failure after rename means output may already be VALID; caller must inspect
    its sealed bytes, never remove/rewrite it or blindly retry.
    """
    stage=Path(stage);target=Path(target)
    log=target.with_name(target.name+'.publication.jsonl')
    def event(name,error=None):
        record=dict(event=name,**diagnostic(stage,target,error))
        with log.open('ab') as f:f.write(canonical(record)+b'\n');f.flush();os.fsync(f.fileno())
    try:
        if not stage.name.endswith('.pending') or target.name.endswith('.pending') or stage.parent!=target.parent:raise PublicationError('PUBLICATION_PATH_BOUNDARY')
        if target.exists():raise PublicationError('PUBLICATION_DESTINATION_EXISTS')
        validate(stage,seal);event('VALIDATED_HANDLES_CLOSED')
        if fault:fault('validated')
        for name in ('view.sqlite','CATALOG.json','COMMIT.json','JOURNAL.json'):
            with (stage/name).open('r+b') as f:f.flush();os.fsync(f.fileno())
        event('METADATA_FLUSHED_HANDLES_CLOSED')
        if fault:fault('before_rename')
        # Recheck after callbacks/flush; fail closed on corruption before commit.
        validate(stage,seal)
        if target.exists():raise PublicationError('PUBLICATION_DESTINATION_EXISTS')
        # os.rename is no-overwrite on Windows. No delete/replacement fallback.
        stage.rename(target)
        if fault:fault('after_rename')
        event('PUBLISHED')
    except BaseException as e:
        try:event('FAILED_OUTPUT_MAY_ALREADY_BE_SEALED' if target.exists() else 'FAILED_STAGE_RETAINED',e)
        except OSError:pass
        raise
