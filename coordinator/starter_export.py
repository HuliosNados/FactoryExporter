"""Isolated-copy Siemens STARTER Hybrid+ exporter, XML/COM parser and audit.

Because ``Simotion.Application``'s ``Device.Export()`` saves the opened project
before writing XML files, this module ALWAYS copies the source ``.s7p``
container into an isolated workspace directory, verifies SHA-256 manifests of
the original container before and after execution, runs the 32-bit x86 worker
only against the temporary copy, parses the exported XML + COM enrichment into
normalized CSV/JSON artifacts, and deletes the temporary copy.
"""
import csv
import ctypes
import io
import os
import re
import shutil
import stat
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from .adapters.base import StopRequested
from .classic_project_kind import inspect_classic_project
from .contracts import STARTER_PROJECT_PROFILE, STARTER_PROJECT_SELECTION, uid, validate_request
from .files import (
    atomic_json,
    digest,
    no_links,
    publish_bytes,
    read_json,
    relative_posix,
    shared_read,
    source_path,
    validate_source_workspace,
    within,
)
from .native_context import source_manifest_pin
from .settings import STARTER_EXPORT_MAX_BYTES, STARTER_EXPORT_MIN_BYTES, load_settings
from .starter_catalog import (
    bico_values_equivalent,
    enrich_param_description,
    format_enum_value,
    is_readonly_param,
    is_trivial_bico_target,
    parse_starter_device_xml_metadata,
    starter_parse_completeness,
)
from .starter_readiness import (
    PACKAGE_ROOT,
    registered_starter_dcom_server,
    starter_bridge_pin,
    starter_cleanup_processes,
    starter_processes,
    validate_starter_environment,
)

STARTER_RESULT_SCHEMA = 'factory-starter-result-v1'
STARTER_SUMMARY_SCHEMA = 'factory-starter-summary-v1'
STARTER_STATUS_SCHEMA = 'factory-starter-export-status-v1'
STARTER_TOPOLOGY_SCHEMA = 'factory-starter-topology-v1'

# Skipped is the total of corrupt and unsupported XML. Expected is nullable:
# an older or incomplete worker inventory may lack counts for some devices.
_XML_FILE_COUNTS = ('xml_files_found', 'xml_files_parsed', 'xml_files_skipped',
                    'xml_files_corrupt', 'xml_files_unsupported')
_COVERAGE_FIELDS = ('files_integrity', 'devices_completeness', 'parse_completeness',
                    'xml_files_expected', *_XML_FILE_COUNTS, 'parse_errors',
                    'remaining', 'outcome')

# Curated SINAMICS passport parameters always probed via COM for human-readable
# ActValue, EnumValueText (including MLFB order numbers for power units/motors/
# encoders), Dimension and Comment regardless of firmware defaults.
PASSPORT_PARAMETERS = (
    2, 18, 97, 100, 107, 108,
    200, 201, 206, 207, 208, 209,
    300, 301, 304, 305, 307, 308, 310, 311, 320, 335,
    400, 404, 408, 601, 640,
    918, 922, 964,
    1080, 1082, 1120, 1121, 1135, 1215, 1300,
    1520, 1521, 2050, 2051, 2061, 9501, 9601, 9798,
)

_PARAM_NAME_RE = re.compile(r'(?:^|[^A-Za-z0-9])([prPR])(\d+)(?:\[(\d+)\])?')
_MLFB_RE = re.compile(
    r'(?<![0-9A-Za-z])(6SL3|6SE6|6SE7|6RA8|6AU1|6FX\d)[\s_-]*([0-9A-Z]{3})[-_]([0-9A-Z]{5})[-_]([0-9A-Z]{4})(?![0-9A-Za-z])',
    re.I,
)
_BICO_DECODED_RE = re.compile(r'^\s*\d+\s*:\s*\d+')


def _drive_name_casefold_table():
    """Provide PowerShell the Unicode folds that differ from the input character."""
    return {
        f'{code:x}': folded
        for code in range(128, 0x110000)
        if (folded := chr(code).casefold()) != chr(code)
    }


def starter_container_manifest(descriptor):
    """Build a read-only SHA-256 tree manifest for a STARTER ``.s7p`` container."""
    from .native_execution import helpers

    core = helpers()[0]
    path = no_links(Path(descriptor))
    if path.suffix.lower() != '.s7p' or not path.is_file():
        raise ValueError('STARTER_S7P_REQUIRED')
    manifest = core.tree_manifest(path.parent, do_hash=True)
    if not manifest.get('complete'):
        raise ValueError('STARTER_CONTAINER_INCOMPLETE')
    return manifest, source_manifest_pin(manifest)


def starter_request(project, workspace, destination):
    """Build a validated ``factory-job-request-v3`` for a STARTER ``.s7p`` export.

    Preserves the exact ``identity`` and ``source.path`` used by sibling STEP 7
    Classic jobs so Stage 3 can automatically link PLC + STARTER packs produced
    from the same ``.s7p`` container into one ``System Pack``.
    """
    path = source_path(project['path'])
    if path.suffix.lower() != '.s7p' or not path.is_file():
        raise ValueError('STARTER_S7P_REQUIRED')
    if not destination:
        raise ValueError('Выберите папку выгрузки')

    kind_info = inspect_classic_project(path)
    if not kind_info.get('has_starter'):
        raise ValueError('STARTER_DATABASE_NOT_FOUND')

    expected_sha = project.get('source_hash') or digest(path)
    if digest(path) != expected_sha:
        raise ValueError('STARTER_SOURCE_CHANGED')
    _, manifest_pin = starter_container_manifest(path)

    metadata = project.get('metadata') or {}
    local = metadata.get('identity_scope') == 'PROJECT_ONLY' and not project.get('asset_uuid')
    if local:
        project_uuid = project.get('project_uuid')
        if not project_uuid:
            from .source_identity import project_uuid as registered_project_uuid
            project_uuid = registered_project_uuid(workspace, path)
        identity = {'scope': 'PROJECT_ONLY', 'project_uuid': project_uuid}
        descriptor_id = 'local_' + project_uuid
    else:
        identity = {
            'asset_uuid': project['asset_uuid'],
            'reviewed': str(project.get('identity_status', '')).upper() in (
                'REVIEWED', 'REVIEWED_BINDING', 'VERIFIED_REVIEWED_BINDING',
            ),
            'authoritative': metadata.get('authoritative') is True,
        }
        descriptor_id = project.get('descriptor_id') or project['id']

    display_name = str(project.get('name') or path.stem)[:512]
    doc = {
        'schema': 'factory-job-request-v3',
        'request_id': str(uuid.uuid4()),
        'operation': 'create',
        'execution_kind': 'NATIVE',
        'profile': STARTER_PROJECT_PROFILE,
        'source': {
            'descriptor_id': descriptor_id,
            'path': str(path),
            'expected_sha256': expected_sha,
            'container_manifest_sha256': manifest_pin,
            'format': 'STARTER',
            'exact_version': 'STARTER',
            'display_name': display_name,
        },
        'identity': identity,
        'selection': [dict(STARTER_PROJECT_SELECTION)],
        'delivery': {'destination': str(Path(destination).absolute())},
        'checkpoint': None,
    }
    return validate_request(doc)


def _strip_ns(tag):
    """Strip XML namespace URI prefix from an ElementTree tag name."""
    return tag.rsplit('}', 1)[-1] if '}' in tag else tag


def _read_xml_root(path):
    """Return a parsed XML root or raise a read, size or XML decoding error."""
    limit = 64 * 1024 * 1024
    with shared_read(no_links(path)) as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f'XML exceeds the {limit}-byte parser limit')
    return ET.fromstring(raw)


