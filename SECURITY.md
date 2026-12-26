# Security Policy

*(Краткая русская версия ниже / Russian summary below.)*

## Supported Versions

| Version | Supported |
|---|---|
| `0.6.x` | Yes |
| `< 0.6.0` | No (pre-public builds) |

## Safety Model

Factory Exporter is designed strictly for **offline, read-only** inspection and export of saved Siemens project files:
- It never connects to live PLCs and never executes `Save`, `Compile`, or `Download`.
- STARTER and WinCC flexible adapters operate on isolated temporary copies and verify source SHA-256 checksums before and after export.
- The built-in MCP server is strictly read-only and serves only the selected local index snapshot.
- Untrusted binary blobs (such as WinCC flexible `ByteBlob` / NRBF streams) are decoded in pure Python without `.NET BinaryFormatter.Deserialize` or external XML entity expansion.

## Reporting a Vulnerability

If you discover a security issue — such as path traversal in ZIP transfer/unpacking, unsafe SQL/BLOB decoding, command injection in native adapters, or accidental leakage of sensitive workspace data:

1. **Do not** open a public issue with an active exploit or confidential plant data.
2. Report it privately using **[GitHub Security Advisories](https://github.com/HuliosNados/FactoryExporter/security/advisories/new)**.
3. Include the Factory Exporter version, Windows version, reproduction steps using synthetic data, and the affected component.

We will acknowledge reports as quickly as possible and coordinate a fix before public disclosure.

---

## Политика безопасности (кратко на русском)

- Поддерживается текущая ветка **`0.6.x`**.
- Factory Exporter работает строго **офлайн и в режиме чтения**: не подключается к живым ПЛК, не изменяет исходные проекты Siemens и использует изолированные копии с проверкой SHA-256.
- При обнаружении уязвимости (например, выход за границы каталога при распаковке ZIP, небезопасный разбор бинарных данных или SQL-скриптов, риск утечки данных рабочего каталога) **не публикуйте эксплойт и производственные проекты в открытых Issues** — отправьте закрытый отчёт через **[GitHub Security Advisories](https://github.com/HuliosNados/FactoryExporter/security/advisories/new)** на синтетических данных.
