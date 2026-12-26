"""Verified copy relocation of an owned library; never deletes its source.

The new marker is written after all staged data is verified. No user setting or
source workspace is changed. Legacy bytes enter only through an explicit resolver.
"""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from .files import atomic_json, canonical, digest, no_links, publish_bytes, read_json, within
from .pack_catalog import Catalog, CatalogError, DATABASE, MARKER, _json, _name, _now, _uuid
from .pack_transfer import _path, _sha, _portable_files


class RelocationError(ValueError):pass
class RelocationCancelled(RelocationError):pass


def _check(cancel):
    if cancel is not None and cancel():raise RelocationCancelled('RELOCATION_CANCELLED')


def _emit(progress,stage,**details):
    if progress is not None:progress(stage=stage,**details)


def _hash_file(path,cancel=None):
    path=no_links(path);before=path.stat();hasher=hashlib.sha256()
    with path.open('rb') as stream:
        while True:
            _check(cancel);chunk=stream.read(1024*1024)
            if not chunk:break
            hasher.update(chunk)
    after=path.stat()
    if (before.st_size,before.st_mtime_ns,before.st_ctime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns,after.st_ino):
        raise RelocationError('RELOCATION_SOURCE_CHANGED_DURING_HASH')
    return hasher.hexdigest()


def _target(catalog,target):
    source=no_links(catalog.root).resolve();target=no_links(target).resolve()
    if target==source or target.is_relative_to(source) or source.is_relative_to(target):
        raise RelocationError('RELOCATION_SOURCE_TARGET_OVERLAP')
    _name(target.name)
    if not target.parent.is_dir():raise RelocationError('RELOCATION_TARGET_PARENT_MISSING')
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise RelocationError('RELOCATION_TARGET_NOT_EMPTY')
    return target


@contextmanager
def _index_registry(catalog):
    path=within(catalog.root,'Indexes/indexes.sqlite')
    if not path.exists():
        yield None;return
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory=sqlite3.Row;db.execute('BEGIN')
        owners=db.execute('SELECT library_id,schema_version FROM owner').fetchall()
        if len(owners)!=1 or tuple(owners[0])!=(catalog.library_id,1):raise RelocationError('RELOCATION_INDEX_OWNER')
        yield db


def _copy_file(source,target,pin,size,cancel=None,progress=None,**context):
    source=no_links(source);target=no_links(target);target.parent.mkdir(parents=True,exist_ok=True)
    before=source.stat();hasher=hashlib.sha256();count=0
    with source.open('rb') as input_file,target.open('xb') as output:
        while True:
            _check(cancel);chunk=input_file.read(1024*1024)
            if not chunk:break
            count+=len(chunk)
            if count>size:raise RelocationError('RELOCATION_SOURCE_SIZE_CHANGED')
            hasher.update(chunk);output.write(chunk)
            _emit(progress,'COPY',current_bytes=count,current_total_bytes=size,**context)
        output.flush();os.fsync(output.fileno())
    after=source.stat()
    if (count!=size or hasher.hexdigest()!=pin or
            (before.st_size,before.st_mtime_ns,before.st_ctime_ns,before.st_ino)!=
            (after.st_size,after.st_mtime_ns,after.st_ctime_ns,after.st_ino)):
        raise RelocationError('RELOCATION_SOURCE_CHANGED')