def _parse_topology_xml(root, device_name):
    """Extract SINAMICS components and MLFB order numbers from a validated XML tree."""
    components = []
    seen = set()

    for elem in root.iter():
        attrs = elem.attrib or {}
        text_blobs = [*(str(v) for v in attrs.values()), (elem.text or '').strip()]
        mlfb = ''
        for blob in text_blobs:
            if not blob:
                continue
            match = _MLFB_RE.search(blob)
            if match:
                prefix, g1, g2, g3 = match.groups()
                tail = ''.join(ch if ch.lower() == 'x' else ch.upper() for ch in g3)
                mlfb = f'{prefix.upper()} {g1.upper()}-{g2.upper()}-{tail}'
                break
        comp_name = (
            attrs.get('Name')
            or attrs.get('ComponentName')
            or attrs.get('ObjectName')
            or attrs.get('DO_Name')
            or ''
        ).strip()
        comp_type = (
            attrs.get('Type')
            or attrs.get('TypeName')
            or attrs.get('ComponentType')
            or _strip_ns(elem.tag)
        ).strip()
        if not (mlfb or (comp_name and comp_type.lower() in ('component', 'driveobject', 'object', 'device', 'node'))):
            continue
        key = (device_name.casefold(), comp_name.casefold(), mlfb.casefold())
        if key in seen:
            continue
        seen.add(key)
        components.append({
            'device': device_name,
            'name': comp_name or mlfb,
            'component_type': comp_type,
            'order_number': mlfb,
        })
    return components


def _extract_param_identity(attrs):
    """Extract ``(prefix, param_number, param_index, display_name)`` from XML attributes."""
    sym_name = (attrs.get('Name') or attrs.get('SymName') or attrs.get('Parameter') or '').strip()
    num_raw = (attrs.get('Number') or attrs.get('ParamNumber') or '').strip()
    idx_raw = (attrs.get('Index') or attrs.get('SubIndex') or '').strip()

    prefix = ''
    param_num = None
    param_idx = 0
    if sym_name:
        match = _PARAM_NAME_RE.search(sym_name)
        if match:
            prefix = match.group(1).lower()
            param_num = int(match.group(2))
            if match.group(3):
                param_idx = int(match.group(3))
    if param_num is None and num_raw.isdigit():
        param_num = int(num_raw)
    if idx_raw.isdigit():
        param_idx = int(idx_raw)
    if param_num is None:
        return None
    if not prefix:
        prefix = 'p'
    label = f'{prefix}{param_num}' if param_idx == 0 else f'{prefix}{param_num}[{param_idx}]'
    return prefix, param_num, param_idx, label, sym_name


def _xml_drive_identity(elem):
    """Read owner attributes or the identity of a DriveObject XML element."""
    attrs = {_strip_ns(key).casefold(): value.strip() for key, value in elem.attrib.items()}
    name = attrs.get('driveobject', '')
    drive_id = attrs.get('driveid') or attrs.get('driveobjectid') or ''
    if _strip_ns(elem.tag).casefold() == 'driveobject':
        name = name or attrs.get('name', '')
        drive_id = drive_id or attrs.get('id', '')
    return name, drive_id


def _iter_xml_symbols(root):
    """Yield normalized parameter tuples from either nested or flat STARTER XML.

    Real Siemens STARTER ``ISymbol.xml`` represents each scalar or indexed
    parameter as a ``<Symbol Name="p840[0]">`` element containing child
    ``<Value Type="VT_UI4" Value="..."/>`` and nested
    ``<ESSymbolDescr ...><VarInitDefVal Type="..." Value="..."/></ESSymbolDescr>``.
    Flat attribute-only elements are also supported. Yield each parameter's
    attributes and its closest explicit (DriveObject, DriveId) XML scope.
    """
    pending = [(root, ('', ''))]
    while pending:
        elem, inherited = pending.pop()
        local_owner = _xml_drive_identity(elem)
        owner = local_owner if any(local_owner) else inherited
        pending.extend((child, owner) for child in reversed(elem))
        tag = _strip_ns(elem.tag)
        attrs = elem.attrib or {}
        if tag == 'Symbol':
            val_elem = None
            descr_elem = None
            def_elem = None
            for child in elem:
                ctag = _strip_ns(child.tag)
                if ctag == 'Value':
                    val_elem = child
                elif ctag == 'ESSymbolDescr':
                    descr_elem = child
                    for grand in child:
                        if _strip_ns(grand.tag) == 'VarInitDefVal':
                            def_elem = grand
                            break
                elif ctag == 'VarInitDefVal':
                    def_elem = child
            if val_elem is not None or def_elem is not None:
                merged = dict(attrs)
                if descr_elem is not None and descr_elem.attrib:
                    for key, value in descr_elem.attrib.items():
                        merged.setdefault(key, value)
                    descr_owner = _xml_drive_identity(descr_elem)
                    if not any(local_owner) and any(descr_owner):
                        owner = descr_owner
                if val_elem is not None:
                    merged['Value'] = val_elem.attrib.get('Value', '')
                    merged['VarType'] = val_elem.attrib.get('Type', merged.get('VarType', ''))
                if def_elem is not None:
                    merged['VarInitDefVal'] = def_elem.attrib.get('Value', '')
                    merged.setdefault('VarType', def_elem.attrib.get('Type', ''))
                yield merged, owner
                continue
        if attrs and ('Value' in attrs or 'VarInitDefVal' in attrs) and tag not in ('Value', 'VarInitDefVal'):
            yield attrs, owner


def _drive_id_key(value):
    """Normalize an XML or COM DriveId, including zero and decimal padding."""
    key = '' if value is None else str(value).strip().casefold()
    return (key.lstrip('0') or '0') if key.isascii() and key.isdecimal() else key


def _resolve_drive_object(inferred_do, xml_owner, known_do_names):
    """Resolve the owner of an XML parameter within its exporting device.

    inferred_do is the XML folder name or file stem. xml_owner is the
    (DriveObject, DriveId) pair from the closest explicit XML scope.
    known_do_names contains (name, normalized DriveId) pairs from this device's
    COM catalog. Return (display name, matched COM pair or None, candidates).
    The function has no side effects. An ambiguous tier returns the original
    path hint and all candidate pairs in a stable order for the caller to log
    and keep separate from confirmed owners.

    A matching explicit XML ID takes precedence over an explicit XML name.
    An explicit name unknown to COM is still usable as an XML owner. Otherwise
    examine every exact casefolded path match before considering a bounded
    occurrence of a name. Keep this precedence and token rule in sync with
    Resolve-XmlDriveObject in the native worker.
    """
    xml_name, xml_id = xml_owner
    inferred_key = inferred_do.casefold()
    explicit_key = xml_name.casefold()
    # DriveObject can carry either a name or a decimal DriveId.
    name_is_id = explicit_key.isascii() and explicit_key.isdecimal()
    id_key = _drive_id_key(xml_id or (xml_name if name_is_id else ''))
    candidates = {pair for pair in known_do_names if id_key and pair[1] == id_key}
    if not candidates and explicit_key:
        candidates = {pair for pair in known_do_names if pair[0].casefold() == explicit_key}
        if not candidates and not name_is_id:
            return xml_name, None, ()
    if not candidates:
        candidates = {pair for pair in known_do_names if pair[0].casefold() == inferred_key}
    if not candidates:
        # Underscores, punctuation and whitespace delimit names. Letters and
        # digits do not, so Axis1 never matches inside Axis10 or Axis11.
        candidates = {
            pair for pair in known_do_names
            if re.search(r'(?<![^\W_])' + re.escape(pair[0].casefold()) + r'(?![^\W_])', inferred_key)
        }
    if len(candidates) == 1:
        match, = candidates
        return match[0], match, ()
    return inferred_do, None, tuple(sorted(candidates))


def _com_param_prefix(entry):
    """Return the explicit COM p/r kind, or empty for legacy numeric-only entries."""
    prefix = str(entry.get('prefix') or '').lower()
    if prefix in ('p', 'r'):
        return prefix
    if entry.get('read_only') is True:
        return 'r'
    name = str(entry.get('name') or '').strip()
    match = re.fullmatch(r'([pr])\d+(?:\[\d+\])?', name, re.I)
    return match[1].lower() if match else ''


def _values_differ(left, right):
    """Compare parameter values numerically when both are floats to ignore ``0`` vs ``0.0``."""
    a = str(left or '').strip()
    b = str(right or '').strip()
    if a == b:
        return False
    try:
        return float(a) != float(b)
    except ValueError:
        return True


def _is_packed_bico(var_type, raw_value):
    """Detect SINAMICS packed BICO ``VT_UI4`` values in ``ISymbol.xml``."""
    vt = str(var_type or '').strip().upper()
    if vt not in ('19', 'VT_UI4'):
        return False
    text = str(raw_value or '').strip()
    if not text.isdigit():
        return False
    return int(text) >= 65536


