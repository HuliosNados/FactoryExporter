"""Read-only offline classification of STEP 7 Classic and STARTER containers.

This module inspects ``.s7p`` project directories and legacy STARTER ``.mcp``
files strictly via read-only file access without starting SIMATIC Manager,
STARTER, or any Siemens COM server. It distinguishes these offline project
compositions:

- ``PLC_ONLY``: Classic STEP 7 project without STARTER database or HW-Config drives
  (also the backwards-compatible fallback for minimal ``.s7p`` skeletons).
- ``PLC_AND_STARTER``: Integrated ``.s7p`` container holding both STEP 7 PLC
  artifacts and an embedded STARTER drive database (``u7/``, ``pvr/``,
  ``hOmSave7/u7tdevcx/``).
- ``STARTER_ONLY``: Standalone STARTER drive project (either a modern ``.s7p``
  container with STARTER metadata and no PLC stations/blocks/sources, or a
  legacy STARTER ``<= V3.0`` standalone ``.mcp`` file).
- ``PLC_WITH_HW_DRIVES``: Classic STEP 7 project without STARTER database,
  whose PROFIBUS/PROFINET HW Config references drive GSD/GSDML devices.
- ``UNDETERMINED``: PLC evidence could not be read and PLC presence is unknown.
"""
import hashlib
import re
import struct
from collections import Counter, defaultdict
from pathlib import Path

from .classic_stored_sources import _active_rows, _DBF_ENCODINGS, _read_file
from .files import no_links, shared_read, within

SCHEMA = 'factory-classic-project-kind-v1'

# Confirmed STEP 7 station OBJTYP values in hOmSave7/s7hstatx/HOBJECT1.DBF.
STATION_TYPES = {1314969: 'S7-300', 1314970: 'S7-400', 1315650: 'S7-400H', 1315651: 'RTX'}

# Confirmed ObjectManager type IDs observed in hOmSave7/u7tdevcx/HOBJECT1.DBF
# for SINAMICS / STARTER devices and their subordinate objects.
STARTER_DEVICE_OBJTYP = 19799129
STARTER_PN_IFACE_OBJTYP = 19799130
STARTER_DO_OBJTYP = 19799132
STARTER_PROFISAFE_OBJTYP = 19799095
STARTER_KNOWN_OBJTYPS = frozenset({
    STARTER_DEVICE_OBJTYP,
    STARTER_PN_IFACE_OBJTYP,
    STARTER_DO_OBJTYP,
    STARTER_PROFISAFE_OBJTYP,
})

# Matches Siemens drive / motion MLFB order numbers in both catalog labels and
# underscore-delimited STEP 7 HATTRIB1 keys (e.g. '_S7H_6SL3_210_1KE14_3AF2_CT'),
# including trailing wildcard digits such as 0Axx in STARTER metadata.
_DRIVE_MLFB_RE = re.compile(
    r'(?<![0-9A-Za-z])(6SL3|6SE6|6SE7|6RA8|6AU1)[\s_]*([0-9A-Z]{3})[-_]([0-9A-Z]{5})[-_]([0-9A-Z]{4})(?![0-9A-Za-z])',
    re.I,
)
_STARTER_ATTR_RE = re.compile(
    r'(?:SINAMICS|_U7T_|MICROMASTER|SIMOTION|6SL3|6SE6|6SE7|6RA8|6AU1)',
    re.I,
)
_HW_DRIVE_TEXT_RE = re.compile(
    r'(?:SINAMICS|MICROMASTER|SIMODRIVE|MASTERDRIVES|MM4[234]0|'
    r'G120[CDPX]?|G130|G150|S110|S120|S150|CU2[345]0|CU3[12]0|'
    r'6SL3|6SE6|6SE7|6RA8)',
    re.I,
)
_HEX_CONTAINER_RE = re.compile(r'[0-9a-fA-F]{8}')

