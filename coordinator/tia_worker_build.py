"""Reusable builder for the versioned direct TIA Openness worker (protocol 2).

Compiles ``TiaWorker.exe`` from the versioned C# sources under
``native/KT4_BULK_FIRST_0.2_CONTINUATION/src/`` using the built-in 64-bit
Windows .NET Framework compiler (``csc.exe``). Binaries are never written into
the Git checkout by runtime callers: auto-builds target a content-keyed
directory inside the user's writable workspace
(``<workspace>/OpennessWorkers/Built_<key[:16]>/``) with thread + file locking
and atomic publication of ``TiaWorker.exe`` followed by ``BUILD.json``.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from .files import atomic_json, canonical, digest, no_links, read_json, within
from .native_context import PACKAGE
from .tia_xml_attempts import instrument_worker

SCHEMA = 'factory-tia-direct-worker-v1'
PROTOCOL_VERSION = 2
CAPABILITIES = ('workspace_paths', 'project_only')
WORKER_SUBDIR = 'native/KT4_BULK_FIRST_0.2_CONTINUATION/src'
WORKER_SOURCES = ('TiaWorker.cs', 'BulkFirst.cs', 'LegacyV13Acceptance.cs')

_BUILD_THREAD_LOCK = threading.Lock()


def find_csc_compiler() -> Path:
    """Locate the built-in 64-bit Windows .NET Framework 4.x C# compiler."""
    if os.name != 'nt':
        raise ValueError('TIA_WORKER_COMPILER_MISSING: Windows .NET Framework 64-bit csc.exe required')
    windir = os.environ.get('WINDIR') or os.environ.get('SystemRoot') or ''
    if not windir:
        raise ValueError('TIA_WORKER_COMPILER_MISSING: WINDIR environment variable is not set')
    compiler = Path(windir) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    if not compiler.is_file():
        raise ValueError('TIA_WORKER_COMPILER_MISSING: ' + str(compiler))
    return no_links(compiler)


def worker_source_files(package_root: Path | None = None) -> list[Path]:
    """Return the validated C# source paths in deterministic compile order."""
    root = no_links(package_root or PACKAGE)
    files = []
    for name in WORKER_SOURCES:
        path = within(root, f'{WORKER_SUBDIR}/{name}')
        if not path.is_file():
            raise ValueError('TIA_WORKER_SOURCES_MISSING: ' + name)
        files.append(path)
    return files


def worker_source_key(package_root: Path | None = None) -> tuple[str, dict[str, str], str, str]:
    """Compute a deterministic build cache key from C# sources + instrumentation.

    Returns ``(cache_key_hex, source_hashes, derived_source_sha256, derived_text)``.
    Any edit to the C# sources or ``instrument_worker`` changes ``cache_key_hex``.
    """
    sources = worker_source_files(package_root)
    source_hashes = {path.name: digest(path) for path in sources}
    derived_text = instrument_worker(sources[0].read_text(encoding='utf-8-sig'))
    # Write/hash with UTF-8 BOM to match the exact bytes passed to csc.exe.
    derived_sha256 = hashlib.sha256(derived_text.encode('utf-8-sig')).hexdigest()
    key_payload = {
        'schema': SCHEMA,
        'protocol_version': PROTOCOL_VERSION,
        'capabilities': list(CAPABILITIES),
        'source_files': source_hashes,
        'derived_source_sha256': derived_sha256,
    }
    cache_key = hashlib.sha256(canonical(key_payload)).hexdigest()
    return cache_key, source_hashes, derived_sha256, derived_text


def can_build_direct_worker(package_root: Path | None = None) -> tuple[bool, str]:
    """Read-only check whether source auto-build is available on this machine."""
    if getattr(sys, 'frozen', False):
        return False, 'TIA_WORKER_REBUILD_REQUIRED: packaged worker required in frozen build'
    if os.name != 'nt':
        return False, 'WINDOWS_REQUIRED_FOR_NATIVE_ACCEPTANCE'
    try:
        worker_source_files(package_root)
        find_csc_compiler()
    except (OSError, ValueError) as error:
        return False, str(error)
    return True, ''


def verify_built_worker(
    output_dir: Path,
    *,
    expected_source_files: dict[str, str] | None = None,
    expected_derived_sha256: str | None = None,
) -> dict:
    """Validate an existing ``BUILD.json`` + ``TiaWorker.exe`` pair strictly."""
    output = no_links(output_dir)
    metadata_path = within(output, 'BUILD.json')
    exe_path = within(output, 'TiaWorker.exe')
    build = read_json(metadata_path)
    if (build.get('schema') != SCHEMA
            or build.get('protocol_version') != PROTOCOL_VERSION
            or not isinstance(build.get('sha256'), str) or len(build['sha256']) != 64
            or any(c not in '0123456789abcdef' for c in build['sha256'])
            or type(build.get('bytes')) is not int or build['bytes'] <= 0):
        raise ValueError('TIA_V17_DIRECT_WORKER_MANIFEST')
    if expected_source_files is not None and build.get('source_files') != expected_source_files:
        raise ValueError('TIA_V17_DIRECT_WORKER_CHANGED')
    if expected_derived_sha256 is not None and build.get('derived_source_sha256') != expected_derived_sha256:
        raise ValueError('TIA_V17_DIRECT_WORKER_CHANGED')
    if not exe_path.is_file() or exe_path.stat().st_size != build['bytes'] or digest(exe_path) != build['sha256']:
        raise ValueError('TIA_V17_DIRECT_WORKER_CHANGED')
    return build


