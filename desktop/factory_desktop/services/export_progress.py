"""One cheap background observation of the chosen batch and its active worker."""
import re
import sqlite3
from datetime import datetime, timezone
from math import ceil
from pathlib import Path

from coordinator.batches import batch_for_job, batch_status, running_native_job
from coordinator.contracts import ACTIVE
from coordinator.progress import batch_progress, age, clock, number
from coordinator.files import within, read_json, shared_read, relative_posix
from coordinator.classic_legacy import path_key
from coordinator.delivery import validate_destination


PHASE1_STEPS = {
    '1': 'Подключение к Siemens COM',
    '2': 'Выбор проекта в COM',
    '3': 'Обход программ и выгрузка AWL',
    '3b': 'Подготовка списка на довыгрузку',
    '4': 'Проверка покрытия блоков',
    '5': 'Сохранение отчёта',
    '6': 'Построение кросс-референса и вызовов',
    '7': 'Быстрая выгрузка завершена',
}

RECOVERY_PROGRESS_UNIT = 'блоков довыгрузки'


def phase1_status(log, source, started, row):
    if not log.is_file() or log.stat().st_mtime < started:
        return 'Быстрая выгрузка · запуск Siemens'
    with shared_read(log) as stream:
        data = stream.read(1024 * 1024)
    section = data.decode('utf-16', errors='replace').rsplit('STEP7 PHASE 1 BULK/CACHE', 1)
    if len(section) != 2:
        return 'Быстрая выгрузка · ожидание журнала STEP 7'
    run = section[-1]
    project = re.search(r'^ProjectPath: (.+)$', run, re.MULTILINE)
    if not project or path_key(project[1].strip()) != path_key(source):
        return 'Быстрая выгрузка · ожидание журнала проекта'
    steps = re.findall(r'^\[(\d+b?)/7\]', run, re.MULTILINE)
    if not steps or steps[-1] not in PHASE1_STEPS:
        return 'Быстрая выгрузка · запуск Siemens'
    step = steps[-1]
    label = f'Шаг {step}/7 · {PHASE1_STEPS[step]}'
    if step == '3':
        saved = re.findall(r'^  (.{1,160}?): (?:BULK UPDATED|BULK UNCHANGED)', run, re.MULTILINE)
        if saved:
            label += f' · AWL получен для {len(saved)} программ · последняя: {saved[-1]}'
    if step in ('5', '6', '7'):
        path = within(log.parent, 'STEP7_CLASSIFICATION_SUMMARY.json')
        if path.is_file() and path.stat().st_mtime >= started:
            coverage = read_json(path, 64 * 1024)
            if coverage.get('Phase') == 'PHASE1':
                row['worker_block_summary'] = project_block_summary({
                    'ExpectedUserBlocks': coverage.get('Expected'), 'BlocksProtected': coverage.get('Protected'),
                    'BlocksOk': coverage.get('AutomaticSource'),
                }, number(coverage.get('Unresolved')))
    return label


def project_block_summary(marker, remaining, exported_delta=0, eta_seconds=None):
    total, protected, exported = (number(marker.get(key)) for key in
                                  ('ExpectedUserBlocks', 'BlocksProtected', 'BlocksOk'))
    if None in (total, protected, exported, remaining):
        return None
    exported += exported_delta
    unavailable = total - protected - exported - remaining
    if unavailable < 0:
        return None
    return dict(total=total, protected=protected, exported=exported, remaining=remaining,
                unavailable=unavailable, eta_seconds=eta_seconds)


def skipped_block_tooltip(output, summary):
    from collections import Counter
    from coordinator.classic_execution import read_csv

    counts = Counter()
    if summary['protected']:
        counts['Защищены'] = summary['protected']
    unavailable = summary['unavailable']
    if unavailable:
        labels = {
            'MANUAL_REQUIRED_SCL_SOURCE_UNAVAILABLE': 'Исходник SCL недоступен',
            'MANUAL_REQUIRED_TRUNCATED_SOURCE': 'Неполный исходник',
        }
        report = within(output, 'STEP7_EXCEPTIONS.csv')
        try:
            if report.stat().st_size <= 8 * 1024 * 1024:
                known = {}
                for item in read_csv(report):
                    code = item.get('Status', '')
                    label = labels.get(code)
                    if re.search(r'(?:^|_)LIBRARY(?:_|$)', code):
                        label = 'Библиотечные'
                    if label:
                        key = tuple(item.get(field) for field in ('ControllerId', 'ProgramInstanceId', 'Block'))
                        if all(key):
                            known[key] = label
                if len(known) <= unavailable:
                    counts.update(known.values())
                    unavailable -= len(known)
        except (OSError, ValueError):
            pass
        if unavailable:
            counts['Без AWL, причина не уточнена'] = unavailable
    return '\n'.join(f'{count} — {reason}' for reason, count in counts.items())


