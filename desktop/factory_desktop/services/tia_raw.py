"""Browse only files admitted by the latest sealed TIA project receipt."""

import json
from pathlib import Path

from coordinator.client import get_status, list_status, status_sort_key
from coordinator.files import digest, read_json, shared_read, within
from coordinator.contracts import TIA_PROJECT_PROFILES

from factory_desktop.workers.cancellation import check_cancelled

LIMIT = 128 * 1024**2


def _receipt(workspace, status):
    ref = status['details']['receipt']
    path = within(workspace, ref['path'])
    if not status['sealed'] or digest(path) != ref['sha256']:
        raise ValueError('Квитанция TIA изменилась')
    receipt = read_json(path, LIMIT)
    if (receipt['job_id'] != status['job_id'] or receipt['request']['profile'] not in TIA_PROJECT_PROFILES
            or receipt.get('native_verified') is not True or receipt['audit'].get('verified') is not True):
        raise ValueError('Квитанция TIA не подтверждена')
    return receipt


def _raw_prefix(job_id):
    return 'state/jobs/tia_v17/' + job_id + '/'


def _metadata(workspace, ref):
    path = within(workspace, ref['path'])
    if path.stat().st_size != ref['bytes'] or digest(path) != ref['sha256']:
        raise ValueError('Изменилась опись TIA')
    return path


def _catalog_receipt(workspace, receipt, status, project):
    from .pack_payloads import _make_fast_within
    from .tia_smart import inventory_provenance
    _, check_ws = _make_fast_within(workspace)
    files = {r['path']: r for r in receipt['result']['files']}
    prefixes = [r['directory'] + '/' for r in receipt['result'].get('reports', ())]
    rows = []
    for prefix in prefixes or [_raw_prefix(receipt['job_id'])]:
        evidence = read_json(_metadata(workspace, files[prefix + 'RAW_AUDIT.json']), LIMIT)['jobs'][0]
        with shared_read(_metadata(workspace, files[prefix + 'objects.jsonl'])) as stream:
            objects = {row['object_id']: row for row in
                       (json.loads(line) for line in stream if line.strip())}
            names = {oid: row.get('name') or '' for oid, row in objects.items()}
        for obj in evidence['verified_successful_exports']:
            owner_id = obj.get('controller_or_hmi_id')
            native_type = obj['native_type']
            owner = ('Аппаратная конфигурация' if obj['role'] == 'NATIVE_HARDWARE_EXPORT' else
                     'HMI' if '.Hmi.' in native_type else 'PLC' if owner_id else 'Объекты проекта')
            owner_name = names.get(owner_id)
            if owner_name:
                owner += ' · ' + owner_name
            for member in obj['files']:
                key = prefix + member['relative_path']
                ref = files[key]
                path = check_ws(key)
                if not path.is_file() or path.stat().st_size != ref['bytes'] or ref['sha256'] != member['sha256']:
                    continue
                stamp = status['details'].get('finished_utc') or status.get('updated_utc') or ''
                label = names.get(obj['object_id']) or obj['native_path'].rsplit('/',1)[-1]
                name = path.name if obj['role'] == 'NATIVE_HARDWARE_EXPORT' else label
                name = f'{name} · {native_type.rsplit(".", 1)[-1]}' if owner_id else name
                inventory_obj = objects.get(obj['object_id']) or {}
                # All provenance comes from a sealed inventory, not the XML filename.
                rows.append({'id': key, 'project_id': project['id'], 'project_name': project['name'],
                             'name': name, 'path': str(path), 'owner': owner, 'sha256': ref['sha256'],
                             'size': ref['bytes'], 'size_bytes': ref['bytes'], 'acquired': stamp[:10],
                             'trust': 'VERIFIED', 'object_id': obj['object_id'],
                             'metadata': {'evidence_status': 'VERIFIED', 'tia_job_id': receipt['job_id'],
                                          'controller_or_hmi_id': owner_id,
                                          'tia_member': key,
                                          'tia_inventory_status':'VERIFIED',
                                          'tia_native_type':native_type,'tia_role':obj.get('role'),
                                          'tia_native_path':obj.get('native_path'),
                                          'tia_owner_name':names.get(owner_id) or '',
                                          'tia_parent_id':inventory_obj.get('parent_id'),
                                          'tia_lineage':inventory_provenance(inventory_obj,objects)}})
    return rows