def _starter_device_inputs(xml_root, worker_devices, com_devices):
    """Join device folders and both inventories by folder, with a unique-name fallback.

    The PowerShell worker records the exact folder even when export produced no
    files. A name-only entry can be matched to an unambiguous folder; an explicit
    but absent folder remains in the inventory so coverage can report it.
    """
    dirs = sorted(p for p in xml_root.iterdir() if p.is_dir()) if xml_root.is_dir() else []
    entries = {p.name.casefold(): {'folder': p.name, 'directory': p} for p in dirs}
    aliases = {}
    for folder in dirs:
        name = re.sub(r'^\d+_', '', folder.name).casefold()
        aliases.setdefault(name, set()).add(folder.name.casefold())
    inventories = (
        ('worker', worker_devices, 'name', 'folder'),
        ('com', com_devices, 'device_name', 'device_folder'),
    )
    for _, rows, name_field, folder_field in inventories:
        for row in rows:
            if row.get(name_field) and row.get(folder_field):
                aliases.setdefault(row[name_field].casefold(), set()).add(row[folder_field].casefold())
    for source, rows, name_field, folder_field in inventories:
        for row in rows:
            name, folder = row.get(name_field) or '', row.get(folder_field) or ''
            if not (name or folder):
                continue
            matches = aliases.get(name.casefold(), set())
            key = folder.casefold() or (next(iter(matches)) if len(matches) == 1 else 'name:' + name.casefold())
            entry = entries.setdefault(key, {'folder': folder})
            if folder:
                entry['folder'] = folder if 'directory' not in entry else entry['directory'].name
            entry[source] = row
    return entries.values()


def _xml_parse_error(device, path, stage, error_type, message):
    """Build a diagnostic with a slash-separated path relative to the published job."""
    return {'device': device, 'relative_path': path, 'stage': stage,
            'error_type': error_type, 'message': message}


def _check_device_coverage(stats, device, folder, directory, worker, com, parsed_dos):
    """Record missing XML and drive objects using only successfully parsed XML as evidence."""
    path = f'xml/{folder}' if folder else 'xml'
    issues = stats['parse_errors']
    first_issue = len(issues)
    found = stats['xml_files_found']
    expected = stats['xml_files_expected']
    if directory is None:
        issues.append(_xml_parse_error(device, path, 'coverage', 'MissingDevice',
                                       'Expected device XML directory was not found'))
    elif not found:
        issues.append(_xml_parse_error(device, path, 'coverage', 'MissingXml',
                                       'Device export contains no XML files'))
    if expected is not None and 0 < found < expected:
        issues.append(_xml_parse_error(device, path, 'coverage', 'MissingXml',
                                       f'Expected {expected} XML files, found {found}'))
    if found and not stats['xml_files_parsed']:
        issues.append(_xml_parse_error(device, path, 'coverage', 'UnparsedDevice',
                                       'No XML files could be interpreted for this device'))
    for message in worker.get('errors') or ():
        issues.append(_xml_parse_error(device, path, 'coverage', 'WorkerExportError', str(message)))

    expected_dos = {
        name.casefold(): name
        for name in [*(worker.get('drive_objects') or ()),
                     *(row.get('name') for row in com.get('drive_objects') or ())]
        if name
    }
    stats['drive_objects_expected'] = sorted(expected_dos.values(), key=str.casefold)
    stats['drive_objects_parsed'] = sorted(parsed_dos.values(), key=str.casefold)
    for key in sorted(expected_dos.keys() - parsed_dos.keys()):
        issues.append(_xml_parse_error(device, path, 'coverage', 'MissingDriveObject',
                                       f'No parsed XML for expected drive object {expected_dos[key]}'))
    expected_do_count = worker.get('drive_object_count')
    if (type(expected_do_count) is int and expected_do_count > len(expected_dos)
            and expected_do_count > len(parsed_dos)):
        issues.append(_xml_parse_error(device, path, 'coverage', 'MissingDriveObjects',
                                       f'Expected {expected_do_count} drive objects, parsed {len(parsed_dos)}'))
    stats['devices_completeness'] = ('PARTIAL' if len(issues) > first_issue
                                     else 'COMPLETE' if worker or com else 'UNKNOWN')
    stats['parse_completeness'] = 'PARTIAL' if issues else 'COMPLETE'


