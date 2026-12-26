"""Safe inspection and execution of Project Pack and RAW version deletion.

Design invariants:
- Metadata deletion always records receipt tombstones in ``library.sqlite`` via
  ``Catalog.delete_project`` / ``Catalog.delete_version`` so ``workspace_legacy``
  entries in ``queue.sqlite`` cannot silently resurrect deleted packs.
- Deletion is hard-blocked whenever the currently active (connected) Copilot
  index references the target Project Pack or RAW version.
- Physical file cleanup is strictly opt-in (``delete_files=False`` by default)
  and only ever removes exclusive artifacts inside ``catalog.root`` or a
  receipt-verified **current** ``workspace/state/jobs/tia_v17/<job_id>/``
  directory (never a foreign ``origin_workspace`` when working on a copy).
- Symlinks/junctions, original Siemens project paths, core SQLite databases
  (``library.sqlite``, ``indexes.sqlite``, ``queue.sqlite``), ``Documents/``,
  and any path referenced by another remaining catalog version or ANY saved
  index snapshot (active or inactive) are never deleted and are reported
  explicitly in ``skipped_paths``.
"""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

from coordinator.classic_legacy import path_key
from coordinator.delivery import delivery_folder_name, find_delivery_dir
from coordinator.files import _FilePath, no_links, read_json, within
from coordinator.pack_catalog import Catalog, CatalogError, _uuid
from coordinator.pack_documents import Documents
from coordinator.pack_index import get_active_index, list_indexes

from .pack_payloads import receipt_for_version
from .pack_workspace import classic_path_map, legacy_workspace

_SAFE_JOB_ID = re.compile(r'^[A-Za-z0-9._-]+$')
_RECEIPT_READ_LIMIT = 64 * 1024 * 1024


def _as_catalog(catalog) -> Catalog:
    return catalog if isinstance(catalog, Catalog) else Catalog(catalog)


