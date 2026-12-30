"""Direct TIA project export through the versioned worker and native audit."""

import json
import os
import shutil
import stat
import uuid
from collections import Counter
from pathlib import Path

from .base import NeedsUserAction, StopRequested
from ..contracts import TIA_PROJECT_PROFILES, identity_key, validate_request
from ..files import (atomic_json, digest, no_links, read_json, relative_posix, shared_read,
                     source_path, within, validate_source_workspace)
from ..native_context import native_job_relative, source_manifest_pin
from ..native_execution import helpers, worker_lease
from ..tia_bulk_observations import project as project_observations
from ..tia_xml_attempts import JOURNAL, SCOPE, read_attempts
from ..tia_v17 import (API_ASSEMBLIES, DLL_NAMES, direct_open_payload, direct_path_matches, direct_source_manifest, direct_source_matches, direct_worker_pin,
                       load_environment, reviewed_source, validate_container, verify_direct_source)

REPORT_LIMIT = 128 * 1024**2
SUPPLEMENT_TOPICS = ('HARDWARE_CAX', 'HMI_SCREENS', 'HMI_TAGS', 'HMI_CONNECTIONS', 'HMI_ALARMS',
                     'HMI_TEXT_LISTS', 'HMI_SCRIPTS', 'HMI_RECIPES', 'PLC_BLOCKS', 'PLC_TAGS')
TOPIC_NAMES = {'HARDWARE_CAX': 'Аппаратная конфигурация CAx', 'HMI_SCREENS': 'Экраны HMI',
               'HMI_TAGS': 'Теги HMI', 'HMI_CONNECTIONS': 'Соединения HMI', 'HMI_ALARMS': 'Сообщения HMI',
               'HMI_TEXT_LISTS': 'Текстовые списки HMI', 'HMI_SCRIPTS': 'Скрипты HMI',
               'HMI_RECIPES': 'Рецепты HMI', 'PLC_BLOCKS': 'Блоки и типы PLC', 'PLC_TAGS': 'Теги PLC'}


def interrupted_export(cleanup):
    operation = cleanup.get('active_operation') or {}
    return cleanup.get('timed_out') is True and operation.get('phase') not in (
        None, 'LOAD_API', 'VALIDATE_API_CONTRACT', 'PORTAL_START', 'PORTAL_REGISTRATION', 'OPEN')


def native_open_issue(job):
    try:
        with shared_read(job/'errors.jsonl') as stream:
            for line in stream.readlines(2 * 1024**2):
                row = json.loads(line)
                if row.get('status') != 'OPEN_FAILED':
                    continue
                message = str(row.get('message') or '').casefold()
                for text, code in (
                    ('required project elements are missing', 'TIA_V17_REQUIRED_ELEMENTS_MISSING'),
                    ('project must be upgraded', 'TIA_PROJECT_UPGRADE_REQUIRED'),
                    ('compatibility error', 'TIA_PROJECT_INCOMPATIBLE'),
                    ('cannot be a specific path', 'TIA_PROJECT_PATH_ALIAS_UNSUPPORTED'),
                    ('is too long', 'TIA_PROJECT_PATH_TOO_LONG')):
                    if text in message:
                        return code
    except (OSError, ValueError, TypeError):
        return None
    return None


def native_worker_failure(job):
    """Read the last ``WORKER_FATAL`` record from a TIA job's ``errors.jsonl`` tail.

    Args:
        job: Path to the native TIA run directory containing ``errors.jsonl``.

    Returns:
        dict with truncated ``exception_type`` / ``message`` (up to 512 chars)
        and ``hresult`` (int) from the latest job-level ``WORKER_FATAL`` row,
        or ``None`` if absent, unreadable, non-regular, or symlinked.

    Reads only the final 32 KiB via ``no_links``/``S_ISREG``/``shared_read`` so
    per-object event rows are never published as job-level status evidence.
    """
    limit = 32 * 1024
    try:
        path = within(no_links(job), 'errors.jsonl')
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        with shared_read(path) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                return None
            offset = max(0, info.st_size - limit)
            stream.seek(offset)
            tail = stream.read(limit)
    except (OSError, RuntimeError, ValueError):
        return None
    if offset and b'\n' in tail:
        tail = tail.partition(b'\n')[2]
    for line in reversed(tail.splitlines()):
        try:
            row = json.loads(line)
        except (UnicodeError, ValueError, RecursionError):
            continue
        if isinstance(row, dict) and row.get('code') == 'WORKER_FATAL':
            return {key: value[:512] if isinstance(value, str) else value
                    for key in ('exception_type', 'message', 'hresult')
                    if isinstance(value := row.get(key), (str, int))}
    return None


