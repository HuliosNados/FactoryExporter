"""Read-only cross-system signal tracing across PDF, Hardware, PLC, HMI, and Drives.

Resolves signal chains across STEP 7 Classic, TIA Portal, Siemens STARTER,
WinCC flexible 2008, and linked PDF schematics from either:
- a verified FTS5 Search Index snapshot (``build_signal_graph_from_index``), or
- directly from verified RAW versions and managed PDFs in the catalog
  (``build_signal_graph_from_catalog``),
  with optional workspace-local gzip cache keyed strictly by exact version and
  PDF revision SHA-256 fingerprints.

Honesty & provenance invariants:
- Strictly read-only on library, indexes, RAW files, and original Siemens projects.
- Explicit separation of ``CONFIRMED`` links (shared normalized Siemens address,
  explicit symbol/tag/screen/alarm/script/BICO/HW/STW/ZSW binding) versus
  ``NAME_MATCH`` candidates (name-only matches requiring engineer verification).
- Every returned hop carries exact provenance (``project_pack_id`` / ``system_id``,
  ``version_id`` / ``revision_id``, ``member`` / ``page_index``, ``line_no``,
  ``highlight``, ``raw_sha256``) for native jumps and line highlighting in the UI.
"""
from __future__ import annotations

from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import zlib
from typing import Any, Callable

from . import ai_pack, pack_index
from .files import within
from .pack_catalog import Catalog, CatalogError
from .pack_documents import Documents
# Keep the original API stable for Desktop, MCP and external Python consumers.
from .signal_graph import (
    SIGNAL_GROUP_LABELS, SIGNAL_GROUP_ORDER, SIGNAL_GROUPS, STAGE_LABELS,
    STAGE_ORDER, STAGES, TRACE_CACHE_VERSION, TRACE_SCHEMA, SignalGraph,
)
from .signal_parsing import (
    _is_recovery_or_monolith_awl, addr_variants, drive_param_base,
    normalize_drive_param, normalize_siemens_addr,
)

_MAX_DIRECT_MEMBER_BYTES = 16 * 1024 * 1024

_TIA_SIGNAL_NATIVE_TYPES = frozenset({
    'Siemens.Engineering.Hmi.Communication.Connection',
    'Siemens.Engineering.SW.Blocks.OB',
    'Siemens.Engineering.SW.Blocks.FB',
    'Siemens.Engineering.SW.Blocks.FC',
    'Siemens.Engineering.SW.Blocks.GlobalDB',
    'Siemens.Engineering.SW.Blocks.InstanceDB',
    'Siemens.Engineering.SW.Tags.PlcTagTable',
    'Siemens.Engineering.Hmi.Tag.TagTable',
    'Siemens.Engineering.Hmi.Screen.Screen',
    'Siemens.Engineering.Hmi.Screen.ScreenTemplate',
    'Siemens.Engineering.Hmi.Screen.ScreenSlidein',
    'Siemens.Engineering.Hmi.Screen.ScreenPopup',
    'Siemens.Engineering.Hmi.RuntimeScripting.VBScript',
})


def tia_owners(payload: bytes) -> dict[str, str]:
    """Use exported identities, never a display name as the CPU key."""
    owners = {}
    try:
        for line in payload.decode('utf-8-sig').splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            oid = row.get('object_id')
            owner = row.get('controller_or_hmi_id') or row.get('program_instance_id')
            if oid and owner:
                owners[oid] = ' / '.join(str(v) for v in (row.get('station_id'), owner) if v)
    except (ValueError, AttributeError):
        return {}
    return owners


def tia_owner(member, owners):
    return next((owners[k] for k in reversed(str(member).replace(chr(92), '/').split('/')) if k in owners), '')


