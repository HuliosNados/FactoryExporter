"""Verified opt-in TIA folder copies; original identity remains an external binding.

This module never starts Siemens or changes the original/identity registry. The
caller must independently authorize the original descriptor-to-asset binding.
"""
import hashlib
import json
import os
import shutil
import uuid
from datetime import datetime,timezone

from .contracts import sha,text,uid
from .files import atomic_json,canonical,digest,no_links,read_json,relative_posix,shared_read,within
from .lock import ExecutionLock

INDEX_SCHEMA='factory-tia-source-copies-v1'
PROOF_SCHEMA='factory-tia-source-copy-v1'
FIELDS=('copy_path','original_path','descriptor_id','asset_uuid','descriptor_sha256','container_manifest_sha256')
MAX_FILES=200000
PROOF_LIMIT=64*1024*1024


def _copy_target(workspace,target):
    allowed=within(workspace,'source-projects/TIA').resolve()
    target=no_links(target).resolve()
    if target==allowed or not target.is_relative_to(allowed):raise ValueError('TIA_COPY_TARGET_BOUNDARY')
    return within(allowed,relative_posix(target,allowed))


def _tree(folder):
    """Inspect each entry before descent, so reparse directories are never followed."""
    pending=[folder];directories=[];files=[]
    while pending:
        parent=pending.pop()
        with os.scandir(no_links(parent)) as entries:
            for entry in entries:
                path=no_links(entry.path)
                relative=relative_posix(path,folder)
                if path.is_dir():directories.append(relative);pending.append(path)
                elif path.is_file():files.append(relative)
                else:raise ValueError('TIA_COPY_SPECIAL_FILE')
                if len(files)+len(directories)>MAX_FILES:raise ValueError('TIA_COPY_FILE_BOUND')
    return sorted(directories),sorted(files)


def _snapshot(folder):
    directories,files=_tree(folder)
    result=[]
    for relative in files:
        path=within(folder,relative)
        before=path.stat();pin=digest(path);after=path.stat()
        if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
            raise ValueError('TIA_COPY_SOURCE_CHANGED')
        result.append(dict(path=relative,bytes=after.st_size,sha256=pin))
    return dict(directories=directories,files=result)


def _full_pin(manifest):return hashlib.sha256(canonical(manifest)).hexdigest()


def _load_index(workspace):
    path=within(workspace,'config/tia_source_copies.json')
    if not path.exists():return dict(schema=INDEX_SCHEMA,aliases=[])
    doc=read_json(path,16*1024*1024)
    if (not isinstance(doc,dict) or set(doc)!={'schema','aliases'} or doc['schema']!=INDEX_SCHEMA
            or not isinstance(doc['aliases'],list)):
        raise ValueError('TIA_COPY_INDEX_SCHEMA')
    return doc


def _read_proof(workspace,ref):
    if not isinstance(ref,dict) or set(ref)!={'path','sha256'}:raise ValueError('TIA_COPY_PROOF_REFERENCE')
    path=within(workspace,ref['path'])
    proof_root=within(workspace,'state/tia_source_copies').resolve()
    if not path.resolve().is_relative_to(proof_root):raise ValueError('TIA_COPY_PROOF_BOUNDARY')
    sha(ref['sha256'])
    with shared_read(path) as stream:data=stream.read(PROOF_LIMIT+1)
    if len(data)>PROOF_LIMIT or hashlib.sha256(data).hexdigest()!=ref['sha256']:
        raise ValueError('TIA_COPY_PROOF_CHANGED')
    proof=json.loads(data.decode('utf-8-sig'))
    if not isinstance(proof,dict):raise ValueError('TIA_COPY_PROOF_CONTEXT')
    return proof


