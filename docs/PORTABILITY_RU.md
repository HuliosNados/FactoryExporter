# Переносимость

Код, среда выполнения и пользовательские данные версионируются независимо.
Готовность установленной среды проверяется по правилам каждого адаптера.
SHA результатов и манифестов остаются проверкой содержимого.

## Рабочие каталоги

Передайте `--workspace` при запуске. Для TIA задания, worker и журналы создаются
в этом каталоге. Проекты могут иметь область `PROJECT_ONLY` без физической
привязки; она не объявляется идентичностью оборудования.

Явно выбранные junction-каталоги разрешаются в физический путь. Ссылки внутри
каталогов записи по-прежнему проверяются, выход за корень запрещён. Ограничения
длины путей конкретных Siemens API сохраняются и сообщаются пользователю.

`config/source_identities.json` хранит логические UUID проектов. Переименование
того же файла сохраняет UUID. Для явного переноса между томами доступен
`coordinator.source_identity.project_uuid(workspace, new_path, previous_path=old_path)`.
Равенство байтов двух проектов само по себе не объединяет их.

## STEP 7 Classic

NativeReader читает проекты `.s7p` на Windows без установки STEP 7 и без списка COM. Для альтернативного движка SIMATIC Manager (COM) зарегистрируйте проект в SIMATIC Manager и проверьте среду в настройках.

### Проверка NativeReader перед публикацией ZIP

Распакуйте готовый ZIP в отдельную папку и запустите проверку из распакованного EXE. Передайте два локальных проекта STEP 7 Classic с известным количеством выгружаемых AWL-блоков. Для повторных прогонов используйте те же проекты и контрольные числа. Путь отчёта должен быть свободен и находиться вне каталогов проектов.

```powershell
$exe = '.\FactoryExporterNext\desktop\FactoryExporterDesktop\FactoryExporterDesktop.exe'
$checkArgs = @(
    '--offline-native-reader-check', '"D:\Checks\native-reader.json"',
    '--classic-projects', '"D:\Fixtures\Classic A\ProjectA.s7p"', '"D:\Fixtures\Classic B\ProjectB.s7p"',
    '--expected-blocks', '12', '24'
)
$check = Start-Process -FilePath $exe -ArgumentList $checkArgs -PassThru -Wait
Get-Content 'D:\Checks\native-reader.json'
if ($check.ExitCode -ne 0) { throw 'NativeReader check failed' }
```

Замените пути и числа на значения для ваших тестовых проектов. Проверка проводит оба проекта через штатную очередь NativeReader, сливает два Project Pack во временной библиотеке, открывает каждую версию заново и сравнивает набор файлов и SHA-256 с квитанциями. Внутренние тестовые файлы удаляются после прогона. Для портативной сборки в отчёте должны быть `"frozen": true`, `"passed": true` и `"merged_versions": 2`.

## Настройки ресурсов

В `config/settings.json` поддерживаются `scratch_directory` и `resource_limits`.
Пример:

```json
{
  "schema": "factory-settings-v1",
  "classic_enabled": true,
  "resource_limits": {
    "disk_reserve_bytes": 268435456,
    "classic_export_min_bytes": 1073741824,
    "classic_export_max_bytes": 1610612736,
    "catalog_memory_bytes": 268435456,
    "classic_timeout_seconds": 9000,
    "catalog_timeout_seconds": 300,
    "tia_total_timeout_seconds": 3600,
    "tia_open_timeout_seconds": 180,
    "tia_operation_timeout_seconds": 60,
    "starter_export_min_bytes": 536870912,
    "starter_export_max_bytes": 1610612736,
    "starter_timeout_seconds": 900,
    "winccflex_export_min_bytes": 268435456,
    "winccflex_export_max_bytes": 1610612736,
    "winccflex_timeout_seconds": 1800
  },
  "winccflex_sql_instance": ""
}
```

`classic_copy_max_bytes` задаёт необязательный предел копии. Резерв диска по
умолчанию — 256 МиБ; размер копии учитывается отдельно. Память системы оценивается
на текущем компьютере. Поддерживаются `system_reserve_bytes`,
`tia_worker_memory_min_bytes`, `tia_worker_memory_max_bytes`, `max_native_objects`
и `max_navigation_depth`. Некорректные бюджеты отклоняются до запуска.

Для STARTER нижний и верхний пределы памяти по умолчанию составляют 512 и
1536 МиБ, время выполнения воркера — 900 секунд. Для WinCC flexible 2008
нижний и верхний пределы памяти по умолчанию составляют 256 и 1536 МиБ,
таймаут воркера — 1800 секунд. Каждый параметр можно переопределить отдельно.
При проверке диапазона учитываются значения по умолчанию для отсутствующих ключей.