# WinCC Classic / WinCC RT Professional `.mcp` files are OLE2 Compound Files
# accompanied by WinCC runtime/engineering directories (GRACS, GraMT, CROSSREF,
# CommonArchiving), whereas STARTER `.mcp` databases are Microsoft Jet/ACE DBs.
_WINCC_OLE2_MAGIC = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'
_WINCC_SIBLING_DIRS = frozenset({'gracs', 'gramt', 'crossref', 'commonarchiving'})
_STARTER_JET_MAGICS = (
    b'\x00\x01\x00\x00Standard Jet DB\x00',
    b'\x00\x01\x00\x00Standard ACE DB\x00',
)


def _read_mcp_magic(path):
    """Read the leading 32 bytes of an ``.mcp`` file safely without following links."""
    try:
        with shared_read(no_links(path)) as stream:
            return stream.read(32)
    except (OSError, ValueError):
        return b''


def is_embedded_u7_mcp(path):
    """Return True if ``path`` is a STARTER ``u7/*.mcp`` file inside an ``.s7p`` project.

    Modern STARTER (``> V3.0``) stores its internal ``Project.mcp`` inside the
    ``u7`` subfolder of an ``.s7p`` container (and occasionally backups copy
    ``u7/`` under a subfolder such as ``ombstx/u7/``). Directory scanners must
    ignore embedded ``u7/*.mcp`` files so the container is not discovered twice.
    """
    candidate = Path(path)
    if candidate.suffix.lower() != '.mcp':
        return False
    parent = candidate.parent
    if parent.name.lower() != 'u7':
        return False
    ancestor = parent.parent
    for _ in range(3):
        try:
            if any(
                entry.is_file() and entry.suffix.lower() == '.s7p'
                for entry in ancestor.iterdir()
            ):
                return True
        except OSError:
            return False
        next_ancestor = ancestor.parent
        if next_ancestor == ancestor:
            break
        ancestor = next_ancestor
    return False


def is_wincc_mcp(path):
    """Return True if ``path`` is a Siemens WinCC / WinCC RT Professional ``.mcp`` file."""
    candidate = Path(path)
    if candidate.suffix.lower() != '.mcp':
        return False
    lower_parts = [part.lower() for part in candidate.parts]
    if any(
        lower_parts[idx] == 'im' and lower_parts[idx + 1] == 'hmi'
        for idx in range(len(lower_parts) - 1)
    ):
        return True
    try:
        sibling_dirs = {
            entry.name.lower()
            for entry in candidate.parent.iterdir()
            if entry.is_dir()
        }
        if len(sibling_dirs & _WINCC_SIBLING_DIRS) >= 2:
            return True
    except OSError:
        pass
    if candidate.is_file():
        return _read_mcp_magic(candidate).startswith(_WINCC_OLE2_MAGIC)
    return False


def is_starter_legacy_mcp(path):
    """Return True only for genuine standalone STARTER ``<= V3.0`` Jet-DB ``.mcp`` files.

    Because Siemens WinCC Classic and WinCC RT Professional also use the
    ``.mcp`` extension (OLE2 Compound Files), extension-only matching produces
    false positives. Confirm the Microsoft Jet/ACE header and reject WinCC and
    ``.s7p``-embedded ``u7/*.mcp`` files.
    """
    candidate = Path(path)
    if candidate.suffix.lower() != '.mcp':
        return False
    if is_embedded_u7_mcp(candidate) or is_wincc_mcp(candidate):
        return False
    if not candidate.is_file():
        return False
    magic = _read_mcp_magic(candidate)
    return any(magic.startswith(signature) for signature in _STARTER_JET_MAGICS)


def _dbf_codec(data):
    """Return the DBF text encoding declared by byte 29, defaulting to latin-1."""
    return _DBF_ENCODINGS.get(data[29], 'latin-1') if len(data) > 29 else 'latin-1'


def _dbf_field_names(data):
    """Extract ASCII field names from a DBF header for optional-column probing."""
    if len(data) < 33:
        raise ValueError('CLASSIC_STORED_SOURCE_DBF_HEADER')
    header = struct.unpack_from('<H', data, 8)[0]
    if header < 33 or header > len(data) or (header - 33) % 32 or data[header - 1] != 13:
        raise ValueError('CLASSIC_STORED_SOURCE_DBF_HEADER')
    return tuple(
        data[start:start + 11].split(b'\0', 1)[0].decode('ascii', errors='replace')
        for start in range(32, header - 1, 32)
    )


