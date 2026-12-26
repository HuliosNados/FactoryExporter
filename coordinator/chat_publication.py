"""Verify and publish Chat files with library-scoped ownership and rollback."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Any

from .files import atomic_json, digest, read_json, source_path, within
from .lock import Busy, ExecutionLock
from .pack_catalog import Catalog, CatalogError


_REGISTRY_SCHEMA = 'factory-chat-exports-v1'


class _DestinationConflict(FileExistsError):
    """The requested path or a planned filename is occupied by someone else."""


class _RollbackFailed(CatalogError):
    """The scratch directory contains files that still need to be restored."""


def _read_registry(path: Path, library_id: str, chat_root: Path) -> dict[Path, dict[str, Any]]:
    """Load destination records for this library, resolving Chat-relative names.

    A missing registry has no owners. A malformed or foreign registry fails
    closed with CatalogError before any package is touched.
    """
    try:
        registry = read_json(path, limit=64 * 1024 * 1024)
        if registry['schema'] != _REGISTRY_SCHEMA or registry['library_id'] != library_id:
            raise ValueError('schema or library mismatch')
        exports = registry['exports']
        if not isinstance(exports, list):
            raise ValueError('expected a list of export records')
        records = {}
        for entry in exports:
            destination = Path(entry['destination'])
            if not destination.is_absolute():
                if destination.anchor or not destination.parts or '..' in destination.parts:
                    raise ValueError('invalid Chat-relative destination')
                destination = chat_root / destination
            if destination in records or not isinstance(entry['files'], list):
                raise ValueError('invalid or duplicate destination record')
            for record in entry['files']:
                if not isinstance(record['file'], str):
                    raise ValueError('invalid file record')
            records[destination] = entry
        return records
    except FileNotFoundError:
        return {}
    except (ValueError, KeyError, TypeError) as error:
        raise CatalogError(f'AI_PACK_REGISTRY_INVALID: {path} ({error})') from error


def _matches(path: Path, record: dict[str, Any]) -> bool:
    """Check a regular file's exact size and SHA-256 without following links.

    Missing files, links and edited files convey no ownership. Read errors
    propagate so that an inaccessible file cannot be treated as replaceable.
    """
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return (
        stat.S_ISREG(info.st_mode)
        and not (getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        and info.st_size == record.get('bytes')
        and digest(path) == record.get('sha256')
    )


def _preserved_entries(
    folder: Path,
    record: dict[str, Any],
    scope: tuple[str, str],
    filenames: set[str],
    overwrite: bool,
) -> list[str]:
    """Return entries to carry into the new package, or reject an unsafe target.

    For the owning scope, only unchanged files in the prior record are
    replaceable. Unknown or edited entries conflicting with planned names,
    other scopes' folders and unregistered nonempty folders raise FileExistsError.
    """
    owner = (record.get('scope_kind'), record.get('scope_id'))
    if record and owner != scope:
        raise _DestinationConflict(f'AI_PACK_DEST_CONFLICT: folder belongs to another export: {folder}')
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return []
    if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise _DestinationConflict(f'AI_PACK_DEST_CONFLICT: expected a regular folder: {folder}')
    entries = list(folder.iterdir())
    if entries and not record:
        raise _DestinationConflict(f'AI_PACK_DEST_CONFLICT: nonempty folder has no export owner: {folder}')
    if entries and not overwrite:
        raise FileExistsError(f'AI_PACK_DEST_NOT_EMPTY: {folder} (pass overwrite=True to replace managed files)')

    owned = {item['file'].casefold(): item for item in record.get('files', ())}
    preserved = []
    for entry in entries:
        key = entry.name.casefold()
        if key in owned and _matches(entry, owned[key]):
            continue
        if key in filenames:
            raise _DestinationConflict(f'AI_PACK_DEST_CONFLICT: file would be overwritten: {entry}')
        preserved.append(entry.name)
    return preserved


def _choose_destination(
    preferred: Path,
    records: dict[Path, dict[str, Any]],
    scope: tuple[str, str],
    filenames: set[str],
    overwrite: bool,
    use_default: bool,
) -> Path:
    """Choose a safe folder for the planned filenames using the current registry.

    Explicit destinations propagate conflicts. Defaults prefer the scope's
    last folder for this name, then try the bare name and stable suffixed names.
    The overwrite flag still governs a nonempty folder of the owning scope.
    """
    if not use_default:
        _preserved_entries(preferred, records.get(preferred, {}), scope, filenames, overwrite)
        return preferred

    def candidates():
        for path, entry in reversed(records.items()):
            if (path.parent == preferred.parent and entry.get('default_name') == preferred.name
                    and (entry.get('scope_kind'), entry.get('scope_id')) == scope):
                yield path
        yield preferred
        suffix = hashlib.sha256(':'.join(scope).encode()).hexdigest()[:10]
        yield preferred.with_name(f'{preferred.name}_{suffix}')
        number = 2
        while True:
            yield preferred.with_name(f'{preferred.name}_{suffix}-{number}')
            number += 1

    for candidate in candidates():
        try:
            _preserved_entries(candidate, records.get(candidate, {}), scope, filenames, overwrite)
        except _DestinationConflict:
            continue
        else:
            return candidate


def _install(
    dest: Path,
    staged: Path,
    backup: Path,
    prior: dict[str, Any],
    scope: tuple[str, str],
    filenames: set[str],
    overwrite: bool,
    registry_path: Path,
    registry: dict[str, Any],
) -> None:
    """Install verified files and commit ownership, with the old folder as backup.

    Move user entries intact before installing by directory rename. Recheck
    ownership against the detached folder in case it changed during staging.
    On failure undo the moves. A failed rollback keeps both trees for recovery.
    """
    moved = []
    had_destination = installed = False
    try:
        try:
            dest.rename(backup)
        except FileNotFoundError:
            pass
        else:
            had_destination = True
            for name in _preserved_entries(backup, prior, scope, filenames, overwrite):
                (backup / name).rename(staged / name)
                moved.append(name)
        staged.rename(dest)
        installed = True
        atomic_json(registry_path, registry)
    except BaseException:
        try:
            if installed:
                dest.rename(staged)
            for name in reversed(moved):
                (staged / name).rename(backup / name)
            if had_destination:
                backup.rename(dest)
        except BaseException as error:
            raise _RollbackFailed(f'AI_PACK_ROLLBACK_FAILED: recovery files in {backup.parent}: {error}') from error
        raise


def _stage_files(folder: Path, sources: dict[str, bytes | Path], files: list[dict[str, Any]]) -> None:
    """Write all planned sources and verify the completed folder against metadata.

    The folder must be a new private staging directory. Names are flat and
    unique under case folding. Any write, size or digest failure propagates
    before the destination is touched. The caller owns staging cleanup.
    """
    names = {record['file'] for record in files}
    if names != sources.keys() or len({name.casefold() for name in names}) != len(files):
        raise CatalogError('AI_PACK_STAGE_VERIFY_FAILED: duplicate or missing filenames')
    for name, source in sources.items():
        if Path(name).name != name:
            raise CatalogError(f'AI_PACK_STAGE_VERIFY_FAILED: invalid filename: {name}')
        target = within(folder, name)
        if isinstance(source, bytes):
            target.write_bytes(source)
        else:
            shutil.copyfile(source, target)
    if {entry.name for entry in folder.iterdir()} != names:
        raise CatalogError('AI_PACK_STAGE_VERIFY_FAILED: unexpected staging contents')
    for record in files:
        if not _matches(folder / record['file'], record):
            raise CatalogError(f'AI_PACK_STAGE_VERIFY_FAILED: {record["file"]}')


def publish_chat_pack(
    catalog: Catalog,
    preferred: Path,
    chat_root: Path,
    scope: tuple[str, str],
    payloads: dict[str, bytes | Path],
    summary: dict[str, Any],
    *,
    use_default: bool,
    overwrite: bool,
    write_manifest: bool,
    before_commit: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Publish a planned package and return its summary with the actual path.

    `preferred` is the canonical requested path. `scope` contains the kind and
    stable ID. `payloads` maps flat filenames to encoded text or verified PDF
    source paths. `summary['files']` gives the expected byte counts and hashes.
    Only defaults can select another folder. Overwrite permits replacing files
    still owned by this scope. The optional manifest is also staged and tracked.
    Optional `before_commit` runs after staging and digest verification, just
    before the destination or ownership registry is touched (e.g., to re-verify
    snapshot immutability). Concurrent writers to a library get a retryable
    error. Staging, `before_commit`, and integrity failures clean the scratch
    directory and leave the previous export intact. A cleanup error after commit
    is reported separately in the successful result.
    """
    registry_path = within(catalog.root, 'Catalog/chat_exports.json')
    try:
        with ExecutionLock(catalog.root, relative_path='Catalog/chat_exports.lock'):
            records = _read_registry(registry_path, catalog.library_id, chat_root)
            filenames = {name.casefold() for name in payloads}
            if write_manifest:
                filenames.add('manifest.json')
            dest = _choose_destination(preferred, records, scope, filenames, overwrite, use_default)
            prior = records.pop(dest, {})
            result = dict(summary, destination=str(dest), folder_name=dest.name)
            files = list(result['files'])
            sources = dict(payloads)
            if write_manifest:
                data = (json.dumps(result, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
                sources['manifest.json'] = data
                files.append({'file': 'manifest.json', 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
            records[dest] = {
                'scope_kind': scope[0], 'scope_id': scope[1],
                'destination': dest.relative_to(chat_root).as_posix() if dest.is_relative_to(chat_root) else str(dest),
                'default_name': preferred.name if use_default else prior.get('default_name'),
                'timestamp': result['generated_at'], 'index_id': result['index_id'], 'files': files,
            }
            registry = {'schema': _REGISTRY_SCHEMA, 'library_id': catalog.library_id, 'exports': list(records.values())}

            dest.parent.mkdir(parents=True, exist_ok=True)
            scratch = source_path(tempfile.mkdtemp(prefix='.staging_chat_', dir=dest.parent))
            staged, backup = scratch / 'package', scratch / 'previous'
            try:
                staged.mkdir()
                _stage_files(staged, sources, files)
                if before_commit is not None:
                    before_commit()
                _install(dest, staged, backup, prior, scope, filenames, overwrite, registry_path, registry)
            except _RollbackFailed:
                raise
            except BaseException:
                shutil.rmtree(scratch)
                raise
            try:
                shutil.rmtree(scratch)
            except OSError as error:
                # The verified directory and its registry entry are committed.
                result['cleanup_warning'] = f'{scratch}: {error}'
            return result
    except Busy as error:
        raise CatalogError('AI_PACK_BUSY: another Chat export is publishing; try again') from error
