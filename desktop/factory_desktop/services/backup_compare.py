"""Stage B3 service: compare published project backups at file level (files.json)
and engineering-object level (RAW via ``pack_compare.py``).

Invariants:
- Reuses ``pack_compare.compare_members`` and ``refine_tia_xml_comparison`` directly so
  ``MISSING_UNKNOWN`` (partial exports) and ``EXCLUDED_BY_PROFILE`` (TIA Compact vs Full)
  behave identically to Project Pack comparison.
- Never silently substitutes another backup without reporting ``base_shifted`` and the
  exact skipped intermediate backups (``copy_only`` / ``FAILED`` RAW).
- Verified file text diffs read strictly from ``payload.zip`` with SHA-256 checks against
  ``files.json``; binary files are labeled honestly without garbage dumps.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import uuid

from coordinator import backup_vault
from coordinator.files import digest, no_links, within
from coordinator.pack_catalog import Catalog, MARKER as CATALOG_MARKER
from factory_desktop.services.pack_compare import (
    compare_members,
    refine_tia_xml_comparison,
    text_diff,
)
from factory_desktop.services.pack_sources import version_tia_profile
from factory_desktop.services.pack_version import load_saved_version


def _find_catalog_version_by_receipt(
    library_root: Path,
    receipt_sha256: str,
    version_id: str | None = None,
) -> tuple[dict, dict] | None:
    """Look up a registered ``(pack, version)`` in a managed library Catalog."""
    if not (library_root / CATALOG_MARKER).is_file():
        return None
    cat = Catalog(library_root)
    for pack in cat.list_projects_with_versions():
        for ver in pack.get('versions') or ():
            if ver.get('receipt_sha256') == receipt_sha256 or (version_id and ver.get('version_id') == version_id):
                return pack, ver
    return None


def _find_queue_receipt(workspace: Path, backup_record: dict) -> tuple[str, dict, dict, dict] | None:
    """Locate and SHA-256 verify the pinned queue job row for a backup's READY RAW export."""
    db_path = within(workspace, 'state/jobs/queue.sqlite')
    if not db_path.is_file():
        return None
    target_sha = str(backup_record.get('raw_receipt_sha256') or '')
    target_job = str(backup_record.get('raw_job_id') or '')

    with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)) as db:
        if target_job:
            rows = db.execute(
                'SELECT id, state, request, details, updated FROM jobs WHERE id = ?',
                (target_job,),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT id, state, request, details, updated FROM jobs WHERE state IN ('SUCCEEDED', 'PARTIAL') ORDER BY updated DESC"
            ).fetchall()

    for job_id, state, req_json, det_json, updated in rows:
        if state not in ('SUCCEEDED', 'PARTIAL'):
            continue
        try:
            request = json.loads(req_json)
            details = json.loads(det_json)
        except ValueError:
            continue
        ref = details.get('receipt') or {}
        if target_sha and ref.get('sha256') != target_sha:
            continue
        if details.get('sealed') is not True or details.get('cleanup_proven') is not True:
            continue
        rpath = within(workspace, ref['path'])
        if not rpath.is_file() or digest(rpath) != ref['sha256']:
            raise ValueError('RAW_RECEIPT_CHANGED')
        return job_id, request, details, {'state': state, 'updated': updated}
    return None


def _register_single_backup_receipt_if_catalog(
    workspace: Path,
    library_root: Path,
    destination: str,
    receipt_sha256: str,
) -> tuple[dict, dict] | None:
    """Ensure a freshly completed backup RAW receipt in an owned library is visible to Catalog."""
    if not (library_root / CATALOG_MARKER).is_file():
        return None
    found = _find_catalog_version_by_receipt(library_root, receipt_sha256)
    if found is not None:
        return found
    try:
        from factory_desktop.services.pack_sources import register_saved_packs, scan_saved_packs
        scan = scan_saved_packs(workspace, destination or str(library_root), marker_library=library_root)
        matching_projects = [
            p for p in scan.get('projects') or ()
            if any(v.get('receipt_sha256') == receipt_sha256 for v in p.get('versions') or ())
        ]
        if matching_projects:
            cat = Catalog(library_root)
            register_saved_packs(cat, {'projects': matching_projects, 'warnings': []}, link_systems=False)
            return _find_catalog_version_by_receipt(library_root, receipt_sha256)
    except (OSError, ValueError):
        return None
    return None