def _read_dbf_dicts(path, optional_columns, *, required_columns=()):
    """Read active DBF rows as decoded dicts while validating header/row integrity.

    Parameters
    ----------
    path : Path
        Absolute path inside the project container.
    optional_columns : tuple[str, ...]
        Column names to extract when present in the DBF schema.
    required_columns : tuple[str, ...]
        Column names that must exist; raises ``ValueError`` if any is absent.

    Returns
    -------
    tuple[list[dict[str, str]], str]
        Decoded active rows and the SHA-256 hex digest of the raw DBF file.
    """
    data = _read_file(path)
    codec = _dbf_codec(data)
    available = set(_dbf_field_names(data))
    if not set(required_columns) <= available:
        raise ValueError('CLASSIC_STORED_SOURCE_DBF_FIELDS')
    selected = tuple(col for col in (*required_columns, *optional_columns) if col in available)
    # Deduplicate while preserving column order.
    selected = tuple(dict.fromkeys(selected))
    rows = []
    for raw_values in _active_rows(data, selected):
        rows.append({
            col: value.decode(codec, errors='replace').strip()
            for col, value in zip(selected, raw_values)
        })
    return rows, hashlib.sha256(data).hexdigest()


def _format_drive_version(raw_value):
    """Normalize STARTER ``DRIVEVERS`` numeric codes (e.g. ``470`` -> ``V4.7``)."""
    text = str(raw_value or '').strip()
    if not text:
        return ''
    if text.isdigit() and len(text) == 3:
        major, minor, patch = text[0], text[1], text[2]
        return f'V{major}.{minor}' if patch == '0' else f'V{major}.{minor}.{patch}'
    if text.isdigit() and len(text) == 2:
        return f'V{text[0]}.{text[1]}'
    return text


def _extract_drive_mlfb(text):
    """Extract and normalize a Siemens drive MLFB article number from text."""
    if not text:
        return ''
    match = _DRIVE_MLFB_RE.search(text)
    if not match:
        return ''
    prefix, g1, g2, g3 = match.groups()
    # Preserve lowercase 'x' wildcard placeholders used by STARTER device labels
    # (e.g. '6SL3 040-1MA01-0Axx') while uppercasing concrete hex/article chars.
    normalized_tail = ''.join(ch if ch.lower() == 'x' else ch.upper() for ch in g3)
    return f'{prefix.upper()} {g1.upper()}-{g2.upper()}-{normalized_tail}'


def _parse_int(value, default=0):
    """Parse an integer DBF field defensively, returning ``default`` on blank/non-int."""
    try:
        return int(str(value or '').strip())
    except ValueError:
        return default


def _inspect_plc_evidence(project, errors):
    """Collect offline STEP 7 PLC stations, block count, and source count."""
    stations = []
    station_path = 'hOmSave7/s7hstatx/HOBJECT1.DBF'
    try:
        station_table = within(project, station_path)
        if station_table.is_file():
            rows, _ = _read_dbf_dicts(station_table, ('NAME',), required_columns=('ID', 'OBJTYP'))
            for row in rows:
                obj_type = _parse_int(row.get('OBJTYP'))
                if obj_type in STATION_TYPES:
                    stations.append({
                        'id': _parse_int(row.get('ID')),
                        'name': row.get('NAME') or STATION_TYPES[obj_type],
                        'station_family': STATION_TYPES[obj_type],
                    })
    except (OSError, ValueError) as error:
        errors.append({'source': station_path, 'reason': str(error)})

    blocks = _count_plc_table_rows(project, 'ombstx/offline', 'BAUSTEIN.DBF', errors)
    sources = _count_plc_table_rows(project, 's7asrcom', 'S7CONTAI.DBF', errors, container_names=_HEX_CONTAINER_RE)
    return stations, blocks, sources


