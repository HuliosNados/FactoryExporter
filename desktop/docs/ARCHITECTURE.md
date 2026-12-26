# Factory Exporter Desktop — архитектура

Независимое Windows-приложение Python 3.14 + PySide6 6.12 Qt Widgets. Рабочая папка полностью отделена от Exporter. Native API и legacy startup не импортируются.

- `ui/`: QMainWindow, восемь разделов, QTableView/Qt model-view, proxy filters, QTreeView, темы в стиле установщика TIA. Светлая тема основная, тёмная доступна.
- `models/`: versioned dictionary contracts v1. ProjectKey, native occurrence, owner/software и release сохраняются отдельно. UNKNOWN не заменяется названием папки.
- `adapters/factory.py`: импорт CF1 с путями и манифестом из `legacy_imports.cf1`, reviewed inventory, SQLite `mode=ro`, `query_only`, короткие read transactions, контроль файлов до/после. Новый snapshot заменяет модель целиком только после проверки.
- `adapters/bulk1.py`: импорт Bulk1 с выбранными `legacy_imports.bulk1` путями, манифестом и квитанцией; старый набор поддерживается по умолчанию. Смешанный baseline CAS остаётся unbound. Чтение RAW байтов при старте отсутствует.
- `adapters/progress.py`: bounded shared reads READ|WRITE|DELETE и хвост JSONL. Live state явно unsealed; никаких команд native worker.
- `services/`: статистика разных единиц, offline proof chain, потоковый SHA по выбранной паре, preview до256KiB, подготовка запроса без исполнения.
- `workers/`: QObject workers в QThread; queued callbacks; cancellation между SHA chunks. Закрытие отменяет свои задачи асинхронно. После finished сохраняются Python references до неблокирующего `wait(0)`.
- `storage/`: только собственные настройки, задания, отчёты, журнал запуска, temp/build/cache. Чужие SQLite не используются как рабочая БД.
- `paths.py`: application root содержит ресурсы; пользовательское состояние отдельно в workspace. По умолчанию выбирается пользовательский каталог, `--workspace` и `FACTORY_WORKSPACE` задают явный путь.

Engineering Objects загружаются страницами по1000; добавление элементов дерева порциями по150. RAW refs хранят owner/software/occurrence, переход к файлу допустим только при единственном точном контексте. SHA equality не объединяет physical identity.

Проверки сохраняют timestamp и file signatures. Запоздалый callback после refresh/изменения файлов остаётся историческим результатом. Refresh не переносит старые verified flags в новую модель. SHA-only не выдаёт provenance verdict VERIFIED_MATCH.

При упаковке PATH очищается только для дочернего build-процесса. Это исключает ошибочное включение Poppler ICU DLL; Windows/Siemens settings не изменяются.


## Переносимость исходников — 01.12.2026

`coordinator/classic_readiness.py` — единая проверка текущей среды и собственных
workspace-отчётов. Исторический хеш программы записывает происхождение результата,
но не отзывает допуск. Canary-наблюдения информационные; каждое задание проверяет
сохранность источника, результаты и завершение принадлежащих ему процессов.

TIA worker протокола 2 получает `workspace_root` и выбирает ORIGINAL/COPY через
явные функции исходника. Сборка не требует байтов прежнего C3 или прежнего
`BUILD_RESULT.json`. Проверка установленного API обновляет профиль после переноса.
Полный локальный проект имеет `PROJECT_ONLY` и не объявляется физическим активом.

`source_identity.py` хранит логические UUID в workspace. Равные байты и hardlink
дескриптора в другом контейнере не объединяют проекты. Явное перемещение между
томами передаёт `previous_path`. Хеш версии содержимого не включает время/атрибуты.

`tools/public_distribution.py` формирует исходники и входы сборки по списку,
проверяет выбранный текст и оставляет только заголовки конфигурационных CSV.
Публичная поставка не наследует историю частного checkout. Подробные настройки:
`docs/PORTABILITY_RU.md` в корне проекта.