def load_backup_raw_members(
    workspace: str | Path,
    backup_record: dict,
    *,
    library_root: str | Path | None = None,
) -> dict:
    """Load verified RAW members for a single backup snapshot with ``raw_status == 'READY'``.

    Supports both:
    - Managed ``Catalog`` versions (including portable bundles, STARTER, WinCC flexible,
      TIA Portal, and STEP 7 Classic);
    - Direct pinned ``queue.sqlite`` receipts (STEP 7 Classic NativeReader / COM, TIA Portal)
      even before a managed library catalog is initialized.
    """
    ws = no_links(Path(workspace).resolve())
    if backup_record.get('raw_status') != 'READY' or not backup_record.get('raw_receipt_sha256'):
        raise ValueError(f"BACKUP_RAW_NOT_READY: {backup_record.get('backup_id')}")

    receipt_sha = str(backup_record['raw_receipt_sha256'])
    raw_ver_id = backup_record.get('raw_version_id')
    raw_dest = backup_record.get('raw_destination')

    # Candidate library roots (prefer explicit library_root, then backup's recorded raw_destination).
    lib_candidates: list[Path] = []
    for cand in (library_root, raw_dest):
        if cand:
            try:
                p = no_links(Path(cand).resolve())
                if p not in lib_candidates and (p / CATALOG_MARKER).is_file():
                    lib_candidates.append(p)
            except (OSError, ValueError):
                continue

    # 1) Managed Catalog lookup (covers portable bundles + registered STARTER/WinCCflex/Classic/TIA).
    for lib in lib_candidates:
        found = _find_catalog_version_by_receipt(lib, receipt_sha, raw_ver_id)
        if found is None and raw_dest:
            found = _register_single_backup_receipt_if_catalog(ws, lib, str(raw_dest), receipt_sha)
        if found is not None:
            pack, version = found
            loaded = load_saved_version(ws, pack, version, (), library_root=lib)
            env = str(pack.get('environment') or backup_record.get('environment') or '')
            profile = version_tia_profile(version, env) or backup_record.get('raw_profile')
            completeness = str(version.get('completeness') or backup_record.get('raw_completeness') or 'UNKNOWN')
            return {
                'raws': loaded['raws'],
                'environment': env,
                'completeness': completeness,
                'profile': profile,
                'version_id': version.get('version_id'),
                'receipt_sha256': receipt_sha,
                'project_pack_id': pack.get('project_pack_id'),
                'library_root': str(lib),
            }

    # 2) Direct pinned queue receipt lookup (STEP 7 Classic / TIA without a managed Catalog).
    qhit = _find_queue_receipt(ws, backup_record)
    if qhit is None:
        raise ValueError(f'BACKUP_RAW_RECEIPT_NOT_FOUND: {receipt_sha[:12]}')

    job_id, request, details, row_meta = qhit
    env = str((request.get('source') or {}).get('format') or backup_record.get('environment') or '')
    ref = details['receipt']
    synthetic_pack_id = str(
        backup_record.get('raw_project_pack_id')
        or backup_record.get('project_pack_id')
        or uuid.uuid5(uuid.NAMESPACE_URL, f"factory-backup-pack:{backup_record['project_id']}")
    )
    synthetic_ver_id = str(
        raw_ver_id
        or uuid.uuid5(uuid.NAMESPACE_URL, f'factory-backup-raw:{synthetic_pack_id}:{receipt_sha}')
    )
    pack = {
        'project_pack_id': synthetic_pack_id,
        'display_name': backup_record.get('display_name') or backup_record['project_id'],
        'environment': env,
    }
    version = {
        'version_id': synthetic_ver_id,
        'project_pack_id': synthetic_pack_id,
        'receipt_sha256': receipt_sha,
        'exported_at': str(details.get('finished_utc') or row_meta['updated'] or ''),
        'integrity': 'VERIFIED',
        'completeness': str(backup_record.get('raw_completeness') or ('PARTIAL' if row_meta['state'] == 'PARTIAL' else 'COMPLETE')),
        'locator': {
            'kind': 'workspace_legacy',
            'job_id': job_id,
            'receipt_path': ref['path'],
            'origin_workspace': str(ws),
        },
        'metadata': {
            'legacy_source': request.get('source') or {},
            **(
                {'tia_export_profile': backup_record['raw_profile']}
                if backup_record.get('raw_profile') else {}
            ),
        },
    }
    loaded = load_saved_version(ws, pack, version, (), library_root=None)
    profile = version_tia_profile(version, env) or backup_record.get('raw_profile')
    return {
        'raws': loaded['raws'],
        'environment': env,
        'completeness': version['completeness'],
        'profile': profile,
        'version_id': synthetic_ver_id,
        'receipt_sha256': receipt_sha,
        'project_pack_id': synthetic_pack_id,
        'library_root': None,
    }