def read_worker_results(attempt):
    path = within(attempt, 'RESULTS.json')
    if not path.is_file():
        return [], None
    stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    results = read_json(path, 16 * 1024 * 1024)
    return results if isinstance(results, list) else [results], stamp


def recovery_counts(attempt, config, marker, details, *, active):
    queued = number(marker.get('RecoveryQueueCount'))
    checkpoint = within(attempt.parent, 'TARGETED_CHECKPOINT.json')
    counts = read_json(checkpoint, 16 * 1024 * 1024) if checkpoint.is_file() else {}
    succeeded, failed = set(), set()
    selected_total = None
    updated_at = None
    if counts.get('RunId') == config['RunId'] and counts.get('SourceRunId') == config['SourceRunId']:
        selected, ok, errors = (counts.get(key) for key in ('SelectedTargets', 'Succeeded', 'ClassifiedFailures'))
        if (isinstance(selected, list) and selected
                and all(isinstance(group, list) and all(isinstance(key, str) for key in group)
                        for group in (ok, errors))):
            succeeded, failed = set(ok), set(errors)
            processed = len(succeeded) + len(failed)
            if succeeded & failed or processed > len(selected) or (queued is not None and len(selected) > queued):
                return None
            selected_total = len(selected)
            updated_at = counts.get('UpdatedAt')
    total = queued if queued is not None else selected_total
    if total is None:
        return None
    # A worker commits canonical AWL before recording OK. A probe only writes scratch AWL.
    live_successes = set()
    measured_at = None
    controller, program = config.get('ControllerId'), config.get('ProgramInstanceId')
    if controller and program and not re.search(r'_probe_n\d+$', attempt.name):
        results, stamp = read_worker_results(attempt)
        expected = {entry['Block'] for entry in config['Entries']}
        length = len(controller.encode('utf-16-le')) // 2  # PowerShell String.Length
        prefix = f'ID:{length}:{controller}|{program}|'
        live_successes = {prefix + item['Block'] for item in results
                          if item.get('Status') == 'OK' and item.get('Block') in expected} - succeeded - failed
        if live_successes:
            measured_at = stamp
    done = len(succeeded) + len(failed) + len(live_successes)
    remaining = total - done
    if remaining < 0:
        return None
    exported_delta = len(succeeded) + len(live_successes)
    exported = number(marker.get('BlocksOk'))
    details.update(processed=done, total=total, errors=len(failed), remaining=remaining,
                   exported=exported + exported_delta if exported is not None else None,
                   protected=marker.get('BlocksProtected'), progress_unit=RECOVERY_PROGRESS_UNIT,
                   counter_updated_utc=measured_at.isoformat() if measured_at is not None else updated_at)
    if queued is None:
        return None
    eta = None
    if active and remaining and done >= 3:
        if measured_at is None and isinstance(updated_at, str):
            measured_at = datetime.fromisoformat(updated_at)
        if measured_at is not None and measured_at.tzinfo is not None:
            elapsed = age(marker.get('CompletedAt'), measured_at)
            if elapsed:
                eta = ceil(remaining * elapsed / done)
    return project_block_summary(marker, remaining, exported_delta, eta)


