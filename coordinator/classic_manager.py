"""Open only a verified work copy with the documented STEP7 offline launcher."""
import os,subprocess
from pathlib import Path
from .files import within,no_links,read_json,atomic_json

def manager_command(workspace,copy_path,*,manager=None):
    root=Path(workspace).resolve();copy=no_links(copy_path).resolve()
    try:relative=copy.relative_to(root)
    except ValueError:raise ValueError('CLASSIC_MANAGER_COPY_REQUIRED')
    parts=relative.parts
    if len(parts)!=5 or parts[:2]!=('work','classic') or not parts[2].startswith('c') or parts[3]!='source_copy' or copy.suffix.lower()!='.s7p':
        raise ValueError('CLASSIC_MANAGER_COPY_REQUIRED')
    context=read_json(copy.parent.parent/'COPY.json',64*1024*1024)
    if Path(context['copy_path']).resolve()!=copy:raise ValueError('CLASSIC_MANAGER_COPY_CONTEXT')
    from .classic_context import verify_copy,registration
    verify_copy(copy.parent,context['source_manifest'])
    executable=no_links(manager or Path(registration()['dll_path']).parent/'S7tgtopx.exe').resolve()
    if not executable.is_file():raise ValueError('CLASSIC_MANAGER_EXECUTABLE_MISSING')
    return [str(executable),'/e',str(copy),'/off','/keep']

def open_working_copy(workspace,copy_path):
    command=manager_command(workspace,copy_path)
    child=subprocess.Popen(command,cwd=Path(command[0]).parent)
    return {'schema':'factory-classic-manager-open-v1','pid':child.pid,'command':command,
            'mode':'OFFLINE','copy_path':command[2],'persistent_manager_session_retained':True}