def parse_starter_xml_export(xml_root, com_enrichment=None, worker_status=None):
    """Parse ``Device.Export()`` XML files and merge Hybrid+ COM enrichment data.

    Parameters
    ----------
    xml_root : Path
        Directory containing per-device subfolders produced by ``Device.Export()``.
    com_enrichment : dict | None
        Optional JSON payload written by ``ExportStarterProject.ps1`` containing
        COM-decoded ``ActValue``, ``InitValue``, ``EnumValueText``, ``Dimension``,
        and ``Comment`` fields.
    worker_status : dict | None
        Optional inventory of expected devices, per-device XML counts and drive
        objects. COM-only parameters never count as XML coverage.

    Returns
    -------
    dict
        Normalized rows, topology, summary with coverage diagnostics, conflicts
        and ambiguities, and XML path hints used by the read-only diagnostic.
    """
    xml_root = Path(xml_root)
    com_doc = com_enrichment if isinstance(com_enrichment, dict) else {}
    worker_doc = worker_status if isinstance(worker_status, dict) else {}
    com_devices = com_doc.get('devices') or ()
    worker_devices = worker_doc.get('devices') or ()

    dcc_units = []
    for dev in com_devices:
        dev_name = str(dev.get('device_name') or '').strip()
        dev_folder = str(dev.get('device_folder') or '').strip()
        for unit in dev.get('dcc_units') or ():
            dcc_units.append({
                'device': dev_name or dev_folder,
                'name': str(unit.get('name') or ''),
                'type_name': str(unit.get('type_name') or ''),
                'assigned_do': str(unit.get('assigned_do') or ''),
                'param_base': unit.get('param_base'),
            })
    topology = []
    params_rows = []
    bico_rows = []
    device_summaries = []
    identity_ambiguities = []
    param_conflicts = []
    xml_drive_hints = {}

    for entry in _starter_device_inputs(xml_root, worker_devices, com_devices):
        dev_dir = entry.get('directory')
        folder = entry['folder']
        dev_key = folder
        dev_meta = entry.get('com') or {}
        worker_dev = entry.get('worker') or {}
        dev_name = str(dev_meta.get('device_name') or worker_dev.get('name') or folder)
        com_dos = {
            (str(item['name']).strip(), _drive_id_key(item.get('drive_id'))): item
            for item in dev_meta.get('drive_objects') or () if str(item.get('name') or '').strip()
        }
        known_do_names = sorted(com_dos)
        com_params_index = {}
        for pair in known_do_names:
            for com_entry_item in com_dos[pair].get('parameters') or ():
                if com_entry_item.get('number') is not None:
                    key = (dev_key, ('com', *pair), _com_param_prefix(com_entry_item),
                           int(com_entry_item['number']), int(com_entry_item.get('index', 0)))
                    com_params_index.setdefault(key, com_entry_item)
        stats = dict.fromkeys(_XML_FILE_COUNTS, 0)
        expected = worker_dev.get('xml_files')
        stats['xml_files_expected'] = expected if type(expected) is int and expected >= 0 else None
        stats['parse_errors'] = []
        dev_param_count = 0
        dev_changed_count = 0
        dev_bico_count = 0
        dev_com_merged = 0
        dev_dos_seen = {}
        parsed_dos = {}
        dev_xml_meta = {}
        xml_params = {}
        extra_values = {}
        path_hints = xml_drive_hints[dev_key] = {}

        xml_files = sorted(dev_dir.rglob('*.xml', case_sensitive=False)) if dev_dir else ()
        for xml_file in xml_files:
            if not xml_file.is_file():
                continue
            stats['xml_files_found'] += 1
            xml_path = xml_file.relative_to(xml_root).as_posix()
            rel = 'xml/' + xml_path
            name = xml_file.name.casefold()
            is_topology = name == 'isatopologynavigate.xml'
            is_header = name.startswith('xml_')
            stage = 'topology' if is_topology else 'device_header' if is_header else 'parameters'
            try:
                root = _read_xml_root(xml_file)
            except (OSError, ValueError, LookupError, ET.ParseError) as error:
                stats['xml_files_corrupt'] += 1
                stats['parse_errors'].append(_xml_parse_error(dev_name, rel, stage, type(error).__name__, str(error)))
                continue
            root_tag = _strip_ns(root.tag).casefold()
            if is_topology:
                components = _parse_topology_xml(root, dev_name)
                topology.extend(components)
                if components or root_tag in ('isatopologynavigate', 'satopology', 'topology'):
                    stats['xml_files_parsed'] += 1
                else:
                    stats['xml_files_unsupported'] += 1
                    stats['parse_errors'].append(_xml_parse_error(
                        dev_name, rel, stage, 'UnsupportedXml', f'Unrecognized topology root: {root_tag}'))
                continue
            if is_header and not dev_xml_meta:
                dev_xml_meta.update(parse_starter_device_xml_metadata(root))

            # Resolve owning Drive Object name from the immediate directory holding
            # ISymbol.xml (e.g. XML_<Device>\<DO_Name>\ISymbol.xml) or file stem.
            inferred_do = xml_file.parent.name if xml_file.parent != dev_dir else xml_file.stem

            owners = {}
            has_parameters = False
            for attrs, xml_owner in _iter_xml_symbols(root):
                ident = _extract_param_identity(attrs)
                if ident is None:
                    continue
                has_parameters = True
                if not owners:
                    path_hints.setdefault(inferred_do, []).append(xml_path)
                if xml_owner not in owners:
                    do_name, pair, candidates = _resolve_drive_object(inferred_do, xml_owner, known_do_names)
                    if candidates:
                        identity_ambiguities.append({
                            'device': dev_name,
                            'device_folder': dev_key,
                            'xml_path': xml_path,
                            'inferred_do': inferred_do,
                            'candidates': [cand_name for cand_name, _ in candidates],
                            'candidate_drive_ids': [drive_id or None for _, drive_id in candidates],
                        })
                        # Isolate this location even if its display name matches
                        # a confirmed COM object.
                        location = xml_file.parent if xml_file.parent != dev_dir else xml_file.with_suffix('')
                        do_key = ('ambiguous', location.relative_to(dev_dir).as_posix().casefold(), *xml_owner)
                    elif pair is not None:
                        do_key = ('com', *pair)
                    else:
                        explicit_name, explicit_id = xml_owner
                        if explicit_name.isascii() and explicit_name.isdecimal():
                            explicit_id = explicit_id or explicit_name
                        do_key = ('xml-id', _drive_id_key(explicit_id)) if explicit_id else ('xml', do_name.casefold())
                    resolved_name = dev_dos_seen.setdefault(do_key, do_name)
                    owners[xml_owner] = do_key, resolved_name
                    if not candidates:
                        parsed_dos[resolved_name.casefold()] = resolved_name
                do_key, do_name = owners[xml_owner]
                prefix, param_num, param_idx, param_label, _ = ident
                raw_val = str(attrs.get('Value') or '').strip()
                dedup_key = (dev_key, do_key, prefix, param_num, param_idx)
                first = xml_params.get(dedup_key)
                if first is not None:
                    first_value, first_path, *_ = first
                    if raw_val != first_value and raw_val not in extra_values.setdefault(dedup_key, set()):
                        extra_values[dedup_key].add(raw_val)
                        param_conflicts.append({
                            'device': dev_name,
                            'device_folder': dev_key,
                            'drive_object': do_name,
                            'parameter': param_label,
                            'index': param_idx,
                            'values': [first_value, raw_val],
                            'xml_paths': [first_path, xml_path],
                        })
                    continue
                # Keep one normalized row per key and record every distinct
                # alternative from the sorted XML traversal in the report.
                xml_params[dedup_key] = raw_val, xml_path, do_name, ident, attrs

            # A recognized empty symbol table or device header is valid XML data.
            is_symbol_table = root_tag in ('isymbol', 'symbols', 'driveobject') and name == 'isymbol.xml'
            if has_parameters or is_symbol_table or (is_header and root_tag == 'device'):
                stats['xml_files_parsed'] += 1
                if is_symbol_table and not has_parameters and xml_file.parent != dev_dir:
                    empty_do, empty_pair, empty_cands = _resolve_drive_object(inferred_do, ('', ''), known_do_names)
                    if empty_cands:
                        empty_key = ('ambiguous', xml_file.parent.relative_to(dev_dir).as_posix().casefold(), '', '')
                    elif empty_pair is not None:
                        empty_key = ('com', *empty_pair)
                    else:
                        empty_key = ('xml', empty_do.casefold())
                    resolved_empty = dev_dos_seen.setdefault(empty_key, empty_do)
                    if not empty_cands:
                        parsed_dos[resolved_empty.casefold()] = resolved_empty
            else:
                stats['xml_files_unsupported'] += 1
                stats['parse_errors'].append(_xml_parse_error(
                    dev_name, rel, stage, 'UnsupportedXml', f'Unrecognized STARTER XML root: {root_tag}'))

        stats['xml_files_skipped'] = stats['xml_files_corrupt'] + stats['xml_files_unsupported']
        _check_device_coverage(stats, dev_name, folder, dev_dir, worker_dev, dev_meta, parsed_dos)

        for key, (raw_val, _, do_name, ident, attrs) in xml_params.items():
            prefix, param_num, param_idx, param_label, sym_name = ident
            def_val = str(attrs.get('VarInitDefVal') or '').strip()
            var_type = str(attrs.get('VarType') or '').strip()
            xml_unit = str(attrs.get('Unit') or attrs.get('Dimension') or '').strip()
            xml_comment = str(attrs.get('Comment') or '').strip()

            com_entry = com_params_index.get(key)
            opposite_prefix = 'r' if prefix == 'p' else 'p'
            if com_entry is None and (dev_key, key[1], opposite_prefix, param_num, param_idx) not in xml_params:
                # Legacy numeric-only COM entries can enrich a pair only
                # where XML identifies a single p/r kind.
                com_entry = com_params_index.get((dev_key, key[1], '', param_num, param_idx))
            if com_entry is not None:
                dev_com_merged += 1
                value = str(com_entry.get('act_value') or raw_val)
                enum_text = str(com_entry.get('enum_value_text') or '').strip()
                if enum_text and enum_text.casefold() not in value.casefold():
                    value = f'{value} ({enum_text})' if value else enum_text
                default_value = str(com_entry.get('init_value') or def_val)
                unit = str(com_entry.get('dimension') or xml_unit)
                comment = str(com_entry.get('comment') or xml_comment or sym_name)
                source_tag = 'COM+XML'
            else:
                value = format_enum_value(param_label, raw_val)
                default_value = def_val
                unit = xml_unit
                comment = xml_comment or sym_name
                source_tag = 'XML'

            comment, unit = enrich_param_description(param_label, comment, unit)

            packed_bico = (prefix == 'p') and _is_packed_bico(var_type, raw_val)
            com_act = str(com_entry.get('act_value') or '').strip() if com_entry is not None else ''
            com_comment_up = str(com_entry.get('comment') or '').strip().upper() if com_entry is not None else ''
            decoded_bico = bool(
                com_entry is not None
                and (
                    _BICO_DECODED_RE.match(com_act)
                    or (com_comment_up.startswith(('BI:', 'CI:')) and com_act not in ('', '0', '0:0:.'))
                )
            )
            # When COM inspected a writable VT_UI4 parameter, trust COM's decoded
            # BICO syntax/BI:/CI: prefix rather than mistaking plain uint32 bitfields
            # (such as p404 encoder masks) for BICO links.
            is_bico = (prefix == 'p' and decoded_bico) if com_entry is not None else packed_bico

            # Read-only monitoring/diagnostic parameters (r*) are never counted as
            # user-changed setpoints. For writable BICO parameters, compare packed
            # XML defaults (e.g. 65536 == constant 1) semantically to avoid false diffs.
            if is_readonly_param(param_label):
                changed = False
            elif is_bico:
                target_cmp = com_act if com_entry is not None else raw_val
                changed = bool(def_val != '' and not bico_values_equivalent(target_cmp, def_val, raw_val))
            else:
                changed = bool(def_val != '' and _values_differ(raw_val, def_val))
                if com_entry is not None and not changed and default_value and _values_differ(com_entry.get('act_value'), default_value):
                    changed = True

            params_rows.append({
                'Device': dev_name,
                'DriveObject': do_name,
                'Parameter': param_label,
                'Index': param_idx,
                'Name': comment,
                'Value': value,
                'DefaultValue': default_value,
                'Changed': '1' if changed else '0',
                'Unit': unit,
                'Source': source_tag,
                'RawXmlValue': raw_val,
            })
            dev_param_count += 1
            if changed:
                dev_changed_count += 1
            if is_bico:
                target_val = str(com_entry.get('act_value') or raw_val) if com_entry else raw_val
                # Omit unchanged factory constant 0/1 BICO noise (e.g. p844 = 1).
                if not (is_trivial_bico_target(target_val, raw_val) and not changed):
                    bico_rows.append({
                        'Device': dev_name,
                        'DriveObject': do_name,
                        'Parameter': param_label,
                        'Index': param_idx,
                        'Name': comment,
                        'Target': target_val,
                        'RawXmlValue': raw_val,
                        'DecodedByCom': '1' if com_entry is not None else '0',
                    })
                    dev_bico_count += 1

        # Add any COM-enriched passport/BICO parameters not matched in XML so
        # passport metadata is preserved across STARTER firmware XML variations.
        # Absent XML device folders do not admit COM-only rows as exported XML.
        if dev_dir is not None:
            for pair in known_do_names:
                dev_dos_seen.setdefault(('com', *pair), pair[0])
            for key, p in com_params_index.items():
                _, do_key, prefix, num, idx = key
                do_name = dev_dos_seen[do_key]
                if prefix:
                    if key in xml_params:
                        continue
                else:
                    p_key = (dev_key, do_key, 'p', num, idx)
                    r_key = (dev_key, do_key, 'r', num, idx)
                    if p_key in xml_params or r_key in xml_params or p_key in com_params_index or r_key in com_params_index:
                        continue
                    prefix = 'p'
                raw_name = str(p.get('name') or '')
                param_label = f'{prefix}{num}' if idx == 0 else f'{prefix}{num}[{idx}]'
                act_val = str(p.get('act_value') or '').strip()
                init_val = str(p.get('init_value') or '').strip()
                enum_text = str(p.get('enum_value_text') or '').strip()
                display_val = f'{act_val} ({enum_text})' if (enum_text and enum_text.casefold() not in act_val.casefold() and act_val) else (act_val or enum_text)
                comment, unit = enrich_param_description(param_label, str(p.get('comment') or raw_name), str(p.get('dimension') or ''))
                is_bico_com = prefix == 'p' and bool(_BICO_DECODED_RE.match(act_val) or p.get('reason') == 'bico')
                if is_readonly_param(param_label):
                    changed = False
                elif is_bico_com:
                    changed = bool(init_val and act_val and not bico_values_equivalent(act_val, init_val))
                else:
                    changed = bool(init_val and act_val and _values_differ(act_val, init_val))
                params_rows.append({
                    'Device': dev_name,
                    'DriveObject': do_name,
                    'Parameter': param_label,
                    'Index': idx,
                    'Name': comment,
                    'Value': display_val,
                    'DefaultValue': init_val,
                    'Changed': '1' if changed else '0',
                    'Unit': unit,
                    'Source': 'COM',
                    'RawXmlValue': '',
                })
                dev_param_count += 1
                dev_com_merged += 1
                if changed:
                    dev_changed_count += 1
                if is_bico_com and not (is_trivial_bico_target(act_val) and not changed):
                    bico_rows.append({
                        'Device': dev_name,
                        'DriveObject': do_name,
                        'Parameter': param_label,
                        'Index': idx,
                        'Name': comment,
                        'Target': act_val,
                        'RawXmlValue': '',
                        'DecodedByCom': '1',
                    })
                    dev_bico_count += 1

        device_summaries.append({
            **stats,
            'name': dev_name,
            'folder': folder,
            'xml_directory_found': dev_dir is not None,
            'type_name': str(dev_meta.get('type_name') or dev_xml_meta.get('type_name') or worker_dev.get('type_name') or ''),
            'external_type_name': str(dev_meta.get('external_type_name') or worker_dev.get('external_type_name') or ''),
            'output_type_name': str(dev_xml_meta.get('output_type_name') or ''),
            'package': str(dev_xml_meta.get('package') or ''),
            'bus_address': str(dev_xml_meta.get('bus_address') or ''),
            'drive_objects': sorted(dev_dos_seen.values()),
            'drive_object_count': len(dev_dos_seen),
            'xml_files': stats['xml_files_found'],
            'parameters_total': dev_param_count,
            'parameters_changed': dev_changed_count,
            'bico_links': dev_bico_count,
            'com_enriched': dev_com_merged,
        })

    remaining = [dev['folder'] or dev['name'] for dev in device_summaries if dev['parse_errors']]
    expected_counts = [dev['xml_files_expected'] for dev in device_summaries]
    device_states = {dev['devices_completeness'] for dev in device_summaries}
    summary = {
        'schema': STARTER_SUMMARY_SCHEMA,
        'export_mode': 'HYBRID_PLUS',
        'devices_total': sum(dev['xml_directory_found'] for dev in device_summaries),
        'drive_objects_total': sum(d['drive_object_count'] for d in device_summaries),
        'parameters_total': len(params_rows),
        'parameters_changed': sum(1 for r in params_rows if r['Changed'] == '1'),
        'bico_links_total': len(bico_rows),
        'dcc_units_total': len(dcc_units),
        'topology_components_total': len(topology),
        'devices': device_summaries,
        'dcc_units': dcc_units,
        'identity_ambiguities': identity_ambiguities,
        'param_conflicts': param_conflicts,
        'files_integrity': 'UNKNOWN',
        'devices_completeness': ('PARTIAL' if 'PARTIAL' in device_states
                                 else 'COMPLETE' if device_states == {'COMPLETE'} else 'UNKNOWN'),
        'parse_completeness': 'PARTIAL' if remaining else 'COMPLETE' if device_summaries else 'UNKNOWN',
        'xml_files_expected': sum(expected_counts) if expected_counts and None not in expected_counts else None,
        **{key: sum(dev[key] for dev in device_summaries) for key in _XML_FILE_COUNTS},
        'parse_errors': [error for dev in device_summaries for error in dev['parse_errors']],
        'remaining': remaining,
        'outcome': 'PARTIAL' if remaining else 'SUCCEEDED' if device_summaries else 'FAILED',
    }
    return {
        'summary': summary,
        'topology': {
            'schema': STARTER_TOPOLOGY_SCHEMA,
            'components': topology,
        },
        'params_rows': params_rows,
        'bico_rows': bico_rows,
        'dcc_units': dcc_units,
        'xml_drive_hints': xml_drive_hints,
    }


