"""Receipt discovery with optional small Classic marker probe; no Siemens access."""
import copy
import time
import hashlib
import json
import sqlite3
import uuid
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from coordinator.classic_legacy import path_key
from coordinator.files import canonical, shared_read, within,no_links,digest,publish_bytes
from coordinator.starter_catalog import starter_parse_completeness
from factory_desktop.workers.cancellation import check_cancelled

LIMIT=64*1024*1024


def _canonical_path_key(value):
    """Canonicalize local path spellings (including Windows 8.3 aliases) for equality."""
    if not value:
        return ''
    try:
        return path_key(str(no_links(value).resolve()))
    except (OSError, ValueError):
        return path_key(str(value))


def _saved_rows(workspace, destination):
    """Read a fixed queue snapshot so skipped jobs still count in scan progress."""
    database=Path(workspace)/'state/jobs/queue.sqlite'
    if not destination or not database.is_file():return []
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as db:
        return db.execute('SELECT id,state,request,details,updated FROM jobs ORDER BY updated,id').fetchall()


def scan_saved_packs(workspace,destination,*,marker_library=None,on_progress=None):
    """Read accepted receipts; optional immutable progress snapshots count every queue row."""
    return _scan_saved_rows(Path(workspace),destination,_saved_rows(workspace,destination),
                            marker_library=marker_library,on_progress=on_progress)


def _starter_version_completeness(state, result, audit):
    """Project STARTER coverage from sealed evidence, including old receipts."""
    summary = result.get('summary') or {}
    coverage = {starter_parse_completeness(doc) for doc in (summary, result, audit)}
    if state == 'PARTIAL' or result.get('outcome') == 'PARTIAL' or coverage & {'PARTIAL', 'FAILED'}:
        return 'PARTIAL'
    if result.get('outcome') == 'SUCCEEDED' and 'COMPLETE' in coverage:
        return 'COMPLETE'
    return 'UNKNOWN'


def _winccflex_version_completeness(state, result, audit):
    from coordinator.winccflex_catalog import winccflex_parse_completeness
    coverage = {winccflex_parse_completeness(doc) for doc in (result, result.get('summary') or {}, audit)}
    if state=='PARTIAL' or result.get('outcome')=='PARTIAL' or coverage & {'PARTIAL','FAILED'}:
        return 'PARTIAL'
    return 'COMPLETE' if 'COMPLETE' in coverage and result.get('outcome')=='SUCCEEDED' else 'UNKNOWN'


def tia_export_profile(request_or_source, result=None):
    """Return 'COMPACT' or 'FULL' for TIA Portal exports, or None for other environments."""
    source = request_or_source.get('source', request_or_source) if isinstance(request_or_source, dict) else {}
    if source.get('format') != 'TIA_PORTAL':
        return None
    classified = (result or {}).get('classified') or {}
    profile = str(classified.get('export_profile') or '').strip().upper()
    if profile in ('COMPACT', 'FULL'):
        return profile
    if str(source.get('tia_mode') or '').strip().lower() == 'compact':
        return 'COMPACT'
    return 'FULL'


def version_tia_profile(version, environment=None):
    """Resolve 'COMPACT' / 'FULL' for a saved or scanned TIA version (defaults legacy TIA to 'FULL')."""
    meta = (version or {}).get('metadata') or {}
    legacy = meta.get('legacy_source') or {}
    env = environment or legacy.get('format')
    if env != 'TIA_PORTAL':
        return None
    raw = str((version or {}).get('tia_export_profile') or meta.get('tia_export_profile') or '').strip().upper()
    if raw in ('COMPACT', 'FULL'):
        return raw
    if str(legacy.get('tia_mode') or '').strip().lower() == 'compact':
        return 'COMPACT'
    return 'FULL'