def _is_reparse(info: os.stat_result) -> bool:
    """Return True for POSIX symlinks and any Windows reparse point (junction/symlink)."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def _safe_segment(value) -> bool:
    return isinstance(value, str) and bool(value) and value not in ('.', '..') and bool(_SAFE_JOB_ID.fullmatch(value))


def _norm_path(path: Path) -> Path:
    """Normalize an already-absolute path without triggering extra OS resolve syscalls."""
    return Path(os.path.normpath(os.path.abspath(os.fspath(path))))


def _paths_overlap_norm(a: Path, b: Path) -> bool:
    """Return True if two pre-normalized absolute paths are equal or nested."""
    # For absolute normalized paths only one ancestor can have the other
    # path's depth. Preserve pathlib drive/UNC and case comparisons without
    # materialising all parents for every candidate × protected-path pair.
    depth = len(a.parts) - len(b.parts)
    if depth > 0:
        return a.parents[depth - 1] == b
    if depth < 0:
        return b.parents[-depth - 1] == a
    return a == b


def _manifest_project_ids(manifest: dict) -> set[str]:
    ids = set()
    for field in ('selections', 'requested_selections', 'retained_source_selections', 'raw_source_coverage', 'document_sources'):
        for item in manifest.get(field) or ():
            pid = item.get('project_pack_id')
            if pid:
                ids.add(pid)
    for item in (manifest.get('navigation') or {}).get('projects') or ():
        pid = item.get('project_pack_id')
        if pid:
            ids.add(pid)
    return ids


def _manifest_version_ids(manifest: dict) -> set[str]:
    ids = set()
    for field in ('selections', 'requested_selections', 'retained_source_selections', 'raw_source_coverage'):
        for item in manifest.get(field) or ():
            vid = item.get('version_id')
            if vid:
                ids.add(vid)
    return ids


def _collect_index_references(catalog: Catalog, *, project_pack_id: str, version_id: str | None = None,
                              include_snapshots: bool = True) -> dict:
    """Read the active lock first; enumerate saved snapshots only for a disk plan."""
    active = get_active_index(catalog)
    active_id = active['index_id'] if active else None

    def matches(manifest: dict) -> bool:
        if version_id is not None:
            return version_id in _manifest_version_ids(manifest)
        return project_pack_id in _manifest_project_ids(manifest)

    active_match = bool(active and matches(active))
    # Neither a blocked operation nor metadata-only deletion needs a disk plan.
    # Inactive snapshots protect bytes, not SQLite membership/tombstone changes.
    snapshots = list_indexes(catalog) if include_snapshots and not active_match else []
    inactive_ids = [
        snap['index_id']
        for snap in snapshots
        if snap.get('index_id') != active_id and matches(snap)
    ]
    all_indexed_version_ids: set[str] = set()
    for snap in snapshots:
        all_indexed_version_ids.update(_manifest_version_ids(snap))

    return {
        'active_index_id': active_id if active_match else None,
        'active_blocked': active_match,
        'inactive_index_ids': inactive_ids,
        'inactive_index_count': len(inactive_ids),
        'all_indexed_version_ids': all_indexed_version_ids,
    }


def _read_receipt_cached(
    catalog: Catalog,
    version: dict,
    receipt_cache: dict[str, dict | None],
    *,
    verify_hash: bool = False,
) -> dict | None:
    """Load a version's managed receipt JSON with per-operation caching.

    ``verify_hash=True`` delegates to ``receipt_for_version`` (full SHA-256
    check for target deleting versions). ``verify_hash=False`` parses the
    managed JSON once without re-hashing so bulk protection checks over 200+
    versions stay fast.
    """
    sha = version.get('receipt_sha256') or ''
    cache_key = ('v:' if verify_hash else 'r:') + sha
    if cache_key in receipt_cache:
        return receipt_cache[cache_key]
    if not verify_hash and ('v:' + sha) in receipt_cache:
        return receipt_cache['v:' + sha]

    if verify_hash:
        receipt, _ = receipt_for_version(catalog, version)
        receipt_cache[cache_key] = receipt
        receipt_cache['r:' + sha] = receipt
        return receipt

    ref = (version.get('metadata') or {}).get('receipt_reference') or {}
    rel = ref.get('path')
    if not isinstance(rel, str) or not rel:
        receipt_cache[cache_key] = None
        return None
    try:
        path = within(catalog.root, rel)
        receipt = read_json(path, _RECEIPT_READ_LIMIT)
        if not isinstance(receipt, dict):
            receipt = None
    except (OSError, ValueError, TypeError):
        receipt = None
    receipt_cache[cache_key] = receipt
    return receipt


def _collect_source_originals(
    catalog: Catalog,
    all_versions: list[dict],
    deleting_version_ids: set[str],
    receipt_cache: dict[str, dict | None],
) -> list[Path]:
    """Collect original Siemens project paths/containers that must never be touched.

    Reads ``metadata['legacy_source']['path']`` directly from SQLite metadata
    without re-reading every receipt on disk. Only consults managed receipt JSON
    for target deleting versions (already cached) or legacy versions whose
    metadata omits ``legacy_source.path``.
    """
    originals: list[Path] = []
    seen: set[str] = set()

    def register(raw_path):
        if not isinstance(raw_path, str) or not raw_path.strip():
            return
        try:
            abs_path = _norm_path(_FilePath(raw_path))
        except (OSError, ValueError):
            return
        # Protect both the exact descriptor/folder and its containing directory for file descriptors.
        targets = [abs_path]
        if abs_path.suffix:
            targets.append(abs_path.parent)
        else:
            try:
                if abs_path.is_file():
                    targets.append(abs_path.parent)
            except OSError:
                pass
        for item in targets:
            key = path_key(str(item))
            if key not in seen:
                seen.add(key)
                originals.append(item)

    for version in all_versions:
        meta = version.get('metadata') or {}
        legacy_source = meta.get('legacy_source') or {}
        legacy_path = legacy_source.get('path')
        if legacy_path:
            register(legacy_path)
        is_target = version['version_id'] in deleting_version_ids
        is_legacy = (version.get('locator') or {}).get('kind') == 'workspace_legacy'
        if is_target or (not legacy_path and is_legacy):
            receipt = _read_receipt_cached(catalog, version, receipt_cache, verify_hash=False)
            if receipt is not None:
                register((receipt.get('request') or {}).get('source', {}).get('path'))
    return originals


def _discover_version_artifacts(
    catalog: Catalog,
    version: dict,
    workspace: Path | str | None,
    *,
    receipt_cache: dict[str, dict | None] | None = None,
    record_skips: bool = True,
) -> tuple[list[dict], list[dict]]:
    """Resolve candidate disk artifacts owned by one target version within strict boundaries.

    Returns ``(candidates, skipped)``. Every candidate includes ``path``,
    ``allowed_root``, ``kind`` (``'dir'`` or ``'file'``), ``label``, and
    ``version_id``. Paths outside ``catalog.root`` or the currently opened
    verified ``workspace`` are never added to ``candidates`` and are reported
    in ``skipped`` when ``record_skips`` is True.
    """
    if receipt_cache is None:
        receipt_cache = {}
    candidates: list[dict] = []
    skipped: list[dict] = []
    locator = version.get('locator') or {}
    kind = locator.get('kind')
    vid = version['version_id']
    lib_root = catalog.root.resolve()

    # 1. Version payload artifacts
    if kind == 'portable_bundle':
        try:
            versions_root = within(catalog.root, 'RAW/versions')
            expected_dir = within(catalog.root, f'RAW/versions/{vid}')
            manifest_rel = locator.get('manifest_path')
            if not isinstance(manifest_rel, str):
                raise ValueError('Отсутствует manifest_path переносимой версии.')
            manifest_path = within(catalog.root, manifest_rel)
            if path_key(str(manifest_path.parent.resolve())) != path_key(str(expected_dir.resolve())):
                raise ValueError('Путь переносимой версии выходит за пределы RAW/versions/<version_id>.')
            if expected_dir.exists() and expected_dir.is_dir():
                candidates.append({
                    'path': expected_dir,
                    'allowed_root': versions_root,
                    'kind': 'dir',
                    'label': 'portable_bundle',
                    'version_id': vid,
                })
        except (OSError, ValueError) as error:
            if record_skips:
                skipped.append({'path': str(locator.get('manifest_path') or f'RAW/versions/{vid}'), 'reason': str(error)})

    elif kind == 'workspace_legacy':
        receipt = None
        try:
            receipt = _read_receipt_cached(catalog, version, receipt_cache, verify_hash=True)
        except (OSError, ValueError, KeyError, TypeError) as error:
            if record_skips:
                skipped.append({
                    'path': str((version.get('metadata') or {}).get('receipt_reference', {}).get('path') or vid),
                    'reason': f'Квитанция недоступна для проверки артефактов RAW: {error}',
                })

        env = (
            (receipt or {}).get('request', {}).get('source', {}).get('format')
            or (version.get('metadata') or {}).get('legacy_source', {}).get('format')
        )

        if env == 'STEP7_CLASSIC' and receipt is not None:
            try:
                destination = no_links(receipt['request']['delivery']['destination']).resolve()
                output = no_links(receipt['result']['output_path']).resolve()
                if not output.is_relative_to(destination) or output == destination:
                    raise ValueError('Некорректный путь результата Classic в квитанции.')
                path_map = classic_path_map(catalog.root, receipt)
                if path_map is not None:
                    target = path_map(output)
                    if target.exists() and target.is_dir():
                        candidates.append({
                            'path': target,
                            'allowed_root': lib_root,
                            'kind': 'dir',
                            'label': 'classic_copied_run',
                            'version_id': vid,
                        })
                elif output.is_relative_to(lib_root) and output != lib_root:
                    relative = output.relative_to(lib_root).as_posix()
                    target = within(catalog.root, relative)
                    if target.exists() and target.is_dir():
                        candidates.append({
                            'path': target,
                            'allowed_root': lib_root,
                            'kind': 'dir',
                            'label': 'classic_in_library_run',
                            'version_id': vid,
                        })
                elif record_skips:
                    skipped.append({
                        'path': str(output),
                        'reason': 'Папка RAW Classic расположена за пределами папки библиотеки и не затрагивается.',
                    })
            except (OSError, ValueError, KeyError, TypeError) as error:
                if record_skips:
                    raw_out = str((receipt.get('result') or {}).get('output_path') or vid)
                    skipped.append({'path': raw_out, 'reason': f'Папка RAW Classic пропущена: {error}'})

        elif env in ('TIA_PORTAL', 'STARTER'):
            job_id = locator.get('job_id')
            is_starter = env == 'STARTER'
            job_subdir = 'starter' if is_starter else 'tia_v17'
            env_name = 'STARTER' if is_starter else 'TIA'
            export_label = 'starter_library_export' if is_starter else 'tia_library_export'
            ws_label = 'starter_workspace_job' if is_starter else 'tia_workspace_job'
            valid_job = _safe_segment(job_id) and (receipt is None or receipt.get('job_id') == job_id)
            if valid_job:
                # 1a. Job-specific delivery folder inside catalog.root (readable name or legacy export_<job_id>)
                try:
                    export_dir = find_delivery_dir(catalog.root, job_id, receipt)
                    if export_dir is None:
                        fallback_dir = within(catalog.root, f'export_{job_id}')
                        if fallback_dir.exists() and fallback_dir.is_dir():
                            export_dir = fallback_dir
                    if export_dir is not None and export_dir.exists() and export_dir.is_dir():
                        candidates.append({
                            'path': export_dir,
                            'allowed_root': lib_root,
                            'kind': 'dir',
                            'label': export_label,
                            'version_id': vid,
                        })
                except (OSError, ValueError) as error:
                    if record_skips:
                        skipped.append({'path': f'export_{job_id}', 'reason': str(error)})

                # Report external delivery folder honestly without touching it.
                if receipt is not None and record_skips:
                    try:
                        dest = no_links(receipt['request']['delivery']['destination']).resolve()
                        if not dest.is_relative_to(lib_root):
                            ext_export = find_delivery_dir(dest, job_id, receipt)
                            if ext_export is None:
                                fallback_ext = within(dest, f'export_{job_id}')
                                if fallback_ext.exists():
                                    ext_export = fallback_ext
                            if ext_export is not None and ext_export.exists():
                                skipped.append({
                                    'path': str(ext_export),
                                    'reason': f'Папка выгрузки {env_name} расположена за пределами папки библиотеки и не затрагивается.',
                                })
                    except (OSError, ValueError, KeyError):
                        pass

                # 1b. Job-specific folder strictly inside the currently opened verified workspace.
                # Never allow fallback to an external origin_workspace when working on a copy.
                if workspace is not None:
                    try:
                        current_ws = no_links(workspace).resolve()
                        verified_ws = legacy_workspace(workspace, version, catalog.root)
                        if path_key(str(verified_ws)) != path_key(str(current_ws)):
                            if record_skips:
                                skipped.append({
                                    'path': str(verified_ws / 'state' / 'jobs' / job_subdir / job_id),
                                    'reason': (
                                        f'Файлы задания {env_name} принадлежат сторонней (исходной) рабочей папке '
                                        'и не удаляются при работе с другой рабочей папкой.'
                                    ),
                                })
                        else:
                            jobs_root = within(verified_ws, f'state/jobs/{job_subdir}')
                            job_dir = within(verified_ws, f'state/jobs/{job_subdir}/{job_id}')
                            if job_dir.exists() and job_dir.is_dir():
                                candidates.append({
                                    'path': job_dir,
                                    'allowed_root': jobs_root,
                                    'kind': 'dir',
                                    'label': ws_label,
                                    'version_id': vid,
                                })
                            if receipt is not None and record_skips:
                                for item in (receipt.get('result') or {}).get('files') or ():
                                    rel = item.get('path')
                                    if not isinstance(rel, str):
                                        continue
                                    try:
                                        member = within(verified_ws, rel)
                                        if not member.resolve().is_relative_to(job_dir.resolve()) and member.exists():
                                            skipped.append({
                                                'path': str(member),
                                                'reason': f'Файл вне каталога задания state/jobs/{job_subdir}/<job_id> не удаляется.',
                                            })
                                    except (OSError, ValueError):
                                        continue
                    except (OSError, ValueError) as error:
                        if record_skips:
                            skipped.append({
                                'path': f'state/jobs/{job_subdir}/{job_id}',
                                'reason': f'Рабочая папка задания {env_name} не подтверждена и пропущена: {error}',
                            })
                elif record_skips and locator.get('origin_workspace'):
                    skipped.append({
                        'path': str(Path(locator['origin_workspace']) / f'state/jobs/{job_subdir}' / job_id),
                        'reason': 'Рабочая папка не указана; файлы в workspace не затрагивались.',
                    })
            elif record_skips:
                skipped.append({'path': str(job_id or vid), 'reason': f'Некорректный идентификатор задания {env_name}.'})

    # 2. Managed receipt copy inside catalog.root: Catalog/Receipts/<receipt_sha256>.json
    ref = (version.get('metadata') or {}).get('receipt_reference') or {}
    expected_receipt_rel = f"Catalog/Receipts/{version['receipt_sha256']}.json"
    if ref.get('path') == expected_receipt_rel and ref.get('sha256') == version['receipt_sha256']:
        try:
            receipts_root = within(catalog.root, 'Catalog/Receipts')
            receipt_copy = within(catalog.root, expected_receipt_rel)
            if receipt_copy.is_file():
                candidates.append({
                    'path': receipt_copy,
                    'allowed_root': receipts_root,
                    'kind': 'file',
                    'label': 'catalog_receipt_copy',
                    'version_id': vid,
                })
        except (OSError, ValueError) as error:
            if record_skips:
                skipped.append({'path': expected_receipt_rel, 'reason': str(error)})

    return candidates, skipped


def _classic_protected_paths_from_receipt(lib_root: Path, receipt: dict) -> list[Path]:
    """Extract Classic run folder path inside ``lib_root`` from parsed receipt JSON without re-hashing."""
    try:
        dest_raw = receipt['request']['delivery']['destination']
        out_raw = receipt['result']['output_path']
        destination = _norm_path(_FilePath(dest_raw))
        output = _norm_path(_FilePath(out_raw))
        if not output.is_relative_to(destination) or output == destination:
            return []
        relative = output.relative_to(destination)
        return [_norm_path(lib_root / relative)]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _build_protected_paths(
    catalog: Catalog,
    all_versions: list[dict],
    deleting_version_ids: set[str],
    all_indexed_version_ids: set[str],
    workspace: Path | str | None,
    raw_candidates: list[dict],
    receipt_cache: dict[str, dict | None],
) -> list[tuple[Path, str]]:
    """Build the full list of pre-normalized ``(path, reason)`` pairs protected from deletion.

    Deterministic paths for remaining/indexed versions (``RAW/versions/<vid>``,
    ``Catalog/Receipts/<sha>.json``, ``export_<job_id>``, and
    ``<workspace>/state/jobs/tia_v17/<job_id>``) are derived directly from
    catalog metadata without opening ``queue.sqlite`` or re-hashing files.
    Classic receipt JSONs are inspected only when ``raw_candidates`` includes a
    directory directly under ``catalog.root`` that could overlap a Classic run.
    """
    protected: list[tuple[Path, str]] = []
    lib_root = catalog.root.resolve()
    ws_root: Path | None = None

    # Core library structures and databases
    for rel in (
        '.factory-exporter-library.json',
        'Catalog',
        'Catalog/library.sqlite',
        'Catalog/Receipts',
        'Indexes',
        'Indexes/indexes.sqlite',
        'Documents',
        'RAW',
        'RAW/versions',
    ):
        protected.append((_norm_path(lib_root / rel), 'Служебный файл или папка библиотеки защищены от удаления.'))

    if workspace is not None:
        try:
            ws_root = no_links(workspace).resolve()
            for rel in (
                'state',
                'state/jobs',
                'state/jobs/queue.sqlite',
                'state/jobs/receipts',
                'state/jobs/tia_v17',
                'state/jobs/starter',
                'state/jobs/winccflex',
            ):
                protected.append((_norm_path(ws_root / rel), 'Служебный файл или папка рабочей области защищены от удаления.'))
        except (OSError, ValueError):
            ws_root = None

    # Any candidate belonging to a deleting version referenced by an inactive saved index
    # is protected directly without re-discovering its artifacts.
    for cand in raw_candidates:
        if cand.get('version_id') in all_indexed_version_ids:
            protected.append((_norm_path(cand['path']), 'Используется сохранённым снимком индекса Copilot.'))

    needs_classic_scan = any(
        cand.get('label') in ('classic_copied_run', 'classic_in_library_run')
        for cand in raw_candidates
    )
    needs_export_scan = any(
        cand.get('label') in ('tia_library_export', 'starter_library_export')
        for cand in raw_candidates
    )

    # Catalogued jobs can outlive their local receipt copies. Check for absence
    # only under the verified managed directory. Every actual read still passes
    # through within() and read_json() with their full path and link checks.
    receipt_dir = within(lib_root, 'Catalog/Receipts') if needs_export_scan else None

    # Every remaining catalog version and every version referenced by ANY saved index snapshot
    for version in all_versions:
        vid = version['version_id']
        is_remaining = vid not in deleting_version_ids
        is_indexed = vid in all_indexed_version_ids
        if not is_remaining and not is_indexed:
            continue
        reason = (
            'Используется другой версией в каталоге.'
            if is_remaining
            else 'Используется сохранённым снимком индекса Copilot.'
        )
        locator = version.get('locator') or {}
        meta = version.get('metadata') or {}
        kind = locator.get('kind')

        # 1. Portable bundle directory
        if kind == 'portable_bundle':
            protected.append((_norm_path(lib_root / 'RAW' / 'versions' / vid), reason))
            manifest_rel = locator.get('manifest_path')
            if isinstance(manifest_rel, str) and manifest_rel != f'RAW/versions/{vid}/MANIFEST.json':
                try:
                    protected.append((_norm_path(within(catalog.root, manifest_rel).parent), reason))
                except (OSError, ValueError):
                    pass

        # 2. Managed receipt copy inside Catalog/Receipts
        default_receipt_rel = f"Catalog/Receipts/{version['receipt_sha256']}.json"
        protected.append((_norm_path(lib_root / default_receipt_rel), reason))
        ref_path = (meta.get('receipt_reference') or {}).get('path')
        if isinstance(ref_path, str) and ref_path != default_receipt_rel:
            try:
                protected.append((_norm_path(within(catalog.root, ref_path)), reason))
            except (OSError, ValueError):
                pass

        # 3. Deterministic workspace_legacy paths (no queue.sqlite / no SHA-256)
        if kind == 'workspace_legacy':
            job_id = locator.get('job_id')
            if _safe_segment(job_id):
                protected.append((_norm_path(lib_root / f'export_{job_id}'), reason))
                if ws_root is not None:
                    protected.append((_norm_path(ws_root / 'state' / 'jobs' / 'tia_v17' / job_id), reason))
                    protected.append((_norm_path(ws_root / 'state' / 'jobs' / 'starter' / job_id), reason))
                    protected.append((_norm_path(ws_root / 'state' / 'jobs' / 'winccflex' / job_id), reason))
                if needs_export_scan:
                    fmt = (meta.get('legacy_source') or {}).get('format')
                    if fmt in (None, 'TIA_PORTAL', 'STARTER', 'WINCC_FLEXIBLE'):
                        missing = (ref_path == default_receipt_rel
                                   and re.fullmatch('[a-f0-9]{64}', version['receipt_sha256'])
                                   and not (receipt_dir / (version['receipt_sha256'] + '.json')).exists())
                        receipt = None if missing else _read_receipt_cached(catalog, version, receipt_cache, verify_hash=False)
                        if receipt is not None:
                            readable = delivery_folder_name(receipt)
                            protected.append((_norm_path(lib_root / readable), reason))
                            protected.append((_norm_path(lib_root / f'{readable}_{job_id}'), reason))

            # 4. Classic copied run directory (only scanned when a root-level Classic/export candidate exists)
            if needs_classic_scan:
                fmt = (meta.get('legacy_source') or {}).get('format')
                if fmt in (None, 'STEP7_CLASSIC'):
                    receipt = _read_receipt_cached(catalog, version, receipt_cache, verify_hash=False)
                    if receipt is not None and (receipt.get('request') or {}).get('source', {}).get('format') == 'STEP7_CLASSIC':
                        for classic_path in _classic_protected_paths_from_receipt(lib_root, receipt):
                            protected.append((classic_path, reason))

    return protected


def _safe_measure(path: Path) -> tuple[int, list[dict]]:
    """Measure bytes of a file or directory without ever following symlinks/junctions."""
    skipped: list[dict] = []
    try:
        info = os.lstat(os.fspath(_FilePath(path)))
    except OSError as error:
        return 0, [{'path': str(path), 'reason': str(error)}]
    if _is_reparse(info):
        return 0, [{'path': str(path), 'reason': 'Обнаружена символическая ссылка или junction; путь пропущен.'}]
    if not stat.S_ISDIR(info.st_mode):
        return info.st_size, skipped

    total = 0
    stack = [_FilePath(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(os.fspath(current)) as entries:
                for entry in entries:
                    entry_path = _FilePath(entry.path)
                    try:
                        einfo = os.lstat(os.fspath(entry_path))
                    except OSError as error:
                        skipped.append({'path': str(entry_path), 'reason': str(error)})
                        continue
                    if _is_reparse(einfo):
                        skipped.append({
                            'path': str(entry_path),
                            'reason': 'Обнаружена символическая ссылка или junction внутри папки; путь пропущен.',
                        })
                        continue
                    if stat.S_ISDIR(einfo.st_mode):
                        stack.append(entry_path)
                    else:
                        total += einfo.st_size
        except OSError as error:
            skipped.append({'path': str(current), 'reason': str(error)})
    return total, skipped


def _filter_candidates(
    raw_candidates: list[dict],
    pre_skipped: list[dict],
    protected: list[tuple[Path, str]],
    originals: list[Path],
    *, measure_disk: bool = True,
) -> tuple[list[dict], list[dict], int]:
    """Validate boundaries/protection; optionally estimate bytes for preview only.

    Execution skips the size walk; _delete_approved rechecks each filesystem
    entry (including reparse points) and counts actual deleted bytes.
    """
    approved: list[dict] = []
    skipped: list[dict] = list(pre_skipped)
    seen_keys: set[str] = set()
    total_bytes = 0

    for cand in raw_candidates:
        target = cand['path']
        allowed_root = cand['allowed_root']
        try:
            checked_root = _norm_path(no_links(allowed_root).resolve())
            checked_target = _norm_path(no_links(target).resolve())
        except (OSError, ValueError) as error:
            skipped.append({'path': str(target), 'reason': f'Путь не прошёл проверку безопасности: {error}'})
            continue

        key = path_key(str(checked_target))
        if key in seen_keys:
            continue
        seen_keys.add(key)

        if not checked_target.is_relative_to(checked_root) or checked_target == checked_root:
            skipped.append({
                'path': str(checked_target),
                'reason': 'Путь выходит за допустимую границу удаления и пропущен.',
            })
            continue

        # Never overlap with any original Siemens project path
        original_hit = next((orig for orig in originals if _paths_overlap_norm(checked_target, orig)), None)
        if original_hit is not None:
            skipped.append({
                'path': str(checked_target),
                'reason': 'Защищено: путь пересекается с исходным проектом Siemens.',
            })
            continue

        # Never overlap with any protected library/workspace file, remaining version, or saved index
        block_reason = None
        root_ancestors = set(checked_root.parents)
        for prot_resolved, reason in protected:
            # A specific child inside a protected container root (e.g. Catalog/Receipts/<sha>.json
            # or RAW/versions/<vid>) is allowed as long as it does not equal the container itself.
            if prot_resolved == checked_root and checked_target != checked_root:
                continue
            if prot_resolved in root_ancestors and checked_target != prot_resolved:
                continue
            if _paths_overlap_norm(checked_target, prot_resolved):
                block_reason = reason
                break

        if block_reason is not None:
            skipped.append({'path': str(checked_target), 'reason': block_reason})
            continue

        size, measure_skips = _safe_measure(checked_target) if measure_disk else (0, [])
        skipped.extend(measure_skips)
        total_bytes += size
        approved.append({**cand, 'path': checked_target, 'allowed_root': checked_root, 'bytes': size})

    return approved, skipped, total_bytes


def _clear_readonly(path: Path) -> None:
    """Clear Windows/POSIX read-only bits before deleting immutable published artifacts."""
    os_path = os.fspath(_FilePath(path))
    try:
        info = os.lstat(os_path)
        os.chmod(os_path, info.st_mode | stat.S_IWRITE | stat.S_IWUSR)
    except OSError:
        try:
            os.chmod(os_path, stat.S_IWRITE)
        except OSError:
            pass


def _delete_tree_safe(directory: Path, allowed_root: Path) -> dict:
    """Recursively delete a directory bottom-up without following symlinks/junctions."""
    result = {'bytes_freed': 0, 'deleted_files': 0, 'deleted_dirs': 0, 'skipped': [], 'had_skips': False}
    dir_path = _FilePath(directory)
    try:
        checked = _norm_path(no_links(dir_path).resolve())
        if not checked.is_relative_to(allowed_root) or checked == allowed_root:
            result['skipped'].append({'path': str(dir_path), 'reason': 'Путь выходит за пределы разрешённого корня.'})
            result['had_skips'] = True
            return result
        info = os.lstat(os.fspath(dir_path))
        if _is_reparse(info):
            result['skipped'].append({'path': str(dir_path), 'reason': 'Обнаружена символическая ссылка или junction; путь пропущен.'})
            result['had_skips'] = True
            return result
    except (OSError, ValueError) as error:
        result['skipped'].append({'path': str(dir_path), 'reason': str(error)})
        result['had_skips'] = True
        return result

    try:
        with os.scandir(os.fspath(dir_path)) as entries:
            children = list(entries)
    except OSError as error:
        result['skipped'].append({'path': str(dir_path), 'reason': str(error)})
        result['had_skips'] = True
        return result

    for entry in children:
        entry_path = _FilePath(entry.path)
        try:
            einfo = os.lstat(os.fspath(entry_path))
        except OSError as error:
            result['skipped'].append({'path': str(entry_path), 'reason': str(error)})
            result['had_skips'] = True
            continue
        if _is_reparse(einfo):
            result['skipped'].append({
                'path': str(entry_path),
                'reason': 'Обнаружена символическая ссылка или junction; путь пропущен.',
            })
            result['had_skips'] = True
            continue
        if stat.S_ISDIR(einfo.st_mode):
            sub = _delete_tree_safe(entry_path, allowed_root)
            result['bytes_freed'] += sub['bytes_freed']
            result['deleted_files'] += sub['deleted_files']
            result['deleted_dirs'] += sub['deleted_dirs']
            result['skipped'].extend(sub['skipped'])
            if sub['had_skips']:
                result['had_skips'] = True
        else:
            try:
                _clear_readonly(entry_path)
                os.unlink(os.fspath(entry_path))
                result['bytes_freed'] += einfo.st_size
                result['deleted_files'] += 1
            except OSError as error:
                result['skipped'].append({'path': str(entry_path), 'reason': str(error)})
                result['had_skips'] = True

    if not result['had_skips']:
        try:
            _clear_readonly(dir_path)
            os.rmdir(os.fspath(dir_path))
            result['deleted_dirs'] += 1
        except OSError as error:
            result['skipped'].append({'path': str(dir_path), 'reason': str(error)})
            result['had_skips'] = True
    return result


def _delete_approved(approved: list[dict]) -> dict:
    """Execute physical deletion for already-validated exclusive candidates."""
    bytes_freed = 0
    deleted_files_count = 0
    deleted_dirs_count = 0
    deleted_paths: list[str] = []
    skipped_paths: list[dict] = []

    for cand in approved:
        target = cand['path']
        allowed_root = cand['allowed_root']
        try:
            checked_root = _norm_path(no_links(allowed_root).resolve())
            checked_target = _norm_path(no_links(target).resolve())
            if not checked_target.is_relative_to(checked_root) or checked_target == checked_root:
                skipped_paths.append({'path': str(target), 'reason': 'Путь выходит за допустимую границу удаления.'})
                continue
        except (OSError, ValueError) as error:
            skipped_paths.append({'path': str(target), 'reason': str(error)})
            continue

        if not checked_target.exists():
            continue

        if cand['kind'] == 'file':
            try:
                info = os.lstat(os.fspath(_FilePath(checked_target)))
                if _is_reparse(info):
                    skipped_paths.append({'path': str(checked_target), 'reason': 'Обнаружена символическая ссылка; файл пропущен.'})
                    continue
                _clear_readonly(checked_target)
                os.unlink(os.fspath(_FilePath(checked_target)))
                bytes_freed += info.st_size
                deleted_files_count += 1
                deleted_paths.append(str(checked_target))
            except OSError as error:
                skipped_paths.append({'path': str(checked_target), 'reason': str(error)})
        else:
            outcome = _delete_tree_safe(checked_target, checked_root)
            bytes_freed += outcome['bytes_freed']
            deleted_files_count += outcome['deleted_files']
            deleted_dirs_count += outcome['deleted_dirs']
            skipped_paths.extend(outcome['skipped'])
            if not outcome['had_skips']:
                deleted_paths.append(str(checked_target))

    return {
        'bytes_freed': bytes_freed,
        'deleted_files_count': deleted_files_count,
        'deleted_dirs_count': deleted_dirs_count,
        'deleted_paths': deleted_paths,
        'skipped_paths': skipped_paths,
    }


def _all_catalog_versions_light(catalog: Catalog) -> list[dict]:
    """Read minimal version records across the entire catalog in one SQLite query."""
    with catalog._connection() as db:
        rows = db.execute(
            'SELECT version_id, project_pack_id, receipt_sha256, locator, metadata FROM versions'
        ).fetchall()
    return [
        {
            'version_id': row['version_id'],
            'project_pack_id': row['project_pack_id'],
            'receipt_sha256': row['receipt_sha256'],
            'locator': json.loads(row['locator']),
            'metadata': json.loads(row['metadata']),
        }
        for row in rows
    ]


def _resolve_disk_plan(
    catalog: Catalog,
    target_versions: list[dict],
    deleting_vids: set[str],
    all_indexed_version_ids: set[str],
    workspace: Path | str | None,
    *, measure_disk: bool = True,
) -> tuple[list[dict], list[dict], int]:
    """Discover and validate deletable disk artifacts, skipping catalog-wide scans when empty."""
    receipt_cache: dict[str, dict | None] = {}
    raw_candidates: list[dict] = []
    pre_skipped: list[dict] = []
    for version in target_versions:
        cands, skips = _discover_version_artifacts(
            catalog, version, workspace, receipt_cache=receipt_cache, record_skips=True
        )
        raw_candidates.extend(cands)
        pre_skipped.extend(skips)

    if not raw_candidates:
        return [], pre_skipped, 0

    all_versions = _all_catalog_versions_light(catalog)
    protected = _build_protected_paths(
        catalog, all_versions, deleting_vids, all_indexed_version_ids, workspace, raw_candidates, receipt_cache
    )
    originals = _collect_source_originals(catalog, all_versions, deleting_vids, receipt_cache)
    return _filter_candidates(raw_candidates, pre_skipped, protected, originals, measure_disk=measure_disk)


def inspect_project_deletion(catalog, project_pack_id: str, workspace=None, *, include_disk_plan: bool = True, measure_disk: bool = True) -> dict:
    """Preview Project Pack deletion, with optional artifact planning and size walks.

    Defaults preserve full preview behavior. A blocked target skips disk planning;
    include_disk_plan=False reads only metadata and the active index lock.
    measure_disk=False retains every boundary/protection check but omits byte
    estimates, which execution obtains from files actually removed.
    """
    catalog = _as_catalog(catalog)
    _uuid(project_pack_id)
    project = catalog.get_project(project_pack_id)
    versions = catalog.list_versions(project_pack_id)
    deleting_vids = {v['version_id'] for v in versions}

    index_info = _collect_index_references(catalog, project_pack_id=project_pack_id, include_snapshots=include_disk_plan)
    blocked = index_info['active_blocked']
    block_reason = (
        'Удаление заблокировано: этот Project Pack используется действующим (подключённым) '
        'индексом Copilot. Сначала отключите или смените действующий индекс.'
        if blocked
        else ''
    )

    affected_systems = [
        {'system_id': s['system_id'], 'display_name': s['display_name']}
        for s in (catalog.list_systems() if not blocked and include_disk_plan else [])
        if project_pack_id in s.get('member_project_pack_ids', ())
    ]
    linked_documents = [
        {'document_id': d['document_id'], 'display_name': d['display_name']}
        for d in (Documents(catalog).list_documents(project_pack_id) if not blocked and include_disk_plan else [])
    ]

    approved, skipped, disk_bytes = _resolve_disk_plan(
        catalog, versions, deleting_vids, index_info['all_indexed_version_ids'], workspace, measure_disk=measure_disk
    ) if include_disk_plan and not blocked else ([], [], 0)

    return {
        'scope': 'project',
        'project_pack_id': project_pack_id,
        'display_name': project['display_name'],
        'environment': project['environment'],
        'version_count': len(versions),
        'version_ids': [v['version_id'] for v in versions],
        'size_bytes': project['size_bytes'],
        'disk_bytes_estimate': disk_bytes,
        'affected_systems': affected_systems,
        'linked_documents': linked_documents,
        'blocked': blocked,
        'block_reason': block_reason,
        'active_index_id': index_info['active_index_id'],
        'inactive_index_count': index_info['inactive_index_count'],
        'inactive_index_ids': index_info['inactive_index_ids'],
        'deletable_paths': [str(c['path']) for c in approved],
        'skipped_paths': skipped,
        '_approved': approved,
    }


def inspect_version_deletion(catalog, project_pack_id: str, version_id: str, workspace=None, *, include_disk_plan: bool = True, measure_disk: bool = True) -> dict:
    """Preview one RAW version; planning/measurement flags match project inspection.

    Active index locks always apply. No artifact discovery runs for blocked or
    metadata-only operations; omitting measurement preserves deletion safety.
    """
    catalog = _as_catalog(catalog)
    _uuid(project_pack_id)
    _uuid(version_id)
    project = catalog.get_project(project_pack_id)
    version = catalog.get_version(version_id)
    if version['project_pack_id'] != project_pack_id:
        raise CatalogError('CATALOG_FOREIGN_DELETE_VERSION')

    project_versions = catalog.list_versions(project_pack_id)
    deleting_vids = {version_id}

    index_info = _collect_index_references(catalog, project_pack_id=project_pack_id, version_id=version_id,
                                           include_snapshots=include_disk_plan)
    blocked = index_info['active_blocked']
    block_reason = (
        'Удаление заблокировано: эта версия RAW используется действующим (подключённым) '
        'индексом Copilot. Сначала отключите или смените действующий индекс.'
        if blocked
        else ''
    )

    approved, skipped, disk_bytes = _resolve_disk_plan(
        catalog, [version], deleting_vids, index_info['all_indexed_version_ids'], workspace, measure_disk=measure_disk
    ) if include_disk_plan and not blocked else ([], [], 0)

    return {
        'scope': 'version',
        'project_pack_id': project_pack_id,
        'display_name': project['display_name'],
        'environment': project['environment'],
        'version_id': version_id,
        'receipt_sha256': version['receipt_sha256'],
        'exported_at': version['exported_at'],
        'completeness': version['completeness'],
        'size_bytes': version['size_bytes'],
        'is_primary': bool(version.get('is_primary')),
        'remaining_version_count': max(0, len(project_versions) - 1),
        'disk_bytes_estimate': disk_bytes,
        'blocked': blocked,
        'block_reason': block_reason,
        'active_index_id': index_info['active_index_id'],
        'inactive_index_count': index_info['inactive_index_count'],
        'inactive_index_ids': index_info['inactive_index_ids'],
        'deletable_paths': [str(c['path']) for c in approved],
        'skipped_paths': skipped,
        '_approved': approved,
    }


def execute_project_deletion(catalog, project_pack_id: str, *, delete_files: bool = False, workspace=None) -> dict:
    """Delete a Project Pack from the catalog and optionally remove its exclusive RAW files."""
    if type(delete_files) is not bool:
        raise CatalogError('DELETE_FILES_FLAG_INVALID')
    catalog = _as_catalog(catalog)
    plan = inspect_project_deletion(catalog, project_pack_id, workspace=workspace,
                                    include_disk_plan=delete_files, measure_disk=False)
    if plan['blocked']:
        raise CatalogError(plan['block_reason'])

    removed = catalog.delete_project(project_pack_id)
    disk = (
        _delete_approved(plan['_approved'])
        if delete_files
        else {'bytes_freed': 0, 'deleted_files_count': 0, 'deleted_dirs_count': 0, 'deleted_paths': [], 'skipped_paths': []}
    )
    all_skipped = list(plan['skipped_paths']) + disk['skipped_paths'] if delete_files else []
    return {
        'scope': 'project',
        'project_pack_id': project_pack_id,
        'display_name': removed['display_name'],
        'deleted_version_count': len(removed.get('versions', ())),
        'deleted_version_ids': [v['version_id'] for v in removed.get('versions', ())],
        'delete_files': delete_files,
        'bytes_freed': disk['bytes_freed'],
        'deleted_files_count': disk['deleted_files_count'],
        'deleted_dirs_count': disk['deleted_dirs_count'],
        'deleted_paths': disk['deleted_paths'],
        'skipped_paths': all_skipped,
        'inactive_index_count': plan['inactive_index_count'],
    }


def execute_version_deletion(catalog, project_pack_id: str, version_id: str, *, delete_files: bool = False, workspace=None) -> dict:
    """Delete one RAW version from the catalog and optionally remove its exclusive RAW files."""
    if type(delete_files) is not bool:
        raise CatalogError('DELETE_FILES_FLAG_INVALID')
    catalog = _as_catalog(catalog)
    plan = inspect_version_deletion(catalog, project_pack_id, version_id, workspace=workspace,
                                    include_disk_plan=delete_files, measure_disk=False)
    if plan['blocked']:
        raise CatalogError(plan['block_reason'])

    removed = catalog.delete_version(project_pack_id, version_id)
    disk = (
        _delete_approved(plan['_approved'])
        if delete_files
        else {'bytes_freed': 0, 'deleted_files_count': 0, 'deleted_dirs_count': 0, 'deleted_paths': [], 'skipped_paths': []}
    )
    all_skipped = list(plan['skipped_paths']) + disk['skipped_paths'] if delete_files else []
    return {
        'scope': 'version',
        'project_pack_id': project_pack_id,
        'display_name': plan['display_name'],
        'version_id': version_id,
        'receipt_sha256': removed['receipt_sha256'],
        'was_primary': bool(removed.get('is_primary')),
        'deleted_version_count': 1,
        'deleted_version_ids': [version_id],
        'delete_files': delete_files,
        'bytes_freed': disk['bytes_freed'],
        'deleted_files_count': disk['deleted_files_count'],
        'deleted_dirs_count': disk['deleted_dirs_count'],
        'deleted_paths': disk['deleted_paths'],
        'skipped_paths': all_skipped,
        'inactive_index_count': plan['inactive_index_count'],
    }
