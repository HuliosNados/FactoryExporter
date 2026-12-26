"""Read-only, receipt-pinned human projection of one coordinator job.

Caller supplied counters are already public counters (protected blocks excluded).
Unknown counters remain None; this module never estimates or combines units.
"""
import csv
import io
import json
import ntpath
from datetime import datetime
from pathlib import Path

from coordinator.client import get_status
from coordinator.contracts import STARTER_PROJECT_PROFILE, uid
from coordinator.delivery import validate_destination, verify_delivery
from coordinator.files import no_links, relative_posix, within
from .classic_history import _read_pinned
from .job_diagnostics import FAILURE_STATES, diagnose_job, explain_job

LIMIT = 16 * 1024 * 1024
RECEIPT_LIMIT = 64 * 1024 * 1024
UNKNOWN_REASON = 'Причина не определена'
STATES = {'SUBMITTED': 'Принято', 'QUEUED': 'В очереди', 'PREPARING': 'Подготовка',
          'RUNNING': 'Выполняется', 'VERIFYING': 'Проверяется', 'SUCCEEDED': 'Завершено',
          'PARTIAL': 'Частично выгружено', 'FAILED': 'Ошибка', 'BLOCKED': 'Требуется действие',
          'INTERRUPTED': 'Прервано', 'CANCELLED': 'Остановлено'}
CAUSES = {
    'MANUAL_REQUIRED_SCL_SOURCE_UNAVAILABLE': ('Исходник SCL недоступен', 'Предоставьте исходник SCL и повторите довыгрузку.'),
    'MANUAL_REQUIRED_TRUNCATED_SOURCE': ('Исходник получен не полностью', 'Проверьте исходник в STEP 7 и повторите довыгрузку.'),
    'NOT_FOUND': ('Объект не найден в проекте', 'Обновите список проектов и проверьте объект в Siemens.'),
    'TIMEOUT': ('Siemens не завершил обработку за отведённое время', 'Проверьте диагностику перед повторной выгрузкой.'),
    'UNSUPPORTED': ('API Siemens не поддерживает эту выгрузку', 'Проверьте доступный способ выгрузки в Siemens.'),
    'EXPORT_API_UNAVAILABLE': ('API Siemens не предоставляет выгрузку этого объекта', 'Проверьте доступный способ выгрузки в Siemens.'),
    'TIMEOUT_STEP7_RECOVERY': ('Время довыгрузки STEP 7 истекло', 'Проверьте объект в Simatic Manager и повторите довыгрузку.'),
    'OPERATION_TIMEOUT': ('Истекло время операции Siemens', 'Проверьте этап в диагностике и повторите выгрузку объекта.'),
    'ACCESS_DENIED': ('Отказано в доступе к объекту или файлу', 'Проверьте доступ в Siemens и права на папку выгрузки.'),
    'PERMISSION_DENIED': ('Недостаточно прав для выгрузки', 'Проверьте права на объект и на папку выгрузки.'),
    'COM_EXCEPTION': ('При обработке объекта произошла ошибка COM STEP 7', 'Проверьте объект в Simatic Manager и выполните проверку среды.'),
    'OPENNESS_EXCEPTION': ('При обработке объекта произошла ошибка Openness', 'Проверьте объект и доступ Openness в TIA Portal.'),
    'SECURITY': ('Siemens ограничил доступ к объекту', 'Проверьте разрешения у владельца проекта.'),
    'LICENSE_REQUIRED': ('Для обработки объекта требуется лицензия Siemens', 'Проверьте лицензии установленных компонентов.'),
    'EXPORT_FAILED': ('Siemens не завершил выгрузку объекта', 'Проверьте объект вручную в Siemens и откройте диагностику задания.'),
    'EXPORT_INCOMPLETE': ('Получена только часть данных объекта', 'Проверьте состав файлов и повторите выгрузку из Siemens.'),
    'EXPORT_RETURNED_WITHOUT_FILES': ('Вызов экспорта завершился без файлов', 'Проверьте возможность выгрузки объекта из Siemens.'),
    'EXPORT_RETURNED_ONLY_EMPTY_FILES': ('Выгрузка объекта вернула пустые файлы', 'Проверьте исходные данные объекта в Siemens.'),
    'RECOVERY_QUEUED': ('Объект ожидает довыгрузки', 'Запустите довыгрузку STEP 7 и проверьте её итог.'),
    'RECOVERY_TIMEOUT_QUARANTINED': ('Довыгрузка объекта превысила лимит времени', 'Проверьте объект в Simatic Manager перед повторной довыгрузкой.'),
    'RECOVERY_WORKER_STAGE_TIMEOUT': ('Истекло время этапа довыгрузки объекта', 'Проверьте этап в диагностике и открытые диалоги Simatic Manager.'),
    'RECOVERY_WORKER_START_FAILED': ('Не удалось запустить процесс довыгрузки объекта', 'Проверьте среду Classic в настройках и повторите довыгрузку.'),
    'RECOVERY_NOT_COMPLETED': ('Довыгрузка объекта осталась незавершённой', 'Проверьте итог попытки и повторите довыгрузку.'),
    'ACTIVE_OPERATION_INTERRUPTED': ('Выгрузка объекта прервалась во время операции', 'Проверьте этап сбоя и повторите выгрузку объекта.'),
    'INTERRUPTED_EXPORT_PARTIAL_FILES_CAPTURED': ('После прерванной выгрузки сохранена часть файлов', 'Сверьте состав файлов с проверенным отчётом перед использованием.'),
    'PROPERTY_READ_FAILED': ('Не удалось прочитать свойство объекта через API', 'Проверьте значение свойства в Siemens.'),
    'ATTRIBUTE_READ_FAILED': ('Не удалось прочитать атрибут объекта через API', 'Проверьте значение атрибута в Siemens.'),
    'ESSENTIAL_PROPERTY_READ_FAILED': ('Не удалось прочитать обязательное свойство объекта', 'Проверьте это свойство в Siemens перед повтором.'),
    'EXPORT_OVERLOAD_NOT_IMPLEMENTED': ('Доступный метод API не поддерживается экспортёром', 'Проверьте возможность выгрузки объекта вручную.'),
}


