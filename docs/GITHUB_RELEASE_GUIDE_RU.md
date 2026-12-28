# Руководство по открытому релизу Factory Exporter v0.6.0 на GitHub

Пошаговая инструкция: как безопасно опубликовать **Factory Exporter** без старой приватной истории Git, оформить репозиторий для максимального охвата среди инженеров АСУ ТП, включить интерактивную презентацию через GitHub Pages и собрать портативный релиз.

---

## 1. ВАЖНО: публикация без старой истории Git (до 01.12.2026)

Текущий срез кода (`HEAD`) полностью чист (проверяется тестом `test_public_distribution.py`).
**Однако** в истории старых коммитов до `3603f4d` (`277dc42..49a7623`) и в старых ветках `feature/*` хранились ранее удалённые производственные журналы и таблицы.

**Не переводите старый приватный репозиторий в Public целиком.** Вместо этого опубликуйте чистый срез одним из двух способов:

### Способ А (самый надёжный): новый чистый публичный репозиторий (старый остаётся приватным архивом)

```powershell
# 1. Сформировать проверенное публичное дерево во временной папке (автопроверка PRIVATE_PATTERNS!)
.\.venv\Scripts\python.exe -B tools\public_distribution.py `
  --destination C:\Temp\FactoryExporter-public `
  --include-tests

# 2. Инициализировать чистый Git-репозиторий с одним начальным коммитом v0.6.0
Set-Location C:\Temp\FactoryExporter-public
git init -b main
git add .
git commit -m "Factory Exporter v0.6.0 — initial open-source release"
git tag -a v0.6.0 -m "Factory Exporter v0.6.0"

# 3. Отправить в новый публичный репозиторий на GitHub
git remote add origin https://github.com/<USER>/<PUBLIC_REPO>.git
git push -u origin main --tags
```

### Способ Б: заменить историю текущего репозитория на чистую orphan-ветку (если нужно сохранить имя `HuliosNados/FactoryExporter`)

> Перед этим сделайте локальную резервную копию `.git` (или переименуйте старый приватный репо в `FactoryExporter-archive` и создайте новый публичный `FactoryExporter` — это безопаснее, чем `push --force`, т.к. на GitHub не остаётся висячих старых коммитов и веток).

---

## 2. Настройки главной страницы GitHub (About)

Откройте **Settings / About (шестерёнка в правом верхнем углу репозитория)**:

- **Description (194 символа — оптимально для поиска GitHub и превью в Telegram/Reddit):**
  ```text
  Offline Siemens PLC/HMI/Drive library (STEP 7 Classic, TIA Portal, SINAMICS STARTER, WinCC flexible): view STL/LAD/FBD, HMI screens & drive passports, diff versions, search PDFs, 5 UI languages.
  ```
- **Website (после включения GitHub Pages):**
  ```text
  https://huliosnados.github.io/FactoryExporter/
  ```
- **Topics (теги для органического охвата):**
  ```text
  siemens plc step7 tia-portal sinamics starter wincc-flexible hmi scada lad fbd awl stl industrial-automation offline-viewer mcp pyside6 windows
  ```

---

## 3. Включение GitHub Pages (живая HTML-презентация)

В репозитории уже подготовлены `docs/index.html`, `docs/FactoryExporter.html` и `docs/.nojekyll`.

1. На GitHub откройте **Settings → Pages**.
2. В разделе **Build and deployment → Source** выберите **Deploy from a branch**.
3. Выберите ветку **`main`** и папку **`/docs`**, нажмите **Save**.
4. Через 1–2 минуты по адресу `https://huliosnados.github.io/FactoryExporter/` откроется интерактивная презентация с демо и дорожной картой.

---

## 4. Сборка Portable ZIP для GitHub Releases («для обычных работяг без Python»)

Чтобы инженеры могли просто скачать ZIP, распаковать и запустить `FactoryExporterDesktop.exe`:

```powershell
# (Опционально) собрать TIA Direct Worker под .NET Framework
.\.venv\Scripts\python.exe -B tools\build_tia_direct_worker.py `
  --output C:\Temp\fe-tia-worker

# Собрать портативный Windows-комплект (автоматически прогоняет stage_public_tree!)
.\.venv\Scripts\python.exe -B tools\build_portable_windows.py `
  --destination C:\Temp\fe-release-v0.6.0 `
  --build-work C:\Temp\fe-build-work `
  --tia-direct-package C:\Temp\fe-tia-worker
```

