"""Siemens STARTER (32-bit COM) environment discovery, pinning and readiness checks.

Follows the project's strict separation between passive read-only inspection
(``starter_registration``, ``probe_starter_status``, ``validate_starter_environment``)
and explicit user-triggered COM verification (``prepare_starter_readiness``).
Passive checks never launch Siemens processes or instantiate COM objects.
"""
import hashlib
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .files import atomic_json, canonical, digest, no_links, read_json, within
from .native_context import machine_fingerprint

STARTER_READINESS_SCHEMA = 'factory-starter-readiness-v1'
STARTER_READINESS_PATH = 'config/starter/readiness.json'
STARTER_PROGID = 'Simotion.Application'
# PyInstaller gives this module a path under _internal/coordinator and
# collects the pinned Python sources and native scripts under the same root.
PACKAGE_ROOT = Path(__file__).resolve().parents[1]

# Every bridge file affecting STARTER environment checks or export output is
# included in the readiness fingerprint so code changes require a fresh check.
STARTER_BRIDGE_FILES = (
    'native/starter/TestStarterEnvironment.ps1',
    'native/starter/ExportStarterProject.ps1',
    'coordinator/starter_catalog.py',
    'coordinator/starter_readiness.py',
    'coordinator/starter_export.py',
    'coordinator/adapters/starter.py',
)

# Process names observed when Simotion.Application (U7WSCOAX.DLL) runs on Windows.
STARTER_PROCESS_NAMES = frozenset({
    'u7wdrfax.exe',
    'u7bt04ax.exe',
    's7elonls64.exe',
    's7tgtopx.exe',
    's7otbxdx.exe',
})


def powershell_x86():
    """Return the 32-bit SysWOW64 Windows PowerShell path required by U7WSCOAX.DLL."""
    if os.name != 'nt':
        raise RuntimeError('STARTER_WINDOWS_REQUIRED')
    exe = Path(os.environ['SystemRoot']) / 'SysWOW64/WindowsPowerShell/v1.0/powershell.exe'
    if not exe.is_file():
        raise RuntimeError('STARTER_POWERSHELL_X86_MISSING')
    return exe


def starter_bridge_pin(package_root=None):
    """Compute a deterministic SHA-256 fingerprint over all STARTER bridge files."""
    root = Path(package_root) if package_root is not None else PACKAGE_ROOT
    missing = [rel for rel in STARTER_BRIDGE_FILES if not (root / rel).is_file()]
    if missing:
        raise ValueError('STARTER_BRIDGE_RESOURCE_MISSING: ' + ', '.join(missing))
    payload = {rel: digest(root / rel) for rel in STARTER_BRIDGE_FILES}
    return hashlib.sha256(canonical(payload)).hexdigest()


def starter_registration():
    """Read 32-bit Windows COM registration for ``Simotion.Application`` read-only.

    Returns
    -------
    dict
        Confirmed registration metadata containing ``progid``, ``clsid``,
        ``dll_path``, ``dll_sha256``, ``exe_path`` (optional), and ``powershell_x86``.

    Raises
    ------
    ValueError | RuntimeError
        On non-Windows hosts or when STARTER 32-bit COM registration / DLL is absent.
    """
    if os.name != 'nt':
        raise RuntimeError('STARTER_WINDOWS_REQUIRED')
    import winreg

    flags = winreg.KEY_READ | winreg.KEY_WOW64_32KEY
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf'{STARTER_PROGID}\CLSID', 0, flags) as key:
            clsid = str(winreg.QueryValueEx(key, '')[0]).strip()
    except OSError as error:
        raise ValueError('STARTER_COM_NOT_REGISTERED') from error
    if not clsid:
        raise ValueError('STARTER_COM_NOT_REGISTERED')

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf'CLSID\{clsid}\InprocServer32', 0, flags) as key:
            raw_dll = str(winreg.QueryValueEx(key, '')[0]).strip().strip('"')
    except OSError as error:
        raise ValueError('STARTER_INPROC_DLL_NOT_REGISTERED') from error

    dll_path = no_links(Path(raw_dll))
    if not dll_path.is_file():
        raise ValueError('STARTER_COM_DLL_MISSING: ' + str(dll_path))

    starter_exe = dll_path.parent / 'u7wdrfax.exe'
    ps_x86 = powershell_x86()
    return {
        'progid': STARTER_PROGID,
        'clsid': clsid,
        'dll_path': str(dll_path),
        'dll_sha256': digest(dll_path),
        'exe_path': str(starter_exe) if starter_exe.is_file() else '',
        'powershell_x86': str(ps_x86),
    }