def _number(value):
    return value if type(value) is int and value >= 0 else None


def _problem(obj, code):
    reason, action = CAUSES.get(code, (UNKNOWN_REASON, 'Откройте техническую диагностику задания.'))
    return {'object': str(obj or 'Объект не указан')[:512], 'reason': reason, 'action': action}


def _json(path, ref, limit=LIMIT):
    return json.loads(_read_pinned(path, ref['sha256'], limit).decode('utf-8-sig'))


def _member_bytes(path, ref):
    data = _read_pinned(path, ref['sha256'], LIMIT)
    if len(data) != ref['bytes']:
        raise ValueError('JOB_DETAIL_MEMBER_SIZE')
    return data


def _receipt_evidence(workspace, status):
    ref = status['details']['receipt']
    if not status.get('sealed'):
        raise ValueError('JOB_DETAIL_UNSEALED')
    receipt = _json(within(workspace, ref['path']), ref, RECEIPT_LIMIT)
    if (receipt.get('schema') != 'factory-job-receipt-v2' or receipt.get('job_id') != status['job_id']
            or receipt.get('audit', {}).get('verified') is not True
            or receipt.get('execution_kind') != status.get('execution_kind')
            or receipt.get('audit', {}).get('kind') != receipt.get('execution_kind')
            or receipt.get('request', {}).get('request_id') != status['job_id']):
        raise ValueError('JOB_DETAIL_RECEIPT_CONTEXT')
    return receipt


