#!/usr/bin/env python3
"""Offline run/probe gates used by the STEP7 supervisor. No Siemens operations."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import re
import uuid

from pack_core import file_hash, load_json, read_csv, logical_path, under

INPUT_FILES = ('BLOCK_METADATA.csv', 'BLOCK_EXPORT_STATUS.csv', 'STEP7_PROGRAM_INSTANCES.csv')
PHASE1_PHASES = ('PHASE1_COMPLETE_RECOVERY_PENDING', 'FINAL_NO_RECOVERY', 'PHASE1_FAILED')


class SafetyError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise SafetyError(reason)


def run_id(value):
    try:
        parsed = uuid.UUID(str(value))
        require(parsed.int != 0 and parsed.hex == value, 'INVALID_RUN_ID')
        return parsed.hex
    except (ValueError, AttributeError, TypeError):
        raise SafetyError('INVALID_RUN_ID')


def instant(value):
    try:
        iso = str(value).replace('Z', '+00:00')
        iso = re.sub(r'(\.\d{6})\d+(?=[+-])', r'\1', iso)
        result = datetime.fromisoformat(iso)
        require(result.tzinfo is not None, 'RUN_TIMESTAMP_NEEDS_TIMEZONE')
        return result.astimezone(timezone.utc)
    except (ValueError, TypeError):
        raise SafetyError('INVALID_RUN_TIMESTAMP')


def read_object(path):
    value = load_json(path, None)
    require(isinstance(value, dict), 'MISSING_OR_INVALID_JSON: ' + path.name)
    return value


def check_header(marker, expected_run, expected_start, project_path, phase, source_run='', now=None):
    run_id(expected_run)
    require(marker.get('Completed') is True, 'COMPLETION_NOT_COMMITTED')
    require(marker.get('RunId') == expected_run, 'COMPLETION_RUN_ID_MISMATCH')
    start = instant(expected_start)
    require(instant(marker.get('RunStartedUtc')) == start, 'COMPLETION_START_MISMATCH')
    end = instant(marker.get('CompletedAt'))
    require(start <= end <= (now or datetime.now(timezone.utc)) + timedelta(seconds=5), 'COMPLETION_TIME_OUTSIDE_RUN')
    require(project_path and logical_path(marker.get('ProjectPath', '')) == logical_path(project_path), 'COMPLETION_PROJECT_MISMATCH')
    allowed_phases = PHASE1_PHASES if phase == 'PHASE1' else ('PHASE2_COMPLETE',)
    require(marker.get('RecoveryPhase') in allowed_phases, 'COMPLETION_PHASE_MISMATCH')
    if phase == 'PHASE2':
        run_id(source_run)
        require(marker.get('SourceRunId') == source_run, 'COMPLETION_SOURCE_RUN_MISMATCH')
    code, status = marker.get('ExitCode'), marker.get('Status', '')
    require(type(code) is int and isinstance(status, str), 'COMPLETION_RESULT_INVALID')
    if code == 0:
        require(status in ('DONE_STEP7', 'DONE_STEP7_CLASSIFIED'), 'COMPLETION_STATUS_EXIT_MISMATCH')
    elif code == 22:
        require(status == 'PARTIAL_STEP7', 'COMPLETION_STATUS_EXIT_MISMATCH')
    else:
        require(status.startswith(('FAILED_STEP7', 'TODO_STEP7')), 'COMPLETION_STATUS_EXIT_MISMATCH')
    return code, status


def check_inputs(root, marker, names=INPUT_FILES):
    hashes = marker.get('InputHashes')
    require(isinstance(hashes, dict), 'COMPLETION_INPUT_HASHES_MISSING')
    for name in names:
        p = root / name
        require(p.is_file() and hashes.get(name) == file_hash(p), 'COMPLETION_INPUT_CHANGED: ' + name)


def check_queue(root, marker):
    count = marker.get('RecoveryQueueCount')
    require(type(count) is int and count >= 0, 'QUEUE_COUNT_INVALID')
    path = root / 'STEP7_RECOVERY_QUEUE.json'
    if not count:
        require(not path.exists(), 'UNEXPECTED_RECOVERY_QUEUE')
        require(marker.get('RecoveryPhase') == 'FINAL_NO_RECOVERY', 'QUEUE_PHASE_MISMATCH')
        return None
    require(marker.get('RecoveryPhase') == 'PHASE1_COMPLETE_RECOVERY_PENDING' and marker.get('ExitCode') == 22,
            'QUEUE_PHASE_MISMATCH')
    require(path.is_file() and file_hash(path) == marker.get('RecoveryQueueSha256'), 'QUEUE_HASH_MISMATCH')
    queue = read_object(path)
    require(queue.get('RunId') == marker['RunId'], 'QUEUE_RUN_ID_MISMATCH')
    require(instant(queue.get('RunStartedUtc')) == instant(marker['RunStartedUtc']), 'QUEUE_START_MISMATCH')
    created = instant(queue.get('GeneratedAt'))
    require(instant(marker['RunStartedUtc']) <= created <= instant(marker['CompletedAt']), 'QUEUE_TIME_OUTSIDE_RUN')
    require(logical_path(queue.get('ProjectPath', '')) == logical_path(marker['ProjectPath']), 'QUEUE_PROJECT_MISMATCH')
    require(isinstance(queue.get('Items'), list) and len(queue['Items']) == count, 'QUEUE_COUNT_MISMATCH')
    return queue


def completion(root, expected_run, expected_start, project_path, phase='PHASE1', source_run='', now=None):
    """A process exit or old EXPORT_SUMMARY is never evidence of this attempt's result."""
    try:
        marker = read_object(root / 'STEP7_EXPORT_COMPLETE.json')
        code, status = check_header(marker, expected_run, expected_start, project_path, phase, source_run, now)
        queue = None
        if code in (0, 22):
            check_inputs(root, marker)
            if phase == 'PHASE1':
                queue = check_queue(root, marker)
        return dict(allowed=True, status=status, reason='CURRENT_RUN_COMMITTED', exit_code=code,
                    needs_recovery=bool(queue), marker=marker)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return dict(allowed=False, status='FAILED_STEP7', reason=str(exc), needs_recovery=False, marker=None)


