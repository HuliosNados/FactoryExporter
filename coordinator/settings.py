"""Workspace settings are independent from a replaceable application release."""
from dataclasses import dataclass, field
from pathlib import Path
from .files import atomic_json, no_links, within, read_json

WINCCFLEX_EXPORT_MIN_BYTES = 256 * 1024**2
WINCCFLEX_EXPORT_MAX_BYTES = 1536 * 1024**2
STARTER_EXPORT_MIN_BYTES = 512 * 1024**2
STARTER_EXPORT_MAX_BYTES = 1536 * 1024**2
LOW_MEMORY_POLICIES = ('ask', 'continue', 'pause')
CLASSIC_ENGINES = ('native_reader', 'com_legacy')
DEFAULT_CLASSIC_ENGINE = 'native_reader'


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


def load_settings(path: Path) -> Settings:
    """Read workspace settings and validate effective resource limits.

    Missing overrides keep the adapter defaults. Invalid keys, non-positive
    integers and inverted STARTER memory ranges raise ValueError before launch.
    No settings are written.
    """
    root=no_links(Path(path).resolve())
    config=within(root,'config/settings.json')
    doc=read_json(config) if config.exists() else {'schema':'factory-settings-v1'}
    if doc.get('schema')!='factory-settings-v1' or set(doc)-{'schema','native_enabled','classic_enabled','classic_engine','environment_profile','campaign_profile','backup_destination','scratch_directory','resource_limits','legacy_imports','allow_low_memory','low_memory_policy','winccflex_sql_instance'}:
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
    scratch=Path(doc['scratch_directory']).resolve() if doc.get('scratch_directory') else None
    limits=doc.get('resource_limits',{})
    allowed={'disk_reserve_bytes','classic_copy_max_bytes','classic_export_min_bytes','classic_export_max_bytes',
        'catalog_memory_bytes','system_reserve_bytes','classic_timeout_seconds','catalog_timeout_seconds',
        'tia_worker_memory_max_bytes','tia_worker_memory_min_bytes','tia_total_timeout_seconds',
        'tia_open_timeout_seconds','tia_operation_timeout_seconds','max_native_objects','max_navigation_depth',
        'starter_export_min_bytes','starter_export_max_bytes','starter_timeout_seconds',
        'winccflex_export_min_bytes','winccflex_export_max_bytes','winccflex_timeout_seconds'}
    if not isinstance(limits,dict) or set(limits)-allowed or any(type(v) is not int or v<=0 for v in limits.values()):
        raise ValueError('RESOURCE_LIMITS_INVALID')
    if limits.get('starter_export_min_bytes', STARTER_EXPORT_MIN_BYTES) > limits.get(
            'starter_export_max_bytes', STARTER_EXPORT_MAX_BYTES):
        raise ValueError('STARTER_MEMORY_BUDGET_INVALID')
    if limits.get('winccflex_export_min_bytes', WINCCFLEX_EXPORT_MIN_BYTES) > limits.get(
            'winccflex_export_max_bytes', WINCCFLEX_EXPORT_MAX_BYTES):
        raise ValueError('WINCCFLEX_MEMORY_BUDGET_INVALID')
    import re
    instance = doc.get('winccflex_sql_instance', '')
    if not isinstance(instance, str) or (instance and not re.fullmatch(r'(?:\.\\)?[a-zA-Z_][\w$]{0,15}', instance)):
        raise ValueError('WINCCFLEX_LOCAL_INSTANCE_REQUIRED')
    return Settings(root,within(root,'state/jobs'),enabled,profile('environment_profile'),profile('campaign_profile'),backup,classic_enabled,scratch,dict(limits),allow_low_memory,instance.split("\\")[-1].upper(),low_memory_policy,classic_engine)


def set_classic_engine(path: Path, engine: str) -> Settings:
    """Persist operator Classic export engine: ``'native_reader'`` or ``'com_legacy'``."""
    if not isinstance(engine, str) or engine not in CLASSIC_ENGINES:
        raise ValueError('CLASSIC_ENGINE_INVALID')
    root = no_links(Path(path).resolve())
    config = within(root, 'config/settings.json')
    doc = read_json(config) if config.exists() else {'schema': 'factory-settings-v1'}
    doc['classic_engine'] = engine
    atomic_json(config, doc)
    return load_settings(root)


def set_allow_low_memory(path: Path, enabled: bool) -> Settings:
    """Persist operator acknowledgement to continue exporting under low RAM."""
    root = no_links(Path(path).resolve())
    config = within(root, 'config/settings.json')
    doc = read_json(config) if config.exists() else {'schema': 'factory-settings-v1'}
    doc['allow_low_memory'] = bool(enabled)
    atomic_json(config, doc)
    return load_settings(root)


def set_low_memory_policy(path: Path, policy: str) -> Settings:
    """Persist operator low-RAM policy: ``'ask'``, ``'continue'``, or ``'pause'``."""
    if not isinstance(policy, str) or policy not in LOW_MEMORY_POLICIES:
        raise ValueError('LOW_MEMORY_POLICY_INVALID')
    root = no_links(Path(path).resolve())
    config = within(root, 'config/settings.json')
    doc = read_json(config) if config.exists() else {'schema': 'factory-settings-v1'}
    doc['low_memory_policy'] = policy
    if policy == 'continue':
        doc['allow_low_memory'] = True
    elif policy == 'pause':
        doc['allow_low_memory'] = False
    atomic_json(config, doc)
    return load_settings(root)
