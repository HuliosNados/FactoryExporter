"""Bounded, read-only multi-source discovery with atomic per-source snapshots.

The chooser identifies a source to remove; every configured source contributes to
the returned catalogue. No environment probe or engineering call is made here.
"""
import copy
import hashlib
import ntpath
from pathlib import Path

from coordinator.files import atomic_json, no_links, read_json, within
from factory_desktop.workers.cancellation import check_cancelled
from .project_browser import (
    evaluate_project_readiness, load_browser_config, output_issue, save_browser_config, scan_projects,
)

CACHE_SCHEMA = 'factory-project-sources-v1'
CACHE_PATH = 'cache/project_sources.json'


def _key(path):
    return ntpath.normcase(ntpath.normpath(str(Path(path).resolve()))).casefold()


def source_id(path):
    """Stable case-insensitive exact path identity (never a basename match)."""
    return 'source_' + hashlib.sha256(_key(path).encode('utf-8')).hexdigest()[:24]


def source_for_project(project_path, sources):
    """Return the most-specific containing configured path, or an empty string."""
    project = _key(project_path)
    matches = [str(root) for root in sources
               if project == _key(root) or project.startswith(_key(root).rstrip('\\') + '\\')]
    return max(matches, key=lambda root: len(_key(root)), default='')


def add_source(workspace, path):
    config = load_browser_config(workspace)
    if any(source_id(path) == source_id(p) for p in config['sources']):
        return config
    candidate = no_links(Path(path).resolve())
    if not candidate.exists() or not (candidate.is_file() or candidate.is_dir()):
        raise ValueError('PROJECT_SOURCE_NOT_FOUND')
    return save_browser_config(workspace, [*config['sources'], str(candidate)],
                               config['destination'], mode=config['mode'])


def remove_source(workspace, path):
    """Unlink a source; never delete its files or change the export queue."""
    config = load_browser_config(workspace)
    return save_browser_config(workspace,
                               [p for p in config['sources'] if source_id(p) != source_id(path)],
                               config['destination'], mode=config['mode'])


def save_source_preferences(workspace, removal_policy, auto_scan_minutes):
    if removal_policy not in ('ask', 'keep', 'remove'):
        raise ValueError('PROJECT_SOURCE_REMOVAL_POLICY')
    if type(auto_scan_minutes) is not int or auto_scan_minutes not in (0, 15, 30, 60):
        raise ValueError('PROJECT_SOURCE_AUTO_SCAN')
    config = load_browser_config(workspace)
    config.update(removal_policy=removal_policy, auto_scan_minutes=auto_scan_minutes)
    atomic_json(within(workspace, 'config/project_browser.json'), config)
    return config


def _load_cache(workspace):
    try:
        doc = read_json(within(workspace, CACHE_PATH), 64 * 1024 * 1024)
        if doc.get('schema') == CACHE_SCHEMA and isinstance(doc.get('sources'), dict):
            return doc
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return {'schema': CACHE_SCHEMA, 'sources': {}}


def _unverified_capabilities(workspace=None):
    # Explicit environment checks can supply verified capabilities. Discovery
    # alone must never trigger a registry/COM check or reset saved readiness.
    from coordinator.settings import DEFAULT_CLASSIC_ENGINE, load_settings
    engine = DEFAULT_CLASSIC_ENGINE
    if workspace is not None:
        try:
            engine = load_settings(workspace).classic_engine
        except (OSError, ValueError):
            engine = DEFAULT_CLASSIC_ENGINE
    return {'classic': {'available': False, 'static_ready': False,
                        'native_qualified': False, 'reasons': [],
                        'engine': engine,
                        'native_reader': {'available': True, 'ready': True, 'engine': engine}},
            'tia': {'portal_available': False, 'apis': {}, 'openness_member': False,
                    'fixed_workspace': False},
            'starter': {'available': False, 'static_ready': False, 'version': '', 'reasons': []},
            'discovery_only': True}


