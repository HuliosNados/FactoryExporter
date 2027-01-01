"""Stage I1: Coalesced background FTS5 index refresh coordinator with conditional atomic activation.

Design invariants (BACKUPS_LIVE_MCP_ROADMAP_RU.md §4 & Acceptance I01/I02):
- Per-project selection policy: ``pinned`` (keep exact pinned version) or ``track_latest``
  (follow latest verified version). A ``COMPLETE`` version is NEVER replaced by a ``PARTIAL``
  or ``UNKNOWN`` version unless ``allow_partial_replace`` is explicitly enabled.
- Selected PDF revisions (including page ranges) and System Pack membership are preserved.
- Single-flight background builder with event coalescing (60–180s window), explicit status
  machine (IDLE / PENDING / DEFERRED_LOW_RAM / BUILDING / READY / SKIPPED_MANUAL_OVERRIDE /
  FAILED / CANCELLED), progress reporting, cooperative cancellation, and low-RAM deferral.
- Conditional atomic activation checks ``(activation.sequence, index_id, selection_version)``
  in one short transaction before switching active snapshot (protects against ``A -> C -> A``
  and manual source re-selection during build).
- Active MCP/GUI readers stay on the previous immutable snapshot during builds; build failure
  never disrupts the active index; optional auto-pruning strictly respects active readers.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import threading
import time
from typing import Any, Callable

from .files import atomic_json, read_json, within
from .pack_catalog import Catalog, CatalogError
from . import pack_index
from .settings import (
    DEFAULT_INDEX_REFRESH_POLICY,
    INDEX_PROJECT_POLICIES,
    load_settings,
)

STATE_SCHEMA = 'factory-index-refresh-state-v1'

STATUS_IDLE = 'IDLE'
STATUS_PENDING = 'PENDING'
STATUS_DEFERRED_LOW_RAM = 'DEFERRED_LOW_RAM'
STATUS_BUILDING = 'BUILDING'
STATUS_READY = 'READY'
STATUS_SKIPPED_MANUAL_OVERRIDE = 'SKIPPED_MANUAL_OVERRIDE'
STATUS_FAILED = 'FAILED'
STATUS_CANCELLED = 'CANCELLED'


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def default_free_ram_bytes() -> int | None:
    """Return current free physical RAM in bytes (Windows/psutil), or ``None`` if unavailable."""
    try:
        import ctypes

        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ('dwLength', ctypes.c_ulong),
                ('dwMemoryLoad', ctypes.c_ulong),
                ('ullTotalPhys', ctypes.c_ulonglong),
                ('ullAvailPhys', ctypes.c_ulonglong),
                ('ullTotalPageFile', ctypes.c_ulonglong),
                ('ullAvailPageFile', ctypes.c_ulonglong),
                ('ullTotalVirtual', ctypes.c_ulonglong),
                ('ullAvailVirtual', ctypes.c_ulonglong),
                ('ullAvailExtendedVirtual', ctypes.c_ulonglong),
            ]

        mem = _MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            return int(mem.ullAvailPhys)
    except Exception:
        pass
    try:
        import psutil
        return int(psutil.virtual_memory().available)
    except Exception:
        return None


def _normalized_selection_signature(selections: list[dict]) -> list[tuple]:
    """Produce a deterministic comparable signature of RAW versions + PDF revisions + pages."""
    sig: list[tuple] = []
    for choice in selections:
        owner = f"system:{choice['system_id']}" if choice.get('system_id') is not None else str(choice.get('project_pack_id') or '')
        if choice.get('version_id'):
            sig.append((owner, 'RAW', str(choice['version_id']), ()))
        elif choice.get('revision_id'):
            pages = tuple(sorted(set(choice['pages']))) if choice.get('pages') else ()
            sig.append((owner, 'PDF', str(choice['revision_id']), pages))
    sig.sort()
    return sig


def _best_verified_version(
    versions: list[dict],
    *,
    current_version: dict | None,
    allow_partial_replace: bool,
) -> tuple[dict | None, dict | None]:
    """Select the newest verified version obeying the completeness preservation rule.

    Returns ``(chosen_version, skipped_partial_version_or_none)``.
    """
    verified = [v for v in versions if v.get('integrity') == 'VERIFIED']
    if not verified:
        return current_version, None

    ordered = sorted(
        verified,
        key=lambda v: (str(v.get('exported_at') or ''), str(v.get('version_id') or '')),
        reverse=True,
    )
    newest = ordered[0]
    if current_version is None:
        return newest, None

    cur_key = (str(current_version.get('exported_at') or ''), str(current_version.get('version_id') or ''))
    new_key = (str(newest.get('exported_at') or ''), str(newest.get('version_id') or ''))
    if new_key <= cur_key:
        return current_version, None

    cur_complete = str(current_version.get('completeness') or '').upper() == 'COMPLETE'
    new_complete = str(newest.get('completeness') or '').upper() == 'COMPLETE'
    if cur_complete and not new_complete and not allow_partial_replace:
        # Look for a newer COMPLETE verified version before keeping current_version.
        newer_complete = next(
            (
                v for v in ordered
                if str(v.get('completeness') or '').upper() == 'COMPLETE'
                and (str(v.get('exported_at') or ''), str(v.get('version_id') or '')) > cur_key
            ),
            None,
        )
        if newer_complete is not None:
            return newer_complete, newest
        return current_version, newest

    return newest, None


def resolve_refresh_plan(
    catalog: Catalog,
    policy: dict | None = None,
    *,
    base_selections: list[dict] | None = None,
) -> dict[str, Any]:
    """Compute the deterministic target selection for a background index refresh.

    - Preserves all selected PDF revisions (project and system, with exact page ranges).
    - Preserves System Pack membership and avoids overwriting ``pinned`` projects.
    - Never downgrades a ``COMPLETE`` project version to ``PARTIAL``/``UNKNOWN`` unless
      ``allow_partial_replace=True``.
    """
    eff_policy = dict(DEFAULT_INDEX_REFRESH_POLICY)
    if policy:
        eff_policy.update(policy)
    project_policies = dict(eff_policy.get('project_policies') or {})
    default_proj_pol = str(eff_policy.get('default_project_policy') or 'track_latest')
    if default_proj_pol not in INDEX_PROJECT_POLICIES:
        default_proj_pol = 'track_latest'
    allow_partial = bool(eff_policy.get('allow_partial_replace', False))
    include_new = bool(eff_policy.get('include_new_projects', False))

    active_state = pack_index.get_active_index_state(catalog)
    active_manifest = active_state['manifest']

    if base_selections is not None:
        source_selections = [dict(c) for c in base_selections]
    elif active_manifest is not None:
        source_selections = [
            dict(c) for c in (active_manifest.get('requested_selections') or active_manifest.get('selections') or ())
            if not c.get('retained_source')
        ]
    else:
        existing = pack_index.list_indexes(catalog)
        if existing:
            source_selections = [
                dict(c) for c in (existing[0].get('requested_selections') or existing[0].get('selections') or ())
                if not c.get('retained_source')
            ]
        else:
            source_selections = []

    projects_by_id = {
        p['project_pack_id']: p for p in catalog.list_projects_with_versions()
    }
    systems_by_id = {
        s['system_id']: s for s in catalog.list_systems()
    }

    target_selections: list[dict] = []
    updated_projects: list[dict] = []
    pinned_projects: list[str] = []
    skipped_partial_projects: list[dict] = []
    preserved_pdfs: list[dict] = []
    seen_projects: set[str] = set()
    seen_pdfs: set[tuple] = set()

    for choice in source_selections:
        if choice.get('revision_id'):
            # Preserve exact PDF revision & page selection (project or system) when owner still exists.
            sid = choice.get('system_id')
            pid = choice.get('project_pack_id')
            if sid is not None and sid not in systems_by_id:
                continue
            if pid is not None and pid not in projects_by_id:
                continue
            pdf_entry: dict[str, Any] = {'revision_id': choice['revision_id']}
            if sid is not None:
                pdf_entry['system_id'] = sid
            else:
                pdf_entry['project_pack_id'] = pid
            if choice.get('pages') is not None:
                pdf_entry['pages'] = list(choice['pages'])
            pkey = (sid or pid, choice['revision_id'], tuple(choice.get('pages') or ()))
            if pkey not in seen_pdfs:
                seen_pdfs.add(pkey)
                target_selections.append(pdf_entry)
                preserved_pdfs.append(pdf_entry)
            continue

        pid = choice.get('project_pack_id')
        vid = choice.get('version_id')
        if not pid or not vid or pid not in projects_by_id:
            continue
        if pid in seen_projects:
            continue
        seen_projects.add(pid)

        proj = projects_by_id[pid]
        versions = list(proj.get('versions') or ())
        cur_ver = next((v for v in versions if v['version_id'] == vid), None)
        mode = project_policies.get(pid, default_proj_pol)

        if mode == 'pinned':
            if cur_ver is not None and cur_ver.get('integrity') == 'VERIFIED':
                target_selections.append({'project_pack_id': pid, 'version_id': vid})
                pinned_projects.append(pid)
            continue

        # track_latest
        chosen, skipped_partial = _best_verified_version(
            versions,
            current_version=cur_ver,
            allow_partial_replace=allow_partial,
        )
        if skipped_partial is not None:
            skipped_partial_projects.append({
                'project_pack_id': pid,
                'display_name': proj.get('display_name') or pid,
                'kept_version_id': chosen['version_id'] if chosen else vid,
                'skipped_version_id': skipped_partial['version_id'],
                'skipped_completeness': skipped_partial.get('completeness'),
            })
        if chosen is not None and chosen.get('integrity') == 'VERIFIED':
            target_selections.append({'project_pack_id': pid, 'version_id': chosen['version_id']})
            if chosen['version_id'] != vid:
                updated_projects.append({
                    'project_pack_id': pid,
                    'display_name': proj.get('display_name') or pid,
                    'from_version_id': vid,
                    'to_version_id': chosen['version_id'],
                    'completeness': chosen.get('completeness'),
                })

    if include_new:
        for pid, proj in sorted(projects_by_id.items()):
            if pid in seen_projects:
                continue
            if project_policies.get(pid, default_proj_pol) == 'pinned':
                continue
            chosen, _ = _best_verified_version(
                list(proj.get('versions') or ()),
                current_version=None,
                allow_partial_replace=True,
            )
            if chosen is not None:
                seen_projects.add(pid)
                target_selections.append({'project_pack_id': pid, 'version_id': chosen['version_id']})
                updated_projects.append({
                    'project_pack_id': pid,
                    'display_name': proj.get('display_name') or pid,
                    'from_version_id': None,
                    'to_version_id': chosen['version_id'],
                    'completeness': chosen.get('completeness'),
                })

    active_sig = (
        _normalized_selection_signature(
            [c for c in (active_manifest.get('requested_selections') or active_manifest.get('selections') or ())
             if not c.get('retained_source')]
        )
        if active_manifest is not None else []
    )
    target_sig = _normalized_selection_signature(target_selections)
    needs_rebuild = bool(target_selections) and (active_manifest is None or target_sig != active_sig)

    return {
        'needs_rebuild': needs_rebuild,
        'selections': target_selections,
        'updated_projects': updated_projects,
        'pinned_projects': pinned_projects,
        'skipped_partial_projects': skipped_partial_projects,
        'preserved_pdfs': preserved_pdfs,
        'base_index_id': active_state['index_id'],
        'base_sequence': active_state['sequence'],
        'base_selection_version': active_state['selection_version'],
    }


class IndexRefreshCoordinator:
    """Single-flight, coalescing background index refresher for one workspace."""

    def __init__(self, workspace: str | Path):
        self.workspace = Path(workspace).resolve()
        self._state_path = within(self.workspace, 'state/index_refresh_state.json')
        self._lock = threading.RLock()
        self._build_lock = threading.Lock()
        self._status: str = STATUS_IDLE
        self._pending_reasons: list[str] = []
        self._first_event_ts: float | None = None
        self._due_ts: float | None = None
        self._dirty_during_build: bool = False
        self._progress: dict[str, Any] = {}
        self._last_error: str = ''
        self._last_result: dict[str, Any] | None = None
        self._last_updated_utc: str = _utc_now()
        self._cancel_event: threading.Event | None = None

    def _effective_policy(self, override: dict | None = None) -> dict:
        try:
            pol = dict(load_settings(self.workspace).index_refresh_policy)
        except (OSError, ValueError):
            pol = dict(DEFAULT_INDEX_REFRESH_POLICY)
        if override:
            pol.update(override)
        return pol

    def _persist_state_locked(self) -> None:
        doc = {
            'schema': STATE_SCHEMA,
            'status': self._status,
            'pending_reasons': list(self._pending_reasons[-10:]),
            'dirty_during_build': self._dirty_during_build,
            'progress': dict(self._progress),
            'last_error': self._last_error,
            'last_result': self._last_result,
            'updated_utc': self._last_updated_utc,
        }
        try:
            atomic_json(self._state_path, doc)
        except OSError:
            pass

    @staticmethod
    def read_persisted_state(workspace: str | Path) -> dict | None:
        """Read-only inspection of persisted refresh status (safe for MCP/UI)."""
        try:
            path = within(Path(workspace).resolve(), 'state/index_refresh_state.json')
            if not path.is_file():
                return None
            doc = read_json(path, 65536)
            return doc if isinstance(doc, dict) and doc.get('schema') == STATE_SCHEMA else None
        except (OSError, ValueError):
            return None

    def status_snapshot(self, *, now_ts: float | None = None) -> dict[str, Any]:
        now = time.monotonic() if now_ts is None else float(now_ts)
        with self._lock:
            remaining = max(0.0, self._due_ts - now) if (self._due_ts is not None and self._status == STATUS_PENDING) else 0.0
            return {
                'status': self._status,
                'pending_reasons': list(self._pending_reasons),
                'due_in_seconds': round(remaining, 2),
                'dirty_during_build': self._dirty_during_build,
                'progress': dict(self._progress),
                'last_error': self._last_error,
                'last_result': dict(self._last_result) if isinstance(self._last_result, dict) else None,
                'updated_utc': self._last_updated_utc,
            }

    def notify_change(
        self,
        reason: str = 'library_updated',
        *,
        coalesce_seconds: float | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Coalesce library change events into a single pending background rebuild window."""
        now = time.monotonic() if now_ts is None else float(now_ts)
        pol = self._effective_policy()
        window = float(pol.get('coalesce_seconds', 90) if coalesce_seconds is None else max(0.0, coalesce_seconds))
        with self._lock:
            if reason and reason not in self._pending_reasons:
                self._pending_reasons.append(str(reason)[:120])
            if self._status == STATUS_BUILDING:
                self._dirty_during_build = True
                self._last_updated_utc = _utc_now()
                self._persist_state_locked()
                return self.status_snapshot(now_ts=now)
            if self._first_event_ts is None:
                self._first_event_ts = now
            # Coalesce bursts while capping total wait so continuous edits don't starve forever.
            max_deadline = self._first_event_ts + max(window, 180.0)
            self._due_ts = min(now + window, max_deadline)
            self._status = STATUS_PENDING
            self._last_error = ''
            self._last_updated_utc = _utc_now()
            self._persist_state_locked()
            return self.status_snapshot(now_ts=now)

    def cancel_active(self) -> None:
        with self._lock:
            ev = self._cancel_event
            if ev is not None:
                ev.set()

    def is_due(self, *, now_ts: float | None = None) -> bool:
        now = time.monotonic() if now_ts is None else float(now_ts)
        with self._lock:
            return (
                self._status in (STATUS_PENDING, STATUS_DEFERRED_LOW_RAM)
                and (self._due_ts is None or now >= self._due_ts)
            )

    def run_once(
        self,
        catalog: Catalog,
        object_loader: Callable[[Catalog, list[dict]], Any],
        *,
        policy: dict | None = None,
        base_selections: list[dict] | None = None,
        ram_probe: Callable[[], int | None] | None = None,
        reader_probe: Callable[[str], bool] | None = None,
        cancel: Callable[[], bool] | None = None,
        progress: Callable[[dict], None] | None = None,
        force: bool = False,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Execute one single-flight background refresh cycle with conditional atomic activation."""
        now = time.monotonic() if now_ts is None else float(now_ts)
        eff_policy = self._effective_policy(policy)

        if not force and not eff_policy.get('auto_enabled', False):
            return {'status': 'DISABLED', 'activated': False}

        with self._lock:
            if not force and self._status == STATUS_PENDING and self._due_ts is not None and now < self._due_ts:
                return {
                    'status': STATUS_PENDING,
                    'activated': False,
                    'due_in_seconds': round(self._due_ts - now, 2),
                }

        # Low-RAM deferral check BEFORE acquiring build lock or loading objects.
        min_ram_bytes = int(eff_policy.get('min_free_ram_mb', 1536)) * 1024 * 1024
        avail_ram = ram_probe() if callable(ram_probe) else default_free_ram_bytes()
        if avail_ram is not None and avail_ram < min_ram_bytes:
            with self._lock:
                self._status = STATUS_DEFERRED_LOW_RAM
                self._due_ts = now + float(eff_policy.get('coalesce_seconds', 90))
                self._last_error = f'LOW_RAM_DEFERRED: {avail_ram // (1024 * 1024)} MiB < {min_ram_bytes // (1024 * 1024)} MiB'
                self._last_updated_utc = _utc_now()
                self._persist_state_locked()
            return {
                'status': STATUS_DEFERRED_LOW_RAM,
                'activated': False,
                'available_ram_bytes': avail_ram,
                'required_ram_bytes': min_ram_bytes,
            }

        if not self._build_lock.acquire(blocking=False):
            return {'status': STATUS_BUILDING, 'activated': False, 'busy': True}

        local_cancel = threading.Event()
        with self._lock:
            self._cancel_event = local_cancel
            self._dirty_during_build = False
            self._status = STATUS_BUILDING
            self._progress = {'stage': 'plan', 'processed': 0, 'total': 0}
            self._last_error = ''
            self._last_updated_utc = _utc_now()
            self._persist_state_locked()

        def _is_cancelled() -> bool:
            return local_cancel.is_set() or bool(cancel and cancel())

        def _report(ev: dict) -> None:
            with self._lock:
                self._progress = dict(ev)
                self._last_updated_utc = _utc_now()
            if progress:
                progress(ev)

        try:
            plan = resolve_refresh_plan(catalog, eff_policy, base_selections=base_selections)
            if not plan['needs_rebuild']:
                result = {
                    'status': 'UP_TO_DATE',
                    'activated': False,
                    'active_index_id': plan['base_index_id'],
                    'skipped_partial_projects': plan['skipped_partial_projects'],
                    'pinned_projects': plan['pinned_projects'],
                }
                with self._lock:
                    self._finish_cycle_locked(STATUS_IDLE, result, now)
                return result

            expected_seq = plan['base_sequence']
            expected_id = plan['base_index_id']
            expected_sel_ver = plan['base_selection_version']

            _report({'stage': 'read', 'processed': 0, 'total': len(plan['selections'])})

            def _objects():
                for obj in object_loader(catalog, plan['selections']):
                    if _is_cancelled():
                        raise InterruptedError('INDEX_CANCELLED')
                    yield obj

            manifest = pack_index.build_index(
                catalog,
                plan['selections'],
                _objects,
                previous_index_id=expected_id,
                cancel=_is_cancelled,
                progress=lambda p: _report({'stage': 'write', **p}),
            )

            activation = pack_index.activate_index_if_unchanged(
                catalog,
                manifest['index_id'],
                expected_sequence=expected_seq,
                expected_index_id=expected_id,
                expected_selection_version=expected_sel_ver,
            )

            prune_report = None
            if activation['activated']:
                if eff_policy.get('auto_prune', False):
                    prune_report = pack_index.prune_old_indexes(
                        catalog,
                        keep_snapshots=int(eff_policy.get('keep_snapshots', 3)),
                        protect_ids=([expected_id] if expected_id else ()),
                        reader_probe=reader_probe,
                    )
                result = {
                    'status': STATUS_READY,
                    'activated': True,
                    'index_id': manifest['index_id'],
                    'sequence': activation['sequence'],
                    'object_count': manifest['object_count'],
                    'reused': manifest['reused'],
                    'updated_projects': plan['updated_projects'],
                    'pinned_projects': plan['pinned_projects'],
                    'skipped_partial_projects': plan['skipped_partial_projects'],
                    'preserved_pdfs': plan['preserved_pdfs'],
                    'prune_report': prune_report,
                }
                with self._lock:
                    self._finish_cycle_locked(STATUS_READY, result, now)
                return result

            # Conditional activation refused: manual override (I01: A -> C or A -> C -> A or source change).
            result = {
                'status': STATUS_SKIPPED_MANUAL_OVERRIDE,
                'activated': False,
                'reason': activation['reason'],
                'built_index_id': manifest['index_id'],
                'current_index_id': activation['current_index_id'],
                'current_sequence': activation['current_sequence'],
                'updated_projects': plan['updated_projects'],
                'pinned_projects': plan['pinned_projects'],
                'skipped_partial_projects': plan['skipped_partial_projects'],
            }
            with self._lock:
                self._finish_cycle_locked(STATUS_SKIPPED_MANUAL_OVERRIDE, result, now)
            return result

        except InterruptedError:
            result = {'status': STATUS_CANCELLED, 'activated': False}
            with self._lock:
                self._finish_cycle_locked(STATUS_CANCELLED, result, now)
            return result
        except Exception as exc:
            err_msg = str(exc) or exc.__class__.__name__
            result = {'status': STATUS_FAILED, 'activated': False, 'error': err_msg}
            with self._lock:
                self._last_error = err_msg[:512]
                self._finish_cycle_locked(STATUS_FAILED, result, now)
            return result
        finally:
            with self._lock:
                self._cancel_event = None
            self._build_lock.release()

    def _finish_cycle_locked(self, final_status: str, result: dict[str, Any], now: float) -> None:
        self._last_result = result
        self._last_updated_utc = _utc_now()
        if self._dirty_during_build and final_status not in (STATUS_CANCELLED,):
            pol = self._effective_policy()
            self._dirty_during_build = False
            self._status = STATUS_PENDING
            self._first_event_ts = now
            self._due_ts = now + float(pol.get('coalesce_seconds', 90))
        else:
            self._status = final_status
            self._pending_reasons.clear()
            self._first_event_ts = None
            self._due_ts = None
        self._persist_state_locked()