def _tia_relevant_object_ids(catalog: Catalog, chosen: dict[str, Any], workspace: str | Path | None, resolve_payloads_fn: Callable[..., Any], owners) -> set[str] | None:
    """Read ``objects.jsonl`` (1 file!) to skip thousands of redundant TIA XMLs (e.g. individual Tag copies & TextLists)."""
    try:
        refs = list(resolve_payloads_fn(
            catalog, chosen, workspace,
            member_filter=lambda m: str(m or '').replace('\\', '/').endswith('/objects.jsonl') or str(m or '').replace('\\', '/') == 'objects.jsonl',
        ))
    except (TypeError, OSError, ValueError, CatalogError):
        return None
    if not refs:
        return None
    obj_path = Path(refs[0]['source'])
    if not obj_path.is_file():
        return None
    has_hmi_tables = False
    has_plc_tables = False
    by_type: list[tuple[str, str]] = []
    try:
        payload = obj_path.read_bytes()
        if refs[0].get('sha256') and hashlib.sha256(payload).hexdigest() != refs[0]['sha256']:
            return None
        owners.update(tia_owners(payload))
        for line in payload.decode('utf-8-sig', errors='ignore').splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            oid = str(obj.get('object_id') or '').strip()
            ntype = str(obj.get('native_type') or '').strip()
            if not oid or not ntype:
                continue
            if ntype == 'Siemens.Engineering.Hmi.Tag.TagTable':
                has_hmi_tables = True
            elif ntype == 'Siemens.Engineering.SW.Tags.PlcTagTable':
                has_plc_tables = True
            by_type.append((oid, ntype))
    except (OSError, ValueError):
        return None
    if not by_type:
        return None
    allowed: set[str] = set()
    for oid, ntype in by_type:
        if ntype in _TIA_SIGNAL_NATIVE_TYPES or ntype.startswith('Siemens.Engineering.Hmi.Alarm.'):
            allowed.add(oid)
        elif ntype == 'Siemens.Engineering.Hmi.Tag.Tag' and not has_hmi_tables:
            allowed.add(oid)
        elif ntype == 'Siemens.Engineering.SW.Tags.PlcTag' and not has_plc_tables:
            allowed.add(oid)
    return allowed


def _member_relevant_for_direct_trace(member: str, environment: str, tia_allowed_oids: set[str] | None = None) -> bool:
    """Fast path filter applied BEFORE OS stat/resolve syscalls."""
    norm = str(member or '').replace('\\', '/')
    fname = Path(norm).name.upper()
    suffix = Path(norm).suffix.lower()
    if environment == 'STEP7_CLASSIC' and fname in ('SYMBOL_TABLE.ASC', 'STEP7_PROGRAM_INSTANCES.CSV'):
        return True
    if environment == 'TIA_PORTAL' and fname == 'OBJECTS.JSONL':
        return True
    if suffix not in ('.xml', '.aml', '.csv', '.json', '.awl', '.stl', '.scl', '.db', '.udt', '.vbs'):
        return False
    if fname in ai_pack._NOISE_CSV_NAMES or fname in ai_pack._NOISE_TXT_NAMES:
        return False
    if fname in ('EVENTS.JSONL', 'RAW_AUDIT.JSON', 'RECEIPT.JSON', 'WATCHDOG_CLEANUP.JSON', 'OBJECTS.JSONL', 'CROSS_REFERENCE_DERIVED.CSV'):
        return False
    if environment == 'STEP7_CLASSIC':
        if suffix in ('.awl', '.stl', '.scl', '.db', '.udt') and _is_recovery_or_monolith_awl(norm):
            return False
        if suffix == '.csv' and fname not in ('SYMBOLS.CSV', 'PROGRAM_STRUCTURE.CSV'):
            return False
        if suffix == '.json' and fname != 'STEP7_HARDWARE_NETWORK.JSON':
            return False
    elif environment == 'STARTER':
        return fname in ('STARTER_SUMMARY.JSON', 'DRIVE_PARAMS.CSV', 'BICO_LINKS.CSV', 'TOPOLOGY.JSON')
    elif environment == 'TIA_PORTAL':
        if suffix == '.aml':
            return True
        if suffix != '.xml':
            return False
        if tia_allowed_oids is not None:
            # Match o_<hash> folder name against objects.jsonl signal-bearing object IDs!
            parts = norm.split('/')
            oid_seg = next((p for p in reversed(parts[:-1]) if p.startswith('o_')), '')
            if oid_seg:
                return oid_seg in tia_allowed_oids
        low = norm.casefold()
        if '/graphics/' in low or '/cycles/' in low or 'imagestream' in low:
            return False
    return True


def _decode_bytes(data: bytes) -> str | None:
    if not data:
        return None
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        try:
            return data.decode('utf-16')
        except UnicodeDecodeError:
            return None
    for enc in ('utf-8-sig', 'cp1251', 'latin-1'):
        try:
            text = data.decode(enc)
            if '\x00' not in text:
                return text
        except UnicodeDecodeError:
            continue
    return None