def _validate_alias(workspace,alias):
    if not isinstance(alias,dict) or set(alias)!=set(FIELDS)|{'proof'}:
        raise ValueError('TIA_COPY_ALIAS_FIELDS')
    text(alias['descriptor_id']);uid(alias['asset_uuid'])
    sha(alias['descriptor_sha256']);sha(alias['container_manifest_sha256'])
    copy=no_links(alias['copy_path']).resolve();original=no_links(alias['original_path']).resolve()
    target=_copy_target(workspace,copy.parent)
    if (str(copy)!=alias['copy_path'] or str(original)!=alias['original_path']
            or copy.name!=original.name or copy.parent!=target or not copy.is_file()):
        raise ValueError('TIA_COPY_PROOF_CONTEXT')
    proof=_read_proof(workspace,alias['proof'])
    if (proof.get('schema')!=PROOF_SCHEMA or any(proof.get(key)!=alias[key] for key in FIELDS)
            or proof.get('verified') is not True):
        raise ValueError('TIA_COPY_PROOF_CONTEXT')
    manifest=proof.get('full_manifest')
    if (not isinstance(manifest,dict) or set(manifest)!={'files','directories'}
            or not isinstance(manifest['files'],list) or not isinstance(manifest['directories'],list)
            or len(manifest['files'])+len(manifest['directories'])>MAX_FILES
            or any(not isinstance(row,dict) or set(row)!={'path','bytes','sha256'} for row in manifest['files'])):
        raise ValueError('TIA_COPY_PROOF_MANIFEST')
    pin=_full_pin(manifest)
    if any(proof.get(key)!=pin for key in ('source_before_full_sha256','source_after_full_sha256','copy_full_sha256')):
        raise ValueError('TIA_COPY_PROOF_MANIFEST')
    descriptor=[row for row in manifest['files'] if row.get('path')==copy.name]
    if len(descriptor)!=1 or descriptor[0].get('sha256')!=alias['descriptor_sha256']:
        raise ValueError('TIA_COPY_PROOF_CONTEXT')
    if digest(copy)!=alias['descriptor_sha256']:raise ValueError('TIA_COPY_DESCRIPTOR_CHANGED')
    return dict(alias)


def verified_copy_aliases(workspace,*,strict=True):
    """Validate aliases/proof pins and current descriptors, without folder rehashes.

    Strict mode raises on a malformed, swapped or changed entry. strict=False
    skips invalid individual aliases, preserving other independently verified
    copies. A corrupt whole index still raises in either mode.
    """
    workspace=no_links(workspace).resolve()
    aliases=[];paths=set()
    for row in _load_index(workspace)['aliases']:
        try:
            verified=_validate_alias(workspace,row)
            key=verified['copy_path'].casefold()
            if key in paths:raise ValueError('TIA_COPY_ALIAS_DUPLICATE')
        except (ValueError,OSError,KeyError,TypeError):
            if strict:raise
            continue
        aliases.append(verified);paths.add(key)
    return aliases


def _remove_staging(workspace,staging):
    staging=no_links(staging).resolve();allowed=within(workspace,'work/tia-copy-staging').resolve()
    if staging==allowed or not staging.is_relative_to(allowed):raise ValueError('TIA_COPY_STAGING_BOUNDARY')
    if not staging.exists():return
    directories,files=_tree(staging)
    for relative in files:within(staging,relative).unlink()
    for relative in sorted(directories,key=lambda value:len(value.split('/')),reverse=True):
        within(staging,relative).rmdir()
    staging.rmdir()