def diagnose_saved_starter_export(version_dir):
    """Return STARTER identity diagnostics from the saved version's xml/ tree.

    version_dir is the RAW or delivered version directory containing xml/.
    Reuse the export parser without COM to find conflicting XML values, and
    flag distinct names within each device that the old substring matcher
    could have merged. The latter are potential collisions because the old COM
    catalog and its enumeration order cannot be recovered from paths alone.
    Returns a JSON-serializable report in memory. No receipt or artifact is
    written. Raises FileNotFoundError when the saved XML directory is absent.
    """
    xml_root = no_links(Path(version_dir) / 'xml')
    if not xml_root.is_dir():
        raise FileNotFoundError(xml_root)
    parsed = parse_starter_xml_export(xml_root)
    summary = parsed['summary']
    collisions = []
    for device in summary['devices']:
        hints = parsed['xml_drive_hints'].get(device['folder'], {})
        names = sorted(set(hints) | set(device['drive_objects']))
        for inferred_do, paths in sorted(hints.items()):
            folded = inferred_do.casefold()
            candidates = [name for name in names if name.casefold() != folded and name.casefold() in folded]
            if candidates:
                collisions.append({
                    'device': device['name'],
                    'device_folder': device['folder'],
                    'inferred_do': inferred_do,
                    'xml_paths': paths,
                    'candidates': candidates,
                })
    return {
        'potential_identity_collisions': collisions,
        'identity_ambiguities': summary['identity_ambiguities'],
        'param_conflicts': summary['param_conflicts'],
    }


def _csv_bytes(fieldnames, rows):
    """Serialize rows to UTF-8 with BOM CSV bytes for Excel/engineering tooling."""
    buf = io.StringIO(newline='')
    writer = csv.DictWriter(buf, fieldnames=fieldnames)
    writer.writeheader()
    for row in rows:
        writer.writerow({key: row.get(key, '') for key in fieldnames})
    return buf.getvalue().encode('utf-8-sig')