def _effective_after_complete(loaded_after: dict, backup_after: dict) -> bool:
    """Apply the same strict completeness rules as ``VersionComparison`` (never fake deletion)."""
    if str(loaded_after.get('completeness') or '').upper() != 'COMPLETE':
        return False
    if str(backup_after.get('raw_completeness') or 'COMPLETE').upper() == 'PARTIAL':
        return False
    for raw in loaded_after.get('raws') or ():
        meta = raw.get('metadata') or {}
        if meta.get('starter_parse_completeness') in ('PARTIAL', 'FAILED', 'UNKNOWN'):
            return False
        if meta.get('winccflex_parse_completeness') in ('PARTIAL', 'FAILED', 'UNKNOWN'):
            return False
    return True


def compare_backup_snapshots(
    workspace: str | Path,
    before_backup_id: str,
    after_backup_id: str,
    *,
    library_root: str | Path | None = None,
    include_engineering: bool = True,
    preserve_order: bool = False,
) -> dict:
    """Compute both verified file-level diff (``files.json``) and engineering RAW diff (``pack_compare``).

    Always reports exact provenance, whether the engineering comparison baseline shifted due to
    an intermediate/selected ``copy_only`` or ``FAILED`` RAW snapshot, and preserves
    ``MISSING_UNKNOWN`` and ``EXCLUDED_BY_PROFILE`` states verbatim.
    """
    ws = no_links(Path(workspace).resolve())
    backup_vault.sync_backup_raw_jobs(ws)

    pair = backup_vault.resolve_backup_comparison_pair(
        ws, before_backup_id, after_backup_id, preserve_order=preserve_order
    )
    file_before = pair['file_before']
    file_after = pair['file_after']
    file_diff = backup_vault.compare_backup_files(
        file_before['snapshot_dir'],
        file_after['snapshot_dir'],
    )

    engineering: dict = {
        'available': False,
        'mode': pair['engineering_mode'],
        'unavailable_reason': pair['unavailable_reason'],
        'base_shifted': pair['base_shifted'],
        'before_backup': pair['effective_before'],
        'after_backup': pair['effective_after'],
        'skipped_without_raw': pair['skipped_without_raw'],
        'rows': [],
        'counts': {},
        'before_raws': [],
        'after_raws': [],
        'after_complete': False,
        'before_profile': None,
        'after_profile': None,
        'error': '',
    }

    if include_engineering and pair['engineering_mode'] in ('EXACT_PAIR', 'SHIFTED_BEFORE_BASE'):
        eff_before = pair['effective_before']
        eff_after = pair['effective_after']
        try:
            loaded_before = load_backup_raw_members(ws, eff_before, library_root=library_root)
            loaded_after = load_backup_raw_members(ws, eff_after, library_root=library_root)
            after_complete = _effective_after_complete(loaded_after, eff_after)
            before_profile = loaded_before.get('profile')
            after_profile = loaded_after.get('profile')
            rows = compare_members(
                loaded_before['raws'],
                loaded_after['raws'],
                after_complete=after_complete,
                before_profile=before_profile,
                after_profile=after_profile,
            )
            if loaded_after.get('environment') == 'TIA_PORTAL':
                refine_tia_xml_comparison(rows, ws)
            engineering.update({
                'available': True,
                'rows': rows,
                'counts': dict(Counter(r['state'] for r in rows)),
                'before_raws': loaded_before['raws'],
                'after_raws': loaded_after['raws'],
                'after_complete': after_complete,
                'before_completeness': loaded_before.get('completeness'),
                'after_completeness': loaded_after.get('completeness'),
                'before_profile': before_profile,
                'after_profile': after_profile,
                'environment': loaded_after.get('environment'),
            })
        except (OSError, ValueError, KeyError, TypeError) as exc:
            engineering['available'] = False
            engineering['unavailable_reason'] = 'RAW_LOAD_ERROR'
            engineering['error'] = str(exc)

    return {
        'pair': pair,
        'file_diff': file_diff,
        'engineering': engineering,
    }