def create_verified_source_copy(workspace,source,target,*,descriptor_id,asset_uuid):
    """Copy the descriptor's entire parent into a NEW target directory.

    Returns the alias only after a verified staging copy is atomically renamed,
    its immutable proof is stored, and the alias index is atomically appended.
    No original file, registry binding, queue entry or Siemens process is changed.
    """
    from .backup import copy_verified
    from .tia_v17 import direct_source_manifest
    text(descriptor_id);uid(asset_uuid)
    workspace=no_links(workspace).resolve();source=no_links(source).resolve()
    if (not source.is_file() or source.suffix.lower() not in ('.ap13','.ap14','.ap15','.ap15_1','.ap16','.ap17')
            or not no_links(source.parent/'System/PEData.plf').is_file()):
        raise ValueError('TIA_COPY_PROJECT_CONTAINER_REQUIRED')
    target=_copy_target(workspace,target)
    if (target.is_relative_to(source.parent) or source.parent.is_relative_to(target)
            or workspace.is_relative_to(source.parent)):
        raise ValueError('TIA_COPY_SOURCE_TARGET_OVERLAP')
    guard=ExecutionLock(workspace);guard.path=within(workspace,'state/tia_source_copies/creation.lock')
    with guard:
        if target.exists():raise ValueError('TIA_COPY_TARGET_EXISTS')
        index=_load_index(workspace)
        for row in index['aliases']:_validate_alias(workspace,row)
        if any(row['copy_path'].casefold()==str(target/source.name).casefold() for row in index['aliases']):
            raise ValueError('TIA_COPY_TARGET_ALREADY_REGISTERED')
        before=_snapshot(source.parent);direct_before=direct_source_manifest(source)
        container_pin=sha(direct_before['direct_source_sha256'])
        total_bytes=sum(row['bytes'] for row in before['files'])
        target.parent.mkdir(parents=True,exist_ok=True)
        if shutil.disk_usage(workspace).free<total_bytes+64*1024*1024:raise OSError('TIA_COPY_DISK_RESERVE')
        token=str(uuid.uuid4());staging=within(workspace,'work/tia-copy-staging/'+token)
        staging.mkdir(parents=True,exist_ok=False)
        try:
            for directory in before['directories']:within(staging,directory).mkdir(parents=True,exist_ok=True)
            for member in before['files']:
                copy_verified(within(source.parent,member['path']),within(staging,member['path']),member['sha256'],member['bytes'])
            after=_snapshot(source.parent)
            if before!=after:raise ValueError('TIA_COPY_SOURCE_CHANGED')
            copied=_snapshot(staging)
            if copied!=before:raise ValueError('TIA_COPY_MEMBER_SET_CHANGED')
            direct_after=direct_source_manifest(source)
            direct_copy=direct_source_manifest(staging/source.name)
            if direct_after.get('direct_source_sha256')!=container_pin:raise ValueError('TIA_COPY_SOURCE_CHANGED')
            if direct_copy.get('direct_source_sha256')!=container_pin:raise ValueError('TIA_COPY_CONTAINER_PIN_CHANGED')
            # Capture any source/copy changes during the canonical manifest pass,
            # including Portal sidecars deliberately excluded by that pin.
            if _snapshot(source.parent)!=before:raise ValueError('TIA_COPY_SOURCE_CHANGED')
            if _snapshot(staging)!=before:raise ValueError('TIA_COPY_MEMBER_SET_CHANGED')
            descriptor_pin=next(row['sha256'] for row in before['files'] if row['path']==source.name)
            alias=dict(copy_path=str(target/source.name),original_path=str(source),descriptor_id=descriptor_id,
                       asset_uuid=asset_uuid,descriptor_sha256=descriptor_pin,container_manifest_sha256=container_pin)
            full_pin=_full_pin(before)
            proof=dict(schema=PROOF_SCHEMA,verified=True,created_utc=datetime.now(timezone.utc).isoformat(),
                       **alias,full_manifest=before,source_before_full_sha256=full_pin,
                       source_after_full_sha256=full_pin,copy_full_sha256=full_pin)
            proof_relative='state/tia_source_copies/'+token+'.json';proof_path=within(workspace,proof_relative)
            atomic_json(proof_path,proof,immutable=True)
            alias['proof']=dict(path=proof_relative,sha256=digest(proof_path))
            # Both paths stay inside the checked workspace. On Windows rename
            # refuses an existing destination; the per-workspace guard serializes
            # creators, and this final check also catches external target creation.
            staging=no_links(staging).resolve();target=_copy_target(workspace,target)
            if target.exists():raise ValueError('TIA_COPY_TARGET_EXISTS')
            os.rename(staging,target)
            index['aliases'].append(alias)
            atomic_json(within(workspace,'config/tia_source_copies.json'),index)
            return alias
        finally:
            if staging.exists():_remove_staging(workspace,staging)
