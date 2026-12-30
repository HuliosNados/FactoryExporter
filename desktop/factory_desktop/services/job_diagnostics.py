"""Operator guidance from status and per-job logs, independent of object evidence."""
import ntpath
import os
import re
import stat
from dataclasses import dataclass

from coordinator.contracts import TERMINAL, uid
from coordinator.files import no_links, shared_read, within
from coordinator.progress import PHASES

REASONS = {
    'TIA_PROJECT_PATH_ALIAS_UNSUPPORTED': (
        'Siemens отказался открывать проект через сокращённое имя пути или виртуальный диск.',
        'Для этого проекта нужен короткий обычный путь. Исходные проекты автоматически не перемещаются и не копируются.'),
    'TIA_PROJECT_PATH_TOO_LONG': (
        'Путь к каталогу проекта слишком длинный для Siemens TIA Portal. Это ограничение Siemens: не более 143 символов для каталога; имя файла в этот лимит не входит.',
        'Уменьшите длину пути: скопируйте всю папку проекта вместе с вложенными файлами в короткий обычный путь, например C:\\Projects\\TIA. На вкладке «Проекты» нажмите «Добавить источник», выберите новую папку и добавьте проект в очередь заново. Приложение не копирует исходники автоматически.'),
    'TIA_PROJECT_UPGRADE_REQUIRED': (
        'TIA Portal требует обновления проекта перед открытием.',
        'Сверьте версию проекта и установленный выпуск TIA Portal. Обновление проекта — отдельная операция; повтор выгрузки не выполняет её автоматически.'),
    'TIA_PROJECT_INCOMPATIBLE': (
        'TIA Portal отказал в открытии проекта из-за несовместимости.',
        'Откройте диагностику и сверьте версию проекта, выпуск и компоненты TIA Portal. Эта ошибка сама по себе не доказывает повреждение проекта.'),
    'TIA_ZERO_EXPORT_COVERAGE': (
        'Проект открылся, но экспортёр не получил ни одного подтверждённого файла RAW.',
        'Посмотрите охват и ограничения API в RAW_AUDIT.json и диагностике. Отсутствие подтверждённых файлов не означает, что в проекте нет данных.'),
    'TIA_V17_SOURCE_CHANGED_DURING_EXPORT': (
        'Проверка после работы TIA Portal обнаружила изменение байтов файлов исходного проекта.',
        'Файлы попытки сохранены для диагностики, но не подтверждены как RAW. По SOURCE_BEFORE.json и SOURCE_AFTER.json выясните, какие файлы изменились, прежде чем планировать следующий запуск.'),
    'TOTAL_TIMEOUT': (
        'Достигнут общий лимит времени выгрузки.',
        'Откройте диагностику и проверьте последний завершённый шаг и результат аудита. Сам факт записи файлов не подтверждает их полноту или пригодность как RAW.'),
    'TIA_V17_REQUIRED_ELEMENTS_MISSING': (
        'TIA Portal сообщил, что не нашёл необходимые элементы для открытия проекта.',
        'Проверьте обновление и компоненты выбранной версии Siemens. Перед повтором проверьте открытие проекта в TIA Portal.'),
    'TIA_V17_CONTAINER_CHANGED_REFRESH': (
        'Содержимое папки TIA изменилось после постановки в очередь.',
        'Обновите список проектов и поставьте исходный проект в очередь заново.'),
    'OPERATION_TIMEOUT:PORTAL_START': (
        'TIA Portal не завершил запуск за отведённое время.',
        'При следующем запуске проверьте окно Openness access. Если Siemens запросит доступ для TiaWorker.exe, подтвердите одну сессию кнопкой Yes.'),
    'TIA_V17_CLEANUP_UNPROVEN': (
        'Не удалось подтвердить завершение процессов этой выгрузки TIA.',
        'Передайте диагностический архив. Повтор доступен после подтверждения завершения процессов или перезапуска Windows.'),
    'CLASSIC_LEGACY_UNVERIFIED_OUTPUT': (
        'Экспортер не смог подтвердить результат предыдущей выгрузки для этого проекта.',
        'На вкладке «Проекты» выберите этот проект, укажите новую пустую папку выгрузки и выберите «Полная выгрузка». Файлы прежней выгрузки останутся в старой папке.'),
    'CLASSIC_LEGACY_FRESH_READINESS_REQUIRED': (
        'Сборке нужна свежая проверка среды STEP 7.',
        'На вкладке «Проекты» нажмите «Проверить среду Simatic Manager». После успешной проверки повторите задание.'),
    'CLASSIC_WINDOWS_SELF_TEST_REQUIRED': (
        'Проверка установки STEP 7 ещё не завершена.',
        'На вкладке «Проекты» нажмите «Проверить среду Simatic Manager», затем повторите задание.'),
    'CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN': (
        'Экспортер не подтвердил завершение процесса Siemens после выгрузки.',
        'Дождитесь завершения процесса. Если пауза сохраняется, откройте нижний статус очереди и проверьте имя процесса.'),
    'NATIVE_RECOVERY_REQUIRES_OWNERSHIP_REVIEW': (
        'Предыдущее задание Siemens прервалось, и завершение его процессов не подтверждено.',
        'Проверьте предыдущее задание в очереди и его диагностику.'),
    'TIMEOUT_STEP7_RECOVERY': (
        'STEP 7 не завершил довыгрузку за отведённое время.',
        'Повторите задание в режиме довыгрузки. Если ошибка повторится, откройте диагностический архив.'),
    'CLASSIC_SOURCE_CHANGED': (
        'Исходный файл проекта изменился после постановки в очередь.',
        'Обновите список проектов и поставьте исходный проект в очередь заново.'),
    'CLASSIC_LEGACY_CANARY_NOT_PROVEN': (
        'Экспортер не смог подтвердить итоговый результат STEP 7.',
        'Проверьте среду Simatic Manager и повторите довыгрузку. Если ошибка повторится, передайте диагностический архив.'),
    'INSUFFICIENT_SYSTEM_MEMORY_HEADROOM': (
        'Недостаточно свободной оперативной памяти для запуска TIA Portal.',
        'Закройте лишние приложения, чтобы освободить оперативную память (рекомендуется не менее 1 ГБ), либо перезапустите очередь и подтвердите продолжение при нехватке памяти (возможны задержки в работе системы).'),
    'CLASSIC_MEMORY_HEADROOM_REQUIRED': (
        'Недостаточно свободной оперативной памяти для запуска Simatic Manager (STEP 7 Classic).',
        'Закройте лишние приложения, чтобы освободить оперативную память, либо перезапустите очередь и подтвердите продолжение при нехватке памяти (возможны задержки в работе системы).'),
    'CLASSIC_LEGACY_SUPERVISOR_FAILED': (
        'Служба выгрузки Simatic Manager (STEP 7 Classic) завершилась с ошибкой.',
        'Проверьте подробности ошибки выше и диагностический архив.'),
}