Упакуйте папку `C:\Temp\fe-release-v0.6.0` в архив `FactoryExporter-v0.6.0-win64-portable.zip`. Для сборок со встроенной диагностикой NativeReader распакуйте готовый ZIP и запустите [проверку портативного EXE](PORTABILITY_RU.md#проверка-nativereader-перед-публикацией-zip). После проверки прикрепите архив к релизу вместе со следующими файлами.
- `FactoryExporter-v0.6.0-win64-portable.zip` — готовое приложение без Python;
- `samples/DemoLine_01_PortablePack.zip` — учебный синтетический пакет (`34 КБ`), чтобы проверить все экраны за 1 минуту без Siemens;
- `SHA256SUMS.txt` (можно получить командой `Get-FileHash *.zip -Algorithm SHA256`).

---

## 5. Готовый текст для GitHub Release `v0.6.0`

```markdown
## Factory Exporter v0.6.0 — First Open-Source Release

Offline engineering library & read-only exporter for **STEP 7 Classic**, **TIA Portal**, **Siemens STARTER (SINAMICS)**, and **WinCC flexible 2008** on Windows.

Browse STL/LAD/FBD blocks, drive passports, HMI screens, and PDF schematics on **any Windows laptop without Siemens software installed**, compare RAW versions semantically, search across the entire line, and export clean context for AI chats or MCP.

### What's included
- **5 Built-in UI Languages (`EN / RU / DE / 中文 / ES`):** OS locale auto-detection (English default internationally), one-click language switcher in the sidebar & settings, and Siemens IEC PLC tab labels (`STL/LAD/FBD`, `AWL/KOP/FUP`, `AWL/LAD/FBD`).
- **STEP 7 Classic:** offline export via SIMATIC Manager COM, hardware racks & NetPro networks, symbol tables, plus built-in vector **LAD / FBD** diagram viewer with automatic CP1251/CP1252 comment decoding.
- **TIA Portal (V13–V18):** Openness read-only export for PLC logic, DB/UDT, tags, AutomationML hardware, and HMI screens.
- **Siemens STARTER (SINAMICS):** isolated-copy COM x86 export, 1-screen Drive Passports (G120 / S120), MLFB topology, BICO decoding, and semantic parameter diff.
- **WinCC flexible 2008:** standalone `.hmi` and integrated `HmiEs` in `.s7p` via isolated read-only SQL Server 2014 copy — screens, tags, alarms, text lists, decoded VBScript, and GUID-based diff.
- **Engineering Library & Transfer:** Project Pack / System Pack, managed PDF viewer with optional local OCR, full-text Search Index (SQLite FTS5), AI Knowledge Pack export, read-only **MCP server**, and color-coded portable ZIP transfer (UX 07.9).

### Try it in 60 seconds (no Siemens required)
1. Download `FactoryExporter-v0.6.0-win64-portable.zip` (or run `.\Start-FactoryExporter.ps1 -SetupVenv` from source).
2. Download `DemoLine_01_PortablePack.zip` (synthetic demo line: S7-300 PLC + SINAMICS G120C v01/v02 + MP 277 HMI + PDF schematic).
3. Open **Transfer (ZIP) → Import**, select the demo ZIP, and explore LAD/FBD, Drive Passport, Semantic Diff, HMI Screen, PDF, and Search!

---

### Кратко на русском
Первый открытый релиз **Factory Exporter v0.6.0** — офлайн-библиотеки и read-only экспортера проектов **STEP 7 Classic**, **TIA Portal**, **Siemens STARTER** и **WinCC flexible 2008** на 5 языках интерфейса (`RU / EN / DE / 中文 / ES`).

- Просмотр блоков **AWL / LAD / FBD**, паспортов приводов SINAMICS, экранов и тегов WinCC flexible, PDF-схем и сравнение версий работают на обычном ПК **без установленного софта Siemens**.
- Для быстрого знакомства без Siemens приложен учебный синтетический архив `DemoLine_01_PortablePack.zip` (ПЛК S7-300 + привод G120C в двух версиях + панель MP 277 + схема PDF): импортируйте его через **Перенос (ZIP) → Импорт**.
- Интерактивное демо и дорожная карта: https://huliosnados.github.io/FactoryExporter/
```

---

## 6. Где рассказать «обычным работягам» после публикации
- Telegram-чаты и каналы инженеров АСУ ТП / КИПиА / наладчиков ПЛК (с 2–3 скриншотами: LAD/FBD, паспорт привода, WinCC flexible + ссылкой на GitHub Pages и Releases).
- Habr (хаб «Промышленное программирование» / «АСУ ТП») — короткая честная статья «Как мы перестали таскать виртуалки с STEP 7 / TIA / STARTER ради того, чтобы просто посмотреть блок или уставку привода».
- Reddit `r/PLC` и Siemens-форумы (англоязычный `README.md` уже готов под зарубежных инженеров).