def _count_plc_table_rows(project, directory, filename, errors, *, container_names=None):
    try:
        root = within(project, directory)
        folders = sorted(root.iterdir()) if root.is_dir() else []
    except (OSError, ValueError) as error:
        errors.append({'source': directory, 'reason': str(error)})
        return 0
    count = 0
    for folder in folders:
        if container_names and not container_names.fullmatch(folder.name):
            continue
        relative = f'{directory}/{folder.name}/{filename}'
        try:
            if no_links(folder).is_dir():
                table = within(project, relative)
                if table.is_file():
                    count += sum(1 for _ in _active_rows(_read_file(table), ()))
        except (OSError, ValueError) as error:
            errors.append({'source': relative, 'reason': str(error)})
    return count


def _inspect_u7tdevcx(project, errors):
    """Read confirmed STARTER / SINAMICS devices and drive objects from ``u7tdevcx``.

    Generic non-STARTER rows (for example synthetic relation targets with
    unrelated ``OBJTYP`` values) are ignored unless they carry a known STARTER
    ``OBJTYP`` or confirmed SINAMICS/STARTER attributes in ``HATTRIB1.DBF``.
    """
    obj_path = within(project, 'hOmSave7/u7tdevcx/HOBJECT1.DBF')
    attr_path = within(project, 'hOmSave7/u7tdevcx/HATTRIB1.DBF')
    if not obj_path.is_file():
        return [], False, []

    attr_values = defaultdict(list)
    attr_starter_hit = False
    tables_meta = []
    if attr_path.is_file():
        try:
            attr_rows, attr_sha = _read_dbf_dicts(
                attr_path, ('ATTRIID', 'ATTFORMAT', 'STRINGVAL'), required_columns=('IDA',)
            )
            tables_meta.append({
                'source': 'hOmSave7/u7tdevcx/HATTRIB1.DBF',
                'sha256': attr_sha,
                'active_rows': len(attr_rows),
            })
            for row in attr_rows:
                val = row.get('STRINGVAL') or ''
                if val:
                    attr_values[_parse_int(row.get('IDA'))].append(val)
                    if _STARTER_ATTR_RE.search(val):
                        attr_starter_hit = True
        except (OSError, ValueError) as error:
            errors.append({'source': 'hOmSave7/u7tdevcx/HATTRIB1.DBF', 'reason': str(error)})

    try:
        obj_rows, obj_sha = _read_dbf_dicts(
            obj_path, ('UNITID', 'UNITTYP', 'NAME', 'CEXTTYPE'), required_columns=('ID', 'OBJTYP')
        )
        tables_meta.append({
            'source': 'hOmSave7/u7tdevcx/HOBJECT1.DBF',
            'sha256': obj_sha,
            'active_rows': len(obj_rows),
        })
    except (OSError, ValueError) as error:
        errors.append({'source': 'hOmSave7/u7tdevcx/HOBJECT1.DBF', 'reason': str(error)})
        return [], attr_starter_hit, tables_meta

    devices = []
    drive_objects_by_cu = defaultdict(list)
    known_type_hit = False
    for row in obj_rows:
        obj_id = _parse_int(row.get('ID'))
        obj_type = _parse_int(row.get('OBJTYP'))
        unit_id = _parse_int(row.get('UNITID'))
        unit_type = _parse_int(row.get('UNITTYP'))
        name = row.get('NAME') or ''
        if obj_type in STARTER_KNOWN_OBJTYPS:
            known_type_hit = True
        if obj_type == STARTER_DEVICE_OBJTYP:
            attrs = attr_values.get(obj_id, [])
            mlfb = _extract_drive_mlfb(name) or next(
                (code for text in attrs if (code := _extract_drive_mlfb(text))), ''
            )
            devices.append({
                'id': obj_id,
                'name': name,
                'order_number': mlfb,
                'unit_id': unit_id,
                'drive_objects': [],
            })
        elif obj_type == STARTER_DO_OBJTYP and unit_type == STARTER_DEVICE_OBJTYP:
            drive_objects_by_cu[unit_id].append(name or f'DO_{obj_id}')

    for device in devices:
        device['drive_objects'] = drive_objects_by_cu.get(device['id'], [])

    # Different UNITIDs, a common catalog model and the same axis labels also
    # occur on separate drives. Keep the ObjectManager records individually.
    confirmed = bool(known_type_hit or attr_starter_hit)
    return (devices if confirmed else []), confirmed, tables_meta