STATES = {
    'SUBMITTED': ('Задание принято.', 'Дождитесь запуска координатора.'),
    'QUEUED': ('Задание ждёт своей очереди.', 'Посмотрите нижний статус, чтобы узнать, что выполняется или задерживает запуск.'),
    'PREPARING': ('Экспортер проверяет условия запуска.', 'Дождитесь окончания проверки.'),
    'RUNNING': ('Выгрузка выполняется.', 'Следите за текущим шагом в нижней строке.'),
    'VERIFYING': ('Экспортер проверяет записанные файлы.', 'Дождитесь итогового результата.'),
    'SUCCEEDED': ('Выгрузка завершена.', 'Результат доступен в папке выгрузки.'),
    'PARTIAL': ('Часть данных подтверждена; полнота выгрузки не подтверждена.', 'Посмотрите колонки «Пропущено» и «Осталось» и причины ограничений в диагностике.'),
    'INTERRUPTED': ('Выгрузка прервалась.', 'Выберите задание и нажмите «Продолжить / повторить».'),
    'CANCELLED': ('Задание остановлено.', 'Чтобы вернуться к выгрузке, нажмите «Продолжить / повторить».'),
    'BLOCKED': ('Экспортер не смог запустить задание.', 'Передайте диагностический архив для проверки причины.'),
    'FAILED': ('Выгрузка завершилась ошибкой.', 'Передайте диагностический архив для проверки причины.'),
}


def explain_job(status):
    """Provide a compact explanation for the queue."""
    details = status.get('details', {})
    reasons = [details.get('error') or '', details.get('limit_reason') or '',
               *((details.get('admission') or {}).get('reasons') or [])]
    for reason in reasons:
        if any(prefix in reason for prefix in ('STARTER_', 'WINCCFLEX_', 'CLASSIC_NATIVE_')):
            rule, _ = _classify(reason)
            if rule and rule.category.startswith(('starter_', 'winccflex_', 'classic_reader_')):
                return rule.summary, ' '.join(rule.steps)
    if status.get('state') == 'PARTIAL' and any('TOTAL_TIMEOUT' in reason for reason in reasons):
        return ('Достигнут общий лимит времени. Уже проверенные файлы сохранены; полнота выгрузки не подтверждена.',
                'Откройте RAW_AUDIT.json и диагностику, чтобы увидеть подтверждённые файлы и незавершённые шаги. Длительность следующего запуска по этим данным неизвестна.')
    for code, explanation in REASONS.items():
        if any(code in reason for reason in reasons):
            if code == 'TIA_PROJECT_PATH_TOO_LONG':
                source = (status.get('source_path') or details.get('source_path')
                          or (status.get('source') or {}).get('path'))
                if isinstance(source, str) and ntpath.isabs(source):
                    directory = ntpath.dirname(source)
                    if directory:
                        # Siemens/.NET counts UTF-16 code units. No filesystem
                        # access or inferred source path is needed for the label.
                        length = len(directory.encode('utf-16-le')) // 2
                        return explanation[0] + f' Текущая длина каталога: {length} символов.', explanation[1]
                return explanation
            if code == 'CLASSIC_LEGACY_UNVERIFIED_OUTPUT' and '[WinError 2]' in reasons[0]:
                return ('В папке предыдущей выгрузки отсутствует файл, необходимый для проверки результата.',
                        explanation[1])
            if code == 'CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN' and status.get('cleanup_proven'):
                return ('Завершение процессов Siemens уже подтверждено.',
                        'Чтобы получить проверенный результат по этому заданию, повторите довыгрузку.')
            if code == 'CLASSIC_LEGACY_SUPERVISOR_FAILED':
                detail = next((r for r in reasons if code in r), '').split(';', 1)
                extra = detail[1].strip() if len(detail) > 1 else ''
                if extra:
                    return (explanation[0] + '\nПричина: ' + extra[:600], explanation[1])
            return explanation
    if status.get('state')=='PARTIAL' and details.get('winccflex_counts'):
        return ('WinCC flexible разобран частично.', 'Проверьте parse_errors в WINCCFLEX_EXPORT_STATUS.json, включая ссылки и BLOB.')
    if status.get('state') == 'PARTIAL' and details.get('tia_native_run'):
        if details.get('limit_reason') == 'JOB_MEMORY_EARLY_STOP_THRESHOLD':
            return ('Portal достиг лимита памяти. Уже записанные и проверенные файлы сохранены.',
                    'Посмотрите RAW_AUDIT.json в папке выгрузки. Повтор полного обхода может снова упереться в память.')
        return ('Проверенные файлы TIA сохранены. Для ряда объектов доступны только метаданные или есть ограничения API.',
                'Откройте RAW_AUDIT.json в папке выгрузки, чтобы увидеть список файлов и причины ограничений.')
    if any('JOB_MEMORY_EARLY_STOP_THRESHOLD' in r or 'SYSTEM_MEMORY_STOP_THRESHOLD' in r for r in reasons):
        return ('Выгрузка TIA Portal остановлена по ограничению оперативной памяти.',
                'Закройте лишние приложения для освобождения памяти или повторите задание с подтверждением работы при нехватке памяти.')
    return STATES.get(status.get('state'), ('Состояние задания неизвестно.', 'Обновите очередь.'))


FAILURE_STATES = frozenset(('FAILED', 'BLOCKED', 'PARTIAL', 'INTERRUPTED'))
_RETRY = 'В «Заданиях» выберите попытку и нажмите «Повторить».'
_ARCHIVE = 'Если сбой повторится, в окне «Диагностика» нажмите «Создать диагностический архив ZIP» и передайте архив.'


@dataclass(frozen=True)
class _Guidance:
    """Mapping from failure codes/patterns to Russian operator guidance.

    Attributes:
        category: Stable diagnostic category identifier used by tests and UI.
        codes: Space-separated uppercase machine error codes matched first.
        pattern: Optional case-insensitive regex matched when no specific code hits.
        summary: Short operator-facing cause summary.
        steps: Ordered remediation steps rendered as a numbered checklist.
        stage: Default fallback stage code when status carries no finer stage.
        needs_archive: Whether the guidance recommends exporting a diagnostic ZIP.
    """
    category: str
    codes: str
    pattern: str
    summary: str
    steps: tuple[str, ...]
    stage: str = ''
    needs_archive: bool = False


