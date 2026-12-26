"""Load an explicitly selected immutable legacy receipt, never its latest sibling."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import MappingProxyType
from coordinator.files import within
from coordinator.classic_legacy import path_key
from .pack_workspace import QUEUE,cached_version,legacy_owner,legacy_workspace


def _legacy_record(workspace,catalog,version,files=None):
    """Return one exact job row and, for managed history, its proven receipt."""
    if catalog is not None:
        owner=legacy_owner(workspace,version,catalog,files)
        return owner.workspace,owner.row,owner.request,owner.receipt
    if files is not None:
        files.watch(Path(workspace),directory=True)
        files.watch(Path(version['locator']['origin_workspace']),directory=True)
    workspace=legacy_workspace(workspace,version)
    database=within(workspace,QUEUE)
    if files is not None:files.sqlite(database)
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as db:
        row=db.execute('SELECT id,state,request,details,updated FROM jobs WHERE id=?',(version['locator']['job_id'],)).fetchone()
    if row is None:raise ValueError('Историческое задание не найдено')
    request=json.loads(row[2]);details=json.loads(row[3])
    if details['receipt']['sha256']!=version['receipt_sha256']:raise ValueError('Ссылка версии изменилась')
    return workspace,row,request,None


def _source_project(source,pack,projects):
    """Use current project display metadata when the source has a unique match."""
    candidates=[p for p in projects if path_key(p.get('path',''))==path_key(source['path']) and p.get('format')==source['format']]
    return dict(candidates[0]) if len(candidates)==1 else dict(id=pack['project_pack_id'],name=pack['display_name'],
        path=source['path'],format=source['format'],version=source.get('exact_version') or 'CLASSIC_INSTALLED',machine='',metadata={})


def _classic_prior(workspace,row,request,version,library_root,document,requested_workspace,files=None):
    """Build the Classic context from one parsed receipt whose SHA-256 was checked."""
    from .classic_history import _receipt,_pinned_json,RECEIPT_LIMIT
    from .pack_workspace import attach_classic_context,classic_path_map
    if document is None:
        path=within(workspace,json.loads(row[3])['receipt']['path'])
        if files is not None:files.watch(path)
        document=_pinned_json(path,version['receipt_sha256'],RECEIPT_LIMIT,cached=False)
    path_map=classic_path_map(library_root,document,files=files)
    prior=_receipt(workspace,row,request,cached=False,path_map=path_map,document=document,files=files)
    if prior is None:raise ValueError('Версия Classic не прошла проверку квитанции')
    return attach_classic_context(prior,version,library_root,requested_workspace,path_map)


def classic_context(workspace,pack,version,projects=(),library_root=None):
    """Reuse verified receipt metadata without reading block or hardware tables."""
    portable=version['locator'].get('kind')=='portable_bundle'
    if portable and library_root is None:raise ValueError('Выберите папку библиотеки этой версии.')
    if version.get('project_pack_id',pack['project_pack_id'])!=pack['project_pack_id']:
        raise ValueError('Версия принадлежит другому проекту.')

    def build(catalog,selected,files):
        if portable:
            from .portable_classic import portable_prior
            prior=portable_prior(catalog,pack,selected,files=files)
            source=None
        else:
            owner,row,request,document=_legacy_record(workspace,catalog,selected,files)
            source=request['source']
            if source['format']!='STEP7_CLASSIC':raise ValueError('Выбрана другая инженерная среда')
            root=catalog.root if catalog is not None else None
            prior=_classic_prior(owner,row,request,selected,root,document,workspace,files)
        # Sharing a version's member map avoids copying thousands of receipt
        # entries on lookup. Callers may change only their top-level context.
        prior['members']=MappingProxyType({key:MappingProxyType(info) for key,info in prior['members'].items()})
        return source,prior

    source,prior=cached_version(library_root,workspace,version['version_id'],'classic',build,selected=version)
    project=(dict(id=pack['project_pack_id'],name=pack['display_name'],format='STEP7_CLASSIC',
                  version='CLASSIC_INSTALLED',path='',machine='',metadata={})
             if portable else _source_project(source,pack,projects))
    return project,dict(prior,summary=dict(prior['summary']))


def load_saved_version(workspace,pack,version,projects,library_root=None,*,lazy=False):
    if pack.get('environment')=='WINCC_FLEXIBLE':
        from .winccflex_raw import open_lazy_winccflex_version,load_full_winccflex_version
        loader=open_lazy_winccflex_version if lazy else load_full_winccflex_version
        return loader(workspace,pack,version,projects,library_root)
    if pack.get('environment')=='STARTER':
        from .starter_raw import open_lazy_starter_version,load_full_starter_version
        if lazy:
            return open_lazy_starter_version(workspace,pack,version,projects,library_root)
        return load_full_starter_version(workspace,pack,version,projects,library_root)
    if lazy and pack.get('environment')=='STEP7_CLASSIC':
        from .raw_lazy import open_lazy_version
        return open_lazy_version(workspace,pack,version,projects,library_root)
    workspace=Path(workspace)
    locator=version['locator']
    if locator.get('kind')=='portable_bundle':
        if library_root is None:raise ValueError('Выберите папку библиотеки этой версии.')
        from coordinator.pack_catalog import Catalog
        if pack.get('environment')=='STEP7_CLASSIC':
            from .portable_classic import load_portable_classic
            return load_portable_classic(Catalog(library_root),pack,version)
        if pack.get('environment')=='TIA_PORTAL':
            from .portable_tia import load_portable_tia
            return load_portable_tia(Catalog(library_root),pack,version)
        from .pack_payloads import portable_records
        return portable_records(Catalog(library_root),pack,version)
    catalog=None
    if library_root is not None:
        from coordinator.pack_catalog import Catalog
        catalog=Catalog(library_root)
    requested_workspace=workspace
    workspace,row,request,document=_legacy_record(workspace,catalog,version)
    source=request['source'];project=_source_project(source,pack,projects)
    if source['format']=='STEP7_CLASSIC':
        from .classic_history import _block_rows
        from .raw_artifacts import artifacts_for_prior
        prior=_classic_prior(workspace,row,request,version,library_root,document,requested_workspace)
        raws=_block_rows(prior,project)
        if prior.get('adapt_raws'):raws=prior['adapt_raws'](raws)
        artifacts={project['id']:artifacts_for_prior(prior,project,raws)}
    else:
        from coordinator.client import get_status
        from .tia_raw import _receipt,_catalog_receipt
        status=get_status(locator['job_id'],workspace)
        receipt=_receipt(workspace,status)
        raws=_catalog_receipt(workspace,receipt,status,project);artifacts={}
        if library_root:
            from .pack_workspace import annotate_legacy_raws
            raws=annotate_legacy_raws(library_root,version,workspace,raws)
    return dict(projects=[project],raws=raws,artifacts=artifacts)

def load_system_versions(workspace, catalog, system, packs):
    """Load each member's primary RAW or its latest version, keeping pack IDs stable.

    Valid members remain browsable when another member has no readable export.
    The returned routes pin lazy component reads to the exact versions opened.
    """
    from factory_desktop.workers.cancellation import check_cancelled

    projects, raws, artifacts, routes, warnings = [], [], {}, {}, []
    for project_id in system.get('member_project_pack_ids', ()):
        check_cancelled()
        pack = packs.get(project_id)
        if not pack:
            warnings.append('Один из Project Pack системы недоступен.')
            continue
        name = pack['display_name']
        try:
            versions = catalog.list_versions(project_id)
            if not versions:
                warnings.append(f'{name} — нет сохранённых версий RAW.')
                continue
            version = next((entry for entry in versions if entry.get('is_primary')), versions[0])
            # Pack-scoped IDs prevent ambiguous UI routes for exports of a shared Siemens source.
            data = load_saved_version(workspace, pack, version, (), catalog.root, lazy=True)
        except (OSError, ValueError, KeyError, TypeError) as error:
            warnings.append(f'{name} — {error}')
            continue
        if not data['raws'] and not any(data['artifacts'].values()):
            warnings.append(f'{name} — нет инженерных объектов для просмотра.')
            continue
        projects.extend(dict(project, project_pack_id=project_id) for project in data['projects'])
        raws.extend(data['raws'])
        artifacts.update(data['artifacts'])
        routes[project_id] = (pack, version)
        warnings.extend(data.get('warnings', ()))
    return dict(projects=projects, raws=raws, artifacts=artifacts, routes=routes, warnings=warnings)