def _resolve_target_scope(
    catalog: Catalog,
    *,
    system_id: str | None = None,
    project_pack_id: str | None = None,
) -> tuple[str, list[dict[str, Any]], list[tuple[str, str]]]:
    if system_id:
        system = catalog.get_system(system_id)
        projects = []
        for pid in system.get('member_project_pack_ids') or ():
            try:
                projects.append(catalog.get_project(pid))
            except CatalogError:
                continue
        owners: list[tuple[str, str]] = [('system', system_id)]
        owners.extend(('project', p['project_pack_id']) for p in projects)
        return system['display_name'], projects, owners
    if project_pack_id:
        proj = catalog.get_project(project_pack_id)
        return proj['display_name'], [proj], [('project', project_pack_id)]
    projects = catalog.list_projects()
    owners = [('system', s['system_id']) for s in catalog.list_systems()]
    owners.extend(('project', p['project_pack_id']) for p in projects)
    return 'Библиотека', projects, owners


def _indexed_pdf_pages_for_revisions(catalog: Catalog, wanted_revisions: set[str]) -> dict[str, list[dict[str, Any]]]:
    """Reuse already-extracted verified PDF_TEXT from the active Search Index if present (avoid repeated extraction)."""
    if not wanted_revisions:
        return {}
    try:
        active = pack_index.get_active_index(catalog)
        if not active:
            return {}
        pack_index.verify_index(catalog, active['index_id'])
        index_path = within(catalog.root, active['relative_path'])
        if not index_path.is_file():
            return {}
        found: dict[str, list[dict[str, Any]]] = defaultdict(list)
        db = sqlite3.connect(index_path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=5)
        try:
            for (payload_raw,) in db.execute("SELECT payload FROM objects WHERE kind='PDF_TEXT'"):
                meta = json.loads(payload_raw)
                rev_id = meta.get('revision_id') or ''
                if rev_id in wanted_revisions and meta.get('source_status') in (None, 'AVAILABLE'):
                    prov = meta.get('provenance') or {}
                    found[rev_id].append(dict(
                        page_index=int(prov.get('page_index') or 0),
                        text=meta.get('text') or '',
                    ))
        finally:
            db.close()
        return dict(found)
    except (CatalogError, OSError, sqlite3.Error, ValueError):
        return {}


def build_signal_graph_from_index(
    catalog: Catalog,
    index_id: str | None = None,
    *,
    system_id: str | None = None,
    project_pack_id: str | None = None,
    snapshot_cache: dict | None = None,
) -> SignalGraph:
    """Build a verified ``SignalGraph`` directly from an immutable FTS5 Search Index snapshot."""
    if not isinstance(catalog, Catalog):
        catalog = Catalog(catalog)
    manifest = pack_index.get_index(catalog, index_id) if index_id else pack_index.get_active_index(catalog)
    if manifest is None:
        raise CatalogError('SIGNAL_TRACE_NO_ACTIVE_INDEX')
    pack_index.verify_index(catalog, manifest['index_id'])

    scope_label, projects, _ = _resolve_target_scope(
        catalog, system_id=system_id, project_pack_id=project_pack_id,
    )
    # One verified snapshot per MCP service. Membership and labels can
    # change independently of the index, so include them in the lookup key.
    cache_key = (str(catalog.root), catalog.library_id, json.dumps(manifest, sort_keys=True),
                 system_id, project_pack_id, scope_label,
                 tuple((p['project_pack_id'], p['display_name'], p['environment']) for p in projects))
    if snapshot_cache is not None:
        previous = snapshot_cache.get(cache_key)
        if previous is not None:
            return previous
    allowed_pids = {p['project_pack_id'] for p in projects} if (system_id or project_pack_id) else None
    allowed_sids = {system_id} if system_id else None

    graph = SignalGraph(scope_label=scope_label, source_mode='index', index_id=manifest['index_id'])
    graph._library_wide = not (system_id or project_pack_id)
    for p in projects:
        graph.register_project(p['project_pack_id'], p['display_name'], p['environment'])

    docs = Documents(catalog)
    doc_names = {d['document_id']: d['display_name'] for d in docs.list_documents()}

    index_path = within(catalog.root, manifest['relative_path'])
    db = sqlite3.connect(index_path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=10)
    try:
        unavailable = 0
        for (payload_raw,) in db.execute('SELECT payload FROM objects'):
            meta = json.loads(payload_raw)
            if meta.get('source_status') not in (None, 'AVAILABLE'):
                if (allowed_pids is None or meta.get('project_pack_id') in allowed_pids
                        or (allowed_sids and meta.get('system_id') in allowed_sids)):
                    unavailable += 1
                continue
            content = meta.get('text') or ''
            pid = meta.get('project_pack_id')
            sid = meta.get('system_id')
            kind = str(meta.get('kind') or '').upper()
            prov = meta.get('provenance') or {}

            if kind == 'PDF_TEXT':
                if allowed_pids is not None:
                    if sid and (allowed_sids is None or sid not in allowed_sids):
                        continue
                    if pid and pid not in allowed_pids:
                        continue
                rev_id = meta.get('revision_id') or ''
                doc_id = prov.get('document_id') or ''
                pidx = int(prov.get('page_index') or 0)
                dname = doc_names.get(doc_id) or prov.get('source_name') or meta.get('name') or 'PDF'
                graph.add_pdf_page(
                    document_id=doc_id,
                    revision_id=rev_id,
                    display_name=dname,
                    page_index=pidx,
                    text=content,
                    raw_sha256=meta.get('raw_sha256') or '',
                    project_pack_id=pid,
                    system_id=sid,
                )
                continue

            if allowed_pids is not None and pid not in allowed_pids:
                continue
            proj = graph.projects.get(pid or '')
            env = proj['environment'] if proj else ''
            member = prov.get('member') or prov.get('relative_path') or meta.get('object_id') or ''
            graph.ingest_member(
                project_pack_id=pid or '',
                version_id=meta.get('version_id') or '',
                environment=env,
                member=member,
                text=content,
                raw_sha256=meta.get('raw_sha256') or '',
                object_id=meta.get('object_id') or member,
                controller=prov.get('signal_owner') or '',
                relative_member=prov.get('relative_path') or '',
            )

    finally:
        db.close()
    if unavailable:
        graph.coverage_notes.append(f'Недоступно объектов индекса: {unavailable}')
    graph.finalize()
    if snapshot_cache is not None:
        snapshot_cache.clear()
        snapshot_cache[cache_key] = graph
    return graph