# Specific conditions precede generic wrappers such as a supervisor failure or timeout.
_GUIDANCE = (
    _Guidance('classic_reader_source', 'CLASSIC_NATIVE_SOURCE_REQUIRED CLASSIC_NATIVE_CONTAINER_MISSING', '',
              'NativeReader не нашёл проект .s7p или его папку ombstx.',
              ('Добавьте источник с полной папкой проекта и поставьте его в очередь заново.',),
              'ADMISSION'),
    _Guidance('classic_reader_inventory', 'CLASSIC_NATIVE_NO_OFFLINE_FOLDERS', '',
              'NativeReader не нашёл папок блоков с обеими таблицами BAUSTEIN.DBF и SUBBLK.DBF.',
              ('Проверьте, что сохранена полная папка проекта с ombstx/offline.',
               'Если в полной копии блоки открываются в STEP 7, попробуйте выгрузку через SIMATIC Manager (COM).'),
              'NATIVE_READER_READING'),
    _Guidance('classic_reader_blocks', 'CLASSIC_NATIVE_FOLDER_READ_FAILED', '',
              'NativeReader не смог прочитать данные одной из папок блоков.',
              ('Номер папки и код сбоя есть в технических подробностях.',
               'Сверьте папку с полной копией проекта. Если блоки открываются в STEP 7, попробуйте SIMATIC Manager (COM).'),
              'NATIVE_READER_READING', needs_archive=True),
    _Guidance('winccflex_partial','WINCCFLEX_PARTIAL','',
              'Разбор WinCC flexible неполный. Проверенные файлы сохранены.',
              ('Проверьте parse_errors в WINCCFLEX_EXPORT_STATUS.json и ссылки на тексты, теги и BLOB.',),'WINCCFLEX_PARSING'),
    _Guidance('winccflex_cleanup','WINCCFLEX_DETACH_UNPROVEN WINCCFLEX_SQL_REVIEW_REQUIRED','',
              'SQL Server не подтвердил отсоединение базы.',
              ('Не удаляйте копию. Проверьте SQL и выполните review-winccflex-cleanup для задания.',),'WINCCFLEX_SQL_DETACH'),
    _Guidance('winccflex_version','WINCCFLEX_SQL_948',r'SQL\s*948\b|\bv611\b|major > 12',
              'Версии SQL и MDF несовместимы.',('Для MDF 611 и 782 вместе выберите SQL Server 2014.',),'WINCCFLEX_SQL_ATTACH'),
    _Guidance('winccflex_attach','WINCCFLEX_SQL_5120',r'SQL\s*5120\b|WINCCFLEX.*ATTACH',
              'Ошибка подключения копии к SQL Server.',('Проверьте права службы SQL на временную папку workspace.',),'WINCCFLEX_SQL_ATTACH'),
    _Guidance('winccflex_environment','WINCCFLEX_NO_SQL_INSTANCE WINCCFLEX_ENVIRONMENT_CHECK_REQUIRED','',
              'Нет подтверждённого локального экземпляра SQL.',('Нажмите «Проверить среду WinCC flexible».',),'WINCCFLEX_SOURCE'),
    # STARTER wrappers can contain generic COM, changed-source and cleanup messages.
    # Handle these exact codes before considering the shared Siemens rules.
    _Guidance('starter_environment',
              'STARTER_ENVIRONMENT_CHECK_REQUIRED STARTER_REGISTRATION_CHANGED STARTER_MACHINE_CHANGED '
              'STARTER_BRIDGE_CHANGED STARTER_BRIDGE_RESOURCE_MISSING', '',
              'Требуется проверка среды Siemens STARTER или восстановление файлов моста.',
              ('При отсутствии файлов моста восстановите текущую поставку Factory Exporter.',
               'В «Настройках и среде» нажмите «Проверить среду STARTER» на этом компьютере.', _RETRY),
              'ADMISSION'),
    _Guidance('starter_com_registration',
              'STARTER_COM_NOT_REGISTERED STARTER_INPROC_DLL_NOT_REGISTERED STARTER_COM_DLL_MISSING '
              'STARTER_POWERSHELL_X86_MISSING STARTER_X86_REQUIRED', '',
              'Недоступен 32-битный COM STARTER или среда запуска PowerShell x86.',
              ('Проверьте 32-битную регистрацию Simotion.Application, DLL из InprocServer32 и Windows PowerShell в SysWOW64.',
               'После восстановления установленной среды нажмите «Проверить среду STARTER».'),
              'STARTER_CONNECTING'),
    _Guidance('starter_source_changed',
              'STARTER_SOURCE_CHANGED STARTER_CONTAINER_CHANGED STARTER_SOURCE_CHANGED_DURING_EXPORT '
              'STARTER_AUDIT_SOURCE_UNCHANGED_REQUIRED', '',
              'После выбора изменился файл .s7p или состав контейнера STARTER.',
              ('Завершите редактирование проекта Siemens и согласуйте версию для выгрузки.',
               'Обновите список на вкладке «Проекты» и добавьте актуальный источник в очередь заново.'),
              'STARTER_SOURCE'),
    _Guidance('starter_cleanup', 'STARTER_CLEANUP_UNPROVEN STARTER_AUDIT_CLEANUP_UNPROVEN', '',
              'Координатор не подтвердил завершение процессов STARTER этой попытки.',
              ('Сохраните работу в STARTER и дождитесь завершения u7wdrfax.exe и u7bt04ax.exe этой попытки.',
               'Проверьте завершение командой review-starter-cleanup <job_id> в CLI координатора.',
               'Если процессы остаются, согласуйте перезапуск Windows и повторите проверку.', _ARCHIVE),
              'STARTER_CLOSING', True),
    _Guidance('starter_memory', 'STARTER_MEMORY_HEADROOM_REQUIRED', '',
              'Для воркера Siemens STARTER недостаточно свободной оперативной памяти.',
              ('Освободите ОЗУ, закрыв лишние приложения, и запустите очередь снова.',
               'Если очередь предложит продолжить при нехватке памяти, оцените доступный объём перед подтверждением.'),
              'ADMISSION'),
    _Guidance('starter_timeout', 'STARTER_TOTAL_TIMEOUT', '',
              'Истёк общий таймаут выгрузки Siemens STARTER.',
              ('Проверьте последнюю фазу в журнале. Для большого проекта оцените таймаут starter_timeout_seconds.',
               _RETRY, _ARCHIVE), 'STARTER_XML_EXPORT', True),
    _Guidance('starter_no_devices', 'STARTER_NO_DEVICES_EXPORTED STARTER_AUDIT_ZERO_DEVICES', '',
              'В результате выгрузки Siemens STARTER нет ни одного приводного устройства.',
              ('Проверьте наличие поддерживаемых приводов в исходном проекте STARTER.',
               'Если привод есть, сверьте журнал экспорта устройства в диагностике.'), 'STARTER_PARSING'),
    _Guidance('starter_worker', 'STARTER_WORKER_FAILED', '',
              'Воркер Siemens STARTER завершился с ошибкой.',
              ('Посмотрите последние сообщения воркера и фазу, на которой произошёл сбой.', _ARCHIVE),
              'STARTER_XML_EXPORT', True),
    _Guidance('unverified_output',
              'CLASSIC_LEGACY_UNVERIFIED_OUTPUT CLASSIC_LEGACY_CANARY_NOT_PROVEN JOB_DETAIL_OUTPUT_UNVERIFIED', '',
              'Проверка результата выгрузки не пройдена.',
              ('Сохраните прежнюю папку выгрузки для проверки.',
               'На вкладке «Проекты» выберите проект и укажите новую пустую папку выгрузки.',
               'Выберите «Полная выгрузка» и после завершения проверьте результат в очереди.'), 'VERIFYING'),
    _Guidance('integrity',
              'DELIVERY_MANIFEST_CHANGED DELIVERY_RECEIPT_CHANGED DELIVERY_FILE_CHANGED DELIVERY_PRIOR_RECEIPT_CHANGED '
              'DELIVERY_RECEIPT_MEMBER_MISMATCH DELIVERY_MEMBER_SET JOB_DETAIL_MEMBER_SIZE JSON_SHA256_MISMATCH '
              'JOB_DETAIL_RECEIPT_CONTEXT JOB_DETAIL_OUTPUT_CONTEXT JOB_DETAIL_DELIVERY_CONTEXT JOB_DETAIL_UNSEALED '
              'JOB_DETAIL_EVIDENCE_UNVERIFIED',
              r'sha[-_ ]?256.{0,80}(?:mismatch|changed|не совпад)|raw-файл не соответствует|'
              r'(?:receipt|manifest|file).{0,30}(?:hash|size) mismatch',
              'Квитанция или файлы результата не прошли проверку целостности.',
              ('Отложите использование файлов этой попытки. Сравните их с подтверждённой копией, если она есть.',
               'Выберите новую пустую папку выгрузки и повторите задание.',
               'Проверьте, что у новой попытки появился подтверждённый результат.'), 'VERIFYING'),
    _Guidance('source_changed',
              'TIA_V17_SOURCE_CHANGED_DURING_EXPORT TIA_V17_SOURCE_CHANGED_REFRESH TIA_V17_CONTAINER_CHANGED_REFRESH '
              'CLASSIC_SOURCE_CHANGED CLASSIC_SOURCE_CHANGED_DURING_COPY NATIVE_SOURCE_CHANGED_AT_AUDIT TIA_COPY_SOURCE_CHANGED',
              r'(?:source|container).{0,40}changed|исходн\w+.{0,45}изменил',
              'Проверка обнаружила изменение исходного проекта или его папки.',
              ('Согласуйте с коллегами, какую сохранённую версию проекта нужно выгрузить.',
               'Закройте редактирование проекта в Siemens и обновите список на вкладке «Проекты».',
               'Поставьте актуальный проект в очередь заново.'), 'SOURCE_VERIFY'),
    _Guidance('cleanup',
              'TIA_V17_CLEANUP_UNPROVEN TIA_CONTINUATION_CLEANUP_UNPROVEN OWNED_WORKER_CLEANUP_UNPROVEN '
              'CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN NATIVE_RECOVERY_REQUIRES_OWNERSHIP_REVIEW',
              r'cleanup.{0,30}(?:unproven|not confirmed|failed)|не.*подтверждено завершение процесс',
              'Координатор не смог подтвердить завершение процессов Siemens этой попытки.',
              ('Сохраните работу в Siemens. Проверьте, завершилась ли предыдущая попытка в «Заданиях».',
               'Для STEP 7 нажмите «Проверить завершение STEP 7», если кнопка доступна. При необходимости согласуйте перезапуск Windows.',
               'Если блокировка сохраняется, откройте «Диагностика» и передайте диагностический архив ZIP.'),
              'CLEANUP', True),
    _Guidance('portal_session', 'TIA_V17_PORTAL_SESSION_NOT_PROVEN', '',
              'Координатор не смог подтвердить сеанс TIA Portal, использованный для выгрузки.',
              ('Проверьте среду TIA в настройках и убедитесь, что предыдущая попытка завершилась.',
               'Если обе проверки прошли, повторите задание.', _ARCHIVE), 'CLEANUP', True),
    _Guidance('classic_com_registration', 'REGDB_E_CLASSNOTREG CLASSIC_COM_NOT_REGISTERED',
              r'0x80040154|-2147221164|class not registered|класс не зарегистрирован|com.{0,20}не зарегистрирован',
              'Windows не нашла регистрацию COM-класса Simatic Manager.',
              ('Запустите Simatic Manager вручную и проверьте, что он открывает проект.',
               'В «Настройках» → «Среда Siemens и ОЗУ» нажмите «Проверить среду Classic».',
               'Если проверка снова не видит COM, попросите администратора восстановить установку STEP 7.'), 'CLASSIC_CONNECTING'),
    _Guidance('classic_com_start', 'CO_E_SERVER_EXEC_FAILURE',
              r'0x80080005|-2146959355|server execution failed',
              'Windows не смогла запустить COM-сервер Simatic Manager.',
              ('Запустите Simatic Manager вручную в той же сессии Windows и ответьте на появившиеся запросы.',
               'В «Настройках» → «Среда Siemens и ОЗУ» нажмите «Проверить среду Classic».', _RETRY), 'CLASSIC_CONNECTING'),
    _Guidance('classic_com_busy', 'RPC_E_CALL_REJECTED RPC_E_SERVERCALL_RETRYLATER CLASSIC_COM_DIALOG_OPEN',
              r'0x80010001|-2147418111|0x8001010a|-2147417846|call was rejected by callee|'
              r'(?:dialog|диалог).{0,38}simatic|simatic.{0,45}(?:modal|диалог|dialog)',
              'Simatic Manager занят или отклонил вызов COM. Возможная причина — открытое окно запроса.',
              ('Переключитесь в Simatic Manager и проверьте запросы, в том числе окна за основным окном.',
               'Ответьте на запрос или дождитесь окончания текущей операции.', _RETRY), 'CLASSIC_CONNECTING'),
    _Guidance('classic_project_missing',
              'CLASSIC_COM_PROJECT_NOT_FOUND CLASSIC_PROJECT_NOT_IN_COM CLASSIC_LEGACY_COM_PATH_MISMATCH '
              'CLASSIC_COPY_NOT_VISIBLE CLASSIC_COM_SELECTION_REQUIRED CLASSIC_LEGACY_COM_SELECTION_REQUIRED',
              r'project.{0,60}(?:not in (?:the )?com|not found in com|not visible in com)|'
              r'проект.{0,35}не найден.{0,25}com',
              'В списке COM Simatic Manager нет однозначного соответствия выбранному проекту.',
              ('Откройте нужный проект в Simatic Manager и сверьте его путь с выбранным источником.',
               'В «Проектах» нажмите «Обновить COM» или «+ Добавить…» и выберите нужную папку.',
               'Выберите точное совпадение и добавьте задание заново.'), 'CLASSIC_RESOLVING'),
    _Guidance('project_in_use', 'CLASSIC_PROJECT_ALREADY_OPEN TIA_PROJECT_ALREADY_OPEN',
              r'(?:project|проект).{0,60}(?:already open|another process|уже открыт|другом процессе)',
              'Проект уже открыт или занят в другом процессе Siemens.',
              ('Найдите другую сессию Siemens и уточните, кто работает с проектом.',
               'Сохраните изменения и закройте проект в этой сессии, если это разрешено.', _RETRY), 'PROJECT_OPEN'),
    _Guidance('openness', 'OPENNESS_ACCESS_DENIED OPENNESS_ACCESS_TIMEOUT OPENNESS_ACCESS_REQUIRED '
              'OPENNESS_EFFECTIVE_GROUP_MEMBERSHIP_REQUIRED',
              r'openness.{0,65}(?:denied|refused|waiting|confirm|prompt|dialog|'
              r'reject|timeout|access request|отказ|ожидани|запрос)|(?:waiting|denied).{0,40}openness access',
              'TIA Portal ожидает подтверждения Openness Access или отказал в доступе.',
              ('При запуске TIA Portal найдите окно Openness Access, в том числе за другими окнами.',
               'Если запрос относится к доверенному TiaWorker.exe этой попытки, нажмите Yes. '
               'Yes to all используйте только при наличии разрешения на постоянный доступ.',
               'Если Windows не даёт подтвердить запрос или окно не появляется, проверьте среду TIA в настройках '
               'и попросите администратора проверить членство в Siemens TIA Openness.'), 'PORTAL_START'),
    _Guidance('portal_timeout', 'OPERATION_TIMEOUT:PORTAL_START TIA_PORTAL_START_TIMEOUT',
              r'(?:portal|портал).{0,35}(?:start|launch|запуск).{0,25}(?:timed? out|timeout|таймаут)',
              REASONS['OPERATION_TIMEOUT:PORTAL_START'][0],
              ('При повторе проверьте, появилось ли окно Openness Access. Подтвердите доверенный запрос кнопкой Yes.',
               'Если окно запроса не появляется, запустите TIA Portal вручную и проверьте среду TIA в настройках.', _RETRY), 'PORTAL_START'),
    _Guidance('path_length', 'TIA_PROJECT_PATH_TOO_LONG CLASSIC_PROJECT_PATH_TOO_LONG PATH_TOO_LONG',
              r'path(?:toolongexception|.{0,25}(?:too long|143|exceeds))|(?:путь|каталог).{0,38}(?:143|слишком длин)',
              'Путь к папке проекта превышает допустимую длину. Для TIA Portal лимит каталога составляет 143 символа.',
              ('Скопируйте всю папку проекта с вложенными файлами в короткий обычный путь. Для TIA — до 143 символов.',
               'В «Проектах» нажмите «+ Добавить…» и выберите новую папку.',
               'Выберите проект из этой папки и поставьте его в очередь заново.'), 'PREPARING'),
    _Guidance('path_alias', 'TIA_PROJECT_PATH_ALIAS_UNSUPPORTED', '',
              REASONS['TIA_PROJECT_PATH_ALIAS_UNSUPPORTED'][0],
              ('В Проводнике откройте проект по обычному пути без сокращённого имени или виртуального диска.',
               'Добавьте папку по этому пути через «Проекты» → «+ Добавить…» и поставьте проект заново.'), 'PREPARING'),
    _Guidance('tia_upgrade', 'TIA_PROJECT_UPGRADE_REQUIRED',
              r'upgrad(?:e|ing).{0,30}required|project.{0,60}(?:must|needs to).{0,20}upgrad|требуется обновление проекта',
              REASONS['TIA_PROJECT_UPGRADE_REQUIRED'][0],
              ('Сверьте версию проекта с выпуском TIA Portal в «Справка» → «О программе».',
               'Используйте совместимый выпуск или согласуйте обновление отдельной копии проекта средствами Siemens.',
               'Проверьте открытие выбранной копии в TIA Portal, затем добавьте её в очередь.'), 'PROJECT_OPEN'),
    _Guidance('tia_components', 'TIA_V17_REQUIRED_ELEMENTS_MISSING TIA_REQUIRED_OPTIONS_MISSING TIA_HSP_MISSING',
              r'(?:wincc|startdrive|safety|hsp|support package|option package).{0,55}(?:not installed|missing|required)|'
              r'(?:missing|required|install|отсутств).{0,55}(?:wincc|startdrive|safety|hsp|support package|option package)|'
              r'required project elements are missing',
              'TIA Portal сообщил, что для открытия или обработки проекта не хватает необходимых компонентов.',
              ('Откройте проект вручную в выбранной версии TIA Portal и прочитайте список требуемых компонентов.',
               'Попросите администратора установить указанные опции или HSP для этой версии. '
               'Проверьте WinCC, Startdrive и Safety, если они перечислены.',
               'Убедитесь, что проект открывается, и повторите выгрузку.'), 'PROJECT_OPEN'),
    _Guidance('tia_version', 'TIA_PROJECT_INCOMPATIBLE TIA_PROJECT_VERSION_MISMATCH NATIVE_PROJECT_VERSION_MISMATCH',
              r'compatibility error|version mismatch|(?:project|portal).{0,55}(?:incompatible|newer version|different version|'
              r'higher version|earlier version|created with version)|несовместим\w+ верси',
              'Версия проекта несовместима с выбранной версией TIA Portal.',
              ('В TIA Portal проверьте выпуск в «Справка» → «О программе», а версию проекта — в свойствах или имени файла.',
               'Выберите поддерживаемый выпуск TIA Portal и проверьте открытие проекта вручную.', _RETRY), 'PROJECT_OPEN'),
    _Guidance('protected', 'PASSWORD_REQUIRED KNOW_HOW_PROTECTED TIA_PROJECT_PASSWORD_REQUIRED',
              r'know[ _-]?how[ _-]?protect|password.{0,28}(?:required|protected|invalid)|'
              r'(?:protected|requires?).{0,28}password|(?:парол|защит).{0,35}(?:требуется|know-how)|'
              r'^(?:[A-Za-z]+Error\s*:\s*)?PROTECTED$',
              'Siemens запросил авторизацию или сообщил о защите проекта.',
              ('Проверьте в Siemens, какой запрос авторизации появляется при открытии или выгрузке.',
               'Обратитесь к владельцу проекта за разрешённым способом доступа или доступной версией исходника.',
               'После получения доступа проверьте операцию в Siemens и повторите задание.'), 'PROJECT_OPEN'),
    _Guidance('classic_readiness', 'CLASSIC_LEGACY_FRESH_READINESS_REQUIRED CLASSIC_WINDOWS_SELF_TEST_REQUIRED', '',
              'Для запуска STEP 7 требуется актуальная проверка среды.',
              ('В «Настройках» → «Среда Siemens и ОЗУ» нажмите «Проверить среду Classic».', _RETRY), 'PREPARING'),
    _Guidance('tia_readiness', 'TIA_V17_ENVIRONMENT_CHECK_REQUIRED', '',
              'Для запуска TIA Portal требуется проверка среды.',
              ('Откройте «Настройки» → «Среда Siemens и ОЗУ» и нажмите «Проверить среду TIA».', _RETRY), 'PREPARING'),
    _Guidance('memory', 'JOB_MEMORY_EARLY_STOP_THRESHOLD SYSTEM_MEMORY_STOP_THRESHOLD '
              'CLASSIC_MEMORY_HEADROOM_REQUIRED INSUFFICIENT_SYSTEM_MEMORY_HEADROOM',
              r'outofmemoryexception|memoryerror|out of memory|(?:insufficient|low).{0,15}memory|'
              r'нехватк\w+.{0,15}(?:памяти|озу)|недостаточно.{0,25}(?:памяти|озу)',
              'Запуск или выгрузка остановлены из-за ограничения оперативной памяти.',
              ('В «Диспетчере задач» откройте «Производительность» → «Память» и проверьте доступную ОЗУ.',
               'Сохраните работу и закройте ненужные приложения и неиспользуемые сессии Siemens.',
               'Повторите задание после освобождения памяти.'), ''),
    _Guidance('coordinator_busy', 'COORDINATOR_BUSY', '',
              'Другой процесс координатора уже выполняет операцию с этой очередью.',
              ('Проверьте текущую операцию в нижней строке Factory Exporter и дождитесь её завершения или паузы.',
               'Обновите очередь и повторите нужное действие. При открытых копиях Factory Exporter оставьте одну очередь.'), 'QUEUED'),
    _Guidance('disk_space', 'DELIVERY_DISK_RESERVE NATIVE_DISK_RESERVE NATIVE_DISK_RESERVE_AFTER_COPY DISK_FULL ENOSPC',
              r'winerror (?:39|112)\b|errno 28\b|not enough (?:disk )?space|no space left|'
              r'недостаточно.{0,24}места',
              'На диске не хватает свободного места для записи результата.',
              ('В Проводнике проверьте свободное место на диске рабочей папки и диске назначения.',
               'Освободите место или выберите другую папку выгрузки на диске с запасом места.', _RETRY), 'DELIVERY'),
    _Guidance('destination', 'DELIVERY_DESTINATION_NOT_DIRECTORY DELIVERY_WORKSPACE_OVERLAP '
              'DELIVERY_SOURCE_OVERLAP DELIVERY_DESTINATION_ABSOLUTE_REQUIRED OUTPUT_DIR_NOT_WRITABLE',
              r'(?:delivery|destination|output directory|output folder).{0,55}(?:permission|denied|unavailable|'
              r'not writable|not accessible)|папк\w+ выгрузки.{0,30}(?:недоступ|нет прав)',
              'Выбранная папка выгрузки недоступна для записи или не подходит для сохранения результата.',
              ('Откройте выбранную папку в Проводнике и убедитесь, что можете создать в ней файл.',
               'На вкладке «Проекты» выберите доступную пустую папку вне исходного проекта и рабочего пространства.',
               'Поставьте задание в очередь с новой папкой выгрузки.'), 'DELIVERY'),
    _Guidance('file_in_use', 'ERROR_SHARING_VIOLATION',
              r'winerror 32\b|sharing violation|being used by another process|занят другим процессом',
              'Windows сообщила, что нужный файл используется другим процессом.',
              ('Посмотрите имя файла в технической причине и закройте редактор или окно Siemens, где оно используется.',
               'Если файл находится в общей папке, уточните у коллег, кто держит его открытым.', _RETRY), ''),
    _Guidance('permission', 'ACCESS_DENIED ERROR_ACCESS_DENIED E_ACCESSDENIED',
              r'winerror 5\b|0x80070005|-2147024891|permissionerror|unauthorizedaccessexception|'
              r'permission denied|access is denied|отказано в доступе',
              'Windows отказала в доступе к файлу или папке.',
              ('Посмотрите путь в технической причине. В Проводнике откройте «Свойства» → «Безопасность».',
               'Проверьте право чтения для исходника и право записи для папки выгрузки. При необходимости обратитесь к администратору.',
               _RETRY), ''),
    _Guidance('file_missing', 'ERROR_FILE_NOT_FOUND ERROR_PATH_NOT_FOUND',
              r'winerror [23]\b|filenotfounderror|directorynotfoundexception|cannot find the (?:file|path) specified',
              'Windows не нашла нужный файл или каталог.',
              ('Сверьте путь из технической причины с Проводником. Для сетевой папки проверьте подключение.',
               'Если исходный проект переместили, добавьте его папку на вкладке «Проекты» и поставьте задание заново.',
               'Если отсутствует папка результата, выберите доступную папку и повторите выгрузку.'), ''),
    _Guidance('timeout', 'TOTAL_TIMEOUT OPERATION_TIMEOUT TIMEOUT TIMEOUT_STEP7 TIMEOUT_STEP7_RECOVERY CLASSIC_COM_TIMEOUT',
              r'\btimeout(?:error|exception)?\b|timed out|истекло время|таймаут',
              'Siemens не завершил операцию за отведённое время.',
              ('Проверьте указанный этап и фрагмент журнала. В Siemens проверьте, не ожидает ли операция ответа в диалоге.',
               'Откройте проект вручную и убедитесь, что нужная операция доступна.', _RETRY), ''),
    _Guidance('incomplete_export', 'TIA_ZERO_EXPORT_COVERAGE NATIVE_API_COVERAGE EXPORT_RETURNED_WITHOUT_FILES '
              'EXPORT_RETURNED_ONLY_EMPTY_FILES', '',
              'Полнота выгрузки не подтверждена. Часть данных может быть недоступна через API Siemens.',
              ('В результате задания проверьте подтверждённые файлы и ограничения в RAW_AUDIT.json, если отчёт доступен.',
               'Откройте нужный раздел проекта в Siemens и проверьте доступный способ выгрузки.'), 'TIA_AUDIT'),
    _Guidance('classic_supervisor', 'CLASSIC_LEGACY_SUPERVISOR_FAILED CLASSIC_COM_CATALOG_FAILED', '',
              REASONS['CLASSIC_LEGACY_SUPERVISOR_FAILED'][0],
              ('Проверьте техническую причину и нажмите «Проверить среду Classic» в настройках среды.',
               'После успешной проверки повторите задание.', _ARCHIVE), '', True),
)