def project_tia_profile_summary(project):
    """Return ``(code, label)`` where code is 'COMPACT' | 'FULL' | 'MIXED' | None."""
    if (project or {}).get('environment') != 'TIA_PORTAL':
        return None, ''
    profiles = {version_tia_profile(v, 'TIA_PORTAL') for v in ((project or {}).get('versions') or ())}
    profiles.discard(None)
    if not profiles or profiles == {'FULL'}:
        return 'FULL', 'Full'
    if profiles == {'COMPACT'}:
        return 'COMPACT', 'Compact'
    return 'MIXED', 'Full / Compact'


def _tia_container_keys(project):
    """Extract proven ``(exact_version, filename_lower, container_manifest_sha256)`` keys for TIA."""
    if (project or {}).get('environment') != 'TIA_PORTAL':
        return set()
    keys = set()
    for version in (project.get('versions') or ()):
        src = ((version.get('metadata') or {}).get('legacy_source') or {})
        csha = str(src.get('container_manifest_sha256') or '').strip().lower()
        ver = str(src.get('exact_version') or '').strip()
        fname = Path(str(src.get('path') or '')).name.casefold()
        if len(csha) == 64 and all(c in '0123456789abcdef' for c in csha) and ver and fname:
            keys.add((ver, fname, csha))
    return keys


def _find_unique_tia_container_match(saved_projects, incoming_project):
    """Match an incoming TIA export to an existing Project Pack only when the container SHA is unique."""
    incoming_keys = _tia_container_keys(incoming_project)
    if not incoming_keys:
        return None
    matches = {}
    for saved in saved_projects:
        if saved.get('environment') != 'TIA_PORTAL':
            continue
        if _tia_container_keys(saved) & incoming_keys:
            matches[saved['project_pack_id']] = saved
    return next(iter(matches.values())) if len(matches) == 1 else None


