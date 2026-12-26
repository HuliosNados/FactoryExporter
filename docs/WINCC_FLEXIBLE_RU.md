# WinCC flexible 2008 — архитектура, эксплуатация и открытые задачи

Документ описывает интеграцию **WinCC flexible 2008** (`.hmi` и интегрированные компоненты `HmiEs` внутри `.s7p`) в `FactoryExporter`, настройки среды, правила безопасности и список багов/доработок, выявленных при независимом аудите 13.12.2026.

Проекты WinCC Classic/V7 (`.mcp`) в эту интеграцию не входят и отклоняются явно.

---

## Архитектура конвейера

### 1. Офлайн-обнаружение (без SQL и без COM)

- Модуль `coordinator/classic_project_kind.py` (`inspect_classic_project`, `flex_panel`) находит автономные `.hmi` и интегрированные панели `HmiEs\PROJECT_*\*.hmi` в контейнерах `.s7p`.
- Читаются только заголовки MDF (страница 9: `dbi_version` — обычно `611` или `782`, `dbi_create_version`) и связка DBF (`S7UTAHS` → `S7LINKS` → `wcf_stax`) для сопоставления панелей со станциями.
- Резервные копии (`*.bak`, `Backup` и т. п.) и неоднозначные пары журналов исключаются на этапе инвентаризации.
- В каталоге «Проекты» для `.s7p` с несколькими компонентами доступны 7 вариантов состава выгрузки (любая непустая комбинация ПЛК / STARTER / WinCC flexible) с независимой проверкой готовности каждой среды.

### 2. Проверка среды и локальный SQL-мост

- Скрипты: `native/winccflex/TestWinCCFlexEnvironment.ps1` и `native/winccflex/ExportWinCCFlexProject.ps1`.
- Проверка готовности: `coordinator/winccflex_readiness.py` (запускается явно из GUI или через CLI `check-winccflex`).
- Требования среды:
  - Windows PowerShell 5.1 x64 (`%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe`);
  - запущенный **локальный** экземпляр SQL Server (`lpc:.`, сетевые экземпляры запрещены);
  - вход Windows с ролью `sysadmin` или `dbcreator` и правом `VIEW ANY DATABASE`;
  - для одновременной поддержки MDF v611 (SQL 2005) и MDF v782 (SQL 2014) требуется **SQL Server 2014 (12.x)** — более новые версии SQL не открывают v611, более старые не открывают v782.
- Библиотека `pyodbc` не используется: мост работает через встроенный `.NET System.Data.SqlClient` и потоковый C#-писатель `FlexReader` в файлы `Q01.jsonl`–`Q22.jsonl`.

### 3. Безопасная работа с копией (обход ошибки SQL 5120)

- Оригинальные `.hmi` и `*_log.ldf` никогда не открываются SQL Server напрямую.
- До и после выгрузки сверяется SHA-256 манифеста исходника (`source_unchanged=true`).
- Чтобы избежать ошибки доступа SQL Server `5120`, воркер сначала создаёт пустую БД `FE_WCF_<job>_<panel>` внутри `work/winccflex/<job_id>/` (`New-DetachedPair`), отсоединяет её, перезаписывает созданные SQL-файлы потоковым копированием (`FileMode.Truncate`) из исходника со сверкой SHA-256, проверяет `DBCC CHECKPRIMARYFILE`, подключает копию и немедленно переводит БД в `READ_ONLY`.
- Выполняются запросы `Q01`–`Q22` по живой сессии `SessionId = -1` с динамической адаптацией к схемам 110/122 таблиц и колонкам `Language0..31`.
- В блоке `finally` копия отсоединяется (`sp_detach_db`) с проверкой отсутствия записей в `sys.databases` и `sys.master_files` (`cleanup_proven=true`). При неподтверждённом detach рабочая папка не удаляется до ручной проверки командой `review-winccflex-cleanup <job_id>`.

### 4. Разбор данных и артефакты RAW / Project Pack / Consumer

- `coordinator/winccflex_blob.py` — чистый Python-декодер `ByteBlob`, `TextHashtable` и поддержанных записей NRBF с жёсткими лимитами размера/глубины, проверкой `cursor == U` и защитой от DTD/XXE (`.NET BinaryFormatter.Deserialize` не используется).
- `coordinator/winccflex_catalog.py` и `coordinator/winccflex_export.py` формируют RAW-пакет:
  - корневые сводки: `WINCCFLEX_SUMMARY.json` (включая паспорта панелей и реестры экранов), `WINCCFLEX_EXPORT_STATUS.json` (контрольные суммы SHA-256 всех файлов пакета фиксируются и проверяются через квитанцию задания);
  - по каждой панели `panels/<slug>/`: `CONNECTIONS.csv`, `HMI_TAGS.csv`, `DISCRETE_ALARMS.csv`, `ANALOG_ALARMS.csv`, `TEXT_LISTS.csv`, `GRAPHIC_LISTS.csv`, `screens/*.json`, `SCRIPTS.json`, `scripts/*.vbs`.
