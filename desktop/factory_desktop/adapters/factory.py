"""Independent read-only adapter for reviewed discovery and the pinned CF1 release.

No native exporter module is imported. RAW is resolved only through sealed indices;
no project tree or RAW tree is walked. Complete GUI snapshots are published atomically.
"""
from contextlib import contextmanager
import copy
import csv
import hashlib
import io
import json
import ntpath
from pathlib import Path, PurePosixPath
import sqlite3
from urllib.parse import quote
import stat
import threading

from factory_desktop.models.contracts import empty_snapshot, project_record, raw_record, utc_now
from factory_desktop.services.statistics import compute_statistics

TRUSTED_CATALOG_SHA256 = None
DESCRIPTOR_SHA256 = None
MAX_METADATA_BYTES = 64 * 1024 * 1024
_validated = {}
_validation_lock = threading.RLock()


class SnapshotError(ValueError):
    """The candidate read cannot replace a previously displayed snapshot."""


def _signature(path):
    info = Path(path).stat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def stable_read_bytes(path, max_bytes=MAX_METADATA_BYTES):
    path = Path(path)
    before = _signature(path)
    if before[2] > max_bytes:
        raise SnapshotError(f'METADATA_LIMIT: {path}')
    data = path.read_bytes()
    if before != _signature(path) or len(data) != before[2]:
        raise SnapshotError(f'UNSTABLE_READ: {path}')
    return data


def _json(path):
    try:
        return json.loads(stable_read_bytes(path).decode('utf-8-sig'))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise SnapshotError(f'INVALID_METADATA: {path}: {error}') from error


def _csv(path, expected):
    data = stable_read_bytes(path)
    if expected and hashlib.sha256(data).hexdigest() != expected:
        raise SnapshotError(f'METADATA_SHA_MISMATCH: {path}')
    return list(csv.DictReader(io.StringIO(data.decode('utf-8-sig'))))