def _scan_saved_rows(workspace,destination,rows,*,marker_library=None,on_progress=None):
    """Process one queue once, accepting one or multiple proven delivery targets.

    Multiple targets occur after relocation within the same workspace. Matching
    uses the receipt's own destination for identity, never the current GUI path.
    """
    result={'projects':[],'warnings':[],'raw_bytes_read':0};groups=defaultdict(list)
    destinations={_canonical_path_key(target) for target in (destination if isinstance(destination,tuple) else (destination,))}
    last=time.monotonic();done=0
    for job,state,request_json,details_json,updated in rows:
        try:
            check_cancelled()
            if state not in ('SUCCEEDED','PARTIAL'):continue
            try:
                request=json.loads(request_json);details=json.loads(details_json)
                request_destination_raw=request.get('delivery',{}).get('destination','')
                if _canonical_path_key(request_destination_raw) not in destinations:continue
                request_destination=path_key(request_destination_raw)
                if details.get('sealed') is not True or details.get('cleanup_proven') is not True:continue
                ref=details['receipt'];path=within(workspace,ref['path'])
                with shared_read(path) as stream:data=stream.read(LIMIT+1)
                if len(data)>LIMIT or hashlib.sha256(data).hexdigest()!=ref['sha256']:raise ValueError('Изменилась квитанция')
                receipt=json.loads(data.decode('utf-8-sig'));audit=receipt.get('audit',{})
                if (receipt.get('schema')!='factory-job-receipt-v2' or receipt.get('job_id')!=job
                        or receipt.get('execution_kind')!='NATIVE' or receipt.get('request')!=request
                        or audit.get('kind')!='NATIVE' or audit.get('verified') is not True):raise ValueError('Квитанция не подтверждена')
                source=request['source'];environment=source['format']
                if environment not in ('STEP7_CLASSIC','TIA_PORTAL','STARTER','WINCC_FLEXIBLE'):continue
                payload=receipt['result']
                if environment=='STEP7_CLASSIC' and payload.get('schema')!='factory-classic-legacy-result-v1':continue
                if environment=='TIA_PORTAL' and (not str(payload.get('schema','')).startswith('factory-tia-') or receipt.get('native_verified') is not True):continue
                if environment=='WINCC_FLEXIBLE' and (payload.get('schema')!='factory-winccflex-result-v1'
                        or receipt.get('native_verified') is not True or audit.get('files_integrity')!='VERIFIED'
                        or payload.get('source_unchanged') is not True or payload.get('cleanup_proven') is not True):continue
                if environment=='STARTER' and (payload.get('schema')!='factory-starter-result-v1' or receipt.get('native_verified') is not True):continue
                scope=canonical({'environment':environment,'source':path_key(source['path']),
                                 'destination':request_destination,'identity':request.get('identity',{}),'profile':request.get('profile','')})
                alias='legacy-export:'+hashlib.sha256(scope).hexdigest()
                files=payload.get('raw_files',payload.get('files',[]))
                size=sum(r['bytes'] for r in files if type(r.get('bytes')) is int and r['bytes']>=0)
                complete=(payload.get('whole_project_complete') is True
                          or payload.get('coverage',{}).get('complete') is True)
                completeness='PARTIAL' if state=='PARTIAL' else 'COMPLETE' if complete else 'UNKNOWN'
                if environment == 'WINCC_FLEXIBLE':
                    completeness = _winccflex_version_completeness(state,payload,audit)
                if environment == 'STARTER':
                    completeness = _starter_version_completeness(state, payload, audit)
                stamp=details.get('finished_utc') or updated
                marker_status={}
                if marker_library is not None and environment=='STEP7_CLASSIC':
                    from .pack_workspace import classic_path_map
                    try:
                        classic_path_map(marker_library,receipt)
                        marker_status={'state':'MATCH','reason':'Маркер Classic соответствует квитанции; остальные RAW-файлы не проверены.'}
                    except FileNotFoundError as error:marker_status={'state':'MISSING','reason':str(error)}
                    except (OSError,ValueError,KeyError,TypeError) as error:marker_status={'state':'FAILED','reason':str(error)}
                version_meta = {'verification_scope':'receipt_only','legacy_source':source}
                tia_prof = tia_export_profile(request, payload)
                if tia_prof is not None:
                    version_meta['tia_export_profile'] = tia_prof
                groups[alias].append(dict(job_id=job,receipt_sha256=ref['sha256'],exported_at=stamp,size_bytes=size,
                    integrity='VERIFIED',completeness=completeness,
                    locator={'kind':'workspace_legacy','receipt_path':ref['path'],'job_id':job,'origin_workspace':str(workspace)},
                    metadata=version_meta,source=source,raw_marker=marker_status))
            except (OSError,ValueError,KeyError,TypeError) as error:result['warnings'].append({'job_id':job,'message':str(error)})
        finally:
            done+=1
            now=time.monotonic()
            if on_progress and (done%15==0 or now-last>=.15 or done==len(rows)):
                on_progress(dict(done=done,total=len(rows),partial_projects=_group_projects(groups)))
                last=now
    result['projects']=_group_projects(groups)
    if on_progress and not rows:on_progress(dict(done=0,total=0,partial_projects=[]))
    return result


def _group_projects(groups):
    """Build independent batches without consuming source identity from the accumulator."""
    projects=[]
    for alias,versions in groups.items():
        versions=copy.deepcopy(sorted(versions,key=lambda v:(v['exported_at'],v['job_id'])))
        anchor=versions[0]['receipt_sha256'];source=versions[-1]['source'];pid=str(uuid.uuid5(uuid.NAMESPACE_URL,'factory-exporter-receipt:'+anchor))
        for version in versions:
            version.pop('source',None);version['version_id']=str(uuid.uuid5(uuid.UUID(pid),version['receipt_sha256']))
        latest=versions[-1]
        base_name=source.get('display_name') or Path(source['path']).stem
        if source['format'] in ('STEP7_CLASSIC','STARTER','WINCC_FLEXIBLE') and Path(source['path']).suffix.lower()=='.s7p':
            from .coordinator_jobs import classic_display_name
            display_name=classic_display_name(base_name,source.get('path') or '')
        else:
            display_name=base_name
        projects.append(dict(project_pack_id=pid,display_name=display_name,
            environment=source['format'],source_identity={'kind':'legacy_export_registration','anchor_receipt_sha256':anchor},
            legacy_alias=alias,versions=versions,version_count=len(versions),size_bytes=sum(v['size_bytes'] for v in versions),
            latest_exported_at=latest['exported_at'],integrity=latest['integrity'],completeness=latest['completeness']))
    return projects