def legacy_worker_status(workspace, row):
    relative = row['details']['classic_legacy_job_path']
    if not re.fullmatch(r'work/classic/legacy_r[0-9a-f]{12}', relative):
        raise ValueError('CLASSIC_LEGACY_PROGRESS_BOUNDARY')
    job = within(workspace, relative)
    request = read_json(within(job, 'REQUEST.json'), 256 * 1024)
    source = request['source']['path']
    if request['request_id'] != row['job_id']:
        return ''
    progress = read_json(within(job, 'progress.json'), 256 * 1024)
    if path_key(progress.get('requested_path', '')) != path_key(source) or not progress.get('output'):
        return ''
    completed = progress.get('completed') is True
    seconds_since_update = age(progress.get('updated_utc'), datetime.now().astimezone())
    stale = not completed and seconds_since_update is not None and seconds_since_update > 30
    stale_status = f'Нет свежих данных о ходе выгрузки · {clock(seconds_since_update)}' if stale else ''
    phase = progress.get('phase')
    if not completed and phase not in ('PHASE1', 'PHASE2'):
        return ''
    target = validate_destination(request['delivery']['destination'], workspace, source)
    rel_output = relative_posix(progress['output'], target)
    if rel_output == '.':
        raise ValueError('CLASSIC_LEGACY_PROGRESS_BOUNDARY')
    output = within(target, rel_output)
    start = within(job, 'REQUEST.json').stat().st_mtime
    if phase == 'PHASE1' and not completed:
        return phase1_status(within(output, 'EXPORT_LOG.txt'), source, start, row) if not stale else stale_status
    marker_path = within(output, 'STEP7_EXPORT_COMPLETE.json')
    if not marker_path.is_file():
        return stale_status
    marker = read_json(marker_path, 256 * 1024)
    if path_key(marker.get('ProjectPath', '')) != path_key(source):
        return stale_status
    if completed and progress.get('marker_validated') is True and marker.get('RunId') == progress.get('run_id'):
        summary = project_block_summary(marker, number(marker.get('BlocksUnresolved')))
        if summary is not None:
            errors = number(marker.get('BlocksFailed'))
            if errors is not None:
                summary['errors'] = errors
            row['worker_block_summary'] = summary
            if summary['protected'] or summary['unavailable']:
                row['skipped_block_tooltip'] = skipped_block_tooltip(output, summary)
        return ''
    if marker_path.stat().st_mtime < start or marker.get('SourceRunId'):
        return stale_status
    queued = number(marker.get('RecoveryQueueCount'))
    row['worker_block_summary'] = project_block_summary(marker, queued)
    if not completed and queued:
        row['details'].update(processed=0, total=queued, progress_unit=RECOVERY_PROGRESS_UNIT)
    recovery = within(output, 'recovery_phase2')
    attempts = []
    for run in recovery.iterdir() if recovery.is_dir() else ():
        if not re.fullmatch(r'[0-9a-f]{32}', run.name):
            continue
        run = within(recovery, run.name)
        for attempt in run.iterdir():
            if not re.match(r'^\d+_', attempt.name):
                continue
            attempt = within(run, attempt.name)
            config = within(attempt, 'INPUT.json')
            if config.is_file() and (created := config.stat().st_mtime) >= start:
                attempts.append((created, attempt))
    for _, attempt in sorted(attempts, reverse=True):
        config = read_json(within(attempt, 'INPUT.json'), 16 * 1024 * 1024)
        if (config.get('RunId') == attempt.parent.name and config.get('SourceRunId') == marker.get('RunId')
                and path_key(config.get('ProjectPath', '')) == path_key(source)):
            summary = recovery_counts(attempt, config, marker, {} if completed else row['details'],
                                      active=not completed and not stale)
            if summary:
                row['worker_block_summary'] = summary
            if completed or stale:
                return stale_status
            row['worker_attempt'] = str(attempt)
            row['worker_program'] = config.get('ProgramName')
            row['worker_group_size'] = len(config['Entries'])
            worker = observe_recovery_attempt(attempt, row['worker_program'], row['worker_group_size'])
            row['worker_block'] = worker['worker_block']
            return worker['worker_status']
    return stale_status or ('' if completed else 'Довыгрузка · подготовка следующей группы блоков')


