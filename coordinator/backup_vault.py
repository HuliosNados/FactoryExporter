"""Stage B1–B3: Verified ZIP64 PLC project backups, local catalog, safe extraction,
isolated RAW export from published archives, and file/engineering comparison support.

Design invariants:
- No PLC network access, no implicit Siemens launch (auto-backup & copy_raw are opt-in),
  no silent deletion.
- Source projects are read strictly via ``shared_read`` + ``no_links`` so Siemens
  or operator tools are never blocked and original files are never modified.
- Local SQLite catalog lives strictly inside ``workspace/state/backups/vault.sqlite``
  (never on SMB/NAS). The vault volume holds only the vault ownership marker,
  self-contained snapshot directories, and immutable event records.
- Every snapshot directory ``snapshots/<project_id>/<backup_id>/`` contains
  ``payload.zip`` (ZIP64), ``files.json``, and immutable ``BACKUP_MANIFEST.json``
  (``factory-plc-backup-v1``), verifiable and extractable without ``vault.sqlite``
  and without the original source project.
- Stage B3 RAW exports ALWAYS extract from the verified published snapshot into an
  isolated temporary directory (never re-reading the live working project) and clean
  up that staging directory once the coordinator job reaches a terminal state.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import ntpath
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import unicodedata
import uuid
import zipfile

from .files import (
    _FilePath,
    atomic_json,
    digest,
    no_links,
    read_json,
    shared_read,
    source_path,
    within,
)

VAULT_MARKER = '.factory-exporter-vault.json'
VAULT_MARKER_SCHEMA = 'factory-plc-backup-vault-v1'
OWNER_FILE_REL = 'state/backups/owner.json'
LOCAL_DB_REL = 'state/backups/vault.sqlite'

MANIFEST_NAME = 'BACKUP_MANIFEST.json'
FILES_MANIFEST_NAME = 'files.json'
PAYLOAD_NAME = 'payload.zip'

MANIFEST_SCHEMA = 'factory-plc-backup-v1'
FILES_SCHEMA = 'factory-plc-backup-files-v1'
EVENT_SCHEMA = 'factory-plc-backup-event-v1'
JOURNAL_HEAD_NAME = '.journal_head.json'
JOURNAL_HEAD_SCHEMA = 'factory-plc-backup-journal-head-v1'
TREE_HASH_VERSION = 'tree-sha256-v1'

SIEMENS_PROCESS_NAMES = frozenset({
    's7tgtopx.exe',
    's7otbxsx.exe',
    's7kafapx.exe',
    'siemens.automation.portal.exe',
    'hmies.exe',
    'starter.exe',
    'u7umc.exe',
})

_ACTIVE_READERS_LOCK = threading.RLock()
_ACTIVE_READERS: dict[str, int] = {}
_RETENTION_LOCK = threading.RLock()


@contextmanager
def acquire_backup_reader(backup_id: str):
    """Mark a backup as actively read so retention never deletes it mid-read."""
    bid = str(backup_id)
    with _ACTIVE_READERS_LOCK:
        _ACTIVE_READERS[bid] = _ACTIVE_READERS.get(bid, 0) + 1
    try:
        yield
    finally:
        with _ACTIVE_READERS_LOCK:
            cur = _ACTIVE_READERS.get(bid, 0)
            if cur <= 1:
                _ACTIVE_READERS.pop(bid, None)
            else:
                _ACTIVE_READERS[bid] = cur - 1


def _is_reader_active(backup_id: str) -> bool:
    with _ACTIVE_READERS_LOCK:
        return _ACTIVE_READERS.get(str(backup_id), 0) > 0

ARTIFACT_TYPES = ('PROJECT_ARCHIVE', 'CPU_BLOCK_UPLOAD', 'DB_ACTUAL_VALUES', 'MEMORY_CARD_IMAGE')
INTEGRITY_STATES = ('UNKNOWN', 'VERIFIED', 'CORRUPTED')
COMPLETENESS_STATES = ('UNKNOWN', 'PARTIAL', 'COMPLETE')
RESTORE_STATES = ('NOT_TESTED', 'EXTRACT_VERIFIED', 'OPEN_VERIFIED', 'ENGINEERING_VERIFIED', 'RESTORE_TESTED')
RAW_STATES = ('NONE', 'QUEUED', 'READY', 'FAILED')

DEFAULT_MAX_FILES = 100_000
DEFAULT_MAX_FILE_BYTES = 2 * 1024**3
DEFAULT_MAX_TOTAL_BYTES = 16 * 1024**3
DEFAULT_DISK_RESERVE_BYTES = 32 * 1024**2
MAX_MANIFEST_BYTES = 32 * 1024**2
CHUNK_SIZE = 1024 * 1024

_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_SAFE_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
_WINDOWS_RESERVED_RE = re.compile(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)', re.I)
_UNSAFE_WIN_CHARS_RE = re.compile(r'[<>"|?*\x00-\x1f]')
_TIA_PROJECT_RE = re.compile(r'^\.ap(1[3-9]|2[0-9])$', re.I)
_TIA_ZAP_RE = re.compile(r'^\.zap(1[3-9]|2[0-9])$', re.I)


class BackupVaultError(ValueError):
    """Domain error for PLC project backup, verification, and extraction."""


def _no_links(path: Path) -> Path:
    try:
        return no_links(path)
    except ValueError as exc:
        if str(exc) == 'REPARSE_PATH':
            raise BackupVaultError('BACKUP_REPARSE_PATH') from exc
        raise


def _source_path(path: str | Path) -> Path:
    try:
        return source_path(path)
    except ValueError as exc:
        if str(exc) == 'REPARSE_PATH':
            raise BackupVaultError('BACKUP_REPARSE_PATH') from exc
        raise


def _within(root: Path, relative: str) -> Path:
    try:
        return within(root, relative)
    except ValueError as exc:
        if str(exc) in ('REPARSE_PATH', 'PATH_BOUNDARY'):
            raise BackupVaultError(f'BACKUP_{exc}') from exc
        raise


def _tool_version() -> str:
    try:
        from factory_desktop.version import VERSION
        return str(VERSION)
    except Exception:
        return '0.7.0-dev'


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check_cancel(cancel) -> None:
    if cancel is not None and cancel():
        raise BackupVaultError('BACKUP_CANCELLED')


def _emit_progress(callback, **payload) -> None:
    if callback is not None:
        callback(**payload)


def _norm_path_key(path: Path) -> str:
    text = str(_FilePath(path).resolve())
    if os.name == 'nt':
        return ntpath.normpath(text.replace('/', '\\')).casefold()
    return os.path.normpath(text)


def _paths_overlap(a: Path, b: Path) -> bool:
    """Return True if ``a`` and ``b`` are equal or one contains the other (either direction)."""
    pa = _FilePath(a).resolve()
    pb = _FilePath(b).resolve()
    if os.name == 'nt':
        ka = _norm_path_key(pa).rstrip('\\')
        kb = _norm_path_key(pb).rstrip('\\')
        if ka == kb:
            return True
        return ka.startswith(kb + '\\') or kb.startswith(ka + '\\')
    return pa == pb or pa.is_relative_to(pb) or pb.is_relative_to(pa)


def _check_no_overlap(pairs: list[tuple[str, Path]]) -> None:
    for i in range(len(pairs)):
        name_a, path_a = pairs[i]
        for j in range(i + 1, len(pairs)):
            name_b, path_b = pairs[j]
            if _paths_overlap(path_a, path_b):
                raise BackupVaultError(f'BACKUP_PATH_OVERLAP: {name_a} <-> {name_b}')


def _safe_rel_path(value: str, *, allow_trailing_slash: bool = False) -> str:
    """Validate an archive/manifest relative POSIX path against Windows/ZIP hazards."""
    if not isinstance(value, str) or not value:
        raise BackupVaultError('BACKUP_UNSAFE_RELATIVE_PATH: empty')
    raw = value[:-1] if (allow_trailing_slash and value.endswith('/')) else value
    if (not raw or '\\' in raw or ':' in raw or raw.startswith('/') or raw.endswith('/')
            or PurePosixPath(raw).is_absolute()):
        raise BackupVaultError(f'BACKUP_UNSAFE_RELATIVE_PATH: {value!r}')
    parts = raw.split('/')
    for part in parts:
        if (not part or part in ('.', '..') or part.endswith((' ', '.'))
                or _UNSAFE_WIN_CHARS_RE.search(part)
                or _WINDOWS_RESERVED_RE.match(part)):
            raise BackupVaultError(f'BACKUP_UNSAFE_RELATIVE_PATH: {value!r}')
    return raw


def _safe_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value) or value in ('.', '..'):
        raise BackupVaultError(f'BACKUP_INVALID_{label}: {value!r}')
    return value


def _safe_sha256(value: str, label: str = 'SHA256') -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise BackupVaultError(f'BACKUP_INVALID_{label}')
    return value


def _rename_with_retry(src: Path, dst: Path) -> None:
    """Rename directory without overwriting an existing destination."""
    if dst.exists():
        raise BackupVaultError('BACKUP_ID_CONFLICT')
    delays = (0.01, 0.02, 0.05, 0.1, 0.15, 0.2)
    for attempt in range(len(delays) + 1):
        try:
            os.rename(os.fspath(_FilePath(src)), os.fspath(_FilePath(dst)))
            return
        except FileExistsError:
            raise BackupVaultError('BACKUP_ID_CONFLICT') from None
        except OSError as exc:
            if os.name != 'nt' or getattr(exc, 'winerror', None) not in (5, 32, 33) or attempt == len(delays):
                raise
            time.sleep(delays[attempt])


def _rmtree_safe(path: Path) -> None:
    target = _FilePath(path)
    if not target.exists():
        return
    def _on_error(func, p, _exc_info):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass
    shutil.rmtree(os.fspath(target), onerror=_on_error)


def _fsync_file(path: Path) -> None:
    with open(os.fspath(_FilePath(path)), 'rb') as fh:
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass


def compute_tree_hash(files: list[dict], empty_dirs: list[str]) -> str:
    """Compute deterministic UTF-8 NFC ``tree-sha256-v1`` hash independent of mtime."""
    norm_files: list[tuple[str, int, str]] = []
    for item in files:
        rel = unicodedata.normalize('NFC', str(item['relative_path']))
        size = int(item['bytes'])
        sha = str(item['sha256']).lower()
        norm_files.append((rel, size, sha))
    norm_files.sort(key=lambda row: (row[0], row[1], row[2]))

    norm_dirs = sorted({unicodedata.normalize('NFC', str(d)) for d in empty_dirs})

    hasher = hashlib.sha256()
    hasher.update((TREE_HASH_VERSION + '\n').encode('utf-8'))
    for rel, size, sha in norm_files:
        hasher.update(f'F\t{rel}\t{size}\t{sha}\n'.encode('utf-8'))
    for rel_dir in norm_dirs:
        hasher.update(f'D\t{rel_dir}\n'.encode('utf-8'))
    return hasher.hexdigest()


def resolve_project_source(source: str | Path) -> dict:
    """Resolve and validate a supported project container boundary.

    Never treats a lone ``.s7p`` or ``.ap*`` file as self-contained: the backup
    boundary is the full project container directory (except single-file ``.zap*``).
    """
    src = _source_path(source)
    if not src.exists():
        raise BackupVaultError(f'BACKUP_SOURCE_NOT_FOUND: {src}')

    if src.is_file():
        suffix = src.suffix.lower()
        if suffix == '.s7p':
            container = src.parent
            return {
                'descriptor_path': src,
                'container_root': container,
                'single_file': False,
                'boundary': 'CLASSIC_S7P_CONTAINER',
                'environment': 'STEP7_CLASSIC',
                'format_version': 's7p',
                'default_name': src.stem or container.name,
            }
        if _TIA_PROJECT_RE.match(suffix):
            container = src.parent
            return {
                'descriptor_path': src,
                'container_root': container,
                'single_file': False,
                'boundary': 'TIA_PROJECT_CONTAINER',
                'environment': 'TIA_PORTAL',
                'format_version': suffix.lstrip('.'),
                'default_name': src.stem or container.name,
            }
        if _TIA_ZAP_RE.match(suffix):
            return {
                'descriptor_path': src,
                'container_root': src,
                'single_file': True,
                'boundary': 'TIA_ZAP_ARCHIVE',
                'environment': 'TIA_PORTAL',
                'format_version': suffix.lstrip('.'),
                'default_name': src.stem,
            }
        if suffix == '.hmi':
            container = src.parent
            return {
                'descriptor_path': src,
                'container_root': container,
                'single_file': False,
                'boundary': 'WINCCFLEX_HMI_CONTAINER',
                'environment': 'WINCC_FLEXIBLE',
                'format_version': 'hmi',
                'default_name': src.stem or container.name,
            }
        raise BackupVaultError(f'BACKUP_UNSUPPORTED_SOURCE: {src.name}')

    if src.is_dir():
        s7p = sorted(p for p in src.iterdir() if p.is_file() and p.suffix.lower() == '.s7p')
        if len(s7p) == 1:
            return resolve_project_source(s7p[0])
        ap_files = sorted(p for p in src.iterdir() if p.is_file() and _TIA_PROJECT_RE.match(p.suffix.lower()))
        if len(ap_files) == 1:
            return resolve_project_source(ap_files[0])
        hmi_files = sorted(p for p in src.iterdir() if p.is_file() and p.suffix.lower() == '.hmi')
        if len(hmi_files) == 1:
            return resolve_project_source(hmi_files[0])
        raise BackupVaultError(f'BACKUP_UNSUPPORTED_SOURCE_DIRECTORY: {src.name}')

    raise BackupVaultError(f'BACKUP_UNSUPPORTED_SOURCE: {src}')


def _project_id_for(resolved: dict, project_pack_id: str | None = None) -> tuple[str, str]:
    """Derive a stable safe ``project_id`` and canonical ``source_identity`` string."""
    descriptor_key = _norm_path_key(resolved['descriptor_path'])
    source_identity = f"{resolved['boundary']}:{descriptor_key}"
    if project_pack_id:
        clean = _safe_id(str(project_pack_id), 'PROJECT_ID')
        return clean, source_identity
    digest_id = hashlib.sha256(source_identity.encode('utf-8')).hexdigest()[:16]
    return f'proj_{digest_id}', source_identity


def _read_container_tree(container: Path, *, single_file: bool = False, cancel=None) -> tuple[list[dict], list[str], str]:
    """Walk and SHA-256 hash every file in ``container`` using ``shared_read`` and ``no_links``.

    Returns ``(files, empty_dirs, tree_hash)``.
    """
    root = _no_links(_FilePath(container).resolve())
    files: list[dict] = []
    empty_dirs: list[str] = []
    seen_cf: set[str] = set()

    if single_file or root.is_file():
        _check_cancel(cancel)
        rel = _safe_rel_path(root.name)
        try:
            with shared_read(root) as stream:
                h = hashlib.sha256()
                total = 0
                while True:
                    _check_cancel(cancel)
                    chunk = stream.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    h.update(chunk)
                    total += len(chunk)
        except PermissionError as exc:
            raise BackupVaultError(f'BACKUP_ACCESS_DENIED: {rel}') from exc
        except FileNotFoundError as exc:
            raise BackupVaultError(f'BACKUP_SOURCE_CHANGED_DURING_COPY: {rel}') from exc
        files.append({'relative_path': rel, 'bytes': total, 'sha256': h.hexdigest()})
        return files, empty_dirs, compute_tree_hash(files, empty_dirs)

    for dirpath, dirnames, filenames in os.walk(os.fspath(root), topdown=True, followlinks=False):
        _check_cancel(cancel)
        dirnames.sort()
        filenames.sort()
        cur = _FilePath(dirpath)
        _no_links(cur)
        rel_dir_parts = cur.relative_to(root).parts
        if rel_dir_parts:
            rel_dir = _safe_rel_path('/'.join(rel_dir_parts))
            if not dirnames and not filenames:
                key = unicodedata.normalize('NFC', rel_dir).casefold()
                if key in seen_cf:
                    raise BackupVaultError(f'BACKUP_PATH_COLLISION: {rel_dir}')
                seen_cf.add(key)
                empty_dirs.append(rel_dir)

        for dname in dirnames:
            _no_links(cur / dname)

        for fname in filenames:
            _check_cancel(cancel)
            fpath = _no_links(cur / fname)
            rel_parts = fpath.relative_to(root).parts
            rel = _safe_rel_path('/'.join(rel_parts))
            key = unicodedata.normalize('NFC', rel).casefold()
            if key in seen_cf:
                raise BackupVaultError(f'BACKUP_PATH_COLLISION: {rel}')
            seen_cf.add(key)
            try:
                with shared_read(fpath) as stream:
                    h = hashlib.sha256()
                    total = 0
                    while True:
                        _check_cancel(cancel)
                        chunk = stream.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        h.update(chunk)
                        total += len(chunk)
            except PermissionError as exc:
                raise BackupVaultError(f'BACKUP_ACCESS_DENIED: {rel}') from exc
            except FileNotFoundError as exc:
                raise BackupVaultError(f'BACKUP_SOURCE_CHANGED_DURING_COPY: {rel}') from exc
            files.append({'relative_path': rel, 'bytes': total, 'sha256': h.hexdigest()})

    files.sort(key=lambda row: unicodedata.normalize('NFC', row['relative_path']))
    empty_dirs.sort(key=lambda d: unicodedata.normalize('NFC', d))
    return files, empty_dirs, compute_tree_hash(files, empty_dirs)


# ---------------------------------------------------------------------------
# Workspace owner identity & Local SQLite catalog (NEVER placed on NAS/SMB)
# ---------------------------------------------------------------------------

def _workspace_owner_id(workspace: Path) -> str:
    ws = _source_path(workspace)
    owner_path = _within(ws, OWNER_FILE_REL)
    if owner_path.is_file():
        doc = read_json(owner_path)
        oid = doc.get('owner_workspace_id')
        if isinstance(oid, str) and _SAFE_ID_RE.fullmatch(oid):
            return oid
        raise BackupVaultError('BACKUP_OWNER_MARKER_CORRUPT')
    oid = str(uuid.uuid4())
    atomic_json(owner_path, {
        'schema': 'factory-plc-backup-owner-v1',
        'owner_workspace_id': oid,
        'created_utc': _utc_now(),
    })
    return oid


def _local_db_path(workspace: Path) -> Path:
    ws = _source_path(workspace)
    db_path = _within(ws, LOCAL_DB_REL)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path


def _connect_db(workspace: Path) -> sqlite3.Connection:
    db_path = _local_db_path(workspace)
    conn = sqlite3.connect(os.fspath(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    conn.execute('PRAGMA journal_mode = WAL')
    conn.execute('PRAGMA synchronous = FULL')
    conn.executescript(
        '''
        CREATE TABLE IF NOT EXISTS backups (
            backup_id TEXT PRIMARY KEY,
            vault_id TEXT NOT NULL,
            vault_root TEXT NOT NULL,
            project_id TEXT NOT NULL,
            parent_backup_id TEXT,
            display_name TEXT NOT NULL,
            environment TEXT NOT NULL,
            source_path TEXT NOT NULL,
            source_boundary TEXT NOT NULL,
            source_identity TEXT NOT NULL,
            project_pack_id TEXT,
            source_origin TEXT NOT NULL,
            artifact_type TEXT NOT NULL,
            created_utc TEXT NOT NULL,
            integrity TEXT NOT NULL,
            completeness TEXT NOT NULL,
            restore_status TEXT NOT NULL DEFAULT 'NOT_TESTED',
            restore_verified_utc TEXT,
            raw_status TEXT NOT NULL DEFAULT 'NONE',
            raw_job_id TEXT,
            raw_version_id TEXT,
            raw_receipt_sha256 TEXT,
            raw_completeness TEXT NOT NULL DEFAULT 'UNKNOWN',
            raw_profile TEXT,
            raw_destination TEXT,
            raw_project_pack_id TEXT,
            raw_error TEXT NOT NULL DEFAULT '',
            snapshot_dir TEXT NOT NULL,
            payload_bytes INTEGER NOT NULL,
            uncompressed_bytes INTEGER NOT NULL DEFAULT 0,
            file_count INTEGER NOT NULL,
            empty_dir_count INTEGER NOT NULL DEFAULT 0,
            source_tree_sha256 TEXT NOT NULL,
            payload_sha256 TEXT NOT NULL,
            manifest_sha256 TEXT NOT NULL,
            tool_version TEXT NOT NULL DEFAULT '',
            pinned INTEGER NOT NULL DEFAULT 0,
            is_program_baseline INTEGER NOT NULL DEFAULT 0,
            is_params_baseline INTEGER NOT NULL DEFAULT 0,
            is_mode_baseline INTEGER NOT NULL DEFAULT 0,
            incident_locked INTEGER NOT NULL DEFAULT 0,
            note TEXT NOT NULL DEFAULT ''
        );

        CREATE INDEX IF NOT EXISTS idx_backups_project_created
            ON backups (project_id, created_utc DESC);

        CREATE INDEX IF NOT EXISTS idx_backups_vault_created
            ON backups (vault_id, created_utc DESC);

        CREATE TABLE IF NOT EXISTS backup_events (
            event_id TEXT PRIMARY KEY,
            backup_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            created_utc TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            FOREIGN KEY (backup_id) REFERENCES backups(backup_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS project_scan_cache (
            project_id TEXT PRIMARY KEY,
            source_path TEXT NOT NULL,
            file_count INTEGER NOT NULL,
            total_bytes INTEGER NOT NULL,
            max_mtime_ns INTEGER NOT NULL,
            meta_signature TEXT NOT NULL,
            last_checked_utc TEXT NOT NULL,
            last_full_tree_sha256 TEXT,
            last_full_checked_utc TEXT
        );

        CREATE TABLE IF NOT EXISTS retention_audit (
            audit_id TEXT PRIMARY KEY,
            vault_id TEXT NOT NULL,
            created_utc TEXT NOT NULL,
            action TEXT NOT NULL,
            policy_json TEXT NOT NULL,
            decision_json TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS backup_raw_jobs (
            job_id TEXT PRIMARY KEY,
            backup_id TEXT NOT NULL,
            stage_dir TEXT NOT NULL,
            source_descriptor TEXT NOT NULL,
            destination TEXT NOT NULL,
            environment TEXT NOT NULL,
            requested_utc TEXT NOT NULL,
            finished_utc TEXT,
            stage_cleaned INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (backup_id) REFERENCES backups(backup_id) ON DELETE CASCADE
        );
        '''
    )
    # Safe additive migration for existing B1/B2 databases.
    existing_cols = {row['name'] for row in conn.execute('PRAGMA table_info(backups)').fetchall()}
    migrations = (
        ('pinned', 'INTEGER NOT NULL DEFAULT 0'),
        ('is_program_baseline', 'INTEGER NOT NULL DEFAULT 0'),
        ('is_params_baseline', 'INTEGER NOT NULL DEFAULT 0'),
        ('is_mode_baseline', 'INTEGER NOT NULL DEFAULT 0'),
        ('incident_locked', 'INTEGER NOT NULL DEFAULT 0'),
        ('note', "TEXT NOT NULL DEFAULT ''"),
        ('raw_job_id', 'TEXT'),
        ('raw_completeness', "TEXT NOT NULL DEFAULT 'UNKNOWN'"),
        ('raw_profile', 'TEXT'),
        ('raw_destination', 'TEXT'),
        ('raw_project_pack_id', 'TEXT'),
    )
    for col, ddl in migrations:
        if col not in existing_cols:
            conn.execute(f'ALTER TABLE backups ADD COLUMN {col} {ddl}')
    return conn


def _row_to_backup_dict(row: sqlite3.Row) -> dict:
    doc = dict(row)
    for flag in ('pinned', 'is_program_baseline', 'is_params_baseline', 'is_mode_baseline', 'incident_locked'):
        doc[flag] = bool(doc.get(flag, 0))
    doc['note'] = str(doc.get('note') or '')
    doc['raw_completeness'] = str(doc.get('raw_completeness') or 'UNKNOWN')
    return doc


def initialise_vault(workspace: Path, vault_root: str | Path, *, allow_foreign_read: bool = False) -> dict:
    """Validate or initialize a PLC backup vault marker and verify ownership."""
    ws = _source_path(workspace)
    vault = _no_links(_FilePath(vault_root).resolve())
    _check_no_overlap([('workspace', ws), ('vault', vault)])
    if vault.exists() and not vault.is_dir():
        raise BackupVaultError('VAULT_NOT_DIRECTORY')

    owner_id = _workspace_owner_id(ws)
    marker_path = vault / VAULT_MARKER

    if marker_path.exists():
        doc = read_json(marker_path)
        if doc.get('schema') != VAULT_MARKER_SCHEMA:
            raise BackupVaultError('VAULT_MARKER_SCHEMA_INVALID')
        vid = _safe_id(str(doc.get('vault_id', '')), 'VAULT_ID')
        marker_owner = str(doc.get('owner_workspace_id', ''))
        if marker_owner != owner_id and not allow_foreign_read:
            raise BackupVaultError('VAULT_FOREIGN_OWNER')
        return {
            'vault_id': vid,
            'owner_workspace_id': marker_owner,
            'vault_root': str(vault),
            'is_owner': marker_owner == owner_id,
        }

    # Refuse to pollute a non-empty unrelated directory.
    if vault.exists():
        existing = [p.name for p in vault.iterdir()]
        if existing:
            raise BackupVaultError('VAULT_FOREIGN_DIRECTORY')
    else:
        vault.mkdir(parents=True, exist_ok=True)

    vid = str(uuid.uuid4())
    marker_doc = {
        'schema': VAULT_MARKER_SCHEMA,
        'schema_version': 1,
        'vault_id': vid,
        'owner_workspace_id': owner_id,
        'created_utc': _utc_now(),
        'tool_version': _tool_version(),
    }
    atomic_json(marker_path, marker_doc)
    (vault / 'snapshots').mkdir(exist_ok=True)
    events_dir = vault / 'events'
    events_dir.mkdir(exist_ok=True)
    atomic_json(events_dir / JOURNAL_HEAD_NAME, {
        'schema': JOURNAL_HEAD_SCHEMA,
        'vault_id': vid,
        'event_count': 0,
        'last_event_id': None,
        'updated_utc': _utc_now(),
    })
    return {
        'vault_id': vid,
        'owner_workspace_id': owner_id,
        'vault_root': str(vault),
        'is_owner': True,
    }


def _write_vault_event(vault_root: Path | None, event_doc: dict) -> None:
    """Persist an immutable event copy onto the vault so catalog rebuild keeps mutable links."""
    if vault_root is None:
        return
    try:
        vroot = no_links(_FilePath(vault_root).resolve())
        marker = vroot / VAULT_MARKER
        if not marker.is_file():
            return
        events_dir = vroot / 'events'
        events_dir.mkdir(exist_ok=True)
        eid = _safe_id(event_doc['event_id'], 'EVENT_ID')
        atomic_json(events_dir / f'{eid}.json', event_doc, immutable=True)
        count = sum(
            1 for p in events_dir.glob('*.json')
            if p.name != JOURNAL_HEAD_NAME
        )
        vid = read_json(marker).get('vault_id', '')
        atomic_json(events_dir / JOURNAL_HEAD_NAME, {
            'schema': JOURNAL_HEAD_SCHEMA,
            'vault_id': vid,
            'event_count': count,
            'last_event_id': eid,
            'updated_utc': _utc_now(),
        })
    except (OSError, ValueError):
        # Local SQLite remains authoritative if vault is offline or read-only.
        pass


def _check_journal_health(vault: Path, db: sqlite3.Connection, vault_id: str) -> str:
    """Detect deleted or truncated vault event journals so retention fails closed."""
    events_dir = vault / 'events'
    if not events_dir.is_dir():
        return 'JOURNAL_LOST'
    try:
        disk_events = [p for p in events_dir.glob('*.json') if p.name != JOURNAL_HEAD_NAME]
    except OSError:
        return 'JOURNAL_LOST'

    head_path = events_dir / JOURNAL_HEAD_NAME
    if head_path.is_file():
        try:
            head = read_json(head_path)
            if head.get('schema') != JOURNAL_HEAD_SCHEMA:
                return 'JOURNAL_LOST'
            expected_count = int(head.get('event_count') or 0)
            if len(disk_events) < expected_count:
                return 'JOURNAL_LOST'
        except (OSError, ValueError):
            return 'JOURNAL_LOST'

    db_event_row = db.execute(
        '''SELECT COUNT(*) AS cnt FROM backup_events e
           JOIN backups b ON b.backup_id = e.backup_id
           WHERE b.vault_id = ?''',
        (vault_id,),
    ).fetchone()
    db_event_count = int(db_event_row['cnt']) if db_event_row else 0
    if db_event_count > 0 and len(disk_events) < db_event_count:
        return 'JOURNAL_LOST'
    return 'OK'


# ---------------------------------------------------------------------------
# Backup creation (3-hash TOCTOU guard + ZIP64 + atomic staging publish)
# ---------------------------------------------------------------------------

def create_backup(
    workspace: str | Path,
    vault_root: str | Path,
    source: str | Path,
    *,
    display_name: str | None = None,
    project_pack_id: str | None = None,
    source_origin: str = 'manual_1click',
    allow_duplicate: bool = False,
    cancel=None,
    on_progress=None,
    disk_reserve_bytes: int = DEFAULT_DISK_RESERVE_BYTES,
) -> dict:
    """Create a verified ZIP64 snapshot of a closed Siemens project container.

    Guarantees:
    - Original project directory is never written to or write-locked.
    - Repeat run without content changes returns ``status='NO_CHANGES'`` unless
      ``allow_duplicate=True``.
    - Mid-copy source mutation fails with ``BACKUP_SOURCE_CHANGED_DURING_COPY``
      and publishes nothing.
    - Incomplete staging directories are cleaned up on error or cancellation.
    """
    _check_cancel(cancel)
    ws = _source_path(workspace)
    vault = _no_links(_FilePath(vault_root).resolve())
    resolved = resolve_project_source(source)
    container = resolved['container_root']
    single_file = bool(resolved['single_file'])

    _check_no_overlap([
        ('workspace', ws),
        ('vault', vault),
        ('source', container),
    ])

    vault_info = initialise_vault(ws, vault)
    vault_id = vault_info['vault_id']
    project_id, source_identity = _project_id_for(resolved, project_pack_id)
    label = (str(display_name).strip() if display_name else resolved['default_name'])[:256]

    _emit_progress(on_progress, stage='scan_before', message='Подсчёт контрольных сумм исходного проекта…')
    before_files, before_empty, before_hash = _read_container_tree(
        container, single_file=single_file, cancel=cancel
    )
    total_uncompressed = sum(int(f['bytes']) for f in before_files)

    # Check latest verified snapshot for duplicate avoidance & parent linkage.
    parent_backup_id: str | None = None
    with closing(_connect_db(ws)) as db:
        latest = db.execute(
            '''SELECT * FROM backups
               WHERE project_id = ? AND vault_id = ? AND integrity = 'VERIFIED'
               ORDER BY created_utc DESC, backup_id DESC LIMIT 1''',
            (project_id, vault_id),
        ).fetchone()
        if latest is not None:
            parent_backup_id = latest['backup_id']
            if not allow_duplicate and latest['source_tree_sha256'] == before_hash:
                return {
                    'status': 'NO_CHANGES',
                    'backup_id': latest['backup_id'],
                    'project_id': project_id,
                    'parent_backup_id': latest['parent_backup_id'],
                    'vault_id': vault_id,
                    'snapshot_dir': latest['snapshot_dir'],
                    'integrity': latest['integrity'],
                    'completeness': latest['completeness'],
                    'artifact_type': latest['artifact_type'],
                    'restore_status': latest['restore_status'],
                    'raw_status': latest['raw_status'],
                    'source_tree_sha256': before_hash,
                    'payload_sha256': latest['payload_sha256'],
                    'payload_bytes': latest['payload_bytes'],
                    'file_count': latest['file_count'],
                    'empty_dir_count': latest['empty_dir_count'],
                    'created_utc': latest['created_utc'],
                    'source_unchanged': True,
                }

    # Pre-check disk space on target vault volume before creating staging files.
    snapshots_root = vault / 'snapshots'
    snapshots_root.mkdir(parents=True, exist_ok=True)
    free_bytes = shutil.disk_usage(os.fspath(snapshots_root)).free
    if free_bytes < total_uncompressed + int(disk_reserve_bytes):
        raise BackupVaultError(
            f'BACKUP_INSUFFICIENT_SPACE: free={free_bytes}, required={total_uncompressed + int(disk_reserve_bytes)}'
        )

    backup_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ_') + uuid.uuid4().hex[:12]
    staging_dir = snapshots_root / f'.staging_{uuid.uuid4().hex}'
    staging_dir.mkdir(parents=True, exist_ok=False)
    published = False
    final_dir = snapshots_root / project_id / backup_id

    try:
        payload_path = staging_dir / PAYLOAD_NAME
        copied_files: list[dict] = []
        total_count = max(1, len(before_files))

        _emit_progress(on_progress, stage='archive', current=0, total=len(before_files),
                       message='Упаковка проекта в ZIP64…')
        with zipfile.ZipFile(
            os.fspath(_FilePath(payload_path)),
            mode='w',
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=6,
            allowZip64=True,
        ) as zf:
            for idx, entry in enumerate(before_files, start=1):
                _check_cancel(cancel)
                rel = entry['relative_path']
                src_file = container if single_file else no_links(container / PurePosixPath(rel))
                zi = zipfile.ZipInfo(rel)
                zi.compress_type = zipfile.ZIP_DEFLATED
                # Deterministic timestamp & regular file permissions in ZIP metadata.
                zi.date_time = (2020, 1, 1, 0, 0, 0)
                zi.external_attr = (stat.S_IFREG | 0o644) << 16
                h = hashlib.sha256()
                written = 0
                try:
                    with shared_read(src_file) as reader, zf.open(zi, 'w', force_zip64=True) as writer:
                        while True:
                            _check_cancel(cancel)
                            chunk = reader.read(CHUNK_SIZE)
                            if not chunk:
                                break
                            writer.write(chunk)
                            h.update(chunk)
                            written += len(chunk)
                except PermissionError as exc:
                    raise BackupVaultError(f'BACKUP_ACCESS_DENIED: {rel}') from exc
                except FileNotFoundError as exc:
                    raise BackupVaultError(f'BACKUP_SOURCE_CHANGED_DURING_COPY: {rel}') from exc

                copied_files.append({'relative_path': rel, 'bytes': written, 'sha256': h.hexdigest()})
                _emit_progress(on_progress, stage='archive', current=idx, total=total_count, file=rel)

            for rel_dir in before_empty:
                _check_cancel(cancel)
                zi = zipfile.ZipInfo(rel_dir + '/')
                zi.date_time = (2020, 1, 1, 0, 0, 0)
                zi.external_attr = (stat.S_IFDIR | 0o755) << 16
                zf.writestr(zi, b'')

        _fsync_file(payload_path)

        # Re-read the freshly written ZIP64 archive completely and verify every member.
        _emit_progress(on_progress, stage='verify_zip', current=0, total=len(copied_files),
                       message='Проверка записанного архива ZIP64…')
        expected_map = {item['relative_path']: item for item in copied_files}
        seen_members: set[str] = set()
        seen_empty: set[str] = set()
        verified_idx = 0
        with zipfile.ZipFile(os.fspath(_FilePath(payload_path)), mode='r') as zf:
            for zi in zf.infolist():
                _check_cancel(cancel)
                if zi.is_dir():
                    seen_empty.add(_safe_rel_path(zi.filename, allow_trailing_slash=True))
                    continue
                arc = _safe_rel_path(zi.filename)
                if arc in seen_members or arc not in expected_map:
                    raise BackupVaultError(f'BACKUP_ARCHIVE_VERIFY_FAILED: unexpected {arc}')
                seen_members.add(arc)
                h = hashlib.sha256()
                read_bytes = 0
                with zf.open(zi, 'r') as member:
                    while True:
                        _check_cancel(cancel)
                        chunk = member.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        h.update(chunk)
                        read_bytes += len(chunk)
                exp = expected_map[arc]
                if read_bytes != exp['bytes'] or h.hexdigest() != exp['sha256']:
                    raise BackupVaultError(f'BACKUP_ARCHIVE_VERIFY_FAILED: mismatch {arc}')
                verified_idx += 1
                _emit_progress(on_progress, stage='verify_zip', current=verified_idx, total=total_count, file=arc)

        if seen_members != set(expected_map) or seen_empty != set(before_empty):
            raise BackupVaultError('BACKUP_ARCHIVE_VERIFY_FAILED: member set mismatch')

        copied_hash = compute_tree_hash(copied_files, before_empty)

        # Third-pass TOCTOU verification: re-hash source tree after archiving.
        _emit_progress(on_progress, stage='scan_after', message='Повторная проверка исходного проекта…')
        after_files, after_empty, after_hash = _read_container_tree(
            container, single_file=single_file, cancel=cancel
        )
        if before_hash != copied_hash or copied_hash != after_hash or before_empty != after_empty:
            raise BackupVaultError('BACKUP_SOURCE_CHANGED_DURING_COPY')

        # Write files.json first, BACKUP_MANIFEST.json last.
        files_doc = {
            'schema': FILES_SCHEMA,
            'tree_hash_version': TREE_HASH_VERSION,
            'files': copied_files,
            'empty_dirs': before_empty,
        }
        files_manifest_path = staging_dir / FILES_MANIFEST_NAME
        atomic_json(files_manifest_path, files_doc)
        files_manifest_sha = digest(files_manifest_path)

        payload_sha = digest(payload_path)
        payload_bytes = payload_path.stat().st_size
        created_utc = _utc_now()
        tool_ver = _tool_version()

        manifest_doc = {
            'schema': MANIFEST_SCHEMA,
            'schema_version': 1,
            'vault_id': vault_id,
            'backup_id': backup_id,
            'project_id': project_id,
            'parent_backup_id': parent_backup_id,
            'display_name': label,
            'created_utc': created_utc,
            'source_origin': str(source_origin or 'manual_1click'),
            'artifact_type': 'PROJECT_ARCHIVE',
            'environment': resolved['environment'],
            'tool_version': tool_ver,
            'source_identity': source_identity,
            'project_pack_id': project_pack_id,
            'source_descriptor': {
                'path': str(resolved['descriptor_path']),
                'container': str(container),
                'boundary': resolved['boundary'],
                'format_version': resolved['format_version'],
            },
            'integrity': 'VERIFIED',
            'completeness': 'COMPLETE',
            'source_hashes': {
                'tree_hash_version': TREE_HASH_VERSION,
                'method': 'three_pass_sha256_zip_reread',
                'before': before_hash,
                'copied': copied_hash,
                'after': after_hash,
                'unchanged': True,
            },
            'payload': {
                'path': PAYLOAD_NAME,
                'bytes': payload_bytes,
                'uncompressed_bytes': total_uncompressed,
                'sha256': payload_sha,
                'file_count': len(copied_files),
                'empty_dir_count': len(before_empty),
            },
            'files_manifest': {
                'path': FILES_MANIFEST_NAME,
                'sha256': files_manifest_sha,
            },
            'warnings': [],
        }
        manifest_path = staging_dir / MANIFEST_NAME
        atomic_json(manifest_path, manifest_doc)
        manifest_sha = digest(manifest_path)

        # Atomic publish on target volume (never overwrite existing backup_id).
        _emit_progress(on_progress, stage='publish', message='Публикация копии в хранилище…')
        final_dir.parent.mkdir(parents=True, exist_ok=True)
        _rename_with_retry(staging_dir, final_dir)
        published = True

        # Local SQLite commit (isolated from NAS/SMB).
        meta = _scan_container_metadata(container, single_file=single_file)
        with closing(_connect_db(ws)) as db, db:
            db.execute(
                '''INSERT INTO backups (
                    backup_id, vault_id, vault_root, project_id, parent_backup_id,
                    display_name, environment, source_path, source_boundary, source_identity,
                    project_pack_id, source_origin, artifact_type, created_utc,
                    integrity, completeness, restore_status, raw_status, raw_error,
                    snapshot_dir, payload_bytes, uncompressed_bytes, file_count, empty_dir_count,
                    source_tree_sha256, payload_sha256, manifest_sha256, tool_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'NOT_TESTED', 'NONE', '', ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (
                    backup_id, vault_id, str(vault), project_id, parent_backup_id,
                    label, resolved['environment'], str(resolved['descriptor_path']),
                    resolved['boundary'], source_identity, project_pack_id,
                    manifest_doc['source_origin'], 'PROJECT_ARCHIVE', created_utc,
                    'VERIFIED', 'COMPLETE', str(final_dir), payload_bytes, total_uncompressed,
                    len(copied_files), len(before_empty), copied_hash, payload_sha,
                    manifest_sha, tool_ver,
                ),
            )
            _upsert_scan_cache(db, project_id, str(resolved['descriptor_path']), meta, full_hash=copied_hash)

        return {
            'status': 'CREATED',
            'backup_id': backup_id,
            'project_id': project_id,
            'parent_backup_id': parent_backup_id,
            'vault_id': vault_id,
            'snapshot_dir': str(final_dir),
            'integrity': 'VERIFIED',
            'completeness': 'COMPLETE',
            'artifact_type': 'PROJECT_ARCHIVE',
            'source_origin': manifest_doc['source_origin'],
            'restore_status': 'NOT_TESTED',
            'raw_status': 'NONE',
            'source_tree_sha256': copied_hash,
            'payload_sha256': payload_sha,
            'payload_bytes': payload_bytes,
            'uncompressed_bytes': total_uncompressed,
            'file_count': len(copied_files),
            'empty_dir_count': len(before_empty),
            'created_utc': created_utc,
            'source_unchanged': True,
        }
    finally:
        if not published and staging_dir.exists():
            _rmtree_safe(staging_dir)


# ---------------------------------------------------------------------------
# Standalone verification & safe bounded extraction (no vault.sqlite needed!)
# ---------------------------------------------------------------------------

def _validate_snapshot_internal(
    snapshot_dir: Path,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    cancel=None,
) -> dict:
    """Strictly verify a standalone snapshot directory; raises ``BackupVaultError`` on any violation."""
    sdir = _no_links(_FilePath(snapshot_dir).resolve())
    if not sdir.is_dir():
        raise BackupVaultError('BACKUP_SNAPSHOT_NOT_FOUND')

    manifest_path = _within(sdir, MANIFEST_NAME)
    if not manifest_path.is_file():
        raise BackupVaultError('BACKUP_MANIFEST_MISSING')
    manifest = read_json(manifest_path, limit=MAX_MANIFEST_BYTES)
    if not isinstance(manifest, dict) or manifest.get('schema') != MANIFEST_SCHEMA:
        raise BackupVaultError('BACKUP_MANIFEST_SCHEMA_INVALID')

    backup_id = _safe_id(str(manifest.get('backup_id', '')), 'BACKUP_ID')
    project_id = _safe_id(str(manifest.get('project_id', '')), 'PROJECT_ID')
    vault_id = _safe_id(str(manifest.get('vault_id', '')), 'VAULT_ID')
    if manifest.get('integrity') != 'VERIFIED':
        raise BackupVaultError('BACKUP_NOT_VERIFIED')

    fm_info = manifest.get('files_manifest') or {}
    if fm_info.get('path') != FILES_MANIFEST_NAME:
        raise BackupVaultError('BACKUP_FILES_MANIFEST_PATH_INVALID')
    fm_sha_expected = _safe_sha256(str(fm_info.get('sha256', '')), 'FILES_MANIFEST_SHA256')
    files_manifest_path = within(sdir, FILES_MANIFEST_NAME)
    if not files_manifest_path.is_file():
        raise BackupVaultError('BACKUP_FILES_MANIFEST_MISSING')
    files_doc = read_json(files_manifest_path, limit=MAX_MANIFEST_BYTES, expected_sha256=fm_sha_expected)
    if (not isinstance(files_doc, dict)
            or files_doc.get('schema') != FILES_SCHEMA
            or files_doc.get('tree_hash_version') != TREE_HASH_VERSION):
        raise BackupVaultError('BACKUP_FILES_MANIFEST_SCHEMA_INVALID')

    raw_files = files_doc.get('files')
    raw_empty = files_doc.get('empty_dirs', [])
    if not isinstance(raw_files, list) or not isinstance(raw_empty, list):
        raise BackupVaultError('BACKUP_FILES_MANIFEST_INVALID')

    if len(raw_files) > int(max_files):
        raise BackupVaultError(f'EXTRACT_LIMIT_EXCEEDED: file_count={len(raw_files)} > {max_files}')

    expected_files: dict[str, tuple[int, str]] = {}
    expected_empty: set[str] = set()
    seen_cf: set[str] = set()
    file_cf_set: set[str] = set()
    dir_prefixes_cf: set[str] = set()
    declared_total_bytes = 0

    for item in raw_files:
        if not isinstance(item, dict):
            raise BackupVaultError('BACKUP_FILES_ENTRY_INVALID')
        rel = _safe_rel_path(item.get('relative_path'))
        size = item.get('bytes')
        if type(size) is not int or size < 0:
            raise BackupVaultError('BACKUP_FILES_SIZE_INVALID')
        if size > int(max_file_bytes):
            raise BackupVaultError(f'EXTRACT_LIMIT_EXCEEDED: file {rel} bytes={size} > {max_file_bytes}')
        declared_total_bytes += size
        if declared_total_bytes > int(max_total_bytes):
            raise BackupVaultError(f'EXTRACT_LIMIT_EXCEEDED: total_bytes={declared_total_bytes} > {max_total_bytes}')
        sha = _safe_sha256(str(item.get('sha256', '')), 'FILE_SHA256')
        key = unicodedata.normalize('NFC', rel).casefold()
        if key in seen_cf:
            raise BackupVaultError(f'BACKUP_PATH_COLLISION: {rel}')
        seen_cf.add(key)
        file_cf_set.add(key)
        parts = rel.split('/')
        for i in range(1, len(parts)):
            dir_prefixes_cf.add(unicodedata.normalize('NFC', '/'.join(parts[:i])).casefold())
        expected_files[rel] = (size, sha)

    for raw_dir in raw_empty:
        rel_dir = _safe_rel_path(raw_dir)
        key = unicodedata.normalize('NFC', rel_dir).casefold()
        if key in seen_cf:
            raise BackupVaultError(f'BACKUP_PATH_COLLISION: {rel_dir}')
        seen_cf.add(key)
        parts = rel_dir.split('/')
        for i in range(1, len(parts) + 1):
            dir_prefixes_cf.add(unicodedata.normalize('NFC', '/'.join(parts[:i])).casefold())
        expected_empty.add(rel_dir)

    if file_cf_set & dir_prefixes_cf:
        raise BackupVaultError('BACKUP_PATH_FILE_DIR_COLLISION')

    recomputed_tree_hash = compute_tree_hash(raw_files, raw_empty)
    source_hashes = manifest.get('source_hashes') or {}
    if (source_hashes.get('copied') != recomputed_tree_hash
            or source_hashes.get('before') != recomputed_tree_hash
            or source_hashes.get('after') != recomputed_tree_hash):
        raise BackupVaultError('BACKUP_TREE_HASH_MISMATCH')

    payload_info = manifest.get('payload') or {}
    if payload_info.get('path') != PAYLOAD_NAME:
        raise BackupVaultError('BACKUP_PAYLOAD_PATH_INVALID')
    expected_payload_sha = _safe_sha256(str(payload_info.get('sha256', '')), 'PAYLOAD_SHA256')
    expected_payload_bytes = payload_info.get('bytes')
    payload_path = within(sdir, PAYLOAD_NAME)
    if not payload_path.is_file():
        raise BackupVaultError('BACKUP_PAYLOAD_MISSING')
    actual_payload_bytes = payload_path.stat().st_size
    if type(expected_payload_bytes) is not int or actual_payload_bytes != expected_payload_bytes:
        raise BackupVaultError('BACKUP_PAYLOAD_SIZE_MISMATCH')
    actual_payload_sha = digest(payload_path)
    if actual_payload_sha != expected_payload_sha:
        raise BackupVaultError('BACKUP_PAYLOAD_SHA256_MISMATCH')

    # Inspect and hash every ZIP member with strict bounds & symlink/collision checks.
    seen_zip_files: set[str] = set()
    seen_zip_cf: set[str] = set()
    seen_zip_dirs: set[str] = set()
    streamed_total = 0

    try:
        with zipfile.ZipFile(os.fspath(_FilePath(payload_path)), mode='r') as zf:
            infos = zf.infolist()
            if sum(1 for zi in infos if not zi.is_dir()) > int(max_files):
                raise BackupVaultError('EXTRACT_LIMIT_EXCEEDED: zip file count')
            for zi in infos:
                _check_cancel(cancel)
                mode = (zi.external_attr >> 16) & 0o170000
                if stat.S_ISLNK(mode):
                    raise BackupVaultError(f'BACKUP_ZIP_SYMLINK_REJECTED: {zi.filename!r}')
                if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise BackupVaultError(f'BACKUP_ZIP_SPECIAL_MODE_REJECTED: {zi.filename!r}')

                if zi.is_dir():
                    rel_dir = _safe_rel_path(zi.filename, allow_trailing_slash=True)
                    seen_zip_dirs.add(rel_dir)
                    continue

                rel = _safe_rel_path(zi.filename)
                key = unicodedata.normalize('NFC', rel).casefold()
                if key in seen_zip_cf:
                    raise BackupVaultError(f'BACKUP_ZIP_PATH_COLLISION: {rel}')
                seen_zip_cf.add(key)

                if rel not in expected_files:
                    raise BackupVaultError(f'BACKUP_ZIP_EXTRA_ENTRY: {rel}')
                exp_size, exp_sha = expected_files[rel]

                h = hashlib.sha256()
                actual_size = 0
                with zf.open(zi, 'r') as member:
                    while True:
                        _check_cancel(cancel)
                        chunk = member.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        actual_size += len(chunk)
                        streamed_total += len(chunk)
                        if actual_size > int(max_file_bytes) or streamed_total > int(max_total_bytes):
                            raise BackupVaultError(f'EXTRACT_LIMIT_EXCEEDED: {rel}')
                        if actual_size > exp_size:
                            raise BackupVaultError(f'BACKUP_ZIP_MEMBER_SIZE_MISMATCH: {rel}')
                        h.update(chunk)
                if actual_size != exp_size or h.hexdigest() != exp_sha:
                    raise BackupVaultError(f'BACKUP_ZIP_MEMBER_HASH_MISMATCH: {rel}')
                seen_zip_files.add(rel)
    except zipfile.BadZipFile as exc:
        raise BackupVaultError('BACKUP_BAD_ZIP') from exc

    if seen_zip_files != set(expected_files):
        missing = sorted(set(expected_files) - seen_zip_files)
        raise BackupVaultError(f'BACKUP_ZIP_MISSING_ENTRY: {missing[0]}')

    return {
        'ok': True,
        'integrity': 'VERIFIED',
        'backup_id': backup_id,
        'project_id': project_id,
        'vault_id': vault_id,
        'file_count': len(expected_files),
        'empty_dir_count': len(expected_empty),
        'total_bytes': streamed_total,
        'payload_bytes': actual_payload_bytes,
        'payload_sha256': actual_payload_sha,
        'manifest_sha256': digest(manifest_path),
        'source_tree_sha256': recomputed_tree_hash,
        'expected_files': expected_files,
        'expected_empty': sorted(expected_empty),
        'manifest': manifest,
        'payload_path': payload_path,
    }


def verify_backup_dir(
    snapshot_dir: str | Path,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    cancel=None,
) -> dict:
    """Verify a standalone snapshot directory without needing ``vault.sqlite`` or source."""
    try:
        info = _validate_snapshot_internal(
            Path(snapshot_dir),
            max_files=max_files,
            max_total_bytes=max_total_bytes,
            max_file_bytes=max_file_bytes,
            cancel=cancel,
        )
        return {
            'ok': True,
            'integrity': 'VERIFIED',
            'backup_id': info['backup_id'],
            'project_id': info['project_id'],
            'vault_id': info['vault_id'],
            'file_count': info['file_count'],
            'empty_dir_count': info['empty_dir_count'],
            'total_bytes': info['total_bytes'],
            'payload_bytes': info['payload_bytes'],
            'source_tree_sha256': info['source_tree_sha256'],
            'manifest': info['manifest'],
            'errors': [],
        }
    except (BackupVaultError, ValueError, OSError) as exc:
        msg = str(exc)
        code = msg.split(':', 1)[0].strip() if ':' in msg else msg
        return {
            'ok': False,
            'integrity': 'CORRUPTED',
            'error_code': code,
            'error': msg,
            'errors': [msg],
        }


def extract_backup(
    snapshot_dir: str | Path,
    target_dir: str | Path,
    *,
    workspace: str | Path | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    cancel=None,
    on_progress=None,
) -> dict:
    """Safely verify and extract a snapshot into a new empty directory.

    Works standalone even when ``vault.sqlite`` and the original source project
    are absent. Never writes outside ``target_dir``, never overwrites an existing
    non-empty directory, and preserves the archive untouched on any error.
    """
    _check_cancel(cancel)
    sdir = _no_links(_FilePath(snapshot_dir).resolve())
    tdir = _no_links(_FilePath(target_dir).resolve())

    overlap_pairs: list[tuple[str, Path]] = [('snapshot', sdir), ('target', tdir)]
    ws_resolved: Path | None = None
    if workspace is not None:
        ws_resolved = _source_path(workspace)
        overlap_pairs.append(('workspace', ws_resolved))
    _check_no_overlap(overlap_pairs)

    if tdir.exists():
        if not tdir.is_dir():
            raise BackupVaultError('EXTRACT_TARGET_NOT_DIR')
        if any(tdir.iterdir()):
            raise BackupVaultError('EXTRACT_TARGET_NOT_EMPTY')
        preexisting_empty_target = True
    else:
        preexisting_empty_target = False

    # Validate archive, manifest, limits, symlinks, paths, and hashes BEFORE creating target.
    _emit_progress(on_progress, stage='verify', message='Проверка целостности архива перед извлечением…')
    info = _validate_snapshot_internal(
        sdir,
        max_files=max_files,
        max_total_bytes=max_total_bytes,
        max_file_bytes=max_file_bytes,
        cancel=cancel,
    )

    tdir.parent.mkdir(parents=True, exist_ok=True)
    staging = _FilePath(tdir.parent) / f'.extract_{uuid.uuid4().hex}'
    staging.mkdir(parents=True, exist_ok=False)
    published = False
    expected_files = info['expected_files']
    expected_empty = info['expected_empty']

    try:
        total_files = max(1, len(expected_files))
        _emit_progress(on_progress, stage='extract', current=0, total=len(expected_files),
                       message='Извлечение файлов копии…')

        with zipfile.ZipFile(os.fspath(_FilePath(info['payload_path'])), mode='r') as zf:
            idx = 0
            for zi in zf.infolist():
                _check_cancel(cancel)
                if zi.is_dir():
                    continue
                rel = _safe_rel_path(zi.filename)
                exp_size, exp_sha = expected_files[rel]
                dest = within(staging, rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                no_links(dest.parent)
                h = hashlib.sha256()
                written = 0
                with zf.open(zi, 'r') as reader, open(os.fspath(_FilePath(dest)), 'wb') as writer:
                    while True:
                        _check_cancel(cancel)
                        chunk = reader.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > exp_size or written > int(max_file_bytes):
                            raise BackupVaultError(f'EXTRACT_LIMIT_EXCEEDED: {rel}')
                        writer.write(chunk)
                        h.update(chunk)
                    writer.flush()
                if written != exp_size or h.hexdigest() != exp_sha:
                    raise BackupVaultError(f'EXTRACT_VERIFY_MISMATCH: {rel}')
                idx += 1
                _emit_progress(on_progress, stage='extract', current=idx, total=total_files, file=rel)

        for rel_dir in expected_empty:
            _check_cancel(cancel)
            empty_dest = within(staging, rel_dir)
            empty_dest.mkdir(parents=True, exist_ok=True)

        # Post-extract full disk verification of every extracted file.
        _emit_progress(on_progress, stage='verify_extracted', message='Контрольная сверка извлечённых файлов…')
        for rel, (exp_size, exp_sha) in expected_files.items():
            _check_cancel(cancel)
            dest = within(staging, rel)
            if not dest.is_file() or dest.stat().st_size != exp_size or digest(dest) != exp_sha:
                raise BackupVaultError(f'EXTRACT_POST_VERIFY_FAILED: {rel}')

        if preexisting_empty_target:
            # Target existed and was empty; remove empty shell right before atomic rename.
            if any(tdir.iterdir()):
                raise BackupVaultError('EXTRACT_TARGET_NOT_EMPTY')
            tdir.rmdir()
        _rename_with_retry(staging, tdir)
        published = True

        verified_utc = _utc_now()
        if ws_resolved is not None:
            _record_restore_verification(
                ws_resolved, info['backup_id'],
                target_dir=str(tdir),
                verified_utc=verified_utc,
                snapshot_dir=sdir,
            )

        return {
            'ok': True,
            'backup_id': info['backup_id'],
            'project_id': info['project_id'],
            'target_dir': str(tdir),
            'extracted_files': len(expected_files),
            'empty_dirs': len(expected_empty),
            'total_bytes': info['total_bytes'],
            'restore_status': 'EXTRACT_VERIFIED',
            'verified_utc': verified_utc,
        }
    finally:
        if not published and staging.exists():
            _rmtree_safe(staging)


def _record_restore_verification(
    workspace: Path,
    backup_id: str,
    *,
    target_dir: str,
    verified_utc: str,
    snapshot_dir: Path | None = None,
) -> None:
    event_id = uuid.uuid4().hex
    payload = {
        'restore_status': 'EXTRACT_VERIFIED',
        'verified_utc': verified_utc,
        'target_dir': target_dir,
        'tool_version': _tool_version(),
    }
    vault_root_str: str | None = None
    with closing(_connect_db(workspace)) as db, db:
        row = db.execute('SELECT vault_root FROM backups WHERE backup_id = ?', (backup_id,)).fetchone()
        if row is None:
            return
        vault_root_str = row['vault_root']
        db.execute(
            '''UPDATE backups SET restore_status = 'EXTRACT_VERIFIED', restore_verified_utc = ?
               WHERE backup_id = ?''',
            (verified_utc, backup_id),
        )
        db.execute(
            '''INSERT OR IGNORE INTO backup_events (event_id, backup_id, event_type, created_utc, payload_json)
               VALUES (?, ?, 'RESTORE_VERIFIED', ?, ?)''',
            (event_id, backup_id, verified_utc, _compact_json(payload)),
        )
    if vault_root_str:
        _write_vault_event(Path(vault_root_str), {
            'schema': EVENT_SCHEMA,
            'event_id': event_id,
            'backup_id': backup_id,
            'event_type': 'RESTORE_VERIFIED',
            'created_utc': verified_utc,
            'payload': payload,
        })


def _compact_json(value: dict) -> str:
    import json
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


# ---------------------------------------------------------------------------
# Catalog queries, separate RAW status, and crash/orphan reconciliation
# ---------------------------------------------------------------------------

def set_backup_raw_status(
    workspace: str | Path,
    backup_id: str,
    raw_status: str,
    *,
    raw_version_id: str | None = None,
    receipt_sha256: str | None = None,
    error_summary: str = '',
    raw_job_id: str | None = None,
    raw_completeness: str | None = None,
    raw_profile: str | None = None,
    raw_destination: str | None = None,
    raw_project_pack_id: str | None = None,
) -> dict:
    """Update derived RAW status for a backup without ever affecting archive integrity."""
    if raw_status not in RAW_STATES:
        raise BackupVaultError(f'BACKUP_RAW_STATUS_INVALID: {raw_status!r}')
    comp = str(raw_completeness or 'UNKNOWN').strip().upper()
    if comp not in COMPLETENESS_STATES:
        raise BackupVaultError(f'BACKUP_RAW_COMPLETENESS_INVALID: {raw_completeness!r}')
    prof = str(raw_profile).strip().upper() if raw_profile else None
    ws = _source_path(workspace)
    now = _utc_now()
    event_id = uuid.uuid4().hex
    payload = {
        'raw_status': raw_status,
        'raw_job_id': raw_job_id,
        'raw_version_id': raw_version_id,
        'raw_receipt_sha256': receipt_sha256,
        'raw_completeness': comp,
        'raw_profile': prof,
        'raw_destination': str(raw_destination) if raw_destination else None,
        'raw_project_pack_id': raw_project_pack_id,
        'raw_error': str(error_summary or '')[:1024],
    }
    vault_root_str: str | None = None
    with closing(_connect_db(ws)) as db, db:
        row = db.execute('SELECT * FROM backups WHERE backup_id = ?', (backup_id,)).fetchone()
        if row is None:
            raise BackupVaultError(f'BACKUP_NOT_FOUND: {backup_id}')
        vault_root_str = row['vault_root']
        db.execute(
            '''UPDATE backups
               SET raw_status = ?, raw_job_id = ?, raw_version_id = ?, raw_receipt_sha256 = ?,
                   raw_completeness = ?, raw_profile = ?, raw_destination = ?,
                   raw_project_pack_id = ?, raw_error = ?
               WHERE backup_id = ?''',
            (
                raw_status,
                raw_job_id,
                raw_version_id,
                receipt_sha256,
                comp,
                prof,
                payload['raw_destination'],
                raw_project_pack_id,
                payload['raw_error'],
                backup_id,
            ),
        )
        db.execute(
            '''INSERT OR IGNORE INTO backup_events (event_id, backup_id, event_type, created_utc, payload_json)
               VALUES (?, ?, 'RAW_STATUS', ?, ?)''',
            (event_id, backup_id, now, _compact_json(payload)),
        )
        updated = _row_to_backup_dict(db.execute('SELECT * FROM backups WHERE backup_id = ?', (backup_id,)).fetchone())
    if vault_root_str:
        _write_vault_event(Path(vault_root_str), {
            'schema': EVENT_SCHEMA,
            'event_id': event_id,
            'backup_id': backup_id,
            'event_type': 'RAW_STATUS',
            'created_utc': now,
            'payload': payload,
        })
    return updated


def get_backup(workspace: str | Path, backup_id: str) -> dict | None:
    """Return one backup record from local ``vault.sqlite``, or ``None`` if absent."""
    ws = _source_path(workspace)
    with closing(_connect_db(ws)) as db:
        row = db.execute('SELECT * FROM backups WHERE backup_id = ?', (str(backup_id),)).fetchone()
    return _row_to_backup_dict(row) if row is not None else None


def list_backups(
    workspace: str | Path,
    vault_root: str | Path | None = None,
    *,
    project_id: str | None = None,
) -> list[dict]:
    """List backups from local ``workspace/state/backups/vault.sqlite`` (newest first)."""
    ws = _source_path(workspace)
    clauses: list[str] = []
    params: list[object] = []

    if vault_root is not None:
        vroot = _no_links(_FilePath(vault_root).resolve())
        marker = vroot / VAULT_MARKER
        if marker.is_file():
            doc = read_json(marker)
            vid = doc.get('vault_id')
            if isinstance(vid, str) and vid:
                clauses.append('vault_id = ?')
                params.append(vid)
        else:
            clauses.append('vault_root = ?')
            params.append(str(vroot))

    if project_id is not None:
        clauses.append('project_id = ?')
        params.append(str(project_id))

    where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
    with closing(_connect_db(ws)) as db:
        rows = db.execute(
            f'SELECT * FROM backups{where} ORDER BY created_utc DESC, backup_id DESC',
            params,
        ).fetchall()
    return [_row_to_backup_dict(r) for r in rows]


def verify_and_update_backup(workspace: str | Path, backup_id: str, *, cancel=None) -> dict:
    """Verify a registered backup on disk and persist updated integrity in local SQLite."""
    ws = _source_path(workspace)
    with closing(_connect_db(ws)) as db:
        row = db.execute('SELECT * FROM backups WHERE backup_id = ?', (backup_id,)).fetchone()
        if row is None:
            raise BackupVaultError(f'BACKUP_NOT_FOUND: {backup_id}')
        snap_dir = Path(row['snapshot_dir'])
    result = verify_backup_dir(snap_dir, cancel=cancel)
    with closing(_connect_db(ws)) as db, db:
        db.execute(
            'UPDATE backups SET integrity = ? WHERE backup_id = ?',
            (result['integrity'], backup_id),
        )
    return result


def reconcile_vault(workspace: str | Path, vault_root: str | Path) -> dict:
    """Reconcile vault storage with local ``vault.sqlite`` on startup or recovery.

    - Imports valid published orphan snapshots idempotently (once per ``backup_id``).
    - Separates incomplete ``.staging_*`` directories from history without deleting them.
    - Replays immutable vault events (restore verification, RAW status) after DB loss.
    - Marks corrupted snapshots explicitly as ``CORRUPTED`` instead of hiding them.
    """
    ws = source_path(workspace)
    vault = no_links(_FilePath(vault_root).resolve())
    _check_no_overlap([('workspace', ws), ('vault', vault)])
    if not vault.exists():
        return {
            'vault_id': None,
            'vault_root': str(vault),
            'imported': 0,
            'corrupted': 0,
            'already_registered': 0,
            'incomplete_staging': [],
            'events_replayed': 0,
            'is_owner': False,
        }

    vault_info = initialise_vault(ws, vault, allow_foreign_read=True)
    vault_id = vault_info['vault_id']
    snapshots_root = vault / 'snapshots'
    incomplete_staging: list[str] = []
    imported = 0
    corrupted = 0
    already_registered = 0
    events_replayed = 0

    candidates: list[Path] = []
    if snapshots_root.is_dir():
        for entry in sorted(snapshots_root.iterdir()):
            if entry.name.startswith('.staging_'):
                incomplete_staging.append(str(entry))
                continue
            if not entry.is_dir():
                continue
            for snap in sorted(entry.iterdir()):
                if snap.name.startswith('.staging_'):
                    incomplete_staging.append(str(snap))
                    continue
                if snap.is_dir():
                    candidates.append(snap)

    with closing(_connect_db(ws)) as db:
        existing_ids = {r['backup_id'] for r in db.execute('SELECT backup_id FROM backups').fetchall()}

        for snap_dir in candidates:
            manifest_path = snap_dir / MANIFEST_NAME
            if not manifest_path.is_file():
                incomplete_staging.append(str(snap_dir))
                continue
            try:
                manifest = read_json(manifest_path, limit=MAX_MANIFEST_BYTES)
            except (OSError, ValueError):
                corrupted += 1
                continue
            bid = manifest.get('backup_id')
            if not isinstance(bid, str) or not _SAFE_ID_RE.fullmatch(bid):
                corrupted += 1
                continue

            ver = verify_backup_dir(snap_dir)
            if bid in existing_ids:
                already_registered += 1
                new_integrity = 'VERIFIED' if ver['ok'] else 'CORRUPTED'
                with db:
                    db.execute(
                        'UPDATE backups SET integrity = ?, snapshot_dir = ? WHERE backup_id = ?',
                        (new_integrity, str(snap_dir), bid),
                    )
                if not ver['ok']:
                    corrupted += 1
                continue

            if not ver['ok']:
                corrupted += 1
                sd = manifest.get('source_descriptor') or {}
                pl = manifest.get('payload') or {}
                sh = manifest.get('source_hashes') or {}
                pid = str(manifest.get('project_id') or '')
                if _SAFE_ID_RE.fullmatch(pid):
                    display = str(manifest.get('display_name') or Path(sd.get('path', pid)).stem or pid)
                    with db:
                        db.execute(
                            '''INSERT OR IGNORE INTO backups (
                                backup_id, vault_id, vault_root, project_id, parent_backup_id,
                                display_name, environment, source_path, source_boundary, source_identity,
                                project_pack_id, source_origin, artifact_type, created_utc,
                                integrity, completeness, restore_status, raw_status, raw_error,
                                snapshot_dir, payload_bytes, uncompressed_bytes, file_count, empty_dir_count,
                                source_tree_sha256, payload_sha256, manifest_sha256, tool_version
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'CORRUPTED', ?, 'NOT_TESTED', 'NONE', '', ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                            (
                                bid,
                                str(manifest.get('vault_id') or vault_id),
                                str(vault),
                                pid,
                                manifest.get('parent_backup_id'),
                                display[:256],
                                str(manifest.get('environment') or 'UNKNOWN'),
                                str(sd.get('path') or ''),
                                str(sd.get('boundary') or 'UNKNOWN'),
                                str(manifest.get('source_identity') or ''),
                                manifest.get('project_pack_id'),
                                str(manifest.get('source_origin') or 'orphan_import'),
                                str(manifest.get('artifact_type') or 'PROJECT_ARCHIVE'),
                                str(manifest.get('created_utc') or _utc_now()),
                                str(manifest.get('completeness') or 'UNKNOWN'),
                                str(snap_dir),
                                int(pl.get('bytes') or 0),
                                int(pl.get('uncompressed_bytes') or 0),
                                int(pl.get('file_count') or 0),
                                int(pl.get('empty_dir_count') or 0),
                                str(sh.get('copied') or ''),
                                str(pl.get('sha256') or ''),
                                digest(manifest_path),
                                str(manifest.get('tool_version') or ''),
                            ),
                        )
                    existing_ids.add(bid)
                continue

            m = ver['manifest']
            sd = m.get('source_descriptor') or {}
            pl = m.get('payload') or {}
            sh = m.get('source_hashes') or {}
            display = str(m.get('display_name') or Path(sd.get('path', m['project_id'])).stem or m['project_id'])
            with db:
                db.execute(
                    '''INSERT OR IGNORE INTO backups (
                        backup_id, vault_id, vault_root, project_id, parent_backup_id,
                        display_name, environment, source_path, source_boundary, source_identity,
                        project_pack_id, source_origin, artifact_type, created_utc,
                        integrity, completeness, restore_status, raw_status, raw_error,
                        snapshot_dir, payload_bytes, uncompressed_bytes, file_count, empty_dir_count,
                        source_tree_sha256, payload_sha256, manifest_sha256, tool_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'VERIFIED', ?, 'NOT_TESTED', 'NONE', '', ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                    (
                        bid,
                        str(m.get('vault_id') or vault_id),
                        str(vault),
                        str(m['project_id']),
                        m.get('parent_backup_id'),
                        display[:256],
                        str(m.get('environment') or 'UNKNOWN'),
                        str(sd.get('path') or ''),
                        str(sd.get('boundary') or 'UNKNOWN'),
                        str(m.get('source_identity') or ''),
                        m.get('project_pack_id'),
                        str(m.get('source_origin') or 'orphan_import'),
                        str(m.get('artifact_type') or 'PROJECT_ARCHIVE'),
                        str(m.get('created_utc') or _utc_now()),
                        str(m.get('completeness') or 'COMPLETE'),
                        str(snap_dir),
                        int(pl.get('bytes') or 0),
                        int(pl.get('uncompressed_bytes') or 0),
                        int(pl.get('file_count') or 0),
                        int(pl.get('empty_dir_count') or 0),
                        str(sh.get('copied') or ''),
                        str(pl.get('sha256') or ''),
                        digest(manifest_path),
                        str(m.get('tool_version') or ''),
                    ),
                )
            existing_ids.add(bid)
            imported += 1

        # Replay immutable vault event files in chronological order.
        events_dir = vault / 'events'
        if events_dir.is_dir():
            event_docs = []
            for epath in sorted(events_dir.glob('*.json')):
                if epath.name == JOURNAL_HEAD_NAME:
                    continue
                try:
                    edoc = read_json(epath)
                    if edoc.get('schema') == EVENT_SCHEMA:
                        event_docs.append(edoc)
                except (OSError, ValueError):
                    continue
            event_docs.sort(key=lambda d: (str(d.get('created_utc', '')), str(d.get('event_id', ''))))
            for edoc in event_docs:
                eid = edoc.get('event_id')
                bid = edoc.get('backup_id')
                etype = edoc.get('event_type')
                payload = edoc.get('payload') or {}
                if not isinstance(eid, str) or bid not in existing_ids:
                    continue
                exists = db.execute('SELECT 1 FROM backup_events WHERE event_id = ?', (eid,)).fetchone()
                if exists is not None:
                    continue
                with db:
                    db.execute(
                        '''INSERT OR IGNORE INTO backup_events (event_id, backup_id, event_type, created_utc, payload_json)
                           VALUES (?, ?, ?, ?, ?)''',
                        (eid, bid, str(etype), str(edoc.get('created_utc') or ''), _compact_json(payload)),
                    )
                    if etype == 'RESTORE_VERIFIED' and payload.get('restore_status') in RESTORE_STATES:
                        db.execute(
                            'UPDATE backups SET restore_status = ?, restore_verified_utc = ? WHERE backup_id = ?',
                            (payload['restore_status'], payload.get('verified_utc'), bid),
                        )
                    elif etype == 'RAW_STATUS' and payload.get('raw_status') in RAW_STATES:
                        comp = str(payload.get('raw_completeness') or 'UNKNOWN').upper()
                        if comp not in COMPLETENESS_STATES:
                            comp = 'UNKNOWN'
                        db.execute(
                            '''UPDATE backups
                               SET raw_status = ?, raw_job_id = ?, raw_version_id = ?,
                                   raw_receipt_sha256 = ?, raw_completeness = ?, raw_profile = ?,
                                   raw_destination = ?, raw_project_pack_id = ?, raw_error = ?
                               WHERE backup_id = ?''',
                            (
                                payload['raw_status'],
                                payload.get('raw_job_id'),
                                payload.get('raw_version_id'),
                                payload.get('raw_receipt_sha256'),
                                comp,
                                payload.get('raw_profile'),
                                payload.get('raw_destination'),
                                payload.get('raw_project_pack_id'),
                                str(payload.get('raw_error') or ''),
                                bid,
                            ),
                        )
                    elif etype == 'FLAGS_UPDATED':
                        updates = []
                        vals = []
                        for col in ('pinned', 'is_program_baseline', 'is_params_baseline', 'is_mode_baseline', 'incident_locked'):
                            if col in payload:
                                updates.append(f'{col} = ?')
                                vals.append(1 if payload[col] else 0)
                        if 'note' in payload:
                            updates.append('note = ?')
                            vals.append(str(payload['note'] or '')[:1024])
                        if updates:
                            vals.append(bid)
                            db.execute(f"UPDATE backups SET {', '.join(updates)} WHERE backup_id = ?", vals)
                events_replayed += 1

        journal_status = _check_journal_health(vault, db, vault_id)

    return {
        'vault_id': vault_id,
        'vault_root': str(vault),
        'imported': imported,
        'corrupted': corrupted,
        'already_registered': already_registered,
        'incomplete_staging': incomplete_staging,
        'events_replayed': events_replayed,
        'journal_status': journal_status,
        'is_owner': vault_info['is_owner'],
    }


# ---------------------------------------------------------------------------
# Stage B2: Change detector, batch backup, pinning/baselines, auto-backup & retention
# ---------------------------------------------------------------------------

def _scan_container_metadata(container: Path, *, single_file: bool = False, cancel=None) -> dict:
    """Cheap metadata-only scan (sizes, paths, mtimes); NEVER proves byte equality."""
    root = _no_links(_FilePath(container).resolve())
    entries: list[tuple[str, int, int]] = []
    empty_dirs: list[str] = []
    max_mtime_ns = 0
    total_bytes = 0

    if single_file or root.is_file():
        _check_cancel(cancel)
        st = root.stat()
        rel = _safe_rel_path(root.name)
        entries.append((rel, int(st.st_size), int(st.st_mtime_ns)))
        max_mtime_ns = int(st.st_mtime_ns)
        total_bytes = int(st.st_size)
    else:
        for dirpath, dirnames, filenames in os.walk(os.fspath(root), topdown=True, followlinks=False):
            _check_cancel(cancel)
            dirnames.sort()
            filenames.sort()
            cur = _FilePath(dirpath)
            _no_links(cur)
            rel_dir_parts = cur.relative_to(root).parts
            if rel_dir_parts and not dirnames and not filenames:
                empty_dirs.append(_safe_rel_path('/'.join(rel_dir_parts)))
            for dname in dirnames:
                _no_links(cur / dname)
            for fname in filenames:
                _check_cancel(cancel)
                fpath = _no_links(cur / fname)
                st = fpath.stat()
                rel = _safe_rel_path('/'.join(fpath.relative_to(root).parts))
                sz = int(st.st_size)
                mt = int(st.st_mtime_ns)
                entries.append((rel, sz, mt))
                total_bytes += sz
                if mt > max_mtime_ns:
                    max_mtime_ns = mt

    entries.sort(key=lambda r: unicodedata.normalize('NFC', r[0]))
    empty_dirs.sort(key=lambda d: unicodedata.normalize('NFC', d))
    h = hashlib.sha256()
    h.update(b'meta-sig-v1\n')
    for rel, sz, mt in entries:
        h.update(f'F\t{unicodedata.normalize("NFC", rel)}\t{sz}\t{mt}\n'.encode('utf-8'))
    for d in empty_dirs:
        h.update(f'D\t{unicodedata.normalize("NFC", d)}\n'.encode('utf-8'))
    return {
        'file_count': len(entries),
        'empty_dir_count': len(empty_dirs),
        'total_bytes': total_bytes,
        'max_mtime_ns': max_mtime_ns,
        'meta_signature': h.hexdigest(),
    }


def _upsert_scan_cache(
    db: sqlite3.Connection,
    project_id: str,
    source_path_str: str,
    meta: dict,
    *,
    full_hash: str | None = None,
) -> None:
    now = _utc_now()
    if full_hash is not None:
        db.execute(
            '''INSERT INTO project_scan_cache (
                   project_id, source_path, file_count, total_bytes, max_mtime_ns,
                   meta_signature, last_checked_utc, last_full_tree_sha256, last_full_checked_utc
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(project_id) DO UPDATE SET
                   source_path = excluded.source_path,
                   file_count = excluded.file_count,
                   total_bytes = excluded.total_bytes,
                   max_mtime_ns = excluded.max_mtime_ns,
                   meta_signature = excluded.meta_signature,
                   last_checked_utc = excluded.last_checked_utc,
                   last_full_tree_sha256 = excluded.last_full_tree_sha256,
                   last_full_checked_utc = excluded.last_full_checked_utc''',
            (
                project_id, source_path_str, meta['file_count'], meta['total_bytes'],
                meta['max_mtime_ns'], meta['meta_signature'], now, full_hash, now,
            ),
        )
    else:
        db.execute(
            '''INSERT INTO project_scan_cache (
                   project_id, source_path, file_count, total_bytes, max_mtime_ns,
                   meta_signature, last_checked_utc
               ) VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(project_id) DO UPDATE SET
                   source_path = excluded.source_path,
                   file_count = excluded.file_count,
                   total_bytes = excluded.total_bytes,
                   max_mtime_ns = excluded.max_mtime_ns,
                   meta_signature = excluded.meta_signature,
                   last_checked_utc = excluded.last_checked_utc''',
            (
                project_id, source_path_str, meta['file_count'], meta['total_bytes'],
                meta['max_mtime_ns'], meta['meta_signature'], now,
            ),
        )


def detect_project_changes(
    workspace: str | Path,
    vault_root: str | Path | None,
    source: str | Path,
    *,
    project_pack_id: str | None = None,
    full_hash: bool = False,
    quiet_seconds: int | None = None,
    cancel=None,
) -> dict:
    """Detect whether a project changed since its latest verified backup.

    With ``full_hash=False`` returns ``METADATA_UNCHANGED`` (never claims byte-level
    proof). With ``full_hash=True`` computes full ``tree-sha256-v1`` and returns
    ``CONTENT_UNCHANGED`` or ``CONTENT_CHANGED``.
    """
    _check_cancel(cancel)
    ws = _source_path(workspace)
    src_path = Path(source)
    if not src_path.exists():
        return {'status': 'SOURCE_MISSING', 'source': str(source), 'changed': False}
    try:
        resolved = resolve_project_source(src_path)
    except BackupVaultError as exc:
        return {'status': 'UNSUPPORTED', 'source': str(source), 'error': str(exc), 'changed': False}

    container = resolved['container_root']
    single_file = bool(resolved['single_file'])
    project_id, _ = _project_id_for(resolved, project_pack_id)

    vault_id: str | None = None
    if vault_root is not None:
        vroot = _no_links(_FilePath(vault_root).resolve())
        marker = vroot / VAULT_MARKER
        if marker.is_file():
            try:
                vault_id = read_json(marker).get('vault_id')
            except (OSError, ValueError):
                vault_id = None

    with closing(_connect_db(ws)) as db:
        if vault_id:
            latest = db.execute(
                '''SELECT * FROM backups
                   WHERE project_id = ? AND vault_id = ? AND integrity = 'VERIFIED'
                   ORDER BY created_utc DESC, backup_id DESC LIMIT 1''',
                (project_id, vault_id),
            ).fetchone()
        else:
            latest = db.execute(
                '''SELECT * FROM backups
                   WHERE project_id = ? AND integrity = 'VERIFIED'
                   ORDER BY created_utc DESC, backup_id DESC LIMIT 1''',
                (project_id,),
            ).fetchone()
        cached = db.execute(
            'SELECT * FROM project_scan_cache WHERE project_id = ?',
            (project_id,),
        ).fetchone()

    try:
        meta = _scan_container_metadata(container, single_file=single_file, cancel=cancel)
    except PermissionError as exc:
        return {'status': 'ACCESS_ERROR', 'project_id': project_id, 'source': str(source), 'error': str(exc), 'changed': False}

    age_seconds = max(0.0, time.time() - (meta['max_mtime_ns'] / 1e9)) if meta['max_mtime_ns'] else 0.0
    in_quiet_wait = bool(quiet_seconds is not None and age_seconds < float(quiet_seconds))

    if latest is None:
        return {
            'status': 'NO_BACKUP_YET',
            'project_id': project_id,
            'source': str(resolved['descriptor_path']),
            'changed': True,
            'age_seconds': age_seconds,
            'in_quiet_wait': in_quiet_wait,
            'file_count': meta['file_count'],
            'total_bytes': meta['total_bytes'],
        }

    if full_hash:
        try:
            _, _, tree_hash = _read_container_tree(container, single_file=single_file, cancel=cancel)
        except BackupVaultError as exc:
            return {'status': 'ACCESS_ERROR', 'project_id': project_id, 'source': str(source), 'error': str(exc), 'changed': False}
        unchanged = (tree_hash == latest['source_tree_sha256'])
        with closing(_connect_db(ws)) as db, db:
            _upsert_scan_cache(db, project_id, str(resolved['descriptor_path']), meta, full_hash=tree_hash)
        return {
            'status': 'CONTENT_UNCHANGED' if unchanged else 'CONTENT_CHANGED',
            'project_id': project_id,
            'latest_backup_id': latest['backup_id'],
            'source': str(resolved['descriptor_path']),
            'changed': not unchanged,
            'age_seconds': age_seconds,
            'in_quiet_wait': in_quiet_wait,
            'file_count': meta['file_count'],
            'total_bytes': meta['total_bytes'],
        }

    if cached is not None and cached['last_full_tree_sha256'] == latest['source_tree_sha256']:
        meta_same = (cached['meta_signature'] == meta['meta_signature'])
    else:
        # Imported backup with no local scan cache yet: compare counts & uncompressed size conservatively.
        meta_same = (
            meta['file_count'] == int(latest['file_count'])
            and meta['total_bytes'] == int(latest['uncompressed_bytes'])
        )
        if meta_same:
            with closing(_connect_db(ws)) as db, db:
                _upsert_scan_cache(
                    db, project_id, str(resolved['descriptor_path']), meta,
                    full_hash=latest['source_tree_sha256'],
                )

    return {
        'status': 'METADATA_UNCHANGED' if meta_same else 'METADATA_CHANGED',
        'project_id': project_id,
        'latest_backup_id': latest['backup_id'],
        'source': str(resolved['descriptor_path']),
        'changed': not meta_same,
        'age_seconds': age_seconds,
        'in_quiet_wait': in_quiet_wait,
        'file_count': meta['file_count'],
        'total_bytes': meta['total_bytes'],
    }


def create_backups_batch(
    workspace: str | Path,
    vault_root: str | Path,
    items: list,
    *,
    source_origin: str = 'manual_batch',
    allow_duplicate: bool = False,
    mode: str = 'copy_only',
    destination: str | Path | None = None,
    tia_mode: str | None = None,
    stage_base: str | Path | None = None,
    cancel=None,
    on_progress=None,
) -> dict:
    """Create verified backups for multiple projects in sequence, isolating per-project errors.

    When ``mode == 'copy_raw'``, each newly published backup immediately queues a RAW
    export strictly from its isolated extracted archive without re-reading the live source.
    """
    if mode not in ('copy_only', 'copy_raw'):
        raise BackupVaultError(f'BACKUP_MODE_INVALID: {mode!r}')
    created: list[dict] = []
    no_changes: list[dict] = []
    deferred: list[dict] = []
    failed: list[dict] = []
    raw_queued: list[dict] = []
    raw_failed: list[dict] = []
    cancelled = False
    total = len(items)

    for idx, raw in enumerate(items, start=1):
        if cancel is not None and cancel():
            cancelled = True
            break
        if isinstance(raw, dict):
            src = raw.get('source') or raw.get('path')
            dname = raw.get('display_name') or raw.get('name')
            pack_id = raw.get('project_pack_id')
        else:
            src = raw
            dname = None
            pack_id = None
        _emit_progress(
            on_progress,
            stage='batch_item',
            batch_current=idx,
            batch_total=max(1, total),
            current=idx,
            total=max(1, total),
            source=str(src),
            display_name=dname or str(src),
        )
        def _item_progress(**ev):
            _emit_progress(
                on_progress,
                batch_current=idx,
                batch_total=max(1, total),
                display_name=dname or str(src),
                **ev,
            )
        try:
            res = create_backup_with_mode(
                workspace,
                vault_root,
                src,
                display_name=dname,
                project_pack_id=pack_id,
                source_origin=source_origin,
                allow_duplicate=allow_duplicate,
                mode=mode,
                destination=destination,
                tia_mode=tia_mode,
                stage_base=stage_base,
                cancel=cancel,
                on_progress=_item_progress if on_progress is not None else None,
            )
            if res.get('status') == 'NO_CHANGES':
                no_changes.append(res)
            else:
                created.append(res)
            if res.get('raw_job_id') and res.get('raw_status') == 'QUEUED':
                raw_queued.append(res)
            elif res.get('raw_queue_error'):
                raw_failed.append({
                    'backup_id': res.get('backup_id'),
                    'display_name': dname or str(src),
                    'error': res['raw_queue_error'],
                })
        except BackupVaultError as exc:
            if str(exc) == 'BACKUP_CANCELLED':
                cancelled = True
                break
            failed.append({'source': str(src), 'display_name': dname or str(src), 'error': str(exc)})
        except (OSError, ValueError) as exc:
            failed.append({'source': str(src), 'display_name': dname or str(src), 'error': str(exc)})

    return {
        'status': 'CANCELLED' if cancelled else 'COMPLETED',
        'mode': mode,
        'created': created,
        'no_changes': no_changes,
        'deferred': deferred,
        'failed': failed,
        'raw_queued': raw_queued,
        'raw_failed': raw_failed,
        'cancelled': cancelled,
        'total': total,
    }


def set_backup_flags(
    workspace: str | Path,
    backup_id: str,
    *,
    pinned: bool = ...,
    is_program_baseline: bool = ...,
    is_params_baseline: bool = ...,
    is_mode_baseline: bool = ...,
    incident_locked: bool = ...,
    note: str = ...,
) -> dict:
    """Update independent retention-pin, baseline flags, and note, mirroring to vault events."""
    ws = _source_path(workspace)
    now = _utc_now()
    event_id = uuid.uuid4().hex
    payload: dict = {}
    updates: list[str] = []
    values: list[object] = []

    flag_specs = (
        ('pinned', pinned),
        ('is_program_baseline', is_program_baseline),
        ('is_params_baseline', is_params_baseline),
        ('is_mode_baseline', is_mode_baseline),
        ('incident_locked', incident_locked),
    )
    for col, val in flag_specs:
        if val is not ...:
            bval = bool(val)
            payload[col] = bval
            updates.append(f'{col} = ?')
            values.append(1 if bval else 0)
    if note is not ...:
        clean_note = str(note or '')[:1024]
        payload['note'] = clean_note
        updates.append('note = ?')
        values.append(clean_note)

    vault_root_str: str | None = None
    with _RETENTION_LOCK:
        with closing(_connect_db(ws)) as db, db:
            row = db.execute('SELECT * FROM backups WHERE backup_id = ?', (backup_id,)).fetchone()
            if row is None:
                raise BackupVaultError(f'BACKUP_NOT_FOUND: {backup_id}')
            vault_root_str = row['vault_root']
            if updates:
                db.execute(
                    f"UPDATE backups SET {', '.join(updates)} WHERE backup_id = ?",
                    (*values, backup_id),
                )
                db.execute(
                    '''INSERT OR IGNORE INTO backup_events (event_id, backup_id, event_type, created_utc, payload_json)
                       VALUES (?, ?, 'FLAGS_UPDATED', ?, ?)''',
                    (event_id, backup_id, now, _compact_json(payload)),
                )
            updated = _row_to_backup_dict(db.execute('SELECT * FROM backups WHERE backup_id = ?', (backup_id,)).fetchone())
        if updates and vault_root_str:
            _write_vault_event(Path(vault_root_str), {
                'schema': EVENT_SCHEMA,
                'event_id': event_id,
                'backup_id': backup_id,
                'event_type': 'FLAGS_UPDATED',
                'created_utc': now,
                'payload': payload,
            })
    return updated


def _parse_iso_utc(raw: str) -> datetime:
    try:
        dt = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return datetime.now(timezone.utc)


def _evaluate_retention_locked(
    workspace: str | Path,
    vault_root: str | Path,
    *,
    keep_days: int | None = None,
    min_keep_per_project: int | None = None,
    max_vault_bytes: int | None = None,
) -> dict:
    """Compute protected vs eligible-for-deletion backups under strict B05 safety gates."""
    from .settings import load_settings

    ws = _source_path(workspace)
    vault = _no_links(_FilePath(vault_root).resolve())
    _check_no_overlap([('workspace', ws), ('vault', vault)])
    if not vault.is_dir():
        raise BackupVaultError('VAULT_OFFLINE')

    # Require confirmed write ownership (blocks foreign vaults immediately).
    vault_info = initialise_vault(ws, vault, allow_foreign_read=False)
    vault_id = vault_info['vault_id']

    snapshots_root = vault / 'snapshots'
    if snapshots_root.exists():
        try:
            list(snapshots_root.iterdir())
        except OSError as exc:
            raise BackupVaultError('RETENTION_PARTIAL_SCAN') from exc

    policy = dict(load_settings(ws).plc_backup_policy)
    eff_keep_days = int(policy['keep_days'] if keep_days is None else keep_days)
    eff_min_keep = max(1, int(policy['min_keep_per_project'] if min_keep_per_project is None else min_keep_per_project))
    eff_max_bytes = max(0, int(policy['max_vault_bytes'] if max_vault_bytes is None else max_vault_bytes))

    with closing(_connect_db(ws)) as db:
        journal_status = _check_journal_health(vault, db, vault_id)
        if journal_status != 'OK':
            raise BackupVaultError('RETENTION_JOURNAL_UNKNOWN')
        rows = [
            _row_to_backup_dict(r)
            for r in db.execute(
                'SELECT * FROM backups WHERE vault_id = ? ORDER BY created_utc DESC, backup_id DESC',
                (vault_id,),
            ).fetchall()
        ]

    now_utc = datetime.now(timezone.utc)
    by_project: dict[str, list[dict]] = {}
    for row in rows:
        by_project.setdefault(row['project_id'], []).append(row)

    protected: list[dict] = []
    unprotected_pool: list[dict] = []

    for pid, proj_rows in by_project.items():
        verified_rows = [r for r in proj_rows if r['integrity'] == 'VERIFIED']
        latest_verified_id = verified_rows[0]['backup_id'] if verified_rows else None
        min_keep_ids = {r['backup_id'] for r in verified_rows[:eff_min_keep]}
        restored_rows = [r for r in verified_rows if r.get('restore_status', 'NOT_TESTED') != 'NOT_TESTED']
        latest_restored_id = restored_rows[0]['backup_id'] if restored_rows else None

        for row in proj_rows:
            reasons: list[str] = []
            bid = row['backup_id']
            if row['integrity'] != 'VERIFIED':
                reasons.append('NON_VERIFIED_DIAGNOSTIC')
            if row['pinned']:
                reasons.append('PINNED')
            if row['is_program_baseline']:
                reasons.append('PROGRAM_BASELINE')
            if row['is_params_baseline']:
                reasons.append('PARAMS_BASELINE')
            if row['is_mode_baseline']:
                reasons.append('MODE_BASELINE')
            if row['incident_locked']:
                reasons.append('INCIDENT_LOCKED')
            if _is_reader_active(bid):
                reasons.append('ACTIVE_READER')
            if row.get('raw_status') == 'QUEUED':
                reasons.append('RAW_EXPORT_QUEUED')
            if bid == latest_verified_id:
                reasons.append('LATEST_VERIFIED')
            if bid == latest_restored_id:
                reasons.append('LATEST_RESTORE_VERIFIED')
            if bid in min_keep_ids:
                reasons.append('MIN_KEEP')

            age_days = max(0.0, (now_utc - _parse_iso_utc(row['created_utc'])).total_seconds() / 86400.0)
            entry = dict(row, age_days=round(age_days, 2), protection_reasons=reasons)
            if reasons:
                protected.append(entry)
            else:
                unprotected_pool.append(entry)

    deletable_ids: dict[str, str] = {}
    if eff_keep_days > 0:
        for entry in unprotected_pool:
            if entry['age_days'] > eff_keep_days:
                deletable_ids[entry['backup_id']] = 'AGE_EXCEEDED'

    protected_bytes = sum(int(r.get('payload_bytes') or 0) for r in protected)
    total_bytes = sum(int(r.get('payload_bytes') or 0) for r in rows)

    if eff_max_bytes > 0:
        # Remaining bytes after age-based candidates; prune oldest unprotected until under quota.
        remaining_bytes = total_bytes - sum(
            int(r.get('payload_bytes') or 0) for r in unprotected_pool if r['backup_id'] in deletable_ids
        )
        if remaining_bytes > eff_max_bytes:
            oldest_first = sorted(unprotected_pool, key=lambda r: (r['created_utc'], r['backup_id']))
            for entry in oldest_first:
                if remaining_bytes <= eff_max_bytes:
                    break
                if entry['backup_id'] in deletable_ids:
                    continue
                deletable_ids[entry['backup_id']] = 'QUOTA_EXCEEDED'
                remaining_bytes -= int(entry.get('payload_bytes') or 0)

    deletable: list[dict] = []
    kept_unprotected: list[dict] = []
    for entry in unprotected_pool:
        reason = deletable_ids.get(entry['backup_id'])
        if reason:
            deletable.append(dict(entry, delete_reason=reason))
        else:
            kept_unprotected.append(entry)

    reclaim_bytes = sum(int(r.get('payload_bytes') or 0) for r in deletable)
    quota_exceeded_by_protected = bool(eff_max_bytes > 0 and protected_bytes > eff_max_bytes)

    return {
        'vault_id': vault_id,
        'vault_root': str(vault),
        'journal_status': journal_status,
        'can_execute': bool(deletable),
        'policy': {
            'keep_days': eff_keep_days,
            'min_keep_per_project': eff_min_keep,
            'max_vault_bytes': eff_max_bytes,
        },
        'deletable': deletable,
        'protected': protected,
        'kept_unprotected': kept_unprotected,
        'total_bytes': total_bytes,
        'protected_bytes': protected_bytes,
        'reclaim_bytes': reclaim_bytes,
        'quota_exceeded_by_protected': quota_exceeded_by_protected,
    }


def preview_retention(
    workspace: str | Path,
    vault_root: str | Path,
    *,
    keep_days: int | None = None,
    min_keep_per_project: int | None = None,
    max_vault_bytes: int | None = None,
) -> dict:
    """Dry-run preview of retention rules; deletes NOTHING."""
    with _RETENTION_LOCK:
        return _evaluate_retention_locked(
            workspace,
            vault_root,
            keep_days=keep_days,
            min_keep_per_project=min_keep_per_project,
            max_vault_bytes=max_vault_bytes,
        )


def execute_retention(
    workspace: str | Path,
    vault_root: str | Path,
    *,
    keep_days: int | None = None,
    min_keep_per_project: int | None = None,
    max_vault_bytes: int | None = None,
    candidate_ids: list[str] | None = None,
) -> dict:
    """Execute retention with fresh re-verification of every protection rule right before deletion."""
    ws = _source_path(workspace)
    vault = _no_links(_FilePath(vault_root).resolve())
    snapshots_root = _no_links(vault / 'snapshots')

    with _RETENTION_LOCK:
        plan = _evaluate_retention_locked(
            ws,
            vault,
            keep_days=keep_days,
            min_keep_per_project=min_keep_per_project,
            max_vault_bytes=max_vault_bytes,
        )
        deletable_map = {r['backup_id']: r for r in plan['deletable']}
        protected_ids = {r['backup_id'] for r in plan['protected']}

        requested = list(deletable_map.keys()) if candidate_ids is None else list(candidate_ids)
        deleted: list[str] = []
        skipped_now_protected: list[str] = []
        failed: list[dict] = []
        reclaimed_bytes = 0

        for bid in requested:
            if bid in protected_ids or bid not in deletable_map or _is_reader_active(bid):
                skipped_now_protected.append(bid)
                continue
            item = deletable_map[bid]
            snap_dir = _no_links(_FilePath(item['snapshot_dir']).resolve())
            if not _paths_overlap(snapshots_root, snap_dir) or snap_dir == snapshots_root:
                failed.append({'backup_id': bid, 'error': 'BACKUP_PATH_BOUNDARY'})
                continue
            try:
                rel_snap = snap_dir.relative_to(snapshots_root)
                if len(rel_snap.parts) != 2:
                    raise BackupVaultError('BACKUP_PATH_BOUNDARY')
            except ValueError:
                failed.append({'backup_id': bid, 'error': 'BACKUP_PATH_BOUNDARY'})
                continue

            try:
                if snap_dir.exists():
                    _rmtree_safe(snap_dir)
                with closing(_connect_db(ws)) as db, db:
                    db.execute('DELETE FROM backups WHERE backup_id = ?', (bid,))
                deleted.append(bid)
                reclaimed_bytes += int(item.get('payload_bytes') or 0)
                _write_vault_event(vault, {
                    'schema': EVENT_SCHEMA,
                    'event_id': uuid.uuid4().hex,
                    'backup_id': bid,
                    'event_type': 'RETENTION_DELETED',
                    'created_utc': _utc_now(),
                    'payload': {
                        'delete_reason': item.get('delete_reason', ''),
                        'payload_bytes': int(item.get('payload_bytes') or 0),
                    },
                })
            except (OSError, ValueError) as exc:
                failed.append({'backup_id': bid, 'error': str(exc)})

        audit_id = uuid.uuid4().hex
        decision = {
            'deleted': deleted,
            'skipped_now_protected': skipped_now_protected,
            'failed': failed,
            'reclaimed_bytes': reclaimed_bytes,
            'quota_exceeded_by_protected': plan['quota_exceeded_by_protected'],
        }
        with closing(_connect_db(ws)) as db, db:
            db.execute(
                '''INSERT INTO retention_audit (audit_id, vault_id, created_utc, action, policy_json, decision_json)
                   VALUES (?, ?, ?, 'EXECUTE', ?, ?)''',
                (audit_id, plan['vault_id'], _utc_now(), _compact_json(plan['policy']), _compact_json(decision)),
            )

        return {
            'audit_id': audit_id,
            'vault_id': plan['vault_id'],
            'deleted': deleted,
            'skipped_now_protected': skipped_now_protected,
            'failed': failed,
            'reclaimed_bytes': reclaimed_bytes,
            'quota_exceeded_by_protected': plan['quota_exceeded_by_protected'],
        }


def list_retention_audit(workspace: str | Path, *, limit: int = 100) -> list[dict]:
    """Return recent retention audit log entries from local SQLite."""
    import json
    ws = _source_path(workspace)
    with closing(_connect_db(ws)) as db:
        rows = db.execute(
            'SELECT * FROM retention_audit ORDER BY created_utc DESC LIMIT ?',
            (int(limit),),
        ).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        try:
            item['policy'] = json.loads(item.pop('policy_json'))
            item['decision'] = json.loads(item.pop('decision_json'))
        except (ValueError, KeyError):
            pass
        result.append(item)
    return result


def is_siemens_process_running() -> bool:
    """Advisory read-only check whether a Siemens engineering IDE process is currently running."""
    if os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD),
            ('cntUsage', wintypes.DWORD),
            ('th32ProcessID', wintypes.DWORD),
            ('th32DefaultHeapID', ctypes.POINTER(ctypes.c_ulong)),
            ('th32ModuleID', wintypes.DWORD),
            ('cntThreads', wintypes.DWORD),
            ('th32ParentProcessID', wintypes.DWORD),
            ('pcPriClassBase', ctypes.c_long),
            ('dwFlags', wintypes.DWORD),
            ('szExeFile', wintypes.WCHAR * 260),
        ]

    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap == ctypes.c_void_p(-1).value:
        return False
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not k32.Process32FirstW(snap, ctypes.byref(entry)):
            return False
        while True:
            if str(entry.szExeFile).lower() in SIEMENS_PROCESS_NAMES:
                return True
            if not k32.Process32NextW(snap, ctypes.byref(entry)):
                break
        return False
    finally:
        k32.CloseHandle(snap)


def run_auto_backup_pass(
    workspace: str | Path,
    vault_root: str | Path,
    items: list,
    *,
    force: bool = False,
    destination: str | Path | None = None,
    tia_mode: str | None = None,
    stage_base: str | Path | None = None,
    siemens_running_probe=None,
    cancel=None,
    on_progress=None,
) -> dict:
    """Run one safe automatic backup pass respecting policy enablement, Siemens deferral, and quiet period."""
    from .settings import load_settings

    ws = _source_path(workspace)
    policy = load_settings(ws).plc_backup_policy
    if not force and not policy.get('auto_enabled', False):
        return {
            'status': 'DISABLED',
            'created': [],
            'no_changes': [],
            'deferred': [],
            'failed': [],
        }

    probe = siemens_running_probe if siemens_running_probe is not None else is_siemens_process_running
    if policy.get('defer_when_siemens_open', True) and probe():
        return {
            'status': 'DEFERRED_SIEMENS_RUNNING',
            'created': [],
            'no_changes': [],
            'deferred': [{'reason': 'DEFERRED_SIEMENS_RUNNING'}],
            'failed': [],
        }

    quiet_s = int(policy.get('quiet_seconds', 60))
    eff_mode = str(policy.get('backup_mode', 'copy_only'))
    created: list[dict] = []
    no_changes: list[dict] = []
    deferred: list[dict] = []
    failed: list[dict] = []

    for raw in items:
        if cancel is not None and cancel():
            break
        if isinstance(raw, dict):
            src = raw.get('source') or raw.get('path')
            dname = raw.get('display_name') or raw.get('name')
            pack_id = raw.get('project_pack_id')
        else:
            src = raw
            dname = None
            pack_id = None
        try:
            resolved = resolve_project_source(src)
            meta = _scan_container_metadata(resolved['container_root'], single_file=bool(resolved['single_file']), cancel=cancel)
            age_s = max(0.0, time.time() - (meta['max_mtime_ns'] / 1e9)) if meta['max_mtime_ns'] else 0.0
            if age_s < float(quiet_s):
                deferred.append({
                    'source': str(src),
                    'display_name': dname or resolved['default_name'],
                    'reason': 'DEFERRED_QUIET_PERIOD',
                    'age_seconds': round(age_s, 1),
                })
                continue
            res = create_backup_with_mode(
                ws,
                vault_root,
                src,
                display_name=dname,
                project_pack_id=pack_id,
                source_origin='auto_scheduled',
                mode=eff_mode if destination else 'copy_only',
                destination=destination,
                tia_mode=tia_mode,
                stage_base=stage_base,
                cancel=cancel,
                on_progress=on_progress,
            )
            if res.get('status') == 'NO_CHANGES':
                no_changes.append(res)
            else:
                created.append(res)
        except (BackupVaultError, OSError, ValueError) as exc:
            if str(exc) == 'BACKUP_CANCELLED':
                break
            failed.append({'source': str(src), 'display_name': dname or str(src), 'error': str(exc)})

    return {
        'status': 'COMPLETED',
        'created': created,
        'no_changes': no_changes,
        'deferred': deferred,
        'failed': failed,
    }


# ---------------------------------------------------------------------------
# Stage B3: Isolated RAW export from published backups, file diff & base resolution
# ---------------------------------------------------------------------------

def _tia_generation_from_format_version(format_version: str) -> str:
    """Map backup ``format_version`` (e.g. ``ap15_1``, ``ap17``) to coordinator TIA generation."""
    raw = str(format_version or '').strip().lower().lstrip('.')
    if raw.startswith('ap'):
        raw = raw[2:]
    return raw.replace('_', '.')


def _can_write_stage_dir(candidate: Path) -> bool:
    """Return True if ``candidate`` can be created and written to on disk."""
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        probe = candidate / f'.probe_{uuid.uuid4().hex[:8]}'
        probe.write_bytes(b'')
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _resolve_raw_stage_base(
    ws: Path,
    vault: Path,
    destination: Path,
    source_container: Path | None,
    stage_base: str | Path | None,
) -> Path:
    """Select an isolated temporary base folder that never overlaps workspace, vault, source, or delivery.

    NOTE: ``desktop/app.py`` calls ``configure_workspace_temp`` which points ``TEMP``/``TMP``
    and ``tempfile.tempdir`` inside ``workspace``. Therefore we probe real OS user temp
    directories (``LOCALAPPDATA\\Temp``, ``USERPROFILE\\AppData\\Local\\Temp``) and
    non-overlapping volume/sibling directories before falling back to ``tempfile.gettempdir()``.
    """
    candidates: list[Path] = []
    if stage_base is not None:
        candidates.append(_no_links(_FilePath(stage_base).resolve()))
    else:
        try:
            from .settings import load_settings
            scratch = load_settings(ws).scratch_root
            if scratch is not None:
                candidates.append(_no_links(_FilePath(scratch).resolve()) / 'FE_BkpRaw')
        except (OSError, ValueError):
            pass

        if os.name == 'nt':
            local_app = os.environ.get('LOCALAPPDATA', '').strip()
            if local_app:
                candidates.append(Path(local_app) / 'Temp' / 'FE_BkpRaw')
            user_prof = os.environ.get('USERPROFILE', '').strip()
            if user_prof:
                candidates.append(Path(user_prof) / 'AppData' / 'Local' / 'Temp' / 'FE_BkpRaw')
            prog_data = os.environ.get('ProgramData', '').strip()
            if prog_data:
                candidates.append(Path(prog_data) / 'FactoryExporter' / 'FE_BkpRaw')

        candidates.append(Path(tempfile.gettempdir()) / 'FE_BkpRaw')
        # Sibling directories outside vault/workspace as final safe fallback.
        if vault.parent != vault:
            candidates.append(vault.parent / '.fe_bkp_raw_stage')
        if ws.parent != ws:
            candidates.append(ws.parent / '.fe_bkp_raw_stage')

    forbidden: list[tuple[str, Path]] = [
        ('workspace', ws),
        ('vault', vault),
        ('destination', destination),
    ]
    if source_container is not None:
        forbidden.append(('source', source_container))

    seen_keys: set[str] = set()
    for raw_cand in candidates:
        try:
            cand = _no_links(_FilePath(raw_cand).resolve())
        except (BackupVaultError, OSError, ValueError):
            continue
        ckey = _norm_path_key(cand)
        if ckey in seen_keys:
            continue
        seen_keys.add(ckey)
        if any(_paths_overlap(cand, other) for _, other in forbidden):
            if stage_base is not None:
                raise BackupVaultError('BACKUP_PATH_OVERLAP: stage_base')
            continue
        if stage_base is not None or _can_write_stage_dir(cand):
            return cand
    raise BackupVaultError('BACKUP_PATH_OVERLAP: stage_base')


def _build_backup_raw_request(
    ws: Path,
    backup: dict,
    manifest: dict,
    stage_dir: Path,
    destination: Path,
    *,
    tia_mode: str | None = None,
) -> tuple[dict, Path]:
    """Build a validated coordinator job request pointing strictly at the extracted backup copy."""
    sd = manifest.get('source_descriptor') or {}
    boundary = str(sd.get('boundary') or backup.get('source_boundary') or '')
    env = str(manifest.get('environment') or backup.get('environment') or '')
    fmt_ver = str(sd.get('format_version') or '')

    if boundary == 'TIA_ZAP_ARCHIVE':
        raise BackupVaultError('BACKUP_RAW_UNSUPPORTED_ZAP')

    orig_desc_name = Path(str(sd.get('path') or backup.get('source_path') or '')).name
    descriptor: Path | None = None
    if orig_desc_name:
        cand = _within(stage_dir, orig_desc_name)
        if cand.is_file():
            descriptor = _no_links(cand.resolve())
    if descriptor is None:
        descriptor = _no_links(resolve_project_source(stage_dir)['descriptor_path'].resolve())

    if not descriptor.is_file() or not descriptor.is_relative_to(stage_dir.resolve()):
        raise BackupVaultError('BACKUP_STAGE_DESCRIPTOR_MISSING')

    display_name = str(backup.get('display_name') or descriptor.stem)
    stable_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"factory-backup-project:{backup['project_id']}"))
    project = {
        'name': display_name,
        'display_name': display_name,
        'path': str(descriptor),
        'format': env,
        'project_uuid': stable_uuid,
        'source_hash': digest(descriptor),
        'metadata': {},
    }

    if env == 'STEP7_CLASSIC':
        from .classic_native_reader import native_reader_request
        req = native_reader_request(project, destination=destination)
        return req, descriptor

    if env == 'TIA_PORTAL':
        from .tia_v17 import project_request_v17
        generation = _tia_generation_from_format_version(fmt_ver or descriptor.suffix)
        project['version'] = generation
        req = project_request_v17(project, ws, destination, tia_mode=tia_mode or 'compact')
        return req, descriptor

    if env == 'WINCC_FLEXIBLE':
        from .winccflex_export import winccflex_request
        project['version'] = 'WINCC_FLEX_2008'
        req = winccflex_request(project, ws, destination)
        return req, descriptor

    if env == 'STARTER':
        from .starter_export import starter_request
        project['version'] = 'STARTER'
        req = starter_request(project, ws, destination)
        return req, descriptor

    raise BackupVaultError(f'BACKUP_RAW_UNSUPPORTED_ENVIRONMENT: {env}')


def queue_backup_raw_export(
    workspace: str | Path,
    backup_id: str,
    destination: str | Path,
    *,
    tia_mode: str | None = None,
    stage_base: str | Path | None = None,
    record_failure: bool = True,
    cancel=None,
    on_progress=None,
) -> dict:
    """Extract a verified published backup to an isolated temp folder and queue its RAW export.

    Guarantees:
    - Never reads the live working project folder; extracts strictly from the published ZIP64.
    - Holds ``acquire_backup_reader(backup_id)`` during verification and extraction.
    - Cleans up the temporary extraction folder on any error; leaves archive ``VERIFIED``.
    - If ``record_failure=True`` and queueing fails, records ``raw_status='FAILED'`` without
      affecting archive integrity or extractability.
    """
    _check_cancel(cancel)
    ws = _source_path(workspace)
    backup = get_backup(ws, backup_id)
    if backup is None:
        raise BackupVaultError(f'BACKUP_NOT_FOUND: {backup_id}')
    if backup.get('integrity') != 'VERIFIED':
        raise BackupVaultError('BACKUP_NOT_VERIFIED')
    if not destination or not str(destination).strip():
        if record_failure:
            set_backup_raw_status(
                ws, backup_id, 'FAILED', error_summary='BACKUP_RAW_DESTINATION_REQUIRED'
            )
        raise BackupVaultError('BACKUP_RAW_DESTINATION_REQUIRED')

    snap_dir = _no_links(_FilePath(backup['snapshot_dir']).resolve())
    vault = _no_links(_FilePath(backup['vault_root']).resolve())
    dest = _no_links(_FilePath(destination).resolve())

    source_container: Path | None = None
    raw_src = str(backup.get('source_path') or '').strip()
    if raw_src:
        try:
            sp = Path(raw_src)
            cand_c = sp if sp.is_dir() else sp.parent
            if cand_c.exists():
                source_container = _no_links(_FilePath(cand_c).resolve())
        except (OSError, ValueError):
            source_container = None

    stage_dir: Path | None = None
    enqueued = False
    try:
        from .delivery import validate_destination
        dest_validated = validate_destination(dest, ws)
        _check_no_overlap([
            ('workspace', ws),
            ('vault', vault),
            ('destination', dest_validated),
        ])
        _check_no_overlap([
            ('workspace', ws),
            ('snapshot', snap_dir),
            ('destination', dest_validated),
        ])

        base = _resolve_raw_stage_base(ws, vault, dest_validated, source_container, stage_base)
        base.mkdir(parents=True, exist_ok=True)
        stage_dir = base / f'b3_{uuid.uuid4().hex[:10]}'

        with acquire_backup_reader(backup_id):
            _emit_progress(on_progress, stage='queue_raw', message='Извлечение копии для постановки RAW в очередь…')
            extract_backup(snap_dir, stage_dir, workspace=None, cancel=cancel, on_progress=on_progress)
            manifest = read_json(_within(snap_dir, MANIFEST_NAME), limit=MAX_MANIFEST_BYTES)

        request, descriptor = _build_backup_raw_request(
            ws, backup, manifest, stage_dir, dest_validated, tia_mode=tia_mode
        )
        from . import managed_queue as mq
        mq.import_legacy(ws)
        accepted = mq.append_requests(ws, [request], [str(stage_dir.parent)])
        if not accepted:
            raise BackupVaultError('BACKUP_RAW_QUEUE_REJECTED')
        job_id = accepted[0].get('job_id') or accepted[0].get('request_id') or request['request_id']
        enqueued = True

        now = _utc_now()
        with closing(_connect_db(ws)) as db, db:
            db.execute(
                '''INSERT OR REPLACE INTO backup_raw_jobs (
                       job_id, backup_id, stage_dir, source_descriptor, destination,
                       environment, requested_utc, finished_utc, stage_cleaned
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 0)''',
                (
                    job_id,
                    backup_id,
                    str(stage_dir),
                    str(descriptor),
                    str(dest_validated),
                    str(backup.get('environment') or ''),
                    now,
                ),
            )

        updated = set_backup_raw_status(
            ws,
            backup_id,
            'QUEUED',
            raw_job_id=job_id,
            raw_destination=str(dest_validated),
            raw_completeness='UNKNOWN',
            raw_profile=(str(request['source'].get('tia_mode')).upper() if request['source'].get('tia_mode') else None),
            error_summary='',
        )
        return {
            'ok': True,
            'backup_id': backup_id,
            'job_id': job_id,
            'stage_dir': str(stage_dir),
            'source_descriptor': str(descriptor),
            'destination': str(dest_validated),
            'environment': backup.get('environment'),
            'raw_status': updated['raw_status'],
            'request': request,
        }
    except Exception as exc:
        if not enqueued and stage_dir is not None and stage_dir.exists():
            _rmtree_safe(stage_dir)
        if record_failure and backup.get('integrity') == 'VERIFIED':
            try:
                set_backup_raw_status(
                    ws,
                    backup_id,
                    'FAILED',
                    raw_destination=str(dest),
                    error_summary=str(exc)[:512],
                )
            except (BackupVaultError, OSError, ValueError):
                pass
        if isinstance(exc, BackupVaultError):
            raise
        raise BackupVaultError(f'BACKUP_RAW_QUEUE_FAILED: {exc}') from exc


def create_backup_with_mode(
    workspace: str | Path,
    vault_root: str | Path,
    source: str | Path,
    *,
    display_name: str | None = None,
    project_pack_id: str | None = None,
    source_origin: str = 'manual_1click',
    allow_duplicate: bool = False,
    mode: str = 'copy_only',
    destination: str | Path | None = None,
    tia_mode: str | None = None,
    stage_base: str | Path | None = None,
    queue_raw_if_missing: bool = False,
    cancel=None,
    on_progress=None,
    disk_reserve_bytes: int = DEFAULT_DISK_RESERVE_BYTES,
) -> dict:
    """Create a verified backup in ``copy_only`` or ``copy_raw`` mode.

    In ``copy_raw`` mode, RAW export is queued strictly from the published archive after
    commit. Any RAW queueing failure leaves the published backup ``VERIFIED`` and records
    the independent ``raw_status='FAILED'``.
    """
    if mode not in ('copy_only', 'copy_raw'):
        raise BackupVaultError(f'BACKUP_MODE_INVALID: {mode!r}')

    res = create_backup(
        workspace,
        vault_root,
        source,
        display_name=display_name,
        project_pack_id=project_pack_id,
        source_origin=source_origin,
        allow_duplicate=allow_duplicate,
        cancel=cancel,
        on_progress=on_progress,
        disk_reserve_bytes=disk_reserve_bytes,
    )
    res['backup_mode'] = mode

    should_queue = (
        mode == 'copy_raw'
        and (
            res.get('status') == 'CREATED'
            or (queue_raw_if_missing and res.get('raw_status') in ('NONE', 'FAILED'))
        )
    )
    if not should_queue:
        return res

    bid = res['backup_id']
    try:
        qres = queue_backup_raw_export(
            workspace,
            bid,
            destination,
            tia_mode=tia_mode,
            stage_base=stage_base,
            record_failure=True,
            cancel=cancel,
            on_progress=on_progress,
        )
        res['raw_status'] = 'QUEUED'
        res['raw_job_id'] = qres['job_id']
        res['raw_stage_dir'] = qres['stage_dir']
        res['raw_destination'] = qres['destination']
    except BackupVaultError as exc:
        res['raw_status'] = 'FAILED'
        res['raw_queue_error'] = str(exc)
    return res


def _derive_receipt_raw_metadata(state: str, receipt: dict) -> tuple[str, str | None]:
    """Derive honest ``(completeness, tia_profile)`` from a sealed job receipt."""
    request = receipt.get('request') or {}
    source = request.get('source') or {}
    payload = receipt.get('result') or {}
    audit = receipt.get('audit') or {}
    env = str(source.get('format') or '')

    tia_profile: str | None = None
    if env == 'TIA_PORTAL':
        classified = payload.get('classified') or {}
        raw_prof = str(classified.get('export_profile') or source.get('tia_mode') or 'FULL').strip().upper()
        tia_profile = 'COMPACT' if raw_prof == 'COMPACT' else 'FULL'

    if env == 'STARTER':
        from .starter_catalog import starter_parse_completeness
        coverage = {starter_parse_completeness(doc) for doc in (payload.get('summary') or {}, payload, audit)}
        if state == 'PARTIAL' or payload.get('outcome') == 'PARTIAL' or (coverage & {'PARTIAL', 'FAILED'}):
            return 'PARTIAL', tia_profile
        return ('COMPLETE' if payload.get('outcome') == 'SUCCEEDED' and 'COMPLETE' in coverage else 'UNKNOWN'), tia_profile

    if env == 'WINCC_FLEXIBLE':
        from .winccflex_catalog import winccflex_parse_completeness
        coverage = {winccflex_parse_completeness(doc) for doc in (payload, payload.get('summary') or {}, audit)}
        if state == 'PARTIAL' or payload.get('outcome') == 'PARTIAL' or (coverage & {'PARTIAL', 'FAILED'}):
            return 'PARTIAL', tia_profile
        return ('COMPLETE' if payload.get('outcome') == 'SUCCEEDED' and 'COMPLETE' in coverage else 'UNKNOWN'), tia_profile

    complete = bool(
        payload.get('whole_project_complete') is True
        or (payload.get('coverage') or {}).get('complete') is True
    )
    if state == 'PARTIAL' or payload.get('remaining') or payload.get('coverage_incomplete'):
        return 'PARTIAL', tia_profile
    return ('COMPLETE' if complete else 'UNKNOWN'), tia_profile


def _cleanup_backup_stage_dir(stage_dir_str: str, workspace: Path, backup_row: dict | None) -> None:
    """Safely remove a temporary B3 extraction folder after confirming path boundaries."""
    if not stage_dir_str:
        return
    try:
        sdir = _no_links(_FilePath(stage_dir_str).resolve())
    except (BackupVaultError, OSError, ValueError):
        return
    if not sdir.exists():
        return
    if not sdir.name.startswith('b3_'):
        return
    protected = [workspace]
    if backup_row:
        for col in ('vault_root', 'snapshot_dir', 'raw_destination'):
            val = backup_row.get(col)
            if val:
                try:
                    protected.append(_FilePath(val).resolve())
                except OSError:
                    pass
    if any(_paths_overlap(sdir, p) for p in protected):
        return
    _rmtree_safe(sdir)


def sync_backup_raw_job(workspace: str | Path, job_id: str) -> dict | None:
    """Sync one backup-origin RAW export job from ``queue.sqlite`` and clean its temp stage."""
    from .contracts import TERMINAL
    from .store import JobStore

    ws = _source_path(workspace)
    db_file = _local_db_path(ws)
    if not db_file.is_file():
        return None

    with closing(_connect_db(ws)) as db:
        link = db.execute('SELECT * FROM backup_raw_jobs WHERE job_id = ?', (str(job_id),)).fetchone()
        if link is None:
            return None
        link_doc = dict(link)
        b_row = db.execute('SELECT * FROM backups WHERE backup_id = ?', (link_doc['backup_id'],)).fetchone()
        backup = _row_to_backup_dict(b_row) if b_row is not None else None

    if backup is None:
        return None

    queue_db = within(ws, 'state/jobs/queue.sqlite')
    if not queue_db.is_file():
        return backup

    try:
        with JobStore(ws) as store:
            status = store.status(str(job_id))
    except (KeyError, FileNotFoundError, ValueError, OSError):
        return backup

    state = str(status.get('state') or '')
    if state not in TERMINAL:
        return backup

    details = status.get('details') or {}
    finished_utc = str(details.get('finished_utc') or status.get('updated') or _utc_now())
    dest = link_doc.get('destination') or backup.get('raw_destination')

    # Clean up the isolated extracted project copy now that the job has terminated.
    if not link_doc.get('stage_cleaned'):
        _cleanup_backup_stage_dir(link_doc.get('stage_dir') or '', ws, backup)
        with closing(_connect_db(ws)) as db, db:
            db.execute(
                'UPDATE backup_raw_jobs SET finished_utc = ?, stage_cleaned = 1 WHERE job_id = ?',
                (finished_utc, str(job_id)),
            )

    ref = details.get('receipt') or {}
    receipt_sha = str(ref.get('sha256') or '')
    receipt_rel = str(ref.get('path') or '')

    if (
        state in ('SUCCEEDED', 'PARTIAL')
        and details.get('sealed') is True
        and details.get('cleanup_proven') is True
        and _SHA256_RE.fullmatch(receipt_sha)
        and receipt_rel
    ):
        try:
            rpath = within(ws, receipt_rel)
            receipt = read_json(rpath, limit=64 * 1024 * 1024, expected_sha256=receipt_sha)
            audit = receipt.get('audit') or {}
            if audit.get('verified') is not True:
                raise ValueError('RAW_RECEIPT_UNVERIFIED')
            completeness, tia_profile = _derive_receipt_raw_metadata(state, receipt)
            raw_ver_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f'factory-backup-raw:{backup["project_id"]}:{receipt_sha}'))
            raw_pack_id = backup.get('raw_project_pack_id') or backup.get('project_pack_id')
            # Check if receipt is already registered in a managed Catalog at destination.
            if dest and (Path(dest) / '.factory-exporter-library.json').is_file():
                try:
                    from .pack_catalog import Catalog
                    cat = Catalog(Path(dest))
                    for proj in cat.list_projects_with_versions():
                        for ver in proj.get('versions') or ():
                            if ver.get('receipt_sha256') == receipt_sha:
                                raw_ver_id = ver['version_id']
                                raw_pack_id = proj['project_pack_id']
                                break
                except (OSError, ValueError):
                    pass
            return set_backup_raw_status(
                ws,
                backup['backup_id'],
                'READY',
                raw_version_id=raw_ver_id,
                receipt_sha256=receipt_sha,
                raw_job_id=str(job_id),
                raw_completeness=completeness,
                raw_profile=tia_profile,
                raw_destination=dest,
                raw_project_pack_id=raw_pack_id,
                error_summary='',
            )
        except (OSError, ValueError) as exc:
            return set_backup_raw_status(
                ws,
                backup['backup_id'],
                'FAILED',
                raw_job_id=str(job_id),
                raw_destination=dest,
                raw_completeness='UNKNOWN',
                error_summary=str(exc)[:512],
            )

    err = str(details.get('error') or details.get('delivery_error') or state)
    return set_backup_raw_status(
        ws,
        backup['backup_id'],
        'FAILED',
        raw_job_id=str(job_id),
        raw_destination=dest,
        raw_completeness='UNKNOWN',
        error_summary=err[:512],
    )


def on_job_terminal(workspace: str | Path, job_id: str) -> dict | None:
    """Coordinator runner hook called when any job reaches a terminal state."""
    return sync_backup_raw_job(workspace, job_id)


def sync_backup_raw_jobs(workspace: str | Path) -> list[dict]:
    """Reconcile all pending/uncleaned backup RAW export jobs with ``queue.sqlite``."""
    ws = _source_path(workspace)
    db_file = _local_db_path(ws)
    if not db_file.is_file():
        return []
    with closing(_connect_db(ws)) as db:
        rows = db.execute(
            '''SELECT j.job_id FROM backup_raw_jobs j
               JOIN backups b ON b.backup_id = j.backup_id
               WHERE j.stage_cleaned = 0 OR b.raw_status = 'QUEUED' '''
        ).fetchall()
    updated: list[dict] = []
    for row in rows:
        res = sync_backup_raw_job(ws, row['job_id'])
        if res is not None:
            updated.append(res)
    return updated


def load_verified_files_manifest(snapshot_dir: str | Path) -> dict:
    """Verify and load ``BACKUP_MANIFEST.json`` + ``files.json`` without extracting ``payload.zip``."""
    sdir = _no_links(_FilePath(snapshot_dir).resolve())
    if not sdir.is_dir():
        raise BackupVaultError('BACKUP_SNAPSHOT_NOT_FOUND')
    manifest_path = _within(sdir, MANIFEST_NAME)
    if not manifest_path.is_file():
        raise BackupVaultError('BACKUP_MANIFEST_MISSING')
    manifest = read_json(manifest_path, limit=MAX_MANIFEST_BYTES)
    if not isinstance(manifest, dict) or manifest.get('schema') != MANIFEST_SCHEMA:
        raise BackupVaultError('BACKUP_MANIFEST_SCHEMA_INVALID')

    fm_info = manifest.get('files_manifest') or {}
    if fm_info.get('path') != FILES_MANIFEST_NAME:
        raise BackupVaultError('BACKUP_FILES_MANIFEST_PATH_INVALID')
    fm_sha = _safe_sha256(str(fm_info.get('sha256', '')), 'FILES_MANIFEST_SHA256')
    files_path = _within(sdir, FILES_MANIFEST_NAME)
    if not files_path.is_file():
        raise BackupVaultError('BACKUP_FILES_MANIFEST_MISSING')
    files_doc = read_json(files_path, limit=MAX_MANIFEST_BYTES, expected_sha256=fm_sha)
    if (
        not isinstance(files_doc, dict)
        or files_doc.get('schema') != FILES_SCHEMA
        or files_doc.get('tree_hash_version') != TREE_HASH_VERSION
    ):
        raise BackupVaultError('BACKUP_FILES_MANIFEST_SCHEMA_INVALID')

    raw_files = files_doc.get('files')
    raw_empty = files_doc.get('empty_dirs', [])
    if not isinstance(raw_files, list) or not isinstance(raw_empty, list):
        raise BackupVaultError('BACKUP_FILES_MANIFEST_INVALID')

    recomputed = compute_tree_hash(raw_files, raw_empty)
    source_hashes = manifest.get('source_hashes') or {}
    if source_hashes.get('copied') != recomputed:
        raise BackupVaultError('BACKUP_TREE_HASH_MISMATCH')

    file_map: dict[str, dict] = {}
    for entry in raw_files:
        rel = _safe_rel_path(entry.get('relative_path'))
        sha = _safe_sha256(str(entry.get('sha256', '')), 'FILE_SHA256')
        size = entry.get('bytes')
        if type(size) is not int or size < 0:
            raise BackupVaultError('BACKUP_FILES_SIZE_INVALID')
        file_map[rel] = {'relative_path': rel, 'bytes': size, 'sha256': sha}

    empty_set = sorted({_safe_rel_path(d) for d in raw_empty})
    return {
        'snapshot_dir': str(sdir),
        'manifest': manifest,
        'files': file_map,
        'empty_dirs': empty_set,
        'tree_sha256': recomputed,
    }


def compare_backup_files(
    before_snapshot_dir: str | Path,
    after_snapshot_dir: str | Path,
) -> dict:
    """Compare two published backup snapshots at file level using verified ``files.json`` manifests.

    When ``after`` has ``completeness != 'COMPLETE'``, absent files are reported as
    ``MISSING_UNKNOWN`` rather than ``REMOVED`` so partial data never implies deletion.
    """
    left = load_verified_files_manifest(before_snapshot_dir)
    right = load_verified_files_manifest(after_snapshot_dir)
    lm = left['manifest']
    rm = right['manifest']

    after_complete = (rm.get('completeness') == 'COMPLETE')
    same_origin = (
        lm.get('project_id') == rm.get('project_id')
        and lm.get('source_identity') == rm.get('source_identity')
    )

    lfiles = left['files']
    rfiles = right['files']
    rows: list[dict] = []
    counts = {'CHANGED': 0, 'ADDED': 0, 'REMOVED': 0, 'MISSING_UNKNOWN': 0, 'SAME': 0}

    for rel in sorted(lfiles.keys() | rfiles.keys(), key=lambda p: unicodedata.normalize('NFC', p).casefold()):
        old = lfiles.get(rel)
        new = rfiles.get(rel)
        if old is None and new is not None:
            state = 'ADDED'
            row = {
                'relative_path': rel,
                'kind': 'file',
                'state': state,
                'before_bytes': None,
                'after_bytes': new['bytes'],
                'delta_bytes': new['bytes'],
                'before_sha256': None,
                'after_sha256': new['sha256'],
            }
        elif new is None and old is not None:
            state = 'REMOVED' if after_complete else 'MISSING_UNKNOWN'
            row = {
                'relative_path': rel,
                'kind': 'file',
                'state': state,
                'before_bytes': old['bytes'],
                'after_bytes': None,
                'delta_bytes': -old['bytes'],
                'before_sha256': old['sha256'],
                'after_sha256': None,
            }
        elif old['sha256'] == new['sha256'] and old['bytes'] == new['bytes']:
            state = 'SAME'
            row = {
                'relative_path': rel,
                'kind': 'file',
                'state': state,
                'before_bytes': old['bytes'],
                'after_bytes': new['bytes'],
                'delta_bytes': 0,
                'before_sha256': old['sha256'],
                'after_sha256': new['sha256'],
            }
        else:
            state = 'CHANGED'
            row = {
                'relative_path': rel,
                'kind': 'file',
                'state': state,
                'before_bytes': old['bytes'],
                'after_bytes': new['bytes'],
                'delta_bytes': new['bytes'] - old['bytes'],
                'before_sha256': old['sha256'],
                'after_sha256': new['sha256'],
            }
        counts[state] += 1
        rows.append(row)

    ldirs = set(left['empty_dirs'])
    rdirs = set(right['empty_dirs'])
    dirs_added = sorted(rdirs - ldirs)
    dirs_removed = sorted(ldirs - rdirs)
    for d in dirs_added:
        counts['ADDED'] += 1
        rows.append({
            'relative_path': d + '/',
            'kind': 'empty_dir',
            'state': 'ADDED',
            'before_bytes': None,
            'after_bytes': 0,
            'delta_bytes': 0,
            'before_sha256': None,
            'after_sha256': None,
        })
    for d in dirs_removed:
        state = 'REMOVED' if after_complete else 'MISSING_UNKNOWN'
        counts[state] += 1
        rows.append({
            'relative_path': d + '/',
            'kind': 'empty_dir',
            'state': state,
            'before_bytes': 0,
            'after_bytes': None,
            'delta_bytes': 0,
            'before_sha256': None,
            'after_sha256': None,
        })

    def _meta(side: dict) -> dict:
        m = side['manifest']
        pl = m.get('payload') or {}
        return {
            'backup_id': m.get('backup_id'),
            'project_id': m.get('project_id'),
            'display_name': m.get('display_name'),
            'environment': m.get('environment'),
            'created_utc': m.get('created_utc'),
            'source_identity': m.get('source_identity'),
            'integrity': m.get('integrity'),
            'completeness': m.get('completeness'),
            'tree_sha256': side['tree_sha256'],
            'file_count': len(side['files']),
            'empty_dir_count': len(side['empty_dirs']),
            'uncompressed_bytes': int(pl.get('uncompressed_bytes') or sum(f['bytes'] for f in side['files'].values())),
            'snapshot_dir': side['snapshot_dir'],
        }

    return {
        'before': _meta(left),
        'after': _meta(right),
        'same_project_origin': same_origin,
        'identical_tree': left['tree_sha256'] == right['tree_sha256'],
        'after_complete': after_complete,
        'counts': counts,
        'summary': {
            'total': len(rows),
            'changed': counts['CHANGED'],
            'added': counts['ADDED'],
            'removed': counts['REMOVED'],
            'missing_unknown': counts['MISSING_UNKNOWN'],
            'same': counts['SAME'],
            'empty_dirs_added': len(dirs_added),
            'empty_dirs_removed': len(dirs_removed),
        },
        'rows': rows,
    }


def read_backup_member_bytes(
    snapshot_dir: str | Path,
    relative_path: str,
    *,
    max_bytes: int = 2 * 1024 * 1024,
) -> dict:
    """Read and SHA-256 verify one file member from a published backup ``payload.zip``."""
    info = load_verified_files_manifest(snapshot_dir)
    rel = _safe_rel_path(relative_path)
    expected = info['files'].get(rel)
    if expected is None:
        raise BackupVaultError(f'BACKUP_MEMBER_NOT_FOUND: {rel}')
    if expected['bytes'] > int(max_bytes):
        return {
            'relative_path': rel,
            'bytes': expected['bytes'],
            'sha256': expected['sha256'],
            'truncated': True,
            'data': b'',
        }

    sdir = Path(info['snapshot_dir'])
    payload_path = _within(sdir, PAYLOAD_NAME)
    if not payload_path.is_file():
        raise BackupVaultError('BACKUP_PAYLOAD_MISSING')

    try:
        with zipfile.ZipFile(os.fspath(_FilePath(payload_path)), mode='r') as zf:
            zi = zf.getinfo(rel)
            mode = (zi.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(mode):
                raise BackupVaultError(f'BACKUP_ZIP_SYMLINK_REJECTED: {rel}')
            chunks: list[bytes] = []
            h = hashlib.sha256()
            total = 0
            with zf.open(zi, 'r') as member:
                while True:
                    chunk = member.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > expected['bytes'] or total > int(max_bytes):
                        raise BackupVaultError(f'BACKUP_ZIP_MEMBER_SIZE_MISMATCH: {rel}')
                    h.update(chunk)
                    chunks.append(chunk)
    except KeyError as exc:
        raise BackupVaultError(f'BACKUP_ZIP_MISSING_ENTRY: {rel}') from exc
    except zipfile.BadZipFile as exc:
        raise BackupVaultError('BACKUP_BAD_ZIP') from exc

    if total != expected['bytes'] or h.hexdigest() != expected['sha256']:
        raise BackupVaultError(f'BACKUP_ZIP_MEMBER_HASH_MISMATCH: {rel}')

    return {
        'relative_path': rel,
        'bytes': total,
        'sha256': expected['sha256'],
        'truncated': False,
        'data': b''.join(chunks),
    }


def read_backup_member_text(
    snapshot_dir: str | Path,
    relative_path: str,
    *,
    max_bytes: int = 2 * 1024 * 1024,
) -> dict:
    """Read a verified member from ``payload.zip`` and decode text honestly (marking binary files)."""
    raw = read_backup_member_bytes(snapshot_dir, relative_path, max_bytes=max_bytes)
    if raw['truncated']:
        return {**raw, 'binary': False, 'encoding': None, 'text': ''}
    data: bytes = raw['data']
    if not data:
        return {**raw, 'binary': False, 'encoding': 'utf-8', 'text': ''}

    # UTF-16 BOM detection before null-byte check.
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        try:
            return {**raw, 'binary': False, 'encoding': 'utf-16', 'text': data.decode('utf-16')}
        except UnicodeDecodeError:
            return {**raw, 'binary': True, 'encoding': None, 'text': ''}

    if b'\x00' in data[:8192]:
        return {**raw, 'binary': True, 'encoding': None, 'text': ''}

    for enc in ('utf-8-sig', 'utf-8'):
        try:
            return {**raw, 'binary': False, 'encoding': enc, 'text': data.decode(enc)}
        except UnicodeDecodeError:
            continue

    # Check printable ratio before falling back to cp1251/cp1252.
    sample = data[:4096]
    control_count = sum(1 for b in sample if b < 32 and b not in (9, 10, 12, 13))
    if control_count / max(1, len(sample)) > 0.05:
        return {**raw, 'binary': True, 'encoding': None, 'text': ''}

    return {**raw, 'binary': False, 'encoding': 'cp1251', 'text': data.decode('cp1251', errors='replace')}


def resolve_backup_comparison_pair(
    workspace: str | Path,
    before_backup_id: str,
    after_backup_id: str,
    *,
    preserve_order: bool = False,
) -> dict:
    """Resolve exact provenance and comparison bases for two selected backups (Stage B3 / B06).

    - File comparison ALWAYS uses the exact requested pair ``(before, after)``.
    - Engineering RAW comparison checks whether both backups have ``raw_status == 'READY'``
      and a verified ``raw_receipt_sha256``.
    - Detects all intermediate snapshots of the same project without RAW (e.g. ``copy_only``
      or ``FAILED`` RAW) sitting between the effective RAW comparison endpoints.
    - When ``before`` has no READY RAW but ``after`` does, locates the nearest earlier
      verified backup of the SAME project with READY RAW and flags ``base_shifted = True``
      so the UI explicitly states the actual engineering baseline instead of guessing silently.
    - Never substitutes an older snapshot for ``after`` when ``after`` itself lacks READY RAW.
    """
    ws = _source_path(workspace)
    before = get_backup(ws, before_backup_id)
    after = get_backup(ws, after_backup_id)
    if before is None:
        raise BackupVaultError(f'BACKUP_NOT_FOUND: {before_backup_id}')
    if after is None:
        raise BackupVaultError(f'BACKUP_NOT_FOUND: {after_backup_id}')

    # Normalize chronological order unless caller explicitly requested a reversed pair (e.g. Swap button).
    swapped = False
    if not preserve_order and (before['created_utc'], before['backup_id']) > (after['created_utc'], after['backup_id']):
        before, after = after, before
        swapped = True

    same_origin = (
        before['project_id'] == after['project_id']
        and before['source_identity'] == after['source_identity']
    )

    project_history: list[dict] = []
    if same_origin:
        with closing(_connect_db(ws)) as db:
            rows = db.execute(
                '''SELECT * FROM backups
                   WHERE project_id = ?
                   ORDER BY created_utc ASC, backup_id ASC''',
                (before['project_id'],),
            ).fetchall()
        project_history = [_row_to_backup_dict(r) for r in rows]

    def _has_ready_raw(rec: dict) -> bool:
        return rec.get('raw_status') == 'READY' and bool(rec.get('raw_receipt_sha256'))

    def _order_key(rec: dict) -> tuple[str, str]:
        return (str(rec.get('created_utc') or ''), str(rec.get('backup_id') or ''))

    b_key = _order_key(before)
    a_key = _order_key(after)
    lo_key, hi_key = (b_key, a_key) if b_key <= a_key else (a_key, b_key)

    skipped_between_requested = [
        {
            'backup_id': r['backup_id'],
            'created_utc': r['created_utc'],
            'raw_status': r['raw_status'],
            'raw_error': r.get('raw_error') or '',
            'source_origin': r.get('source_origin') or '',
        }
        for r in project_history
        if lo_key < _order_key(r) < hi_key and not _has_ready_raw(r)
    ]

    engineering_mode = 'UNAVAILABLE'
    unavailable_reason = ''
    effective_before: dict | None = None
    effective_after: dict | None = None
    base_shifted = False
    skipped_without_raw = list(skipped_between_requested)

    if not _has_ready_raw(after):
        engineering_mode = 'UNAVAILABLE'
        unavailable_reason = f"AFTER_RAW_{after.get('raw_status', 'NONE')}"
    elif _has_ready_raw(before):
        engineering_mode = 'EXACT_PAIR'
        effective_before = before
        effective_after = after
        base_shifted = False
    elif same_origin and b_key <= a_key:
        # Look for the nearest earlier verified backup of the SAME project with READY RAW.
        earlier_ready = [
            r for r in project_history
            if _order_key(r) < b_key and r.get('integrity') == 'VERIFIED' and _has_ready_raw(r)
        ]
        if earlier_ready:
            fallback = earlier_ready[-1]
            engineering_mode = 'SHIFTED_BEFORE_BASE'
            effective_before = fallback
            effective_after = after
            base_shifted = True
            f_key = _order_key(fallback)
            skipped_without_raw = [
                {
                    'backup_id': r['backup_id'],
                    'created_utc': r['created_utc'],
                    'raw_status': r['raw_status'],
                    'raw_error': r.get('raw_error') or '',
                    'source_origin': r.get('source_origin') or '',
                }
                for r in project_history
                if f_key < _order_key(r) < a_key and not _has_ready_raw(r)
            ]
        else:
            engineering_mode = 'UNAVAILABLE'
            unavailable_reason = f"BEFORE_RAW_{before.get('raw_status', 'NONE')}"
    else:
        engineering_mode = 'UNAVAILABLE'
        unavailable_reason = f"BEFORE_RAW_{before.get('raw_status', 'NONE')}"

    return {
        'swapped_order': swapped,
        'same_project_origin': same_origin,
        'requested_before': before,
        'requested_after': after,
        'file_before': before,
        'file_after': after,
        'engineering_mode': engineering_mode,
        'unavailable_reason': unavailable_reason,
        'base_shifted': base_shifted,
        'effective_before': effective_before,
        'effective_after': effective_after,
        'skipped_intermediate_backups': skipped_between_requested,
        'skipped_without_raw': skipped_without_raw,
    }
