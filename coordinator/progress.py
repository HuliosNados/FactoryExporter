"""Truthful, renderer-independent progress: completed attempts and observed work."""
from datetime import datetime,timezone
from .contracts import ACTIVE,TERMINAL

PHASES={'SUBMITTED':'Постановка в очередь','QUEUED':'Ожидание очереди','PREPARING':'Подготовка проекта',
 'RUNNING':'Выгрузка','VERIFYING':'Проверка результата','BACKUP':'Резервная копия','SNAPSHOT':'Снимок очереди',
 'DELIVERY':'Сохранение в выбранную папку',
 'SUCCEEDED':'Выполнено','PARTIAL':'Часть данных недоступна','FAILED':'Ошибка','BLOCKED':'Требуется действие',
 'INTERRUPTED':'Прервано','CANCELLED':'Остановлено','CLASSIC_CONNECTING':'Подключение к Simatic Manager',
 'CLASSIC_RESOLVING':'Поиск точного проекта','CLASSIC_OPEN_COPY':'Открытие рабочей копии в Simatic Manager','CLASSIC_INVENTORY':'Инвентаризация программ',
 'CLASSIC_EXPORTING':'Экспорт исходников STEP7','CLASSIC_VERIFYING':'Проверка блоков',
 'CLASSIC_SUMMARY':'Сохранение результата','CLASSIC_INDEXING':'Подготовка индексов',
 'NATIVE_SELECTED_EXPORT':'Экспорт объектов TIA','NATIVE_OPEN_ONLY':'Проверка открытия TIA',
 'TIA_COPY':'Проверка и копирование проекта TIA','TIA_SOURCE':'Проверка исходного проекта TIA','TIA_START':'Запуск TIA Portal',
 'TIA_PORTAL_START':'Запуск TIA Portal. Если Siemens запросит доступ, нажмите Yes',
 'TIA_OPEN':'Открытие исходного проекта TIA','TIA_EXPORT':'Обход и выгрузка объектов TIA',
 'TIA_HARDWARE':'Выгрузка аппаратной конфигурации CAx','TIA_AUDIT':'Проверка файлов TIA',
 'OFFLINE_INDEX_REBUILD':'Пересборка общего индекса','SOURCE_COPY':'Копирование проекта',
 'SOURCE_VERIFY':'Проверка исходного проекта','CLASSIC_LEGACY_RESUME':'Проверка прежней выгрузки',
 'CLASSIC_PHASE1':'Быстрая выгрузка STEP7','CLASSIC_PHASE2':'Довыгрузка недостающих блоков',
 'CLASSIC_LEGACY_CLEANUP_WAIT':'Ожидание завершения процесса STEP 7',
 'CLASSIC_COM_CATALOG':'Чтение списка Simatic Manager','CLASSIC_LEGACY_VERIFY':'Проверка результата STEP7',
 'NATIVE_READER_STARTING':'Подготовка NativeReader',
 'NATIVE_READER_READING':'Чтение проекта NativeReader',
 'NATIVE_READER_WRITING':'Запись RAW NativeReader',
 'WINCCFLEX_SOURCE':'Проверка исходных панелей',
 'WINCCFLEX_COPY':'Копирование активной пары WinCC flexible',
 'WINCCFLEX_SQL_ATTACH':'Подключение копии к SQL Server',
 'WINCCFLEX_EXTRACT':'Чтение проекта WinCC flexible',
 'WINCCFLEX_SQL_DETACH':'Отсоединение копии и проверка SQL Server',
 'WINCCFLEX_PARSING':'Разбор тегов, аварий и экранов',
 'STARTER_SOURCE':'Проверка исходного проекта STARTER',
 'STARTER_COPY':'Копирование проекта STARTER в изолированную папку',
 'STARTER_CONNECTING':'Подключение к STARTER (COM x86)',
 'STARTER_OPENING':'Открытие копии проекта в STARTER',
 'STARTER_XML_EXPORT':'Экспорт XML и топологии приводов STARTER',
 'STARTER_COM_ENRICH':'Чтение BICO и изменённых параметров через COM STARTER',
 'STARTER_CLOSING':'Завершение сеанса STARTER',
 'STARTER_PARSING':'Формирование таблиц параметров и BICO STARTER'}