@contextmanager
def _build_file_lock(lock_path: Path, timeout_seconds: float = 120.0):
    """Serialize concurrent builds targeting the same output directory across processes."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout_seconds
    handle = open(lock_path, 'a+b')
    locked = False
    try:
        if os.name == 'nt':
            import msvcrt
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError('TIA_WORKER_BUILD_LOCK_TIMEOUT') from None
                    time.sleep(0.05)
        yield
    finally:
        if locked and os.name == 'nt':
            import msvcrt
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        handle.close()


def build_direct_worker(
    output_dir: Path | str,
    *,
    package_root: Path | None = None,
    allow_existing_valid: bool = False,
) -> dict:
    """Compile and atomically publish ``TiaWorker.exe`` + ``BUILD.json`` (protocol 2).

    Parameters
    ----------
    output_dir : Path or str
        Destination directory for ``TiaWorker.exe`` and ``BUILD.json``.
    package_root : Path, optional
        Application root containing ``native/KT4_BULK_FIRST_0.2_CONTINUATION/src``.
        Defaults to ``coordinator.native_context.PACKAGE``.
    allow_existing_valid : bool
        When True (runtime workspace cache), an already published and verified
        ``BUILD.json`` + ``TiaWorker.exe`` is reused without invoking ``csc.exe``;
        a tampered binary still raises ``TIA_V17_DIRECT_WORKER_CHANGED``.
        When False (explicit CLI build tool), existing files raise ``FileExistsError``.
    """
    output = no_links(output_dir)
    sources = worker_source_files(package_root)
    _, source_hashes, derived_sha256, derived_text = worker_source_key(package_root)

    # Fast path for verified workspace cache hits without even probing csc.exe.
    if allow_existing_valid and (output / 'BUILD.json').is_file():
        return verify_built_worker(
            output,
            expected_source_files=source_hashes,
            expected_derived_sha256=derived_sha256,
        )

    compiler = find_csc_compiler()
    output.parent.mkdir(parents=True, exist_ok=True)
    lock_path = output.parent / ('.' + output.name + '.build.lock')

    with _BUILD_THREAD_LOCK, _build_file_lock(lock_path):
        if allow_existing_valid and (output / 'BUILD.json').is_file():
            return verify_built_worker(
                output,
                expected_source_files=source_hashes,
                expected_derived_sha256=derived_sha256,
            )

        output.mkdir(parents=True, exist_ok=True)
        exe = within(output, 'TiaWorker.exe')
        metadata = within(output, 'BUILD.json')
        if not allow_existing_valid and (exe.exists() or metadata.exists()):
            raise FileExistsError('Build into a clean direct worker package')

        with tempfile.TemporaryDirectory(prefix='tia-worker-build-') as work:
            work_path = Path(work)
            derived = work_path / 'TiaWorker.cs'
            derived.write_bytes(derived_text.encode('utf-8-sig'))
            child = work_path / 'TiaWorker.exe'
            command = [
                str(compiler),
                '/nologo',
                '/target:exe',
                '/platform:x64',
                '/reference:System.Web.Extensions.dll',
                '/reference:System.Xml.Linq.dll',
                '/main:KT4TiaLab.TiaWorker',
                '/out:' + str(child),
                str(derived),
                *map(str, sources[1:]),
            ]
            kwargs = {'check': True, 'timeout': 90, 'capture_output': True, 'text': True}
            if os.name == 'nt':
                kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
            try:
                subprocess.run(command, **kwargs)
            except subprocess.CalledProcessError as error:
                detail = ((error.stdout or '') + '\n' + (error.stderr or '')).strip()[:512]
                raise RuntimeError('TIA_WORKER_BUILD_FAILED: ' + detail) from error

            artifact = child.read_bytes()
            exe_sha = hashlib.sha256(artifact).hexdigest()
            candidate = output / ('.TiaWorker-' + uuid.uuid4().hex + '.tmp')
            try:
                with candidate.open('xb') as stream:
                    stream.write(artifact)
                    stream.flush()
                    os.fsync(stream.fileno())
                if allow_existing_valid:
                    os.replace(candidate, exe)
                else:
                    os.link(candidate, exe)
            finally:
                candidate.unlink(missing_ok=True)

            build_doc = {
                'schema': SCHEMA,
                'sha256': exe_sha,
                'bytes': len(artifact),
                'protocol_version': PROTOCOL_VERSION,
                'capabilities': list(CAPABILITIES),
                'source_files': source_hashes,
                'derived_source_sha256': derived_sha256,
            }
            # Publish BUILD.json last so readers never observe metadata before exe exists.
            atomic_json(metadata, build_doc, immutable=True)
            return verify_built_worker(
                output,
                expected_source_files=source_hashes,
                expected_derived_sha256=derived_sha256,
            )
