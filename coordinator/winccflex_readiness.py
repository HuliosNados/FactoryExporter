"""Passive SCM discovery and explicitly requested local SQL smoke tests."""
import ctypes
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import uuid
from datetime import datetime, timezone

from .files import atomic_json, canonical, digest, read_json, within
from .native_context import machine_fingerprint
from .settings import load_settings

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SCHEMA = 'factory-winccflex-readiness-v1'
READINESS = 'config/winccflex/readiness.json'
BRIDGE = ('native/winccflex/ExportWinCCFlexProject.ps1', 'native/winccflex/TestWinCCFlexEnvironment.ps1',
          'coordinator/winccflex_blob.py', 'coordinator/winccflex_catalog.py',
          'coordinator/winccflex_readiness.py', 'coordinator/winccflex_export.py',
          'coordinator/adapters/winccflex.py', 'coordinator/classic_project_kind.py')


def winccflex_bridge_pin(package_root=None):
    root = Path(package_root or PACKAGE_ROOT)
    return hashlib.sha256(canonical({p: digest(root/p) for p in BRIDGE})).hexdigest()


def powershell():
    if os.name != 'nt' or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise RuntimeError('WINCCFLEX_WINDOWS_X64_REQUIRED')
    return Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'


def running_instances():
    """Only enumerate local Database Engine services. Never start a process or connect."""
    if os.name != 'nt':
        return []
    import winreg
    from ctypes import c_void_p, c_wchar_p, c_ulong, byref
    api = ctypes.WinDLL('advapi32', use_last_error=True)
    api.OpenSCManagerW.restype = api.OpenServiceW.restype = c_void_p
    api.OpenSCManagerW.argtypes = [c_wchar_p, c_wchar_p, c_ulong]
    api.OpenServiceW.argtypes = [c_void_p, c_wchar_p, c_ulong]
    api.QueryServiceStatus.argtypes = [c_void_p, c_void_p]
    api.CloseServiceHandle.argtypes = [c_void_p]
    manager = api.OpenSCManagerW(None, None, 1)
    if not manager:
        raise ctypes.WinError(ctypes.get_last_error())
    order = ['WINCCPLUSMIG2014', 'WINCCFLEXEXPRESS']
    instances = {*order, 'MSSQLSERVER'}
    found = []
    try:
        # Legacy Siemens instances may be registered only in the 32-bit view.
        sql_key = r'SOFTWARE\Microsoft\Microsoft SQL Server\Instance Names\SQL'
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sql_key, 0, winreg.KEY_READ | view) as key:
                    for i in range(winreg.QueryInfoKey(key)[1]):
                        instances.add(winreg.EnumValue(key, i)[0].upper())
            except (FileNotFoundError, PermissionError):
                continue
        for instance in instances:
            name = instance if instance == 'MSSQLSERVER' else 'MSSQL$' + instance
            handle = api.OpenServiceW(manager, name, 4)
            if handle:
                try:
                    status = (c_ulong * 7)()
                    if api.QueryServiceStatus(handle, byref(status)) and status[1] == 4:
                        found.append(instance)
                finally:
                    api.CloseServiceHandle(handle)
    finally:
        api.CloseServiceHandle(manager)
    return sorted(found, key=lambda x: (order.index(x) if x in order else 2, x))


def compatibility_issue(panels, major):
    for p in panels:
        version = p.get('sql_db_version')
        if not version:
            continue
        if not major or version not in (611, 655, 661, 706, 782):
            return 'Не подтверждена версия MDF или SQL Server'
        if version == 611 and major > 12:
            return 'SQL Server 2016+ не поддерживает MDF v611. Выберите SQL Server 2014.'
        if major < {611:9, 655:10, 661:10, 706:11, 782:12}[version]:
            return f'SQL 948. Версия SQL Server слишком стара для MDF v{version}.'
    return ''


def validate_winccflex_environment(workspace, *, package_root=None, instances=None):
    path = within(workspace, READINESS)
    if not path.is_file():
        raise ValueError('WINCCFLEX_ENVIRONMENT_CHECK_REQUIRED')
    profile = read_json(path)
    override = load_settings(workspace).winccflex_sql_instance
    if (profile.get('schema') != SCHEMA or profile.get('ok') is not True
            or profile.get('cleanup_proven') is not True or not isinstance(profile.get('major'), int)
            or profile.get('machine_fingerprint') != machine_fingerprint()
            or profile.get('bridge_pin') != winccflex_bridge_pin(package_root)
            or (override and override != profile.get('instance'))):
        raise ValueError('WINCCFLEX_ENVIRONMENT_CHECK_REQUIRED')
    if profile.get('instance') not in (running_instances() if instances is None else instances):
        raise ValueError('WINCCFLEX_NO_SQL_INSTANCE')
    return profile


def probe_winccflex_status(workspace, *, package_root=None):
    status = dict(available=False, static_ready=False, reasons=[], version='')
    try:
        instances = running_instances()
        status.update(available=bool(instances), instances=instances)
        if not instances:
            raise ValueError('WINCCFLEX_NO_SQL_INSTANCE')
        profile = validate_winccflex_environment(workspace, instances=instances, package_root=package_root)
        status.update(static_ready=True, major=profile['major'], instance=profile['instance'],
                      version=profile.get('version',''), checked_utc=profile.get('checked_utc',''))
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        status['reasons'].append('Проверьте среду WinCC flexible. ' + str(exc))
    return status


def check_instance(workspace, instance, *, review='', timeout=90, package_root=None):
    """Review is read-only. Retain the sandbox on missing proof, even on timeout."""
    check = within(workspace, 'work/winccflex/checks/' + uuid.uuid4().hex)
    check.mkdir(parents=True)
    cmd = [str(powershell()), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
           '-File', str(Path(package_root or PACKAGE_ROOT)/BRIDGE[1]), '-Instance', instance, '-Root', str(check)]
    if review:
        cmd.extend(['-Review', review, '-Work', str(within(workspace, 'work/winccflex/'+review))])
    done = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    if not (check/'result.json').is_file():
        raise RuntimeError('WINCCFLEX_CHECK_FAILED ' + done.stderr.decode('utf-8','replace')[:500])
    result = read_json(check/'result.json')
    if result.get('cleanup_proven') is True:
        shutil.rmtree(check)
    if not result.get('ok') or result.get('cleanup_proven') is not True or done.returncode:
        raise RuntimeError('WINCCFLEX_SQL_CHECK_FAILED ' + str(result.get('error')))
    return result


def prepare_winccflex_readiness(workspace, *, timeout=90, package_root=None):
    override = load_settings(workspace).winccflex_sql_instance
    instances = [i for i in running_instances() if not override or i == override]
    if not instances:
        raise ValueError('WINCCFLEX_NO_SQL_INSTANCE')
    pin = winccflex_bridge_pin(package_root)
    failures = []
    for instance in instances:
        try:
            profile = check_instance(workspace, instance, timeout=timeout, package_root=package_root)
        except RuntimeError as error:
            failures.append(instance + ' ' + str(error))
            continue
        profile.update(schema=SCHEMA, instance=instance, machine_fingerprint=machine_fingerprint(),
                       checked_utc=datetime.now(timezone.utc).isoformat(), bridge_pin=pin)
        atomic_json(within(workspace, READINESS), profile)
        return profile
    raise RuntimeError(' | '.join(failures))