def completed_cleanup(cleanup, *, os_quiescent=False):
    return (cleanup.get('assigned_processes_terminated') is True
            and cleanup.get('job_process_ids_after') == []
            and (cleanup.get('pre_registration_portal_cleanup_unknown') is False or os_quiescent))


def native_limits(total_memory, *, supplementary, overrides=None):
    """Derive system limits from this computer; accept explicit operation budgets.

    Workstations with <= 10 GiB total RAM use tighter validated headroom (~1 GiB
    free RAM required instead of ~2.6 GiB) so TIA exports remain usable while
    preserving resource_guard invariants and full 16+ GiB behavior unchanged.
    """
    if total_memory <= 10 * 1024**3:
        ceiling = total_memory
        stop = ceiling - 500_000_000
        worker_min = 256_000_000
        margin = 256_000_000
        worker_max = min(10_000_000_000, stop)
    else:
        ceiling = total_memory - 500_000_000
        stop = ceiling - 750_000_000
        worker_min = 1_000_000_000
        margin = 500_000_000
        worker_max = min(10_000_000_000, stop)
    result = {'system_memory_ceiling_bytes': ceiling, 'system_memory_stop_bytes': stop,
            'worker_job_memory_max_bytes': worker_max, 'worker_job_memory_min_bytes': worker_min,
            'memory_safety_margin_bytes': margin,
            'worker_total_timeout_seconds': 300 if supplementary else 3600,
            'worker_open_timeout_seconds': 180, 'worker_operation_timeout_seconds': 60,
            'cleanup_timeout_seconds': 12}
    options=overrides or {}
    for option,name in {'tia_worker_memory_max_bytes':'worker_job_memory_max_bytes',
        'tia_worker_memory_min_bytes':'worker_job_memory_min_bytes','tia_total_timeout_seconds':'worker_total_timeout_seconds',
        'tia_open_timeout_seconds':'worker_open_timeout_seconds','tia_operation_timeout_seconds':'worker_operation_timeout_seconds'}.items():
        if option in options:result[name]=options[option]
    return result


def partial_cax_members(report):
    result = {}
    for member in report['files']:
        path = Path(member['relative_path'])
        if (path.name in ('hardware.aml', 'native_cax.log') and path.parts[0] == 'raw'
                and member['integrity_verified'] and member['size_bytes']
                and member.get('xml', {}).get('well_formed') is not False
                and member['claims'] and all(claim.get('claim') == 'partial_raw_files' for claim in member['claims'])):
            result[path.as_posix()] = member['sha256'], member['size_bytes']
    return result