MESSAGES={'CLASSIC_WINDOWS_REQUIRED':'Для Classic нужна Windows с установленным STEP7.',
 'WINCCFLEX_NO_SQL_INSTANCE':'Запустите совместимый локальный экземпляр SQL Server.',
 'WINCCFLEX_ENVIRONMENT_CHECK_REQUIRED':'Нажмите «Проверить среду WinCC flexible».',
 'WINCCFLEX_DETACH_UNPROVEN':'Не подтверждено отсоединение базы. Не удаляйте рабочую копию.',
 'WINCCFLEX_SQL_5120':'SQL 5120. Проверьте права службы SQL в папке копии.',
 'WINCCFLEX_SQL_948':'SQL 948. Проверьте совместимость SQL Server и MDF. Для v611 нужен major не выше 12.',
 'STARTER_WINDOWS_REQUIRED':'Для STARTER нужна Windows с установленным Siemens STARTER (32-bit COM).',
 'STARTER_ENVIRONMENT_CHECK_REQUIRED':'В разделе «Настройки и среда» нажмите «Проверить среду STARTER».',
 'STARTER_SOURCE_CHANGED_DURING_EXPORT':'Исходный проект STARTER изменился во время выгрузки. Результат не подтверждён.',
 'STARTER_NO_DEVICES_EXPORTED':'STARTER не обнаружил ни одного приводного устройства для выгрузки.',
 'STARTER_MEMORY_HEADROOM_REQUIRED':'Недостаточно свободной оперативной памяти для запуска STARTER.',
 'TIA_V17_ENVIRONMENT_CHECK_REQUIRED':'В разделе TIA Portal нажмите «Проверить среду TIA».',
 'TIA_V17_CONTAINER_CHANGED_REFRESH':'Папка проекта изменилась после постановки. Обновите список и поставьте проект заново.',
 'TIA_V17_SOURCE_CHANGED_REFRESH':'Файл проекта изменился. Обновите список и поставьте проект заново.',
 'TIA_V17_REQUIRED_ELEMENTS_MISSING':'TIA Portal отказался открывать проект. Не найдены необходимые элементы проекта.',
 'OPERATION_TIMEOUT:PORTAL_START':'TIA Portal не запустился за отведённое время. Проверьте, появлялся ли запрос доступа Openness.',
 'TIA_V17_CLEANUP_UNPROVEN':'Не удалось подтвердить завершение Portal. Повтор будет доступен после проверки процессов.',
 'CLASSIC_LEGACY_CANARY_NOT_PROVEN':'Профиль среды Classic не подтвердил результат этого запуска. Файлы выгрузки сохранены.',
 'TIMEOUT_STEP7_RECOVERY':'Истекло время довыгрузки STEP 7. Итоговый отчёт не сформирован. Уже записанные AWL сохранены.',
 'NATIVE_RECOVERY_REQUIRES_OWNERSHIP_REVIEW':'Новый запуск Siemens заблокирован. Сначала нужно подтвердить завершение предыдущего задания.',
 'CLASSIC_EXTERNAL_PROCESS_CLEANUP_UNKNOWN':'Не подтверждено завершение процессов STEP 7. Выберите это задание и нажмите «Проверить завершение STEP 7».',
 'CLASSIC_NATIVE_DISABLED':'Открой «Настройки» → «Проверить среду Classic».',
 'CLASSIC_NATIVE_SOURCE_REQUIRED':'NativeReader не нашёл исходный файл .s7p.',
 'CLASSIC_NATIVE_CONTAINER_MISSING':'В папке проекта STEP 7 отсутствует каталог ombstx.',
 'CLASSIC_NATIVE_NO_OFFLINE_FOLDERS':'В папке проекта не найдены таблицы блоков BAUSTEIN.DBF и SUBBLK.DBF.',
 'CLASSIC_NATIVE_FOLDER_READ_FAILED':'NativeReader не смог прочитать одну из папок блоков. Подробности в диагностике.',
 'CLASSIC_FIRST_PROJECT_ACCEPTANCE_PENDING':'Сначала заверши проверку первого Classic-проекта.',
 'CLASSIC_EXACT_REVIEWED_BINDING_REQUIRED':'Подключи подтверждённую связь проекта с физической машиной.',
 'CLASSIC_COPY_NOT_VISIBLE':'Открой рабочую копию кнопкой «Открыть копию в Simatic Manager», затем повтори задание.'}


