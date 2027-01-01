# Дорожная карта развития UI/UX — UX 07 (PySide6 / Qt Widgets)

Согласованный ориентир поэтапного обновления интерфейса **Factory Exporter Desktop** (`desktop/factory_desktop/ui/`) без нарушения работоспособности выгрузки, координатора, библиотеки и существующих регрессионных тестов.

В [презентации Factory Exporter](FactoryExporter.html) собраны схема выгрузки, интерактивные примеры, [история развития продукта](FactoryExporter.html#roadmap) и [предложения для обсуждения](FactoryExporter.html#plans). HTML-файл открывается локально в браузере.

**После UX 07.** В v0.6.1 добавлены профили TIA Portal и просмотр VBScript.
В v0.6.2 реализована [сквозная навигация](UI_CHANGELOG.md) по сигналам между RAW, PDF и MCP.
[Статус проверки](STATUS.md) ведётся отдельно от приёмки этапов UX 07.

> План UX 07 составлен с учётом общих правил работы репозитория (`AGENTS.md`, `desktop/docs/ARCHITECTURE.md`, `docs/PORTABILITY_RU.md`): изменения UX 07 выполняются строго в слое `desktop/factory_desktop/ui/` поверх существующих сервисов `coordinator/` и `factory_desktop/services/`, без изменения форматов RAW, квитанций, контрактов данных и запуска через `Start-FactoryExporter.ps1`.

---

## Принципы безопасного внедрения

1. **Изоляция изменений:** 1 этап (`UX 07.x`) = 1 отдельная Git-ветка и 1 согласованная сессия. Изменения фиксируются коммитом и включаются в основную ветку только после прохождения тестов и ручной приёмки.
2. **Порядок «снизу вверх» (от минимального радиуса поражения к каркасу):** сначала общий слой стилей и автономные диалоги, затем изолированные экраны библиотеки, далее очередь и проекты, и в финале — перестройка каталога и главной оболочки `MainWindow`.
3. **Сохранение границ архитектуры:** бизнес-логика `coordinator/`, адаптеры Siemens, `services/` и `workers/` в рамках UI-этапов не переписываются.
4. **Единая Qt-графика (`Fusion` + QSS + `QPainter`):** используются только нативные средства PySide6 (`QSplitter`, `QTableView`, `QTreeView`, `QTabWidget`, `QStyledItemDelegate`, `QProgressBar`, `QPlainTextEdit.setExtraSelections`) в тёмной и светлой палитрах `theme.py`.
5. **Обязательная приёмка каждого этапа:**
   - прогон профильных `desktop/tests/test_*.py` и `test_public_distribution.py`;
   - полный офлайн-прогон `tools/run_desktop_checks.py` (вывод в `.agent_tmp/` с последующей очисткой);
   - ручная проверка Windows GUI в **тёмной и светлой** темах на размерах `980×680` и `1440×900`;
   - фиксация изменений в `docs/UI_CHANGELOG.md` и обновление статуса этапа в этом файле.
6. **Публичная чистота исходников:** в коде, примерах и тестах используются только синтетические идентификаторы (без реальных имён машин, путей пользователя и производственных реестров).

---

## Целевые проблемы и ориентиры (9 направлений)

1. **Единая дизайн-система (`theme.py`, `ui_kit.py`):** устранение расхождения между старой палитрой (`bg/panel/line`, радиус `6px`) и `kit_*` (`10–12px`), переход на шрифт `"Segoe UI", Arial` + `Consolas`, общий QPainter-хелпер статусных пилюль `paint_status_pill`.
2. **Сравнение версий (`version_compare.py`):** кликабельные KPI-карточки как фильтры (по умолчанию показываются только изменённые/добавленные/отсутствующие объекты, без утопления в сотнях `Совпадает SHA-256`) + фоновая подсветка `+`/`-` строк через `setExtraSelections`.
3. **Экспорт для ИИ-чата (`chat_export_dialog.py`):** визуальные карточки пресетов вместо длинных радиокнопок, два индикатора квот (`файлы / 15`, `объём / 100 МБ`), предпросмотр списка итоговых файлов.
4. **Просмотр RAW (`raw_browser.py`, `raw_preview.py`):** чипы фильтрации дерева по типу объекта (`Все / PLC / HW / HMI / Drive`), перенос проверки `SHA-256` и статуса квитанции в заголовок объекта (отказ от оторванной нижней полосы).
5. **Документация PDF (`document_browser.py`):** единый 40px тулбар (страницы, масштаб, поворот, видимый статус `OCR`), перенос поиска и его результатов во вкладки левого `QSplitter` (`Поиск / Миниатюры / Редакции`), чтобы поиск не сжимал чертёж сверху.
6. **Индекс Copilot (`index_browser.py`):** компактная панель со строкой выбора снимка и строкой поиска (`+240 px` к высоте проводника). Кнопка «+ Новый снимок…» открывает мастер сборки, «Экспорт для чата…» выделен как главное действие.
7. **Очередь заданий (`jobs_v01.py`, `jobs_progress.py`, `job_details.py`):** единая компактная панель хода с цветовым кодированием сегментов `JobsProgressBar` и индикатором свободной ОЗУ/процессов, цветные статусные пилюли и ручки `⋮⋮` в `JobDelegate`, встроенный нижний `QSplitter`-инспектор задания и проблем.
8. **Проекты Siemens (`projects.py`, `source_picker.py`, `window.py`):** интерактивные чипы-источники с фильтрацией по клику, быстрые фильтры готовности (`Все / Готовы / Не готовы / Без RAW`), цветные пилюли, сворачиваемый правый `QSplitter`-инспектор причин неготовности с кнопками прямого исправления, стабильная нижняя полоса (`classic_mode` не исчезает, а переходит в `disabled`).
9. **Каталог пакетов, Настройки и Оболочка (`pack_catalogue_view.py`, `engineering_browser.py`, `window.py`):**
   - Каталог `RAW-пакетов`: 2-колоночный `QSplitter` (слева список `System Pack` + умные срезы, справа виртуализированная `QTableView` с фиксированным `QHeaderView`, без `setFixedHeight(36 + 58*N)` и без красных кнопок `Удалить` в каждой строке).
   - Настройки и диагностика: 2-колоночный `QListWidget + QStackedWidget` с карточками состояния среды Siemens (`STEP 7 COM`, `TIA V17/V18`, `ОЗУ`) и встроенными вкладками `Журнал` и `Проверка результатов`.
   - Главная оболочка: плоская 2-групповая навигация в сайдбаре (`Выгрузка` / `Инженерная библиотека` + `Настройки и среда`) с бейджами, единая 44px шапка вместо 4–5 этажей полос (`+210–250 px` высоты) и телеметрия ОЗУ/индекса в `QStatusBar`.

---

## Очередь поэтапного внедрения

| Этап | Статус | Ветка (рекомендуемая) | Затрагиваемые файлы UI | Риск | Совместимость и тесты-гейты |
|---|---|---|---|---|---|
| **UX 07.1**<br>Дизайн-система и хелпер пилюль | `Принято (ручная приёмка GUI 13.12.2026)` | `feature/ux-07-1-theme-kit` | `ui/theme.py`, `ui/ui_kit.py` | Минимальный | Сохранить все существующие ключи `palette()` и `objectName`.<br>Гейты: `test_primary_button_contrast.py`, `test_ui_feedback.py`, `test_gui.py`. |
| **UX 07.2**<br>Сравнение версий и диалог ИИ-чата | `Принято (ручная приёмка GUI 13.12.2026)` | `feature/ux-07-2-compare-chat` | `ui/version_compare.py`, `ui/chat_export_dialog.py` | Минимальный | Автономные модальные `QDialog`. Сохранить атрибуты `mode_full`, `mode_light`, `attach_pdfs`, `selection()` в `ChatExportDialog`.<br>Гейты: `test_version_compare_paging.py`, `test_raw_05b_kit.py`, `test_ux_iteration_05b1.py`, `test_ai_pack.py`. |
| **UX 07.3**<br>Просмотр RAW (чипы типов + SHA в шапке) | `Принято (ручная приёмка GUI 13.12.2026)` | `feature/ux-07-3-raw-inspector` | `ui/raw_browser.py`, `ui/raw_preview.py`, точечно `ui/window.py` и `ui/theme.py` | Низкий | Сохранены ленивая загрузка `raw_lazy` и контракты `RawBrowser.set_catalog()` / `selected_raw()`.<br>Гейты: `test_ux_07_3_raw_inspector.py`, `test_raw_browser.py`, `test_raw_browser_lazy.py`, `test_raw_lazy_ui.py`, `test_raw_preview.py`, `test_raw_preview_paging.py`, `test_ux_iteration_05a1.py`, `test_ux_iteration_05a2.py`, `test_ux_iteration_05c1_qt.py`. |
| **UX 07.4**<br>Документация PDF (единый тулбар + боковой поиск) | `Принято (ручная приёмка GUI 13.12.2026)` | `feature/ux-07-4-pdf-workspace` | `ui/document_browser.py`, `ui/theme.py` | Низкий | Сохранены управление просмотром, ручной запуск OCR и ленивая загрузка миниатюр с кэшем на 48 страниц. Поиск, миниатюры и список редакций доступны во вкладках слева.<br>Гейты: `test_ux_07_4_pdf_workspace.py`, `test_document_browser.py`, `test_document_library_ui.py`, `test_pdf_search_ui.py`, `test_pdf_search_stream.py`, `test_ux_iteration_06a_data.py`, `test_ux_iteration_06b_qt.py`. |
| **UX 07.5**<br>Индекс Copilot (компактная шапка +240 px) | `Принято (ручная приёмка GUI 13.12.2026)` | `feature/ux-07-5-index-compact` | `ui/index_browser.py`, точечно `ui/engineering_browser.py` и `ui/theme.py` | Средний | `test_ux_iteration_04.py` и `test_ux_iteration_05a.py` проверяют мастер сборки и компактную шапку. Просмотр снимка сохраняет действующее подключение, удаление подключённого снимка защищено.<br>Гейты: `test_ux_07_5_index_compact.py`, `test_index_ui_snapshot.py`, `test_index_hierarchy.py`, `test_index_preview.py`, `test_index_selection.py`, `test_index_source_jump.py`, `test_index_system_documents.py`, `test_ux_iteration_04.py`, `test_ux_iteration_05a.py`. |
| **UX 07.6**<br>Очередь заданий (статусы, RAM, встроенный инспектор) | `Принято (ручная приёмка GUI 13.12.2026)` | `feature/ux-07-6-jobs-queue` | `ui/jobs_v01.py`, `ui/jobs_progress.py`, `ui/job_details.py`, точечно `ui/theme.py` | Средний | Вынести содержимое `JobDetailsDialog` в переиспользуемый виджет (работает и в нижнем `QSplitter`, и в отдельном окне по двойному клику). Соблюсти инварианты `test_jobs_shell.py`: `statusBar().height() <= 40`, `worker_status_label` кликабелен и в одну строку, `stop_live_button` виден вне вкладки очереди.<br>Гейты: `test_ux_07_6_jobs_queue.py`, `test_jobs_shell.py`, `test_jobs_design.py`, `test_jobs_v01.py`, `test_job_details_v01.py`, `test_queue_feedback.py`, `test_gui_integration.py`. |
| **UX 07.7**<br>Проекты Siemens (чипы, фильтры, инспектор) | `Принято (ручная приёмка GUI 13.12.2026)` | `feature/ux-07-7-projects-inspector` | `ui/projects.py`, `ui/source_picker.py`, `ui/project_dialogs.py`, точечно `ui/window.py` и `ui/theme.py` | Средний | Сохранены API `SourcePicker`, отметки проектов при фильтрации и диалог группировки причин. Правый инспектор сворачивается, режим Classic остаётся в нижней полосе.<br>Гейты: `test_ux_07_7_projects_inspector.py`, `test_projects_v04.py`, `test_projects_ux_improvements.py`, `test_sources_ui_v05.py`, `test_project_sources_v05.py`, `test_classic_com_status.py`. |
| **UX 07.8a**<br>Каталог RAW-пакетов (2-колоночный Master-Detail) | `Принято (ручная приёмка GUI 13.12.2026)` | `feature/ux-07-8a-catalogue-split` | `ui/pack_catalogue_view.py`, `ui/theme.py` | Повышенный | Слева срезы и список систем, справа виртуализированная `QTableView` с пятью колонками и закреплённым заголовком. Обновлены `test_catalogue_visual_structure.py`, `test_pack_catalogue.py`, `test_pack_deletion_ui.py`.<br>Гейты: указанные + `test_ux_07_8a_catalogue_split.py`, `test_library_streaming.py`, `test_project_pack_navigation.py`. |
| **UX 07.8b**<br>Настройки + диагностика Siemens и единый Shell | `Принято (ручная приёмка GUI 13.12.2026)` | `feature/ux-07-8b-settings-shell` | `ui/window.py`, `ui/engineering_browser.py`, `ui/theme.py` | Повышенный | Шапка 44 px, сгруппированный сайдбар со счётчиками, двухколоночные настройки и телеметрия в строке состояния. Сохранены `show_page(page_id)`, `jump_to_current_job` и переходы к точным источникам индекса.<br>Гейты: `test_ux_07_8b_settings_shell.py`, `test_gui.py`, `test_projects_v04.py`, `test_queue_feedback.py`, `test_ui_feedback.py`, `test_manual_ux_iteration.py`, `test_jobs_shell.py`. |
| **UX 07.9**<br>(Опционально) Полировка переноса ZIP | `Принято (ручная приёмка GUI 22.12.2026)` | `feature/ux-07-9-transfer-polish` | `ui/pack_transfer.py`, `ui/transfer_cards.py`, точечно `ui/theme.py` | Низкий | Цветовое кодирование категорий импорта (`Новый проект / Совпадение · тот же проект / Совпадение · дубликат / Совпало имя / Конфликт ID / System Pack`), сводка конфликтов и статуса SHA-256 в шапке архива, сокращение дублирующих шапок мастера.<br>Гейты: `test_pack_transfer.py`, `test_transfer_review.py`, `test_transfer_selection_ui.py`, `test_ux_07_9_transfer_polish.py`, `test_primary_button_contrast.py`, `test_public_distribution.py`. |

---

## Известный базовый фон тестов (до старта UX 07)

По данным `docs/STATUS.md`, до начала работ по UX 07 в репозитории были зафиксированы 3 предсуществующих сбоя UI-тестов (не связанные с планируемыми правками):
- `test_network_diagram_draws_only_explicit_membership_edges`
- `test_theme_circle_reveals_actual_controls_and_falls_back_without_snapshot`
- `test_theme_reveal_is_nonblocking_and_respects_reduced_motion`

**Обновление (13.12.2026):** все 3 нестабильных UI-теста устранены и проходят в полном прогоне Desktop (см. `docs/STATUS.md`). При приёмке новых изменений все профильные тесты и `test_public_distribution.py` должны проходить полностью.

---

## Развитие после v0.6.4 · Резервные копии, автопоиск, диагностика ПЛК и MCP (`B1–D1`)

Подробный архитектурный план, контракты данных, границы безопасности и матрица приёмки вынесены в отдельный документ **[BACKUPS_LIVE_MCP_ROADMAP_RU.md](BACKUPS_LIVE_MCP_ROADMAP_RU.md)**.

| Этап | Ориентир | Статус | Ключевой результат |
|---|---|---|---|
| **B1** | `0.7.0` | `Принято (автотесты + ручная приёмка Windows GUI 30.12.2026)` | Ручной архив ZIP64 закрытого проекта, `files.json`, `BACKUP_MANIFEST.json`, локальный `vault.sqlite`, безопасное извлечение, отдельный статус RAW, кнопки в «Проектах» и диалог истории |
| **B2** | `0.7.1` | `Принято (автотесты + ручная приёмка Windows GUI 30.12.2026)` | Детектор изменений, пакетный бэкап, закрепление и эталоны, контроль журнала, опциональный автобэкап (выкл. по умолчанию) и ротация с предпросмотром (`B05`) |
| **B3** | `0.7.1` | `Выполнено (автотесты + перекомпоновка GUI; ожидает ручную приёмку)` | Выгрузка RAW из изолированной копии архива, Master-Detail история с правым инспектором и сравнение `files.json` / RAW с режимом «Было / Стало» |
| **I1** | `0.7.2` | `Выполнено (автотесты + оффскрин-проверка GUI; ожидает ручную приёмку)` | Фоновая очередь обновления поискового индекса FTS5, условная атомарная активация (`I01`), защита ручного выбора и активных читателей MCP (`I02`) |
| **L0** | `0.8.0` | `Выполнено (автотесты + оффскрин-проверка GUI; ожидает ручную приёмку)` | Офлайн-импорт сохранённых записей и снимков ПЛК (`factory-live-snapshot-v1`), графики временных рядов без интерполяции (`L01`) и строгий декодер буфера SZL `xyA0` (`L02`) |
| **M1** | `0.8.0` | `Запланирован` | Расширение read-only MCP на явно опубликованные снимки (`get_live_plc_status`, `read_live_signals`, `diff_live_vs_backup`, `trace_signal`) без сетевых запросов из ИИ |
| **L1–L3** | `0.8.1–0.8.3` | `Запланирован` | Отдельный опциональный read-only Ethernet-компонент: идентификация CPU, наблюдение за выбранными сигналами, сверка блоков и DB `Online ↔ Offline` |
| **T1 / D1** | `0.9.x+` | `Запланирован / исследование` | Транспорты MPI/PROFIBUS (CP5711 / USB-адаптеры), карточки инцидентов, эталоны режимов, оценка S7-1200/1500 |
