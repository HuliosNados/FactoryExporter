"""Workspace settings are independent from a replaceable application release."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import ntpath
from pathlib import Path
import re
from .files import atomic_json, no_links, within, read_json

WINCCFLEX_EXPORT_MIN_BYTES = 256 * 1024**2
WINCCFLEX_EXPORT_MAX_BYTES = 1536 * 1024**2
STARTER_EXPORT_MIN_BYTES = 512 * 1024**2
STARTER_EXPORT_MAX_BYTES = 1536 * 1024**2
LOW_MEMORY_POLICIES = ('ask', 'continue', 'pause')
CLASSIC_ENGINES = ('native_reader', 'com_legacy')
DEFAULT_CLASSIC_ENGINE = 'native_reader'
TIA_MODES = ('compact', 'full')

ALLOWED_RESOURCE_LIMITS = frozenset({
    'disk_reserve_bytes', 'classic_copy_max_bytes', 'classic_export_min_bytes', 'classic_export_max_bytes',
    'catalog_memory_bytes', 'system_reserve_bytes', 'classic_timeout_seconds', 'catalog_timeout_seconds',
    'tia_worker_memory_max_bytes', 'tia_worker_memory_min_bytes', 'tia_total_timeout_seconds',
    'tia_open_timeout_seconds', 'tia_operation_timeout_seconds', 'max_native_objects', 'max_navigation_depth',
    'starter_export_min_bytes', 'starter_export_max_bytes', 'starter_timeout_seconds',
    'winccflex_export_min_bytes', 'winccflex_export_max_bytes', 'winccflex_timeout_seconds',
})

DEFAULT_TIMEOUT_LIMITS = {
    'tia_total_timeout_seconds': 3600,
    'tia_open_timeout_seconds': 180,
    'tia_operation_timeout_seconds': 60,
    'classic_timeout_seconds': 9000,
    'starter_timeout_seconds': 900,
    'winccflex_timeout_seconds': 1800,
}

COMPLETENESS_POLICIES = ('strict', 'deferred')
SHA_RECHECK_POLICIES = ('immediate', 'deferred')
SOURCE_FRESHNESS_POLICIES = ('strict', 'skip')
DEFAULT_VERIFICATION_POLICY = {
    'completeness_check': 'strict',
    'delivery_sha_recheck': 'immediate',
    'source_freshness_check': 'strict',
}

PLC_BACKUP_MODES = ('copy_only', 'copy_raw')
DEFAULT_PLC_BACKUP_POLICY = {
    'backup_mode': 'copy_only',
    'auto_enabled': False,
    'interval_minutes': 15,
    'quiet_seconds': 60,
    'defer_when_siemens_open': True,
    'retention_enabled': False,
    'keep_days': 90,
    'min_keep_per_project': 3,
    'max_vault_bytes': 0,
}

INDEX_PROJECT_POLICIES = ('track_latest', 'pinned')
DEFAULT_INDEX_REFRESH_POLICY = {
    'auto_enabled': False,
    'coalesce_seconds': 90,
    'default_project_policy': 'track_latest',
    'allow_partial_replace': False,
    'include_new_projects': False,
    'min_free_ram_mb': 1536,
    'auto_prune': False,
    'keep_snapshots': 3,
    'project_policies': {},
}

_ALLOWED_OVERRIDE_FIELDS = frozenset({
    'display_name', 'source_path', 'resource_limits', 'scratch_directory',
    'classic_engine', 'tia_mode', 'verification_policy', 'updated_utc',
})


def project_override_key(source_path: str | Path) -> str:
    """Return canonical case-insensitive Windows key for per-project overrides."""
    raw = str(source_path or '').strip()
    if not raw:
        return ''
    return ntpath.normpath(raw.replace('/', '\\')).casefold()


def _validate_resource_limits(limits) -> dict:
    if not isinstance(limits, dict) or set(limits) - ALLOWED_RESOURCE_LIMITS or any(
            type(v) is not int or v <= 0 for v in limits.values()):
        raise ValueError('RESOURCE_LIMITS_INVALID')
    if limits.get('starter_export_min_bytes', STARTER_EXPORT_MIN_BYTES) > limits.get(
            'starter_export_max_bytes', STARTER_EXPORT_MAX_BYTES):
        raise ValueError('STARTER_MEMORY_BUDGET_INVALID')
    if limits.get('winccflex_export_min_bytes', WINCCFLEX_EXPORT_MIN_BYTES) > limits.get(
            'winccflex_export_max_bytes', WINCCFLEX_EXPORT_MAX_BYTES):
        raise ValueError('WINCCFLEX_MEMORY_BUDGET_INVALID')
    return dict(limits)


def _validate_verification_policy(raw, *, base: dict | None = None) -> dict:
    merged = dict(DEFAULT_VERIFICATION_POLICY if base is None else base)
    if raw is None:
        return merged
    if not isinstance(raw, dict) or set(raw) - set(DEFAULT_VERIFICATION_POLICY):
        raise ValueError('VERIFICATION_POLICY_INVALID')
    allowed = {
        'completeness_check': COMPLETENESS_POLICIES,
        'delivery_sha_recheck': SHA_RECHECK_POLICIES,
        'source_freshness_check': SOURCE_FRESHNESS_POLICIES,
    }
    for key, value in raw.items():
        if not isinstance(value, str) or value not in allowed[key]:
            raise ValueError('VERIFICATION_POLICY_INVALID')
        merged[key] = value
    return merged


def _validate_plc_backup_policy(raw, *, base: dict | None = None) -> dict:
    merged = dict(DEFAULT_PLC_BACKUP_POLICY if base is None else base)
    if raw is None:
        return merged
    if not isinstance(raw, dict) or set(raw) - set(DEFAULT_PLC_BACKUP_POLICY):
        raise ValueError('PLC_BACKUP_POLICY_INVALID')
    for key, value in raw.items():
        if key == 'backup_mode':
            if not isinstance(value, str) or value not in PLC_BACKUP_MODES:
                raise ValueError('PLC_BACKUP_POLICY_INVALID')
        elif key in ('auto_enabled', 'defer_when_siemens_open', 'retention_enabled'):
            if type(value) is not bool:
                raise ValueError('PLC_BACKUP_POLICY_INVALID')
        elif key == 'interval_minutes':
            if type(value) is not int or not (5 <= value <= 1440):
                raise ValueError('PLC_BACKUP_POLICY_INVALID')
        elif key == 'quiet_seconds':
            if type(value) is not int or not (30 <= value <= 3600):
                raise ValueError('PLC_BACKUP_POLICY_INVALID')
        elif key == 'keep_days':
            if type(value) is not int or not (0 <= value <= 3650):
                raise ValueError('PLC_BACKUP_POLICY_INVALID')
        elif key == 'min_keep_per_project':
            if type(value) is not int or not (1 <= value <= 1000):
                raise ValueError('PLC_BACKUP_POLICY_INVALID')
        elif key == 'max_vault_bytes':
            if type(value) is not int or value < 0:
                raise ValueError('PLC_BACKUP_POLICY_INVALID')
        merged[key] = value
    return merged


def _validate_index_refresh_policy(raw, *, base: dict | None = None) -> dict:
    merged = dict(DEFAULT_INDEX_REFRESH_POLICY if base is None else base)
    merged['project_policies'] = dict(merged.get('project_policies') or {})
    if raw is None:
        return merged
    if not isinstance(raw, dict) or set(raw) - set(DEFAULT_INDEX_REFRESH_POLICY):
        raise ValueError('INDEX_REFRESH_POLICY_INVALID')
    for key, value in raw.items():
        if key in ('auto_enabled', 'allow_partial_replace', 'include_new_projects', 'auto_prune'):
            if type(value) is not bool:
                raise ValueError('INDEX_REFRESH_POLICY_INVALID')
            merged[key] = value
        elif key == 'coalesce_seconds':
            if type(value) is not int or not (60 <= value <= 180):
                raise ValueError('INDEX_REFRESH_POLICY_INVALID')
            merged[key] = value
        elif key == 'default_project_policy':
            if not isinstance(value, str) or value not in INDEX_PROJECT_POLICIES:
                raise ValueError('INDEX_REFRESH_POLICY_INVALID')
            merged[key] = value
        elif key == 'min_free_ram_mb':
            if type(value) is not int or not (256 <= value <= 65536):
                raise ValueError('INDEX_REFRESH_POLICY_INVALID')
            merged[key] = value
        elif key == 'keep_snapshots':
            if type(value) is not int or not (2 <= value <= 100):
                raise ValueError('INDEX_REFRESH_POLICY_INVALID')
            merged[key] = value
        elif key == 'project_policies':
            if not isinstance(value, dict):
                raise ValueError('INDEX_REFRESH_POLICY_INVALID')
            clean_map = {}
            for pid, mode in value.items():
                if not isinstance(pid, str) or not pid.strip():
                    raise ValueError('INDEX_REFRESH_POLICY_INVALID')
                if not isinstance(mode, str) or mode not in INDEX_PROJECT_POLICIES:
                    raise ValueError('INDEX_REFRESH_POLICY_INVALID')
                clean_map[pid.strip()] = mode
            merged['project_policies'] = clean_map
    return merged


def _validate_project_overrides(raw) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError('PROJECT_OVERRIDES_INVALID')
    validated = {}
    for key, entry in raw.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(entry, dict):
            raise ValueError('PROJECT_OVERRIDES_INVALID')
        if set(entry) - _ALLOWED_OVERRIDE_FIELDS:
            raise ValueError('PROJECT_OVERRIDES_INVALID')
        clean = {}
        if 'display_name' in entry and entry['display_name'] is not None:
            if not isinstance(entry['display_name'], str):
                raise ValueError('PROJECT_OVERRIDES_INVALID')
            clean['display_name'] = entry['display_name'][:256]
        if 'source_path' in entry and entry['source_path'] is not None:
            if not isinstance(entry['source_path'], str):
                raise ValueError('PROJECT_OVERRIDES_INVALID')
            clean['source_path'] = entry['source_path'][:4096]
        if entry.get('resource_limits'):
            clean['resource_limits'] = _validate_resource_limits(entry['resource_limits'])
        if entry.get('scratch_directory'):
            if not isinstance(entry['scratch_directory'], str):
                raise ValueError('PROJECT_OVERRIDES_INVALID')
            clean['scratch_directory'] = str(Path(entry['scratch_directory']).resolve())
        if entry.get('classic_engine'):
            if entry['classic_engine'] not in CLASSIC_ENGINES:
                raise ValueError('CLASSIC_ENGINE_INVALID')
            clean['classic_engine'] = entry['classic_engine']
        if entry.get('tia_mode'):
            if entry['tia_mode'] not in TIA_MODES:
                raise ValueError('TIA_EXPORT_MODE')
            clean['tia_mode'] = entry['tia_mode']
        if entry.get('verification_policy'):
            # Preserve only explicitly overridden keys so workspace defaults still cascade.
            _validate_verification_policy(entry['verification_policy'])
            clean['verification_policy'] = dict(entry['verification_policy'])
        if 'updated_utc' in entry and isinstance(entry['updated_utc'], str):
            clean['updated_utc'] = entry['updated_utc'][:64]
        validated[project_override_key(key)] = clean
    return validated


@dataclass(frozen=True)
class Settings:
    workspace: Path
    state_root: Path
    native_enabled: bool = False
    environment_profile: Path | None = None
    campaign_profile: Path | None = None
    backup_destination: Path | None = None
    classic_enabled: bool = False
    scratch_root: Path | None = None
    resource_limits: dict = field(default_factory=dict)
    allow_low_memory: bool = False
    winccflex_sql_instance: str = ''
    low_memory_policy: str = 'ask'
    classic_engine: str = DEFAULT_CLASSIC_ENGINE
    verification_policy: dict = field(default_factory=lambda: dict(DEFAULT_VERIFICATION_POLICY))
    project_overrides: dict = field(default_factory=dict)
    plc_backup_vault: Path | None = None
    plc_backup_policy: dict = field(default_factory=lambda: dict(DEFAULT_PLC_BACKUP_POLICY))
    index_refresh_policy: dict = field(default_factory=lambda: {
        **DEFAULT_INDEX_REFRESH_POLICY,
        'project_policies': {},
    })


def load_settings(path: Path) -> Settings:
    """Read workspace settings and validate effective resource limits.

    Missing overrides keep the adapter defaults. Invalid keys, non-positive
    integers and inverted STARTER memory ranges raise ValueError before launch.
    No settings are written.
    """
    root=no_links(Path(path).resolve())
    config=within(root,'config/settings.json')
    doc=read_json(config) if config.exists() else {'schema':'factory-settings-v1'}
    allowed_doc = {
        'schema', 'native_enabled', 'classic_enabled', 'classic_engine', 'environment_profile',
        'campaign_profile', 'backup_destination', 'plc_backup_vault', 'plc_backup_policy',
        'index_refresh_policy', 'scratch_directory', 'resource_limits', 'legacy_imports',
        'allow_low_memory', 'low_memory_policy', 'winccflex_sql_instance',
        'verification_policy', 'project_overrides',
    }
    if doc.get('schema')!='factory-settings-v1' or set(doc)-allowed_doc:
        raise ValueError('SETTINGS_SCHEMA')
    classic_engine=doc.get('classic_engine',DEFAULT_CLASSIC_ENGINE)
    if not isinstance(classic_engine,str) or classic_engine not in CLASSIC_ENGINES:
        raise ValueError('CLASSIC_ENGINE_INVALID')
    enabled=doc.get('native_enabled',False)
    if type(enabled) is not bool:raise ValueError('NATIVE_SETTING_BOOL_REQUIRED')
    classic_enabled=doc.get('classic_enabled',enabled)
    if type(classic_enabled) is not bool:raise ValueError('CLASSIC_SETTING_BOOL_REQUIRED')
    allow_low_memory=doc.get('allow_low_memory',False)
    if type(allow_low_memory) is not bool:raise ValueError('LOW_MEMORY_SETTING_BOOL_REQUIRED')
    low_memory_policy=doc.get('low_memory_policy','ask')
    if not isinstance(low_memory_policy,str) or low_memory_policy not in LOW_MEMORY_POLICIES:
        raise ValueError('LOW_MEMORY_POLICY_INVALID')
    if low_memory_policy == 'continue':
        allow_low_memory = True
    def profile(k):return within(root,doc[k]) if doc.get(k) else None
    backup=Path(doc['backup_destination']).absolute() if doc.get('backup_destination') else None
    plc_backup_vault=Path(doc['plc_backup_vault']).resolve() if doc.get('plc_backup_vault') else None
    plc_backup_policy=_validate_plc_backup_policy(doc.get('plc_backup_policy'))
    index_refresh_policy=_validate_index_refresh_policy(doc.get('index_refresh_policy'))
    scratch=Path(doc['scratch_directory']).resolve() if doc.get('scratch_directory') else None
    limits=_validate_resource_limits(doc.get('resource_limits',{}))
    verification_policy=_validate_verification_policy(doc.get('verification_policy'))
    project_overrides=_validate_project_overrides(doc.get('project_overrides'))
    instance = doc.get('winccflex_sql_instance', '')
    if not isinstance(instance, str) or (instance and not re.fullmatch(r'(?:\.\\)?[a-zA-Z_][\w$]{0,15}', instance)):
        raise ValueError('WINCCFLEX_LOCAL_INSTANCE_REQUIRED')
    return Settings(
        root, within(root, 'state/jobs'), enabled, profile('environment_profile'),
        profile('campaign_profile'), backup, classic_enabled, scratch, limits,
        allow_low_memory, instance.split('\\')[-1].upper(), low_memory_policy,
        classic_engine, verification_policy, project_overrides, plc_backup_vault,
        plc_backup_policy, index_refresh_policy,
    )


def effective_settings_for_source(path: Path, source_path: str | Path | None) -> Settings:
    """Return workspace Settings merged with any saved per-project override."""
    base = load_settings(path)
    key = project_override_key(source_path or '')
    override = base.project_overrides.get(key) if key else None
    if not override:
        return base
    merged_limits = dict(base.resource_limits)
    if override.get('resource_limits'):
        merged_limits.update(override['resource_limits'])
        merged_limits = _validate_resource_limits(merged_limits)
    merged_policy = _validate_verification_policy(override.get('verification_policy'), base=base.verification_policy)
    scratch = Path(override['scratch_directory']).resolve() if override.get('scratch_directory') else base.scratch_root
    engine = override.get('classic_engine') or base.classic_engine
    return Settings(
        base.workspace, base.state_root, base.native_enabled, base.environment_profile,
        base.campaign_profile, base.backup_destination, base.classic_enabled, scratch,
        merged_limits, base.allow_low_memory, base.winccflex_sql_instance,
        base.low_memory_policy, engine, merged_policy, base.project_overrides,
        base.plc_backup_vault, base.plc_backup_policy, base.index_refresh_policy,
    )


def _load_doc(path: Path) -> tuple[Path, Path, dict]:
    root = no_links(Path(path).resolve())
    config = within(root, 'config/settings.json')
    doc = read_json(config) if config.exists() else {'schema': 'factory-settings-v1'}
    return root, config, doc


def set_classic_engine(path: Path, engine: str) -> Settings:
    """Persist operator Classic export engine: ``'native_reader'`` or ``'com_legacy'``."""
    if not isinstance(engine, str) or engine not in CLASSIC_ENGINES:
        raise ValueError('CLASSIC_ENGINE_INVALID')
    root, config, doc = _load_doc(path)
    doc['classic_engine'] = engine
    atomic_json(config, doc)
    return load_settings(root)


def set_allow_low_memory(path: Path, enabled: bool) -> Settings:
    """Persist operator acknowledgement to continue exporting under low RAM."""
    root, config, doc = _load_doc(path)
    doc['allow_low_memory'] = bool(enabled)
    atomic_json(config, doc)
    return load_settings(root)


def set_low_memory_policy(path: Path, policy: str) -> Settings:
    """Persist operator low-RAM policy: ``'ask'``, ``'continue'``, or ``'pause'``."""
    if not isinstance(policy, str) or policy not in LOW_MEMORY_POLICIES:
        raise ValueError('LOW_MEMORY_POLICY_INVALID')
    root, config, doc = _load_doc(path)
    doc['low_memory_policy'] = policy
    if policy == 'continue':
        doc['allow_low_memory'] = True
    elif policy == 'pause':
        doc['allow_low_memory'] = False
    atomic_json(config, doc)
    return load_settings(root)


def set_resource_limits(path: Path, limits: dict[str, int]) -> Settings:
    """Persist validated workspace resource_limits overrides (empty dict clears overrides)."""
    clean = _validate_resource_limits(limits)
    root, config, doc = _load_doc(path)
    if clean:
        doc['resource_limits'] = clean
    else:
        doc.pop('resource_limits', None)
    atomic_json(config, doc)
    return load_settings(root)


def set_scratch_directory(path: Path, directory: str | Path | None) -> Settings:
    """Persist or clear workspace scratch_directory for temporary export copies."""
    root, config, doc = _load_doc(path)
    raw = str(directory or '').strip()
    if raw:
        resolved = no_links(Path(raw).resolve())
        if resolved.exists() and not resolved.is_dir():
            raise ValueError('SCRATCH_DIRECTORY_NOT_DIR')
        doc['scratch_directory'] = str(resolved)
    else:
        doc.pop('scratch_directory', None)
    atomic_json(config, doc)
    return load_settings(root)


def set_plc_backup_vault(path: Path, directory: str | Path | None) -> Settings:
    """Persist or clear the PLC project backup vault directory (must not overlap workspace)."""
    root, config, doc = _load_doc(path)
    raw = str(directory or '').strip()
    if raw:
        resolved = no_links(Path(raw).resolve())
        if resolved.exists() and not resolved.is_dir():
            raise ValueError('PLC_BACKUP_VAULT_NOT_DIR')
        root_cf = str(root).casefold()
        res_cf = str(resolved).casefold()
        if (resolved == root or resolved.is_relative_to(root) or root.is_relative_to(resolved)
                or res_cf == root_cf):
            raise ValueError('BACKUP_PATH_OVERLAP')
        doc['plc_backup_vault'] = str(resolved)
    else:
        doc.pop('plc_backup_vault', None)
    atomic_json(config, doc)
    return load_settings(root)


def set_plc_backup_policy(path: Path, policy: dict) -> Settings:
    """Persist validated PLC project auto-backup and retention policy (auto stays off unless enabled)."""
    root, config, doc = _load_doc(path)
    current = _validate_plc_backup_policy(doc.get('plc_backup_policy'))
    merged = _validate_plc_backup_policy(policy, base=current)
    doc['plc_backup_policy'] = merged
    atomic_json(config, doc)
    return load_settings(root)


def set_index_refresh_policy(path: Path, policy: dict) -> Settings:
    """Persist validated FTS5 background index auto-refresh policy (Stage I1; auto stays off by default)."""
    root, config, doc = _load_doc(path)
    current = _validate_index_refresh_policy(doc.get('index_refresh_policy'))
    merged = _validate_index_refresh_policy(policy, base=current)
    doc['index_refresh_policy'] = merged
    atomic_json(config, doc)
    return load_settings(root)


def set_verification_policy(path: Path, policy: dict[str, str]) -> Settings:
    """Persist operator verification policies (source read-only protection always stays enforced)."""
    root, config, doc = _load_doc(path)
    current = _validate_verification_policy(doc.get('verification_policy'))
    merged = _validate_verification_policy(policy, base=current)
    doc['verification_policy'] = merged
    atomic_json(config, doc)
    return load_settings(root)


def get_project_override(path: Path, source_path: str | Path) -> dict:
    """Return a copy of the saved override for ``source_path`` or an empty dict."""
    key = project_override_key(source_path)
    if not key:
        return {}
    return dict(load_settings(path).project_overrides.get(key) or {})


def save_project_override(
    path: Path,
    source_path: str | Path,
    *,
    display_name: str = '',
    resource_limits: dict[str, int] | None = None,
    scratch_directory: str | Path | None = ...,
    classic_engine: str | None = ...,
    tia_mode: str | None = ...,
    verification_policy: dict[str, str] | None = ...,
) -> Settings:
    """Persist successful reliability settings specifically for one project."""
    key = project_override_key(source_path)
    if not key:
        raise ValueError('PROJECT_OVERRIDE_PATH_REQUIRED')
    root, config, doc = _load_doc(path)
    overrides = _validate_project_overrides(doc.get('project_overrides'))
    entry = dict(overrides.get(key) or {})
    entry['source_path'] = str(source_path)
    if display_name:
        entry['display_name'] = str(display_name)[:256]
    if resource_limits is not None:
        clean_limits = _validate_resource_limits(resource_limits)
        if clean_limits:
            entry['resource_limits'] = clean_limits
        else:
            entry.pop('resource_limits', None)
    if scratch_directory is not ...:
        raw = str(scratch_directory or '').strip()
        if raw:
            resolved = no_links(Path(raw).resolve())
            if resolved.exists() and not resolved.is_dir():
                raise ValueError('SCRATCH_DIRECTORY_NOT_DIR')
            entry['scratch_directory'] = str(resolved)
        else:
            entry.pop('scratch_directory', None)
    if classic_engine is not ...:
        if classic_engine:
            if classic_engine not in CLASSIC_ENGINES:
                raise ValueError('CLASSIC_ENGINE_INVALID')
            entry['classic_engine'] = classic_engine
        else:
            entry.pop('classic_engine', None)
    if tia_mode is not ...:
        if tia_mode:
            if tia_mode not in TIA_MODES:
                raise ValueError('TIA_EXPORT_MODE')
            entry['tia_mode'] = tia_mode
        else:
            entry.pop('tia_mode', None)
    if verification_policy is not ...:
        if verification_policy:
            _validate_verification_policy(verification_policy)
            entry['verification_policy'] = dict(verification_policy)
        else:
            entry.pop('verification_policy', None)
    entry['updated_utc'] = datetime.now(timezone.utc).isoformat()
    overrides[key] = entry
    doc['project_overrides'] = _validate_project_overrides(overrides)
    atomic_json(config, doc)
    return load_settings(root)


def clear_project_override(path: Path, source_path: str | Path) -> Settings:
    """Remove saved per-project reliability settings for ``source_path``."""
    key = project_override_key(source_path)
    root, config, doc = _load_doc(path)
    overrides = _validate_project_overrides(doc.get('project_overrides'))
    overrides.pop(key, None)
    if overrides:
        doc['project_overrides'] = overrides
    else:
        doc.pop('project_overrides', None)
    atomic_json(config, doc)
    return load_settings(root)