def _scope_fingerprint(
    catalog: Catalog,
    scope_kind: str,
    scope_id: str,
    projects: list[dict[str, Any]],
    doc_owners: list[tuple[str, str]],
    version_pin: tuple[str, str] | dict[str, str] | None = None,
) -> tuple[str, list[tuple[dict[str, Any], dict[str, Any] | None]], list[tuple[str, str, dict[str, Any], dict[str, Any]]]]:
    """Compute a deterministic SHA-256 cache fingerprint over exact version & PDF revision pins."""
    chosen_versions: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    version_pins: list[tuple[str, str, str]] = []
    pins = version_pin if isinstance(version_pin, dict) else dict([version_pin] if version_pin else [])
    if set(pins).difference(p['project_pack_id'] for p in projects):
        raise ValueError('SIGNAL_TRACE_PROJECT_OUTSIDE_SCOPE')
    for proj in projects:
        versions = catalog.list_versions(proj['project_pack_id'])
        chosen = next((v for v in versions if v.get('is_primary')), versions[0]) if versions else None
        wanted = pins.get(proj['project_pack_id'])
        if wanted is not None:
            chosen = next((v for v in versions if v['version_id'] == wanted), None)
            if chosen is None:
                raise ValueError('SIGNAL_TRACE_RAW_VERSION_UNAVAILABLE')
        chosen_versions.append((proj, chosen))
        if chosen:
            version_pins.append((proj['project_pack_id'], chosen['version_id'], chosen['receipt_sha256']))

    docs = Documents(catalog)
    doc_revs: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    seen_revs: set[tuple[str, str | None, str | None]] = set()
    doc_pins: list[tuple[str, str, str, str]] = []
    for owner_kind, owner_id in doc_owners:
        try:
            doc_list = docs.list_documents(system_id=owner_id) if owner_kind == 'system' else docs.list_documents(project_id=owner_id)
        except CatalogError:
            continue
        for doc in doc_list:
            revs = docs.list_revisions(doc['document_id'])
            if not revs:
                continue
            rev = next((r for r in revs if r['revision_id'] == doc.get('primary_revision_id')), revs[-1])
            rkey = (rev['revision_id'], owner_id if owner_kind == 'project' else None, owner_id if owner_kind == 'system' else None)
            if rkey in seen_revs:
                continue
            seen_revs.add(rkey)
            doc_revs.append((owner_kind, owner_id, doc, rev))
            doc_pins.append((owner_kind, owner_id, rev['revision_id'], rev['sha256']))

    fp_payload = json.dumps(
        dict(
            v=TRACE_CACHE_VERSION,
            lib=catalog.library_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            versions=sorted(version_pins),
            projects=sorted((p['project_pack_id'], p['display_name']) for p in projects),
            docs=sorted(doc_pins),
        ),
        sort_keys=True,
    ).encode('utf-8')
    return hashlib.sha256(fp_payload).hexdigest(), chosen_versions, doc_revs