# Machine codes are uppercase; case-sensitive matching with full identifier boundaries
# prevents lowercase prose words (e.g. "timeout") from eclipsing specific regex rules.
_RULES = tuple((rule, re.compile(
    r'(?<![A-Za-z0-9_])(?:' + '|'.join(map(re.escape, rule.codes.split())) + r')(?![A-Za-z0-9_])'),
    re.compile(rule.pattern, re.I) if rule.pattern else None) for rule in _GUIDANCE)
# Generic single-word codes are deferred during Pass 1 so specific rules' regexes
# (such as Openness or portal-start timeouts) can match first.
_DEFERRED_CODES = frozenset(('TIMEOUT',))
_CLEANUP_CONFIRMED = _Guidance(
    'cleanup_confirmed', '', '', 'Завершение процессов Siemens уже подтверждено.',
    ('Проверьте, что очередь показывает эту попытку как завершённую.', _RETRY), 'CLEANUP')
_CODE = re.compile(r'(?<![\w-])(?:[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?:\s*:[A-Z0-9_]+)?|'
                   r'0x[0-9A-Fa-f]{8}|WinError \d+)(?!\w)')
_TIMEOUT_CODE = re.compile(r'\bOPERATION_TIMEOUT:([A-Z][A-Z0-9_]*)\b', re.I)
_STAGES = {
    **PHASES, 'PORTAL_START': 'Запуск TIA Portal', 'TIA_PORTAL_START': 'Запуск TIA Portal',
    'OPEN': 'Открытие проекта', 'PROJECT_OPEN': 'Открытие проекта', 'OPEN_PROJECT': 'Открытие проекта',
    'LOAD_API': 'Загрузка API Siemens', 'VALIDATE_API_CONTRACT': 'Проверка API Siemens',
    'PORTAL_REGISTRATION': 'Подключение к TIA Portal', 'INVENTORY': 'Инвентаризация объектов',
    'TRAVERSE': 'Обход объектов проекта', 'EXPORT': 'Выгрузка объектов',
    'ENUMERATE': 'Перечисление объектов проекта', 'NAVIGATE': 'Обход структуры проекта',
    'ATTRIBUTE_DISCOVERY': 'Поиск атрибутов объекта', 'ATTRIBUTE_READ': 'Чтение атрибутов объекта',
    'PROPERTY_READ': 'Чтение свойств объекта', 'ESSENTIAL_PROPERTY_READ': 'Чтение обязательных свойств объекта',
    'SOFTWARE_SERVICE': 'Подключение к программной части PLC', 'NETWORK_SERVICE': 'Подключение к сетевой конфигурации',
    'NAVIGATOR_DISCOVERY': 'Чтение структуры проекта', 'CLOSE_COPY': 'Закрытие рабочей копии',
    'PORTAL_DISPOSE': 'Завершение TIA Portal', 'GUI_PORTAL_START': 'Запуск TIA Portal с интерфейсом',
    'GUI_WAIT_UI_OPEN_VERIFIED_COPY': 'Ожидание открытия рабочей копии в TIA Portal',
    'NATIVE_EXPORT': 'Выгрузка объектов', 'BULK_EXPORT': 'Пакетная выгрузка объектов',
    'CAX_SERVICE': 'Подключение службы CAx', 'CAX_EXPORT': 'Выгрузка аппаратной конфигурации CAx',
    'VERIFY': 'Проверка результата', 'AUDIT': 'Проверка результата',
    'CLOSE': 'Закрытие проекта', 'PROJECT_CLOSE': 'Закрытие проекта',
    'DISPOSE': 'Завершение сеанса Siemens', 'CLEANUP': 'Завершение процессов Siemens',
    'ADMISSION': 'Проверка условий запуска', 'QUEUE': 'Работа с очередью',
    'PHASE1': 'Быстрая выгрузка STEP 7', 'PHASE2': 'Довыгрузка STEP 7',
    'NATIVE_READER_STARTING': 'Подготовка NativeReader',
    'NATIVE_READER_READING': 'Чтение проекта NativeReader',
    'NATIVE_READER_WRITING': 'Запись RAW NativeReader',
    'WINCCFLEX_SOURCE':'Проверка панелей',
    'WINCCFLEX_COPY':'Копирование активных файлов',
    'WINCCFLEX_SQL_ATTACH':'Подключение копии к SQL Server',
    'WINCCFLEX_EXTRACT':'Чтение таблиц WinCC flexible',
    'WINCCFLEX_SQL_DETACH':'Отсоединение базы',
    'WINCCFLEX_PARSING':'Разбор WinCC flexible',
    'STARTER_SOURCE': 'Проверка исходника STARTER',
    'STARTER_COPY': 'Копирование проекта STARTER',
    'STARTER_CONNECTING': 'Подключение к COM STARTER',
    'STARTER_OPENING': 'Открытие копии в STARTER',
    'STARTER_XML_EXPORT': 'Выгрузка XML STARTER',
    'STARTER_COM_ENRICH': 'Чтение параметров и BICO через COM STARTER',
    'STARTER_CLOSING': 'Закрытие проекта и завершение STARTER',
    'STARTER_PARSING': 'Обработка XML и отчётов STARTER',
}
_LOG_BYTES = 32 * 1024
_LOG_LINES = 25


