<div align="center">

<img src="desktop/factory_desktop/ui/assets/factory_exporter_v04.svg" alt="Factory Exporter" width="68" height="68" />

# Factory Exporter

**Offline Siemens PLC, HMI & Drive Engineering Library (`FactoryExporter`) — no Siemens software required to browse.**

Export **STEP 7 Classic**, **TIA Portal**, **Siemens STARTER (SINAMICS)**, and **WinCC flexible 2008** projects read-only into a portable engineering library. Inspect **STL / LAD / FBD** *(or **AWL / KOP / FUP**)*, drive passports, HMI screens, and PDF schematics on any Windows laptop, compare versions semantically, search signals across the entire line, and prepare clean context for AI chats or MCP.

**🇬🇧 English** | **[🇷🇺 Русский (README_RU.md)](README_RU.md)**

[![Version](https://img.shields.io/badge/version-v0.6.4-007f73?style=flat-square)](docs/STATUS.md)
[![Languages](https://img.shields.io/badge/UI%20languages-EN%20%7C%20RU%20%7C%20DE%20%7C%20中文%20%7C%20ES-0b5a8a?style=flat-square)](#interface-languages)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-172c3c?style=flat-square)](#quick-start)
[![License: MIT](https://img.shields.io/badge/license-MIT-007f73?style=flat-square)](LICENSE)
[![Interactive Demo](https://img.shields.io/badge/Live%20Overview%20%26%20Roadmap-GitHub%20Pages-0b5a8a?style=flat-square)](https://huliosnados.github.io/FactoryExporter/en.html)

</div>

---

## Why Factory Exporter?

If you work with industrial automation, you know the pain:
- You only need to check one motor interlock rung, a SINAMICS ramp time (`p1120`), or which PLC tag a button on an MP 277 panel triggers — and you have to fire up an 80 GB virtual machine with STEP 7, TIA Portal, STARTER, or WinCC flexible.
- Comparing two backups from a commissioning shift means opening two heavy IDEs side by side.
- Handing line documentation to a colleague — or asking an AI assistant to trace a signal across PLC logic, drive parameters, HMI screens, and electrical PDFs — turns into hours of copy-pasting.

**Factory Exporter solves this cleanly and safely:**
1. Export once on the engineering workstation (strictly **offline & read-only** — original projects stay untouched, never connects to a live PLC).
2. Carry the verified **Project Pack / System Pack** (or portable ZIP) to **any Windows laptop** — no Siemens installation needed to browse, compare, search, or export for AI.

> **Interactive browser overview & roadmap:** Open **[Factory Exporter Live Presentation (EN / RU)](https://huliosnados.github.io/FactoryExporter/en.html)** (or open [`docs/en.html`](docs/en.html) locally in any browser — works offline from the docs folder).

---

## Interface Highlights

### STEP 7 Classic — Offline STL / LAD / FBD Diagram Viewer
Browse PLC programs, hardware racks, PROFINET/PROFIBUS networks, and symbol tables offline. Switch between **STL** (`AWL`), **LAD** (`KOP`), and **FBD** (`FUP`) in a continuous collapsible network stream with zoom, operand highlighting, and automatic CP1251/CP1252 comment decoding.

![STEP 7 Classic LAD/FBD Viewer](docs/screenshots/en/01_lad_fbd_viewer.png)

### Siemens STARTER — 1-Screen SINAMICS Drive Passport & Semantic Diff
View motor nameplate, power ratings, firmware, MLFB topology, BICO links, and changed parameters at a glance — then compare two saved RAW versions with **Semantic Diff** separating real setpoint changes (`p1120: 5.0 s → 8.0 s`) from factory metadata noise.

![SINAMICS Drive Passport](docs/screenshots/en/02_starter_drive_passport.png)

![Semantic Version Compare](docs/screenshots/en/04_version_compare_diff.png)

### WinCC flexible 2008 — Screens, Tags, Alarms & Decoded VBScript
Extract standalone `.hmi` or integrated `HmiEs` panels inside `.s7p` through an isolated read-only SQL Server copy — **without launching WinCC flexible**. Inspect visual screen layouts, PLC/internal tags, discrete & analog alarms, text lists, and readable VBScript.

![WinCC flexible 2008 HMI Screen](docs/screenshots/en/03_winccflex_hmi_screen.png)

### Portable ZIP Transfer with Color-Coded Conflict Review
Share selected projects, systems, RAW versions, and PDF revisions between laptops via verified SHA-256 ZIP archives. Every import entry is color-coded (**New Project**, **Same Project**, **Duplicate**, **Name Match**, **ID Conflict**) before anything is written to your library.

![ZIP Transfer Conflict Review](docs/screenshots/en/05_zip_transfer_conflicts.png)

---

## Interface Languages

Factory Exporter ships with **5 built-in UI languages** tailored to industrial automation engineers worldwide — automatically matching your Windows locale on first launch (with English as the international default) and switchable in one click from the sidebar or **Settings & Environment**:

- **English (`EN`)** — `STL / LAD / FBD`
- **Русский (`RU`)** — `AWL / LAD / FBD`
- **Deutsch (`DE`)** — Siemens DACH terminology (`AWL / KOP / FUP`)
- **中文 (简体) (`中文`)** — `STL / LAD / FBD`
- **Español (`ES`)** — `STL / LAD / FBD`

Translations live in plain UTF-8 JSON catalogs under [`desktop/factory_desktop/locales/`](desktop/factory_desktop/locales/), so community engineers can refine terminology or add new languages without Qt build tools.

---

## Supported Siemens Environments

| Environment | Export Source | Needed on Export PC | Needed on Viewing PC | What You Get Offline |
|---|---|---|---|---|
| **STEP 7 Classic** | `.s7p` | None with NativeReader by default. SIMATIC Manager for the optional COM engine. | **Nothing** (Windows only) | AWL/STL sources, vector **LAD/FBD** viewer, symbol tables, HW racks & modules, NetPro/PROFIBUS/PROFINET networks |
| **TIA Portal** | `.ap13`–`.ap18` | Compatible TIA Portal + Openness | **Nothing** (Windows only) | Fast **Compact** (~5.6× faster, −64% size) & **Full** profiles, PLC blocks & networks, DB/UDT, PLC/HMI tags, AutomationML HW, HMI screens, syntax-highlighted **VBScript**, text lists, `Full ↔ Compact` diff |
| **Siemens STARTER** | `.s7p` (integrated or standalone) | STARTER (32-bit COM) + PowerShell x86 | **Nothing** (Windows only) | 1-screen SINAMICS G120/S120 Drive Passports, MLFB topology, BICO links, DCC charts, semantic parameter diff |
| **WinCC flexible 2008** | `.hmi` (+ `*_log.ldf`) or `HmiEs` in `.s7p` | Local SQL Server *(SQL 2014 for MDF v611+v782)* — **no WinCC flex UI needed** | **Nothing** (Windows only) | Visual HMI screens & controls, PLC/internal tags, alarms, text lists, decoded VBScript, GUID-based diff |

> **Integrated `.s7p` projects:** A single `.s7p` containing PLC + SINAMICS drives + WinCC flexible panels can be exported in any combination of components. Each adapter produces its own verified **Project Pack**, linked automatically into a unified **System Pack** without duplicating files.

---

## How It Works (4 Steps)

```text
  [1. Pick Project]  ──▶  [2. Run Queue]  ──▶  [3. Verify RAW]  ──▶  [4. Browse Offline]
  .s7p / .ap* / .hmi      Read-only adapters    SHA-256 receipts       LAD/FBD, Passports,
  Auto-detects scope      & isolated copies     VERIFIED + COMPLETE    Diff, PDF, Search, AI/MCP
```

```text
                        ┌─▶ Project Pack (STEP 7 Classic RAW) ──┐
  DemoLine_01.s7p  ─────┼─▶ Project Pack (STARTER Drives RAW)  ─┼─▶  System Pack (+ PDF Schematics)
                        └─▶ Project Pack (WinCC flexible RAW)  ─┘    Unified tree & local FTS5 Search Index
```

---

## Quick Start

### Option 1: Portable Windows Build (No Python Required)
1. Download `FactoryExporter-v0.6.4-win64-portable.zip` (or the latest portable build) from [**GitHub Releases**](https://github.com/HuliosNados/FactoryExporter/releases).
2. Extract to any writable folder (e.g. `D:\Tools\FactoryExporter`).
3. Run `FactoryExporterNext\desktop\FactoryExporterDesktop\FactoryExporterDesktop.exe`.

To export STEP 7 Classic with NativeReader, add a folder containing a `.s7p` project, select the project, add it to the queue, and start the queue.

### Option 2: Run from Source (Windows 10/11, Python 3.12+)
```powershell
git clone https://github.com/HuliosNados/FactoryExporter.git
cd FactoryExporter
.\Start-FactoryExporter.ps1 -SetupVenv
```
Next launches only need:
```powershell
.\Start-FactoryExporter.ps1
```
*(Workspace, library folder, and exports are stored completely outside the source directory.)*

### Try It in 60 Seconds — Without Siemens Installed!
This repository includes a tiny (`~34 KB`), 100% synthetic demo archive: [`samples/DemoLine_01_PortablePack.zip`](samples/DemoLine_01_PortablePack.zip) (reproducible via `python -B tools/build_demo_pack.py`).

1. Open **Factory Exporter** → select a library folder when prompted.
2. Go to **Transfer (ZIP)** → **Import** → click **Open Archive…**.
3. Choose **`samples/DemoLine_01_PortablePack.zip`** → review the color-coded cards → **Next · Review Plan** → **Import**.
4. Immediately explore in **Project Library**:
   - **`DemoLine_01_PLC`** → open `FC10` / `FB20` / `OB1` and switch **STL / LAD / FBD**; inspect the S7-300 hardware rack & PROFINET network.
   - **`DemoLine_01_Drive_G120C`** → open the **SINAMICS G120C** Drive Passport, then select both versions (`2026-12-10` and `2026-12-20`) and click **Compare Two Versions** to see the semantic diff (`p1120: 5.0 s → 8.0 s`).
   - **`DemoLine_01_HMI_MP277`** → inspect the visual `01_Main_Conveyor` HMI screen, tags, alarms, text list, and VBScript.
   - **`DemoLine_01_Circuit.pdf`** → open the searchable 2-page PDF schematic.
   - **Search Index** → build a snapshot and search **`Motor_M1`** across PLC, Drive, HMI, and PDF — or export a ready-to-paste **AI Knowledge Pack**!

---

## Search Index, AI Knowledge Pack & MCP Server

- **Local Search Index (SQLite FTS5):** Select exact RAW versions and PDF revisions to index offline. Search any tag, symbol, parameter (`p1120`), alarm, or schematic reference and jump straight to the source object.
- **AI Knowledge Pack:** Export a clean, quota-checked Markdown bundle (split by sections like `01_HARDWARE_DRIVES`, `03_PLC_LOGIC`, `05b_STARTER_DRIVES`, `07_HMI_SCREENS_SCRIPTS` — or a single compact file) ready to upload into your preferred AI chat. You control what leaves your machine.
- **Read-Only MCP Server:** Connect compatible AI clients directly to an active local index snapshot via Model Context Protocol (`coordinator/mcp_server.py`) with strict source attribution and zero write access to your library.

- **Cross-System Signal Trace (v0.6.2):** Open the **Signal Trace** tab in a System Pack (or click **Signals** in a Project Pack / **Trace signal** inside RAW preview) and enter an address, symbol, HMI tag, or drive parameter such as `I0.0`, `DB120.DBX1.0`, or `p840`. Follow verified links across PDF schematics, hardware, PLC logic, HMI objects, and SINAMICS drives with data-coverage diagnostics, literal PDF hit highlighting, and separate manual review for name-only matches. Use **RAW versions** to pick snapshots for the trace view without altering primary library versions. MCP clients can invoke `trace_signal` against a verified index snapshot.

---

## Safety & FAQ

<details>
<summary><b>Does Factory Exporter connect to live PLCs or modify original Siemens projects?</b></summary>

**No.** Factory Exporter reads saved project files strictly offline. It never executes `Save`, `Compile`, or `Download`, and never talks to a live controller. STARTER and WinCC flexible adapters operate on isolated temporary copies while verifying source SHA-256 hashes before and after export.
</details>

<details>
<summary><b>Can I open or view a Siemens .s7p, TIA Portal (.ap13–.ap18), or WinCC flexible (.hmi) project without Siemens software installed?</b></summary>

**Yes — once exported.** You run a read-only export once on a workstation with the matching Siemens tool (or local SQL Server for WinCC flexible 2008 — WinCC flexible itself never needs to be launched). After that, the resulting **Project Pack / System Pack** (or portable ZIP) opens on **any Windows 10/11 PC with zero Siemens software installed**, including offline **STL / LAD / FBD** (`AWL / KOP / FUP`) diagrams, **SINAMICS G120/S120** drive passports, **WinCC flexible** screens/tags/VBScript, PDF schematics, semantic version diff, and cross-system **Signal Trace**.
</details>

<details>
<summary><b>How do I know whether an export is intact and complete?</b></summary>

Integrity and completeness are tracked separately. Every exported file is hashed with **SHA-256** (`VERIFIED` confirms files were not altered or corrupted). Parsing coverage is reported explicitly as **`COMPLETE`** or **`PARTIAL`** with itemized `parse_errors` — missing entries in a `PARTIAL` export are clearly marked as *unobserved* rather than falsely reported as deleted during version comparison.
</details>

<details>
<summary><b>Can I build a standalone portable EXE myself?</b></summary>

Yes. See [`docs/PORTABILITY_RU.md`](docs/PORTABILITY_RU.md) and [`docs/GITHUB_RELEASE_GUIDE_RU.md`](docs/GITHUB_RELEASE_GUIDE_RU.md) for `tools/build_tia_direct_worker.py` and `tools/build_portable_windows.py`.
</details>

---

## Documentation

- [Russian README (`README_RU.md`)](README_RU.md)
- [Interactive HTML Overview & Roadmap (`docs/en.html`)](docs/en.html) · [Live on GitHub Pages (EN / RU)](https://huliosnados.github.io/FactoryExporter/en.html)
- [Portability & Environment Setup (`docs/PORTABILITY_RU.md`)](docs/PORTABILITY_RU.md)
- [WinCC flexible 2008 Technical Guide (`docs/WINCC_FLEXIBLE_RU.md`)](docs/WINCC_FLEXIBLE_RU.md)
- [Architecture (`desktop/docs/ARCHITECTURE.md`)](desktop/docs/ARCHITECTURE.md)
- [Project Status (`docs/STATUS.md`)](docs/STATUS.md) & [UI Changelog (`docs/UI_CHANGELOG.md`)](docs/UI_CHANGELOG.md)
- [Development Roadmap: Backups, Auto-Index, PLC Diagnostics & MCP (`docs/BACKUPS_LIVE_MCP_ROADMAP_RU.md`)](docs/BACKUPS_LIVE_MCP_ROADMAP_RU.md)
- [Contributing (`CONTRIBUTING.md`)](CONTRIBUTING.md)

---

## Disclaimer & License

**Disclaimer:** Factory Exporter is an independent open-source tool and is **not affiliated with, endorsed by, or connected with Siemens AG**. `Siemens`, `SIMATIC`, `STEP 7`, `TIA Portal`, `SINAMICS`, `STARTER`, and `WinCC` are trademarks of Siemens AG. See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) for third-party library notices (including PySide6 / LGPL-3.0).

Licensed under the **[MIT License](LICENSE)** — free for personal and industrial use.