def publish_starter_artifacts(output_dir, workspace, parsed, worker_status, provenance, xml_root):
    """Write immutable STARTER reports and original XML, pinning every published file."""
    output_dir = within(Path(workspace), relative_posix(output_dir, workspace))
    output_dir.mkdir(parents=True, exist_ok=True)
    published = []

    def _record(path):
        published.append({
            'path': relative_posix(path, workspace),
            'sha256': digest(path),
            'bytes': path.stat().st_size,
        })

    xml_root = Path(xml_root)
    if xml_root.is_dir():
        for src_file in sorted(xml_root.rglob('*')):
            if not src_file.is_file() or src_file.is_symlink():
                continue
            rel = src_file.relative_to(xml_root).as_posix()
            dst = within(output_dir, 'xml/' + rel)
            with shared_read(no_links(src_file)) as stream:
                publish_bytes(dst, stream.read(), immutable=True)
            _record(dst)

    summary = parsed['summary']
    summary['files_integrity'] = 'HASHED'
    summary_path = within(output_dir, 'STARTER_SUMMARY.json')
    atomic_json(summary_path, summary, immutable=True)
    _record(summary_path)

    status_doc = {
        'schema': STARTER_STATUS_SCHEMA,
        'export_mode': 'HYBRID_PLUS',
        'worker': worker_status,
        'provenance': provenance,
        **{key: summary[key] for key in _COVERAGE_FIELDS},
        'devices': summary['devices'],
        'identity_ambiguities': summary.get('identity_ambiguities', []),
        'param_conflicts': summary.get('param_conflicts', []),
        'counts': {
            'devices': summary['devices_total'],
            'drive_objects': summary['drive_objects_total'],
            'parameters_total': summary['parameters_total'],
            'parameters_changed': summary['parameters_changed'],
            'bico_links': summary['bico_links_total'],
            'dcc_units': summary['dcc_units_total'],
        },
    }
    status_path = within(output_dir, 'STARTER_EXPORT_STATUS.json')
    atomic_json(status_path, status_doc, immutable=True)
    _record(status_path)

    topo_path = within(output_dir, 'TOPOLOGY.json')
    atomic_json(topo_path, parsed['topology'], immutable=True)
    _record(topo_path)

    params_fields = (
        'Device', 'DriveObject', 'Parameter', 'Index', 'Name',
        'Value', 'DefaultValue', 'Changed', 'Unit', 'Source', 'RawXmlValue',
    )
    params_path = within(output_dir, 'DRIVE_PARAMS.csv')
    publish_bytes(params_path, _csv_bytes(params_fields, parsed['params_rows']), immutable=True)
    _record(params_path)

    bico_fields = (
        'Device', 'DriveObject', 'Parameter', 'Index', 'Name',
        'Target', 'RawXmlValue', 'DecodedByCom',
    )
    bico_path = within(output_dir, 'BICO_LINKS.csv')
    publish_bytes(bico_path, _csv_bytes(bico_fields, parsed['bico_rows']), immutable=True)
    _record(bico_path)

    return published


def _copy_container_isolated(before_manifest, copy_root, emit, stop_requested, disk_reserve):
    """Copy every file of the source ``.s7p`` container into an isolated work copy."""
    from .backup import copy_verified

    files = before_manifest['files']
    needed = sum(row['size_bytes'] for row in files)
    copy_root.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(copy_root.parent).free < needed + disk_reserve:
        raise OSError('STARTER_DISK_RESERVE')
    copy_root.mkdir(parents=True, exist_ok=True)
    for directory in before_manifest.get('directories', ()):
        if directory and directory != '.':
            within(copy_root, directory).mkdir(parents=True, exist_ok=True)
    total = len(files)
    emit(phase='STARTER_COPY', current_object='', processed=0, total=total, remaining=total, progress_unit='файлов проекта')
    src_root = Path(before_manifest['root'])
    for idx, row in enumerate(files, 1):
        if stop_requested():
            raise StopRequested('STOP_DURING_STARTER_COPY')
        src = within(src_root, row['relative_path'])
        dst = within(copy_root, row['relative_path'])
        copy_verified(src, dst, row['sha256'], row['size_bytes'])
        if idx == 1 or idx % 25 == 0 or idx == total:
            emit(
                phase='STARTER_COPY',
                current_object=Path(row['relative_path']).name,
                processed=idx,
                total=total,
                remaining=max(0, total - idx),
                progress_unit='файлов проекта',
            )


def starter_run_relative(job_id):
    """Return the workspace-relative evidence directory for this UUID attempt."""
    return 'state/jobs/starter_runs/' + uid(job_id)


def remove_starter_work(workspace, job_id):
    """Remove only this job's disposable work tree and return whether it is gone.

    A worker outside the Job Object can briefly hold files open on Windows.
    Retry sharing failures without touching retained evidence or source files.
    The caller records a pending deletion when the tree could not be removed.
    """
    try:
        path = within(workspace, 'work/starter/' + uid(job_id))
    except (OSError, ValueError):
        return False

    def remove_readonly(remove, candidate, error):
        """Clear Windows read-only state on a private copied file and retry.

        Shared hard links and reparse points are left alone. All other errors
        propagate to the outer bounded retry.
        """
        if os.name == 'nt' and remove is os.unlink and isinstance(error, PermissionError):
            file = no_links(candidate)
            info = file.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not info.st_mode & stat.S_IWRITE:
                file.chmod(stat.S_IWRITE)
                remove(file)
                return
        raise error

    for delay in (0.0, 0.1, 0.4):
        if delay:
            time.sleep(delay)
        try:
            shutil.rmtree(path, onexc=remove_readonly)
        except FileNotFoundError:
            return True
        except OSError:
            continue
        return True
    return False


def owned_starter_cleanup_proven(report):
    """Accept only a guardian report confirming the owned Job Object is empty."""
    return (isinstance(report, dict)
            and report.get('basis') == 'OWN_JOB_HANDLE_ONLY_NO_IMAGE_NAME_KILL'
            and report.get('assigned_processes_terminated') is True
            and report.get('job_process_ids_after') == [])


def _start_starter_worker(guardian, executable, arguments, directory, input_handle, output_handle):
    """Start PowerShell suspended and resume only after assigning the owned job.

    Input is NUL and both output streams share one pipe. Windows inherits only
    those two handles; the parent retains the Job Object and its kill-on-close
    guarantee. A failed assignment terminates the suspended process by handle.
    """
    import _winapi

    child_env = {key: value for key, value in os.environ.items() if key.casefold() != 'psmodulepath'}
    system = Path(os.environ['SystemRoot']) / 'SysWOW64'
    child_env['PSModulePath'] = (
        str(system / 'WindowsPowerShell/v1.0/Modules') + ';'
        + str(Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'WindowsPowerShell/Modules')
    )
    startup = subprocess.STARTUPINFO(
        dwFlags=subprocess.STARTF_USESTDHANDLES, hStdInput=input_handle,
        hStdOutput=output_handle, hStdError=output_handle,
        lpAttributeList={'handle_list': [input_handle, output_handle]},
    )
    process, thread, pid, tid = _winapi.CreateProcess(
        str(executable), subprocess.list2cmdline([str(executable), *map(str, arguments)]),
        None, None, True, 0x4 | subprocess.CREATE_NO_WINDOW, child_env, str(directory), startup,
    )
    guardian.proc.hProcess, guardian.proc.hThread = process, thread
    guardian.proc.dwProcessId, guardian.proc.dwThreadId = pid, tid
    guardian.started = True
    if not guardian.k.AssignProcessToJobObject(guardian.handle, process):
        error = ctypes.get_last_error()
        guardian.k.TerminateProcess(process, 90)
        raise OSError(error, 'STARTER_JOB_ASSIGNMENT_FAILED')
    if guardian.k.ResumeThread(thread) == 0xFFFFFFFF:
        raise ctypes.WinError(ctypes.get_last_error())