def _filter_incoming_project(project,suppressed):
    """Filter out receipt hashes tombstoned in `deleted_receipts`.

    Returns ``None`` when no unsuppressed versions remain so deleted
    ``workspace_legacy`` packs are never resurrected from ``queue.sqlite``.
    If an older anchor receipt was tombstoned but a newer real export exists,
    re-anchors the incoming identity on the earliest surviving receipt so the
    new export registers cleanly without colliding with deleted history.
    """
    versions=list(project.get('versions',()))
    if not suppressed:return project if versions else None
    surviving=[dict(v) for v in versions if v.get('receipt_sha256') not in suppressed]
    if not surviving:return None
    if len(surviving)==len(versions):return project
    surviving.sort(key=lambda v:(v.get('exported_at',''),v.get('job_id','')))
    anchor=surviving[0]['receipt_sha256']
    pid=str(uuid.uuid5(uuid.NAMESPACE_URL,'factory-exporter-receipt:'+anchor))
    for version in surviving:
        version['version_id']=str(uuid.uuid5(uuid.UUID(pid),version['receipt_sha256']))
    latest=surviving[-1]
    return dict(project,project_pack_id=pid,
                source_identity={'kind':'legacy_export_registration','anchor_receipt_sha256':anchor},
                versions=surviving,version_count=len(surviving),
                size_bytes=sum(v['size_bytes'] for v in surviving),
                latest_exported_at=latest['exported_at'],
                integrity=latest['integrity'],completeness=latest['completeness'])


def register_saved_packs(catalog,scan,*,link_scan=None,link_systems=True):
    """Register the selected receipt metadata, leaving historical bytes in place.

    Pass the full discovery result in ``link_scan`` when registering a subset.
    Defer linking with ``link_systems=False`` while discovery is still running.
    """
    suppressed=catalog.deleted_receipt_hashes()
    saved_snapshot=catalog.list_projects_with_versions()
    for project in scan['projects']:
        if 'legacy_alias' not in project:continue
        filtered=_filter_incoming_project(project,suppressed)
        if filtered is None:continue
        existing=catalog.find_project_by_legacy_alias(filtered['legacy_alias'])
        if existing is None and filtered.get('environment')=='TIA_PORTAL':
            matched=_find_unique_tia_container_match(saved_snapshot,filtered)
            if matched is not None:
                existing=matched
                catalog.add_legacy_alias(existing['project_pack_id'],filtered['legacy_alias'],provenance='TIA_CONTAINER_MATCH')
        if existing is None:
            existing=catalog.register_project(filtered['display_name'],filtered['environment'],filtered['source_identity'],
                project_pack_id=filtered['project_pack_id'],legacy_alias=filtered['legacy_alias'])
            saved_snapshot.append(dict(existing,versions=[]))
        pid=existing['project_pack_id'];has_primary=bool(existing.get('primary_version_id'))
        known={v['receipt_sha256'] for v in catalog.list_versions(pid)}
        for version in filtered['versions']:
            if version['receipt_sha256'] in known:continue
            # Keep a managed immutable receipt copy; RAW remains in its historical location.
            origin=no_links(version['locator']['origin_workspace'])
            receipt=within(origin,version['locator']['receipt_path'])
            with shared_read(receipt) as stream:data=stream.read(LIMIT+1)
            if len(data)>LIMIT or hashlib.sha256(data).hexdigest()!=version['receipt_sha256']:
                raise ValueError('Квитанция изменилась перед регистрацией')
            relative='Catalog/Receipts/'+version['receipt_sha256']+'.json'
            owned=within(catalog.root,relative);owned.parent.mkdir(parents=True,exist_ok=True)
            try:
                publish_bytes(owned,data,immutable=True)
            except FileExistsError:
                if digest(owned)!=version['receipt_sha256']:raise ValueError('Сохранённая копия квитанции изменилась')
            metadata={**version['metadata'],'receipt_reference':{'path':relative,'sha256':version['receipt_sha256']}}
            # Workspace references are provenance, not paths relative to a foreign library.
            locator={'kind':'workspace_legacy','job_id':version['job_id'],'receipt_relative':version['locator']['receipt_path'],
                     'origin_workspace':version['locator']['origin_workspace']}
            catalog.add_version(pid,version['receipt_sha256'],locator,version['exported_at'],version['size_bytes'],
                version['integrity'],version['completeness'],make_primary=not has_primary,metadata=metadata)
    if link_systems:
        auto_link_classic_starter_systems(catalog,scan=link_scan if link_scan is not None else scan)
    return catalog.list_projects()