def number(value):return value if type(value) is int and value>=0 else None


def age(stamp,now):
    try:
        value=datetime.fromisoformat(stamp)
        return max(0,int((now-value).total_seconds())) if value.tzinfo else None
    except (TypeError,ValueError):return None


def project_progress(row,*,now=None):
    now=now or datetime.now(timezone.utc);d=row.get('details',{});state=row.get('state','SUBMITTED')
    phase=d.get('phase') or state
    if state in ('VERIFYING',*TERMINAL):phase=state
    # File/journal counts from a receipt are not native object counts.
    processed_value=d.get('processed')
    if processed_value is None:processed_value=d.get('completed')
    processed=number(processed_value);total=number(d.get('total'))
    exported=d.get('exported')
    if exported is None and row.get('execution_kind')=='SIMULATED':exported=processed
    if total is not None and (not total or processed is None or processed>total):total=None
    percent=(100*processed/total) if total else None
    finished=state in TERMINAL
    if d.get('backup_status')=='PENDING':phase='BACKUP';finished=False
    if d.get('snapshot_status')=='PENDING':phase='SNAPSHOT';finished=False
    if d.get('delivery_status')=='PENDING':phase='DELIVERY';finished=False
    end=(d.get('finished_utc') or row.get('updated_utc')) if finished else None
    try:end_time=datetime.fromisoformat(end) if end else (None if finished else now)
    except (TypeError,ValueError):end_time=None
    elapsed=age(d.get('started_utc'),end_time) if end_time else None
    error=d.get('error')
    if state=='BLOCKED':error='; '.join(d.get('admission',{}).get('reasons',[])) or error
    if error:
        error=next((message for key,message in MESSAGES.items() if key in error),error)
    outcome=d.get('outcome')
    label='Пропущен: уже выгружен' if outcome=='SKIPPED' and finished else PHASES.get(phase,phase)
    return {'job_id':row['job_id'],'name':row.get('name',row['job_id']),'state':state,'outcome':outcome,
        'phase':phase,'phase_label':label,'processed':processed,'total':total,'percent':percent,
        'busy':not finished and (state in ACTIVE or phase in ('BACKUP','SNAPSHOT','DELIVERY')) and percent is None,
        'finished':finished,'elapsed_seconds':elapsed,'unit':d.get('progress_unit','объектов'),
        'current_program':d.get('current_program',''),'current_object':d.get('current_object',''),
        'success':number(exported),'errors':number(d.get('errors')),'protected':number(d.get('protected')),
        'remaining':number(d.get('remaining')),'error':error,'execution_kind':row.get('execution_kind'),
        'postprocessing_error':d.get('postprocessing_error') or d.get('snapshot_error') or d.get('backup_error') or d.get('delivery_error'),
        'counter_age_seconds':age(d.get('counter_updated_utc'),now),'heartbeat_age_seconds':age(d.get('heartbeat_utc',row.get('updated_utc')),now)}


def batch_progress(rows,*,now=None):
    items=[project_progress(r,now=now) for r in rows];total=len(items)
    done=sum(r['finished'] for r in items)
    current=next((r for r in items if not r['finished'] and r['state'] in ACTIVE),None)
    current=current or next((r for r in items if not r['finished'] and r['phase'] in ('BACKUP','SNAPSHOT','DELIVERY')),None)
    current=current or next((r for r in items if not r['finished']),None) or (items[-1] if items else None)
    return {'total':total,'done':done,'percent':100*done/total if total else 0,'current':current,
        'succeeded':sum(r['state']=='SUCCEEDED' and r.get('outcome')!='SKIPPED' for r in items),
        'skipped':sum(r.get('outcome')=='SKIPPED' for r in items),'partial':sum(r['state']=='PARTIAL' for r in items),
        'failed':sum(r['state']=='FAILED' for r in items),'blocked':sum(r['state']=='BLOCKED' for r in items),
        'cancelled':sum(r['state'] in ('CANCELLED','INTERRUPTED') for r in items),'items':items}


def clock(seconds):
    if seconds is None:return '—'
    seconds=max(0,int(seconds));return f'{seconds//3600:02d}:{seconds//60%60:02d}:{seconds%60:02d}'