def _starter_evidence(workspace, request, result):
    """Read a STARTER status member pinned by the job receipt.

    Return device-level messages and the verified job output directory. A
    missing, changed or out-of-job member raises for the caller's fallback.
    """
    from coordinator.starter_export import STARTER_STATUS_SCHEMA

    directory = 'state/jobs/starter/' + uid(request['request_id'])
    if result.get('starter_job_path', directory) != directory:
        raise ValueError('JOB_DETAIL_STARTER_OUTPUT_CONTEXT')
    relative = directory + '/STARTER_EXPORT_STATUS.json'
    member = next(row for row in result['files'] if row['path'] == relative)
    status_path = within(workspace, relative)
    status = json.loads(_member_bytes(status_path, member).decode('utf-8-sig'))
    if status.get('schema') != STARTER_STATUS_SCHEMA:
        raise ValueError('JOB_DETAIL_STARTER_STATUS_SCHEMA')
    problems = []
    for issue in status.get('parse_errors') or ():
        context = ' · '.join(filter(None, (issue.get('device'), issue.get('relative_path'))))
        problems.append({
            'object': (context or 'STARTER')[:512],
            'reason': f'Разбор XML · {issue["error_type"]}: {issue["message"]}'[:512],
            'action': 'Откройте статус выгрузки и исходные XML.',
        })
    for message in status['worker'].get('warnings') or ():
        if isinstance(message, str) and message.strip():
            problems.append({'object': 'STARTER', 'reason': f'Предупреждение STARTER · {message[:512]}',
                             'action': 'Откройте техническую диагностику задания.'})
    for device in status['worker'].get('devices') or ():
        name = device.get('name') or device.get('folder') or 'Привод'
        for field, label in (('errors', 'Ошибка STARTER'), ('warnings', 'Предупреждение STARTER')):
            for message in device.get(field) or ():
                if isinstance(message, str) and message.strip():
                    problems.append({'object': str(name)[:512], 'reason': f'{label} · {message[:512]}',
                                     'action': 'Откройте техническую диагностику задания.'})
    return problems, str(status_path.parent)


