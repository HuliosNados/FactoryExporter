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
from .classic_history import _csv_text, _read_pinned
from .job_diagnostics import FAILURE_STATES, diagnose_job, explain_job

LIMIT = 16 * 1024 * 1024
RECEIPT_LIMIT = 64 * 1024 * 1024
UNKNOWN_REASON = 'Причина не определена'
STATES = {'SUBMITTED': 'Принято', 'QUEUED': 'В очереди', 'PREPARING': 'Подготовка',
          'RUNNING': 'Выполняется', 'VERIFYING': 'Проверяется', 'SUCCEEDED': 'Завершено',
          'PARTIAL': 'Частично выгружено', 'FAILED': 'Ошибка', 'BLOCKED': 'Требуется действие',
          'INTERRUPTED': 'Прервано', 'CANCELLED': 'Остановлено'}
CAUSES = {
    'CAX_EXPORT_FAILED': (
        'TIA Portal сообщил об ошибке выгрузки аппаратной конфигурации CAx.',
        'Проверьте журнал CAx и состав устройств в проекте TIA Portal.'),
    'CAX_DEVICE_TYPE_INVALID': (
        'CAx пропустил устройство. Атрибут TypeIdentifier отсутствует или некорректен.',
        'Сверьте тип и версию устройства с каталогом оборудования TIA Portal. Подробности в PARTIAL_native_cax.log.'),
    'HMI_TOPIC_NOT_EXPOSED:ALARMS': (
        'Интерфейс TIA не предоставил список аварий HMI.',
        'Сверьте список аварий с проектом панели.'),
    'HMI_TOPIC_NOT_EXPOSED:RECIPES': (
        'Интерфейс TIA не предоставил рецепты HMI.',
        'Сверьте рецепты с проектом панели.'),
    'NATIVE_BYTES_DO_NOT_PROVE_READABLE_PROTECTED_BODY': (
        'Для защищённого блока не подтверждено чтение логики.',
        'Учитывайте ограничение при проверке цепочек сигнала.'),
    'NAVIGATOR_NOT_IN_LAB_ADAPTER': (
        'Адаптер не поддерживает обход этой части проекта.',
        'Сверьте состав объектов в TIA Portal.'),
    'NO_NATIVE_EXPORT_API': (
        'У объекта нет доступного метода экспорта через Openness.',
        'Проверьте объект в TIA Portal.'),
    'PROJECT_VERSION_NOT_EXPOSED': (
        'TIA Portal не подтвердил версию проекта.',
        'Сверьте версию с исходным проектом.'),
    'CLASSIC_CONTROLLER_UNRESOLVED': (
        'NativeReader не смог однозначно связать программу с ПЛК.',
        'Сверьте привязку программы к станции в исходном проекте перед трассировкой сигнала.'),
    'CLASSIC_BLOCK_INVENTORY_INCOMPLETE': (
        'Чтение списка блоков программы не подтверждено.',
        'Откройте программу в исходном проекте и сверьте список блоков с выгрузкой.'),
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


def _member_csv(path, ref):
    return csv.DictReader(io.StringIO(_csv_text(_member_bytes(path, ref)), newline=''))


def _cax_device_problems(workspace, directory, members):
    log_key = directory + '/partial_cax/PARTIAL_native_cax.log'
    if log_key not in members:
        return []
    data = _member_bytes(within(workspace, log_key), members[log_key])
    try:
        log = _csv_text(data)
    except UnicodeDecodeError:
        log = data.decode('cp1251', errors='replace')
    names = {}
    for line in log.splitlines():
        name, reason, _ = line.partition('ERROR: device ')[2].partition(
            ' is being skipped. The required attribute TypeIdentifier is invalid or missing.')
        if name and reason:
            names[name] = _problem(name, 'CAX_DEVICE_TYPE_INVALID')
    return list(names.values())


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


def _classic_program_problems(root, members, *, native_reader):
    # Program-level gaps can exist without individual block exceptions.
    path = root / 'STEP7_PROGRAM_INSTANCES.csv'
    ref = next((row for row in members if Path(row['path']).name == path.name
                and no_links(row['path']).resolve() == path), None)
    if ref is None:
        if native_reader:
            raise ValueError('JOB_DETAIL_NATIVE_PROGRAM_REPORT_MISSING')
        return []
    programs = _member_csv(path, ref)
    fields = set(programs.fieldnames or ())
    identity_fields = {'IdentityStatus', 'ProgramName', 'ProgramIdentityKey'}
    if native_reader and not identity_fields.issubset(fields):
        raise ValueError('JOB_DETAIL_NATIVE_PROGRAM_FIELDS')

    problems = []
    for row in programs:
        label = ' · '.join(filter(None, (row.get('ProgramName'), row.get('ProgramIdentityKey'))))
        if native_reader and row['IdentityStatus'] == 'CONTROLLER_UNRESOLVED':
            problems.append(_problem(label, 'CLASSIC_CONTROLLER_UNRESOLVED'))
        if row.get('BlockInventoryStatus') not in (None, '', 'READ'):
            problems.append(_problem(label, 'CLASSIC_BLOCK_INVENTORY_INCOMPLETE'))
    return problems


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
        native_reader = request['source'].get('classic_engine') == 'native_reader'
        problems = _classic_program_problems(root, members, native_reader=native_reader)
        if native_reader:
            return problems, output
        for member in members:
            path = no_links(member['path']).resolve()
            if path.name != 'STEP7_EXCEPTIONS.csv':
                continue
            path = within(root, relative_posix(path, root))
            for row in _member_csv(path, member):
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
            seen_cax = False
            for job in audit['jobs']:
                for field, filename in (('errors_by_code', 'errors.jsonl'), ('gaps_by_code', 'gaps.jsonl')):
                    codes = {code for code, count in job.get(field, {}).items()
                             if isinstance(code, str) and _number(count)
                             and ('PROTECTED' not in code or code in CAUSES)}
                    if 'CAX_EXPORT_FAILED' in codes:
                        if not seen_cax:
                            problems.extend(_cax_device_problems(workspace, directory, members)
                                            or [_problem('CAx', 'CAX_EXPORT_FAILED')])
                            seen_cax = True
                        codes.remove('CAX_EXPORT_FAILED')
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
            elif (details.get('delivery_status') == 'SAVED_SHA_DEFERRED'
                    and details.get('delivery_for_receipt_sha256') == details['receipt']['sha256']
                    and delivery.get('path') and Path(delivery['path']).is_dir()):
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
    if (source.get('format') == 'STEP7_CLASSIC' and source.get('classic_engine') == 'native_reader'
            or details.get('classic_native_job_path')):
        environment = 'STEP 7 Classic · NativeReader'
    elif environment == 'Среда не указана':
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
    verification_note = _verification_note(status, details, problems, technical)
    source_path_str = str(source.get('path') or '')
    has_project_override = False
    if source_path_str:
        try:
            from coordinator.settings import get_project_override
            has_project_override = bool(get_project_override(workspace, source_path_str))
        except (OSError, ValueError):
            pass
    quick_actions = _quick_actions(status, source, diagnostic, details, has_project_override=has_project_override)
    return dict(job_id=job_id, title=title, environment=environment,
                state=STATES.get(status.get('state'), 'Состояние неизвестно'), result=explanation,
                started=started, finished=finished, duration=duration, counts=public_counts,
                problems=problems, recommendation=recommendation, output_directory=output,
                technical_status=technical, diagnostic=diagnostic,
                verification_note=verification_note, quick_actions=quick_actions,
                source_path=source_path_str, source_format=source.get('format') or '',
                classic_engine=source.get('classic_engine') or '',
                tia_mode=source.get('tia_mode') or '',
                has_project_override=has_project_override)


def _verification_note(status, details, problems, technical):
    """Build a concise factual summary when verification policies were customized or deferred."""
    summary = details.get('verification_summary') or {}
    delivery_status = details.get('delivery_status')
    if not summary and delivery_status != 'SAVED_SHA_DEFERRED':
        return ''
    parts = []
    if status.get('state') in ('SUCCEEDED', 'PARTIAL'):
        parts.append('Выгрузка сохранена.')
        if problems and not technical.get('problem_placeholder'):
            parts.append(f'Зафиксировано проблем объектов: {len(problems)}.')
    if summary.get('completeness_check') == 'deferred':
        parts.append('Проверка полноты отложена.')
    if summary.get('sha_recheck_status') == 'DEFERRED' or delivery_status == 'SAVED_SHA_DEFERRED':
        parts.append('Повторная сверка SHA-256 отложена.')
    if summary.get('source_freshness_checked') is False:
        parts.append('Актуальность исходника не проверялась.')
    if len(parts) <= 1 and summary.get('completeness_check') != 'deferred' and delivery_status != 'SAVED_SHA_DEFERRED':
        return ''
    return ' '.join(parts)


def _quick_actions(status, source, diagnostic, details, *, has_project_override=False):
    """Return safe, contextual remediation actions surfaced right inside the job card."""
    state = status.get('state') or ''
    fmt = source.get('format') or ''
    source_path_str = str(source.get('path') or '')
    err_text = ' '.join(filter(None, (
        str(details.get('error') or ''),
        str(details.get('limit_reason') or ''),
        str((diagnostic or {}).get('error_code') or ''),
        ' '.join((details.get('admission') or {}).get('reasons') or ()),
    )))
    category = str((diagnostic or {}).get('category') or '')
    terminal = state in ('SUCCEEDED', 'PARTIAL', 'FAILED', 'BLOCKED', 'INTERRUPTED', 'CANCELLED')
    can_retry = terminal and (status.get('execution_kind') != 'NATIVE' or bool(status.get('cleanup_proven'))
                              or (state == 'BLOCKED' and not details.get('native_launch_attempted')))
    actions = []

    if status.get('sealed') and details.get('delivery_status') in ('SAVED_SHA_DEFERRED', 'FAILED'):
        actions.append(dict(
            id='verify_delivery_now',
            label='Проверить SHA-256 сейчас',
            tooltip='Повторно сверить контрольные суммы доставленных файлов без повторного запуска Siemens.',
            params={},
        ))

    if can_retry:
        if any(tok in err_text for tok in ('TOTAL_TIMEOUT', 'TIMEOUT_STEP7_RECOVERY', 'STARTER_TOTAL_TIMEOUT',
                                           'WINCCFLEX_TIMEOUT', 'OPERATION_TIMEOUT:PORTAL_START', 'CLASSIC_TIMEOUT')):
            actions.append(dict(
                id='increase_timeout_retry',
                label='Увеличить таймаут ×2 и повторить',
                tooltip='Увеличить лимит времени для этого проекта, сохранить настройку и добавить новую попытку в очередь.',
                params={'timeout_multiplier': 2.0, 'save_for_project': True},
            ))
        if (category in ('disk_space', 'winccflex_attach')
                or any(tok in err_text for tok in ('DISK_RESERVE', 'WINCCFLEX_SQL_5120'))):
            actions.append(dict(
                id='choose_scratch_retry',
                label='Выбрать временную папку…',
                tooltip='Указать другую временную папку для рабочих копий этого проекта и повторить выгрузку.',
                params={'save_for_project': True},
            ))
        if fmt == 'STEP7_CLASSIC' and source.get('classic_engine') == 'native_reader' and category in (
                'classic_reader_inventory', 'classic_reader_blocks'):
            actions.append(dict(
                id='switch_classic_com_retry',
                label='Повторить через SIMATIC Manager (COM)',
                tooltip='Переключить этот проект на движок SIMATIC Manager (COM) и добавить новую попытку.',
                params={'classic_engine': 'com_legacy', 'save_for_project': True},
            ))
        if (fmt == 'STEP7_CLASSIC' and source.get('classic_engine') != 'native_reader'
                and (state == 'PARTIAL' or 'TIMEOUT_STEP7_RECOVERY' in err_text)):
            actions.append(dict(
                id='retry_stage_recovery',
                label='Повторить этап довыгрузки',
                tooltip='Повторить только довыгрузку оставшихся блоков STEP 7 Classic без сброса сохранённых AWL.',
                params={'retry_stage': 'recovery'},
            ))
        if fmt == 'TIA_PORTAL' and source.get('tia_mode') != 'compact' and (
                'JOB_MEMORY_EARLY_STOP_THRESHOLD' in err_text or 'SYSTEM_MEMORY_STOP_THRESHOLD' in err_text
                or state == 'PARTIAL'):
            actions.append(dict(
                id='switch_tia_compact_retry',
                label='Повторить в профиле TIA Compact',
                tooltip='Переключить проект TIA Portal на быстрый профиль Compact и добавить новую попытку.',
                params={'tia_mode': 'compact', 'save_for_project': True},
            ))
        if any(tok in err_text for tok in ('INSUFFICIENT_SYSTEM_MEMORY_HEADROOM',
                                           'CLASSIC_MEMORY_HEADROOM_REQUIRED',
                                           'STARTER_MEMORY_HEADROOM_REQUIRED')):
            actions.append(dict(
                id='allow_low_ram_retry',
                label='Продолжить при текущем ОЗУ и повторить',
                tooltip='Разрешить запуск при текущем уровне свободной ОЗУ и добавить новую попытку в очередь.',
                params={'allow_low_memory': True},
            ))
        if any(tok in err_text for tok in ('CLASSIC_SOURCE_CHANGED', 'TIA_V17_SOURCE_CHANGED_REFRESH',
                                           'TIA_V17_CONTAINER_CHANGED_REFRESH', 'STARTER_SOURCE_CHANGED',
                                           'STARTER_CONTAINER_CHANGED', 'WINCCFLEX_SOURCE_CHANGED')):
            actions.append(dict(
                id='refresh_source_retry',
                label='Обновить хеш исходника и повторить',
                tooltip='Пересчитать SHA-256 актуального исходника без его изменения и добавить новую попытку.',
                params={'refresh_source_hash': True},
            ))

    if category in ('classic_env', 'tia_env', 'starter_environment', 'winccflex_environment'):
        env_key = {'classic_env': 'classic', 'tia_env': 'tia', 'starter_environment': 'starter',
                   'winccflex_environment': 'winccflex'}[category]
        actions.append(dict(
            id='check_environment',
            label='Проверить среду',
            tooltip='Запустить проверку установленной среды Siemens прямо из карточки задания.',
            params={'env': env_key},
        ))

    if source_path_str:
        actions.append(dict(
            id='project_settings',
            label='Настройки проекта ✓' if has_project_override else 'Настройки проекта…',
            tooltip='Настроить таймаут, временную папку и политики проверок для этого проекта.',
            params={'can_retry': can_retry},
        ))
    return actions