def starter_processes(snapshot):
    """Return STARTER / STEP 7 processes from a successful OS observation.

    Missing or malformed enumeration raises ValueError so it cannot count as
    an observation of an empty process list during cleanup.
    """
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('processes'), list):
        raise ValueError('STARTER_PROCESS_INSPECTION_UNAVAILABLE')
    rows = []
    for row in snapshot['processes']:
        if (not isinstance(row, dict) or type(row.get('ProcessId')) is not int
                or not isinstance(row.get('Name'), str)
                or not isinstance(row.get('ExecutablePath'), (str, type(None)))
                or not isinstance(row.get('CreationDate'), (str, type(None)))):
            raise ValueError('STARTER_PROCESS_INSPECTION_UNAVAILABLE')
        name = (row.get('Name') or '').lower()
        exe = (row.get('ExecutablePath') or '').replace('\\', '/').lower()
        if name in STARTER_PROCESS_NAMES or '/siemens/' in exe or '/simatic/' in exe:
            rows.append({
                key: row.get(key)
                for key in ('ProcessId', 'ParentProcessId', 'Name', 'ExecutablePath', 'CreationDate')
            })
    return {'processes': rows}


def registered_starter_dcom_server(registration):
    """Return the allowed DCOM executable beside the registered DLL in S7BIN.

    An absent DLL or one outside S7BIN grants no exception. The path is stored
    in the attempt's baseline for the same comparison during later review.
    """
    dll_path = (registration or {}).get('dll_path')
    if dll_path:
        directory = Path(dll_path).resolve().parent
        if directory.name.casefold() == 's7bin':
            return str(directory / 'u7bt04ax.exe')
    return ''


def starter_cleanup_processes(before, after):
    """Return (blocking, nonblocking) Siemens rows added since the baseline.

    Both inputs are filtered snapshots. PID and creation time distinguish a
    reused PID from a baseline process. A missing creation time cannot prove
    identity. A live STARTER editor always blocks since COM can reuse it.
    Only the exact registered S7BIN DCOM server is exempt among new processes.
    """
    known = {(row['ProcessId'], row['CreationDate'], row['Name'].casefold())
             for row in before['processes'] if row.get('CreationDate')}
    registered = Path(before.get('registered_dcom_server') or '')
    blocking, nonblocking = [], []
    for row in after['processes']:
        name = row['Name'].casefold()
        if name != 'u7wdrfax.exe' and (row['ProcessId'], row.get('CreationDate'), name) in known:
            continue
        executable = row.get('ExecutablePath')
        # Compare the resolved executable, never grant an exception by name alone.
        if (registered.is_absolute() and registered.parent.name.casefold() == 's7bin'
                and registered.name.casefold() == 'u7bt04ax.exe'
                and name == 'u7bt04ax.exe' and executable
                and Path(executable).is_absolute()
                and str(Path(executable).resolve()).casefold() == str(registered).casefold()):
            nonblocking.append(row)
        else:
            blocking.append(row)
    return blocking, nonblocking


def load_starter_readiness(workspace):
    """Read the saved STARTER readiness snapshot, or raise ``FileNotFoundError``."""
    return read_json(within(Path(workspace), STARTER_READINESS_PATH), 2 * 1024 * 1024)


def validate_starter_environment(workspace, profile=None, *, reg=None, fingerprint=None, package_root=None):
    """Verify saved STARTER readiness against current machine, COM DLL and bridge pin.

    Does not launch STARTER or any COM server; raises coded ``ValueError``
    when an explicit re-check is required.
    """
    root = Path(workspace)
    if profile is None:
        try:
            profile = load_starter_readiness(root)
        except FileNotFoundError as error:
            raise ValueError('STARTER_ENVIRONMENT_CHECK_REQUIRED') from error
    if not isinstance(profile, dict) or profile.get('schema') != STARTER_READINESS_SCHEMA:
        raise ValueError('STARTER_READINESS_SCHEMA')
    if profile.get('com_smoke_ok') is not True:
        raise ValueError('STARTER_ENVIRONMENT_CHECK_REQUIRED')

    current_reg = reg if reg is not None else starter_registration()
    saved_reg = profile.get('registration') or {}
    for field in ('progid', 'clsid', 'dll_path', 'dll_sha256'):
        if saved_reg.get(field) != current_reg.get(field):
            raise ValueError('STARTER_REGISTRATION_CHANGED')

    current_fp = fingerprint if fingerprint is not None else machine_fingerprint()
    if profile.get('machine_fingerprint') != current_fp:
        raise ValueError('STARTER_MACHINE_CHANGED')

    if profile.get('bridge_pin') != starter_bridge_pin(package_root):
        raise ValueError('STARTER_BRIDGE_CHANGED')

    return profile


