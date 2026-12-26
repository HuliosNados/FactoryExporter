# Third-Party Notices & Trademark Disclaimer

## Trademark & Safety Disclaimer

**Factory Exporter** is an independent open-source project. It is **not affiliated with, endorsed by, sponsored by, or officially connected with Siemens AG** or any of its subsidiaries.

`Siemens`, `SIMATIC`, `STEP 7`, `TIA Portal`, `SINAMICS`, `STARTER`, `WinCC`, `WinCC flexible`, `PROFINET`, and `PROFIBUS` are registered trademarks or trademarks of **Siemens AG**. All other product names and trademarks belong to their respective owners and are used strictly for descriptive compatibility purposes.

Factory Exporter performs **offline, read-only** exports of saved engineering projects. It does **not** connect to live PLCs, does **not** download/compile/save engineering projects, and does **not** bypass Siemens licensing or Windows/Openness security permissions. Exporting requires a validly licensed local installation of the corresponding engineering tool (or local SQL Server for WinCC flexible 2008), while browsing previously exported RAW packages works on any Windows PC without Siemens software installed.

---

## Third-Party Software Components

Factory Exporter uses the following open-source libraries (installed separately via `desktop/requirements.txt` or bundled in portable releases):

| Component | License | Purpose | Project / Reference |
|---|---|---|---|
| **Python** | PSF License 2.0 | Application runtime & stdlib (`sqlite3`, `xml`, `zipfile`) | https://www.python.org/ |
| **PySide6 / Qt for Python** | LGPL-3.0-only (Qt dual-licensed) | Native desktop UI (`QtWidgets`, `QtGui`, `QtSvg`) | https://doc.qt.io/qtforpython-6/ |
| **psutil** | BSD-3-Clause | Read-only system RAM & process telemetry | https://github.com/giampaolo/psutil |
| **pypdfium2** & **PDFium** | Apache-2.0 / BSD-3-Clause | Local PDF schematic rendering & text extraction | https://github.com/pypdfium2-team/pypdfium2 |
| **PyInstaller** *(build-time only)* | GPL-2.0-or-later with Bootloader Exception | Optional Windows portable distribution packaging | https://pyinstaller.org/ |

### LGPL-3.0 Notice for PySide6 / Qt

Factory Exporter dynamically links against Qt / PySide6 libraries without modifying Qt source code. Users are free to replace or relink the PySide6 / Qt runtime libraries in source checkouts (`pip install`) or portable Windows distributions (`_internal/PySide6`) in accordance with the GNU Lesser General Public License v3.0 (https://www.gnu.org/licenses/lgpl-3.0.html).
