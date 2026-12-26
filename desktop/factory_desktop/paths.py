"""Application-owned paths shared by source and portable Windows builds."""
import os,sys
from pathlib import Path

def application_root(executable=None,*,frozen=None):
    is_frozen=bool(getattr(sys,'frozen',False)) if frozen is None else frozen
    if is_frozen:return Path(executable or sys.executable).absolute().parent.parent
    return Path(__file__).resolve().parent.parent

APPLICATION_ROOT=application_root()


def default_workspace():
    """Choose writable user state independently of the read-only installation."""
    explicit=os.environ.get('FACTORY_WORKSPACE')
    if explicit:return Path(explicit).expanduser().resolve()
    base=Path(os.environ['LOCALAPPDATA']) if os.environ.get('LOCALAPPDATA') else Path.home()/'.local/share'
    return base/'FactoryExporter/Workspace'