def _collect_impl(catalog,db,index_db,resolver,cancel,context):
    files={};materialized={};legacy=[];versions=[];documents=0;indexes=[]
    def add(relative,source,pin,size):
        _check(cancel);_path(relative);_sha(pin)
        if type(size) is not int or size<0:raise RelocationError('RELOCATION_SIZE_INVALID')
        source=no_links(source)
        if not source.is_file() or source.stat().st_size!=size or _hash_file(source,cancel)!=pin:
            raise RelocationError('RELOCATION_PINNED_SOURCE_CHANGED: '+str(source))
        key=relative.casefold()
        if key in files:
            prior=files[key]
            if prior['relative_path']!=relative or prior['sha256']!=pin or prior['bytes']!=size:
                raise RelocationError('RELOCATION_MANAGED_PATH_COLLISION')
        else:files[key]=dict(relative_path=relative,source=source,sha256=pin,bytes=size)
    for row in db.execute('SELECT * FROM versions ORDER BY version_id').fetchall():
        _check(cancel);version=Catalog._version(db,row);versions.append(version)
        vid=_uuid(version['version_id']);locator=version['locator'];metadata=version['metadata']
        project=db.execute('SELECT display_name FROM projects WHERE project_pack_id=?',(version['project_pack_id'],)).fetchone()
        context.update(version_id=vid,project_id=version['project_pack_id'],project_name=project[0] if project else version['project_pack_id'])
        receipt_ref=metadata.get('receipt_reference')
        if receipt_ref:
            expected='Catalog/Receipts/'+version['receipt_sha256']+'.json'
            if receipt_ref.get('path')!=expected or receipt_ref.get('sha256')!=version['receipt_sha256']:
                raise RelocationError('RELOCATION_RECEIPT_REFERENCE')
            source=within(catalog.root,expected);add(expected,source,receipt_ref['sha256'],source.stat().st_size)
        if locator.get('kind')=='portable_bundle':
            relative='RAW/versions/'+vid+'/MANIFEST.json'
            if locator.get('manifest_path')!=relative:raise RelocationError('RELOCATION_PORTABLE_MANIFEST_AREA')
            source=within(catalog.root,relative);add(relative,source,locator['manifest_sha256'],source.stat().st_size)
            manifest=read_json(source,64*1024**2)
            refs=_portable_files(catalog,version)
            if not refs:raise RelocationError('RELOCATION_EMPTY_PORTABLE_VERSION')
            for item,ref in zip(manifest['files'],refs):
                stored=_path(item['path']);logical=_path(item['relative_path'])
                if stored!='payload/'+logical:raise RelocationError('RELOCATION_PORTABLE_FILE_MAP')
                add('RAW/versions/'+vid+'/'+stored,ref['source'],ref['sha256'],ref['bytes'])
        elif locator.get('kind')=='workspace_legacy':
            if resolver is None:raise RelocationError('RELOCATION_LEGACY_RESOLVER_REQUIRED')
            refs=list(resolver(version));legacy.append(vid);local=[];seen=set();receipt_candidates=[]
            for ref in refs:
                logical=_path(ref['relative_path']);folded=logical.casefold()
                if folded in seen:raise RelocationError('RELOCATION_DUPLICATE_LEGACY_MEMBER')
                seen.add(folded);stored='payload/'+logical
                if not isinstance(ref.get('original_member'),str) or not ref['original_member']:
                    raise RelocationError('RELOCATION_ORIGINAL_MEMBER_REQUIRED')
                add('RAW/versions/'+vid+'/'+stored,ref['source'],ref['sha256'],ref['bytes'])
                local.append(dict(relative_path=logical,path=stored,sha256=ref['sha256'],bytes=ref['bytes'],original_member=ref['original_member']))
                if logical=='RECEIPT.json' and ref['sha256']==version['receipt_sha256']:receipt_candidates.append(ref)
            if not local or len(receipt_candidates)!=1:raise RelocationError('RELOCATION_MATCHING_RECEIPT_REQUIRED')
            receipt=receipt_candidates[0];receipt_doc=read_json(receipt['source'],64*1024**2)
            result=receipt_doc.get('result',{})
            expected={str(item['path']):(item['sha256'],item['bytes']) for item in result.get('raw_files',result.get('files',[]))}
            actual={item['original_member']:(item['sha256'],item['bytes']) for item in local if item['relative_path']!='RECEIPT.json'}
            if not expected or expected!=actual:raise RelocationError('RELOCATION_LEGACY_RECEIPT_MEMBER_MAP')
            relative_receipt='Catalog/Receipts/'+version['receipt_sha256']+'.json'
            add(relative_receipt,receipt['source'],version['receipt_sha256'],receipt['bytes'])
            materialized[vid]=dict(schema='factory-portable-raw-v1',version_id=vid,files=local)
        else:raise RelocationError('RELOCATION_VERSION_LOCATOR_UNSUPPORTED')
    context.clear()
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='doc_blobs'").fetchone():
        for blob in db.execute('SELECT * FROM doc_blobs'):
            pin=blob['sha256'];relative='Documents/objects/'+pin[:2]+'/'+pin+'.pdf'
            if blob['relative_path']!=relative:raise RelocationError('RELOCATION_DOCUMENT_AREA')
            add(relative,within(catalog.root,relative),pin,blob['size_bytes']);documents+=1
    if index_db is not None:
        for row in index_db.execute('SELECT index_id,manifest FROM snapshots'):
            index_id=_uuid(row['index_id']);manifest=json.loads(row['manifest']);relative='Indexes/'+index_id+'/index.sqlite'
            if (manifest.get('schema')!='factory-copilot-index-v1' or manifest.get('library_id')!=catalog.library_id
                    or manifest.get('index_id')!=index_id or manifest.get('relative_path')!=relative):
                raise RelocationError('RELOCATION_INDEX_MANIFEST')
            add(relative,within(catalog.root,relative),manifest['sha256'],manifest['bytes']);indexes.append(index_id)
    return dict(files=list(files.values()),materialized=materialized,legacy_version_ids=legacy,versions=versions,
                document_count=documents,index_ids=indexes)


def _collect(catalog,db,index_db,resolver,cancel=None):
    context={}
    try:return _collect_impl(catalog,db,index_db,resolver,cancel,context)
    except RelocationCancelled:raise
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error) as error:
        if context.get('version_id'):
            raise RelocationError('RELOCATION_VERSION_UNAVAILABLE | Проект «'+str(context['project_name'])+
                '» ['+context['project_id']+'], версия '+context['version_id']+': '+str(error)) from error
        raise