def _missing(row):
    """Keep retained history visible while marking both export routes unavailable."""
    row.update(source_state='Не найден', ready=False, readiness_code='BLOCKED',
               readiness='Требуется действие', status='BLOCKED')
    meta = row.setdefault('metadata', {})
    meta['source_state'] = 'MISSING'
    issues = row.get('issues', '').splitlines()
    issue = 'Не найден источник: ' + row['source_path']
    if meta.get('has_wincc_flex'):
        meta.update(winccflex_ready=False, winccflex_issues=issue)
    if meta.get('classic_kind') in ('PLC_AND_STARTER', 'STARTER_ONLY'):
        meta.update(starter_ready=False, starter_issues=issue)
    if issue not in issues:
        issues.append(issue)
    row.update(issues='\n'.join(issues), error_count=len(issues))


def scan_configured_sources(workspace, config, *, only_sources=None, background=False,
                            capabilities=None, on_progress=None):
    """Scan selected sources and combine all cached roots without native probes.

    ``only_sources`` bounds an add operation to its new root. Background scans
    retain disappeared rows with a visible missing state; full manual scans prune
    absent projects. ``capabilities`` is injectable after an explicit check.
    When ``on_progress`` is supplied, cached entries for current sources are
    emitted immediately (``phase='cached'``), followed by throttled batches
    (``phase='discovering'`` / ``phase='scanning'``).
    """
    paths = list(dict.fromkeys(str(p) for p in config.get('sources', [])))
    if len(paths) > 5:
        raise ValueError('PROJECT_SOURCE_LIMIT')
    cache = _load_cache(workspace)
    caps = copy.deepcopy(capabilities if capabilities is not None else
                         cache.get('capabilities') or _unverified_capabilities(workspace))
    selected = None if only_sources is None else {source_id(p) for p in only_sources}

    # Phase 1: expose already cached rows for the configured sources immediately
    # so the table stays interactive while live discovery/readiness runs.
    streaming_projects = {}
    if on_progress is not None:
        for path in paths:
            ident = source_id(path)
            previous = cache['sources'].get(ident)
            if not previous:
                continue
            for row in previous.get('projects', []):
                copied = copy.deepcopy(row)
                copied['source_path'] = source_for_project(copied['path'], paths) or path
                copied['source_id'] = source_id(copied['source_path'])
                key = _key(copied['path'])
                if key not in streaming_projects or ident == copied['source_id']:
                    streaming_projects[key] = copied
        if streaming_projects:
            on_progress({
                'phase': 'cached',
                'found': len(streaming_projects),
                'done': 0,
                'total': None,
                'projects': sorted((copy.deepcopy(r) for r in streaming_projects.values()),
                                   key=lambda r: _key(r['path'])),
                'capabilities': copy.deepcopy(caps),
            })

    scan_targets = [p for p in paths if (selected is None or source_id(p) in selected)]
    cached_output_error = output_issue(config.get('destination', ''), workspace, paths) if scan_targets != paths else ''
    scanned_sources = 0
    completed_before = 0
    updated, source_rows, projects, warnings, errors = {}, [], {}, [], []
    for path in paths:
        check_cancelled()
        ident = source_id(path)
        previous = cache['sources'].get(ident, {})
        available = False
        try:
            available = no_links(path).exists()
        except (OSError, ValueError):
            pass
        should_scan = selected is None or ident in selected
        snapshot = copy.deepcopy(previous)
        if should_scan and available:
            scanned_sources += 1
            if on_progress is not None:
                is_last_target = scanned_sources == len(scan_targets)
                def _source_progress(event, *, _path=path, _ident=ident, _before=completed_before, _last=is_last_target):
                    check_cancelled()
                    phase = event.get('phase')
                    if phase == 'discovering':
                        on_progress({
                            'phase': 'discovering',
                            'found': _before + (event.get('found') or 0),
                            'done': _before,
                            'total': None,
                            'projects': None,
                            'capabilities': copy.deepcopy(caps),
                        })
                        return
                    for row in event.get('projects') or ():
                        copied = dict(row)
                        copied['source_path'] = source_for_project(copied['path'], paths) or _path
                        copied['source_id'] = source_id(copied['source_path'])
                        key = _key(copied['path'])
                        if key not in streaming_projects or _ident == copied['source_id']:
                            streaming_projects[key] = copied
                    done = _before + (event.get('done') or 0)
                    event_total = event.get('total')
                    overall_total = (_before + event_total) if (event_total is not None and _last) else None
                    found = max(len(streaming_projects), _before + (event.get('found') or 0))
                    on_progress({
                        'phase': 'scanning',
                        'found': found,
                        'done': done,
                        'total': overall_total,
                        'projects': sorted((copy.deepcopy(r) for r in streaming_projects.values()),
                                           key=lambda r: _key(r['path'])),
                        'capabilities': copy.deepcopy(caps),
                    })
                snapshot = scan_projects(workspace, [path], config.get('destination', ''),
                                         capabilities=caps, include_raw=False, discovery_only=True,
                                         validation_sources=paths, on_progress=_source_progress,
                                         include_starter_history=False)
            else:
                snapshot = scan_projects(workspace, [path], config.get('destination', ''),
                                         capabilities=caps, include_raw=False, discovery_only=True,
                                         validation_sources=paths, include_starter_history=False)
            completed_before += len(snapshot['projects'])
            if background:
                current = {_key(p['path']): p for p in snapshot['projects']}
                for row in previous.get('projects', []):
                    if _key(row['path']) not in current:
                        retained = copy.deepcopy(row)
                        retained['source_path'] = path
                        _missing(retained)
                        snapshot['projects'].append(retained)
            elif on_progress is not None:
                # Prune rows that disappeared from this finished source in the streaming overlay.
                surviving = {_key(p['path']) for p in snapshot['projects']}
                for stale_key in [k for k, v in streaming_projects.items()
                                  if v.get('source_id') == ident and k not in surviving]:
                    streaming_projects.pop(stale_key, None)
        elif should_scan and not available and not background:
            scanned_sources += 1
            snapshot = {'projects': [], 'warnings': [], 'errors': []}
            if on_progress is not None:
                for stale_key in [k for k, v in streaming_projects.items() if v.get('source_id') == ident]:
                    streaming_projects.pop(stale_key, None)
        elif should_scan and not available:
            scanned_sources += 1
        snapshot.setdefault('projects', [])
        if not should_scan and available and capabilities is not None:
            # Re-evaluate cached projects against updated environment capabilities / destination without re-walking disk.
            for row in snapshot['projects']:
                if row.get('source_hash') and (row.get('metadata') or {}).get('source_state') != 'MISSING':
                    evaluate_project_readiness(workspace, row, output_error=cached_output_error,
                                               capabilities=caps, discovery_only=True)
        if not available:
            warnings.append('Не найден источник: ' + path)
        for row in snapshot['projects']:
            row['source_path'] = source_for_project(row['path'], paths) or path
            row['source_id'] = source_id(row['source_path'])
            if not available:
                _missing(row)
            key = _key(row['path'])
            # Prefer discovery from the most-specific root for overlapping roots.
            if key not in projects or source_id(path) == row['source_id']:
                projects[key] = row
        warnings.extend(snapshot.get('warnings', []))
        errors.extend(snapshot.get('errors', []))
        updated[ident] = snapshot
        source_rows.append({'id': ident, 'name': Path(path).name or path, 'path': path,
                            'status': 'AVAILABLE' if available else 'MISSING'})
    atomic_json(within(workspace, CACHE_PATH),
                {'schema': CACHE_SCHEMA, 'sources': updated, 'capabilities': caps})
    # Receipts can appear while discovery roots remain unchanged. Refresh their
    # small summaries without rescanning sources or walking every RAW member.
    from .tia_raw import catalog_tia_summaries
    from .starter_raw import catalog_starter_summaries
    catalog_tia_summaries(workspace,list(projects.values()))
    catalog_starter_summaries(workspace, projects.values())
    from .winccflex_raw import catalog_winccflex_summaries
    catalog_winccflex_summaries(workspace, projects.values())
    classic_rows = [p for p in projects.values() if p.get('family') == 'CLASSIC']
    if classic_rows and config.get('destination'):
        from .classic_history import catalog_raws
        catalog_raws(workspace, classic_rows, config.get('destination'), summary_only=True)
    return {'projects': sorted(projects.values(), key=lambda r: _key(r['path'])),
            'raws': [], 'errors': errors, 'warnings': list(dict.fromkeys(warnings)),
            'capabilities': caps, 'destination': str(config.get('destination', '')),
            'sources': source_rows, 'mode': config.get('mode', 'local'), 'tia_raw_deferred': True}