def _inspect_pvr_drives(project, errors):
    """Read STARTER drive summary rows from ``pvr/UMCPROJ.DBF`` and ``pvr/S7RESOFF.DBF``."""
    markers = []
    pvr_drives = []
    tables_meta = []

    umcproj = within(project, 'pvr/UMCPROJ.DBF')
    if umcproj.is_file():
        try:
            data = _read_file(umcproj)
            count = sum(1 for _ in _active_rows(data, ()))
            if count > 0:
                markers.append('PVR_UMCPROJ')
                tables_meta.append({
                    'source': 'pvr/UMCPROJ.DBF',
                    'sha256': hashlib.sha256(data).hexdigest(),
                    'active_rows': count,
                })
        except (OSError, ValueError) as error:
            errors.append({'source': 'pvr/UMCPROJ.DBF', 'reason': str(error)})

    s7resoff = within(project, 'pvr/S7RESOFF.DBF')
    if s7resoff.is_file():
        try:
            rows, sha = _read_dbf_dicts(
                s7resoff, ('DRIVENAME', 'DRIVETYPE', 'DRIVEVERS', 'DRIVEPZD')
            )
            tables_meta.append({
                'source': 'pvr/S7RESOFF.DBF',
                'sha256': sha,
                'active_rows': len(rows),
            })
            seen_pvr = set()
            for row in rows:
                name = row.get('DRIVENAME') or ''
                dtype = row.get('DRIVETYPE') or ''
                raw_ver = row.get('DRIVEVERS') or ''
                pzd = row.get('DRIVEPZD') or ''
                if not (name or dtype):
                    continue
                # Only identical named summaries can be folded together.
                dedup_key = (name.casefold(), dtype.casefold(), raw_ver.casefold(), pzd.casefold())
                if name and dedup_key in seen_pvr:
                    continue
                if name:
                    seen_pvr.add(dedup_key)
                pvr_drives.append({
                    'name': name,
                    'drive_type': dtype,
                    'version': _format_drive_version(raw_ver),
                    'raw_version': raw_ver,
                    'pzd': pzd,
                    'order_number': '',
                    'drive_objects': [],
                })
            if pvr_drives:
                markers.append('PVR_S7RESOFF')
        except (OSError, ValueError) as error:
            errors.append({'source': 'pvr/S7RESOFF.DBF', 'reason': str(error)})

    return markers, pvr_drives, tables_meta


def _merge_starter_drives(pvr_drives, u7_devices):
    """Combine summaries only when the same device name is unique in both tables."""
    merged = [dict(drive) for drive in pvr_drives]
    pvr_names = Counter(drive['name'].casefold() for drive in merged)
    device_names = Counter(device['name'].casefold() for device in u7_devices)
    matching = {drive['name'].casefold(): drive for drive in merged
                if drive['name'] and pvr_names[drive['name'].casefold()] == 1}
    for drive in merged:
        if not drive['name']:
            drive['name'] = drive['drive_type']
    for device in u7_devices:
        name = device['name'].casefold()
        drive = matching.get(name) if device_names[name] == 1 else None
        if drive is None:
            drive = {'name': device['name'] or device['order_number'] or f"Device_{device['id']}",
                     'drive_type': '', 'version': '', 'raw_version': '', 'pzd': '',
                     'order_number': '', 'drive_objects': []}
            merged.append(drive)
        drive.update(starter_object_id=device['id'], starter_unit_id=device['unit_id'],
                     order_number=device['order_number'] or drive['order_number'],
                     drive_objects=list(device['drive_objects']) or drive['drive_objects'])
    return merged