def _project_s7p_source_path(project):
    """Return the proven ``.s7p`` source path from verified version metadata, if unique."""
    s7p_paths = {}
    for version in project.get('versions') or ():
        legacy_source = (version.get('metadata') or {}).get('legacy_source') or {}
        raw_path = str(legacy_source.get('path') or '').strip()
        if not raw_path or not raw_path.lower().endswith('.s7p'):
            continue
        s7p_paths[_canonical_path_key(raw_path)] = raw_path
    if len(s7p_paths) == 1:
        return next(iter(s7p_paths.items()))
    return None, ''


def pack_display_name(project):
    """Format a Project Pack display name, stripping generic local placeholders."""
    base = str(project.get('display_name') or '').strip()
    for prefix in ('Локальный проект · ', 'Самостоятельный проект · '):
        if base.startswith(prefix) and len(base) > len(prefix):
            base = base[len(prefix):].strip()
            break
    if project.get('environment') not in ('STEP7_CLASSIC', 'STARTER','WINCC_FLEXIBLE'):
        return base
    _, raw_path = _project_s7p_source_path(project)
    if not raw_path:
        for version in reversed(project.get('versions') or ()):
            legacy_source = (version.get('metadata') or {}).get('legacy_source') or {}
            candidate = str(legacy_source.get('path') or '').strip()
            if candidate:
                raw_path = candidate
                break
    if not raw_path:
        return base
    from .coordinator_jobs import classic_display_name
    return classic_display_name(base, raw_path)


def _project_s7p_hashes(project, field):
    """Collect one type of SHA-256 pin from the project's .s7p receipts."""
    pins = set()
    for version in project.get('versions') or ():
        legacy_source = (version.get('metadata') or {}).get('legacy_source') or {}
        if not str(legacy_source.get('path') or '').strip().lower().endswith('.s7p'):
            continue
        pin = str(legacy_source.get(field) or '').strip().lower()
        if pin:
            pins.add(pin)
    return pins


def find_classic_starter_pairs(projects):
    """Compatibility entry point including integrated WinCC flexible packs."""
    return find_s7p_groups(projects)


