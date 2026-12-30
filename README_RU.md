<div align="center">

<img src="desktop/factory_desktop/ui/assets/factory_exporter_v04.svg" alt="Factory Exporter" width="68" height="68" />

# Factory Exporter

**Офлайн-библиотека проектов Siemens (`FactoryExporter`: STEP 7 Classic, TIA Portal, SINAMICS STARTER, WinCC flexible) — просматривай проекты на обычном ноутбуке без установленного софта Siemens.**

Выгружайте проекты ПЛК, приводов и панелей оператора в режиме «только чтение», открывайте схемы **LAD / FBD / AWL**, паспорта приводов, экраны HMI и PDF-чертежи на любом ПК с Windows, сравнивайте версии по смыслу, ищите сигнал по всей линии и готовьте контекст для ИИ-чата или MCP.

**[🇬🇧 English (README.md)](README.md)** | **🇷🇺 Русский**

[![Версия](https://img.shields.io/badge/версия-v0.6.4-007f73?style=flat-square)](docs/STATUS.md)
[![Языки](https://img.shields.io/badge/языки%20UI-RU%20%7C%20EN%20%7C%20DE%20%7C%20中文%20%7C%20ES-0b5a8a?style=flat-square)](#языки-интерфейса)
[![Платформа](https://img.shields.io/badge/платформа-Windows%2010%2F11%20x64-172c3c?style=flat-square)](#быстрый-старт)
[![Лицензия: MIT](https://img.shields.io/badge/лицензия-MIT-007f73?style=flat-square)](LICENSE)
[![Интерактивное демо](https://img.shields.io/badge/Интерактивное%20демо%20и%20карта-GitHub%20Pages-0b5a8a?style=flat-square)](https://huliosnados.github.io/FactoryExporter/)

</div>

---

## Зачем нужен Factory Exporter?

Знакомая ситуация на заводе и в пусконаладке:
- Нужно просто глянуть одну цепочку блокировок в `OB1/FC`, проверить время разгона `p1120` в приводе SINAMICS или узнать, какой тег дёргает кнопка на панели MP 277 — а для этого приходится поднимать тяжёлую виртуалку со STEP 7, TIA Portal, STARTER или WinCC flexible.
- Чтобы понять, что поменяли на прошлой смене между двумя резервными копиями, приходится открывать два проекта вручную.
- Передать проект коллеге или разобрать сложную аварию с помощью ИИ (учитывая и код ПЛК, и уставки привода, и экран HMI, и электросхему PDF) превращается в часы ручной работы.

**Factory Exporter решает это просто и безопасно:**
1. Один раз выгружаете проект на инженерном ПК (строго **офлайн и read-only** — без подключения к рабочему ПЛК и без изменения исходников).
2. Переносите проверенный пакет (**Project Pack / System Pack** или переносимый ZIP) на **любой ноутбук с Windows** — софт Siemens для просмотра, сравнения, поиска и работы с ИИ больше не нужен.

> **Интерактивная презентация и дорожная карта:** откройте **[живое демо в браузере (RU / EN на GitHub Pages)](https://huliosnados.github.io/FactoryExporter/)** или локальный файл [`docs/index.html`](docs/index.html) — работает полностью автономно без интернета.

---

## Как это выглядит в работе

### STEP 7 Classic — просмотр блоков AWL / LAD / FBD, аппаратуры и сетей
Офлайн-просмотр дерева программ, стоек S7-300/400, шин PROFIBUS/PROFINET и таблиц символов. Встроенный векторный просмотрщик **LAD и FBD** показывает все сети блока сплошной сворачиваемой лентой, с масштабом, подсветкой повторяющихся операндов и автодекодированием комментариев `CP1251/CP1252`.

![Просмотр схем LAD и FBD в STEP 7 Classic](docs/screenshots/01_lad_fbd_viewer.png)

### Siemens STARTER — паспорт привода SINAMICS на одном экране и семантический diff
Паспорт привода и двигателя, номиналы ПЧ, прошивка, топология MLFB, расшифрованные связи BICO и изменённые уставки. При сравнении двух версий **семантический diff** отделяет реальные изменения уставок (`p1120: 5.0 с → 8.0 с`) от заводского и служебного шума.

![Паспорт привода SINAMICS G120C](docs/screenshots/02_starter_drive_passport.png)

![Сравнение двух RAW-версий привода](docs/screenshots/04_version_compare_diff.png)

### WinCC flexible 2008 — экраны, теги, аварии и декодированный VBScript
Выгрузка автономных `.hmi` и встроенных панелей `HmiEs` внутри `.s7p` через изолированную read-only копию локального SQL Server — **без запуска самой среды WinCC flexible**. Доступны визуальные схемы экранов, таблицы тегов и аварий, текстовые списки, читаемый VBScript и сравнение по GUID.

![Экран HMI WinCC flexible 2008](docs/screenshots/03_winccflex_hmi_screen.png)

### Перенос пакетов через ZIP с цветовой проверкой конфликтов
Упаковывайте выбранные проекты, системы, версии RAW и редакции PDF в проверенный ZIP-архив с SHA-256. При импорте на другом ПК мастер цветом различает **Новый проект**, **Совпадение**, **Совпало имя** и **Конфликт ID**, а запись начинается только после подтверждения плана.

![Мастер переноса ZIP и цветовые метки конфликтов](docs/screenshots/05_zip_transfer_conflicts.png)

---

## Языки интерфейса

В Factory Exporter встроены **5 языков интерфейса** с автоопределением языка Windows при первом запуске и переключением в один клик из боковой панели или раздела **«Настройки и среда»**:

- **Русский (`RU`)** — вкладки ПЛК `AWL / LAD / FBD`
- **English (`EN`)** — вкладки ПЛК `STL / LAD / FBD`
- **Deutsch (`DE`)** — терминология Siemens DACH (`AWL / KOP / FUP`)
- **中文 (简体) (`中文`)** — вкладки ПЛК `STL / LAD / FBD`
- **Español (`ES`)** — вкладки ПЛК `STL / LAD / FBD`

Словари хранятся в открытых UTF-8 JSON-файлах в [`desktop/factory_desktop/locales/`](desktop/factory_desktop/locales/) — при желании можно легко уточнить терминологию или добавить свой язык.

---

## Поддерживаемые среды Siemens

| Среда | Исходник | Что нужно на ПК выгрузки | Что нужно на ПК просмотра | Что доступно офлайн |
|---|---|---|---|---|
| **STEP 7 Classic** | `.s7p` | Для NativeReader ничего. SIMATIC Manager нужен при выборе COM. | **Ничего** (только Windows) | Исходники AWL, векторные схемы **LAD/FBD**, символы, стойки/модули HW Config, сети NetPro / PROFIBUS / PROFINET |
| **TIA Portal** | `.ap13`–`.ap18` | Совместимый TIA Portal + Openness | **Ничего** (только Windows) | Быстрый профиль **Compact** (~5,6× быстрее, −64 % объёма) и **Full**, блоки ПЛК, DB/UDT, теги ПЛК и HMI, AutomationML, схемы экранов HMI, **VBScript** с подсветкой, списки текстов, diff `Full ↔ Compact` |
| **Siemens STARTER** | `.s7p` (интегрированный или отдельный) | STARTER (32-бит COM) + PowerShell x86 | **Ничего** (только Windows) | 1-экранный паспорт привода SINAMICS (G120/S120), топология MLFB, BICO, схемы DCC, семантический diff параметров |
| **WinCC flexible 2008** | `.hmi` (+ `*_log.ldf`) или `HmiEs` в `.s7p` | Локальный SQL Server *(SQL 2014 для MDF v611+v782)* — **WinCC flex не запускается** | **Ничего** (только Windows) | Визуальные схемы экранов, теги (PLC и внутренние), аварии, текстовые списки, декодированный VBScript, diff по GUID |

> **Интегрированный `.s7p`:** если в одном проекте лежат ПЛК, приводы STARTER и панели WinCC flexible, в поле «Состав выгрузки» можно выбрать любое сочетание компонентов. Каждый адаптер создаёт свой **Project Pack**, а библиотека автоматически связывает их в общий **System Pack** без копирования файлов.

---

## Как это работает (4 шага)

```text
  [01. Выберите проект]  ─▶  [02. Запустите очередь]  ─▶  [03. Проверьте RAW]  ─▶  [04. Изучайте офлайн]
  .s7p / .ap* / .hmi         Адаптеры read-only           Квитанции и SHA-256      LAD/FBD, паспорта,
  Автоопределение состава    и изолированные копии        VERIFIED + COMPLETE      diff, PDF, поиск, ИИ/MCP
```

```text
                        ┌─▶ Project Pack (RAW контроллера STEP 7) ──┐
  DemoLine_01.s7p  ─────┼─▶ Project Pack (RAW приводов STARTER)    ─┼─▶  System Pack (+ схемы PDF)
                        └─▶ Project Pack (RAW панели WinCC flex)   ─┘    Общее дерево и Поисковый индекс FTS5
```

---

## Быстрый старт

### Вариант 1: Готовая сборка Portable ZIP (без установки Python)
1. Скачайте `FactoryExporter-v0.6.4-win64-portable.zip` (или актуальную портативную сборку) со страницы [**GitHub Releases**](https://github.com/HuliosNados/FactoryExporter/releases).
2. Распакуйте в любую папку с правами записи (например, `D:\Tools\FactoryExporter`).
3. Запустите `FactoryExporterNext\desktop\FactoryExporterDesktop\FactoryExporterDesktop.exe`.

Для выгрузки STEP 7 Classic через NativeReader добавьте папку с проектом `.s7p`, поставьте проект в очередь и запустите её.

### Вариант 2: Запуск из исходников (Windows 10/11, Python 3.12+)
```powershell
git clone https://github.com/HuliosNados/FactoryExporter.git
cd FactoryExporter
.\Start-FactoryExporter.ps1 -SetupVenv
```
Повторный запуск — одной командой:
```powershell
.\Start-FactoryExporter.ps1
```
*(Рабочий каталог, библиотека и выгрузки хранятся отдельно от папки исходников.)*

### Попробовать за 1 минуту — без установленного Siemens!
В репозиторий включён небольшой (`~34 КБ`) полностью синтетический учебный пакет: [`samples/DemoLine_01_PortablePack.zip`](samples/DemoLine_01_PortablePack.zip) (пересобирается скриптом `python -B tools/build_demo_pack.py`).

1. Запустите **Factory Exporter** и выберите любую пустую папку под библиотеку.
2. Перейдите в **Перенос (ZIP) → Импорт → «Открыть архив…»**.
3. Выберите **`samples/DemoLine_01_PortablePack.zip`** → посмотрите цветовые метки → **«Далее · проверить план» → «Импортировать»**.
4. Сразу откройте в **Библиотеке проектов**:
   - **`DemoLine_01_PLC`** — блоки `FC10` / `FB20` / `OB1` (переключайте вкладки **AWL / LAD / FBD**), стойку S7-300 и сеть PROFINET;
   - **`DemoLine_01_Drive_G120C`** — паспорт привода **SINAMICS G120C**, а затем отметьте обе версии (`2026-12-10` и `2026-12-20`) и нажмите **«Сравнить две версии»** (`p1120: 5.0 с → 8.0 с`);
   - **`DemoLine_01_HMI_MP277`** — визуальный экран `01_Main_Conveyor`, теги, аварии, текстовый список и VBScript;
   - **`DemoLine_01_Circuit.pdf`** — 2-страничную электросхему с поиском;
   - **Поисковый индекс** — соберите снимок и найдите **`Motor_M1`** сразу в ПЛК, приводе, HMI и PDF или выгрузите пакет для ИИ-чата!

---

## Поисковый индекс, пакет для ИИ и сервер MCP

- **Локальный поисковый индекс (SQLite FTS5):** выбираете конкретные версии RAW и редакции PDF — и мгновенно ищете любой сигнал, параметр (`p1120`), аварию или обозначение на схеме с переходом к исходному объекту.
- **AI Knowledge Pack:** выгрузка чистых Markdown-файлов (по разделам `01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md`, `03_ЛОГИКА_ПЛК.md`, `05b_ПРИВОДА_STARTER.md`, `07_HMI_ЭКРАНЫ_И_СКРИПТЫ.md` или одним файлом) с контролем квот и отчётом о покрытии. Вы сами решаете, куда и что передавать.
- **Read-only MCP-сервер:** подключение совместимых ИИ-клиентов к локальному проверенному снимку индекса (`coordinator/mcp_server.py`) со ссылками на источники и без операций записи в библиотеку.

- **Сквозная навигация по сигналу (v0.6.2):** откройте в System Pack вкладку **«Сквозная навигация»** (или нажмите **«Сигналы»** в Project Pack / **«Проследить сигнал»** в просмотре RAW) и введите адрес, символ, тег HMI или параметр привода, например `I0.0`, `DB120.DBX1.0` или `p840`. Прослеживайте связи между PDF-схемами, аппаратурой, логикой ПЛК, HMI и приводами с диагностикой покрытия, подсветкой совпадений в PDF и отдельным блоком совпадений по имени. Кнопка **«Версии RAW»** позволяет выбирать сохранённые версии для карты без изменения основных версий в библиотеке. В MCP доступен инструмент `trace_signal` по проверенному снимку индекса ([подробнее](docs/UI_CHANGELOG.md)).

---

## Безопасность и частые вопросы

<details>
<summary><b>Подключается ли программа к рабочему ПЛК? Может ли испортить исходный проект?</b></summary>

**Нет.** Программа читает сохранённые проекты строго офлайн, не выполняет `Save`, `Compile` или `Download` и не подключается к контроллерам. Адаптеры STARTER и WinCC flexible работают на изолированных временных копиях и сверяют контрольные суммы SHA-256 исходника до и после выгрузки.
</details>

<details>
<summary><b>Можно ли открыть проект STEP 7 (.s7p), TIA Portal (.ap13–.ap18) или WinCC flexible (.hmi) без установленного софта Siemens?</b></summary>

**Да — после однократной выгрузки.** Совместимая среда Siemens (или локальный SQL Server для WinCC flexible 2008 — саму среду WinCC flexible запускать не нужно) требуется только один раз на инженерном ПК для read-only выгрузки. Готовый пакет (**Project Pack / System Pack** или переносимый ZIP) открывается на **любом Windows-ноутбуке без Siemens**: доступны схемы **AWL / LAD / FBD**, паспорта приводов **SINAMICS**, экраны/теги/VBScript **WinCC flexible**, PDF-чертежи, семантический diff, сквозная навигация по сигналу и локальный поиск.
</details>

<details>
<summary><b>Как понять, все ли данные выгружены без потерь?</b></summary>

Целостность файлов и полнота разбора разделены. Статус **`VERIFIED`** подтверждает совпадение контрольных сумм SHA-256, а **`COMPLETE` / `PARTIAL`** показывает полноту разбора (пропуски перечислены в `parse_errors`). При сравнении неполной версии отсутствующие строки помечаются как неподтверждённые (`? Не выгружено`), а не как ложное удаление.
</details>

<details>
<summary><b>Особенности выгрузки WinCC flexible 2008 и сборки TIA Worker</b></summary>

- **WinCC flexible 2008:** нужны Windows PowerShell 5.1 x64 и локальный SQL Server с правами `sysadmin`/`dbcreator`. Для совместной работы с БД MDF v611 и v782 используйте **SQL Server 2014 (12.x)**; имя экземпляра можно задать через `winccflex_sql_instance` в `config/settings.json` рабочего каталога. Проверка из CLI: `python -B -m coordinator.cli --workspace "<workspace>" check-winccflex`. Проекты WinCC Classic / V7 (`.mcp`) пока не поддерживаются. Подробности — в [`docs/WINCC_FLEXIBLE_RU.md`](docs/WINCC_FLEXIBLE_RU.md).
- **TIA Direct Worker и переносимая сборка:** worker собирается командой `python -B tools/build_tia_direct_worker.py --output <папка>`, а портативный дистрибутив — `python -B tools/build_portable_windows.py --destination <выход> --build-work <временная> --tia-direct-package <папка worker>`. Приложение не обходит разрешения Openness и Windows.
</details>

---

## Документация

- [English README (`README.md`)](README.md)
- [Интерактивная презентация и дорожная карта (`docs/index.html`)](docs/index.html) · [Открыть на GitHub Pages (RU / EN)](https://huliosnados.github.io/FactoryExporter/)
- [Переносимость и настройка сред (`docs/PORTABILITY_RU.md`)](docs/PORTABILITY_RU.md)
- [Техническое руководство WinCC flexible 2008 (`docs/WINCC_FLEXIBLE_RU.md`)](docs/WINCC_FLEXIBLE_RU.md)
- [Архитектура (`desktop/docs/ARCHITECTURE.md`)](desktop/docs/ARCHITECTURE.md)
- [Состояние проекта (`docs/STATUS.md`)](docs/STATUS.md) и [Журнал UI (`docs/UI_CHANGELOG.md`)](docs/UI_CHANGELOG.md)
- [План развития: резервные копии, автопоиск, диагностика ПЛК и MCP (`docs/BACKUPS_LIVE_MCP_ROADMAP_RU.md`)](docs/BACKUPS_LIVE_MCP_ROADMAP_RU.md)
- [Участие в разработке (`CONTRIBUTING.md`)](CONTRIBUTING.md)

---

## Отказ от ответственности и лицензия

**Важно:** Factory Exporter — независимый проект с открытым исходным кодом, **не аффилированный с Siemens AG и не одобренный ею**. `Siemens`, `SIMATIC`, `STEP 7`, `TIA Portal`, `SINAMICS`, `STARTER` и `WinCC` являются товарными знаками Siemens AG. Сведения о сторонних библиотеках (включая PySide6 / LGPL-3.0) — в [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

Распространяется под **[лицензией MIT](LICENSE)** — свободно для личного и производственного использования.