def prepare_relocation(catalog,target,resolver=None):
    catalog=catalog if isinstance(catalog,Catalog) else Catalog(catalog);target=_target(catalog,target)
    try:
        with catalog._connection() as db,_index_registry(catalog) as index_db:plan=_collect(catalog,db,index_db,resolver)
    except sqlite3.Error as error:raise RelocationError('RELOCATION_CATALOG_INVALID: '+str(error)) from error
    return dict(library_id=catalog.library_id,source_root=str(catalog.root),target_root=str(target),
                file_count=len(plan['files']),bytes=sum(ref['bytes'] for ref in plan['files']),
                legacy_version_ids=plan['legacy_version_ids'],version_count=len(plan['versions']),
                document_count=plan['document_count'],index_count=len(plan['index_ids']))


def _backup(source,target,cancel):
    target.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(target)) as copied:
        source.backup(copied,pages=128,progress=lambda *args:_check(cancel))


def relocate_library(catalog,target,resolver=None,cancel=None,progress=None):
    catalog=catalog if isinstance(catalog,Catalog) else Catalog(catalog);target=_target(catalog,target)
    _check(cancel);_emit(progress,'PREPARE',source_root=str(catalog.root),target_root=str(target))
    marker=within(catalog.root,MARKER).read_bytes()
    try:
        with catalog._connection() as db,_index_registry(catalog) as index_db:
            plan=_collect(catalog,db,index_db,resolver,cancel)
            with tempfile.TemporaryDirectory(prefix='.relocate-',dir=target.parent) as temporary:
                stage=no_links(temporary)
                if stage.resolve().parent!=target.parent.resolve():raise RelocationError('RELOCATION_STAGING_BOUNDARY')
                copied_db=within(stage,DATABASE);_backup(db,copied_db,cancel)
                if index_db is not None:_backup(index_db,within(stage,'Indexes/indexes.sqlite'),cancel)
                refs=plan['files'];total_bytes=sum(ref['bytes'] for ref in refs);complete_bytes=0
                for number,ref in enumerate(refs):
                    _check(cancel)
                    _copy_file(ref['source'],within(stage,ref['relative_path']),ref['sha256'],ref['bytes'],cancel,progress,
                               overall_done=number,overall_total=len(refs),copied_bytes=complete_bytes,total_bytes=total_bytes)
                    complete_bytes+=ref['bytes']
                with closing(sqlite3.connect(copied_db)) as target_db:
                    for vid,manifest in plan['materialized'].items():
                        _check(cancel);relative='RAW/versions/'+vid+'/MANIFEST.json';path=within(stage,relative)
                        atomic_json(path,manifest,immutable=True)
                        row=target_db.execute('SELECT metadata,receipt_sha256 FROM versions WHERE version_id=?',(vid,)).fetchone()
                        metadata=json.loads(row[0]);metadata['receipt_reference']=dict(path='Catalog/Receipts/'+row[1]+'.json',sha256=row[1])
                        target_db.execute('UPDATE versions SET locator=?,metadata=? WHERE version_id=?',
                          (_json(dict(kind='portable_bundle',manifest_path=relative,manifest_sha256=digest(path)),'LOCATOR'),_json(metadata,'METADATA',1024*1024),vid))
                    target_db.commit()
                    if target_db.execute('PRAGMA quick_check').fetchone()[0]!='ok' or target_db.execute('PRAGMA foreign_key_check').fetchone() is not None:
                        raise RelocationError('RELOCATION_COPIED_CATALOG_INVALID')
                _emit(progress,'VERIFY',overall_done=0,overall_total=len(refs),current_bytes=0,current_total_bytes=total_bytes)
                for number,ref in enumerate(refs):
                    _check(cancel);path=within(stage,ref['relative_path'])
                    if path.stat().st_size!=ref['bytes'] or _hash_file(path,cancel)!=ref['sha256']:
                        raise RelocationError('RELOCATION_COPIED_BYTES_CHANGED')
                # Marker last in the private staging root; the public target
                # becomes visible only through the final directory publication.
                publish_bytes(within(stage,MARKER),marker,immutable=True)
                verified=Catalog(stage)
                with verified._connection() as target_db,_index_registry(verified) as target_indexes:
                    _collect(verified,target_db,target_indexes,None,cancel)
                if plan['index_ids']:
                    from .pack_index import verify_index
                    for index_id in plan['index_ids']:_check(cancel);verify_index(verified,index_id)
                with verified._connection(True) as target_db:
                    Catalog._audit(target_db,'RELOCATE_LIBRARY_COPY',catalog.library_id,dict(source_root=str(catalog.root),legacy_versions=len(plan['materialized'])))
                _check(cancel);_emit(progress,'PUBLISH',overall_done=len(refs),overall_total=len(refs),current_bytes=total_bytes,current_total_bytes=total_bytes)
                _check(cancel);_target(catalog,target)
                existed=target.exists()
                if existed:target.rmdir() # Explicitly chosen, rechecked empty directory only.
                try:os.rename(stage,target)
                except BaseException:
                    if existed and not target.exists():target.mkdir()
                    raise
                return Catalog(target)
    except sqlite3.Error as error:raise RelocationError('RELOCATION_DATABASE_ERROR: '+str(error)) from error