def find_s7p_groups(projects):
    """A hash type must have a common value across all siblings providing it."""
    from .coordinator_jobs import classic_display_name
    formats = ('STEP7_CLASSIC','STARTER','WINCC_FLEXIBLE')
    groups = defaultdict(lambda: {fmt:{} for fmt in formats})
    paths = {}
    for project in projects or ():
        env = project.get('environment')
        key, path = _project_s7p_source_path(project)
        if env in formats and key:
            paths.setdefault(key,path)
            groups[key][env][project['project_pack_id']] = project
    pairs, ambiguous = [], []
    for key, bucket in sorted(groups.items()):
        present = [group for group in bucket.values() if group]
        if len(present)<2:
            continue
        classic_ids, starter_ids, flex_ids = (sorted(bucket[f]) for f in formats)
        members = [p for group in present for p in group.values()]
        path = paths[key]
        display_name = classic_display_name(Path(path).stem or members[0].get('display_name') or 'System',path)
        candidate = dict(canonical_s7p=key,source_path=path,display_name=display_name,
                         member_project_pack_ids=sorted(p['project_pack_id'] for p in members))
        conflicts = []
        manifest_matched = None
        if any(len(group)>1 for group in present):
            reason = 'MULTIPLE_CLASSIC_OR_STARTER_PROJECTS_AT_SAME_S7P'
            detail = f'найдено Classic={len(classic_ids)}, STARTER={len(starter_ids)}, WinCC flexible={len(flex_ids)}'
        else:
            for field in ('expected_sha256','container_manifest_sha256'):
                hashes = [pins for p in members if (pins := _project_s7p_hashes(p,field))]
                if len(hashes)>1:
                    matched = bool(set.intersection(*hashes))
                    if not matched:
                        conflicts.append(field)
                    if field=='container_manifest_sha256':
                        manifest_matched=matched
            reason = 'CONFLICTING_S7P_RECEIPT_HASHES' if conflicts else ''
            detail = 'в квитанциях различаются ' + ', '.join(conflicts)
        if reason:
            ambiguous.append({
                **candidate,
                'classic_project_pack_ids': classic_ids,
                'starter_project_pack_ids': starter_ids,
                'winccflex_project_pack_ids': flex_ids,
                'reason': reason,
                'conflicting_hash_fields': conflicts,
                'message': (
                    f'Автосвязь System Pack для «{display_name}» пропущена. '
                    f'По пути {path} {detail}. Требуется ручное подтверждение.'
                ),
            })
            continue
        system_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'factory-exporter-s7p-system:' + key))
        pairs.append({
            **candidate,
            'system_id': system_id,
            'container_manifest_matched': manifest_matched,
        })
    return {'pairs': pairs, 'ambiguous': ambiguous}


def auto_link_classic_starter_systems(catalog, *, scan=None, diagnostics=None):
    return auto_link_s7p_systems(catalog,scan=scan,diagnostics=diagnostics)


def auto_link_s7p_systems(catalog, *, scan=None, diagnostics=None):
    """Link registered groups that stay unambiguous across the catalog and scan.

    Unregistered scan results can block a link when only part of the scan
    was registered. Optional diagnostics collect the ambiguous candidates.
    """
    if scan is None:
        projects = catalog.list_projects_with_versions()
        registered_ids = {project['project_pack_id'] for project in projects}
    else:
        registered_ids = {project['project_pack_id'] for project in catalog.list_projects()}
        projects = merge_saved_catalog(catalog,scan)['projects']
    classified = find_classic_starter_pairs(projects)
    if diagnostics is not None:
        diagnostics.extend(classified['ambiguous'])
    created_or_matched = []
    for pair in classified['pairs']:
        if not registered_ids.issuperset(pair['member_project_pack_ids']):
            continue
        linked = catalog.ensure_auto_system(
            pair['system_id'],
            pair['display_name'],
            pair['member_project_pack_ids'],
        )
        if linked is not None:
            created_or_matched.append(linked)
    return created_or_matched