def queue_proof(root, source_run):
    """Explicitly resume one committed Phase1 generation, never whichever queue exists."""
    run_id(source_run)
    migration_marker = root / 'run_artifacts' / source_run / 'STEP7_MIGRATION_COMPLETE.json'
    if migration_marker.exists():
        from MigrationProof import migration_queue_proof
        return migration_queue_proof(root, source_run)
    marker = read_object(root / 'run_artifacts' / source_run / 'STEP7_EXPORT_COMPLETE.json')
    code, _ = check_header(marker, source_run, marker.get('RunStartedUtc'), marker.get('ProjectPath'), 'PHASE1')
    require(code == 22, 'RECOVERY_REQUIRES_COMMITTED_PHASE1_PENDING')
    # Phase2 legitimately changes status rows; owner inventory must remain the captured generation.
    check_inputs(root, marker, ('BLOCK_METADATA.csv', 'STEP7_PROGRAM_INSTANCES.csv'))
    queue = check_queue(root, marker)
    require(queue is not None, 'RECOVERY_QUEUE_EMPTY')
    return queue


def identity(row):
    return (row.get('ControllerId', ''), row.get('ProgramInstanceId', ''),
            re.sub(r'\s+', '', row.get('Block', '')).upper())


def protected(row):
    return (str(row.get('KnowHowProtection', '')).lower() == 'true' or
            str(row.get('IsEncrypted', '')).lower() == 'true' or
            row.get('Language', '').upper().startswith('F-') or row.get('Status') == 'PROTECTED')