def _inspect_hw_only_drives(project, errors):
    """Detect GSD/GSDML drives configured only in PROFIBUS/PROFINET HW Config."""
    found = []
    seen = set()
    for domain in ('s7hslntx', 's7hdevnx'):
        obj_rel = f'hOmSave7/{domain}/HOBJECT1.DBF'
        obj_path = within(project, obj_rel)
        if not obj_path.is_file():
            continue
        attrs_by_id = defaultdict(list)
        attr_rel = f'hOmSave7/{domain}/HATTRIB1.DBF'
        attr_path = within(project, attr_rel)
        if attr_path.is_file():
            try:
                attr_rows, _ = _read_dbf_dicts(
                    attr_path, ('STRINGVAL',), required_columns=('IDA',)
                )
                for row in attr_rows:
                    val = row.get('STRINGVAL') or ''
                    if val:
                        attrs_by_id[_parse_int(row.get('IDA'))].append(val)
            except (OSError, ValueError) as error:
                errors.append({'source': attr_rel, 'reason': str(error)})
        try:
            obj_rows, _ = _read_dbf_dicts(
                obj_path, ('NAME', 'CEXTTYPE'), required_columns=('ID', 'OBJTYP')
            )
        except (OSError, ValueError) as error:
            errors.append({'source': obj_rel, 'reason': str(error)})
            continue

        for row in obj_rows:
            obj_id = _parse_int(row.get('ID'))
            name = row.get('NAME') or ''
            ext = row.get('CEXTTYPE') or ''
            texts = [name, ext, *attrs_by_id.get(obj_id, ())]
            matched_text = next((t for t in texts if t and _HW_DRIVE_TEXT_RE.search(t)), None)
            if not matched_text:
                continue
            mlfb = next((code for t in texts if (code := _extract_drive_mlfb(t))), '')
            key = (domain, obj_id)
            if key in seen:
                continue
            seen.add(key)
            found.append({
                'id': obj_id,
                'name': name or mlfb or matched_text,
                'domain': domain,
                'order_number': mlfb,
                'hint': matched_text,
            })
    return found


def inspect_classic_project(descriptor):
    """Classify a Classic STEP 7 ``.s7p`` or legacy STARTER ``.mcp`` project offline.

    Parameters
    ----------
    descriptor : str | Path
        Path to the ``.s7p`` or ``.mcp`` descriptor file. Symlinks and junctions
        are rejected via ``no_links``.

    Returns
    -------
    dict
        Read-only classification report containing ``kind`` (``PLC_ONLY``,
        ``PLC_AND_STARTER``, ``STARTER_ONLY``, ``PLC_WITH_HW_DRIVES``),
        capability flags (PLC presence can be unknown), discovered PLC stations/counts, STARTER drive
        records, HW-Config-only drive references, evidence markers, and any
        non-fatal per-table parse errors.
    """
    descriptor = no_links(Path(descriptor))
    suffix = descriptor.suffix.lower()
    if suffix not in ('.s7p', '.mcp') or not descriptor.is_file():
        raise ValueError('CLASSIC_PROJECT_DESCRIPTOR_REQUIRED')

    if suffix == '.mcp':
        embedded = is_embedded_u7_mcp(descriptor)
        magic = _read_mcp_magic(descriptor)
        if is_wincc_mcp(descriptor) or not any(magic.startswith(sig) for sig in _STARTER_JET_MAGICS):
            raise ValueError('CLASSIC_PROJECT_DESCRIPTOR_REQUIRED')
        return {
            'schema': SCHEMA,
            'kind': 'STARTER_ONLY',
            'legacy_mcp_only': not embedded,
            'has_plc': False,
            'has_starter': True,
            'has_wincc_flex': False, 'wincc_flex_projects': [], 'wincc_flex_markers': [],
            'has_hw_drives': False,
            'plc_stations': [],
            'plc_block_count': 0,
            'plc_source_count': 0,
            'starter_drives': [],
            'hw_drives': [],
            'starter_markers': ['U7_MCP' if embedded else 'LEGACY_MCP'],
            'errors': [],
        }

    project = descriptor.parent
    errors = []
    panels, flex_markers = _inspect_hmies(project, errors)
    starter_markers = []

    u7_dir = within(project, 'u7')
    if u7_dir.is_dir():
        try:
            if any(
                entry.is_file() and not entry.is_symlink() and entry.suffix.lower() == '.mcp'
                for entry in u7_dir.iterdir()
            ):
                starter_markers.append('U7_MCP')
        except OSError as error:
            errors.append({'source': 'u7', 'reason': str(error)})

    pvr_markers, pvr_drives, _ = _inspect_pvr_drives(project, errors)
    starter_markers.extend(pvr_markers)

    u7_devices, u7_confirmed, _ = _inspect_u7tdevcx(project, errors)
    if u7_confirmed:
        starter_markers.append('U7TDEVCX')

    starter_drives = _merge_starter_drives(pvr_drives, u7_devices)
    has_starter = bool(starter_markers)

    plc_errors = []
    plc_stations, plc_block_count, plc_source_count = _inspect_plc_evidence(project, plc_errors)
    errors.extend(plc_errors)
    has_plc = bool(plc_stations or plc_block_count or plc_source_count)
    if not has_plc and plc_errors:
        has_plc = None

    hw_drives = [] if has_starter else _inspect_hw_only_drives(project, errors)
    has_hw_drives = bool(hw_drives)

    if has_plc is None:
        kind = 'UNDETERMINED'
    elif has_starter and not has_plc:
        kind = 'STARTER_ONLY'
    elif has_starter and has_plc:
        kind = 'PLC_AND_STARTER'
    elif not has_starter and has_hw_drives:
        kind = 'PLC_WITH_HW_DRIVES'
    else:
        kind = 'PLC_ONLY'

    return {
        'schema': SCHEMA,
        'kind': kind,
        'legacy_mcp_only': False,
        'has_plc': has_plc,
        'has_starter': has_starter,
        'has_wincc_flex': any(p['sql_db_version'] for p in panels),
        'wincc_flex_projects': panels, 'wincc_flex_markers': flex_markers,
        'has_hw_drives': has_hw_drives,
        'plc_stations': plc_stations,
        'plc_block_count': plc_block_count,
        'plc_source_count': plc_source_count,
        'starter_drives': starter_drives,
        'hw_drives': hw_drives,
        'starter_markers': list(dict.fromkeys(starter_markers)),
        'errors': errors,
    }