def progress_reader(job, emit, *, bulk=False):
    offset = 0
    counts = Counter()
    previous = {}
    protected = set()
    hardware = set()
    journal = job / ('bulk_object_observations.jsonl' if bulk else 'objects.jsonl')
    last = None
    phases = {'LOAD_API': 'TIA_START', 'VALIDATE_API_CONTRACT': 'TIA_START',
              'PORTAL_START': 'TIA_PORTAL_START', 'PORTAL_REGISTRATION': 'TIA_START',
              'OPEN': 'TIA_OPEN', 'CAX_SERVICE': 'TIA_HARDWARE', 'CAX_EXPORT': 'TIA_HARDWARE'}

    def sample(operation):
        nonlocal offset, last
        try:
            with shared_read(journal) as stream:
                stream.seek(offset)
                for line in stream:
                    if not line.endswith(b'\n'):
                        break
                    try:
                        entry = json.loads(line)
                        status = entry['status']
                        uid = entry['object_id']
                        if not isinstance(uid, str) or not uid:
                            break
                        prior = previous.get(uid)
                        if bulk and prior == 'EXPORTED' and status == 'INVENTORIED_ONLY':
                            status = prior
                        if prior is not None:
                            counts[prior] -= 1
                        previous[uid] = status
                        if entry.get('role')=='NATIVE_HARDWARE_EXPORT':hardware.add(uid)
                        if entry.get('know_how_protected') is True:
                            protected.add(uid)
                        counts[status] += 1
                    except (ValueError, KeyError):
                        break
                    offset = stream.tell()
        except OSError:
            pass
        if operation is not None:
            phase = phases.get(operation['phase'], 'TIA_EXPORT')
            row = operation.get('object_record') or {}
            current = row.get('name') or (row.get('attributes') or {}).get('Name')
            current = current if isinstance(current, str) else ''
            protected_counts = Counter(previous[uid] for uid in protected|hardware)
            public = dict(schema='factory-tia-public-counts-v1', evidence='OBSERVED_NATIVE_JOURNAL',
                          total=None, remaining=None, unit='объектов TIA', protected_excluded=len(protected),
                          success=counts['EXPORTED']-protected_counts['EXPORTED'],
                          errors=counts['EXPORT_FAILED']-protected_counts['EXPORT_FAILED'],
                          skipped=counts['UNSUPPORTED']-protected_counts['UNSUPPORTED'])
            xml_journal=job/JOURNAL
            if xml_journal.is_file():
                try:
                    with shared_read(xml_journal) as stream:
                        data=stream.read(REPORT_LIMIT+1)
                    if len(data)>REPORT_LIMIT:raise ValueError('TIA_XML_JOURNAL_LIMIT')
                    projection=read_attempts(data)
                    attempted={oid for oid,_ in projection['attempted']}
                    hidden=protected|{oid for oid,_ in projection['protected']}
                    success={oid for oid,_ in projection['succeeded']}-hidden
                    failed={oid for oid,_ in projection['failed']}-success-hidden
                    public.update(scope=SCOPE,success=len(success),errors=len(failed),
                                  protected_excluded=len(hidden),
                                  skipped=len({uid for uid,status in previous.items()
                                               if status=='UNSUPPORTED'}-attempted-hidden))
                except (OSError,ValueError,KeyError,TypeError,UnicodeError):
                    public.update(scope=SCOPE,success=None,errors=None,skipped=None)
            state = phase, current, sum(counts.values()), tuple(public.items())
            if state != last:
                emit(phase=phase, current_object=current, current_object_name=current,
                     current_object_path=operation.get('native_path'), processed=state[2], exported=public['success'],
                     errors=public['errors'], tia_public_counts=public, progress_unit='объекты TIA')
                last = state

    return sample


def project_bulk_observations(job):
    """Project raw bulk JSONL observations into canonical ``objects.jsonl`` + proof."""
    original = job / 'bulk_object_observations.jsonl'
    if not original.is_file():
        return
    with original.open(encoding='utf-8-sig') as stream:
        objects, transitions = project_observations(stream)
    canonical = job / 'objects.jsonl'
    with canonical.open('x', encoding='utf-8') as stream:
        for row in objects:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    atomic_json(job / 'BULK_OBJECT_PROJECTION.json',
                {'original_sha256': digest(original), 'projected_sha256': digest(canonical),
                 'objects': len(objects), 'transitions': len(transitions)}, immutable=True)