def valid_status_inventory(root, status, programs):
    owners = {}
    for owner in programs:
        owners.setdefault((owner.get('ControllerId', ''), owner.get('ProgramInstanceId', '')), []).append(owner)
    seen = set()
    for row in status:
        cid, program, block = key = identity(row)
        if key in seen or not program or not re.fullmatch(r'(OB|FB|FC|DB|UDT)\d+', block):
            return False
        seen.add(key)
        if cid:
            continue
        # A program-level result with an explicitly unassigned CPU may coexist
        # with recovery of a different program. It never qualifies as a target.
        candidates = owners.get((cid, program), [])
        if len(candidates) != 1:
            return False
        owner = candidates[0]
        if (owner.get('IdentityStatus') != 'CONTROLLER_UNRESOLVED'
                or owner.get('ModuleReadStatus') != 'NULL_OR_UNASSIGNED'
                or str(owner.get('ModulePresent', '')).lower() != 'false'
                or not (owner.get('ProgramLogPath') or owner.get('ProgramGuid'))):
            return False
        path = Path(row.get('File', ''))
        directory = root / 'source' / 'controllers' / ('unresolved_' + program) / 'programs' / program
        if (not path.is_absolute() or not under(path, root)
                or path.resolve() != (directory / 'blocks' / (block + '.awl')).resolve()
                or logical_path(owner.get('SourceDirectory', '')) != logical_path(str(directory))):
            return False
    return True


def validate_target(root, candidate, metadata, programs):
    cid, program, block = identity(candidate)
    require(cid and program and re.fullmatch(r'(OB|FB|FC|DB|UDT)\d+', block), 'TARGET_IDENTITY_REQUIRED')
    owners = [p for p in programs if p.get('ControllerId') == cid and p.get('ProgramInstanceId') == program]
    blocks = [m for m in metadata if identity(m) == (cid, program, block)]
    require(len(owners) == len(blocks) == 1, 'TARGET_IDENTITY_NOT_UNIQUE')
    owner, meta = owners[0], blocks[0]
    require(owner.get('ProgramLogPath') or owner.get('ProgramGuid'), 'TARGET_PROGRAM_PROVENANCE_MISSING')
    require(owner.get('ModuleLogPath') or (str(owner.get('ModulePresent', '')).lower() == 'true' and owner.get('CpuIdentityKey')),
            'TARGET_CONTROLLER_PROVENANCE_MISSING')
    for row in (candidate, meta):
        if row.get('ProgramLogPath'):
            require(logical_path(row['ProgramLogPath']) == logical_path(owner.get('ProgramLogPath', '')), 'TARGET_PROGRAM_PATH_MISMATCH')
    require(not protected(meta) and not protected(candidate), 'PROTECTED_TARGET')
    directory = Path(owner.get('SourceDirectory', ''))
    actual = Path(candidate.get('File', ''))
    expected = directory / 'blocks' / (block + '.awl')
    require(directory.is_absolute() and actual.is_absolute() and actual.resolve() == expected.resolve() and under(actual, root),
            'CANONICAL_PATH_IDENTITY_MISMATCH')
    return dict(candidate, ControllerId=cid, ProgramInstanceId=program, Block=block,
                Program=owner.get('ProgramName', meta.get('Program', '')), ProgramIndex=owner.get('ProgramIndex', ''),
                ProgramLogPath=owner.get('ProgramLogPath', ''), Language=meta.get('Language', ''), File=str(expected))


def resolve_probe(root, cid, program, block, status, items, metadata, programs, display_name=''):
    require(cid and program and block, 'EXPLICIT_PROBE_REQUIRES_CONTROLLER_PROGRAM_BLOCK')
    key = identity(dict(ControllerId=cid, ProgramInstanceId=program, Block=block))
    matches = [r for r in status if identity(r) == key]
    queued = [r for r in items if identity(r) == key]
    require(len(matches) <= 1 and len(queued) <= 1, 'EXPLICIT_PROBE_AMBIGUOUS')
    require(matches or queued, 'EXPLICIT_PROBE_NOT_FOUND')
    if matches and queued:
        require(logical_path(matches[0].get('File', '')) == logical_path(queued[0].get('File', '')), 'EXPLICIT_PROBE_CONFLICT')
    candidate = validate_target(root, (matches or queued)[0], metadata, programs)
    if display_name:
        require(candidate['Program'] == display_name, 'EXPLICIT_PROBE_DISPLAY_MISMATCH')
    return dict(candidate, Rank=0)