# A boot page is evidence of an MDF candidate only. The worker must check the
# HMI schema after attaching the isolated pair, never the source.
_BACKUP = re.compile(r'(?:\.backup\d*)+(?:_log\.ldf|\.hmi)$', re.I)
_PROJECT = re.compile(r'PROJECT_([0-9]+)', re.I)


def is_backup_hmi(path):
    name = Path(path).name.casefold()
    return bool(_BACKUP.search(name) or '.backup' in name)


def is_ambiguous_backup_hmi(path):
    name = Path(path).name.casefold()
    return name.endswith(('.hmi','.ldf')) and '.backup' in name and not _BACKUP.search(name)


def is_embedded_hmies_hmi(path):
    p = Path(path)
    if (p.suffix.lower() != '.hmi' or not _PROJECT.fullmatch(p.parent.name)
            or p.parent.parent.name.lower() != 'hmies'):
        return False
    try:
        return any(f.suffix.lower() == '.s7p' and f.is_file() for f in p.parents[2].iterdir())
    except OSError:
        return True


def mdf_candidate(buf, size):
    if len(buf) < 0x14000 or size < 0x14000 or size % 8192:
        return None
    for page, kind in ((0, 15), (9, 13)):
        base = page * 8192
        if (buf[base:base+2] != bytes([1, kind])
                or struct.unpack_from('<IH', buf, base + 32) != (page, 1)):
            return None
    if struct.unpack_from('<H', buf, 0x13ffe)[0] == 96:
        return struct.unpack_from('<HH', buf, 0x12064)


def hmi_versions(path):
    path = Path(path)
    if path.suffix.lower() == '.hmi' and not is_backup_hmi(path):
        try:
            with shared_read(path) as stream:
                return mdf_candidate(stream.read(0x14000), path.stat().st_size)
        except (OSError, ValueError):
            return None


def is_wincc_flex_hmi(path):
    return hmi_versions(path) is not None


def flex_panel(path, number=None):
    p = no_links(path)
    version, created = hmi_versions(p) or (None, None)
    logs = [no_links(f) for f in p.parent.iterdir()
            if f.name.casefold() == (p.stem + '_log.ldf').casefold() and f.is_file()]
    return dict(number=number, path=str(p), log_path=str(logs[0]) if len(logs) == 1 else None,
                sql_db_version=version, dbi_create_version=created, station_links=[],
                errors=(['ambiguous_log'] if len(logs) > 1 else []) + ([] if version else ['invalid_mdf']))