def _within(root, relative):
    """Reject escaping paths and Windows reparse indirection before any read."""
    root = Path(root).absolute()
    relative = str(relative).replace('\\', '/')
    parts = PurePosixPath(relative).parts
    if not parts or relative.startswith('/') or any(p in ('..', '.') or ':' in p for p in parts):
        raise SnapshotError('UNSAFE_MEMBER_PATH')
    target = root.joinpath(*parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise SnapshotError('PATH_OUTSIDE_PINNED_ROOT')
    for candidate in [root, *[root.joinpath(*parts[:i]) for i in range(1, len(parts)+1)]]:
        if candidate.exists():
            info = candidate.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise SnapshotError(f'REPARSE_POINT: {candidate}')
    return target


def _verify_file(path, expected, audit=False):
    path = Path(path)
    before = _signature(path)
    key = (str(path), expected)
    with _validation_lock:
        if not audit and _validated.get(key) == before:
            return before
        with path.open('rb') as stream:
            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        if before != _signature(path):
            raise SnapshotError(f'UNSTABLE_READ: {path}')
        if not expected or actual != expected:
            raise SnapshotError(f'SHA_MISMATCH: {path}')
        _validated[key] = before
    return before


@contextmanager
def readonly_connection(path):
    path = Path(path)
    if not path.is_file():
        raise SnapshotError(f'MISSING_INDEX: {path}')
    con = sqlite3.connect('file:' + quote(str(path.absolute()), safe='/:') + '?mode=ro', uri=True, timeout=2)
    con.row_factory = sqlite3.Row
    try:
        con.execute('PRAGMA query_only=ON')
        con.execute('BEGIN')
        yield con
    finally:
        con.rollback()
        con.close()


def _workspace(path):
    root = Path(path).absolute()
    if root.name.upper() == 'FACTORY_EXPORTER_DESKTOP':
        root = root.parent
    return root


def _path_key(path):
    return ntpath.normcase(ntpath.normpath(str(path)))


def _version(row):
    kind = row.get('ProjectType', '')
    if kind.startswith('TIA_'):
        return kind.split('_V', 1)[-1].replace('_', '.') if '_V' in kind else ''
    return ''


def _bulk_available(root):
    """Historical imports may be located anywhere inside the chosen workspace."""
    from factory_desktop.adapters.bulk1 import configured_root
    return configured_root(root).is_dir()


def _compact_coverage(value):
    return {k: copy.deepcopy(v) for k, v in value.items() if k != 'native'}


def _load_context(workspace, trusted_catalog_sha256, descriptor_sha256, audit):
    root = _workspace(workspace)
    from coordinator.files import read_json,within
    config=within(root,'config/settings.json')
    options=read_json(config).get('legacy_imports',{}).get('cf1',{}) if config.is_file() else {}
    release = _within(root, options.get('release','CF1/release12'))
    pins = {}
    def pin(path, sha):
        pins[Path(path)] = _verify_file(path, sha, audit)
    catalog_path = _within(release, 'CATALOG.json')
    if trusted_catalog_sha256 is None:
        trusted_catalog_sha256=options.get('catalog_sha256') or _json(_within(release,'COMMIT.json'))['catalog_sha256']
    pin(catalog_path, trusted_catalog_sha256)
    catalog = _json(catalog_path)
    if catalog.get('schema') != 'cross-format-consumer-v1' or catalog.get('consumer_version') != '0.2.0-staging1':
        raise SnapshotError('UNSUPPORTED_RELEASE_SCHEMA')
    commit_path = _within(release, 'COMMIT.json')
    pins[commit_path] = _signature(commit_path)
    commit = _json(commit_path)
    if commit.get('catalog_sha256') != trusted_catalog_sha256 or commit.get('schema') != catalog['schema']:
        raise SnapshotError('UNCOMMITTED_RELEASE')
    view = _within(release, 'view.sqlite')
    pin(view, catalog.get('index_sha256'))
    descriptor_path = _within(root,options.get('descriptors','Factory_Physical_Discovery_093/PROJECTS.csv'))
    if descriptor_sha256 is None:
        descriptor_sha256=options.get('descriptor_sha256') or hashlib.sha256(stable_read_bytes(descriptor_path)).hexdigest()
    pin(descriptor_path, descriptor_sha256)
    descriptors = _csv(descriptor_path, descriptor_sha256)
    registry_path = _within(release, 'tia/provenance/registry.csv')
    bindings_path = _within(release, 'tia/provenance/bindings.csv')
    pin(registry_path, catalog['reviewed_hashes']['registry'])
    pin(bindings_path, catalog['reviewed_hashes']['bindings'])
    registry = _csv(registry_path, catalog['reviewed_hashes']['registry'])
    bindings = _csv(bindings_path, catalog['reviewed_hashes']['bindings'])
    registry_by_uuid = {r['AssetUuid']: r for r in registry}
    reviewed = {}
    for row in bindings:
        key = (row['ProjectKey'], _path_key(row['ProjectPath']))
        if row.get('BindingStatus') != 'REVIEWED' or row.get('AssetUuid') not in registry_by_uuid:
            continue
        if key in reviewed and reviewed[key]['AssetUuid'] != row['AssetUuid']:
            raise SnapshotError('AMBIGUOUS_REVIEWED_BINDING')
        reviewed[key] = row
    seen = set()
    for asset in catalog['assets']:
        if asset['asset_uuid'] in seen:
            raise SnapshotError('DUPLICATE_ASSET_UUID')
        seen.add(asset['asset_uuid'])
        for project in asset['projects']:
            binding = reviewed.get((project['project_key'], _path_key(project['project_path'])))
            if not binding or binding['AssetUuid'] != asset['asset_uuid']:
                raise SnapshotError('ACCEPTED_PROJECT_OUTSIDE_REVIEWED_SCOPE')
        for name in ['manifest.json', 'index.sqlite']:
            relative = f"{asset['asset_uuid']}/revisions/{asset['revision']}/{name}"
            info = catalog['backend_files'][asset['root']].get(relative)
            if not info:
                raise SnapshotError(f'MISSING_BACKEND_PIN: {relative}')
            pin(_within(release / asset['root'], relative), info['sha256'])
    if any(_signature(path) != signature for path, signature in pins.items()):
        raise SnapshotError('SNAPSHOT_CHANGED_DURING_READ')
    catalog['_import_context']={'catalog_sha256':trusted_catalog_sha256,'descriptor_sha256':descriptor_sha256,'descriptor_path':str(descriptor_path)}
    return root, release, catalog, descriptors, registry_by_uuid, reviewed, pins


def _assert_stable(pins):
    if any(_signature(path) != signature for path, signature in pins.items()):
        raise SnapshotError('SNAPSHOT_CHANGED_DURING_READ')


def load_snapshot(workspace, *, trusted_catalog_sha256=TRUSTED_CATALOG_SHA256,
                  descriptor_sha256=DESCRIPTOR_SHA256, previous=None, audit=False):
    try:
        return _load_snapshot(workspace, trusted_catalog_sha256, descriptor_sha256, audit)
    except (SnapshotError, OSError, sqlite3.Error, KeyError, ValueError) as error:
        if previous is None:
            if isinstance(error, SnapshotError):
                raise
            raise SnapshotError(str(error)) from error
        retained = copy.deepcopy(previous)
        retained['stale'] = True
        retained.setdefault('errors', []).append(dict(code='SNAPSHOT_REJECTED', message=str(error), timestamp=utc_now()))
        retained['statistics'] = compute_statistics(retained)
        return retained


def _load_snapshot(workspace, seal, descriptor_sha, audit):
    root, release, catalog, descriptors, registry, reviewed, pins = _load_context(workspace, seal, descriptor_sha, audit)
    imported=catalog['_import_context'];seal=imported['catalog_sha256'];descriptor_sha=imported['descriptor_sha256']
    snapshot = empty_snapshot()
    snapshot['engineering_summary'] = {'xml_structural_nodes':0, 'native_object_status':{}}
    projects = {}
    base_evidence = [dict(kind='catalog', path=str(release/'CATALOG.json'), sha256=hashlib.sha256(stable_read_bytes(release/'CATALOG.json')).hexdigest(), status='VERIFIED'),
                     dict(kind='reviewed_bindings', path=str(release/'tia/provenance/bindings.csv'), sha256=catalog['reviewed_hashes']['bindings'], status='VERIFIED'),
                     dict(kind='reviewed_registry', path=str(release/'tia/provenance/registry.csv'), sha256=catalog['reviewed_hashes']['registry'], status='VERIFIED')]
    for row in descriptors:
        project_id = row['ProjectKey']
        if project_id in projects:
            raise SnapshotError('DUPLICATE_PROJECT_DESCRIPTOR')
        binding = reviewed.get((project_id, _path_key(row['ProjectPath'])))
        asset_uuid = binding['AssetUuid'] if binding else ''
        asset_row = registry.get(asset_uuid, {})
        try:
            source_stat = Path(row['ProjectPath']).stat()
            source_state = 'AVAILABLE_NOT_HASHED'
            source_stat_info = dict(size=source_stat.st_size, mtime_ns=source_stat.st_mtime_ns)
        except FileNotFoundError:
            source_state, source_stat_info = 'MISSING', {}
        except OSError as error:
            source_state, source_stat_info = 'UNAVAILABLE', {'error':str(error)}
        projects[project_id] = project_record(id=project_id, name=row.get('ProjectName', project_id),
            path=row['ProjectPath'], format=row.get('ProjectType', ''), version=_version(row),
            machine=asset_row.get('DisplayName', 'UNKNOWN'), asset_uuid=asset_uuid,
            identity_status='REVIEWED' if binding else 'UNKNOWN', container_id=project_id,
            evidence=copy.deepcopy(base_evidence[1:]) if binding else [],
            metadata={'descriptor':row, 'authoritative':bool(binding), 'descriptor_verified':True, 'descriptor_snapshot_sha256':descriptor_sha,
                      'binding':binding or {}, 'registry':asset_row, 'accepted':False, 'object_count':0,
                      'source_release':'CF1', 'source_state':source_state, 'current_source_stat':source_stat_info,
                      'current_source_hash_state':'NOT_CHECKED'})
    with readonly_connection(release/'view.sqlite') as con:
        counts = {r['project']:r['n'] for r in con.execute('SELECT project,COUNT(*) n FROM objects GROUP BY project')}
        contexts = {}
        for row in con.execute("SELECT raw_id,project,owner,software,occurrence,MIN(object_id) object_id,COUNT(*) object_count FROM objects WHERE raw_id IS NOT NULL AND raw_id<>'' GROUP BY raw_id,project,owner,software,occurrence"):
            contexts.setdefault((row['project'],row['raw_id']),[]).append(dict(row))
    for asset in catalog['assets']:
        revision_root = release/asset['root']/asset['asset_uuid']/'revisions'/asset['revision']
        manifest_path = revision_root/'manifest.json'
        manifest_sha = catalog['backend_files'][asset['root']][manifest_path.relative_to(release/asset['root']).as_posix()]['sha256']
        occurrences = {r['occurrence_id']:r for r in asset.get('occurrences', [])}
        descriptor_evidence = {}
        for occ in occurrences.values():
            original = occ.get('data_json',{}).get('descriptor',{})
            descriptor_evidence[occ['occurrence_id']] = original
        owners = []
        for owner in asset.get('controllers',[]):
            normalized = {k:v for k,v in owner.items() if k!='data_json'}
            normalized.update(json.loads(owner.get('data_json','{}')))
            normalized.setdefault('name',owner.get('display_name') or owner.get('cpu_name') or '')
            owners.append(normalized)
        owner_names = {o.get('native_owner_id') or o.get('component_id'):o.get('name','') for o in owners}
        for p in asset['projects']:
            project = projects.get(p['project_key'])
            if not project:
                raise SnapshotError('ACCEPTED_DESCRIPTOR_MISSING')
            if _path_key(project['path']) != _path_key(p['project_path']):
                raise SnapshotError('ACCEPTED_DESCRIPTOR_PATH_MISMATCH')
            project_occurrences = [o for o in occurrences.values() if o['project_key']==project['id']]
            primary = project_occurrences[0] if project_occurrences else {}
            descriptor = descriptor_evidence.get(primary.get('occurrence_id'),{})
            project.update(source_hash=descriptor.get('sha256',''), source_manifest=primary.get('envelope_sha',manifest_sha),
                container_id=descriptor.get('descriptor_id', project['id']), status='PARTIAL',
                coverage=_compact_coverage(asset.get('coverage',{})),
                owners=copy.deepcopy(owners),
                hmi=[copy.deepcopy(o) for o in owners if '.Hmi.' in o.get('native_type','')],
                plc=copy.deepcopy(asset.get('software_instances',[])))
            project['metadata'].update(accepted=True, object_count=counts.get(project['id'],0),
                engineering_format=asset['engineering_format'], catalog_sha256=seal, revision=asset['revision'],
                manifest_path=str(manifest_path), manifest_sha256=manifest_sha, manifest_state='committed',
                evidence_status='verified', native_descriptor=descriptor,
                occurrences=[{k:v for k,v in o.items() if k!='data_json'} for o in project_occurrences])
            project['evidence'] = copy.deepcopy(base_evidence)+[dict(kind='manifest',path=str(manifest_path),sha256=manifest_sha,status='VERIFIED')]
        with readonly_connection(revision_root/'index.sqlite') as con:
            sources = [dict(r) for r in con.execute('SELECT * FROM sources')]
            references = {r['ref_id']:dict(r) for r in con.execute('SELECT * FROM raw_references')} if asset['root']=='tia' else {}
            block_metadata = {}
            if asset['root']=='tia':
                for row in con.execute('SELECT ref_id,name,block_type,language FROM plc_blocks'):
                    block_metadata.setdefault(row['ref_id'],[]).append(dict(row))
                snapshot['engineering_summary']['xml_structural_nodes'] += con.execute('SELECT COUNT(*) FROM xml_nodes').fetchone()[0]
                for status,count in con.execute("SELECT json_extract(data_json,'$.status'),COUNT(*) FROM native_objects GROUP BY json_extract(data_json,'$.status')"):
                    totals=snapshot['engineering_summary']['native_object_status']
                    totals[status or 'UNKNOWN']=totals.get(status or 'UNKNOWN',0)+count
                for row in con.execute("SELECT data_json FROM native_objects WHERE json_extract(data_json,'$.status')='EXPORT_FAILED'"):
                    failure=json.loads(row['data_json'])
                    snapshot['errors'].append(dict(code='NATIVE_EXPORT_FAILED',source='CF1',
                        project_id=failure['project_key'],object_id=failure['object_id'],
                        owner=failure.get('native_owner_id') or '',name=failure.get('name',''),
                        message='Принятый native-снимок сообщает EXPORT_FAILED; подробная причина UNKNOWN',
                        reason='UNKNOWN',evidence=dict(manifest_path=str(manifest_path),manifest_sha256=manifest_sha),metadata=failure))
        for source in sources:
            project = projects[source['project_key']]
            source_id = source['source_key']
            reference = references.get(source.get('ref_id'),{})
            reference_data = json.loads(reference.get('data_json','{}'))
            raw_contexts = contexts.get((source['project_key'],source_id), [])
            if not raw_contexts:
                raw_contexts=[dict(owner=reference.get('native_owner_id',''),software=reference.get('native_software_id',''),
                    occurrence=source.get('occurrence_id',source['project_key']),object_id=reference.get('object_id',''),object_count=0)]
            locator = source['object_locator']
            raw_path = _within(release/asset['root'],locator)
            raw_pin = catalog['backend_files'][asset['root']].get(locator)
            if not raw_pin or raw_pin['sha256']!=source['sha256'] or raw_pin['size']!=source['bytes']:
                raise SnapshotError('RAW_LOCATOR_NOT_IN_PINNED_MEMBERSHIP')
            for context in raw_contexts:
                occurrence = context.get('occurrence') or source.get('occurrence_id') or source['project_key']
                occ = occurrences.get(occurrence,{})
                descriptor = descriptor_evidence.get(occurrence,{})
                native_owner = reference.get('native_owner_id') or context.get('owner') or ''
                native_software = reference.get('native_software_id') or context.get('software') or ''
                identity = '\0'.join([asset['root'],asset['asset_uuid'],source_id,occurrence,native_owner,native_software])
                name = source.get('relative_path') or reference_data.get('origin',{}).get('native_relative_path') or source_id
                blocks = block_metadata.get(reference.get('ref_id'),[])
                languages = {b['language'] for b in blocks if b.get('language')}
                language = next(iter(languages)) if len(languages)==1 else ('AWL' if str(name).lower().endswith('.awl') else '')
                metadata = dict(source_release='CF1',engineering_objects=blocks,evidence_class=reference_data.get('evidence_class','ACCEPTED_LEGACY_SOURCE'),source_key=source_id, raw_reference_id=reference.get('ref_id',''),
                    native_owner_id=native_owner,native_software_id=native_software,native_object_id=reference.get('object_id',''),
                    object_id=context.get('object_id',''), object_count=context.get('object_count',0),
                    original_locator=source.get('original_locator',''), object_locator=locator,
                    raw_manifest_state='sealed',manifest_state='committed',evidence_status='verified',
                    manifest_path=str(manifest_path),manifest_sha256=manifest_sha,catalog_sha256=seal,
                    provenance_scope='EXACT_ACCEPTED_BYTES_AND_REVIEWED_OCCURRENCE',
                    engineering_coverage_complete=False, raw_exists=raw_path.is_file(),raw_reference=reference_data)
                snapshot['raws'].append(raw_record(id='raw_'+hashlib.sha256(identity.encode()).hexdigest(),
                    project_id=project['id'],name=name,owner=native_owner,device=owner_names.get(native_owner) or native_owner,language=language,
                    type=Path(name).suffix.lstrip('.').upper() or reference.get('media_type','SOURCE'),
                    format=asset['engineering_format'],version=project['version'],path=str(raw_path),size=source['bytes'],
                    sha256=source['sha256'],trust='ACCEPTED_SEALED',source_hash=descriptor.get('sha256',''),
                    source_manifest=occ.get('envelope_sha',manifest_sha),container_id=descriptor.get('descriptor_id',project['id']),
                    occurrence_id=occurrence,asset_uuid=asset['asset_uuid'],evidence=copy.deepcopy(project['evidence']),metadata=metadata))
    snapshot['projects'] = list(projects.values())
    snapshot['sources'] = [dict(name='Reviewed discovery',path=imported['descriptor_path'],sha256=descriptor_sha,status='PINNED'),
        dict(name='Импорт библиотеки CF1',path=str(release),sha256=seal,status='SEALED_COMMITTED',production_activation=False)]
    snapshot['warnings']=['Покрытие инженерных данных частичное; отсутствие записи не доказывает отсутствие объекта.',
        'Индексы проверены при открытии; байты RAW и текущий исходник проверяются только по отдельному запросу.']
    if _bulk_available(root):
        from factory_desktop.adapters.bulk1 import load_bulk1
        supplement=load_bulk1(root)
        if any(e.get('code')=='BULK1_METADATA_UNAVAILABLE' for e in supplement.get('errors',[])):
            raise SnapshotError('BULK1_ACCEPTED_METADATA_REJECTED: '+str(supplement['errors'][0].get('message','')))
        _merge_supplement(snapshot,supplement)
        for project in snapshot['projects']:
            if project.get('identity_status')=='REVIEWED' and project.get('asset_uuid') in registry:
                project['machine']=registry[project['asset_uuid']].get('DisplayName','UNKNOWN')
    _assert_stable(pins)
    _decorate_snapshot(snapshot)
    snapshot['statistics']=compute_statistics(snapshot)
    return snapshot


def load_project_objects(project_id, workspace, *, limit=1000, offset=0,
                         trusted_catalog_sha256=TRUSTED_CATALOG_SHA256,descriptor_sha256=DESCRIPTOR_SHA256):
    """Bounded CF1 page plus exact direct-origin Bulk1 objects; no guessed inventory."""
    if not isinstance(limit,int) or not 1<=limit<=5000 or not isinstance(offset,int) or offset<0:
        raise ValueError('INVALID_PAGE_BOUNDS')
    root,release,_,descriptors,_,_,pins=_load_context(workspace,trusted_catalog_sha256,descriptor_sha256,False)
    descriptor=next((r for r in descriptors if r['ProjectKey']==project_id),None)
    with readonly_connection(release/'view.sqlite') as con:
        core_count=con.execute('SELECT COUNT(*) FROM objects WHERE project=?',(project_id,)).fetchone()[0]
        rows=con.execute('SELECT object_id,asset_uuid,format,owner,software,occurrence,project,name,kind,number,raw_id,data FROM objects WHERE project=? ORDER BY object_id LIMIT ? OFFSET ?', (project_id,limit,offset)).fetchall()
    result=[dict(id=r['object_id'],object_id=r['object_id'],asset_uuid=r['asset_uuid'],format=r['format'],
        owner=r['owner'] or '',software_id=r['software'] or '',occurrence_id=r['occurrence'],project_id=r['project'],
        name=r['name'],type=r['kind'],number=r['number'],raw_id=r['raw_id'],metadata=json.loads(r['data'])) for r in rows]
    admitted_bulk_project=False
    if len(result)<limit and _bulk_available(root):
        from factory_desktop.adapters.bulk1 import load_bulk1
        supplement=load_bulk1(root)
        if any(e.get('code')=='BULK1_METADATA_UNAVAILABLE' for e in supplement.get('errors',[])):
            raise SnapshotError('BULK1_ACCEPTED_METADATA_REJECTED')
        matching=[]
        for candidate in supplement.get('projects',[]):
            if candidate['id']==project_id or (descriptor and _path_key(candidate.get('path',''))==_path_key(descriptor['ProjectPath'])):
                matching.append(candidate['id'])
        admitted_bulk_project=bool(matching)
        native_objects={}
        for raw in supplement.get('raws',[]):
            if raw.get('project_id') not in matching or raw.get('trust')!='ACCEPTED_SEALED':
                continue
            meta=raw.get('metadata',{})
            native_id=meta.get('object_id')
            if not native_id:
                continue
            identity=(raw.get('occurrence_id'),raw.get('owner'),meta.get('program_instance_id'),native_id)
            if identity not in native_objects:
                native_objects[identity]=dict(id=native_id,object_id=native_id,asset_uuid=raw.get('asset_uuid',''),
                    format=raw.get('format',''),owner=raw.get('owner',''),software_id=meta.get('program_instance_id',''),
                    occurrence_id=raw.get('occurrence_id',''),project_id=project_id,name=raw.get('name',''),
                    type=raw.get('type',''),number='',raw_id=raw['id'],
                    metadata={'source_release':meta.get('source_release'),'native_path':meta.get('native_path',''),
                        'raw_reference_ids':[raw['id']],'scope':'PROVEN_DIRECT_ORIGIN_OBJECT_ONLY'})
            else:
                native_objects[identity]['metadata']['raw_reference_ids'].append(raw['id'])
        ordered=[native_objects[key] for key in sorted(native_objects,key=lambda key:tuple(str(v or '') for v in key))]
        bulk_offset=max(0,offset-core_count)
        result.extend(ordered[bulk_offset:bulk_offset+limit-len(result)])
    if not descriptor and not admitted_bulk_project:
        raise SnapshotError('UNKNOWN_PROJECT_DESCRIPTOR')
    _assert_stable(pins)
    return result


def _merge_supplement(snapshot, supplement):
    """Merge display records by exact source path, retaining every release proof."""
    by_path = {}
    by_id = {p['id']:p for p in snapshot['projects']}
    for project in snapshot['projects']:
        if project.get('path'):
            by_path.setdefault(_path_key(project['path']),[]).append(project)
    remap = {}
    for secondary in supplement.get('projects',[]):
        candidates=by_path.get(_path_key(secondary.get('path','')),[]) if secondary.get('path') else []
        if len(candidates)==1:
            primary=candidates[0]
            remap[secondary['id']]=primary['id']
            saved=copy.deepcopy(secondary)
            saved['id']=primary['id']
            saved.setdefault('metadata',{})['original_project_id']=secondary['id']
            saved['metadata'].pop('accepted_snapshots',None)
            saved_metadata=saved['metadata']
            for occurrence in saved_metadata.get('occurrences',[]):
                if occurrence.get('project_key')==secondary['id']:
                    occurrence['original_project_key']=occurrence['project_key']
                    occurrence['project_key']=primary['id']
            saved_metadata.setdefault('object_count',saved_metadata.get('indexed_object_count',0))
            primary_metadata=primary.setdefault('metadata',{})
            snapshots=primary_metadata.setdefault('accepted_snapshots',[])
            snapshots.append(saved)
            if not primary_metadata.get('accepted') and saved['metadata'].get('accepted'):
                original_id=primary['id']
                discovery_metadata={k:v for k,v in primary_metadata.items() if k not in ['accepted_snapshots','accepted','source_release']}
                previous_snapshots=snapshots
                primary.update(copy.deepcopy(saved))
                primary['id']=original_id
                primary['metadata']={**discovery_metadata,**saved['metadata'],'accepted_snapshots':previous_snapshots}
        else:
            if secondary['id'] in by_id:
                raise SnapshotError('SUPPLEMENT_PROJECT_ID_PATH_CONFLICT')
            added=copy.deepcopy(secondary)
            added.setdefault('metadata',{}).setdefault('object_count',added.get('metadata',{}).get('indexed_object_count',0))
            snapshot['projects'].append(added)
            by_id[added['id']]=added
            remap[added['id']]=added['id']
    existing_raw_ids={r['id'] for r in snapshot['raws']}
    for original in supplement.get('raws',[]):
        if original['id'] in existing_raw_ids:
            raise SnapshotError('SUPPLEMENT_RAW_ID_CONFLICT')
        raw=copy.deepcopy(original)
        original_project_id=raw.get('project_id','')
        raw['project_id']=remap.get(original_project_id,original_project_id)
        raw.setdefault('metadata',{})['original_project_id']=original_project_id
        snapshot['raws'].append(raw)
        existing_raw_ids.add(raw['id'])
    for original in supplement.get('errors',[]):
        error=copy.deepcopy(original)
        old_id=error.get('project_id','')
        error['project_id']=remap.get(old_id,old_id)
        error.setdefault('metadata',{})['original_project_id']=old_id
        snapshot.setdefault('errors',[]).append(error)
    for key in ['sources','warnings']:
        snapshot.setdefault(key,[]).extend(copy.deepcopy(supplement.get(key,[])))
    for project in snapshot['projects']:
        meta=project.get('metadata',{})
        if meta.get('source_release')=='CF1' and meta.get('accepted'):
            meta.setdefault('cf1_object_count',meta.get('object_count',0))
            native_counts={entry.get('metadata',{}).get('descriptor_id'):entry.get('metadata',{}).get('indexed_object_count',0)
                for entry in meta.get('accepted_snapshots',[]) if entry.get('metadata',{}).get('source_release')=='BULK1_ACCEPTED_20261024'}
            meta['object_count']=meta['cf1_object_count']+sum(native_counts.values())
    if supplement.get('engineering_summary'):
        snapshot.setdefault('engineering_summary',{}).setdefault('supplements',[]).append(copy.deepcopy(supplement['engineering_summary']))
    return snapshot


def _decorate_snapshot(snapshot):
    raw_counts={}
    error_counts={}
    names={p['id']:p['name'] for p in snapshot['projects']}
    for raw in snapshot['raws']:
        project_id=raw.get('project_id','')
        raw_counts[project_id]=raw_counts.get(project_id,0)+1
        raw['project_name']=names.get(project_id,'UNKNOWN')
    for error in snapshot['errors']:
        project_id=error.get('project_id','')
        error_counts[project_id]=error_counts.get(project_id,0)+1
    for project in snapshot['projects']:
        metadata=project.get('metadata',{})
        if not metadata.get('source_state'):
            try:
                info=Path(project['path']).stat()
                metadata['source_state']='AVAILABLE_NOT_HASHED'
                metadata['current_source_stat']={'size':info.st_size,'mtime_ns':info.st_mtime_ns}
            except FileNotFoundError:
                metadata['source_state']='MISSING'
            except OSError:
                metadata['source_state']='UNAVAILABLE'
            metadata['current_source_hash_state']='NOT_CHECKED'
        project['raw_count']=raw_counts.get(project['id'],0)
        project['error_count']=error_counts.get(project['id'],0)
        project['object_count']=metadata.get('object_count',0)
        project['source_state']=metadata.get('source_state','UNKNOWN')
