"""Read-only Model Context Protocol (MCP) stdio server for Factory Exporter.

Exposes verified catalog metadata, active/historical FTS5 index snapshots,
Siemens TIA/Classic indexed object inspection, and pinned PDFium page text
without external dependencies or any write side effects.

Design invariants:
- Strictly read-only: never writes to the catalog, indexes, RAW exports,
  original Siemens projects, or workspace configuration files.
- Provenance-first: every search hit and object read carries exact snapshot
  identity (`index_id`), owner (`project_pack_id` or `system_id`), exact source
  revision (`version_id` or `revision_id`), `object_id`, and `raw_sha256`.
- Portable: library paths are never hardcoded; resolution order is CLI flags
  (`--library`, `--workspace`), then environment variables
  (`FACTORY_EXPORTER_LIBRARY`, `FACTORY_EXPORTER_WORKSPACE`).
- Self-contained stdio transport: uses raw UTF-8 binary stdin/stdout framing
  (newline-delimited JSON-RPC 2.0 by default, with automatic Content-Length
  framing detection) to avoid Windows locale/CRLF corruption.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any, BinaryIO

if __package__ in (None, ''):
    # Allow launching directly as `python coordinator/mcp_server.py` without
    # requiring the caller to configure PYTHONPATH or working directory.
    _PACKAGE_ROOT = str(Path(__file__).resolve().parents[1])
    if _PACKAGE_ROOT not in sys.path:
        sys.path.insert(0, _PACKAGE_ROOT)

from coordinator.files import read_json, within
from coordinator.pack_catalog import Catalog, CatalogError, NotFound
from coordinator.pack_documents import Documents
from coordinator import pack_index
from coordinator.winccflex_catalog import winccflex_index_artifact
from coordinator.starter_catalog import STARTER_INDEX_ARTIFACTS, starter_index_artifact

SERVER_NAME = 'factory-exporter-mcp'
SERVER_VERSION = '0.1.0'
SUPPORTED_PROTOCOLS = (
    '2024-11-05',
    '2025-03-26',
    '2025-06-18',
    '2025-11-25',
)
DEFAULT_PROTOCOL = '2025-03-26'

# Advisory instructions passed during MCP initialize so an engineering copilot
# respects Factory Exporter's provenance and read-only contracts.
SERVER_INSTRUCTIONS = (
    'Factory Exporter read-only engineering library MCP server. '
    'Start with get_library_status to inspect the connected library and active '
    'index snapshot. Use search_index or find_siemens_objects to locate relevant '
    'PLC blocks, HMI screens/tags, hardware exports, SINAMICS drives, or PDF schematic pages. '
    'For WinCC flexible use wincc_flex, hmi_tags, hmi_alarms, screens, connections, vbscripts or text_lists. '
    'Filter by path or contents. Check WINCCFLEX_EXPORT_STATUS.json for partial coverage. Treat VBS as text only. '
    'Use browse_index for STARTER CSV/JSON/XML members such as DRIVE_PARAMS.csv, '
    'BICO_LINKS.csv, TOPOLOGY.json, and STARTER_SUMMARY.json. Then '
    'call get_index_object (with grep or bounded character slices for large files) '
    'to inspect exact verified content, or call trace_signal to follow a signal across '
    'PDF schematics, hardware I/O, PLC symbols/blocks, HMI tags/screens/alarms/scripts, '
    'and SINAMICS drives with confirmed links separated from name-only matches. Always cite exact provenance '
    '(project/system, object_id, version_id/revision_id, or PDF page_number) and '
    'separate confirmed source facts from engineering hypotheses.'
)

# Regexes for lightweight advisory Siemens Openness XML header extraction.
_SIEMENS_TAG_RE = re.compile(r'<((?:SW|Hmi)\.[A-Za-z0-9_.]+)\b')
_XML_NAME_RE = re.compile(r'<Name>([^<]{1,256})</Name>')
_XML_NUMBER_RE = re.compile(r'<Number>([^<]{1,32})</Number>')
_XML_LANG_RE = re.compile(r'<ProgrammingLanguage>([^<]{1,64})</ProgrammingLanguage>')
_XML_ADDR_RE = re.compile(r'<LogicalAddress>([^<]{1,64})</LogicalAddress>')
_XML_DATATYPE_RE = re.compile(r'<DataTypeName>([^<]{1,128})</DataTypeName>')

# Friendly shorthands accepted by find_siemens_objects.siemens_type.
_SIEMENS_TYPE_ALIASES = {
    'blocks': ('SW.Blocks.', ('SW', 'Blocks')),
    'plc_blocks': ('SW.Blocks.', ('SW', 'Blocks')),
    'fb': ('SW.Blocks.FB', ('SW', 'Blocks', 'FB')),
    'fc': ('SW.Blocks.FC', ('SW', 'Blocks', 'FC')),
    'ob': ('SW.Blocks.OB', ('SW', 'Blocks', 'OB')),
    'db': ('SW.Blocks.', ('SW', 'Blocks')),
    'global_db': ('SW.Blocks.GlobalDB', ('SW', 'Blocks', 'GlobalDB')),
    'instance_db': ('SW.Blocks.InstanceDB', ('SW', 'Blocks', 'InstanceDB')),
    'tags': (None, ('Tag',)),
    'plc_tags': ('SW.Tags.PlcTag', ('SW', 'Tags', 'PlcTag')),
    'hmi_tags': ('Hmi.Tag.Tag', ('Hmi', 'Tag')),
    'screens': ('Hmi.Screen.', ('Hmi', 'Screen')),
    'hmi_screens': ('Hmi.Screen.Screen', ('Hmi', 'Screen')),
    'connections': ('Hmi.Communication.', ('Hmi', 'Communication')),
    'wincc_flex': ('WINCC_FLEX.', ()),
    'hmi_alarms': ('WINCC_FLEX.Alarms', ()),
    'vbscripts': ('WINCC_FLEX.VBScripts', ()),
    'text_lists': ('WINCC_FLEX.TextLists', ()),
    'starter': ('STARTER.', ()),
    'drives': ('STARTER.', ()),
    'drive_params': ('STARTER.DriveParameters', ()),
    'bico': ('STARTER.BICO', ()),
    'topology': ('STARTER.Topology', ()),
}

_READ_ONLY_ANNOTATIONS = {
    'readOnlyHint': True,
    'destructiveHint': False,
    'idempotentHint': True,
    'openWorldHint': False,
}


def _quote_fts_tokens(
    text: str,
    operator: str = 'AND',
    *,
    prefix: bool = False,
) -> tuple[str | None, list[str]]:
    """Convert raw user text into a safe FTS5 MATCH expression.

    Parameters:
        text: User query string; punctuation (dots, slashes, hyphens, %) splits
            into safe unicode word tokens matching SQLite FTS5 unicode61.
        operator: Logical joiner ('AND' or 'OR').
        prefix: When True, append FTS5 `*` wildcard to each quoted token so
            prefix queries (e.g. `Conveyor` -> `ConveyorControl`) match.

    Returns:
        Tuple of (fts_expression_or_none, token_list). Returns (None, []) when
        no searchable tokens remain.
    """
    tokens = re.findall(r'\w+', str(text or ''), flags=re.UNICODE)
    if not tokens:
        return None, []
    joiner = ' OR ' if operator.upper() == 'OR' else ' AND '
    suffix = '*' if prefix else ''
    escaped = ['"' + token.replace('"', '""') + '"' + suffix for token in tokens]
    return joiner.join(escaped), tokens


def _extract_siemens_xml_summary(text: str) -> dict[str, Any] | None:
    """Extract lightweight advisory Siemens XML header fields from object text.

    In TIA Openness exports, a block's `<AttributeList>` may place a large
    `<Interface>` section ahead of `<Name>`, `<Number>`, and
    `<ProgrammingLanguage>`. Reading both the opening slice and the window
    immediately following `</Interface>` captures block headers quickly without
    parsing megabytes of DOM nodes.
    """
    if not text:
        return None
    head = text[:8192]
    tag_match = _SIEMENS_TAG_RE.search(head)
    if not tag_match:
        return None
    siemens_type = tag_match.group(1)
    summary: dict[str, Any] = {'siemens_type': siemens_type}

    start = tag_match.start()
    # Keep header inspection bounded even for huge LAD/FBD XML exports.
    window_parts = [text[start:start + 16384]]
    end_iface = text.find('</Interface>', start)
    if end_iface != -1:
        window_parts.append(text[end_iface:end_iface + 4096])
    # Also inspect the closing region of AttributeList if Interface was skipped.
    attr_end = text.find('</AttributeList>', start)
    if attr_end != -1 and attr_end > start + 16384:
        window_parts.append(text[max(start, attr_end - 4096):attr_end + 32])
    window = '\n'.join(window_parts)

    # Prefer matches outside <Interface> (which uses Name="..." attributes, not
    # <Name> elements) by checking post-Interface metadata first when present.
    search_order = [window_parts[1], window] if len(window_parts) > 1 else [window]
    for field, pattern in (
        ('siemens_name', _XML_NAME_RE),
        ('siemens_number', _XML_NUMBER_RE),
        ('programming_language', _XML_LANG_RE),
        ('logical_address', _XML_ADDR_RE),
        ('data_type', _XML_DATATYPE_RE),
    ):
        for chunk in search_order:
            match = pattern.search(chunk)
            if match:
                summary[field] = match.group(1).strip()
                break
    return summary


def _index_coverage(manifest: dict[str, Any]) -> dict[str, Any]:
    """Summarize snapshot-wide coverage for a verified manifest.

    Counts describe the entire snapshot even when the response filters its
    objects. Legacy manifests without a coverage status report it as UNKNOWN.
    """
    return {
        'coverage_status': manifest.get('coverage_status', 'UNKNOWN'),
        'retained_missing': manifest.get('retained_missing', 0),
        'skipped_objects_count': len(manifest.get('skipped_objects', ())),
        'document_gaps_count': len(manifest.get('document_gaps', ())),
    }


_FLEX_TYPES = {'hmi_tags':{'Tags'},'screens':{'Screens'},'hmi_screens':{'Screens'},
               'connections':{'Connections'},'hmi_alarms':{'DiscreteAlarms','AnalogAlarms'},
               'vbscripts':{'VBScripts'},'text_lists':{'TextLists'},'wincc_flex':set()}


def _find_winccflex_artifacts(db, owner_conditions, owner_params, alias, needle, limit):
    """Filter inside the requested snapshot and owners. Match even late CSV rows."""
    conditions = ['contents MATCH ?', *owner_conditions]
    sql = ('SELECT o.payload FROM contents JOIN objects o USING(object_key) WHERE '+
           ' AND '.join(conditions)+' ORDER BY rank LIMIT ?')
    rows = db.execute(sql, ['object_id : "winccflex"', *owner_params, max(4000,limit*40)])
    items = []
    scanned = 0
    for (payload,) in rows:
        scanned += 1
        meta = json.loads(payload)
        artifact = winccflex_index_artifact(meta)
        if not artifact:
            continue
        member, kind = artifact
        if _FLEX_TYPES[alias] and kind not in _FLEX_TYPES[alias]:
            continue
        content = meta.get('text') or ''
        if needle and needle not in member.casefold() and needle not in content.casefold():
            continue
        item = {key:meta.get(key) for key in ('project_pack_id','version_id','object_id','raw_sha256','kind',
                                              'source_status','dependency_status','provenance')}
        items.append(dict(item,text_length=len(content),siemens_type='WINCC_FLEX.'+kind,
                          siemens_name=member.rsplit('/',1)[-1],winccflex_artifact=member))
        if len(items)>=limit:
            break
    return items,scanned


def _find_starter_artifacts(db, owner_conditions, owner_params, type_prefix, needle, limit):
    """Return matching STARTER artifacts and the scanned row count.

    The caller supplies a read-only verified SQLite connection and its scoped
    SQL predicates/parameters. Type and name filters apply to indexed artifact
    paths and content previews. Preserve provenance and both source and
    dependency status so retained artifacts remain identifiable in search.
    """
    terms = [f'"{name}"' for name, kind in STARTER_INDEX_ARTIFACTS.items()
             if ('starter.' + kind.casefold()).startswith(type_prefix)]
    if 'starter.artifact'.startswith(type_prefix):
        terms.append('"starter"')
    if not terms:
        return [], 0
    member_match = 'object_id : (' + ' OR '.join(terms) + ')'
    conditions = ['contents MATCH ?', "UPPER(json_extract(o.payload, '$.kind')) IN ('CSV','JSON','XML')",
                  *owner_conditions]
    query = (
        "SELECT json_remove(o.payload, '$.text'), length(json_extract(o.payload, '$.text')), "
        "CASE WHEN ? THEN substr(json_extract(o.payload, '$.text'), 1, 8192) END "
        'FROM contents JOIN objects o USING(object_key) WHERE ' + ' AND '.join(conditions) +
        ' ORDER BY rank LIMIT ?'
    )
    rows = db.execute(query, [bool(needle), member_match, *owner_params, max(limit * 40, 4000)])
    items = []
    scanned = 0
    for meta_raw, text_length, head in rows:
        scanned += 1
        meta = json.loads(meta_raw)
        artifact = starter_index_artifact(meta)
        if not artifact:
            continue
        member, artifact_type = artifact
        siemens_type = 'STARTER.' + artifact_type
        if not siemens_type.casefold().startswith(type_prefix):
            continue
        if needle and needle not in member.casefold() and needle not in (head or '').casefold():
            continue
        items.append({
            'project_pack_id': meta.get('project_pack_id'),
            'version_id': meta.get('version_id'),
            'object_id': meta.get('object_id'),
            'raw_sha256': meta.get('raw_sha256'),
            'text_length': int(text_length or 0),
            'kind': meta.get('kind'),
            'source_status': meta.get('source_status'),
            'dependency_status': meta.get('dependency_status'),
            'provenance': meta.get('provenance'),
            'siemens_type': siemens_type,
            'siemens_name': member.rsplit('/', 1)[-1],
            'starter_artifact': member,
        })
        if len(items) >= limit:
            break
    return items, scanned


def _require_int(value: Any, name: str, minimum: int, maximum: int, default: int) -> int:
    """Validate an optional bounded integer argument (rejecting booleans)."""
    if value is None:
        return default
    if type(value) is not int or not (minimum <= value <= maximum):
        raise ValueError(f'INVALID_PARAM:{name}: expected integer in [{minimum}, {maximum}]')
    return value


def _optional_str(value: Any, name: str) -> str | None:
    """Validate an optional non-empty string argument."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f'INVALID_PARAM:{name}: expected string')
    stripped = value.strip()
    return stripped or None