def _inspect_hmies(project, errors):
    """Join station keys in their own domains. PRONR, object ID and TOI can all differ."""
    panels, markers = [], []
    try:
        es = within(project, 'HmiEs')
        if not es.is_dir():
            return panels, markers
        dirs = sorted((int(m[1]), f) for f in es.iterdir() if (m := _PROJECT.fullmatch(f.name)) and f.is_dir())
    except (OSError, ValueError) as exc:
        errors.append(dict(source='HmiEs', reason=str(exc)))
        return panels, markers
    if not dirs:
        return panels, markers

    def rows(rel, columns):
        try:
            path = within(project, rel)
            data = _read_file(path)
            if len(data) > 29 and data[29] not in _DBF_ENCODINGS:
                errors.append(dict(source=rel, reason='unknown_dbf_encoding'))
            records, _ = _read_dbf_dicts(path, (), required_columns=columns.split())
            return [{k: (v.strip('\x00 ') if k in ('NAME', 'STRINGVAL', 'INAME') else _parse_int(v, None))
                     for k, v in row.items()} for row in records]
        except (OSError, ValueError) as exc:
            errors.append(dict(source=rel, reason=str(exc)))
            return []

    stations = rows('HmiEs/S7UTAHS.DBF', 'PRONR TYPE INAME ID')
    links = rows('HmiEs/S7LINKS.DBF', 'SOT SOI RID TOT TOI TUT TUI')
    objects = rows('hOmSave7/wcf_stax/HOBJECT1.DBF', 'OBJTYP ID UNITTYP UNITID NAME')
    attrs = rows('hOmSave7/wcf_stax/HATTRIB1.DBF', 'IDA ATTRIID STRINGVAL')
    fields = {4098:'station_class', 111313:'model', 111314:'version', 111315:'profile', 111053:'xdb'}
    for number, folder in dirs:
        try:
            files = [p for p in no_links(folder).iterdir() if p.is_file()]
            for p in files:
                if is_ambiguous_backup_hmi(p):
                    errors.append(dict(source=p.name, reason='ambiguous_backup'))
            active = [p for p in files if p.name.lower() == folder.name.lower()+'.hmi']
            if len(active) != 1:
                reason = 'ambiguous_panel' if active else 'missing_panel'
                errors.append(dict(source=folder.name, reason=reason))
                markers.append(dict(number=number, error=reason))
                continue
            panel = flex_panel(active[0], number)
        except (OSError, ValueError) as exc:
            errors.append(dict(source=folder.name, reason=str(exc)))
            markers.append(dict(number=number, error='unreadable_panel'))
            continue
        paths = panel['station_links']
        for s in stations:
            if (s['PRONR'], s['TYPE'], s['INAME']) != (number, 19798128, 'Device-Station') or s['ID'] is None:
                continue
            for link in links:
                if (link['SOT'], link['SOI'], link['RID'], link['TOT']) != (s['TYPE'], s['ID'], 19798183, 19798113):
                    continue
                target = tuple(link[k] for k in ('TOT','TOI','TUT','TUI'))
                for obj in objects:
                    if None in target or tuple(obj[k] for k in ('OBJTYP','ID','UNITTYP','UNITID')) != target:
                        continue
                    item = dict(station=obj['NAME'], station_id=obj['ID'], device_id=s['ID'])
                    for a in attrs:
                        if a['IDA'] == obj['ID'] and a['ATTRIID'] in fields:
                            key = fields[a['ATTRIID']]
                            if key in item and item[key] != a['STRINGVAL']:
                                panel['errors'].append('ambiguous_station_link')
                            item[key] = a['STRINGVAL']
                    paths.append(item)
        if len(paths) == 1:
            panel.update(paths[0])
        else:
            panel['errors'].append('ambiguous_station_link' if paths else 'missing_station_link')
        errors.extend(dict(source=folder.name, reason=e) for e in panel['errors'])
        markers.append(dict(number=number, file=active[0].name))
        panels.append(panel)
    return panels, markers