def observe_recovery_attempt(attempt, program, group_size):
    stage = read_json(within(attempt, 'WORKER_STAGE.json'), 64 * 1024)
    now = datetime.now().astimezone()
    elapsed = clock(age(stage.get('At'), now))
    prefix = f'Довыгрузка · {program or "программа STEP 7"}'
    name = stage.get('Stage')
    if name == 'BLOCK_GENERATE':
        block = read_json(within(attempt, 'CURRENT_BLOCK.json'), 64 * 1024)
        identifier = block['Block']
        description = f'{prefix} · {identifier} · блок {block["Ordinal"]} / {group_size} в группе'
        results, _ = read_worker_results(attempt)
        if results:
            result = next((item for item in results if item['Block'] == block['Block']), None)
            if result:
                status = {'OK': 'AWL сохранён', 'PROTECTED': 'защищён', 'NOT_FOUND': 'блок не найден'}.get(result['Status'], result['Status'])
                return {'worker_status': f'{description} · {status}', 'worker_block': identifier}
        elapsed = clock(age(block.get('StartedAt'), now))
        return {'worker_status': f'{description} · вызов Siemens ({elapsed})', 'worker_block': identifier}
    if name in ('COM_CREATE_BEGIN', 'PROJECT_DIRECT_BEGIN', 'PROJECT_FULL_SCAN_BEGIN',
                'PROGRAM_RESOLVE_BEGIN', 'BLOCK_CONTAINER_BEGIN'):
        status = f'ожидание Siemens COM ({elapsed})'
    elif name == 'WORKER_COMPLETE_WRITTEN':
        status = 'результаты группы записаны'
    else:
        status = 'подготовка блока'
    return {'worker_status': f'{prefix} · {status}', 'worker_block': ''}


def cleanup_wait_status(workspace, batch_rows, coordinator_rows):
    queued = sum(row['state'] == 'QUEUED' and row['execution_kind'] == 'NATIVE' for row in batch_rows)
    if not queued:
        return ''
    from coordinator.classic_legacy import _classic_process_identities
    for row in coordinator_rows:
        details = row['details']
        if (row['state'] not in ('FAILED', 'CANCELLED') or row.get('cleanup_proven')
                or details.get('error') != 'RuntimeError:CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN'):
            continue
        names = set()
        relative = details.get('classic_legacy_job_path', '')
        if re.fullmatch(r'work/classic/legacy_r[0-9a-f]{12}', relative or ''):
            try:
                before = read_json(within(workspace, relative + '/OS_BEFORE.json'))
                after = read_json(within(workspace, relative + '/OS_AFTER.json'))
                unexpected = _classic_process_identities(after) - _classic_process_identities(before)
                names = {str(process.get('Name', '')) for process in after['processes']
                         if (process.get('ProcessId'), str(process.get('CreationDate'))) in unexpected}
            except (OSError, ValueError, KeyError, TypeError):
                pass
        process_label = ', '.join(sorted(names - {''}))
        if process_label.casefold() == 'almsrvbubble64x.exe':
            process_label = 'Siemens Automation License Manager (almsrvbubble64x.exe)'
        suffix = f' ({process_label})' if process_label else ''
        return f'Очередь ждёт подтверждения завершения процесса Siemens{suffix}. В очереди: {queued}.'
    return ''


def queue_pause_status(pause, batch_rows, cleanup_message):
    queued=sum(row['state']=='QUEUED' for row in batch_rows)
    reason=pause['reason']
    messages={
        'CLASSIC_PROCESS_INSPECTION_UNAVAILABLE':'Проверка процессов Siemens временно недоступна.',
        'CLASSIC_OTHER_EXPORTER_ACTIVE':'Ожидание завершения другой выгрузки STEP 7.',
        'CLASSIC_CLEANUP_STILL_UNPROVEN':'Ожидание подтверждения завершения STEP 7.',
        'NATIVE_RECOVERY_REQUIRES_OWNERSHIP_REVIEW':'Нужно подтвердить завершение предыдущей выгрузки Siemens.',
        'CLASSIC_FIRST_PROJECT_ACCEPTANCE_PENDING':'Нужно подтвердить результат первого проекта Classic.',
        'CLASSIC_WINDOWS_REQUIRED':'Для STEP 7 Classic нужна Windows с установленным STEP 7.',
        'CLASSIC_NATIVE_DISABLED':'Выгрузка STEP 7 Classic отключена. Выполните «Проверить среду Classic» в настройках.',
        'CLASSIC_BATCH_TIMEOUT_LIMIT_REACHED':'Два проекта превысили лимит времени. Для продолжения выберите ожидающий проект и нажмите «Продолжить / повторить».',
    }
    message=messages.get(reason,'Нужно выполнить «Проверить среду Classic» в настройках.')
    if reason=='CLASSIC_CLEANUP_STILL_UNPROVEN' and cleanup_message:
        message=cleanup_message
    else:
        message+=f' В очереди: {queued}.'
    if pause['retry_utc']:
        retry=datetime.fromisoformat(pause['retry_utc']).astimezone().strftime('%H:%M:%S')
        message+=f' Следующая проверка в {retry}.'
    return message