def _job_log_tail(workspace, job_id):
    """Read up to the last ``_LOG_LINES`` non-empty lines from this job's log.

    Security and safety boundaries:
    - Validates ``job_id`` as a UUID via ``uid()`` and rejects symlinks/reparse
      points via ``no_links()`` and ``S_ISREG`` on both path and open descriptor.
    - Reads only the final ``_LOG_BYTES`` (32 KiB) from fixed per-job relative
      paths under ``logs/jobs/`` and skips binary files containing NUL bytes.
    - Never raises; returns ``''`` on missing, unreadable, or untrusted files.
    """
    if workspace is None:
        return ''
    try:
        uid(job_id)
        root = no_links(workspace)
    except (OSError, RuntimeError, TypeError, ValueError):
        return ''
    for relative in (f'{job_id}.log', f'{job_id}/stderr.log', f'{job_id}/worker.log', f'{job_id}/stdout.log'):
        try:
            path = no_links(within(root, f'logs/jobs/{relative}'))
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
            with shared_read(path) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    continue
                offset = max(0, info.st_size - _LOG_BYTES)
                stream.seek(offset)
                data = stream.read(_LOG_BYTES)
            if not data or b'\x00' in data:
                continue
            if offset and b'\n' in data:
                data = data.partition(b'\n')[2]
            lines = [line.strip() for line in data.decode('utf-8-sig', errors='replace').splitlines() if line.strip()]
            if lines:
                return '\n'.join(lines[-_LOG_LINES:])
        except (OSError, RuntimeError, ValueError):
            continue
    return ''


