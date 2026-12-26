"""Bounded, read-only observations of coordinator journals; never native execution."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_TAIL_BYTES = 128 * 1024
MAX_TAIL_ROWS = 128


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _guard(path, root):
    path, root = Path(path).absolute(), Path(root).absolute()
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('PROGRESS_PATH_BOUNDARY')
    for part in (path, *path.parents):
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise ValueError('PROGRESS_REPARSE_PATH')
        if part == root:
            break
    return path


@contextmanager
def _shared_open(path):
    """Permit the Windows writer to atomically replace a snapshot while it is read."""
    if os.name != 'nt':
        with open(path, 'rb') as stream:
            yield stream
        return
    import msvcrt
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, 0x1 | 0x2 | 0x4, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    with os.fdopen(descriptor, 'rb') as stream:
        yield stream


def _json(path, root, maximum=MAX_JSON_BYTES):
    path = _guard(path, root)
    with _shared_open(path) as stream:
        before = os.fstat(stream.fileno())
        if before.st_size > maximum:
            raise ValueError('PROGRESS_JSON_SIZE_LIMIT')
        data = stream.read(before.st_size + 1)
        after = os.fstat(stream.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or len(data) != before.st_size:
        raise ValueError('PROGRESS_JSON_CHANGED_DURING_READ')
    value = json.loads(data.decode('utf-8-sig'))
    if not isinstance(value, dict):
        raise ValueError('PROGRESS_JSON_OBJECT_REQUIRED')
    return value, hashlib.sha256(data).hexdigest()


def _optional(path, root, diagnostics):
    try:
        return _json(path, root, 512 * 1024)[0]
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, UnicodeError) as error:
        diagnostics.append(path.name + ': ' + str(error))
        return {}


def _tail(path, root, diagnostics):
    """Read only the last bounded bytes/rows and ignore a partially appended line."""
    try:
        path = _guard(path, root)
        with _shared_open(path) as stream:
            size = os.fstat(stream.fileno()).st_size
            start = max(0, size - MAX_TAIL_BYTES)
            stream.seek(start)
            data = stream.read(min(size, MAX_TAIL_BYTES))
        if start:
            data = data.partition(b'\n')[2]
        rows = []
        for line in data.splitlines(keepends=True)[-MAX_TAIL_ROWS:]:
            if not line.endswith(b'\n') or len(line) > 64 * 1024:
                continue
            try:
                row = json.loads(line.decode('utf-8-sig'))
                if isinstance(row, dict):
                    rows.append(row)
            except (ValueError, UnicodeError):
                continue
        return rows
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        diagnostics.append(path.name + ': ' + str(error))
        return []


def _number(value):
    return value if type(value) is int and value >= 0 else None


def _phase(run_state, item, bulk, active):
    guard = item.get('watchdog') or {}
    code = guard.get('worker_exit_code')
    if guard.get('timed_out') or guard.get('resource_abort_reason') or (type(code) is int and code != 0):
        return 'failed', 'UNHEALTHY_NATIVE_PROCESS'
    if str(run_state).startswith('ABORTED') or str(item.get('run_state', '')).startswith('ABORTED'):
        return 'blocked', str(run_state)
    if item.get('run_state') in ('FAILED', 'TIMED_OUT'):
        return 'failed', item.get('run_state')
    terminal = run_state != 'RUNNING' and item.get('run_state') != 'RUNNING'
    if terminal:
        status = bulk.get('stop_reason') or item.get('status') or run_state
        if item.get('status') in ('OPEN_FAILED', 'EXPORT_FAILED', 'TIMEOUT'):
            return 'failed', status
        if item.get('status') in ('PROTECTED', 'VERSION_UNAVAILABLE'):
            return 'blocked', status
        partial = (run_state != 'COMPLETED' or item.get('gap_count', 0) or
                   bulk.get('all_project_api_complete') is False or
                   status in ('BOUNDED_OPERATION_LIMIT', 'QUEUE_CLOSED_WITH_EXPLICIT_GAPS'))
        return ('partial' if partial else 'completed'), status
    phase = str(active.get('phase') or active.get('operation') or '').upper()
    for needle, stage in (('CLEAN', 'cleanup'), ('SEAL', 'sealing'), ('VALID', 'validation'),
                          ('EXPORT', 'exporting'), ('SCAN', 'inventory'), ('COLLECTION', 'inventory'),
                          ('NAME', 'inventory'), ('NAVIGAT', 'inventory'), ('RESOLVE', 'inventory')):
        if needle in phase:
            return stage, 'RUNNING'
    return 'preparing', 'RUNNING'


def _unavailable(error, path):
    message = str(error)
    return {'schema_version': 1, 'id': 'progress-unavailable', 'project_id': '',
            'name': 'Журнал координатора', 'status': 'LIVE_OBSERVATION_TRANSIENTLY_UNAVAILABLE',
            'stage': 'unknown', 'diagnostic': message, 'diagnostics': [message],
            'evidence': [str(path)], 'mutable': True, 'sealed': False, 'whole_project_complete': False,
            'processed': None, 'total': None, 'remaining': None, 'percent': None,
            'successful': None, 'errors': None, 'skipped': None, 'eta_seconds': None,
            'eta_label': 'Время завершения неизвестно', 'observed_utc': _utc()}


def read_progress(workspace: Path) -> list[dict]:
    """Observe at most six jobs in LAST_CANARY, without importing coordinator code.

    This function performs bounded I/O and belongs in the GUI background worker.
    Every result is a mutable, unsealed observation, including terminal journals.
    """
    workspace = Path(workspace).absolute()
    if workspace.name.casefold() == 'factory_exporter_desktop':
        workspace = workspace.parent
    lab = workspace / 'KT4_TIA_LAB'
    pointer = lab / 'logs' / 'LAST_CANARY.json'
    try:
        last, _ = _json(pointer, lab, 64 * 1024)
    except FileNotFoundError:
        return []
    except (OSError, ValueError, UnicodeError) as error:
        return [_unavailable(error, pointer)]
    try:
        run = _guard(Path(last['run_directory']), lab / 'runs')
        result, result_sha = _json(run / 'TIA_CANARY_RESULTS.json', run, 2 * 1024 * 1024)
        items = result.get('results', [])
        if not isinstance(items, list) or len(items) > 6:
            raise ValueError('PROGRESS_JOB_COUNT_LIMIT')
        if not items and result.get('run_state') == 'RUNNING':
            coverage = result.get('coverage', [])
            if not isinstance(coverage, list) or len(coverage) > 6:
                raise ValueError('PROGRESS_COVERAGE_COUNT_LIMIT')
            items = [{'descriptor_id': entry.get('descriptor_id', ''), 'run_state': 'RUNNING',
                      'status': 'PREPARING', 'source': ''} for entry in coverage if isinstance(entry, dict)]
            if not items:
                items = [{'descriptor_id': '', 'run_state': 'RUNNING', 'status': 'PREPARING'}]
        rows = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError('PROGRESS_JOB_OBJECT_REQUIRED')
            did = str(item.get('descriptor_id', ''))
            for key in ('watchdog', 'object_status_counts'):
                if item.get(key) is not None and not isinstance(item[key], dict):
                    raise ValueError('PROGRESS_NESTED_OBJECT_REQUIRED:' + key)
            job = _guard(Path(item['job_directory']), run) if item.get('job_directory') else None
            diagnostics = []
            checkpoint = _optional(job / 'bulk_checkpoint.json', run, diagnostics) if job else {}
            bulk = _optional(job / 'bulk_session_result.json', run, diagnostics) if job else {}
            active = _optional(job / 'active_operation.json', run, diagnostics) if job else {}
            ownership = _optional(job / 'portal_ownership.json', run, diagnostics) if job else {}
            memory = _tail(job / 'memory_samples.jsonl', run, diagnostics) if job else []
            events = _tail(job / 'events.jsonl', run, diagnostics) if job else []
            failures = _tail(job / 'errors.jsonl', run, diagnostics) if job else []
            processed = _number(bulk.get('completed_operations', checkpoint.get('completed_operations')))
            queued = _number(bulk.get('remaining_in_process', checkpoint.get('queued_tasks')))
            finite = bulk.get('export_phase_scheduled') is True and processed is not None and queued is not None
            total = processed + queued if finite else None
            percent = (100.0 * processed / total) if total else None
            stage, status = _phase(result.get('run_state', ''), item, bulk, active)
            guard = item.get('watchdog') or {}
            empty_job = guard.get('assigned_processes_terminated') is True and guard.get('job_process_ids_after') == []
            active_run = result.get('run_state') == 'RUNNING' and item.get('run_state') == 'RUNNING'
            sessions = 0 if empty_job else (1 if active_run and ownership.get('assigned_to_guardian_job') is True else None)
            memory_row = next((v for v in reversed(memory) if _number(v.get('used_bytes')) is not None), {})
            object_counts = item.get('object_status_counts') or {}
            pin = last.get('results_sha256')
            rows.append({'schema_version': 1, 'id': run.name + ':' + did, 'project_id': did,
                'name': Path(str(item.get('source', did))).name, 'source': item.get('source', ''),
                'run': str(run), 'job': str(job) if job else '', 'status': status, 'stage': stage,
                'operation': active.get('phase') or active.get('operation') or '',
                'operation_id': active.get('operation_id'), 'native_path': active.get('native_path', ''),
                'processed': processed, 'completed_operations': processed, 'total': total,
                'remaining': queued if finite else None, 'known_queued_tasks': queued,
                'percent': percent, 'denominator_known': finite,
                'denominator_scope': 'SUPPORTED_ELIGIBLE_OPERATIONS_ONLY' if finite else 'UNKNOWN_DURING_DISCOVERY',
                'progress_label': 'Поддерживаемые операции' if finite else 'Инвентаризация — объём работ уточняется',
                'successful': _number(object_counts.get('EXPORTED')), 'errors': _number(item.get('error_count')),
                'skipped': None, 'gap_count': _number(item.get('gap_count')),
                'export_attempts': _number(bulk.get('native_export_attempts', checkpoint.get('export_attempts'))),
                'eta_seconds': None, 'eta_label': 'Время завершения неизвестно',
                'eta_basis': 'NO_COMPARABLE_OPERATION_HISTORY_OR_UNKNOWN_DENOMINATOR',
                'memory_bytes': memory_row.get('used_bytes'), 'memory': memory_row,
                'portal_sessions': sessions, 'portal_sessions_basis': 'JOURNAL_OWNERSHIP_SNAPSHOT_NOT_OS_RECHECK',
                'checkpoint': {'path': str(job / 'bulk_checkpoint.json'), 'data': checkpoint} if checkpoint else {},
                'source_unchanged': item.get('source_unchanged'), 'cleanup_proven': guard.get('portal_cleanup_proven'),
                'mutable': True, 'sealed': False, 'trust': 'LIVE_UNSEALED_JOURNAL_OBSERVATION',
                'whole_project_complete': False, 'observed_utc': _utc(),
                'pointer_pin_state': 'MATCH' if pin == result_sha else ('CHANGED_LIVE_SNAPSHOT' if pin else 'NO_PIN'),
                'recent_events': events[-20:], 'recent_errors': failures[-20:], 'diagnostics': diagnostics,
                'evidence': [str(pointer), str(run / 'TIA_CANARY_RESULTS.json')],
                'metadata': {'run_state': result.get('run_state'), 'bulk': bulk, 'worker_exit_code': guard.get('worker_exit_code')}})
        return rows
    except (KeyError, TypeError, OSError, ValueError, UnicodeError) as error:
        return [_unavailable(error, pointer)]