def backup_file_member_diff(
    before_snapshot_dir: str | Path,
    after_snapshot_dir: str | Path,
    relative_path: str,
    *,
    state: str,
    old_label: str = 'Предыдущая копия',
    new_label: str = 'Выбранная копия',
) -> dict:
    """Load verified text diff or honest binary comparison summary for one ``files.json`` member."""
    if relative_path.endswith('/'):
        return {
            'binary': False,
            'text': f'Пустой каталог: {relative_path} ({state})',
        }

    if state == 'CHANGED':
        left = backup_vault.read_backup_member_text(before_snapshot_dir, relative_path)
        right = backup_vault.read_backup_member_text(after_snapshot_dir, relative_path)
        if left['truncated'] or right['truncated']:
            return {
                'binary': True,
                'text': (
                    f'Файл превышает предел текстового просмотра.\n'
                    f'--- {old_label}: {left["bytes"]} Б · SHA-256 {left["sha256"]}\n'
                    f'+++ {new_label}: {right["bytes"]} Б · SHA-256 {right["sha256"]}\n'
                ),
            }
        if left['binary'] or right['binary']:
            delta = right['bytes'] - left['bytes']
            sign = '+' if delta > 0 else ''
            return {
                'binary': True,
                'text': (
                    f'Бинарный файл проекта: {relative_path}\n'
                    f'--- {old_label}: {left["bytes"]} Б · SHA-256 {left["sha256"]}\n'
                    f'+++ {new_label}: {right["bytes"]} Б · SHA-256 {right["sha256"]}\n'
                    f'Разница размера: {sign}{delta} Б\n'
                ),
            }
        diff = text_diff(left['text'], right['text'], old_label=old_label, new_label=new_label)
        if not diff:
            diff = (
                'Текст совпадает; различаются байты или кодировка.\n'
                f'--- {old_label}: SHA-256 {left["sha256"]}\n'
                f'+++ {new_label}: SHA-256 {right["sha256"]}\n'
            )
        return {
            'binary': False,
            'text': diff,
            'before_text': left['text'],
            'after_text': right['text'],
        }

    snap = after_snapshot_dir if state in ('ADDED', 'SAME') else before_snapshot_dir
    side_label = new_label if state in ('ADDED', 'SAME') else old_label
    entry = backup_vault.read_backup_member_text(snap, relative_path)
    if entry['truncated']:
        return {
            'binary': True,
            'text': f'Файл превышает предел просмотра.\n{side_label}: {entry["bytes"]} Б · SHA-256 {entry["sha256"]}\n',
        }
    if entry['binary']:
        return {
            'binary': True,
            'text': f'Бинарный файл проекта: {relative_path}\n{side_label}: {entry["bytes"]} Б · SHA-256 {entry["sha256"]}\n',
        }
    body = entry['text'] or ''
    return {
        'binary': False,
        'text': body or 'Файл пуст.',
        'before_text': body if state in ('REMOVED', 'MISSING_UNKNOWN', 'SAME') else '',
        'after_text': body if state in ('ADDED', 'SAME') else '',
    }