def _select_latest_tia_receipts(workspace, projects):
    """Select the single latest verified sealed TIA receipt per project.

    Require a receipt with RAW members for a matching project ID and source
    path. Rank eligible receipts with ``status_sort_key``. The project card
    and RAW tree both consume the selected receipt and its status.
    """
    by_id = {p['id']: p for p in projects if p.get('format') == 'TIA_PORTAL'}
    if not by_id:
        return {}
    selected = {}
    for status in list_status(workspace, limit=10000):
        check_cancelled()
        if not status.get('sealed') or not status.get('details', {}).get('tia_native_run'):
            continue
        try:
            receipt = _receipt(workspace, status)
            source = receipt['request']['source']
            project = by_id.get(source['descriptor_id'])
            if not project or Path(project['path']) != Path(source['path']):
                continue
            raw_count = sum('/raw/' in member['path'] for member in receipt['result']['files'])
            if not raw_count:
                continue
            rank = status_sort_key(status)
            prior = selected.get(project['id'])
            if prior is None or rank > prior[0]:
                selected[project['id']] = (rank, project, receipt, status, raw_count)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return selected


def catalog_tia_raw(workspace, projects):
    """Load verified RAW rows from each TIA project's latest sealed receipt."""
    selected = _select_latest_tia_receipts(workspace, projects)
    if not selected:
        return []
    result = []
    for _, project, receipt, status, _ in selected.values():
        check_cancelled()
        try:
            raws = _catalog_receipt(workspace, receipt, status, project)
            if raws:
                result.extend(raws)
                project['raw_count'] = len(raws)
                project['_raw_catalog_deferred'] = False
                project['export_date'] = status['details'].get('finished_utc') or status.get('updated_utc') or ''
                project['raw_export_state'] = status['state']
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return result



def _receipt_components(workspace, receipt, status):
    """Project known software owners from the saved, hash-verified inventory."""
    from .component_metadata import tia_component
    components = {}
    counts = {}
    stamp = status['details'].get('finished_utc') or status.get('updated_utc') or ''
    for ref in receipt['result']['files']:
        if not ref['path'].endswith('/objects.jsonl'):
            continue
        with shared_read(_metadata(workspace, ref)) as stream:
            objects = {}
            for line in stream:
                check_cancelled()
                if line.strip():
                    obj = json.loads(line)
                    identifier = obj['object_id']
                    if identifier in objects and objects[identifier] != obj:
                        raise ValueError('Противоречивые сведения об объекте TIA')
                    objects[identifier] = obj
        for obj in objects.values():
            owner = obj.get('controller_or_hmi_id')
            if owner and obj.get('status') == 'EXPORTED':
                counts.setdefault(owner, set()).update((obj['object_id'], str(raw)) for raw in obj.get('raw_exports') or ())
            if not owner or owner != obj.get('object_id'):
                continue
            component = tia_component(obj, objects, ref['path'])
            component.update(raw_export_state=status['state'], export_date=stamp)
            components[owner] = component
    for owner, component in components.items():
        component['raw_count'] = len(counts.get(owner, ()))
    return list(components.values())

def catalog_tia_summaries(workspace, projects):
    """Populate project summaries from the same sealed receipts as the RAW tree."""
    selected = _select_latest_tia_receipts(workspace, projects)
    for _, project, receipt, status, count in selected.values():
        check_cancelled()
        project['raw_count'] = count
        project['_raw_catalog_deferred'] = True
        project['export_date'] = status['details'].get('finished_utc') or status.get('updated_utc') or ''
        project['raw_export_state'] = status['state']
        try:
            project['components'] = _receipt_components(workspace, receipt, status)
        except (OSError, ValueError, KeyError, TypeError):
            project['components'] = []

def verify_preview_member(workspace, raw):
    metadata = raw['metadata']
    job = metadata['tia_job_id']
    receipt = _receipt(workspace, get_status(job, workspace))
    key = metadata['tia_member']
    prefixes = [r['directory'] + '/raw/' for r in receipt['result'].get('reports', ())]
    if not key.startswith(tuple(prefixes or [_raw_prefix(job) + 'raw/'])):
        raise ValueError('Файл вне выгрузки TIA')
    ref = next((r for r in receipt['result']['files'] if r['path'] == key), None)
    if not ref or ref['sha256'] != raw['sha256']:
        raise ValueError('Файл отсутствует в квитанции TIA')
    return within(workspace, key), ref['sha256'], ref['bytes']
