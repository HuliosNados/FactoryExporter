"""Explicit STEP7 COM catalogue projection; no Siemens calls while rendering rows."""
import ntpath
import uuid
from collections import Counter
from pathlib import Path, PureWindowsPath

from coordinator.files import atomic_json, digest, no_links, read_json, within, source_path
from .project_browser import _identity, classic_composition_metadata, output_issue, starter_readiness


def path_key(path):
    value=ntpath.normpath(str(path).replace('/','\\'))
    if value.startswith('\\\\?\\UNC\\'):value='\\\\'+value[8:]
    elif value.startswith('\\\\?\\'):value=value[4:]
    return ntpath.normcase(value)


def original_rows(workspace, rows, sources):
    """Scope COM entries to configured original directories or exact .s7p files."""
    return _original_scope(workspace, rows, sources)[0]


def _original_scope(workspace, rows, sources):
    directories, files, parents = set(), set(), set()
    for value in sources:
        source = source_path(value)
        key = PureWindowsPath(path_key(source))
        if source.is_dir():
            directories.add(key)
        elif source.suffix.lower() == '.s7p':
            files.add(key)
            if source.is_file():
                parents.add(key.parent)
    copies = PureWindowsPath(path_key(Path(workspace) / 'work/classic'))
    selected = []
    scope = {'excluded_owned': 0, 'excluded_outside': 0}
    for row in rows:
        route=row.get('LogPath','')
        key=PureWindowsPath(path_key(source_path(route) if route and Path(route).is_absolute() else route))
        if key.is_absolute() and key.is_relative_to(copies):
            scope['excluded_owned'] += 1
        elif key.is_absolute() and (key in files or key in parents or any(key.is_relative_to(root) for root in directories)):
            selected.append(row)
        else:
            scope['excluded_outside'] += 1
    return selected, scope