def recovery_plan(root, source_run, cid='', program='', block='', display_name='', selection_file=''):
    """Validate all selected recovery/probe identities before a controller can create COM workers."""
    try:
        queue = queue_proof(root, source_run)
        meta, status, programs = (read_csv(root / name) for name in INPUT_FILES)
        items = queue['Items']
        if selection_file:
            from PrepareTargetedRecovery import validate_selection
            items = validate_selection(root, source_run, Path(selection_file), queue)
        require(len({identity(r) for r in items}) == len(items), 'DUPLICATE_RECOVERY_TARGET')
        for target in items:
            validate_target(root, target, meta, programs)
            matching_status = [r for r in status if identity(r) == identity(target)]
            if len(matching_status) == 1:
                require(logical_path(matching_status[0].get('File','')) == logical_path(target.get('File','')), 'QUEUED_STATUS_PATH_CONFLICT')
        scoped_status = [r for r in status if all(identity(r))] if queue.get('Origin') == 'OFFLINE_LEGACY_MIGRATION' else status
        require(valid_status_inventory(root, scoped_status, programs), 'STATUS_IDENTITY_AMBIGUOUS')
        if any((cid, program, block, display_name)):
            if selection_file:
                require(identity(dict(ControllerId=cid, ProgramInstanceId=program, Block=block)) in {identity(r) for r in items}, 'EXPLICIT_PROBE_OUTSIDE_SELECTION')
            candidates = [resolve_probe(root, cid, program, block, status, items, meta, programs, display_name)]
        else:
            candidates, seen = [], set()
            for candidate in (items if selection_file else status + items):
                if identity(candidate) in seen or (not selection_file and candidate in status and not candidate.get('Status', '').startswith('OK_')):
                    continue
                try:
                    row = validate_target(root, candidate, meta, programs)
                except (OSError, ValueError):
                    continue
                if row['Language'].upper() == 'SCL':
                    continue
                kind = re.sub(r'\d+', '', row['Block'])
                rank = {'DB': 10, 'FC': 20, 'FB': 30, 'OB': 40, 'UDT': 50}[kind]
                if not candidate.get('Status', '').startswith('OK_'):
                    rank += 100
                candidates.append(dict(row, Rank=rank)); seen.add(identity(row))
            candidates = sorted(candidates, key=lambda r: (r['Rank'], identity(r)))[:3]
        return dict(allowed=True, source_run_id=source_run, queue_sha256=file_hash(root / 'STEP7_RECOVERY_QUEUE.json'),
                    selected_items=items, origin=queue.get('Origin','PHASE1'), probe_candidates=candidates, reason='COMMITTED_QUEUE_AND_SCOPED_TARGETS', full_step7_exports=0)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return dict(allowed=False, source_run_id=source_run, probe_candidates=[], reason=str(exc), full_step7_exports=0)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='command', required=True)
    p = sub.add_parser('completion')
    p.add_argument('--out-dir', required=True); p.add_argument('--run-id', required=True)
    p.add_argument('--run-started-utc', required=True); p.add_argument('--project-path', required=True)
    p.add_argument('--phase', choices=('PHASE1', 'PHASE2'), required=True); p.add_argument('--source-run-id', default='')
    args = ap.parse_args(argv)
    result = completion(Path(args.out_dir).resolve(), args.run_id, args.run_started_utc, args.project_path, args.phase, args.source_run_id)
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result['allowed'] else 20


if __name__ == '__main__':
    raise SystemExit(main())