def _evidence(workspace, receipt):
    """Project object problems and output from receipt-verified export evidence."""
    result, request = receipt['result'], receipt['request']
    if request.get('profile') == 'WINCC_FLEX_PROJECT':
        from coordinator.winccflex_export import STATUS
        relative = 'state/jobs/winccflex/'+uid(request['request_id'])+'/WINCCFLEX_EXPORT_STATUS.json'
        member = next(row for row in result['files'] if row['path']==relative)
        path = within(workspace,relative)
        status = json.loads(_member_bytes(path,member))
        if status.get('schema') != STATUS:
            raise ValueError('JOB_DETAIL_WINCCFLEX_STATUS_SCHEMA')
        return [dict(object=' · '.join(filter(None,(e['panel'],e.get('object_id')))),
                     reason=e['stage']+' · '+e['message'],action='Сверьте объект с редактором WinCC flexible.')
                for e in status['parse_errors']],str(path.parent)
    if request.get('profile') == STARTER_PROJECT_PROFILE:
        return _starter_evidence(workspace, request, result)
    problems, output = [], None
    if result.get('direct_output') is True:
        destination = validate_destination(request['delivery']['destination'], workspace, request['source']['path'])
        root = no_links(result['output_path']).resolve()
        root = within(destination, relative_posix(root, destination))
        if not root.is_dir() or result.get('cleanup_proven') is not True or result.get('source_unchanged') is not True:
            raise ValueError('JOB_DETAIL_OUTPUT_UNVERIFIED')
        members = result['raw_files']
        marker_ref = next(row for row in members if no_links(row['path']).resolve() == root / 'STEP7_EXPORT_COMPLETE.json')
        marker = json.loads(_member_bytes(root / 'STEP7_EXPORT_COMPLETE.json', marker_ref).decode('utf-8-sig'))
        if (marker.get('RunId') != result.get('run_id') or marker.get('RunStartedUtc') != result.get('run_started_utc')
                or ntpath.normcase(marker.get('ProjectPath', '')) != ntpath.normcase(request['source']['path'])):
            raise ValueError('JOB_DETAIL_OUTPUT_CONTEXT')
        output = str(root)
        for member in members:
            path = no_links(member['path']).resolve()
            if path.name != 'STEP7_EXCEPTIONS.csv':
                continue
            path = within(root, relative_posix(path, root))
            data = _member_bytes(path, member)
            text = data.decode('utf-16') if data.startswith((b'\xff\xfe', b'\xfe\xff')) else data.decode('utf-8-sig')
            for row in csv.DictReader(io.StringIO(text)):
                code = row.get('Status', '')
                if 'PROTECTED' in code:
                    continue
                label = ' · '.join(filter(None, (row.get('Program'), row.get('Block'))))
                problems.append(_problem(label, code))
    else:
        members = {row['path']: row for row in result.get('files', [])}
        verified_report_directories = set()
        for member in result.get('files', []):
            if Path(member['path']).name != 'RAW_AUDIT.json':
                continue
            audit = json.loads(_member_bytes(within(workspace, member['path']), member).decode('utf-8-sig'))
            directory = member['path'].rsplit('/', 1)[0]
            verified_report_directories.add(directory)
            for job in audit['jobs']:
                for field, filename in (('errors_by_code', 'errors.jsonl'), ('gaps_by_code', 'gaps.jsonl')):
                    codes = {code for code, count in job.get(field, {}).items()
                             if isinstance(code, str) and _number(count) and 'PROTECTED' not in code}
                    represented = set()
                    event_key = directory + '/' + filename
                    if event_key in members:
                        data = _member_bytes(within(workspace, event_key), members[event_key])
                        for line in data.decode('utf-8-sig').splitlines():
                            if not line.strip():
                                continue
                            row = json.loads(line)
                            code = row.get('code')
                            if code in codes:
                                label = row.get('native_path') or row.get('object_id') or 'Объекты проекта'
                                problems.append(_problem(label, code))
                                represented.add(code)
                    for code in sorted(codes - represented):
                        problems.append(_problem('Объекты проекта', code))
                for path in job.get('integrity_or_xml_failures', []):
                    problems.append({'object': str(path)[:512], 'reason': 'Проверка файла не пройдена',
                                     'action': 'Откройте диагностику перед использованием файла.'})
        reports = result.get('reports', [])
        if len(reports) == 1:
            candidate = within(workspace, reports[0]['directory'])
            if candidate.is_dir() and reports[0]['directory'] in verified_report_directories:
                output = str(candidate)
    return problems, output