class TiaV17Adapter:
    kind = 'NATIVE'

    def __init__(self, workspace):
        self.workspace = source_path(workspace)
        self.cleanup_confirmed = True
        self.native_calls = 0

    def _source(self, request):
        doc = validate_request(request)
        if doc['profile'] not in TIA_PROJECT_PROFILES:
            raise ValueError('TIA_V17_PROJECT_REQUEST_REQUIRED')
        source = doc['source']
        path = validate_container(source['path'], source['exact_version'])
        validate_source_workspace(self.workspace,path)
        if doc['identity'].get('scope')!='PROJECT_ONLY':
            reviewed_source(self.workspace,path,source['descriptor_id'],identity_key(doc))
        from ..settings import effective_settings_for_source
        eff = effective_settings_for_source(self.workspace, str(path))
        if eff.verification_policy.get('source_freshness_check', 'strict') != 'skip':
            if digest(path) != source['expected_sha256']:
                raise ValueError('TIA_V17_SOURCE_CHANGED_REFRESH')
        return path

    def preflight(self, request):
        try:
            direct_open_payload(self._source(request))
            load_environment(self.workspace, direct=True, generation=request['source']['exact_version'])
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            return {'eligible': False, 'reasons': [str(error)], 'native_calls': 0}
        return {'eligible': True, 'reasons': [], 'native_calls': 0}

    def execute(self, request, emit, stop_requested):
        result = self._execute_topic(request, emit, stop_requested)
        if (result['limit_reason'] not in ('JOB_MEMORY_EARLY_STOP_THRESHOLD', 'SYSTEM_MEMORY_STOP_THRESHOLD')
                or request.get('source', {}).get('exact_version') == '13'):
            result['native_calls'] = self.native_calls
            return result
        supplement = {}
        for topic in SUPPLEMENT_TOPICS:
            try:
                part = self._execute_topic(request, emit, stop_requested, topic=topic)
            except StopRequested:
                raise
            except (ValueError, RuntimeError, OSError) as error:
                if not self.cleanup_confirmed or 'SOURCE_CHANGED' in str(error) or 'CONTAINER_CHANGED' in str(error):
                    raise
                supplement[topic] = {'error': str(error)[:512]}
                continue
            result['files'].extend(part['files'])
            result['reports'].extend(part['reports'])
            result['verified_objects'] = sorted(set(result['verified_objects']) | set(part['verified_objects']))
            result['partial_cax_files'].extend(part['partial_cax_files'])
            supplement[topic] = {'verified': len(part['verified_objects']), 'limit_reason': part['limit_reason']}
        result['classified']['supplement'] = supplement
        result['classified']['succeeded'] = len(result['verified_objects'])
        result['native_calls'] = self.native_calls
        emit(exported=len(result['verified_objects']))
        return result

    def _execute_topic(self, request, emit, stop_requested, *, topic=None):
        generation = request['source']['exact_version']
        source = self._source(request)
        (worker, worker_sha), api = load_environment(self.workspace, direct=True, generation=generation)
        core, guard, auditor, inspector, review = helpers()
        from resource_guard import admission, system_memory
        from ..settings import effective_settings_for_source
        ws_settings = effective_settings_for_source(self.workspace, str(source))
        options = ws_settings.resource_limits
        limits = native_limits(system_memory()['total_bytes'], supplementary=topic is not None, overrides=options)
        if ws_settings.allow_low_memory:
            # Operator explicitly confirmed continuing under low RAM (< 1 GiB);
            # keep WinJob process-tree isolation and timeouts without premature RAM abort.
            limits.pop('system_memory_stop_bytes', None)
        else:
            admission(limits)
        root = self.workspace
        lab = within(root, 'KT4_TIA_LAB')
        lock = within(lab, 'logs/execution.lock')
        lock.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(lab).free < options.get('disk_reserve_bytes',256*1024**2):
            raise OSError('NATIVE_DISK_RESERVE')
        run = native_job_relative(uuid.uuid4().hex[:12])
        job = within(root, run)
        source_doc = request['source']
        entry = {'full_path': str(source), 'container_root': str(source.parent),
                 'sha256': source_doc['expected_sha256'], 'kind': 'PROJECT',
                 'descriptor_id': source_doc['descriptor_id'], 'project_key': source_doc['descriptor_id'],
                 'asset_uuid': identity_key(request),
                 'identity_scope':request['identity'].get('scope','PHYSICAL_ASSET'),
                 'authoritative': request['identity'].get('authoritative') is True}
        engineering, hmi = [api[name] for name in DLL_NAMES]
        with core.execution_lock(lock), worker_lease(worker, worker_sha):
            if stop_requested():
                raise StopRequested('TIA_V17_STOP_BEFORE_LAUNCH')
            before_os = inspector.processes()
            review.assert_quiescent(before_os, set())
            job.mkdir(parents=True)
            emit(phase='TIA_SOURCE', tia_native_run=run, native_launch_attempted=False,
                 current_program=TOPIC_NAMES.get(topic, ''), current_object='')
            atomic_json(job / 'OS_BEFORE.json', before_os)
            before = direct_source_manifest(source)
            if (ws_settings.verification_policy.get('source_freshness_check', 'strict') != 'skip'
                    and not direct_source_matches(before, source_doc['container_manifest_sha256'])):
                raise ValueError('TIA_V17_CONTAINER_CHANGED_REFRESH')
            atomic_json(job / 'SOURCE_BEFORE.json', before)
            if stop_requested():
                raise StopRequested('TIA_V17_STOP_BEFORE_LAUNCH')
            export_profile = 'COMPACT' if source_doc.get('tia_mode') == 'compact' else 'FULL'
            payload = {'workspace_root':str(root), 'descriptor_id': entry['descriptor_id'], 'descriptor_sha256': entry['sha256'],
                       **direct_open_payload(source), 'kind': 'PROJECT',
                       'traversal_scope': 'SOFTWARE' if topic and topic!='HARDWARE_CAX' else 'FULL',
                       'software_topic': topic if topic and topic!='HARDWARE_CAX' else 'ALL',
                       'export_profile': export_profile,
                       'expected_version': generation, 'portal_generation': generation, 'api_id': 'local-v'+generation+'-direct',
                       'engineering_dll_path': engineering['path'], 'engineering_dll_sha256': engineering['sha256'],
                       'assembly_version': API_ASSEMBLIES[generation], 'hmi_dll_path': hmi['path'],
                       'hmi_dll_sha256': hmi['sha256'], 'hmi_assembly_version': API_ASSEMBLIES[generation],
                        'max_native_objects':1 if topic=='HARDWARE_CAX' else options.get('max_native_objects',12000),
                        'max_navigation_depth':options.get('max_navigation_depth',96)}
            if generation == '13':
                payload['campaign'] = {
                    'descriptor_id': entry['descriptor_id'], 'source_sha256': entry['sha256'],
                    'tasks': [{'action': 'SCAN', 'route': []}], 'known_task_keys': [], 'skip_export_ids': [],
                    'bulk_first': True, 'bulk_operation_limit': 8192, 'bulk_checkpoint_every': 16,
                }
            self.cleanup_confirmed = False
            emit(phase='TIA_START', native_launch_attempted=True)
            try:
                self.native_calls += 1
                cleanup = guard.run_guarded(worker, job, payload, limits, stop_requested=stop_requested,
                                            progress=progress_reader(job, emit, bulk=generation == '13'))
            finally:
                after = verify_direct_source(before, source)
                atomic_json(job / 'SOURCE_AFTER.json', after)
            after_os = inspector.processes()
            atomic_json(job / 'OS_AFTER.json', after_os)
            review.assert_quiescent(after_os, set())
            self.cleanup_confirmed = completed_cleanup(cleanup, os_quiescent=True)
            emit(native_cleanup_proven=self.cleanup_confirmed)
        if cleanup.get('stopped'):
            raise StopRequested('TIA_V17_STOPPED')
        if not self.cleanup_confirmed:
            raise RuntimeError('TIA_V17_CLEANUP_UNPROVEN')
        if not after['source_unchanged']:
            raise RuntimeError('TIA_V17_SOURCE_CHANGED_DURING_EXPORT' +
                               (': ' + after['error'] if after.get('error') else ''))
        interrupted = interrupted_export(cleanup)
        if not interrupted and (cleanup.get('timed_out') or cleanup.get('worker_exit_code') != 0):
            # Only the primary export owns job-level status; supplementary memory-fallback
            # topics report their own errors under supplement[topic] without failing the job.
            if topic is None and (failure := native_worker_failure(job)):
                emit(worker_exception=failure)
            issue = native_open_issue(job)
            if issue:
                raise NeedsUserAction(issue)
            raise RuntimeError(cleanup.get('timeout_reason') or 'TIA_V17_WORKER_FAILED')
        if not cleanup.get('portal_cleanup_proven'):
            raise RuntimeError('TIA_V17_PORTAL_SESSION_NOT_PROVEN')
        if generation == '13':
            project_bulk_observations(job)
        if interrupted:
            core.normalize_worker(job, entry, forced_status='TIMEOUT', interrupted_operation=cleanup.get('active_operation'))
            emit(phase='TIA_AUDIT')
            return self._collect(job, request, cleanup, auditor, None, worker_sha, topic=topic)
        worker_result = read_json(job / 'worker_result.json')
        if not all(type(worker_result.get(k)) is int and worker_result[k] == 0 for k in
                   ('source_writes', 'project_save_calls', 'project_compile_calls', 'download_calls')):
            raise RuntimeError('TIA_V17_NO_WRITE_PROOF_REQUIRED')
        emit(phase='TIA_AUDIT')
        return self._collect(job, request, cleanup, auditor, worker_result, worker_sha, topic=topic)

    def _collect(self, job, request, cleanup, auditor, worker_result, worker_sha, *, topic=None):
        atomic_json(job / 'TIA_CANARY_RESULTS.json', {'run_state': 'FINISHED', 'results': [{
            'job_directory': str(job), 'descriptor_id': request['source']['descriptor_id'],
            'source_unchanged': True, 'watchdog': cleanup}]})
        auditor.LAB = within(self.workspace, 'KT4_TIA_LAB')
        try:
            audit_path = auditor.audit(job)
        finally:
            auditor.LAB = Path(auditor.__file__).resolve().parents[1]
        evidence = read_json(audit_path, REPORT_LIMIT)['jobs'][0]
        verified = evidence['verified_successful_exports']
        interrupted = worker_result is None
        if not interrupted and not verified and not topic:
            raise ValueError(cleanup.get('timeout_reason') or 'TIA_ZERO_EXPORT_COVERAGE')
        relative_output = 'state/jobs/tia_v17/' + request['request_id'] + '/' + job.name
        output = within(self.workspace, relative_output)
        output.mkdir(parents=True, exist_ok=False)
        from ..backup import copy_verified
        files = []
        members = {row['relative_path']: (row['sha256'], row['size_bytes'])
                   for item in verified for row in item['files']}
        for name in ('RAW_AUDIT.json', 'worker_result.json', 'project_metadata.json', 'WATCHDOG_CLEANUP.json',
                     'SOURCE_BEFORE.json', 'SOURCE_AFTER.json', 'events.jsonl', 'gaps.jsonl', 'errors.jsonl',
                     'objects.jsonl', 'request.json', 'OS_BEFORE.json', 'OS_AFTER.json',
                     'bulk_session_result.json', 'BULK_OBJECT_PROJECTION.json', JOURNAL):
            path = within(job, name)
            if path.is_file():
                members[name] = digest(path), path.stat().st_size
        for relative, (sha, size) in sorted(members.items()):
            target = within(output, relative)
            copy_verified(within(job, relative), target, sha, size)
            files.append({'path': relative_posix(target, self.workspace), 'sha256': sha, 'bytes': size})
        input_copy = (reviewed_source(self.workspace, Path(request['source']['path']),
            request['source']['descriptor_id'], identity_key(request))
            if request['identity'].get('scope')!='PROJECT_ONLY' else None)
        if input_copy is not None:
            proof = input_copy['proof']
            proof_path = within(self.workspace, proof['path'])
            target = within(output, 'INPUT_SOURCE_COPY.json')
            copy_verified(proof_path, target, proof['sha256'], proof_path.stat().st_size)
            files.append({'path': relative_posix(target, self.workspace),
                          'sha256':proof['sha256'],'bytes':target.stat().st_size})
            input_copy = {**input_copy, 'proof': {'path': files[-1]['path'], 'sha256':proof['sha256']},
                          'provenance_scope':'CREATION_SNAPSHOT',
                          'current_input_container_sha256':request['source']['container_manifest_sha256'],
                          'current_container_matches_creation':input_copy['container_manifest_sha256']==request['source']['container_manifest_sha256']}
        partial_cax = []
        for relative, (sha, size) in sorted(partial_cax_members(evidence).items()):
            target = within(output, 'partial_cax/PARTIAL_' + Path(relative).name)
            copy_verified(within(job, relative), target, sha, size)
            ref = {'path': relative_posix(target, self.workspace), 'sha256': sha, 'bytes': size}
            files.append(ref)
            partial_cax.append(ref['path'])
        gaps = evidence['gaps_by_code']
        continuation = None
        if interrupted and cleanup.get('timeout_reason') == 'TOTAL_TIMEOUT':
            from ..tia_continuation import plan_timeout_continuation
            continuation = plan_timeout_continuation(request, cleanup, evidence_verified=True,
                source_unchanged=True, verified_object_ids=[r['object_id'] for r in verified],
                attempted_topics=(() if topic is None else (topic,)))
        return {'schema': 'factory-tia-v17-result-v1', 'execution_kind': 'NATIVE', 'source_mode': 'ORIGINAL',
                'source_unchanged': True, 'cleanup_proven': True, 'worker_sha256': worker_sha, 'files': files,
                'native_calls': 1, 'native_run': job.name, 'processed': evidence['object_count'],
                'partial_cax_files': partial_cax,
                'reports': [{'directory': relative_output, 'run': job.name, 'topic': topic,
                             'limit_reason': cleanup.get('timeout_reason')}],
                'verified_objects': [r['object_id'] for r in verified],
                'remaining': None,
                'input_source_copy': input_copy,
                'limit_reason': cleanup.get('timeout_reason') if interrupted else None,
                'coverage_incomplete': bool(interrupted or gaps or evidence['errors_by_code']
                                            or not evidence['structural_checks_passed']
                                            or worker_result['run_state'] != 'COMPLETED'),
                'classified': {'total': evidence['object_count'], 'succeeded': len(verified),
                               'statuses': evidence['status_counts'], 'gaps': gaps, 'errors': evidence['errors_by_code'],
                               'export_profile': (worker_result or {}).get('export_profile') or ('COMPACT' if request['source'].get('tia_mode') == 'compact' else 'FULL'),
                               'profile_exclusions': dict((worker_result or {}).get('profile_exclusions') or {}),
                               'timeout_continuation': continuation}}

    def audit(self, result, request):
        out_prefix = 'state/jobs/tia_v17/' + request['request_id'] + '/'
        mode = result.get('source_mode')
        generation = request['source']['exact_version']
        # A receipt is bound to the worker that created it, not today's build.
        recorded_worker=result.get('worker_sha256')
        if (mode not in ('ORIGINAL', 'COPY') or result.get('schema') != 'factory-tia-v17-result-v1'
                or not isinstance(recorded_worker,str) or len(recorded_worker)!=64
                or any(c not in '0123456789abcdef' for c in recorded_worker)
                or result.get('source_unchanged') is not True or result.get('cleanup_proven') is not True):
            raise ValueError('TIA_V17_RESULT_PROOF_REQUIRED')
        members = {}
        for ref in result['files']:
            path = within(self.workspace, ref['path'])
            if (not ref['path'].startswith(out_prefix) or ref['path'] in members
                    or path.stat().st_size != ref['bytes'] or digest(path) != ref['sha256']):
                raise ValueError('TIA_V17_RESULT_BYTES_CHANGED')
            members[ref['path']] = ref
        core = helpers()[0]
        input_copy = result.get('input_source_copy')
        if input_copy is not None:
            proof = input_copy['proof']
            if (proof['path'] not in members or members[proof['path']]['sha256'] != proof['sha256']):
                raise ValueError('TIA_SOURCE_COPY_RESULT_PROVENANCE')
            doc = read_json(within(self.workspace,proof['path']),REPORT_LIMIT)
            expected = (request['source']['path'],request['source']['descriptor_id'],
                        identity_key(request),request['source']['expected_sha256'])
            if (doc.get('schema')!='factory-tia-source-copy-v1' or doc.get('verified') is not True
                    or input_copy.get('provenance_scope')!='CREATION_SNAPSHOT'
                    or input_copy.get('current_input_container_sha256')!=request['source']['container_manifest_sha256']
                    or input_copy.get('current_container_matches_creation') is not
                       (doc.get('container_manifest_sha256')==request['source']['container_manifest_sha256'])
                    or (doc.get('copy_path'),doc.get('descriptor_id'),doc.get('asset_uuid'),doc.get('descriptor_sha256'))!=expected
                    or any(doc.get(key)!=input_copy.get(key) for key in
                           ('copy_path','original_path','descriptor_id','asset_uuid','descriptor_sha256'))):
                raise ValueError('TIA_SOURCE_COPY_RESULT_PROVENANCE')
        verified = set()
        partial_cax = set()
        topics = set()
        for report in result['reports']:
            topic = report['topic']
            run = report['run']
            native_job_relative(run[1:])
            expected = out_prefix + run + '/'
            if ((topic is not None and topic not in SUPPLEMENT_TOPICS) or topic in topics
                    or not run.startswith('n') or report['directory']+'/' != expected):
                raise ValueError('TIA_V17_RESULT_REPORT_CONTEXT')
            topics.add(topic)
            def report_member(name, limit=REPORT_LIMIT):
                return read_json(within(self.workspace,members[expected + name]['path']),limit)
            audit = report_member('RAW_AUDIT.json')['jobs'][0]
            before = report_member('SOURCE_BEFORE.json')
            after = report_member('SOURCE_AFTER.json')
            cleanup = report_member('WATCHDOG_CLEANUP.json')
            if mode == 'ORIGINAL':
                path = request['source']['path']
                native_project = report_member('project_metadata.json')
                payload = report_member('request.json')
                expected_profile = 'COMPACT' if request['source'].get('tia_mode') == 'compact' else 'FULL'
                if (not direct_path_matches(path, payload, native_project.get('native_project_path') or '')
                        or payload.get('portal_generation') != generation
                        or payload.get('export_profile', 'FULL') != expected_profile
                        or native_project.get('assembly_version') != API_ASSEMBLIES[generation]
                        or 'copy_path' in payload or native_project.get('source_opened') is not True
                        or native_project.get('copy_opened') is not False
                        or after.get('portal_sidecars_excluded') is not True
                        or before['direct_source_sha256'] != after['after']['direct_source_sha256']):
                    raise ValueError('TIA_V17_DIRECT_PATH_NOT_PROVEN')
            source_matches = (direct_source_matches(before, request['source']['container_manifest_sha256'])
                              if mode == 'ORIGINAL' else
                              source_manifest_pin(before) == request['source']['container_manifest_sha256'])
            interrupted = interrupted_export(cleanup)
            if (not completed_cleanup(cleanup) or not cleanup.get('portal_cleanup_proven')
                    or (not interrupted and cleanup.get('worker_exit_code') != 0)
                    or (not audit['structural_checks_passed'] and not result['coverage_incomplete'])
                    or audit['descriptor_id'] != request['source']['descriptor_id']
                    or report['limit_reason'] != (cleanup.get('timeout_reason') if interrupted else None)
                    or not source_matches
                    or after['source_unchanged'] is not True):
                raise ValueError('TIA_V17_RESULT_CONTEXT_CHANGED')
            for row in audit['verified_successful_exports']:
                for member in row['files']:
                    saved = members.get(expected + member['relative_path'])
                    if not saved or (saved['sha256'], saved['bytes']) != (member['sha256'], member['size_bytes']):
                        raise ValueError('TIA_V17_RESULT_MEMBER_MISSING')
                verified.add(row['object_id'])
            for relative, (sha, size) in partial_cax_members(audit).items():
                key = expected + 'partial_cax/PARTIAL_' + Path(relative).name
                saved = members.get(key)
                if not saved or (saved['sha256'], saved['bytes']) != (sha, size):
                    raise ValueError('TIA_V17_PARTIAL_CAX_MEMBER_MISSING')
                partial_cax.add(key)
        current = (verify_direct_source(before, request['source']['path']) if mode == 'ORIGINAL'
                   else core.verify_source(before, 'PROJECT'))
        if (None not in topics or not verified or verified != set(result['verified_objects'])
                or partial_cax != set(result['partial_cax_files']) or not current['source_unchanged']):
            raise ValueError('TIA_V17_RESULT_CONTEXT_CHANGED')
        return {'verified': True, 'kind': 'NATIVE', 'native_verified': True, 'whole_project_complete': False,
                'scope': 'V17_EXPORTED_BYTES_HASH_XML_AND_RECORDED_ANCESTRY' if generation == '17' else
                         'TIA_EXPORTED_BYTES_HASH_XML_AND_RECORDED_ANCESTRY'}