def observe(workspace, *, coordinator_rows=None, history_job_id=None, batch_override=None):
    batch = batch_override if batch_override is not None else batch_status(workspace)
    if coordinator_rows is None:
        from .coordinator_jobs import queue_rows
        coordinator_rows = queue_rows(workspace)
    live = running_native_job(workspace, coordinator_rows) or next(
        (row for row in (*batch['jobs'], *coordinator_rows) if row['state'] in ACTIVE), None)
    selected = live
    if not live and history_job_id is not None:
        selected = next((row for row in coordinator_rows if row['job_id'] == history_job_id), None)
    if selected and not any(row['job_id'] == selected['job_id'] for row in batch['jobs']):
        batch = batch_for_job(workspace, selected['job_id']) or {
            'batch_id': None, 'name': 'Отдельное задание', 'jobs': [selected],
        }
    for row in batch['jobs']:
        d=row.setdefault('details',{})
        if row['state'] in ('SUCCEEDED', 'PARTIAL') and row.get('sealed') and d.get('classic_legacy_job_path'):
            try:
                legacy_worker_status(workspace, row)
            except (ValueError, KeyError, OSError):
                pass
        if row['state'] not in ('PREPARING','RUNNING'):continue
        try:
            if d.get('classic_legacy_job_path'):
                row['worker_status'] = legacy_worker_status(workspace, row)
            elif d.get('classic_job_path'):
                relative=d['classic_job_path']
                if not relative.startswith('work/classic/r'):raise ValueError('CLASSIC_PROGRESS_BOUNDARY')
                path=within(workspace,relative+'/export/DESKTOP_PROGRESS.json')
                if path.exists():
                    from coordinator.classic_overlay import normalize_progress
                    live=normalize_progress(read_json(path,64*1024),d['worker_run_id'])
                    d.update(live);d['counter_updated_utc']=live['worker_progress_utc']
            elif d.get('native_job_path'):
                relative=d['native_job_path']
                if not relative.startswith('KT4_TIA_LAB/runs/'):raise ValueError('TIA_PROGRESS_BOUNDARY')
                folder=within(workspace,relative);checkpoint=folder/'bulk_checkpoint.json';active=folder/'active_operation.json'
                if checkpoint.exists():
                    counters=read_json(checkpoint,512*1024)
                    d['processed']=counters.get('completed_operations');d['total']=None;d['progress_unit']='операций TIA'
                if active.exists():
                    operation=read_json(active,512*1024)
                    d['current_object']=str(operation.get('native_path') or operation.get('operation') or '')[:512]
        except (ValueError,KeyError,OSError) as error:row['observation_error']=str(error)[:256]
    from .classic_history import add_queue_history
    try:
        add_queue_history(workspace,batch)
    except (OSError,ValueError,KeyError,TypeError,sqlite3.Error):
        pass
    projection=batch_progress(batch['jobs'])
    if selected is not None:
        projection['current'] = next((item for item in projection['items']
                                      if item['job_id'] == selected['job_id']), projection['current'])
    if projection['current']:
        job_id = projection['current']['job_id']
        row = next(row for row in batch['jobs'] if row['job_id'] == job_id)
        if row['state'] not in ('PREPARING', 'RUNNING') and row['details'].get('classic_legacy_job_path'):
            try:
                legacy_worker_status(workspace, row)
            except (ValueError, KeyError, OSError) as error:
                row['observation_error'] = str(error)[:256]
        for key in ('worker_status', 'worker_block', 'worker_attempt', 'worker_program', 'worker_group_size',
                    'worker_block_summary', 'previous_classic_export'):
            if key in row:
                projection['current'][key] = row[key]
        if row['state'] in ACTIVE:
            projection['current']['stop_requested'] = within(workspace,'state/jobs/stop/'+job_id+'.json').exists()
    viewing_history = not live and selected is not None and projection['current']['job_id'] == history_job_id
    name = ('История · ' if viewing_history else '') + batch['name']
    pause=batch.get('pause') if not live and not viewing_history else None
    cleanup_wait=cleanup_wait_status(workspace, batch['jobs'], coordinator_rows) if not live else ''
    projection.update(batch_id=batch['batch_id'], name=name, rows=batch['jobs'], viewing_history=viewing_history,
                      cleanup_wait=cleanup_wait, queue_pause=pause,
                      queue_pause_message=queue_pause_status(pause,batch['jobs'],cleanup_wait) if pause else '')
    return projection