def describe_job(workspace, job_id, *, counts=None):
    """Describe one status without opening Siemens, changing state, or writing files."""
    status = get_status(job_id, workspace)
    details = status.get('details') or {}
    status = {**status, 'details': details}
    explanation, recommendation = explain_job(status)
    public_counts = {key: _number((counts or {}).get(key)) for key in
                     ('total', 'success', 'errors', 'skipped', 'remaining', 'protected_excluded')}
    public_counts['unit'] = str((counts or {}).get('unit') or 'объектов')
    # problem_placeholder marks a generic fallback entry when receipt-verified
    # object-level problems are unavailable; UI uses it to avoid showing fake objects.
    technical = {'status': status, 'receipt_verified': False, 'evidence_error': None, 'problem_placeholder': False}
    problems, output, receipt = [], None, None
    if details.get('receipt'):
        try:
            receipt = _receipt_evidence(workspace, status)
            technical['receipt_verified'] = True
            problems, output = _evidence(workspace, receipt)
            if receipt['request']['source'].get('format')=='WINCC_FLEXIBLE':
                public_counts.update(receipt['result']['summary']['counts'],unit='панелей')
            delivery = details.get('delivery') or {}
            if (details.get('delivery_status') == 'VERIFIED'
                    and details.get('delivery_for_receipt_sha256') == details['receipt']['sha256']):
                manifest = verify_delivery(delivery['path'], delivery['manifest_sha256'])
                if manifest['job_id'] != job_id or manifest['receipt_sha256'] != details['receipt']['sha256']:
                    raise ValueError('JOB_DETAIL_DELIVERY_CONTEXT')
                output = str(no_links(delivery['path']).resolve())
        except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration) as error:
            technical['evidence_error'] = type(error).__name__ + ': ' + str(error)[:512]
            technical['problem_placeholder'] = True
            output = None
            problems = [_problem('Результат задания', '')]
    if not problems and status.get('state') in FAILURE_STATES:
        # A state or exception string alone is not proof of an object-level cause.
        technical['problem_placeholder'] = True
        problems = [_problem('Задание', '')]
    # Pass any receipt/evidence verification failure into job-level diagnosis without
    # mutating the coordinator's stored status snapshot.
    diagnostic_status = status
    if technical['evidence_error']:
        diagnostic_status = {**status, 'details': {**details, 'evidence_error': technical['evidence_error']}}
    diagnostic = diagnose_job(diagnostic_status, workspace=workspace)
    source = (receipt or {}).get('request', {}).get('source', {})
    if not source:
        import sqlite3
        from contextlib import closing
        from urllib.parse import quote
        try:
            database=within(workspace,'state/jobs/queue.sqlite')
            with closing(sqlite3.connect('file:'+quote(str(database.absolute()),safe='/:')+'?mode=ro',uri=True)) as db:
                row=db.execute('SELECT request FROM jobs WHERE id=?',(job_id,)).fetchone()
                if row:source=json.loads(row[0]).get('source',{})
        except (OSError,ValueError,sqlite3.Error):pass
    title = source.get('display_name') or ntpath.basename(source.get('path', '').rstrip('\\/')) or job_id
    if title == job_id:
        from .coordinator_jobs import _queue_names
        title = _queue_names(workspace, {job_id}).get(job_id, job_id)
    elif source.get('format') in ('STEP7_CLASSIC', 'STARTER') and source.get('path'):
        from .coordinator_jobs import classic_display_name
        title = classic_display_name(title, source['path'])
    environment = {
        'STEP7_CLASSIC': 'Simatic Manager',
        'TIA_PORTAL': 'TIA Portal',
        'STARTER': 'Siemens STARTER',
        'WINCC_FLEXIBLE': 'WinCC flexible 2008',
    }.get(source.get('format'), 'Среда не указана')
    if environment == 'Среда не указана':
        if details.get('classic_legacy_job_path') or details.get('classic_job_path'):
            environment = 'Simatic Manager'
        elif details.get('winccflex_sql_instance'):
            environment = 'WinCC flexible 2008'
        elif details.get('starter_job_path') or details.get('starter_run_path'):
            environment = 'Siemens STARTER'
        elif details.get('tia_native_run'):
            environment = 'TIA Portal'
    if environment == 'TIA Portal':
        tia_compact = (
            source.get('tia_mode') == 'compact'
            or ((receipt or {}).get('result', {}).get('classified', {}) or {}).get('export_profile') == 'COMPACT'
        )
        if tia_compact:
            environment = 'TIA Portal · Инженерная'
    kind = status.get('execution_kind')
    if details.get('operator_outcome')=='SKIPPED':
        explanation='Проект пропущен пользователем. Уже полученные данные сохранены.'
        recommendation='При необходимости добавьте новую попытку из истории.'
    if kind == 'SIMULATED':
        environment = 'Имитация'
    elif kind == 'OFFLINE':
        environment = 'Без запуска Siemens'
    started, finished = details.get('started_utc'), details.get('finished_utc')
    duration = None
    if started and finished:
        try:
            first, last = (datetime.fromisoformat(value.replace('Z', '+00:00')) for value in (started, finished))
            if first.tzinfo and last.tzinfo and last >= first:
                duration = int((last - first).total_seconds())
        except (ValueError, TypeError, AttributeError):
            pass
    return dict(job_id=job_id, title=title, environment=environment,
                state=STATES.get(status.get('state'), 'Состояние неизвестно'), result=explanation,
                started=started, finished=finished, duration=duration, counts=public_counts,
                problems=problems, recommendation=recommendation, output_directory=output,
                technical_status=technical, diagnostic=diagnostic)