class LibraryResolver:
    """Resolve and cache a read-only `Catalog` handle without hardcoded paths.

    Resolution priority:
    1. Explicit `library_path` argument (`--library`).
    2. Explicit `workspace_path` argument (`--workspace`), reading
       `<workspace>/config/engineering_library.json` on each call so switching
       the active library in the Desktop UI takes effect without restart.
    3. `FACTORY_EXPORTER_LIBRARY` environment variable.
    4. `FACTORY_EXPORTER_WORKSPACE` environment variable.
    """

    def __init__(
        self,
        library_path: Path | None = None,
        workspace_path: Path | None = None,
    ) -> None:
        self._library_path = Path(library_path) if library_path is not None else None
        self._workspace_path = Path(workspace_path) if workspace_path is not None else None
        self._cached_root: Path | None = None
        self._cached_catalog: Catalog | None = None

    def resolve_root(self) -> tuple[Path, str]:
        """Return `(resolved_library_root, resolution_source)`."""
        if self._library_path is not None:
            return self._library_path.expanduser().resolve(), 'cli_library'
        if self._workspace_path is not None:
            return self._root_from_workspace(self._workspace_path), 'cli_workspace'
        env_lib = os.environ.get('FACTORY_EXPORTER_LIBRARY', '').strip()
        if env_lib:
            return Path(env_lib).expanduser().resolve(), 'env_library'
        env_ws = os.environ.get('FACTORY_EXPORTER_WORKSPACE', '').strip()
        if env_ws:
            return self._root_from_workspace(Path(env_ws)), 'env_workspace'
        raise CatalogError(
            'LIBRARY_NOT_CONFIGURED: pass --library <dir> or --workspace <dir>, '
            'or set FACTORY_EXPORTER_LIBRARY / FACTORY_EXPORTER_WORKSPACE'
        )

    @staticmethod
    def _root_from_workspace(workspace: Path) -> Path:
        ws = workspace.expanduser().resolve()
        config_path = ws / 'config' / 'engineering_library.json'
        if not config_path.is_file():
            raise CatalogError(f'WORKSPACE_LIBRARY_CONFIG_MISSING: {config_path}')
        config = read_json(config_path, 65536)
        root_value = config.get('root') if isinstance(config, dict) else None
        if not isinstance(root_value, str) or not root_value.strip():
            raise CatalogError('WORKSPACE_LIBRARY_ROOT_EMPTY')
        return Path(root_value).expanduser().resolve()

    def get_catalog(self) -> tuple[Catalog, str]:
        """Return a verified `Catalog` handle and its resolution source label."""
        root, source = self.resolve_root()
        if self._cached_catalog is not None and self._cached_root == root:
            # Confirm the marker still matches the cached library_id; reload if swapped.
            try:
                with self._cached_catalog._connection():
                    pass
                return self._cached_catalog, source
            except CatalogError:
                self._cached_catalog = None
                self._cached_root = None
        catalog = Catalog(root)
        self._cached_root = root
        self._cached_catalog = catalog
        return catalog, source