def build_signal_graph_from_catalog(
    catalog: Catalog,
    workspace: str | Path | None = None,
    *,
    system_id: str | None = None,
    project_pack_id: str | None = None,
    resolve_payloads_fn: Callable[..., Any] | None = None,
    cancel: Callable[[], bool] | None = None,
    use_cache: bool = True,
    version_pin: tuple[str, str] | dict[str, str] | None = None,
    refresh: bool = False,
) -> SignalGraph:
    """Build (or load from verified workspace cache) a ``SignalGraph`` for saved RAW + PDFs."""
    if not isinstance(catalog, Catalog):
        catalog = Catalog(catalog)
    scope_label, projects, doc_owners = _resolve_target_scope(
        catalog, system_id=system_id, project_pack_id=project_pack_id,
    )
    scope_kind = 'system' if system_id else ('project' if project_pack_id else 'library')
    scope_id = system_id or project_pack_id or ''

    fingerprint, chosen_versions, doc_revs = _scope_fingerprint(catalog, scope_kind, scope_id, projects, doc_owners, version_pin)
    cache_file: Path | None = None
    if use_cache and workspace:
        cache_dir = Path(workspace) / 'state/cache/signal_trace'
        cache_file = cache_dir / f'{fingerprint[:32]}.json.gz'
        if refresh and cache_file.is_file():
            # A failed forced rebuild must not resurrect the previous snapshot.
            try:
                cache_file.unlink()
            except OSError:
                pass
        if not refresh and cache_file.is_file():
            try:
                with gzip.open(cache_file, 'rt', encoding='utf-8') as stream:
                    data = json.load(stream)
                if data.get('fingerprint') == fingerprint:
                    cached = SignalGraph.from_cache_dict(data)
                    cached.scope_label = scope_label
                    return cached
            except (OSError, EOFError, zlib.error, ValueError, KeyError, TypeError, AttributeError):
                pass

    graph = SignalGraph(scope_label=scope_label, source_mode='catalog')
    graph._library_wide = scope_kind == 'library'
    if resolve_payloads_fn is None:
        try:
            from factory_desktop.services.pack_payloads import resolve_payloads as _rp
            resolve_payloads_fn = _rp
        except ImportError:
            resolve_payloads_fn = None

    for proj, chosen in chosen_versions:
        if cancel and cancel():
            raise InterruptedError('SIGNAL_TRACE_CANCELLED')
        pid = proj['project_pack_id']
        if chosen is None:
            graph.register_project(pid, proj['display_name'], proj['environment'])
            graph.coverage_notes.append(f"В проекте «{proj['display_name']}» нет сохранённых версий RAW.")
            continue
        graph.register_project(pid, proj['display_name'], proj['environment'], version_id=chosen['version_id'])
        graph.projects[pid]['exported_at'] = chosen.get('exported_at', '')
        if chosen.get('completeness') == 'PARTIAL':
            graph.coverage_notes.append(f"Версия RAW проекта «{proj['display_name']}» имеет статус «Частичная».")
        if resolve_payloads_fn is None:
            graph.coverage_notes.append(f"{proj['display_name']}: RAW недоступен")
            continue

        env = proj['environment']
        owners = {}
        tia_allowed_oids = _tia_relevant_object_ids(catalog, chosen, workspace, resolve_payloads_fn, owners) if env == 'TIA_PORTAL' else None
        try:
            # Pass member_filter so resolve_payloads skips irrelevant files BEFORE OS resolve/stat syscalls!
            try:
                refs = resolve_payloads_fn(
                    catalog, chosen, workspace,
                    member_filter=lambda m, _env=env, _oids=tia_allowed_oids: _member_relevant_for_direct_trace(m, _env, _oids),
                )
            except TypeError:
                refs = resolve_payloads_fn(catalog, chosen, workspace)
        except (OSError, ValueError, CatalogError) as err:
            graph.coverage_notes.append(f"Не удалось прочитать RAW «{proj['display_name']}»: {err}")
            continue

        skipped = []
        total = 0
        def checked_refs():
            # The payload resolver is a generator: validation runs on iteration.
            try:
                yield from refs
            except InterruptedError:
                raise
            except (OSError, ValueError, CatalogError) as err:
                graph.coverage_notes.append(f"Не удалось прочитать RAW «{proj['display_name']}»: {err}")

        for ref in checked_refs():
            if cancel and cancel():
                raise InterruptedError('SIGNAL_TRACE_CANCELLED')
            member = ref.get('original_member') or ref.get('relative_path') or ref.get('path') or ''
            if not _member_relevant_for_direct_trace(member, env, tia_allowed_oids):
                continue
            total += 1
            src = Path(ref['source'])
            try:
                if src.stat().st_size > _MAX_DIRECT_MEMBER_BYTES:
                    skipped.append(f'{member} (>16 MiB)')
                    continue
                payload = src.read_bytes()
                if ref.get('sha256') and hashlib.sha256(payload).hexdigest() != ref['sha256']:
                    skipped.append(f'{member} (SHA-256)')
                    continue
                text = _decode_bytes(payload)
            except OSError:
                skipped.append(member)
                continue
            if not text:
                continue
            graph.ingest_member(
                project_pack_id=pid,
                version_id=chosen['version_id'],
                environment=env,
                member=member,
                text=text,
                raw_sha256=ref.get('sha256') or '',
                object_id=member,
                controller=tia_owner(member, owners),
                relative_member=ref.get('relative_path') or '',
            )

        graph.projects[pid].update(files=total, skipped=len(skipped))
        if skipped:
            graph.coverage_notes.append(f"{proj['display_name']}: пропущено файлов RAW: {len(skipped)} · {skipped[0]}")

    # Read linked PDF schematics (reusing active Search Index PDF_TEXT when available to skip slow PDFium!).
    wanted_revs = {rev['revision_id'] for _, _, _, rev in doc_revs}
    indexed_pdfs = _indexed_pdf_pages_for_revisions(catalog, wanted_revs)
    for owner_kind, owner_id, doc, rev in doc_revs:
        if cancel and cancel():
            raise InterruptedError('SIGNAL_TRACE_CANCELLED')
        rev_id = rev['revision_id']
        coverage = dict(name=doc['display_name'], pages=rev.get('page_count') or 0, text=0)
        graph.pdf_coverage.append(coverage)
        pages = indexed_pdfs.get(rev_id)
        if pages and rev.get('page_count') and {p['page_index'] for p in pages} != set(range(rev['page_count'])):
            pages = None
        if pages is None:
            try:
                _, pages = pack_index.verified_pdf_pages(
                    catalog,
                    rev_id,
                    project_pack_id=owner_id if owner_kind == 'project' else None,
                    system_id=owner_id if owner_kind == 'system' else None,
                )
            except (CatalogError, OSError, ValueError):
                graph.coverage_notes.append(f"PDF: {doc['display_name']} — не удалось прочитать")
                continue
        for page in pages:
            coverage['pages'] = max(coverage['pages'], page['page_index'] + 1)
            coverage['text'] += int(bool((page.get('text') or '').strip()))
            graph.add_pdf_page(
                document_id=doc['document_id'],
                revision_id=rev_id,
                display_name=doc['display_name'],
                page_index=page['page_index'],
                text=page.get('text') or '',
                raw_sha256=rev['sha256'],
                project_pack_id=owner_id if owner_kind == 'project' else None,
                system_id=owner_id if owner_kind == 'system' else None,
            )

    graph.finalize()
    # Do not persist a transient read failure as a successful snapshot.
    if cancel and cancel():
        raise InterruptedError('SIGNAL_TRACE_CANCELLED')
    if cache_file is not None and not graph.coverage_notes:
        tmp_file = None
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=cache_dir, suffix='.tmp', delete=False) as tmp:
                tmp_file = Path(tmp.name)
            with gzip.open(tmp_file, 'wt', encoding='utf-8', compresslevel=4) as stream:
                json.dump(dict(graph.to_cache_dict(), fingerprint=fingerprint), stream, ensure_ascii=False)
            tmp_file.replace(cache_file)
        except OSError:
            pass
        finally:
            if tmp_file is not None:
                try:
                    tmp_file.unlink(missing_ok=True)
                except OSError:
                    pass
    return graph