def merge_saved_catalog(catalog,scan):
    """Keep permanent IDs and primary choices while revealing newly finished jobs."""
    suppressed=catalog.deleted_receipt_hashes()
    saved=catalog.list_projects_with_versions();aliases={alias:p for p in saved for alias in p.get('legacy_aliases',[])}
    rows={p['project_pack_id']:copy.deepcopy(p) for p in saved}
    for incoming in scan['projects']:
        if 'legacy_alias' not in incoming:continue
        filtered=_filter_incoming_project(incoming,suppressed)
        if filtered is None:continue
        old=aliases.get(filtered['legacy_alias'])
        if old is None and filtered.get('environment')=='TIA_PORTAL':
            old=_find_unique_tia_container_match(saved,filtered)
        if old is None:rows[filtered['project_pack_id']]=filtered;continue
        pid=old['project_pack_id'];row=rows[pid];versions={v['receipt_sha256']:v for v in row['versions']}
        for version in filtered['versions']:
            pin=version['receipt_sha256']
            if pin not in versions:
                versions[pin]=dict(version,version_id=str(uuid.uuid5(uuid.UUID(pid),pin)))
            elif versions[pin]['locator'].get('kind')=='workspace_legacy':
                # Live observation only. Never persist it over the historical receipt.
                versions[pin]['raw_marker']=version.get('raw_marker',{})
        merged=list(versions.values());latest=max(merged,key=lambda v:v['exported_at']) if merged else None
        row.update(legacy_alias=filtered['legacy_alias'],versions=merged,version_count=len(merged),
            size_bytes=sum(v['size_bytes'] for v in merged),
            latest_exported_at=latest['exported_at'] if latest else None)
    return dict(scan,projects=list(rows.values()))


def scan_library_sources(workspace,destination,catalog=None,*,probe_markers=False,on_progress=None):
    """Discover the selected library's proven history, independent of EXE folder.
    Optional marker probes only read a pinned completion marker, not all RAW.
    Registration still requires an explicit operation.
    """
    contexts={}
    if destination:contexts[(_canonical_path_key(workspace),_canonical_path_key(destination))]=(Path(workspace),destination)
    if catalog:
        from .pack_workspace import legacy_workspace
        from .pack_payloads import receipt_for_version
        origins=set()
        for project in catalog.list_projects_with_versions():
            for version in project['versions']:
                check_cancelled()
                locator=version['locator'];origin=locator.get('origin_workspace')
                origin_key=_canonical_path_key(origin)
                if locator.get('kind')!='workspace_legacy' or origin_key in origins:continue
                try:
                    owner=legacy_workspace(workspace,version,catalog.root);receipt,_=receipt_for_version(catalog,version);target=receipt['request']['delivery']['destination']
                    contexts[(_canonical_path_key(owner),_canonical_path_key(target))]=(owner,target);origins.add(origin_key)
                except (ValueError,OSError,KeyError):continue
    combined={'projects':[],'warnings':[]};projects={}
    # Fix all denominators before emitting: different origin workspaces share one
    # honest total. Queues appended afterwards belong to the next refresh.
    owners={}
    for owner,target in contexts.values():
        key=_canonical_path_key(owner)
        if key not in owners:owners[key]=(owner,[])
        owners[key][1].append(target)
    queues=[(owner,tuple(targets),_saved_rows(owner,targets[0])) for owner,targets in owners.values()]
    total=sum(len(rows) for _,_,rows in queues);done=0
    def merge_into(target, incoming):
        for project in incoming:
            alias=project['legacy_alias'];old=target.get(alias)
            if old is None:target[alias]=copy.deepcopy(project);continue
            versions={v['receipt_sha256']:v for v in old['versions']}
            versions.update((v['receipt_sha256'],copy.deepcopy(v)) for v in project['versions'])
            items=sorted(versions.values(),key=lambda v:(v['exported_at'],v['job_id']))
            old.update(versions=items,version_count=len(items),size_bytes=sum(v['size_bytes'] for v in items),
                       latest_exported_at=items[-1]['exported_at'],integrity=items[-1]['integrity'],
                       completeness=items[-1]['completeness'])
    for owner,target,rows in queues:
        check_cancelled()
        def progress(event):
            partial=copy.deepcopy(projects);merge_into(partial,event['partial_projects'])
            on_progress(dict(done=done+event['done'],total=total,partial_projects=list(partial.values())))
        scan=_scan_saved_rows(owner,target,rows,marker_library=catalog.root if catalog and probe_markers else None,
                              on_progress=progress if on_progress else None)
        combined['warnings'].extend(scan['warnings']);merge_into(projects,scan['projects']);done+=len(rows)
    combined['projects']=list(projects.values())
    if on_progress and not queues:on_progress(dict(done=0,total=0,partial_projects=[]))
    return combined