- Разделение статусов:
  - `files_integrity = VERIFIED` — подтверждает неизменность и контрольные суммы всех файлов пакета;
  - `parse_completeness = COMPLETE | PARTIAL` — отражает полноту разбора (пропущенные `DefaultTextId`, пустые `ByteBlob`, события без `ParentProperties`, режим `ATTACH_REBUILD_LOG` и т. п. фиксируются в `parse_errors` и `remaining`).
- Интеграция в библиотеку и потребители:
  - `desktop/factory_desktop/services/winccflex_raw.py` — ленивый просмотр HMI-узлов;
  - `desktop/factory_desktop/services/pack_sources.py` — N-сторонний `System Pack` (Classic + STARTER + WinCC flexible по пути `.s7p`);
  - `desktop/factory_desktop/services/pack_compare.py` — семантическое сравнение CSV по GUID с пометкой неполного наблюдения при `PARTIAL`;
  - `coordinator/pack_index.py` — FTS5-индексирование артефактов, включая VBScript;
  - `coordinator/mcp_server.py` — фильтры `wincc_flex`, `hmi_alarms`, `vbscripts`, `text_lists` и общие псевдонимы HMI;
  - `coordinator/ai_pack.py` — экспорт в Chat AI Pack (разделы `00`, `01`, `05`, `07`, `08`).

---

## Настройки и CLI

В `config/settings.json` рабочего каталога поддерживаются параметры:

- `winccflex_sql_instance` — явное имя локального экземпляра SQL Server (например, `"WINCCPLUSMIG2014"` или `".\\WINCCPLUSMIG2014"`).
- В `resource_limits`:
  - `winccflex_export_min_bytes` (по умолчанию `268435456` — 256 МиБ);
  - `winccflex_export_max_bytes` (по умолчанию `1610612736` — 1536 МиБ);
  - `winccflex_timeout_seconds` (по умолчанию `1800` — 30 мин).

Команды CLI:

```powershell
python -B -m coordinator.cli --workspace "<рабочий каталог>" check-winccflex
python -B -m coordinator.cli --workspace "<рабочий каталог>" review-winccflex-cleanup <UUID задания>
```

---

## Исправленные замечания аудита (14.12.2026)

Все пять замечаний, выявленных при независимом аудите 13.12.2026, исправлены и покрыты регрессионными тестами (`desktop/tests/test_winccflex.py`):

1. **[P1 · Надёжность · Исправлено] `FOR ATTACH_REBUILD_LOG` (проекты `.hmi` без LDF)** — `native/winccflex/ExportWinCCFlexProject.ps1`:
   - Сразу после `CREATE DATABASE ... FOR ATTACH_REBUILD_LOG` воркер считывает фактический путь перестроенного журнала из `Get-DbFiles` (`sys.master_files`), передаёт его в `Read-Panel` и `Disconnect-Copy` и удаляет созданный LDF после `sp_detach_db` (с защитой от reparse-точек и гарантией, что файлы в каталоге исходника никогда не удаляются даже при отсоединении).
   - Покрыто тестами `rebuild_alt` (журнал в другом каталоге с другим именем) и `rebuild_src` (безопасное отсоединение без удаления файла в каталоге исходника).
2. **[P2 · Chat AI Pack · Исправлено] Группировка `TextList`** — `coordinator/ai_pack.py`:
   - Строки `TEXT_LISTS.csv` группируются по `(owner_id, panel, Id)` с сортировкой диапазонов по числовому значению и компактным выводом (`0` вместо `0…0` при равных границах, `ListRange` вместо числового `RangeType`).
3. **[P2 · Chat AI Pack · Исправлено] Шум `, None()` и пустые события `· None · ? → `** — `coordinator/winccflex_catalog.py`, `coordinator/ai_pack.py`:
   - В `export_panel` отбрасывается пустая служебная строка-заглушка `HmiFunctionListEntryTable` (`_is_empty_call`), а в `_flex_events` дополнительно фильтруются пустые вызовы и пустые безымянные события (включая ранее выгруженные RAW-пакеты). Диагностика отсутствующих `ParentProperties` в `parse_errors` сохранена.
4. **[P2 · XREF и Chat · Исправлено] Внутренние HMI-теги** — `coordinator/winccflex_catalog.py`, `coordinator/ai_pack.py`:
   - Теги без `ConnectionId`, `connectionName`, `Address`, `FullNsName` и `NsAddr` получают `Resolution = 'internal'`.
   - В `05_СВЯЗИ_XREF_СВОДКА.md` исключены внутренние теги (включая совместимость с ранее выгруженными RAW), при этом они полностью сохраняются в `08_HMI_ВСЕ_ТЕГИ.md`.
5. **[P3 · Читаемость VBS · Исправлено] Служебные суффиксы WinCC flexible в `.vbs`** — `coordinator/winccflex_catalog.py`:
   - `resolve_vbs` построчно декодирует length-prefixed токены `$<GUID>$.<Class>$<Kind>$<Len>$<Payload>$` (с поддержкой апострофов/спецсимволов внутри имён и сохранением комментариев и кавычек): системные функции и пользовательские скрипты (`Kind=1`) выводятся как идентификаторы (`SetBit`, `RunHelper`), теги и экраны (`Kind=2/4`) — как строковые литералы VBScript (`"Folder\Tag"`, `"Screen"`). Оригинальный `IdCode` по-прежнему сохраняется в `SCRIPTS.json`.