def probe_starter_status(workspace, *, package_root=None):
    """Return read-only STARTER capability status for ``environment.probe_environment``.

    Never starts Siemens STARTER or creates COM objects.
    """
    status = {
        'available': False,
        'static_ready': False,
        'version': '',
        'reasons': [],
        'registration': None,
    }
    if os.name != 'nt':
        status['reasons'].append('Для выгрузки STARTER нужна Windows с установленным Siemens STARTER (32-bit COM)')
        return status
    try:
        reg = starter_registration()
        status['registration'] = reg
        status['available'] = True
    except (OSError, ValueError, RuntimeError) as error:
        status['reasons'].append('Не установлен Siemens STARTER или не зарегистрирован 32-bit COM: ' + str(error))
        return status
    try:
        profile = validate_starter_environment(workspace, reg=reg, package_root=package_root)
        status['static_ready'] = True
        status['version'] = str(profile.get('starter_version') or '')
        status['checked_utc'] = profile.get('checked_utc') or ''
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        code = str(error)
        friendly = {
            'STARTER_ENVIRONMENT_CHECK_REQUIRED': 'Нажмите «Проверить среду STARTER» в разделе «Настройки и среда»',
            'STARTER_REGISTRATION_CHANGED': 'Изменилась регистрация COM STARTER. Нажмите «Проверить среду STARTER».',
            'STARTER_MACHINE_CHANGED': 'Профиль STARTER создан на другой машине. Нажмите «Проверить среду STARTER».',
            'STARTER_BRIDGE_CHANGED': 'Обновился модуль выгрузки STARTER. Нажмите «Проверить среду STARTER».',
        }.get(code, code)
        status['reasons'].append(friendly)
    return status


def prepare_starter_readiness(workspace, *, timeout=35, package_root=None):
    """Run an explicit 32-bit x86 COM smoke check and persist ``config/starter/readiness.json``.

    Called ONLY on an explicit user action («Проверить среду STARTER» or CLI
    ``check-starter``). Never opens any user engineering project.
    """
    if os.name != 'nt':
        raise RuntimeError('STARTER_WINDOWS_REQUIRED')
    root = Path(workspace)
    pkg = Path(package_root) if package_root is not None else PACKAGE_ROOT
    reg = starter_registration()
    pin = starter_bridge_pin(pkg)
    script = pkg / 'native/starter/TestStarterEnvironment.ps1'
    if not script.is_file():
        raise ValueError('STARTER_BRIDGE_RESOURCE_MISSING')

    work_dir = within(root, 'work/starter/checks')
    work_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work_dir, prefix='check_') as tmp:
        result_file = Path(tmp) / 'result.json'
        command = [
            reg['powershell_x86'],
            '-NoProfile',
            '-NonInteractive',
            '-ExecutionPolicy', 'Bypass',
            '-File', str(script),
            '-ResultPath', str(result_file),
        ]
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if not result_file.is_file():
            detail = (completed.stderr or completed.stdout or '').strip()[:300]
            raise RuntimeError(f'STARTER_SMOKE_NO_RESULT (exit={completed.returncode}): {detail}')
        probe = read_json(result_file, 1024 * 1024)
        if not probe.get('ok'):
            raise RuntimeError('STARTER_COM_SMOKE_FAILED: ' + str(probe.get('error') or 'unknown error'))

    profile = {
        'schema': STARTER_READINESS_SCHEMA,
        'checked_utc': datetime.now(timezone.utc).isoformat(),
        'machine_fingerprint': machine_fingerprint(),
        'bridge_pin': pin,
        'registration': reg,
        'com_smoke_ok': True,
        'starter_version': str(probe.get('version') or ''),
        'install_path': str(probe.get('install_path') or ''),
    }
    atomic_json(within(root, STARTER_READINESS_PATH), profile)
    return profile