def _run_starter_worker(exe, args, cwd, workspace, emit, stop_requested, progress_path, stop_file, timeout, *, registration=None):
    """Run the x86 worker under the owned Windows Job Object and retain evidence.

    The caller provides the isolated working directory, durable progress path
    and callbacks. The watchdog checks stop, timeout and memory, then verifies
    termination on every exit path. It keeps a bounded stdout/stderr tail and
    writes compact process snapshots and owned cleanup proof outside the copy.
    Returns the exit status and cleanup result or raises on stop/watchdog errors.
    """
    if os.name != 'nt':
        raise RuntimeError('STARTER_WINDOWS_REQUIRED')
    import _winapi
    import msvcrt
    from .native_execution import helpers
    from resource_guard import system_memory

    _, winjob, _, inspector, _ = helpers()
    settings = load_settings(workspace)
    options = settings.resource_limits
    allow_low = settings.allow_low_memory
    memory = system_memory()
    small_ram = 0 < int(memory.get('total_bytes') or 0) <= 10 * 1024**3
    reserve = options.get('system_reserve_bytes', 256 * 1024**2 if small_ram else 512 * 1024**2)
    minimum = options.get('starter_export_min_bytes', STARTER_EXPORT_MIN_BYTES)
    maximum = options.get('starter_export_max_bytes', STARTER_EXPORT_MAX_BYTES)
    if not allow_low and memory['available_bytes'] < minimum + reserve:
        raise RuntimeError(
            'STARTER_MEMORY_HEADROOM_REQUIRED: '
            f"свободно {memory['available_bytes'] // 1024**2} МиБ, "
            f"требуется {(minimum + reserve) // 1024**2} МиБ"
        )

    run_dir = progress_path.parent
    log_path = within(workspace, 'logs/jobs/' + uid(cwd.name) + '.log')
    before = starter_processes(inspector.processes())
    before['registered_dcom_server'] = registered_starter_dcom_server(registration)
    atomic_json(run_dir / 'OS_BEFORE.json', before, immutable=True)
    publish_bytes(log_path, b'')
    log_tail = bytearray()

    def drain_log(reader):
        """Read available bytes only and atomically keep the final 128 KiB."""
        try:
            available, _ = _winapi.PeekNamedPipe(reader)
        except OSError as error:
            if error.winerror == 109:  # The worker closed the pipe.
                return
            raise
        if available:
            data, _ = _winapi.ReadFile(reader, min(available, 128 * 1024))
            log_tail.extend(data)
            del log_tail[:-128 * 1024]
            publish_bytes(log_path, log_tail)

    job_budget = maximum if allow_low else min(maximum, memory['available_bytes'] - reserve)
    reason = None
    exit_code = None
    last_progress = None
    blocking_new, nonblocking_new = [], []
    with ExitStack() as stack:
        input_stream = stack.enter_context(open(os.devnull, 'rb'))
        input_handle = msvcrt.get_osfhandle(input_stream.fileno())
        guardian_handles = stack.enter_context(ExitStack())
        guardian = winjob.WinJob(job_budget)
        guardian_handles.callback(guardian.close)
        reader, writer = _winapi.CreatePipe(None, 64 * 1024)
        stack.callback(_winapi.CloseHandle, reader)
        attempted = False
        try:
            try:
                if stop_requested():
                    raise StopRequested('STOP_BEFORE_STARTER_LAUNCH')
                os.set_handle_inheritable(input_handle, True)
                os.set_handle_inheritable(writer, True)
                emit(phase='STARTER_CONNECTING', native_launch_attempted=True, progress_unit='приводов')
                attempted = True
                _start_starter_worker(guardian, exe, args, cwd, input_handle, writer)
            finally:
                _winapi.CloseHandle(writer)
                input_stream.close()

            started = time.monotonic()
            last_tick = 0.0
            next_progress = started
            stop_sent_at = None
            while not guardian.exited():
                drain_log(reader)
                now_mono = time.monotonic()
                if now_mono >= next_progress and progress_path.is_file():
                    next_progress = now_mono + 0.3
                    try:
                        prog = read_json(progress_path, 256 * 1024)
                        if prog != last_progress:
                            last_progress = prog
                            prog_done = prog.get('processed')
                            prog_total = prog.get('total') or None
                            prog_rem = (max(0, prog_total - prog_done)
                                        if type(prog_total) is int and prog_total > 0 and type(prog_done) is int else None)
                            emit(
                                phase=prog.get('phase') or 'STARTER_XML_EXPORT',
                                current_object=prog.get('current_object') or '',
                                processed=prog_done,
                                total=prog_total,
                                remaining=prog_rem,
                                progress_unit='приводов',
                            )
                    except (OSError, ValueError):
                        pass
                if stop_requested():
                    if stop_sent_at is None:
                        try:
                            stop_file.write_text('stop', encoding='ascii')
                        except OSError:
                            pass
                        stop_sent_at = now_mono
                    elif now_mono - stop_sent_at >= 8:
                        reason = 'STOP'
                        break
                if now_mono - started > timeout:
                    reason = 'TIMEOUT'
                    break
                if now_mono - last_tick >= 1.0:
                    if not allow_low and system_memory()['available_bytes'] < reserve:
                        reason = 'MEMORY_STOP'
                        break
                    emit(heartbeat_utc=datetime.now(timezone.utc).isoformat())
                    last_tick = now_mono
                time.sleep(0.1)
            exit_code = guardian.exit_code() if guardian.exited() else 124
        finally:
            try:
                cleanup = guardian.terminate_and_verify(10)
                if guardian.started and not guardian.exited():
                    cleanup['assigned_processes_terminated'] = False
            except (OSError, RuntimeError) as error:
                cleanup = {'assigned_processes_terminated': False, 'error': str(error)[:512]}
            finally:
                # Close immediately even when explicit termination failed.
                guardian_handles.close()
            cleanup.update(worker_exit_code=exit_code, watchdog_reason=reason)
            atomic_json(run_dir / 'OWNED_CLEANUP.json', cleanup, immutable=True)
            try:
                drain_log(reader)
            except OSError:
                # A pipe error at shutdown must not suppress the OS snapshot or cleanup status.
                pass

            # The worker may spawn an external DCOM server. Recheck once it had
            # time to exit, distinguishing registered idle DCOM from new helpers.
            deadline = time.monotonic() + 8
            try:
                while True:
                    after = starter_processes(inspector.processes())
                    blocking_new, nonblocking_new = starter_cleanup_processes(before, after)
                    if not attempted or not blocking_new or time.monotonic() >= deadline:
                        break
                    time.sleep(0.5)
            except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, TypeError) as error:
                after = {'inspection_error': str(error)[:512]}
            atomic_json(run_dir / 'OS_AFTER.json', after, immutable=True)
            cleanup_proven = not attempted or (
                owned_starter_cleanup_proven(cleanup) and 'processes' in after and not blocking_new
            )
            emit(native_cleanup_proven=cleanup_proven)

    if reason == 'STOP' or stop_requested():
        raise StopRequested('STARTER_STOP_REQUESTED')
    if reason == 'TIMEOUT':
        raise RuntimeError(f'STARTER_TOTAL_TIMEOUT ({timeout}s)')
    if reason == 'MEMORY_STOP':
        raise RuntimeError('STARTER_MEMORY_HEADROOM_REQUIRED')
    return {
        'returncode': exit_code if exit_code is not None else -1,
        'cleanup_proven': cleanup_proven,
        'owned_cleanup': cleanup,
        'remaining_processes': blocking_new,
        'nonblocking_siemens_processes': nonblocking_new if cleanup_proven else [],
    }