---

## Исправления по результатам реальных прогонов (22.12.2026)

1. **[P1 · SQL Server 2014 / `Q18` · Исправлено] Ошибка 9105 (`"The provided statistics stream is corrupt."`)** — `native/winccflex/ExportWinCCFlexProject.ps1`:
   - При переводе подключённой копии БД в `READ_ONLY` одновременно отключаются `AUTO_CREATE_STATISTICS OFF` и `AUTO_UPDATE_STATISTICS OFF` (`ALTER DATABASE [...] SET AUTO_CREATE_STATISTICS OFF, AUTO_UPDATE_STATISTICS OFF, READ_ONLY WITH ROLLBACK IMMEDIATE`). Это предотвращает создание временных `*_readonly_database_statistics` в `tempdb` на SQL Server 2014, из-за которых падали многотабличные запросы (`Q18`) на панелях MDF v782.
2. **[P2 · Декодер `ByteBlob` · Исправлено] Тип `0x18` (`ComponentInfoForScramble`)** — `coordinator/winccflex_blob.py`:
   - Поддержан тип `0x18` (`24`) — имя .NET-типа компонента в той же 7-bit length-prefixed UTF-8 кодировке, что и `0x0E`. Исключена потеря словаря свойств и подписей на контролах MDF v611 с `ComponentInfoForScramble`.
3. **[P2 · Разбор каталога · Исправлено] SQL `NULL` в `ByteBlob` у базовых контролов** — `coordinator/winccflex_catalog.py`:
   - В `properties()` значение `None` (SQL `NULL`, например у `Rectangle` без переопределённых свойств) трактуется как пустой словарь `{}` без ложного `PARTIAL`; непустые/усечённые и нулевой длины бинарные массивы по-прежнему проходят строгую валидацию `decode_blob` и фиксируются в `parse_errors`.
4. **[P3 · Портативная сборка и документация · Исправлено]** — `tools/build_portable_windows.py`, `docs/WINCC_FLEXIBLE_RU.md`, `docs/UI_CHANGELOG.md`:
   - В портативную сборку добавлено копирование `docs/WINCC_FLEXIBLE_RU.md` рядом с `docs/PORTABILITY_RU.md`, уточнён перечень файлов RAW-пакета.
   - Покрыто регрессионными тестами в `desktop/tests/test_winccflex.py` и проверено изолированными сквозными прогонами (3 проекта, 9 панелей MDF v611/v782 — все `COMPLETE` и `VERIFIED`, `source_unchanged=true`, `cleanup_proven=true`).
   - Так как обновлены файлы моста (`ExportWinCCFlexProject.ps1`, `winccflex_blob.py`, `winccflex_catalog.py`), обновился `winccflex_bridge_pin` — перед следующей выгрузкой требуется повторно нажать «Проверить среду WinCC flexible» (или выполнить `check-winccflex`).

---

## Чек-лист ручной приёмки Windows GUI (принято 22.12.2026)

Проверено в живом Windows GUI в светлой, тёмной и контрастной (`hybrid`) темах при `980×680` и `1440×900` (на изолированной тестовой копии с реальным локальным SQL Server 2014):

- [x] «Проекты»: фильтры WinCC / Simatic Manager / STARTER, отсутствие дубликатов, читаемость моделей, версий и причин неготовности в инспекторе.
- [x] Проверка среды WinCC flexible в настройках и инспекторе: блокировка кнопки на время проверки, отображение экземпляра SQL, версии или причины отказа.
- [x] Интегрированный `.s7p` с 3 компонентами: все 7 вариантов состава; режим «Только WinCC flex» работает без COM Simatic Manager; отсутствие перекрытия полей и видимый фокус клавиатуры.
- [x] Очередь: отдельные строки заданий, этапы, безопасная остановка на тестовой копии, счётчики и диагностика `PARTIAL`; поведение при неподтверждённом detach и `review-winccflex-cleanup`.
- [x] Библиотека: паспорт панели, CSV, дерево экранов, дискретные/аналоговые аварии, VBS, фильтр HMI в смешанном `System Pack`, переключение версий без потери выбора.
- [x] Сравнение двух версий в обоих режимах (включая подпись о неполном наблюдении при `PARTIAL`), поиск в индексе FTS5 (тег/экран/авария/VBS) и проверка разделов `01`, `05`, `07`, `08` в Chat AI Pack.

По итогам живой приёмки 22.12.2026 дополнительно исправлены три UI-замечания:
- в карточке «WinCC flexible 2008 · SQL Server» (`window.py`) в пилюле сразу отображаются и имя экземпляра SQL, и версия;
- при переключении версий RAW (`raw_browser.py`) сохраняется выделенный лист/ветка WinCC flexible несмотря на смену UUID версии;
- в шапке просмотра RAW при `980×680` (`raw_preview.py`, `raw_browser.py`) устранено перекрытие и обрезание бейджа и кнопок проверки SHA-256.