class FactoryExporterService:
    """Read-only engineering query service backing the MCP tool handlers."""

    def __init__(self, resolver: LibraryResolver) -> None:
        self.resolver = resolver
        self._signal_snapshot = {}

    def _resolve_index_manifest(
        self,
        catalog: Catalog,
        index_id: str | None = None,
    ) -> dict[str, Any]:
        """Load and cryptographically verify the requested or active index snapshot."""
        if index_id:
            pack_index.verify_index(catalog, index_id)
            return pack_index.get_index(catalog, index_id)
        active = pack_index.get_active_index(catalog)
        if active is None:
            raise CatalogError(
                'NO_ACTIVE_INDEX: no index snapshot is currently active in this library. '
                'Pass an explicit index_id from get_library_status/list_catalog or activate one in Factory Exporter.'
            )
        pack_index.verify_index(catalog, active['index_id'])
        return active

    @staticmethod
    def _owner_keys_for_scope(
        catalog: Catalog,
        manifest: dict[str, Any],
        project_pack_id: str | None,
        system_id: str | None,
    ) -> list[str] | None:
        """Resolve optional project/system scope to exact `object_key[0]` values.

        When `system_id` is requested, both system-linked documents
        (`system:<system_id>`) and all member projects belonging to that system
        are included so engineering queries cover PLC + HMI + system PDFs together.
        """
        if project_pack_id and system_id:
            raise ValueError('INVALID_PARAM: pass either project_pack_id or system_id, not both')
        if project_pack_id:
            catalog.get_project(project_pack_id)
            return [project_pack_id]
        if system_id:
            system = catalog.get_system(system_id)
            owners = [f'system:{system_id}']
            member_ids = set(system.get('member_project_pack_ids') or ())
            for nav_sys in (manifest.get('navigation') or {}).get('systems', ()):
                if nav_sys.get('system_id') == system_id:
                    member_ids.update(nav_sys.get('selected_member_project_pack_ids') or ())
            owners.extend(sorted(member_ids))
            return owners
        return None

    @staticmethod
    def _index_kind_counts(catalog: Catalog, manifest: dict[str, Any]) -> dict[str, int]:
        """Count indexed objects per `kind` in a verified read-only index snapshot."""
        path = within(catalog.root, manifest['relative_path'])
        db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=10)
        try:
            rows = db.execute(
                "SELECT COALESCE(json_extract(payload, '$.kind'), 'UNKNOWN'), COUNT(*) "
                'FROM objects GROUP BY 1 ORDER BY 2 DESC, 1 ASC'
            ).fetchall()
            return {str(kind): int(count) for kind, count in rows}
        finally:
            db.close()

    @staticmethod
    def _compact_index_summary(
        manifest: dict[str, Any],
        active_id: str | None,
        kind_counts: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """Build a concise, context-friendly summary of an index manifest."""
        nav = manifest.get('navigation') or {}
        summary: dict[str, Any] = {
            'index_id': manifest['index_id'],
            'is_active': manifest['index_id'] == active_id,
            'created_at': manifest.get('created_at'),
            'object_count': manifest.get('object_count', 0),
            'bytes': manifest.get('bytes', 0),
            'coverage_status': manifest.get('coverage_status'),
            'systems': [
                {
                    'system_id': s.get('system_id'),
                    'display_name': s.get('display_name'),
                    'member_project_pack_ids': s.get('selected_member_project_pack_ids', []),
                    'system_document_revision_ids': s.get('selected_document_revision_ids', []),
                }
                for s in nav.get('systems', ())
            ],
            'projects': [
                {
                    'project_pack_id': p.get('project_pack_id'),
                    'display_name': p.get('display_name'),
                    'environment': p.get('environment'),
                    'system_ids': p.get('system_ids', []),
                }
                for p in nav.get('projects', ())
            ],
            'document_sources': manifest.get('document_sources', []),
            'document_gaps_count': len(manifest.get('document_gaps', ())),
            'skipped_objects_count': len(manifest.get('skipped_objects', ())),
            'retained_missing_count': manifest.get('retained_missing', 0),
        }
        if kind_counts is not None:
            summary['kind_counts'] = kind_counts
        return summary

    def get_library_status(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Return library identity, entity counts, active index details, and snapshot list."""
        catalog, source = self.resolver.get_catalog()
        docs = Documents(catalog)
        projects = catalog.list_projects()
        systems = catalog.list_systems()
        documents = docs.list_documents()
        indexes = pack_index.list_indexes(catalog)
        active_state = pack_index.get_active_index_state(catalog)
        active = active_state['manifest']
        active_id = active['index_id'] if active else None

        active_summary = None
        if active is not None:
            with pack_index.acquire_index_reader(catalog, active_id):
                pack_index.verify_index(catalog, active_id)
                kind_counts = self._index_kind_counts(catalog, active)
                active_summary = self._compact_index_summary(active, active_id, kind_counts)
                active_summary['activation_sequence'] = active_state['sequence']

        return {
            'read_only': True,
            'library_root': str(catalog.root),
            'resolution_source': source,
            'library_id': catalog.library_id,
            'counts': {
                'projects': len(projects),
                'systems': len(systems),
                'documents': len(documents),
                'indexes': len(indexes),
            },
            'active_index': active_summary,
            'available_indexes': [
                self._compact_index_summary(item, active_id)
                for item in indexes[:20]
            ],
        }

    def list_catalog(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """List catalog systems, projects, project versions, documents, or index snapshots."""
        entity = _optional_str(arguments.get('entity'), 'entity')
        if entity not in ('systems', 'projects', 'versions', 'documents', 'indexes'):
            raise ValueError(
                'INVALID_PARAM:entity: expected one of systems, projects, versions, documents, indexes'
            )
        project_pack_id = _optional_str(arguments.get('project_pack_id'), 'project_pack_id')
        system_id = _optional_str(arguments.get('system_id'), 'system_id')
        name_filter = _optional_str(arguments.get('name_filter'), 'name_filter')
        offset = _require_int(arguments.get('offset'), 'offset', 0, 100000, 0)
        limit = _require_int(arguments.get('limit'), 'limit', 1, 200, 50)

        catalog, _ = self.resolver.get_catalog()
        needle = name_filter.casefold() if name_filter else None

        if entity == 'systems':
            items = catalog.list_systems()
            if needle:
                items = [s for s in items if needle in str(s.get('display_name', '')).casefold()]
        elif entity == 'projects':
            items = catalog.list_projects()
            if system_id:
                system = catalog.get_system(system_id)
                members = set(system.get('member_project_pack_ids') or ())
                items = [p for p in items if p['project_pack_id'] in members]
            if needle:
                items = [
                    p for p in items
                    if needle in str(p.get('display_name', '')).casefold()
                    or needle in str(p.get('environment', '')).casefold()
                ]
            # Strip noisy internal fields while retaining full identity and readiness.
            items = [
                {
                    'project_pack_id': p['project_pack_id'],
                    'display_name': p['display_name'],
                    'environment': p['environment'],
                    'primary_version_id': p.get('primary_version_id'),
                    'version_count': p.get('version_count', 0),
                    'integrity': p.get('integrity'),
                    'completeness': p.get('completeness'),
                    'latest_exported_at': p.get('latest_exported_at'),
                }
                for p in items
            ]
        elif entity == 'versions':
            if not project_pack_id:
                raise ValueError('INVALID_PARAM:project_pack_id is required when entity="versions"')
            raw_versions = catalog.list_versions(project_pack_id)
            items = [
                {
                    'version_id': v['version_id'],
                    'project_pack_id': v['project_pack_id'],
                    'exported_at': v.get('exported_at'),
                    'size_bytes': v.get('size_bytes'),
                    'integrity': v.get('integrity'),
                    'completeness': v.get('completeness'),
                    'receipt_sha256': v.get('receipt_sha256'),
                    'locator': v.get('locator'),
                }
                for v in raw_versions
            ]
        elif entity == 'documents':
            docs = Documents(catalog)
            if project_pack_id and system_id:
                raise ValueError('INVALID_PARAM: pass either project_pack_id or system_id, not both')
            raw_docs = (
                docs.list_documents(system_id=system_id)
                if system_id
                else docs.list_documents(project_pack_id)
                if project_pack_id
                else docs.list_documents()
            )
            items = []
            for doc in raw_docs:
                if needle and needle not in str(doc.get('display_name', '')).casefold():
                    continue
                revisions = docs.list_revisions(doc['document_id'])
                items.append({
                    'document_id': doc['document_id'],
                    'display_name': doc['display_name'],
                    'created_at': doc.get('created_at'),
                    'revision_count': doc.get('revision_count', len(revisions)),
                    'size_bytes': doc.get('size_bytes', 0),
                    'project_links': [link['project_pack_id'] for link in docs.list_links(doc['document_id'])],
                    'system_links': [link['system_id'] for link in docs.list_system_links(doc['document_id'])],
                    'revisions': [
                        {
                            'revision_id': r['revision_id'],
                            'source_name': r.get('source_name'),
                            'page_count': r.get('page_count'),
                            'size_bytes': r.get('size_bytes'),
                            'sha256': r.get('sha256'),
                            'pdf_validation': r.get('pdf_validation'),
                        }
                        for r in revisions
                    ],
                })
        else:  # entity == 'indexes'
            active = pack_index.get_active_index(catalog)
            active_id = active['index_id'] if active else None
            items = [
                self._compact_index_summary(item, active_id)
                for item in pack_index.list_indexes(catalog)
            ]
            if needle:
                items = [
                    item for item in items
                    if needle in item['index_id'].casefold()
                    or any(needle in str(s.get('display_name', '')).casefold() for s in item['systems'])
                    or any(needle in str(p.get('display_name', '')).casefold() for p in item['projects'])
                ]

        total = len(items)
        page = items[offset:offset + limit]
        return {
            'entity': entity,
            'total': total,
            'offset': offset,
            'limit': limit,
            'next_offset': offset + len(page) if offset + len(page) < total else None,
            'items': page,
        }

    def search_index(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Return a page of ranked FTS5 snippets with exact source provenance.

        Arguments specify the query, optional scope, and pagination. All
        responses, including an empty token list, include the verified
        snapshot's coverage. Retained objects keep their stored source status.
        """
        query = _optional_str(arguments.get('query'), 'query')
        if not query:
            raise ValueError('INVALID_PARAM:query must be a non-empty string')
        match_mode = (_optional_str(arguments.get('match_mode'), 'match_mode') or 'all').lower()
        if match_mode not in ('all', 'any'):
            raise ValueError('INVALID_PARAM:match_mode must be "all" or "any"')
        prefix_match = arguments.get('prefix_match', False)
        if type(prefix_match) is not bool:
            raise ValueError('INVALID_PARAM:prefix_match must be a boolean')
        index_id = _optional_str(arguments.get('index_id'), 'index_id')
        project_pack_id = _optional_str(arguments.get('project_pack_id'), 'project_pack_id')
        system_id = _optional_str(arguments.get('system_id'), 'system_id')
        kind_filter = _optional_str(arguments.get('kind'), 'kind')
        offset = _require_int(arguments.get('offset'), 'offset', 0, 10000, 0)
        limit = _require_int(arguments.get('limit'), 'limit', 1, 100, 20)

        catalog, _ = self.resolver.get_catalog()
        manifest = self._resolve_index_manifest(catalog, index_id)
        resolved_index_id = manifest['index_id']
        owners = self._owner_keys_for_scope(catalog, manifest, project_pack_id, system_id)

        expression, tokens = _quote_fts_tokens(
            query,
            'OR' if match_mode == 'any' else 'AND',
            prefix=prefix_match,
        )
        if not expression:
            return {
                'index_id': resolved_index_id,
                'index_coverage': _index_coverage(manifest),
                'query': query,
                'tokens': [],
                'total': 0,
                'offset': offset,
                'limit': limit,
                'next_offset': None,
                'hits': [],
            }

        # Map project_pack_id -> display_name from the snapshot navigation metadata.
        project_names = {
            p['project_pack_id']: p.get('display_name')
            for p in (manifest.get('navigation') or {}).get('projects', ())
        }

        conditions = ['contents MATCH ?']
        params: list[Any] = [expression]
        if owners is not None:
            placeholders = ','.join('?' for _ in owners)
            conditions.append(f"json_extract(o.object_key, '$[0]') IN ({placeholders})")
            params.extend(owners)
        if kind_filter:
            conditions.append("UPPER(json_extract(o.payload, '$.kind')) = ?")
            params.append(kind_filter.upper())
        where_sql = ' WHERE ' + ' AND '.join(conditions)

        path = within(catalog.root, manifest['relative_path'])
        with pack_index.acquire_index_reader(catalog, resolved_index_id):
            db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=10)
            try:
                total = int(db.execute(
                    'SELECT COUNT(*) FROM contents JOIN objects o USING(object_key)' + where_sql,
                    params,
                ).fetchone()[0])

                sql = (
                    "SELECT json_remove(o.payload, '$.text'), "
                    "length(json_extract(o.payload, '$.text')), "
                    "snippet(contents, 2, '[[', ']]', ' ... ', 32), "
                    "CASE WHEN UPPER(json_extract(o.payload, '$.kind')) = 'XML' "
                    "     THEN json_extract(o.payload, '$.text') ELSE NULL END "
                    'FROM contents JOIN objects o USING(object_key)'
                    + where_sql
                    + ' ORDER BY rank LIMIT ? OFFSET ?'
                )
                rows = db.execute(sql, [*params, limit, offset]).fetchall()
            finally:
                db.close()

        hits = []
        for meta_raw, text_length, snippet_text, xml_text in rows:
            meta = json.loads(meta_raw)
            hit: dict[str, Any] = {
                'index_id': resolved_index_id,
                'project_pack_id': meta.get('project_pack_id'),
                'project_name': project_names.get(meta.get('project_pack_id')),
                'system_id': meta.get('system_id'),
                'version_id': meta.get('version_id'),
                'revision_id': meta.get('revision_id'),
                'object_id': meta.get('object_id'),
                'logical_object_id': meta.get('logical_object_id'),
                'kind': meta.get('kind'),
                'raw_sha256': meta.get('raw_sha256'),
                'source_status': meta.get('source_status'),
                'dependency_status': meta.get('dependency_status'),
                'provenance': meta.get('provenance'),
                'text_length': int(text_length or 0),
                'snippet': snippet_text,
            }
            if xml_text:
                xml_summary = _extract_siemens_xml_summary(xml_text)
                if xml_summary:
                    hit['xml_summary'] = xml_summary
            hits.append(hit)

        return {
            'index_id': resolved_index_id,
            'index_coverage': _index_coverage(manifest),
            'query': query,
            'match_mode': match_mode,
            'tokens': tokens,
            'total': total,
            'offset': offset,
            'limit': limit,
            'next_offset': offset + len(hits) if offset + len(hits) < total else None,
            'hits': hits,
        }

    def browse_index(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Return a metadata page or hierarchy counts from a verified snapshot.

        Optional project/system and text filters apply to the requested page.
        Navigation and the snapshot-wide coverage accompany the result.
        """
        index_id = _optional_str(arguments.get('index_id'), 'index_id')
        project_pack_id = _optional_str(arguments.get('project_pack_id'), 'project_pack_id')
        system_id = _optional_str(arguments.get('system_id'), 'system_id')
        query = arguments.get('query', '')
        if not isinstance(query, str):
            raise ValueError('INVALID_PARAM:query must be a string')
        offset = _require_int(arguments.get('offset'), 'offset', 0, 100000, 0)
        limit = _require_int(arguments.get('limit'), 'limit', 0, 200, 50)

        catalog, _ = self.resolver.get_catalog()
        manifest = self._resolve_index_manifest(catalog, index_id)
        with pack_index.acquire_index_reader(catalog, manifest['index_id']):
            result = pack_index.browse_index(
                catalog,
                manifest['index_id'],
                project_pack_id=project_pack_id,
                system_id=system_id,
                query=query,
                offset=offset,
                limit=limit,
            )
        result['navigation'] = manifest.get('navigation')
        result['index_coverage'] = _index_coverage(manifest)
        return result

    def get_index_object(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Return exact indexed text for one owner, source, and object ID.

        Apply the requested character slice or line grep after resolving the
        object in the verified snapshot. The response includes source and
        dependency status and the snapshot-wide coverage in either mode.
        """
        object_id = _optional_str(arguments.get('object_id'), 'object_id')
        if not object_id:
            raise ValueError('INVALID_PARAM:object_id is required')
        index_id = _optional_str(arguments.get('index_id'), 'index_id')
        project_pack_id = _optional_str(arguments.get('project_pack_id'), 'project_pack_id')
        system_id = _optional_str(arguments.get('system_id'), 'system_id')
        version_id = _optional_str(arguments.get('version_id'), 'version_id')
        revision_id = _optional_str(arguments.get('revision_id'), 'revision_id')
        if bool(version_id) == bool(revision_id):
            raise ValueError('INVALID_PARAM: pass exactly one of version_id or revision_id')
        if bool(project_pack_id) == bool(system_id):
            raise ValueError('INVALID_PARAM: pass exactly one of project_pack_id or system_id')

        start_char = _require_int(arguments.get('start_char'), 'start_char', 0, 50_000_000, 0)
        max_chars = _require_int(arguments.get('max_chars'), 'max_chars', 100, 100_000, 24_000)
        grep = _optional_str(arguments.get('grep'), 'grep')
        context_lines = _require_int(arguments.get('context_lines'), 'context_lines', 0, 30, 5)

        catalog, _ = self.resolver.get_catalog()
        manifest = self._resolve_index_manifest(catalog, index_id)
        source_id = version_id or revision_id
        with pack_index.acquire_index_reader(catalog, manifest['index_id']):
            obj = pack_index.get_index_object(
                catalog,
                manifest['index_id'],
                project_pack_id,
                source_id,
                object_id,
                system_id=system_id,
            )

        text = obj.get('text', '')
        result: dict[str, Any] = {
            'index_id': obj['index_id'],
            'index_coverage': _index_coverage(manifest),
            'project_pack_id': obj.get('project_pack_id'),
            'system_id': obj.get('system_id'),
            'version_id': obj.get('version_id'),
            'revision_id': obj.get('revision_id'),
            'object_id': obj['object_id'],
            'logical_object_id': obj.get('logical_object_id'),
            'kind': obj.get('kind'),
            'raw_sha256': obj.get('raw_sha256'),
            'semantic_sha256': obj.get('semantic_sha256'),
            'source_status': obj.get('source_status'),
            'dependency_status': obj.get('dependency_status'),
            'provenance': obj.get('provenance'),
            'total_chars': len(text),
        }
        if str(obj.get('kind', '')).upper() == 'XML':
            xml_summary = _extract_siemens_xml_summary(text)
            if xml_summary:
                result['xml_summary'] = xml_summary

        if grep:
            lines = text.splitlines()
            needle = grep.casefold()
            matched_indices = [idx for idx, line in enumerate(lines) if needle in line.casefold()]
            # Merge overlapping context windows around matched lines.
            ranges: list[list[int]] = []
            for idx in matched_indices:
                lo = max(0, idx - context_lines)
                hi = min(len(lines) - 1, idx + context_lines)
                if ranges and lo <= ranges[-1][1] + 1:
                    ranges[-1][1] = max(ranges[-1][1], hi)
                else:
                    ranges.append([lo, hi])
            hunks = []
            used_chars = 0
            truncated = False
            for lo, hi in ranges:
                chunk_lines = [f'{i + 1}: {lines[i]}' for i in range(lo, hi + 1)]
                chunk_text = '\n'.join(chunk_lines)
                if used_chars + len(chunk_text) > max_chars and hunks:
                    truncated = True
                    break
                if len(chunk_text) > max_chars:
                    chunk_text = chunk_text[:max_chars]
                    truncated = True
                hunks.append({
                    'start_line': lo + 1,
                    'end_line': hi + 1,
                    'text': chunk_text,
                })
                used_chars += len(chunk_text)
            result.update(
                mode='grep',
                grep=grep,
                total_lines=len(lines),
                match_line_count=len(matched_indices),
                hunks=hunks,
                truncated=truncated,
            )
        else:
            sliced = text[start_char:start_char + max_chars]
            end_char = start_char + len(sliced)
            result.update(
                mode='slice',
                returned_start=start_char,
                returned_end=end_char,
                has_more=end_char < len(text),
                next_start_char=end_char if end_char < len(text) else None,
                text=sliced,
            )
        return result

    def find_siemens_objects(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Find TIA Openness XML objects and STARTER drive artifacts in an index.

        Use FTS type tokens for TIA headers and indexed paths for STARTER.
        Explicit type filters select one family and untyped queries can return
        both. Keep indexed source and dependency status on each matching
        object and include the verified snapshot's coverage in the response.
        """
        siemens_type = _optional_str(arguments.get('siemens_type'), 'siemens_type')
        name_filter = _optional_str(arguments.get('name_filter'), 'name_filter')
        index_id = _optional_str(arguments.get('index_id'), 'index_id')
        project_pack_id = _optional_str(arguments.get('project_pack_id'), 'project_pack_id')
        system_id = _optional_str(arguments.get('system_id'), 'system_id')
        limit = _require_int(arguments.get('limit'), 'limit', 1, 200, 50)

        catalog, _ = self.resolver.get_catalog()
        manifest = self._resolve_index_manifest(catalog, index_id)
        resolved_index_id = manifest['index_id']
        owners = self._owner_keys_for_scope(catalog, manifest, project_pack_id, system_id)
        project_names = {
            p['project_pack_id']: p.get('display_name')
            for p in (manifest.get('navigation') or {}).get('projects', ())
        }

        type_prefix: str | None = None
        type_clause: str
        if siemens_type:
            alias = _SIEMENS_TYPE_ALIASES.get(siemens_type.lower())
            if alias is not None:
                type_prefix, prefilter_tokens = alias
                type_clause = ' AND '.join(f'"{t}"' for t in prefilter_tokens)
            else:
                type_prefix = siemens_type
                expr, _ = _quote_fts_tokens(siemens_type, 'AND')
                type_clause = expr or '("SW" OR "Hmi")'
        else:
            type_clause = '("SW" OR "Hmi")'

        # Try an FTS5 prefix prefilter first when name_filter is set (fast path
        # for prefix hits like "Conveyor" -> "ConveyorControl"), then fall back
        # to scanning the type-scoped XML candidates if middle-substring matches
        # (e.g. "Control" -> "ConveyorControl" or "насос" -> "HMI_насос") are needed.
        match_passes: list[tuple[str, int]] = []
        if name_filter:
            prefix_expr, _ = _quote_fts_tokens(name_filter, 'AND', prefix=True)
            if prefix_expr:
                match_passes.append((f'({type_clause}) AND ({prefix_expr})', max(limit * 8, 400)))
        match_passes.append((type_clause, max(limit * 40, 4000)))

        owner_conditions = []
        base_params: list[Any] = []
        if owners is not None:
            placeholders = ','.join('?' for _ in owners)
            owner_conditions.append(f"json_extract(o.object_key, '$[0]') IN ({placeholders})")
            base_params.extend(owners)
        base_conditions = ["UPPER(json_extract(o.payload, '$.kind')) = 'XML'", *owner_conditions]

        needle = name_filter.casefold() if name_filter else None
        type_prefix_cf = type_prefix.casefold() if type_prefix else None
        starter_type = bool(type_prefix_cf and (type_prefix_cf == 'starter' or type_prefix_cf.startswith('starter.')))
        items = []
        seen_keys: set[str] = set()
        scanned_candidates = 0

        path = within(catalog.root, manifest['relative_path'])
        with pack_index.acquire_index_reader(catalog, resolved_index_id):
            db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=10)
            try:
                flex_alias = (siemens_type or 'wincc_flex').casefold()
                flex_only = (type_prefix_cf or '').startswith('wincc_flex.')
                for match_expr, candidate_cap in (() if starter_type or flex_only else match_passes):
                    sql = (
                        "SELECT o.object_key, json_remove(o.payload, '$.text'), "
                        "json_extract(o.payload, '$.text') "
                        'FROM contents JOIN objects o USING(object_key) '
                        'WHERE contents MATCH ? AND ' + ' AND '.join(base_conditions) + ' '
                        'ORDER BY rank LIMIT ?'
                    )
                    candidates = db.execute(sql, [match_expr, *base_params, candidate_cap]).fetchall()
                    scanned_candidates += len(candidates)
                    for obj_key, meta_raw, xml_text in candidates:
                        if obj_key in seen_keys or not xml_text:
                            continue
                        seen_keys.add(obj_key)
                        summary = _extract_siemens_xml_summary(xml_text)
                        if not summary:
                            continue
                        actual_type = summary['siemens_type']
                        if type_prefix_cf and not actual_type.casefold().startswith(type_prefix_cf):
                            continue
                        if siemens_type and siemens_type.lower() == 'db' and 'db' not in actual_type.lower():
                            continue
                        if siemens_type and siemens_type.lower() == 'tags' and 'tag' not in actual_type.lower():
                            continue
                        if needle:
                            searchable = ' '.join(
                                str(summary.get(k) or '')
                                for k in ('siemens_name', 'siemens_number', 'logical_address', 'siemens_type')
                            ).casefold()
                            if needle not in searchable:
                                continue
                        meta = json.loads(meta_raw)
                        items.append({
                            'index_id': resolved_index_id,
                            'project_pack_id': meta.get('project_pack_id'),
                            'project_name': project_names.get(meta.get('project_pack_id')),
                            'version_id': meta.get('version_id'),
                            'object_id': meta.get('object_id'),
                            'raw_sha256': meta.get('raw_sha256'),
                            'source_status': meta.get('source_status'),
                            'dependency_status': meta.get('dependency_status'),
                            'text_length': len(xml_text),
                            **summary,
                        })
                        if len(items) >= limit:
                            break
                    if len(items) >= limit or not name_filter:
                        break
                if (starter_type or not siemens_type) and len(items) < limit:
                    starter_items, scanned = _find_starter_artifacts(
                        db, owner_conditions, base_params, type_prefix_cf or 'starter.', needle, limit - len(items))
                    scanned_candidates += scanned
                    items.extend(dict(item, index_id=resolved_index_id,
                                      project_name=project_names.get(item['project_pack_id']))
                                 for item in starter_items)
                if flex_alias in _FLEX_TYPES and len(items)<limit:
                    matches, scanned = _find_winccflex_artifacts(
                        db,owner_conditions,base_params,flex_alias,needle,limit-len(items))
                    scanned_candidates += scanned
                    items.extend(dict(item,index_id=resolved_index_id,project_name=project_names.get(item['project_pack_id']))
                                 for item in matches)
            finally:
                db.close()

        return {
            'index_id': resolved_index_id,
            'index_coverage': _index_coverage(manifest),
            'siemens_type_filter': siemens_type,
            'name_filter': name_filter,
            'scanned_candidates': scanned_candidates,
            'returned': len(items),
            'items': items,
        }

    def get_document_pages(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Extract verified PDFium embedded text for explicit 1-based page numbers."""
        revision_id = _optional_str(arguments.get('revision_id'), 'revision_id')
        if not revision_id:
            raise ValueError('INVALID_PARAM:revision_id is required')
        project_pack_id = _optional_str(arguments.get('project_pack_id'), 'project_pack_id')
        system_id = _optional_str(arguments.get('system_id'), 'system_id')
        if bool(project_pack_id) == bool(system_id):
            raise ValueError('INVALID_PARAM: pass exactly one of project_pack_id or system_id')

        raw_pages = arguments.get('pages')
        if not isinstance(raw_pages, list) or not (1 <= len(raw_pages) <= 10):
            raise ValueError('INVALID_PARAM:pages must be a list of 1 to 10 positive 1-based page numbers')
        zero_based: list[int] = []
        for page_num in raw_pages:
            if type(page_num) is not int or page_num < 1:
                raise ValueError('INVALID_PARAM:pages must contain positive integers (>= 1)')
            zero_based.append(page_num - 1)

        catalog, _ = self.resolver.get_catalog()
        revision, extracted = pack_index.verified_pdf_pages(
            catalog,
            revision_id,
            zero_based,
            project_pack_id=project_pack_id,
            system_id=system_id,
        )
        return {
            'document_id': revision['document_id'],
            'revision_id': revision['revision_id'],
            'source_name': revision.get('source_name'),
            'sha256': revision['sha256'],
            'page_count': revision.get('page_count'),
            'source_derivation': 'VERIFIED_PDFIUM_EMBEDDED_TEXT',
            'pages': [
                {
                    'page_number': row['page_number'],
                    'page_index': row['page_index'],
                    'char_count': len(row['text']),
                    'has_embedded_text': bool(row['text'].strip()),
                    'text': row['text'],
                }
                for row in extracted
            ],
        }

    def trace_signal(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Trace a signal across PDF, HW, PLC, HMI, and Drives using a verified index snapshot."""
        from coordinator.signal_trace import build_signal_graph_from_index

        query = _optional_str(arguments.get('query'), 'query')
        index_id = _optional_str(arguments.get('index_id'), 'index_id')
        system_id = _optional_str(arguments.get('system_id'), 'system_id')
        project_pack_id = _optional_str(arguments.get('project_pack_id'), 'project_pack_id')
        if system_id and project_pack_id:
            raise ValueError('INVALID_PARAM: pass at most one of system_id or project_pack_id')
        limit = arguments.get('limit', 40)
        if type(limit) is not int or not (1 <= limit <= 200):
            raise ValueError('INVALID_PARAM:limit must be an integer between 1 and 200')

        catalog, _ = self.resolver.get_catalog()
        manifest = self._resolve_index_manifest(catalog, index_id)
        with pack_index.acquire_index_reader(catalog, manifest['index_id']):
            graph = build_signal_graph_from_index(
                catalog,
                index_id=manifest['index_id'],
                system_id=system_id,
                project_pack_id=project_pack_id,
                snapshot_cache=self._signal_snapshot,
            )
        if not query:
            signals = graph.catalog_signals()
            return {
                'schema': 'factory-signal-directory-v1',
                'index_id': graph.index_id,
                'scope_label': graph.scope_label,
                'signal_count': len(signals),
                'signals': signals[:limit],
                'truncated': len(signals) > limit,
                'coverage_notes': graph.coverage_notes,
            }
        scope_key = _optional_str(arguments.get('scope_key'), 'scope_key') or ''
        result = graph.trace(query, scope_key=scope_key)
        result['truncated'] = any(len(result.get(k, [])) > limit for k in ('confirmed', 'name_matches', 'candidates'))
        if 'candidates' in result:
            result['candidates'] = result['candidates'][:limit]
        result['index_id'] = graph.index_id
        result['scope_label'] = graph.scope_label
        result['confirmed'] = result['confirmed'][:limit]
        result['name_matches'] = result['name_matches'][:limit]
        return result


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        'name': 'get_library_status',
        'description': (
            'Inspect the connected Factory Exporter engineering library (read-only): '
            'library ID, counts of projects/systems/documents/indexes, details of the '
            'currently active index snapshot (systems, projects, PDF documents, object '
            'kind breakdown, coverage status), and available index snapshots.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {},
            'additionalProperties': False,
        },
        'annotations': _READ_ONLY_ANNOTATIONS,
    },
    {
        'name': 'list_catalog',
        'description': (
            'Browse catalog metadata (systems, projects, project versions, PDF documents, '
            'or index snapshots) with optional name/owner filtering and pagination.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'entity': {
                    'type': 'string',
                    'enum': ['systems', 'projects', 'versions', 'documents', 'indexes'],
                    'description': 'Catalog entity collection to list.',
                },
                'project_pack_id': {
                    'type': 'string',
                    'description': 'Project pack UUID (required for entity="versions", optional filter for "documents").',
                },
                'system_id': {
                    'type': 'string',
                    'description': 'System UUID (optional filter for entity="projects" or "documents").',
                },
                'name_filter': {
                    'type': 'string',
                    'description': 'Case-insensitive substring filter on display name.',
                },
                'offset': {'type': 'integer', 'minimum': 0, 'default': 0},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200, 'default': 50},
            },
            'required': ['entity'],
            'additionalProperties': False,
        },
        'annotations': _READ_ONLY_ANNOTATIONS,
    },
    {
        'name': 'search_index',
        'description': (
            'Full-text FTS5 search over the verified active (or chosen) Factory Exporter '
            'index snapshot covering PLC blocks, tags, HMI screens/tags, hardware exports, '
            'SINAMICS STARTER CSV/JSON/XML artifacts, and indexed PDF schematic pages. '
            'For example, search DRIVE_PARAMS.csv, BICO_LINKS.csv, TOPOLOGY.json, or STARTER_SUMMARY.json. '
            'Returns ranked hits with [[highlighted]] '
            'context snippets, derived Siemens XML headers, and exact provenance.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'query': {
                    'type': 'string',
                    'description': 'Search terms (tag names, block names, alarm text, schematic labels, addresses).',
                },
                'match_mode': {
                    'type': 'string',
                    'enum': ['all', 'any'],
                    'default': 'all',
                    'description': '"all" requires all tokens (AND); "any" matches any token (OR).',
                },
                'prefix_match': {
                    'type': 'boolean',
                    'default': False,
                    'description': 'When true, match token prefixes (e.g. "Motor" matches "MotorStart").',
                },
                'index_id': {
                    'type': 'string',
                    'description': 'Optional index snapshot UUID; defaults to the currently active index.',
                },
                'project_pack_id': {
                    'type': 'string',
                    'description': 'Optional project pack UUID to restrict search scope.',
                },
                'system_id': {
                    'type': 'string',
                    'description': 'Optional system UUID to restrict search to that system (member projects + system PDFs).',
                },
                'kind': {
                    'type': 'string',
                    'description': 'Optional object kind filter, e.g. XML, CSV, PDF_TEXT, JSON, JSONL, AML, AWL, SCL.',
                },
                'offset': {'type': 'integer', 'minimum': 0, 'default': 0},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100, 'default': 20},
            },
            'required': ['query'],
            'additionalProperties': False,
        },
        'annotations': _READ_ONLY_ANNOTATIONS,
    },
    {
        'name': 'browse_index',
        'description': (
            'Browse objects inside a verified index snapshot or inspect per-project/system '
            'object counts (pass limit=0 for a fast metadata-only hierarchy overview). '
            'Includes SINAMICS STARTER CSV/JSON/XML, such as DRIVE_PARAMS.csv, BICO_LINKS.csv, '
            'TOPOLOGY.json, and STARTER_SUMMARY.json.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'index_id': {
                    'type': 'string',
                    'description': 'Optional index snapshot UUID; defaults to the active index.',
                },
                'project_pack_id': {
                    'type': 'string',
                    'description': 'Optional project pack UUID to browse.',
                },
                'system_id': {
                    'type': 'string',
                    'description': 'Optional system UUID for system-linked indexed documents.',
                },
                'query': {
                    'type': 'string',
                    'default': '',
                    'description': 'Optional FTS5 query filter.',
                },
                'offset': {'type': 'integer', 'minimum': 0, 'default': 0},
                'limit': {'type': 'integer', 'minimum': 0, 'maximum': 200, 'default': 50},
            },
            'additionalProperties': False,
        },
        'annotations': _READ_ONLY_ANNOTATIONS,
    },
    {
        'name': 'get_index_object',
        'description': (
            'Read the exact verified text of one indexed object (PLC XML, HMI XML, PDF page, '
            'hardware AML, Classic AWL/SCL, or JSONL manifest). Supports bounded character '
            'slicing (start_char/max_chars) or line-numbered substring grep with context.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'object_id': {
                    'type': 'string',
                    'description': 'Exact object_id returned by search_index, browse_index, or find_siemens_objects.',
                },
                'project_pack_id': {
                    'type': 'string',
                    'description': 'Owner project pack UUID (pass either project_pack_id or system_id).',
                },
                'system_id': {
                    'type': 'string',
                    'description': 'Owner system UUID for system-linked PDF objects.',
                },
                'version_id': {
                    'type': 'string',
                    'description': 'Exact export version UUID (pass either version_id or revision_id).',
                },
                'revision_id': {
                    'type': 'string',
                    'description': 'Exact PDF revision UUID (for PDF_TEXT objects).',
                },
                'index_id': {
                    'type': 'string',
                    'description': 'Optional index snapshot UUID; defaults to the active index.',
                },
                'start_char': {
                    'type': 'integer',
                    'minimum': 0,
                    'default': 0,
                    'description': 'Character offset for slice mode (ignored when grep is set).',
                },
                'max_chars': {
                    'type': 'integer',
                    'minimum': 100,
                    'maximum': 100000,
                    'default': 24000,
                    'description': 'Maximum characters to return.',
                },
                'grep': {
                    'type': 'string',
                    'description': 'Optional case-insensitive substring to locate inside this object with line numbers.',
                },
                'context_lines': {
                    'type': 'integer',
                    'minimum': 0,
                    'maximum': 30,
                    'default': 5,
                    'description': 'Surrounding lines to include around each grep match.',
                },
            },
            'required': ['object_id'],
            'additionalProperties': False,
        },
        'annotations': _READ_ONLY_ANNOTATIONS,
    },
    {
        'name': 'find_siemens_objects',
        'description': (
            'Locate Siemens TIA Openness XML objects in a verified index by type shorthand '
            '(blocks, fb, fc, ob, db, global_db, instance_db, tags, plc_tags, hmi_tags, '
            'screens, connections, or exact prefix like SW.Blocks.FB) and optional name filter. '
            'For SINAMICS STARTER CSV/JSON/XML, use starter or drives for all artifacts, '
            'drive_params for DRIVE_PARAMS.csv and ISymbol.xml, bico for BICO_LINKS.csv, '
            'or topology for TOPOLOGY.json and ISATopologyNavigate.xml. '
            'STARTER_SUMMARY.json describes the exported drive project. For WinCC flexible use wincc_flex, '
            'hmi_tags, screens, hmi_screens, connections, hmi_alarms, vbscripts or text_lists.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'siemens_type': {
                    'type': 'string',
                    'description': 'Type shorthand (e.g. fb, screens, starter, drives, drive_params, bico, topology) or a Siemens type prefix.',
                },
                'name_filter': {
                    'type': 'string',
                    'description': 'Optional case-insensitive substring in TIA Name, Number, or LogicalAddress, or STARTER member path or opening text.',
                },
                'index_id': {
                    'type': 'string',
                    'description': 'Optional index snapshot UUID; defaults to the active index.',
                },
                'project_pack_id': {'type': 'string'},
                'system_id': {'type': 'string'},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 200, 'default': 50},
            },
            'additionalProperties': False,
        },
        'annotations': _READ_ONLY_ANNOTATIONS,
    },
    {
        'name': 'get_document_pages',
        'description': (
            'Extract verified PDFium embedded text for explicit 1-based page numbers of a '
            'managed PDF document revision (strictly read-only, never runs OCR, verifies '
            'PDF SHA-256 and owner link).'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'revision_id': {
                    'type': 'string',
                    'description': 'Document revision UUID from list_catalog(entity="documents") or get_library_status.',
                },
                'pages': {
                    'type': 'array',
                    'items': {'type': 'integer', 'minimum': 1},
                    'minItems': 1,
                    'maxItems': 10,
                    'description': '1-based page numbers to extract (1 to 10 pages per call).',
                },
                'project_pack_id': {
                    'type': 'string',
                    'description': 'Linked project pack UUID (pass either project_pack_id or system_id).',
                },
                'system_id': {
                    'type': 'string',
                    'description': 'Linked system UUID (pass either project_pack_id or system_id).',
                },
            },
            'required': ['revision_id', 'pages'],
            'additionalProperties': False,
        },
        'annotations': _READ_ONLY_ANNOTATIONS,
    },
    {
        'name': 'trace_signal',
        'description': (
            'Cross-system read-only signal tracing across PDF schematics, hardware I/O, '
            'PLC symbols & logic blocks, HMI tags/screens/alarms/VBScripts, and SINAMICS '
            'STARTER drives over a verified Search Index snapshot. Separates CONFIRMED '
            'address/structural links from NAME_MATCH candidates. Omit query to list top '
            'multi-domain signals in the scope.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'scope_key': {
                    'type': 'string',
                    'description': 'Use a scope_key returned by candidates or signals to select exactly one source.',
                },
            'query': {
                    'type': 'string',
                    'description': 'Signal address (e.g. I0.0, Q1.0, DB10.DBW0, PQW256), symbol, HMI tag, drive parameter (p840, p1120), or EPLAN tag. Omit to list top cross-domain signals.',
                },
                'index_id': {
                    'type': 'string',
                    'description': 'Optional index snapshot UUID; defaults to the active snapshot.',
                },
                'system_id': {
                    'type': 'string',
                    'description': 'Optional System Pack UUID to scope tracing to one system.',
                },
                'project_pack_id': {
                    'type': 'string',
                    'description': 'Optional Project Pack UUID to scope tracing to one project.',
                },
                'limit': {
                    'type': 'integer',
                    'minimum': 1,
                    'maximum': 200,
                    'description': 'Maximum items per section (default 40).',
                },
            },
            'additionalProperties': False,
        },
        'annotations': _READ_ONLY_ANNOTATIONS,
    },
]


class McpStdioServer:
    """Minimal JSON-RPC 2.0 MCP server over binary UTF-8 stdio streams."""

    def __init__(self, service: FactoryExporterService) -> None:
        self.service = service
        self._handlers = {
            'get_library_status': service.get_library_status,
            'list_catalog': service.list_catalog,
            'search_index': service.search_index,
            'browse_index': service.browse_index,
            'get_index_object': service.get_index_object,
            'find_siemens_objects': service.find_siemens_objects,
            'get_document_pages': service.get_document_pages,
            'trace_signal': service.trace_signal,
        }

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request/notification and return a response or None."""
        if not isinstance(message, dict) or message.get('jsonrpc') != '2.0':
            return self._error(None, -32600, 'Invalid JSON-RPC 2.0 request')

        method = message.get('method')
        has_id = 'id' in message
        req_id = message.get('id')
        params = message.get('params')
        if params is None:
            params = {}

        if not isinstance(method, str):
            return self._error(req_id, -32600, 'Missing method') if has_id else None

        # Notifications carry no id and must never receive a JSON-RPC reply.
        if not has_id:
            return None

        if not isinstance(params, dict):
            return self._error(req_id, -32602, 'Params must be an object')

        if method == 'initialize':
            requested = params.get('protocolVersion')
            version = requested if requested in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
            return self._result(req_id, {
                'protocolVersion': version,
                'capabilities': {'tools': {'listChanged': False}},
                'serverInfo': {'name': SERVER_NAME, 'version': SERVER_VERSION},
                'instructions': SERVER_INSTRUCTIONS,
            })

        if method == 'ping':
            return self._result(req_id, {})

        if method == 'tools/list':
            return self._result(req_id, {'tools': TOOL_DEFINITIONS})

        if method == 'tools/call':
            return self._handle_tool_call(req_id, params)

        if method == 'resources/list':
            return self._result(req_id, {'resources': []})

        if method == 'prompts/list':
            return self._result(req_id, {'prompts': []})

        return self._error(req_id, -32601, f'Method not found: {method}')

    def _handle_tool_call(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get('name')
        arguments = params.get('arguments')
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or name not in self._handlers:
            return self._error(req_id, -32602, f'Unknown tool: {name}')
        if not isinstance(arguments, dict):
            return self._error(req_id, -32602, 'Tool arguments must be an object')

        try:
            payload = self._handlers[name](arguments)
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            return self._result(req_id, {
                'content': [{'type': 'text', 'text': text}],
                'isError': False,
            })
        except (CatalogError, NotFound, ValueError, FileNotFoundError, OSError) as error:
            err_payload = {
                'error': str(error),
                'error_type': type(error).__name__,
                'tool': name,
            }
            return self._result(req_id, {
                'content': [{'type': 'text', 'text': json.dumps(err_payload, ensure_ascii=False)}],
                'isError': True,
            })
        except Exception as error:
            sys.stderr.write(f'[{SERVER_NAME}] unexpected error in {name}: {error!r}\n')
            sys.stderr.flush()
            err_payload = {
                'error': f'INTERNAL_ERROR: {type(error).__name__}: {error}',
                'tool': name,
            }
            return self._result(req_id, {
                'content': [{'type': 'text', 'text': json.dumps(err_payload, ensure_ascii=False)}],
                'isError': True,
            })

    @staticmethod
    def _result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {'jsonrpc': '2.0', 'id': req_id, 'result': result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': code, 'message': message}}

    @staticmethod
    def _read_message(stream: BinaryIO) -> tuple[dict[str, Any] | None, str]:
        """Read one JSON-RPC message in either newline-delimited or Content-Length framing."""
        while True:
            raw_line = stream.readline()
            if not raw_line:
                return None, 'ndjson'
            stripped = raw_line.strip()
            if not stripped:
                continue
            if stripped.lower().startswith(b'content-length:'):
                # Support optional LSP-style Content-Length framing if a client uses it.
                length = int(stripped.split(b':', 1)[1].strip())
                while True:
                    header = stream.readline()
                    if not header or header in (b'\r\n', b'\n'):
                        break
                body = stream.read(length)
                return json.loads(body.decode('utf-8')), 'content-length'
            return json.loads(stripped.decode('utf-8')), 'ndjson'

    @staticmethod
    def _write_message(stream: BinaryIO, payload: dict[str, Any], framing: str) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if framing == 'content-length':
            header = f'Content-Length: {len(encoded)}\r\n\r\n'.encode('ascii')
            stream.write(header + encoded)
        else:
            stream.write(encoded + b'\n')
        stream.flush()

    def serve(self, stdin: BinaryIO, stdout: BinaryIO) -> int:
        """Serve JSON-RPC requests until EOF on stdin."""
        while True:
            try:
                message, framing = self._read_message(stdin)
            except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as error:
                self._write_message(stdout, self._error(None, -32700, f'Parse error: {error}'), 'ndjson')
                continue
            if message is None:
                return 0
            response = self.handle_message(message)
            if response is not None:
                self._write_message(stdout, response, framing)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the Factory Exporter read-only MCP stdio server."""
    parser = argparse.ArgumentParser(
        description='Factory Exporter read-only MCP stdio server'
    )
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument(
        '--library',
        type=Path,
        help='Path to an engineering library root containing .factory-exporter-library.json',
    )
    source_group.add_argument(
        '--workspace',
        type=Path,
        help='Path to a Factory Exporter workspace containing config/engineering_library.json',
    )
    parser.add_argument(
        '--check',
        action='store_true',
        help='Print resolved library and active index status as JSON and exit (no stdio loop)',
    )
    args = parser.parse_args(argv)

    resolver = LibraryResolver(library_path=args.library, workspace_path=args.workspace)
    service = FactoryExporterService(resolver)

    if args.check:
        try:
            status = service.get_library_status({})
        except Exception as error:
            sys.stderr.write(json.dumps({'error': str(error)}, ensure_ascii=False) + '\n')
            return 1
        sys.stdout.buffer.write(
            (json.dumps(status, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        )
        sys.stdout.buffer.flush()
        return 0

    server = McpStdioServer(service)
    return server.serve(sys.stdin.buffer, sys.stdout.buffer)


if __name__ == '__main__':
    raise SystemExit(main())