def execute_starter(workspace, request, emit, stop_requested, *, package_root=None):
    """Run a copy-isolated export and publish verified output on success.

    The request identifies the source and attempt. Progress is reported via
    emit, including the durable evidence path. Failure leaves worker evidence
    and propagates to the runner; the disposable copy is removed on exit.
    """
    ws = Path(workspace).absolute()
    pkg = Path(package_root) if package_root is not None else PACKAGE_ROOT
    source = request['source']
    validate_source_workspace(ws, source['path'])
    profile = validate_starter_environment(ws, package_root=pkg)
    reg = profile['registration']

    from .settings import effective_settings_for_source
    settings = effective_settings_for_source(ws, source['path'])
    check_freshness = settings.verification_policy.get('source_freshness_check', 'strict') != 'skip'

    emit(phase='STARTER_SOURCE', processed=None, total=None, progress_unit='приводов')
    src_s7p = no_links(Path(source['path']))
    if src_s7p.suffix.lower() != '.s7p' or not src_s7p.is_file():
        raise ValueError('STARTER_S7P_REQUIRED')
    if check_freshness and digest(src_s7p) != source['expected_sha256']:
        raise ValueError('STARTER_SOURCE_CHANGED')
    before_manifest, before_pin = starter_container_manifest(src_s7p)
    if check_freshness and before_pin != source['container_manifest_sha256']:
        raise ValueError('STARTER_CONTAINER_CHANGED')

    job_id = uid(request['request_id'])
    run_relative = starter_run_relative(job_id)
    run_dir = within(ws, run_relative)
    work_root = within(ws, 'work/starter/' + job_id)
    copy_root = work_root / 'copy'
    xml_root = work_root / 'xml'
    spec_path = work_root / 'spec.json'
    com_json_path = work_root / 'com_enrichment.json'
    status_json_path = run_dir / 'worker_status.json'
    progress_json_path = run_dir / 'worker_progress.json'
    stop_file = work_root / 'stop.flag'
    output_dir = within(ws, 'state/jobs/starter/' + job_id)

    disk_reserve = settings.resource_limits.get('disk_reserve_bytes', 256 * 1024**2)
    timeout = int(settings.resource_limits.get('starter_timeout_seconds', 900))
    script = pkg / 'native/starter/ExportStarterProject.ps1'
    if not script.is_file():
        raise ValueError('STARTER_BRIDGE_RESOURCE_MISSING')

    try:
        run_dir.mkdir(parents=True, exist_ok=True)
        emit(starter_run_path=run_relative)
        _copy_container_isolated(before_manifest, copy_root, emit, stop_requested, disk_reserve)
        copy_s7p = within(copy_root, src_s7p.name)
        xml_root.mkdir(parents=True, exist_ok=True)
        atomic_json(spec_path, {
            'copy_s7p': str(copy_s7p),
            'raw_xml_dir': str(xml_root),
            'com_enrichment_json': str(com_json_path),
            'status_json': str(status_json_path),
            'progress_json': str(progress_json_path),
            'passport_params': list(PASSPORT_PARAMETERS),
            'drive_name_casefold': _drive_name_casefold_table(),
            'max_com_params_per_do': 180,
            'stop_file': str(stop_file),
        })
        worker_args = [
            '-NoProfile',
            '-NonInteractive',
            '-ExecutionPolicy', 'Bypass',
            '-File', str(script),
            '-SpecPath', str(spec_path),
        ]
        worker_run = _run_starter_worker(
            reg['powershell_x86'], worker_args, work_root, ws, emit, stop_requested,
            progress_json_path, stop_file, timeout, registration=reg,
        )
        worker_status = read_json(status_json_path, 8 * 1024 * 1024) if status_json_path.is_file() else {}
        com_enrichment = read_json(com_json_path, 32 * 1024 * 1024) if com_json_path.is_file() else {}

        # Prove original source container did not change by a single byte.
        _, after_pin = starter_container_manifest(src_s7p)
        if after_pin != before_pin or digest(src_s7p) != source['expected_sha256']:
            raise RuntimeError('STARTER_SOURCE_CHANGED_DURING_EXPORT')

        if not worker_status.get('ok'):
            detail = '; '.join(str(e) for e in (worker_status.get('errors') or ()))
            raise RuntimeError('STARTER_WORKER_FAILED: ' + (detail or f"exit={worker_run['returncode']}"))

        emit(phase='STARTER_PARSING', processed=None, total=None, progress_unit='приводов')
        parsed = parse_starter_xml_export(xml_root, com_enrichment, worker_status)
        summary = parsed['summary']
        if not summary['devices']:
            raise RuntimeError('STARTER_NO_DEVICES_EXPORTED')

        provenance = {
            'source_path': source['path'],
            'source_sha256': source['expected_sha256'],
            'source_manifest_before_sha256': before_pin,
            'source_manifest_after_sha256': after_pin,
            'source_unchanged': True,
            'cleanup_proven': bool(worker_run['cleanup_proven']),
            'nonblocking_siemens_processes': worker_run.get('nonblocking_siemens_processes') or [],
            'bridge_pin': starter_bridge_pin(pkg),
            'starter_version': str(worker_status.get('starter_version') or profile.get('starter_version') or ''),
            'finished_utc': datetime.now(timezone.utc).isoformat(),
        }
        files = publish_starter_artifacts(output_dir, ws, parsed, worker_status, provenance, xml_root)
        devices_count = len(summary['devices'])
        exported = sum(dev['xml_files_parsed'] > 0 for dev in summary['devices'])
        job_rel = relative_posix(output_dir, ws)
        emit(
            processed=devices_count,
            total=devices_count,
            exported=exported,
            errors=len(summary['parse_errors']),
            progress_unit='приводов',
            starter_job_path=job_rel,
        )
        return {
            'schema': STARTER_RESULT_SCHEMA,
            'execution_kind': 'NATIVE',
            'source_mode': 'ISOLATED_COPY',
            'source_unchanged': True,
            'cleanup_proven': bool(worker_run['cleanup_proven']),
            'starter_job_path': job_rel,
            'starter_run_path': run_relative,
            'files': files,
            'remaining': summary['remaining'],
            'processed': devices_count,
            'exported': exported,
            'summary': summary,
            'outcome': summary['outcome'],
        }
    finally:
        # A foreign helper can hold a Windows file lock beyond the watchdog
        # deadline. Record a pending removal so recovery can retry after review.
        if not remove_starter_work(ws, job_id):
            emit(starter_work_cleanup_pending=True)


def audit_starter(workspace, result, request):
    """Verify published bytes and source/cleanup invariants, then report parse coverage.

    ``verified`` authorizes receipt sealing even when the bytes represent a
    partial export. ``files_verified`` counts checked SHA-256 manifest entries.
    """
    ws = Path(workspace).absolute()
    if not isinstance(result, dict) or result.get('schema') != STARTER_RESULT_SCHEMA:
        raise ValueError('STARTER_AUDIT_SCHEMA')
    if result.get('source_unchanged') is not True:
        raise ValueError('STARTER_AUDIT_SOURCE_UNCHANGED_REQUIRED')
    if result.get('cleanup_proven') is not True:
        raise ValueError('STARTER_AUDIT_CLEANUP_UNPROVEN')

    job_prefix = f"state/jobs/starter/{request['request_id']}/"
    files = result.get('files') or []
    if not files:
        raise ValueError('STARTER_AUDIT_NO_FILES')
    rel_names = set()
    for row in files:
        rel = str(row.get('path') or '')
        if not rel.startswith(job_prefix):
            raise ValueError('STARTER_AUDIT_PATH_OUTSIDE_JOB')
        target = within(ws, rel)
        if not target.is_file() or target.stat().st_size != row['bytes'] or digest(target) != row['sha256']:
            raise ValueError('STARTER_AUDIT_FILE_HASH_MISMATCH')
        rel_names.add(rel[len(job_prefix):])

    required = {
        'STARTER_SUMMARY.json',
        'STARTER_EXPORT_STATUS.json',
        'TOPOLOGY.json',
        'DRIVE_PARAMS.csv',
        'BICO_LINKS.csv',
    }
    if not required <= rel_names:
        raise ValueError('STARTER_AUDIT_REQUIRED_ARTIFACTS_MISSING')
    summary = read_json(within(ws, job_prefix + 'STARTER_SUMMARY.json'), 32 * 1024 * 1024)
    parse_state = starter_parse_completeness(summary)
    has_missing_devices = (parse_state == 'PARTIAL' and summary.get('devices_completeness') == 'PARTIAL'
                           and summary.get('remaining'))
    if (summary.get('schema') != STARTER_SUMMARY_SCHEMA
            or (int(summary.get('devices_total') or 0) < 1 and not has_missing_devices)):
        raise ValueError('STARTER_AUDIT_ZERO_DEVICES')

    return {
        'verified': True,
        'kind': 'NATIVE',
        'native_verified': True,
        'files_integrity': 'VERIFIED',
        'files_verified': len(files),
        'devices_completeness': summary.get('devices_completeness', 'UNKNOWN'),
        'parse_completeness': parse_state,
        'parse_errors_count': len(summary.get('parse_errors') or ()),
        'devices': summary['devices_total'],
        'parameters_total': summary['parameters_total'],
        'bico_links_total': summary['bico_links_total'],
    }
