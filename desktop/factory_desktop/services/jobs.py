"""Prepare isolated reviewable requests. There is deliberately no dispatch API."""
from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from factory_desktop.paths import APPLICATION_ROOT as APPLICATION_ROOT


def _inside(path, root, reason):
    path, root = Path(path).absolute(), Path(root).absolute()
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(reason)
    for part in (path, *path.parents):
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise ValueError(reason + '_REPARSE')
        if part == root:
            break
    return path.resolve()


def _string(value):
    return str(value).strip() if value is not None else ''


def prepare_job(project: dict, output_root: Path, operation='create', scope='supported') -> dict:
    """Persist one immutable GUI request inside storage/jobs; never execute it.

    output_root is the requested destination and must also remain in the Desktop
    folder. Existing metadata pins are recorded, not certified or rehashed here.
    """
    if not isinstance(project, dict):
        raise ValueError('PROJECT_OBJECT_REQUIRED')
    if operation not in ('create', 'continue'):
        raise ValueError('REQUEST_OPERATION_UNSUPPORTED')
    if scope not in ('supported', 'inventory'):
        raise ValueError('REQUEST_SCOPE_UNSUPPORTED')
    root = Path(APPLICATION_ROOT).absolute()
    destination = _inside(output_root, root, 'OUTPUT_BOUNDARY')
    metadata = project.get('metadata') if isinstance(project.get('metadata'), dict) else {}
    source_sha = _string(project.get('source_hash')).lower()
    if source_sha and not re.fullmatch(r'[0-9a-f]{64}', source_sha):
        raise ValueError('EXPECTED_SOURCE_SHA256_INVALID')
    descriptor = _string(project.get('descriptor_id') or metadata.get('descriptor_id') or project.get('id'))
    version = _string(project.get('version'))
    if version.upper() in ('UNKNOWN', 'UNAVAILABLE', 'NONE'):
        version = ''
    source_path = _string(project.get('path'))
    asset = _string(project.get('asset_uuid'))
    try:
        uuid.UUID(asset)
        valid_asset = True
    except (ValueError, AttributeError):
        valid_asset = False
    identity_status = _string(project.get('identity_status')).upper()
    reviewed = (valid_asset and identity_status in ('REVIEWED', 'REVIEWED_BINDING', 'VERIFIED_REVIEWED_BINDING')
                and metadata.get('authoritative') is True)
    checkpoint = project.get('checkpoint') or metadata.get('checkpoint') or {}
    if isinstance(checkpoint, str):
        checkpoint = {'path': checkpoint}
    if not isinstance(checkpoint, dict):
        checkpoint = {}
    checkpoint = {key: checkpoint[key] for key in ('path', 'sha256', 'state_sha256', 'status') if key in checkpoint}
    reasons = ['COORDINATOR_INTERFACE_UNAVAILABLE']
    for missing, reason in ((not descriptor, 'MISSING_SOURCE_DESCRIPTOR'), (not source_path, 'MISSING_SOURCE_PATH'),
                            (not source_sha, 'MISSING_SOURCE_SHA256'), (not version, 'MISSING_EXACT_VERSION'),
                            (not reviewed, 'IDENTITY_NOT_REVIEWED'),
                            (operation == 'continue' and not checkpoint, 'EXISTING_CHECKPOINT_NOT_PROVIDED')):
        if missing:
            reasons.append(reason)
    request_id = str(uuid.uuid4())
    directory = _inside(root / 'storage' / 'jobs', root, 'JOB_STORAGE_BOUNDARY')
    path = directory / (request_id + '.json')
    request = {'schema': 'factory-exporter-desktop-job-request-v1', 'schema_version': 1,
        'request_id': request_id, 'created_utc': datetime.now(timezone.utc).isoformat(),
        'status': 'WAITING_FOR_COORDINATOR', 'status_label': 'Ожидает подключения координатора',
        'dispatch_enabled': False, 'native_launched': False, 'requested_operation': operation,
        'requested_scope': scope, 'project_id': descriptor, 'project_name': _string(project.get('name')),
        'source': {'descriptor_id': descriptor, 'path': source_path, 'expected_sha256': source_sha,
                   'exact_version': version, 'format': _string(project.get('format')),
                   'source_manifest': project.get('source_manifest') or '',
                   'container_id': project.get('container_id') or '',
                   'expected_state_sha256': metadata.get('state_sha256') or '',
                   'validation': 'EXPECTED_METADATA_ONLY_NOT_REHASHED'},
        'identity': {'asset_uuid': asset, 'project_key': metadata.get('project_key') or '',
                     'status': identity_status or 'UNKNOWN', 'reviewed': reviewed,
                     'authoritative': metadata.get('authoritative') is True},
        'checkpoint': checkpoint, 'output_destination': str(destination),
        'constraints': {'single_portal': True, 'max_portal_sessions': 1,
            'system_memory_stop_bytes': 16000000000, 'system_memory_ceiling_bytes': 17000000000,
            'worker_job_memory_max_bytes': 10000000000, 'worker_total_timeout_seconds': 600,
            'worker_soft_stop_seconds': 540, 'max_source_copy_bytes': 8589934592,
            'disk_reserve_bytes': 10737418240, 'bulk_operation_limit_max': 8192,
            'exact_version_only': True, 'source_read_only': True, 'temporary_verified_copy_required': True,
            'no_automatic_authorization': True, 'no_worker_rebuild': True,
            'no_save_compile_upgrade_download_import_unlock': True, 'whole_project_complete_claim': False},
        'coordinator': {'integration': 'NOT_CONNECTED', 'admission_recheck_required': True,
            'native_lock': str(root.parent / 'KT4_TIA_LAB' / 'logs' / 'execution.lock'),
            'native_lock_observed_or_acquired': False, 'requires_existing_coordinator': True},
        'dry_run': {'only_request_prepared': True, 'eligible_for_dispatch': False,
            'source_bytes_read': 0, 'native_calls': 0, 'blocking_reasons': reasons,
            'summary': 'Подготовлен запрос для проверки. Координатор не подключён; выгрузка не запускалась.'},
        'request_path': str(path)}
    data = json.dumps(request, ensure_ascii=False, indent=2) + '\n'
    if len(data.encode('utf-8')) > 256 * 1024:
        raise ValueError('JOB_REQUEST_SIZE_LIMIT')
    directory.mkdir(parents=True, exist_ok=True)
    _inside(directory, root, 'JOB_STORAGE_BOUNDARY')
    temporary = path.with_suffix('.tmp')
    try:
        with temporary.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            raise FileExistsError('JOB_REQUEST_ALREADY_EXISTS')
        temporary.rename(path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return request