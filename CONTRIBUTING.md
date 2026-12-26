# Contributing to Factory Exporter

Thank you for your interest in improving **Factory Exporter**! Contributions from automation engineers, PLC programmers, and Python/Qt developers are very welcome.

*(Русская версия ниже / Russian summary below.)*

---

## Key Principles

1. **Read-only safety first:** Never modify original Siemens projects, RAW archives, or live PLC state. Never automate `Save`, `Compile`, or `Download` in Siemens adapters.
2. **Keep public source clean:** Never commit real plant projects, production asset registries, absolute local user paths, serial numbers, or credentials. All tests and sample data must be strictly synthetic.
3. **Respect architectural boundaries:** Keep GUI (`desktop/factory_desktop/ui/`), Job Coordinator (`coordinator/`), native adapters (`native/`), and services (`desktop/factory_desktop/services/`) cleanly separated.

## Local Development & Running Tests

```powershell
# 1. Launch / set up virtual environment (Windows PowerShell 5.1+)
.\Start-FactoryExporter.ps1 -SetupVenv

# 2. Run offline regression checks (no Siemens installation required)
$env:PYTHONPATH = '.;desktop;desktop/tests'
$env:QT_QPA_PLATFORM = 'offscreen'
.\.venv\Scripts\python.exe -m unittest discover -s desktop/tests -p "test_public_distribution.py" -v
```

Before opening a pull request:
- Run the relevant unit tests under `desktop/tests/` and `test_public_distribution.py`.
- For UI changes, check `light`, `dark`, and `hybrid` themes at both `980×680` and `1440×900`.

## Reporting Bugs Without Sharing Production Projects

You do **not** need to upload confidential factory projects to report a bug. Please include:
- Windows version and Factory Exporter version (`v0.6.0`, etc.);
- Siemens environment version (e.g., STEP 7 V5.6, TIA Portal V17, STARTER V5.4, SQL Server 2014);
- Failure stage, error code, or redacted status JSON (`parse_errors` / diagnostic summary);
- Minimal synthetic reproduction steps if possible.

---

## Участие в разработке (кратко на русском)

1. **Безопасность оригиналов:** инструмент работает строго офлайн в режиме чтения — не меняйте исходные проекты Siemens и не добавляйте операции `Save` / `Compile` / `Download`.
2. **Чистота публичных исходников:** не коммитьте производственные проекты, реальные пути машин, названия заводов и приватные реестры. Все тесты и примеры — только на синтетических данных (проверяется тестом `test_public_distribution.py`).
3. **Баг-репорты без отправки проектов:** для диагностики достаточно версии Windows, версии среды Siemens, этапа сбоя и текста/кода ошибки из инспектора заданий.
