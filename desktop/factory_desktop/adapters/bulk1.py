"""Pinned accepted Bulk1 metadata supplement; no RAW/project traversal or native code."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from factory_desktop.models.contracts import project_record, raw_record

RELEASE_ROOT = 'KT4_BULK_20261024T123904Z'
SOURCE_RELEASE = 'BULK1_ACCEPTED_20261024'
ACCEPTED_ARCHIVE_SHA256 = '339ec4a1b93b492c0b60c3cb051a3fb173e97d835263c2a77ae40c6f451e6c0a'
RAW_MANIFEST_RELATIVE = 'sealed_store/RAW_MANIFEST_2026-10-24T173305.802530_0000.jsonl'
_PINS = {
    'checkpoints/LATEST_SEND_RECEIPT.json': '0db0fbe7e8656b8b494e78cc8d605150cf6af3060fe5907aff33ce2351df9b87',
    'reports/UPDATED_KT4_COVERAGE_MATRIX.json': 'a03d05e3e5a46d68b53a361aa4adf570bac70b167f57fac6ae8cbc584b3f7a13',
    'reports/FACTORY_COVERAGE_SUMMARY.json': '8766ee582c0e502d38784efd82904c9810455b5be3687e07dfcbea913dfe0c23',
    'reports/NATIVE_EXPORT_RESULTS.json': 'ba0cbe7118c551dedf1043c1e1f8c49665f1213ad0cc11c7367418cad35446d5',
    RAW_MANIFEST_RELATIVE: '1c74a6bae4dc52b39cc0fa3ce5dad6965fc4f20e607380c7e4361de587cdbc87',
}
MAX_METADATA_BYTES = 32 * 1024 * 1024
MAX_MANIFEST_ROWS = 50000


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _uuid(value):
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _relative(root, value):
    text = str(value).replace('\\', '/')
    parts = PurePosixPath(text).parts
    if not parts or text.startswith('/') or any(part in ('.', '..') or ':' in part for part in parts):
        raise ValueError('BULK1_UNSAFE_RELATIVE_PATH')
    return Path(root).joinpath(*parts)


def _signature(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _read(path, root, expected):
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('BULK1_METADATA_BOUNDARY')
    for part in (path, *path.parents):
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise ValueError('BULK1_REPARSE_PATH')
        if part == root:
            break
    before = _signature(path)
    if before[2] > MAX_METADATA_BYTES:
        raise ValueError('BULK1_METADATA_SIZE_LIMIT')
    with path.open('rb') as stream:
        data = stream.read(MAX_METADATA_BYTES + 1)
    if _signature(path) != before or len(data) != before[2]:
        raise ValueError('BULK1_UNSTABLE_METADATA')
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('BULK1_METADATA_SHA_MISMATCH:' + path.name)
    return data, before


def _empty():
    return {'schema_version': 1, 'projects': [], 'raws': [], 'errors': [], 'sources': [],
            'warnings': [], 'statistics': {}, 'engineering_summary': {}}


def _name(native_path, object_id):
    matches = re.findall(r'\{name=([^;{}]+);type=([^{}]+)\}', str(native_path))
    return (unquote(matches[-1][0]), unquote(matches[-1][1])) if matches else (object_id or 'RAW', '')


def configured_root(workspace):
    """Resolve an explicitly configured import or the historical default location."""
    from coordinator.files import read_json,within
    config=within(workspace,'config/settings.json')
    options=read_json(config).get('legacy_imports',{}).get('bulk1',{}) if config.is_file() else {}
    return _relative(workspace,options.get('root',RELEASE_ROOT))


def load_bulk1(workspace: Path) -> dict:
    """Load only named SHA-pinned accepted metadata, never hash RAW at startup.

    A failed candidate returns no supplementary records and an explicit error.
    Baseline mixed-trust CAS remains unbound until its occurrence provenance is
    separately authenticated. Matching bytes or names never creates a binding.
    """
    output = _empty()
    workspace = Path(workspace).absolute()
    if workspace.name.casefold() == 'factory_exporter_desktop':
        workspace = workspace.parent
    from coordinator.files import read_json,within
    config=within(workspace,'config/settings.json')
    options=read_json(config).get('legacy_imports',{}).get('bulk1',{}) if config.is_file() else {}
    pins=options.get('metadata_pins',_PINS)
    archive_sha=options.get('archive_sha256',ACCEPTED_ARCHIVE_SHA256)
    raw_manifest=options.get('raw_manifest',RAW_MANIFEST_RELATIVE)
    source_release=options.get('source_release',('BULK_IMPORT_'+archive_sha[:16]) if options else SOURCE_RELEASE)
    root = _relative(workspace,options.get('root',RELEASE_ROOT))
    try:
        documents, signatures = {}, {}
        for relative, expected in pins.items():
            path = _relative(root, relative)
            data, signature = _read(path, workspace, expected)
            signatures[path] = signature
            documents[relative] = data
        required = ('checkpoints/LATEST_SEND_RECEIPT.json', 'reports/UPDATED_KT4_COVERAGE_MATRIX.json',
                    'reports/FACTORY_COVERAGE_SUMMARY.json', 'reports/NATIVE_EXPORT_RESULTS.json', raw_manifest)
        if any(relative not in documents for relative in required):
            raise ValueError('BULK1_MISSING_METADATA_PIN')
        receipt = json.loads(documents[required[0]].decode('utf-8-sig'))
        if (receipt.get('status') != 'PASS_CRC_ALL_FILES_SHA_MANIFEST_AND_RESTORED_OFFLINE' or
                receipt.get('archive_sha256') != archive_sha):
            raise ValueError('BULK1_ACCEPTED_RECEIPT_REQUIRED')
        coverage = json.loads(documents[required[1]].decode('utf-8-sig'))
        summary = json.loads(documents[required[2]].decode('utf-8-sig'))
        native = json.loads(documents[required[3]].decode('utf-8-sig'))
        if not isinstance(coverage, list) or len(coverage) > 10000 or not isinstance(summary, dict) or not isinstance(native, dict):
            raise ValueError('BULK1_UNSUPPORTED_METADATA_SCHEMA')
        manifest_path, coverage_path = _relative(root, raw_manifest), _relative(root, required[1])
        evidence = [str(_relative(root, required[0])), str(coverage_path), str(manifest_path)]
        manifest_ref = {'path': str(coverage_path), 'sha256': pins[required[1]], 'state': 'SEALED',
                        'scope': 'ACCEPTED_SOURCE_DESCRIPTOR_SNAPSHOT_NOT_CURRENT_CONTAINER_HASH'}
        by_descriptor, owners, accepted_identity, object_ids = {}, {}, {}, {}
        for row in coverage:
            if not isinstance(row, dict):
                raise ValueError('BULK1_COVERAGE_OBJECT_REQUIRED')
            did, source_sha = row.get('descriptor_id', ''), row.get('source_sha256', '')
            if not did or did in by_descriptor or not _sha(source_sha):
                raise ValueError('BULK1_DUPLICATE_OR_INVALID_SOURCE_OCCURRENCE')
            occurrence = row.get('project_occurrence') or (did + '@' + source_sha)
            project_id = source_release + ':' + occurrence
            reviewed = (str(row.get('identity_status', '')).startswith('REVIEWED') and _uuid(row.get('asset_uuid')))
            known_owners = set(str(v) for key in ('plc_owner_ids', 'hmi_owner_ids') for v in row.get(key, []) if v)
            project = project_record(id=project_id, name=Path(str(row.get('source_path', did))).name,
                machine='UNKNOWN', asset_uuid=row.get('asset_uuid', '') if reviewed else '',
                identity_status='REVIEWED' if reviewed else 'UNKNOWN', format=row.get('format') or 'TIA_PORTAL',
                version=str(row.get('engineering_version', '')), path=row.get('source_path', ''),
                source_hash=source_sha, source_manifest=manifest_ref.copy(),
                container_id=row.get('container_id') or row.get('container_root') or '',
                occurrence_id=occurrence, status=row.get('status', 'UNKNOWN'),
                coverage={'complete': False, 'state': row.get('status', 'UNKNOWN'),
                          'status': row.get('status', 'UNKNOWN'), 'scope': 'ACCEPTED_BULK1_SUPPORTED_NATIVE_SOFTWARE',
                          'verified_direct_objects': row.get('verified_export_objects', 0), 'integrity_state': 'valid'},
                owners=sorted(known_owners), plc=list(row.get('plc_owner_ids', [])), hmi=list(row.get('hmi_owner_ids', [])),
                evidence=evidence.copy(), metadata={'source_release': source_release,
                    'original_project_key': row.get('project_key', ''), 'project_key': row.get('project_key', ''),
                    'descriptor_id': did, 'descriptor': row.copy(), 'authoritative': reviewed,
                    'accepted': True, 'accepted_metadata': True,
                    'accepted_content': isinstance(row.get('verified_export_objects'), int) and row['verified_export_objects'] > 0,
                    'descriptor_verified': True, 'evidence_status': 'VERIFIED', 'manifest_state': 'SEALED',
                    'current_container_manifest_verified': False, 'whole_project_complete': False,
                    'occurrences': [{'project_key': project_id, 'occurrence_id': occurrence,
                                     'descriptor_id': did, 'source_sha256': source_sha, 'source_path': row.get('source_path', '')}],
                    'accepted_archive_sha256': archive_sha,
                    'accepted_coverage_sha256': pins[required[1]]})
            by_descriptor[did], owners[did], accepted_identity[did] = project, known_owners, reviewed
            object_ids[did] = set()
            output['projects'].append(project)
        lines = documents[raw_manifest].splitlines()
        if len(lines) > MAX_MANIFEST_ROWS:
            raise ValueError('BULK1_MANIFEST_ROW_LIMIT')
        baseline_count = bound_count = unbound_native = 0
        seen_raw_ids = set()
        for number, line in enumerate(lines):
            if not line.strip():
                continue
            if len(line) > 1024 * 1024:
                raise ValueError('BULK1_MANIFEST_LINE_LIMIT')
            row = json.loads(line)
            if not isinstance(row, dict) or not _sha(row.get('sha256')) or type(row.get('bytes')) is not int or row['bytes'] < 0:
                raise ValueError('BULK1_INVALID_RAW_METADATA')
            raw_path = _relative(workspace, row.get('path', ''))
            mixed = row.get('trust_class') == 'ACCEPTED_BASELINE_MIXED_TRUST_SEE_ORIGIN_INDEX'
            if mixed:
                baseline_count += 1
            origins = row.get('origins') if isinstance(row.get('origins'), list) else []
            if not origins:
                origins = [{}]
            for ordinal, origin in enumerate(origins):
                if not isinstance(origin, dict):
                    raise ValueError('BULK1_ORIGIN_OBJECT_REQUIRED')
                did = str(row.get('descriptor_id', ''))
                project = by_descriptor.get(did)
                object_id, owner = str(origin.get('object_id') or ''), str(origin.get('owner') or '')
                proved = bool(not mixed and project and accepted_identity[did] and row.get('unclaimed') is False
                    and row.get('trust_class') == 'NEW_NATIVE_RUN_EVIDENCE_WITH_PER_OBJECT_TRUST'
                    and row.get('source_descriptor_sha256') == project['source_hash']
                    and row.get('reviewed_asset_uuid') == project['asset_uuid']
                    and origin.get('status') == 'VERIFIED_EXPORTED' and origin.get('claim') == 'raw_exports'
                    and object_id and owner and _sha(row.get('native_result_sha256')) and _sha(row.get('native_audit_sha256')))
                name, native_type = _name(origin.get('native_path', ''), object_id)
                raw_id = source_release + ':' + hashlib.sha256((str(row.get('path')) + '|' + did + '|' + object_id + '|' + owner + '|' + str(ordinal)).encode()).hexdigest()
                if raw_id in seen_raw_ids:
                    raise ValueError('BULK1_DUPLICATE_RAW_OCCURRENCE')
                seen_raw_ids.add(raw_id)
                if proved:
                    bound_count += 1
                    owners[did].add(owner)
                    object_ids[did].add(object_id)
                elif not mixed:
                    unbound_native += 1
                record = raw_record(id=raw_id, project_id=project['id'] if proved else '', name=name,
                    owner=owner if proved else '', device=owner if proved else '', type=native_type, language='',
                    version=project['version'] if proved else '', format=raw_path.suffix.lstrip('.').upper(),
                    path=str(raw_path), size=row['bytes'], sha256=row['sha256'],
                    trust='MIXED_TRUST_UNVERIFIED' if mixed else ('ACCEPTED_SEALED' if proved else 'NO_PROOF'),
                    verification='NOT_CHECKED', source_hash=project['source_hash'] if proved else '',
                    source_manifest=manifest_ref.copy() if proved else '',
                    container_id=project['container_id'] if proved else '',
                    occurrence_id=project['occurrence_id'] if proved else '', asset_uuid=project['asset_uuid'] if proved else '',
                    evidence=evidence.copy(), metadata={'source_release': source_release, 'object_id': object_id,
                        'native_owner_id': owner if proved else '', 'program_instance_id': origin.get('software', ''),
                        'descriptor_id': did, 'native_path': origin.get('native_path', ''),
                        'manifest_state': 'SEALED', 'raw_manifest_state': 'SEALED',
                        'evidence_status': 'VERIFIED' if proved else 'PARTIAL', 'raw_bytes_rehashed_at_load': False,
                        'raw_manifest_sha256': pins[raw_manifest],
                        'raw_origin_index': {'path': str(manifest_path), 'sha256': pins[raw_manifest], 'line': number + 1},
                        'provenance_scope': 'ACCEPTED_PER_OBJECT_NATIVE_ORIGIN' if proved else 'UNBOUND_METADATA_ONLY',
                        'origin': origin.copy(), 'manifest_record': row.copy(),
                        'accepted_archive_sha256': archive_sha})
                output['raws'].append(record)
        for did, project in by_descriptor.items():
            project['owners'] = sorted(owners[did])
            project['metadata']['indexed_object_count'] = len(object_ids[did])
            project['metadata']['native_object_count'] = len(object_ids[did])
            project['metadata']['object_count_scope'] = 'BOUND_DIRECT_NATIVE_ORIGINS_ONLY_NOT_FULL_INVENTORY'
        for project_info in native.get('projects', []):
            if not isinstance(project_info, dict):
                continue
            project = by_descriptor.get(project_info.get('descriptor_id'))
            for error in project_info.get('actual_native_errors', []):
                if isinstance(error, dict):
                    output['errors'].append({'project_id': project['id'] if project else '', 'code': error.get('code', ''),
                        'message': error.get('message', ''), 'severity': 'error', 'status': error.get('status', ''),
                        'fact_type': 'FACT', 'retry_eligibility': 'UNKNOWN_REQUIRE_COORDINATOR_REVIEW',
                        'evidence': [str(_relative(root, required[3]))], 'metadata': error.copy()})
        for path, signature in signatures.items():
            if _signature(path) != signature:
                raise ValueError('BULK1_METADATA_CHANGED_DURING_NORMALIZATION')
        output['sources'] = [{'name': source_release, 'path': str(root), 'status': 'PINNED_ACCEPTED_METADATA',
            'sha256': archive_sha, 'metadata_pins': dict(pins),
            'raw_bytes_rehashed_at_load': False, 'full_project_complete': False}]
        output['engineering_summary'] = dict(summary, source_release=source_release,
            native_report_statistics=native.get('stats', {}), manifest_records=len(lines),
            bound_native_raw_occurrences=bound_count, unbound_baseline_cas_records=baseline_count,
            unbound_native_records=unbound_native, raw_bytes_rehashed_at_load=False)
        output['statistics'] = {'bulk1_projects': len(output['projects']), 'bulk1_raw_records': len(output['raws']),
            'bulk1_accepted_content_occurrences': summary.get('with_verified_direct_object', 0),
            'bulk1_complete_projects': 0}
        output['warnings'] = ['Bulk1: RAW bytes are referenced, not rehashed at startup; source-container proof may remain partial.',
            'Bulk1: mixed-trust baseline CAS is unbound; identical bytes do not establish a project or physical identity.']
        return output
    except (OSError, ValueError, KeyError, TypeError, UnicodeError) as error:
        failed = _empty()
        failed['errors'] = [{'code': 'BULK1_METADATA_UNAVAILABLE', 'message': str(error), 'severity': 'error',
                             'fact_type': 'FACT', 'evidence': [str(root)]}]
        failed['warnings'] = ['Accepted Bulk1 metadata was not loaded; no supplementary data was admitted.']
        return failed