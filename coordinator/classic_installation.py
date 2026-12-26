"""Initialize Classic readiness once for a portable Windows installation."""
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from coordinator.files import digest, read_json, within
from coordinator.lock import ExecutionLock


def installation_matches(workspace):
    """Reuse valid environment evidence across code edits; require installed resources."""
    from coordinator.classic_context import registration
    from coordinator.classic_legacy import ENGINE
    from coordinator.classic_legacy_overlay import verify_engine
    from coordinator.native_context import machine_fingerprint

    try:
        profile = read_json(within(workspace, 'config/classic/legacy_readiness.json'))
        if profile.get('schema') != 'factory-classic-legacy-readiness-v1':return False
        verify_engine()
        from .classic_readiness import validate_environment
        validate_environment(workspace,profile,registration(),machine_fingerprint(),legacy=True)
        return True
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        return False


def initialize_classic_installation(workspace):
    from coordinator.classic_legacy import _prepare_legacy_readiness

    settings = within(workspace, 'config/settings.json')
    if settings.exists() and read_json(settings).get('classic_enabled') is False:
        return False
    if installation_matches(workspace):
        return False
    with ExecutionLock(workspace):
        if installation_matches(workspace):
            return False
        with classic_short_temp(workspace):
            _prepare_legacy_readiness(workspace, lambda **details: None)
        return True


@contextmanager
def classic_short_temp(workspace=None):
    """Use a writable user scratch directory, without requiring system-root access."""
    if os.name != 'nt':
        raise RuntimeError('CLASSIC_WINDOWS_REQUIRED')
    import tempfile
    candidates=[]
    if workspace is not None:
        from .settings import load_settings
        scratch=load_settings(workspace).scratch_root
        if scratch is not None:candidates.append(scratch)
    if os.environ.get('LOCALAPPDATA'):
        candidates.append(Path(os.environ['LOCALAPPDATA'])/'FactoryExporter/Temp')
    candidates.append(tempfile.gettempdir())
    for directory in filter(None, candidates):
        try:
            Path(directory).mkdir(parents=True,exist_ok=True)
            temporary = TemporaryDirectory(prefix='fe-', dir=directory)
            break
        except OSError:
            continue
    else:
        raise OSError('CLASSIC_SHORT_TEMP_DIRECTORY_UNAVAILABLE')
    original = {name: os.environ.get(name) for name in ('TEMP', 'TMP')}
    with temporary as scratch:
        try:
            os.environ.update(TEMP=scratch, TMP=scratch)
            yield
        finally:
            for name, value in original.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
