"""Workspace-owned logical project UUIDs and explicit source relocation.

Equal bytes never merge projects or establish physical identity. Existing path
UUIDs are retained; NTFS file identity supports renames, and previous_path permits
an explicitly requested move/copy to a different volume without touching sources.
"""
import ntpath
from pathlib import Path
import threading
import uuid
from .files import atomic_json, read_json, source_path, within

_lock=threading.RLock()


def _key(path):
    return ntpath.normcase(ntpath.normpath(str(Path(path).absolute())))


def project_uuid(workspace, path, *, previous_path=None):
    """Return/register a UUID; rebind an old location only when explicitly supplied.

    Only config/source_identities.json is written. Original projects are read via
    stat, never modified. Conflicting explicit relocations fail before publication.
    """
    physical=source_path(path); key=_key(physical); stat=physical.stat()
    file_id=[stat.st_dev,stat.st_ino] if stat.st_ino else None
    with _lock:
        target=within(workspace,'config/source_identities.json')
        doc=read_json(target) if target.is_file() else {'schema':'factory-source-identities-v1','paths':{}}
        if doc.get('schema')!='factory-source-identities-v1' or not isinstance(doc.get('paths'),dict):
            raise ValueError('SOURCE_IDENTITIES_SCHEMA')
        paths=doc['paths']; current=paths.get(key)
        if previous_path is not None:
            previous=paths.get(_key(previous_path))
            if not previous:raise ValueError('SOURCE_RELOCATION_UNKNOWN_ORIGIN')
            if current and current['project_uuid']!=previous['project_uuid']:raise ValueError('SOURCE_RELOCATION_CONFLICT')
            identifier=previous['project_uuid']
        elif current:identifier=current['project_uuid']
        else:
            # A live hardlink in another container is a separate project. Infer
            # a rename only when the old location has actually disappeared.
            matches={row['project_uuid'] for old,row in paths.items()
                if file_id and row.get('file_id')==file_id and not Path(old).exists()}
            identifier=next(iter(matches)) if len(matches)==1 else str(uuid.uuid5(
                uuid.NAMESPACE_URL,('factory-classic-original:' if physical.suffix.lower()=='.s7p' else 'factory-exporter-local-project:')+key))
        row={'project_uuid':identifier,'file_id':file_id}
        if row!=current:
            paths[key]=row;atomic_json(target,doc)
        return identifier