def _texts(value):
    """Extract bounded diagnostic strings from scalar, sequence, or exception dict values.

    Only explicit error keys are read from dicts so arbitrary status objects are
    never serialized into operator diagnostics.
    """
    if isinstance(value, str):
        return [value.strip()[:4096]] if value.strip() else []
    if isinstance(value, (tuple, list)):
        return [item.strip()[:4096] for item in value[:16] if isinstance(item, str) and item.strip()]
    if isinstance(value, dict):
        parts = [str(value[key]).strip()[:1024] for key in (
            'code', 'type', 'exception_type', 'message', 'error', 'exception', 'hresult',
        ) if isinstance(value.get(key), (str, int)) and str(value[key]).strip()]
        return [' · '.join(parts)] if parts else []
    return []


def _classify(message):
    """Match one error string against ``_RULES`` and return ``(rule, code)``.

    Two-pass precedence:
    1. Exact uppercase machine codes in ``_GUIDANCE`` order. Generic wrappers
       (``classic_supervisor``) and bare generic tokens in ``_DEFERRED_CODES``
       are recorded as a fallback rather than returning immediately so more
       specific codes or Pass 2 patterns can override them.
    2. Case-insensitive regex patterns in ``_GUIDANCE`` order. If Pass 2 hits
       the same rule as a deferred fallback code, that fallback code is kept.

    Returns ``(None, '')`` when no rule matches.
    """
    fallback = (None, '')
    for rule, codes, _ in _RULES:
        if match := codes.search(message):
            timeout = _TIMEOUT_CODE.search(message)
            code = (timeout[0] if rule.category == 'timeout' and timeout else match[0]).upper()
            if rule.category != 'classic_supervisor' and code not in _DEFERRED_CODES:
                return rule, code
            # Prefer a non-supervisor deferred fallback over a generic supervisor wrapper.
            if fallback[0] is None or (fallback[0].category == 'classic_supervisor'
                                       and rule.category != 'classic_supervisor'):
                fallback = rule, code
    for rule, _, pattern in _RULES:
        if pattern and pattern.search(message):
            if fallback[0] is rule:
                return rule, fallback[1]
            code = _CODE.search(message)
            return rule, code[0] if code else ''
    return fallback


