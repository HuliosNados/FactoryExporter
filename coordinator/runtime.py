"""Use the packaged stdlib interpreter for legacy tools without global settings."""
import os,re,sys
from pathlib import Path

_PYTHONW_RE=re.compile(r'^pythonw((?:\d+(?:\.\d+)*)?)\.exe$',re.IGNORECASE)


def console_python(executable=None):
    """Prefer the console interpreter beside pythonw.exe for PowerShell/CLI gates."""
    python=Path(executable or sys.executable).absolute()
    match=_PYTHONW_RE.match(python.name)
    if match:
        sibling=python.with_name('python'+match.group(1)+'.exe')
        if sibling.is_file():return sibling
    return python


def ensure_console_private_python(environment=None):
    """Normalize FACTORY_PRIVATE_PYTHON away from pythonw.exe in-place."""
    env=os.environ if environment is None else environment
    current=env.get('FACTORY_PRIVATE_PYTHON','').strip()
    if current:
        resolved=console_python(current)
        if str(resolved)!=current:
            env['FACTORY_PRIVATE_PYTHON']=str(resolved)
        return resolved
    configure_runtime(environment=env)
    updated=env.get('FACTORY_PRIVATE_PYTHON','').strip()
    return Path(updated) if updated else None


def configure_workspace_temp(workspace,*,environment=None):
    """Keep temporary files in the workspace; legacy MAX_PATH is unqualified."""
    from .files import within
    env=os.environ if environment is None else environment
    root=Path(workspace).resolve()
    target=within(root,'work/tmp')
    if os.name=='nt' and len(str(target))>52:target=within(root,'t')
    target.mkdir(parents=True,exist_ok=True)
    if os.name=='nt':
        # The preserved PowerShell 5.1 validator uses MAX_PATH-limited .NET IO.
        # Use only this directory's existing alias. Resolving it can still
        # exceed a legacy tool's limit for deeply nested artifacts.
        import ctypes
        short_path=ctypes.WinDLL('kernel32',use_last_error=True).GetShortPathNameW
        short_path.argtypes=(ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_uint)
        short_path.restype=ctypes.c_uint
        buffer=ctypes.create_unicode_buffer(32768)
        length=short_path(str(target),buffer,len(buffer))
        if 0<length<len(buffer) and length<len(str(target)):
            candidate=Path(buffer.value)
            if candidate.resolve()==target:target=candidate
    env['TEMP']=str(target);env['TMP']=str(target)
    return target

def configure_runtime(*,executable=None,frozen=None,environment=None):
    env=os.environ if environment is None else environment
    env['PYTHONUTF8']='1';env['PYTHONDONTWRITEBYTECODE']='1'
    active=bool(getattr(sys,'frozen',False)) if frozen is None else frozen
    if not active:
        # A source checkout may be launched by an absolute venv interpreter
        # (including pythonw.exe) even when python.exe is absent from PATH.
        # PowerShell safety gates require a console subsystem executable so
        # stdout and $LASTEXITCODE are captured synchronously.
        python=console_python(executable)
        env['FACTORY_PRIVATE_PYTHON']=str(python)
        env['PATH']=str(python.parent)+os.pathsep+env.get('PATH','')
        return None
    python=Path(executable or sys.executable).absolute().parent/'runtime/python.exe'
    if not python.is_file():return None
    env['PATH']=str(python.parent)+os.pathsep+env.get('PATH','')
    env['FACTORY_PRIVATE_PYTHON']=str(python)
    return python