def build_catalog(workspace, rows, destination, *, sources=None, include_history=False, capabilities=None):
    """Build COM rows with separate STARTER readiness and saved RAW summaries."""
    scope = {'excluded_owned': 0, 'excluded_outside': 0}
    if sources is not None:
        rows, scope = _original_scope(workspace, rows, sources)
    assets, raw_bindings, identity_error = _identity(workspace)
    bindings={}
    for key, reviewed in raw_bindings.items():bindings.setdefault(path_key(key),[]).extend(reviewed)
    sources = [str(row.get('LogPath', '')) for row in rows if row.get('LogPath')]
    output_error = output_issue(destination, workspace, sources)
    projects = []
    starter_cap = (capabilities or {}).get('starter')
    for raw in rows:
        log_path = str(raw.get('LogPath', ''))
        path = log_path
        reasons = []
        source_hash = None
        try:
            from coordinator.files import source_path
            source = source_path(path)
            if not source.is_absolute():
                raise ValueError('Нужен точный абсолютный LogPath файла STEP7 .s7p')
            if source.is_dir():
                candidates=[]
                for child in source.iterdir():
                    if child.suffix.lower()=='.s7p' and child.is_file():
                        candidates.append(child)
                        if len(candidates)>1:break
                if len(candidates)>1:raise ValueError('Неоднозначный LogPath: в каталоге несколько файлов .s7p')
                if not candidates:raise FileNotFoundError('В каталоге COM не найден непосредственный файл .s7p: '+path)
                source=no_links(candidates[0]);path=str(source)
            if source.suffix.lower() != '.s7p':
                raise ValueError('Нужен точный LogPath файла STEP7 .s7p или его каталога')
            if not source.is_file():
                raise FileNotFoundError(path)
            path=str(source)
            source_hash = digest(source)
            if source.stat().st_size == 0:
                reasons.append('Файл проекта пуст')
        except (OSError, ValueError) as error:
            reasons.append('Не найден файл проекта или недоступен LogPath: ' + str(error))
        key = path_key(path)
        from coordinator.source_identity import project_uuid as registered_project_uuid
        project_uuid=(registered_project_uuid(workspace,source) if source_hash else
            str(uuid.uuid5(uuid.NAMESPACE_URL,'factory-classic-original:'+key)))
        reviewed = bindings.get(key, [])
        # Optional physical metadata may warn without revoking project export.
        identity_warning=('Неоднозначные привязки физической машины' if len(reviewed)>1 else identity_error)
        if output_error:
            reasons.append(output_error)
        row = {'id': 'local_' + project_uuid, 'project_uuid': project_uuid,
               'name': str(raw.get('Name') or ntpath.basename(path) or 'Проект без имени'),
               'path': path, 'family': 'CLASSIC', 'format': 'STEP7_CLASSIC',
               'version': 'CLASSIC_INSTALLED', 'source_hash': source_hash,
               'source_state': 'Доступен' if source_hash else 'Не найден',
               'machine': 'Самостоятельный проект', 'identity_status': 'PROJECT_ONLY',
               'raw_count': 0, 'coverage': {'complete': False},
               'metadata': {'identity_scope': 'PROJECT_ONLY',
                            'source_state': 'AVAILABLE' if source_hash else 'MISSING'}}
        metadata = row['metadata']
        if source_hash:
            metadata.update(classic_composition_metadata(source))
        kind = metadata.get('classic_kind')
        if kind == 'STARTER_ONLY':
            row.update(family='STARTER', format='STARTER', version='STARTER')
        else:
            metadata.update(classic_route='LEGACY_ORIGINAL', com_log_path=log_path, com_index=raw.get('Index'))
        if metadata.get('has_wincc_flex'):
            from .project_browser import winccflex_readiness
            from coordinator.winccflex_readiness import probe_winccflex_status
            cap = (capabilities or {}).get('winccflex')
            metadata.update(winccflex_readiness(row, reasons, cap if cap is not None else probe_winccflex_status(workspace)))
        if kind in ('STARTER_ONLY', 'PLC_AND_STARTER'):
            if starter_cap is None:
                from coordinator.starter_readiness import probe_starter_status
                starter_cap = probe_starter_status(workspace)
            metadata.update(starter_readiness(row, reasons, starter_cap))
            if kind == 'STARTER_ONLY':
                reasons = metadata['starter_issues'].splitlines()
        if identity_warning:row['metadata']['identity_warning']=identity_warning
        if len(reviewed) == 1:
            binding = reviewed[0]
            asset = assets[binding['AssetUuid']]
            row.update(id=binding['ProjectKey'], descriptor_id=binding['ProjectKey'],
                       asset_uuid=binding['AssetUuid'], identity_status='REVIEWED',
                       machine=asset.get('DisplayName') or asset.get('LegacyAssetId') or binding['AssetUuid'])
            row['metadata'].update(identity_scope='PHYSICAL_ASSET', authoritative=True)
        row.update(ready=not reasons, readiness_code='READY' if not reasons else 'BLOCKED',
                   readiness='Готов к проверке и выгрузке исходника' if not reasons else 'Требуется действие',
                   status='READY' if not reasons else 'BLOCKED',
                   issues='\n'.join(dict.fromkeys(reasons)), error_count=len(reasons))
        projects.append(row)
    counts=Counter(path_key(row['path']) for row in projects)
    for row in projects:
        if counts[path_key(row['path'])]>1:
            row.update(ready=False,readiness_code='BLOCKED',status='BLOCKED',readiness='Требуется действие',
                       issues=(row['issues']+'\n' if row['issues'] else '')+'Неоднозначный LogPath: несколько записей COM ведут к одному проекту',
                       error_count=row['error_count']+1)
    raws=[]
    if include_history:
        from .classic_history import catalog_raws
        raws=catalog_raws(workspace,projects,destination,summary_only=include_history=='summary')
    from .starter_raw import catalog_starter_summaries
    catalog_starter_summaries(workspace, projects)
    from .winccflex_raw import catalog_winccflex_summaries
    catalog_winccflex_summaries(workspace, projects)
    return {'projects': projects, 'raws': raws, 'errors': [], 'warnings':list(dict.fromkeys(r['metadata']['identity_warning'] for r in projects if r['metadata'].get('identity_warning'))), 'mode': 'local',
            'classic_catalog': True, 'destination': str(destination or ''), 'scope': scope,
            'sources': [{'name': 'Проекты Simatic Manager из COM', 'status': 'EXPLICIT_COM_SNAPSHOT', 'path': ''}]}


CATALOG_CACHE = 'config/classic/display_catalog.json'


def saved_catalog(workspace):
    try:
        snapshot = read_json(within(workspace, CATALOG_CACHE), 8 * 1024 * 1024)
    except FileNotFoundError:
        return None
    return _snapshot_rows(snapshot)


def _snapshot_rows(snapshot):
    rows = snapshot.get('projects') if isinstance(snapshot, dict) else None
    if (not isinstance(rows, list) or len(rows) > 4096
            or snapshot.get('schema') != 'factory-classic-com-catalog-v1'
            or snapshot.get('complete') is not True or snapshot.get('errors')
            or type(snapshot.get('reported_count')) is not int
            or snapshot['reported_count'] != len(rows)
            or any(not isinstance(row, dict)
                   or type(row.get('Index')) is not int or row['Index'] < 1
                   or not isinstance(row.get('Name'), str)
                   or not isinstance(row.get('LogPath'), str)
                   or len(row['Name']) > 512 or len(row['LogPath']) > 4096
                   or any(ord(char) < 32 for char in row['Name'] + row['LogPath'])
                   for row in rows)):
        raise ValueError('Сохранённый список COM повреждён. Обновите список из COM.')
    return rows


def load_catalog(workspace, destination, *, sources=None):
    from coordinator.classic_legacy import read_catalog
    rows = read_catalog(workspace)
    catalog = build_catalog(workspace, rows, destination, sources=sources, include_history='summary')
    atomic_json(within(workspace, CATALOG_CACHE), {
        'schema': 'factory-classic-com-catalog-v1',
        'complete': True,
        'reported_count': len(rows),
        'projects': rows,
    })
    return rows, catalog