def _phase_label(value):
    """Translate a raw coordinator/worker stage or phase token into Russian text."""
    value = ' '.join(value.split())[:120]
    normalized = value.replace('-', '_').replace(' ', '_').upper()
    if normalized in _STAGES:
        return _STAGES[normalized]
    if normalized.startswith('CAMPAIGN_EXPORT_'):
        return f'Выгрузка раздела TIA ({value})'
    if normalized.startswith(('EXPORT_', 'CLASSIC_EXPORT_')):
        return f'Выгрузка объектов ({value})'
    if normalized.startswith(('CAMPAIGN_', 'DIAGNOSTIC_')):
        return f'Обход объектов TIA ({value})'
    return f'Этап «{value}»' if value.isascii() else value


def _stage(status, details, rule, code):
    """Determine the best operator-facing failure stage label.

    Resolution order: explicit stage fields in ``details``/``status`` -> stage
    suffix of ``OPERATION_TIMEOUT:<STAGE>`` -> non-terminal fine-grained ``phase``
    -> matched rule's default stage -> coarse ``PREPARING``/``RUNNING`` phase ->
    state caption (or ``'Не указан'`` for failure states without stage metadata).
    """
    for key in ('stage', 'progress_stage', 'last_stage', 'current_step'):
        for value in (details.get(key), status.get(key)):
            if isinstance(value, str) and value.strip():
                return _phase_label(value)
    timeout = _TIMEOUT_CODE.search(code)
    phase = details.get('phase') or status.get('phase')
    if timeout:
        stage = timeout[1].upper()
    elif isinstance(phase, str) and phase.upper() in _STAGES and phase.upper() not in TERMINAL | {'PREPARING', 'RUNNING'}:
        stage = phase
    else:
        stage = (rule.stage if rule else '') or (phase if phase in ('PREPARING', 'RUNNING') else '')
    if stage:
        return _phase_label(stage)
    if isinstance(phase, str) and phase.strip() and phase.upper() not in TERMINAL:
        return _phase_label(phase)
    return _STAGES.get(status.get('state'), 'Не указан') if status.get('state') not in FAILURE_STATES else 'Не указан'