## Выпуск и диагностика

Статические проверки Classic пишут отчёты в workspace. Полная регрессия пакета
запускается разработчиком отдельно. Явный аудит Consumer-кода доступен через
`coordinator.consumer_bridge.verify_code(audit=True)`.

Сборщик Windows использует только файлы, выбранные `tools/public_distribution.py`.
При необходимости отдельной поставки исходников:
`python -B tools/public_distribution.py --destination <новый каталог> --include-tests`.
Текущая рабочая версия очищена в основном Git-репозитории; отдельная копия
не требуется для коммита. Старые коммиты очищаются от частных данных отдельно.

## Siemens STARTER

Для выгрузки установите Siemens STARTER с 32-битной регистрацией COM
`Simotion.Application` и Windows PowerShell x86
(`%SystemRoot%\SysWOW64\WindowsPowerShell\v1.0\powershell.exe`). В разделе
«Настройки и среда» нажмите «Проверить среду STARTER» или выполните
`python -B -m coordinator.cli --workspace "<рабочий каталог>" check-starter`.
Повторите проверку после переноса на другой ПК, изменения регистрации COM
или обновления компонентов моста.

Воркер подключается к изолированной копии `.s7p` через
`Simotion.Application.AttachToProject(path)`. Для интегрированного проекта
режим «Только приводы» доступен при проверенной среде STARTER даже без записи
в списке COM Simatic Manager. Запись COM нужна для компонента ПЛК. Старые
проекты STARTER версии 3.0 и ниже в формате `.mcp` сначала преобразуйте в
`.s7p` средствами STARTER.

После завершения попытки копия удаляется. Диагностический ZIP
может включать журнал `logs/jobs/<job_id>.log` и доказательства из
`state/jobs/starter_runs/<job_id>/`.

После обрыва до запуска COM доступны новая попытка и продолжение нативной очереди.
Если COM мог запуститься, координатор проверяет перезагрузку Windows или отчёт
Job Object вместе с текущими процессами. Проверку можно запустить командой
`review-starter-cleanup <job_id>` у CLI координатора с указанным `--workspace`.
Успешная проверка разблокирует очередь и сохраняет исходный статус попытки.

## WinCC flexible 2008

Для выгрузки требуются Windows PowerShell 5.1 x64 и запущенный локальный
экземпляр SQL Server (`lpc:.`) с правами входа Windows (`sysadmin` или `dbcreator`
и `VIEW ANY DATABASE`). Для одновременной работы с MDF v611 и v782 используйте
SQL Server 2014 (12.x). При необходимости задайте локальное имя экземпляра в
`winccflex_sql_instance` файла `config/settings.json`.

Проверку среды запустите из настроек или командой
`python -B -m coordinator.cli --workspace "<рабочий каталог>" check-winccflex`.
Повторите проверку после переноса на другой ПК, смены экземпляра SQL Server или
обновления скриптов `native/winccflex/`.

Воркер подключает только изолированную копию пары `.hmi` + `*_log.ldf` в режиме
`READ_ONLY`. Если после сбоя или остановки отсоединение не доказано, рабочая
папка `work/winccflex/<job_id>/` сохраняется до проверки командой
`python -B -m coordinator.cli --workspace "<рабочий каталог>" review-winccflex-cleanup <job_id>`.
Подробности и список открытых замечаний описаны в [WINCC_FLEXIBLE_RU.md](WINCC_FLEXIBLE_RU.md).

## Исторические импорты и расположение workspace

Исторические CF1/Bulk1 импорты задаются в `legacy_imports` настроек workspace.
`cf1` принимает `release`, `descriptors` и необязательные `catalog_sha256`,
`descriptor_sha256`; без явного SHA используется квитанция выбранной библиотеки.
`bulk1` принимает `root`, `metadata_pins`, `archive_sha256`, `raw_manifest` и
необязательный `source_release`. Новый Project Pack не зависит от этих импортов.

Историческая canary-квитанция Classic не резервирует экспорт за первым проектом
и не заменяет проверки сохранности источника/очистки каждого текущего задания.

Workspace должен находиться вне собственного контейнера оригинального проекта:
это предотвращает создание worker/журналов внутри исходных Siemens-данных.
Проект может храниться в отдельной входной подпапке workspace; запрет касается
вложения самого workspace внутрь контейнера проекта.