def diagnose_job(status, workspace=None):
    """Build structured operator guidance from job status and optional per-job log.

    This diagnostic is strictly job-level and never serves as receipt-verified
    proof about individual Siemens objects.

    Args:
        status: Coordinator job status dict (typically from ``get_status``).
        workspace: Optional workspace root used to read the bounded tail of the
            job's own log file when ``status['state'] in FAILURE_STATES``.

    Returns:
        dict with keys:
        - ``summary`` (str): Plain-language Russian explanation of the outcome.
        - ``category`` (str): Matched ``_Guidance.category`` or ``'unknown'``.
        - ``stage`` (str): Human-readable Russian label of the failure stage.
        - ``error_code`` (str): Best detected machine code (may be ``''``).
        - ``raw_error`` (str): Deduplicated raw error lines (capped at 8 KiB).
        - ``causes`` (list[str]): Single-item list with ``summary`` if matched, else ``[]``.
        - ``checklist`` (list[str]): Numbered Russian remediation steps (``'1. ...'``).
        - ``log_excerpt`` (str): Bounded job log tail (empty for non-failures or missing log).
        - ``needs_archive`` (bool): True when the guidance explicitly asks for a ZIP archive.
    """
    details = status.get('details') or {}
    state = status.get('state')
    admission = details.get('admission') or {}
    explicit_code = next(iter(_texts(details.get('error_code')) + _texts(status.get('error_code'))), '')
    fields = ('error', 'limit_reason', 'worker_error', 'worker_exception', 'com_error', 'com_exception', 'delivery_error')
    messages = [text for field in fields for scope in (details, status) for text in _texts(scope.get(field))]
    messages.extend(_texts(admission.get('reasons')))
    cleanup = _texts(details.get('cleanup_error')) + _texts(status.get('cleanup_error'))
    evidence = _texts(details.get('evidence_error'))
    excerpt = _job_log_tail(workspace, status.get('job_id')) if state in FAILURE_STATES else ''

    candidates = [' '.join((explicit_code, messages[0])) if explicit_code and messages else explicit_code,
                  *messages, *cleanup]
    if evidence:
        candidates.extend((*evidence, 'JOB_DETAIL_EVIDENCE_UNVERIFIED'))
    # A specific underlying error can explain a generic supervisor failure.
    rule, code = None, ''
    for message in (*candidates, *reversed(excerpt.splitlines())):
        matched, detected = _classify(message)
        if matched and (rule is None or rule.category == 'classic_supervisor'):
            rule, code = matched, detected
            if rule.category != 'classic_supervisor':
                break
    if not rule and state == 'PARTIAL' and details.get('winccflex_counts'):
        rule, code = _classify('WINCCFLEX_PARTIAL')
    if cleanup and rule is None:
        rule, _ = _classify('OWNED_WORKER_CLEANUP_UNPROVEN')
    if code == 'CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN' and status.get('cleanup_proven') is True:
        rule = _CLEANUP_CONFIRMED
    if rule is None and not messages and state == 'PARTIAL' and details.get('tia_native_run') and not cleanup:
        rule, code = _classify('NATIVE_API_COVERAGE')
        code = ''
    if not explicit_code and not code:
        match = next((match for text in candidates if (match := _CODE.search(text))), None)
        if match:
            code = match[0]
    error_code = (code if code.startswith(explicit_code + ':') else explicit_code[:160]) or code
    raw_error = '\n'.join(dict.fromkeys((*messages, *cleanup, *evidence)))[:8192]

    explanation, recommendation = STATES.get(state, ('Состояние задания неизвестно.', 'Обновите очередь.'))
    if rule:
        summary, steps, needs_archive = rule.summary, rule.steps, rule.needs_archive
    elif state in FAILURE_STATES:
        if state == 'PARTIAL':
            explanation = 'Полнота выгрузки не подтверждена.'
        summary = explanation + ' По данным задания точную причину определить не удалось.'
        steps = ('Проверьте последний этап и раскройте фрагмент журнала, если он доступен.',
                 'В окне «Диагностика» нажмите «Создать диагностический архив ZIP» и передайте архив.')
        needs_archive = True
    else:
        summary, steps, needs_archive = explanation, (recommendation,), False
    return dict(summary=summary, category=rule.category if rule else 'unknown', stage=_stage(status, details, rule, error_code),
                error_code=error_code, raw_error=raw_error, causes=[summary] if rule else [],
                checklist=[f'{index}. {step}' for index, step in enumerate(steps, 1)],
                log_excerpt=excerpt, needs_archive=needs_archive)

