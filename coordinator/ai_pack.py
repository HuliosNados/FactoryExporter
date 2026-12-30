"""Portable AI Knowledge Pack exporter for Factory Exporter libraries.

Transforms a verified read-only Factory Exporter FTS5 index snapshot (TIA Portal,
STEP 7 Classic, HMI, and linked PDF schematics/manuals) into clean, human-named
files ready for 1M-context AI workspaces and Flash-tier models (strictly up to
15 files and 100 MiB by default, no ZIP archives, no hashes or UUIDs).

Three-layer export architecture (`mode='full'`, default for multi-file chats):
- Layer A (Core & Navigation, always compact so it fits in a 1M-token window):
  `00_ИНСТРУКЦИЯ_И_ПРОМПТ.md` (system prompt, routing map, protected/missing
  block coverage gaps, per-file token estimates), `01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md`
  (TIA AML + Classic HW/NetPro + HMI connections + auto-extracted Drives/Motors
  summary), `02_ТЕГИ_И_СИМВОЛЫ.md` (PLC tags, Classic `SYMBOLS.csv` with human
  CPU names, compact DB directory), `05_СВЯЗИ_XREF_СВОДКА.md` (call tree,
  shared DBs, cross-linked `I/O ↔ PLC ↔ HMI ↔ PDF page` XREF, `NETWORK_INDEX`),
  and `06_СХЕМЫ_ОГЛАВЛЕНИЕ_И_ИНДЕКС.md` (master schematic TOC & lookup indexes).
- Layer B (Full Domain Sources): `03_ЛОГИКА_ПЛК.md`, `04_БЛОКИ_ДАННЫХ_DB.md`,
  `07_HMI_ЭКРАНЫ_И_СКРИПТЫ.md` (with `Enabling`/`Visibility`/`Appearance`
  animations, `TextList`, `VBScript`), `08_HMI_ВСЕ_ТЕГИ.md` (grouped by
  `TagTable` with scaling, multiplex & tag events), and isolated
  `09_XREF_ПОСТРОЧНЫЙ.csv` (Classic `CROSS_REFERENCE_DERIVED.csv`).
- Layer C (Schematics & PDFs, dynamically packed to obey `<= max_files` and
  `<= max_bytes`): `10_СХЕМА_<Name>.md` (cleaned page text, excess PDFs merged
  into `<NN>_ДОП_ДОКУМЕНТЫ_PDF.md`) plus optional verified read-only copies of
  original `.pdf` files when `attach_source_pdfs=True`.

Single-file mode (`mode='light'` / `'single'`) writes one combined `<Name>.md`
file inside `<library>/Chat/<Name>/`.

Design invariants:
- Reads engineering sources and indexes without modifying them. Writes Chat
  ownership metadata separately in `Catalog/chat_exports.json`.
- Output may be placed outside the library root OR inside a named subfolder of
  `<library>/Chat/` alongside `Indexes/`.
- Never hardcodes user paths or production equipment identifiers.
"""

from __future__ import annotations

from collections import defaultdict
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable
import xml.etree.ElementTree as ET

from .chat_publication import publish_chat_pack
from .file_identity import change_signature
from .files import digest, source_path, within
from .pack_catalog import Catalog, CatalogError
from .pack_documents import Documents
from . import pack_index
from .starter_catalog import (
    bico_values_equivalent,
    decode_ascii_param_array,
    describe_bico_source,
    enrich_param_description,
    format_enum_value,
    format_firmware_version,
    format_ipv4_from_indexed,
    is_readonly_param,
    is_trivial_bico_target,
    param_base_key,
    parse_starter_device_xml_metadata,
)

PACK_SCHEMA = 'factory-ai-knowledge-pack-v4'
CHAT_SUBDIR = 'Chat'
DEFAULT_MAX_BYTES = 100 * 1024 * 1024  # 100 MiB default budget
DEFAULT_MAX_FILES = 15
APPROX_BYTES_PER_TOKEN = 3.2  # Conservative mixed RU/EN/code UTF-8 ratio
CONTEXT_1M_TOKENS = 1_000_000

_SIEMENS_TYPE_RE = re.compile(r'<((?:SW|Hmi)\.[A-Za-z0-9_.]+)\b')
_PLC_ADDR_RE = re.compile(
    r'^%?(?:P?[IQM]|E|A)(?:[BWD])?\d+(?:\.\d+)?$|^%?DB\d+\.DB[XWDB]\d+(?:\.\d+)?$',
    re.IGNORECASE,
)
_DB_NUM_RE = re.compile(r'%?DB(\d+)\b', re.IGNORECASE)
_SIEMENS_ORDER_RE = re.compile(
    r'\b(?:6ES7|6SL3|6AV2|6SE6|6EP1|6GK7|6FX\d|6RA\d|1PH8|1LE1|1FK7|1FT7|1XP8|3RT\d|3RV\d|3RH\d)'
    r'[\s-]?[0-9A-Z]{3,6}-[0-9A-Z]{4,6}(?:-[0-9A-Z]{2,6})?\b'
)
_DRIVE_MOTOR_RE = re.compile(
    r'\b(?:(?:6SL3|6SE6|6RA\d|6FX\d|1PH\d|1LE\d|1FK\d|1FT\d|1LA\d)[0-9A-Z-]*|'
    r'(?:S120|G120|G130|G150|CU320|CU240|CU250|SINAMICS|MICROMASTER|SIMODRIVE|FC302|VLT)\b)',
    re.IGNORECASE,
)
_OBJ_HASH_RE = re.compile(r'/(o_[0-9a-f]{16,})/', re.IGNORECASE)
_IP_RE = re.compile(
    r'\b(?:10|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.(?:\d{1,3})\.(?:\d{1,3})\b'
)
_SCHEM_IO_RE = re.compile(
    r'\b(?:(?:P?[EA]W|P?[IQ]W|P?[IQ]D|ED|AD)\d{1,4}|(?:[IQEA])\d{1,3}\.[0-7])\b'
)
_EPLAN_TAG_RE = re.compile(
    r'(?:(?<=[\s(,;:/])|^)-[A-Z0-9]{1,5}[A-Z]\d{1,3}(?:-[A-Z0-9]+)?(?=\b|[:\s),;./])'
)
_WINDOWS_RESERVED_RE = re.compile(r'^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)', re.I)
_ARRAY_RE = re.compile(r'^Array\[(-?\d+)\.\.(-?\d+)\]\s+of\s+(.+)$', re.I)
_STRING_RE = re.compile(r'^W?String(?:\[(\d+)\])?$', re.I)
_AWL_HEADER_RE = re.compile(
    r'^\s*(ORGANIZATION_BLOCK|FUNCTION_BLOCK|FUNCTION|DATA_BLOCK|TYPE)\s+([^\r\n:]+)',
    re.IGNORECASE | re.MULTILINE,
)
_PREFERRED_CULTURES = ('ru-RU', 'en-US', 'en-GB', 'de-DE', 'it-IT')

# Exporter-internal diagnostic files excluded from engineering sources.
# Note: STEP7_PROTECTED.CSV and STEP7_MANUAL_REQUIRED.CSV are parsed separately
# as explicit coverage-gap inventories rather than dropped or dumped raw.
_NOISE_CSV_NAMES = frozenset({
    'ENCODING_REPORT.CSV',
    'BLOCK_EXPORT_STATUS.CSV',
    'STEP7_EXCEPTIONS.CSV',
    'STEP7_IDENTITY_CONFLICTS.CSV',
    'PROGRAM_STRUCTURE_REVERSE.CSV',  # Redundant mirror of PROGRAM_STRUCTURE.csv
})
_NOISE_TXT_NAMES = frozenset({
    'STDOUT.TXT',
    'STDERR.TXT',
    'CONTENT_ID.TXT',
    'EXPORT_ERRORS.TXT',
    'EXPORT_LOG.TXT',
    'EXPORT_SUMMARY.TXT',
    'DERIVED_INDEX_SUMMARY.TXT',
    'SOURCE_SIGNATURE.TXT',
    'STEP7_RECOVERY_LOG.TXT',
})


def _local(tag: str) -> str:
    """Return the XML local tag name without any `{namespace}` prefix."""
    return tag.rsplit('}', 1)[-1] if '}' in tag else tag


def safe_folder_name(display_name: str, fallback: str = 'Export') -> str:
    """Convert a system/project display name into a clean Windows folder/file name."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', ' ', str(display_name or '').strip())
    text = re.sub(r'\s+', ' ', text).strip(' .')
    if not text or _WINDOWS_RESERVED_RE.match(text):
        text = fallback
    return text[:96].strip(' .') or fallback


def chat_root(catalog: Catalog) -> Path:
    """Return the dedicated `<library_root>/Chat` directory alongside `Indexes/`."""
    return within(catalog.root, CHAT_SUBDIR)


def default_chat_destination(catalog: Catalog, display_name: str) -> Path:
    """Return the preferred Chat path before checking for publication conflicts."""
    return chat_root(catalog) / safe_folder_name(display_name)


def _md_escape(value: Any) -> str:
    """Escape text for safe inclusion inside a Markdown table cell."""
    text = str(value if value is not None else '')
    text = re.sub(r'\s+', ' ', text).strip()
    return text.replace('|', '\\|')


def _normalize_addr(addr: str | None) -> str:
    """Normalize a Siemens logical address for cross-reference matching."""
    if not addr:
        return ''
    text = str(addr).strip().upper()
    if text.startswith('%'):
        text = text[1:]
    return re.sub(r'\s+', '', text)


def _best_multilingual_text(
    element: ET.Element | None,
    *,
    cultures: tuple[str, ...] = _PREFERRED_CULTURES,
    include_alt: bool = False,
) -> str:
    """Extract the best localized non-empty string from a Siemens MultilingualText node."""
    if element is None:
        return ''
    by_culture: dict[str, str] = {}
    fallback = ''
    for item in element.iter():
        if _local(item.tag) != 'MultilingualTextItem':
            continue
        culture = ''
        text_val = ''
        for child in item.iter():
            loc = _local(child.tag)
            if loc == 'Culture' and child.text:
                culture = child.text.strip()
            elif loc == 'Text':
                raw_txt = ' '.join(t.strip() for t in child.itertext() if t and t.strip())
                if raw_txt:
                    text_val = raw_txt
        if text_val:
            text_val = re.sub(r'\s+', ' ', text_val).strip()
            if culture and culture not in by_culture:
                by_culture[culture] = text_val
            if not fallback:
                fallback = text_val
    primary = ''
    primary_culture = ''
    for pref in cultures:
        if by_culture.get(pref):
            primary = by_culture[pref]
            primary_culture = pref
            break
    if not primary:
        return fallback
    if include_alt and primary_culture == 'ru-RU':
        alt = by_culture.get('en-US') or by_culture.get('en-GB') or by_culture.get('it-IT') or ''
        if alt and alt.casefold() != primary.casefold() and len(alt) <= 80:
            return f'{primary} ({alt})'
    return primary


def _find_direct_composition(parent: ET.Element, comp_name: str) -> ET.Element | None:
    for child in parent:
        if _local(child.tag) == 'ObjectList':
            for item in child:
                if item.attrib.get('CompositionName') == comp_name:
                    return item
    return None


def _attr_map(element: ET.Element) -> dict[str, str]:
    result: dict[str, str] = {}
    for child in element:
        if _local(child.tag) == 'AttributeList':
            for attr in child:
                key = _local(attr.tag)
                if attr.text is not None and attr.text.strip():
                    result[key] = attr.text.strip()
            break
    return result


def _link_map(element: ET.Element) -> dict[str, str]:
    result: dict[str, str] = {}
    for child in element:
        if _local(child.tag) == 'LinkList':
            for link in child:
                key = _local(link.tag)
                for sub in link:
                    if _local(sub.tag) == 'Name' and sub.text and sub.text.strip():
                        result[key] = sub.text.strip()
                        break
            break
    return result


# ---------------------------------------------------------------------------
# Siemens AutomationML (TIA Portal) & STEP 7 Classic Hardware/Hierarchy parsers
# ---------------------------------------------------------------------------

def parse_hardware_aml(xml_text: str) -> dict[str, Any]:
    """Parse Siemens AutomationML hardware export into stations, racks, I/O ranges, and parameters."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        return {'error': f'AML_PARSE_ERROR: {exc}', 'stations': [], 'subnets': []}

    subnets: list[dict[str, str]] = []
    stations: list[dict[str, Any]] = []

    def element_attrs(elem: ET.Element) -> dict[str, str]:
        attrs: dict[str, str] = {}
        for child in elem:
            if _local(child.tag) == 'Attribute':
                name = child.attrib.get('Name', '')
                val = ''
                for sub in child:
                    if _local(sub.tag) == 'Value' and sub.text:
                        val = sub.text.strip()
                        break
                if name and val:
                    attrs[name] = val
        return attrs

    def collect_addresses(elem: ET.Element) -> list[str]:
        addrs: list[str] = []
        for sub in elem.iter():
            if _local(sub.tag) == 'Attribute':
                aname = sub.attrib.get('Name', '')
                if aname in ('NetworkAddress', 'IPAddress', 'SubnetMask', 'RouterAddress'):
                    for v in sub:
                        if _local(v.tag) == 'Value' and v.text and v.text.strip():
                            val = v.text.strip()
                            label = 'IP' if aname in ('NetworkAddress', 'IPAddress') else aname
                            entry = f'{label}={val}'
                            if entry not in addrs:
                                addrs.append(entry)
        return addrs

    def collect_module_io_and_params(elem: ET.Element) -> tuple[str, list[str]]:
        io_ranges: list[str] = []
        params: list[str] = []
        io_tags: list[str] = []
        for sub in elem:
            sloc = _local(sub.tag)
            if sloc == 'ExternalInterface':
                ref = sub.attrib.get('RefBaseClassPath', '')
                if ref.endswith('/Tag'):
                    tattrs = element_attrs(sub)
                    addr = tattrs.get('LogicalAddress', '')
                    if addr:
                        io_tags.append(addr)
            elif sloc == 'InternalElement':
                sattrs = element_attrs(sub)
                if not sattrs.get('TypeIdentifier'):
                    for aelem in sub.iter():
                        if _local(aelem.tag) != 'InternalElement':
                            continue
                        aa = element_attrs(aelem)
                        if 'StartAddress' in aa:
                            io_type = aa.get('IoType', '')
                            prefix = 'I' if io_type.lower().startswith('in') else ('Q' if io_type.lower().startswith('out') else '')
                            start = aa['StartAddress']
                            length = aa.get('Length', '')
                            rng = f'{prefix}{start}' + (f' ({length}B)' if length else '')
                            if rng not in io_ranges:
                                io_ranges.append(rng)
        attrs = element_attrs(elem)
        for key in ('FirmwareVersion', 'InputDelay', 'MeasurementType', 'TransferAreaName', 'DeviceName'):
            if attrs.get(key):
                params.append(f'{key}={attrs[key]}')
        if io_tags:
            io_ranges.append(f'{io_tags[0]}..{io_tags[-1]} ({len(io_tags)} тегов)')
        return '; '.join(io_ranges), params

    def walk_modules(node: ET.Element, depth: int, modules: list[dict[str, Any]]) -> None:
        for child in node:
            if _local(child.tag) != 'InternalElement':
                continue
            attrs = element_attrs(child)
            type_id = attrs.get('TypeIdentifier', '')
            pos = attrs.get('PositionNumber', '')
            name = child.attrib.get('Name', '')
            direct_addrs: list[str] = []
            for sub in child:
                if _local(sub.tag) == 'Attribute' and sub.attrib.get('Name') in (
                    'NetworkAddress', 'IPAddress',
                ):
                    for v in sub:
                        if _local(v.tag) == 'Value' and v.text and v.text.strip():
                            direct_addrs.append(v.text.strip())
                elif _local(sub.tag) == 'InternalElement':
                    sattrs = element_attrs(sub)
                    if not sattrs.get('TypeIdentifier'):
                        for a in collect_addresses(sub):
                            if a.startswith('IP='):
                                direct_addrs.append(a[3:])
            io_range, params = collect_module_io_and_params(child)
            if type_id or direct_addrs or io_range or params:
                clean_id = type_id
                if clean_id.startswith('OrderNumber:'):
                    clean_id = clean_id[len('OrderNumber:'):]
                elif clean_id.startswith('GSD:'):
                    clean_id = clean_id[len('GSD:'):]
                modules.append({
                    'depth': depth,
                    'slot': pos,
                    'name': name,
                    'type_id': clean_id,
                    'addresses': sorted(set(direct_addrs)),
                    'io_range': io_range,
                    'params': params,
                })
            walk_modules(child, depth + 1, modules)

    for hier in root.iter():
        if _local(hier.tag) != 'InstanceHierarchy':
            continue
        for proj_elem in hier:
            if _local(proj_elem.tag) != 'InternalElement':
                continue
            for item in proj_elem:
                if _local(item.tag) != 'InternalElement':
                    continue
                attrs = element_attrs(item)
                item_name = item.attrib.get('Name', '')
                item_type = attrs.get('Type', '')
                type_id = attrs.get('TypeIdentifier', '')
                if item_type in ('Ethernet', 'Profibus', 'MPI') or (
                    not type_id and any(
                        _local(c.tag) == 'ExternalInterface' and 'Subnet' in c.attrib.get('Name', '')
                        for c in item
                    )
                ):
                    subnets.append({'name': item_name, 'type': item_type or 'Subnet'})
                    continue
                modules: list[dict[str, Any]] = []
                walk_modules(item, 0, modules)
                all_ips = sorted(set(
                    a[3:] for a in collect_addresses(item) if a.startswith('IP=')
                ))
                stations.append({
                    'name': item_name,
                    'type_id': type_id,
                    'ips': all_ips,
                    'modules': modules,
                })
    return {'stations': stations, 'subnets': subnets}


def parse_classic_hardware_json(json_text: str) -> dict[str, Any] | None:
    """Parse Factory Exporter `STEP7_HARDWARE_NETWORK.json` into racks, slots, subnets, and systems."""
    try:
        data = json.loads(json_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or 'station_hardware' not in data:
        return None

    subnets = [
        {'name': s.get('name') or s.get('default_name') or '', 'type': s.get('type') or ''}
        for s in data.get('netpro_subnets', ())
        if isinstance(s, dict)
    ]
    net_systems = [
        {'name': ns.get('name') or '', 'kind': ns.get('kind') or ''}
        for ns in data.get('network_systems', ())
        if isinstance(ns, dict)
    ]

    stations: list[dict[str, Any]] = []
    for st_entry in data.get('station_hardware', ()):
        if not isinstance(st_entry, dict):
            continue
        st_obj = st_entry.get('station') or {}
        st_name = st_obj.get('name') or 'Station'
        st_family = st_obj.get('station_family') or ''
        racks_out: list[dict[str, Any]] = []
        for rk_entry in st_entry.get('racks', ()):
            rk_obj = rk_entry.get('rack') or {}
            rk_name = rk_obj.get('name') or 'Rack'
            hints = (rk_obj.get('catalog_label_hints') or {}).get('values') or []
            mods_out: list[dict[str, Any]] = []
            for mod in sorted(
                rk_entry.get('modules', ()),
                key=lambda m: (m.get('module_slot') if isinstance(m.get('module_slot'), int) else 999, m.get('name', '')),
            ):
                m_hints = (mod.get('catalog_label_hints') or {}).get('values') or []
                order = mod.get('order_number') or mod.get('external_type') or ', '.join(m_hints[:2])
                params_raw = mod.get('parameters') or {}
                param_items: list[str] = []
                for pk, pv in list(params_raw.items())[:12]:
                    if isinstance(pv, dict) and 'value' in pv:
                        param_items.append(f'{pk}={pv["value"]}')
                    elif isinstance(pv, (str, int, float, bool)):
                        param_items.append(f'{pk}={pv}')
                mods_out.append({
                    'slot': str(mod.get('module_slot', '')),
                    'name': mod.get('name') or '',
                    'order': order,
                    'params': ', '.join(param_items),
                })
            racks_out.append({
                'name': rk_name,
                'hints': ', '.join(hints[:2]),
                'modules': mods_out,
            })
        stations.append({
            'name': st_name,
            'family': st_family,
            'racks': racks_out,
        })

    return {
        'subnets': subnets,
        'network_systems': net_systems,
        'stations': stations,
        'limits': list(data.get('limits') or ()),
    }


def parse_classic_hierarchy_json(json_text: str) -> list[dict[str, str]]:
    """Parse Factory Exporter `STEP7_HIERARCHY.json` into controller/drive program entries."""
    try:
        data = json.loads(json_text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []
    out: list[dict[str, str]] = []
    for prog in data.get('Programs', ()):
        if not isinstance(prog, dict):
            continue
        out.append({
            'station': str(prog.get('StationName') or ''),
            'controller': str(prog.get('ControllerDisplay') or prog.get('ModuleName') or ''),
            'program': str(prog.get('ProgramName') or ''),
            'order_number': str(prog.get('OrderNumber') or ''),
            'log_path': str(prog.get('ProgramLogPath') or ''),
            'status': str(prog.get('ModuleReadStatus') or ''),
        })
    return out


_STARTER_PASSPORT_BASE_NUMS = frozenset({
    2, 18, 100, 107, 200, 201, 206, 207, 208, 209, 210, 219,
    300, 301, 304, 305, 307, 308, 310, 311, 335,
    400, 404, 408, 601, 640, 840, 918, 922, 1070, 1080, 1082,
    1120, 1121, 1135, 1215, 1300, 1520, 1521, 2000, 2051, 9501, 9601,
})
_STARTER_NET_ARRAY_BASES = frozenset({'p8920', 'p8921', 'p8922', 'p8923'})
_STARTER_PARAM_NUM_RE = re.compile(r'^[pr](\d+)', re.I)


def _starter_param_base_number(param_label: str) -> int | None:
    """Extract numeric base parameter ID (e.g. ``'p1120[0]' -> 1120``) for prioritization."""
    match = _STARTER_PARAM_NUM_RE.match(str(param_label or '').strip())
    return int(match.group(1)) if match else None


def _is_starter_internal_array(base_num: int | None) -> bool:
    """Return True for SINAMICS OEM/CRC/trace/buffer parameter blocks that produce large noisy arrays."""
    if base_num is None:
        return False
    return (
        base_num == 199
        or 7600 <= base_num <= 7799
        or 8800 <= base_num <= 8999
        or 9660 <= base_num <= 9999
    )


def _fmt_val_unit(val: str, unit: str) -> str:
    """Join a parameter value and unit cleanly without duplicate spaces."""
    v = str(val or '').strip()
    u = str(unit or '').strip()
    if not v:
        return ''
    return f'{v} {u}'.strip() if u else v


def _build_starter_do_passport(
    device: str,
    drive_object: str,
    indexed_raw: dict[str, dict[int, str]],
    indexed_disp: dict[str, dict[int, str]],
    units: dict[str, str],
    *,
    total_params: int,
    changed_p_count: int,
) -> dict[str, Any]:
    """Assemble a concise 1-line hardware/motor/comm passport summary for one Drive Object."""
    def first_raw(base: str) -> str:
        bucket = indexed_raw.get(base)
        if not bucket:
            return ''
        if 0 in bucket and bucket[0]:
            return bucket[0]
        for k in sorted(bucket):
            if bucket[k]:
                return bucket[k]
        return ''

    def first_disp(base: str) -> str:
        bucket = indexed_disp.get(base)
        if not bucket:
            return ''
        if 0 in bucket and bucket[0]:
            return bucket[0]
        for k in sorted(bucket):
            if bucket[k]:
                return bucket[k]
        return ''

    def val_u(base: str) -> str:
        return _fmt_val_unit(first_raw(base), units.get(base, ''))

    fw_raw = first_raw('r18')
    firmware = format_firmware_version(fw_raw) if fw_raw else ''

    pu_code = first_raw('p201') or first_raw('r200')
    rated_power = val_u('r206')
    rated_current = val_u('r207')
    rated_voltage = val_u('r208')
    pu_ratings = ' / '.join(x for x in (rated_power, rated_voltage, rated_current) if x)
    power_unit = ' · '.join(x for x in (f'код {pu_code}' if pu_code and pu_code != '0' else '', pu_ratings) if x)

    motor_parts = [
        x for x in (
            val_u('p307'),
            val_u('p304'),
            val_u('p305'),
            val_u('p310'),
            val_u('p311'),
        ) if x and not x.startswith(('0 ', '0.0 '))
    ]
    motor_type = first_disp('p300')
    motor_code = first_raw('p301')
    motor_nameplate = ' / '.join(motor_parts)
    if motor_code and motor_code != '0':
        motor_nameplate = f'{motor_code}; {motor_nameplate}' if motor_nameplate else motor_code
    elif motor_type and not motor_type.startswith('0 '):
        motor_nameplate = f'{motor_type}; {motor_nameplate}' if motor_nameplate else motor_type

    enc_code = first_raw('p400')
    enc_ppr = first_raw('p408')
    enc_str = ''
    if enc_code and enc_code != '0':
        enc_str = f'Энк. {enc_code}' + (f' ({enc_ppr} PPR)' if enc_ppr and enc_ppr != '0' else '')
    temp_str = first_disp('p601')
    if temp_str.startswith('0 '):
        temp_str = ''
    brake_str = first_disp('p1215')
    if brake_str.startswith('0 '):
        brake_str = ''
    aux_hw = ' · '.join(x for x in (enc_str, temp_str, brake_str) if x)

    ctrl_mode = first_disp('p1300')
    lim_parts = []
    if first_raw('p640') and first_raw('p640') not in ('0', '0.0'):
        lim_parts.append(f'Imax={val_u("p640")}')
    if first_raw('p1082') and first_raw('p1082') not in ('0', '0.0'):
        lim_parts.append(f'nmax={val_u("p1082")}')
    ru, rd = first_raw('p1120'), first_raw('p1121')
    if ru or rd:
        lim_parts.append(f'ramp={ru or "?"}/{rd or "?"} s')
    ctrl_summary = ' · '.join(x for x in (ctrl_mode, ', '.join(lim_parts)) if x)

    telegram = first_disp('p922')
    pb_addr = first_raw('p918')
    ip_addr = format_ipv4_from_indexed(indexed_raw.get('p8921') or {})
    pn_station = decode_ascii_param_array(indexed_raw.get('p8920') or {})

    return {
        'device': device,
        'drive_object': drive_object,
        'firmware': firmware,
        'power_unit_code': pu_code,
        'rated_power': rated_power,
        'power_unit': power_unit,
        'motor_nameplate': motor_nameplate,
        'aux_hw': aux_hw,
        'control_summary': ctrl_summary,
        'telegram': telegram,
        'profibus_addr': pb_addr if pb_addr not in ('', '0') else '',
        'ip_address': ip_addr,
        'pn_station': pn_station,
        'total_params': total_params,
        'changed_p_count': changed_p_count,
    }


def parse_starter_summary_json(json_text: str) -> dict[str, Any] | None:
    """Parse verified ``STARTER_SUMMARY.json`` into normalized device and DCC summaries."""
    try:
        data = json.loads(json_text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or data.get('schema') != 'factory-starter-summary-v1':
        return None
    return {
        'export_mode': str(data.get('export_mode') or 'HYBRID_PLUS'),
        'devices_total': int(data.get('devices_total') or 0),
        'drive_objects_total': int(data.get('drive_objects_total') or 0),
        'parameters_total': int(data.get('parameters_total') or 0),
        'parameters_changed': int(data.get('parameters_changed') or 0),
        'bico_links_total': int(data.get('bico_links_total') or 0),
        'dcc_units_total': int(data.get('dcc_units_total') or 0),
        'topology_components_total': int(data.get('topology_components_total') or 0),
        'devices': [d for d in (data.get('devices') or ()) if isinstance(d, dict)],
        'dcc_units': [u for u in (data.get('dcc_units') or ()) if isinstance(u, dict)],
    }


def parse_starter_topology_json(json_text: str) -> list[dict[str, str]]:
    """Parse verified ``TOPOLOGY.json`` MLFB component records."""
    try:
        data = json.loads(json_text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict) or data.get('schema') != 'factory-starter-topology-v1':
        return []
    out: list[dict[str, str]] = []
    for comp in data.get('components') or ():
        if not isinstance(comp, dict):
            continue
        out.append({
            'device': str(comp.get('device') or '').strip(),
            'name': str(comp.get('name') or '').strip(),
            'component_type': str(comp.get('component_type') or comp.get('type') or '').strip(),
            'order_number': str(comp.get('order_number') or comp.get('mlfb') or '').strip(),
        })
    return out


def parse_starter_drive_params_csv(csv_text: str) -> dict[str, Any]:
    """Parse ``DRIVE_PARAMS.csv``, retaining passport, hardware summaries, and genuine ``p*`` changes.

    Applies SINAMICS catalog normalization on-the-fly so both newly exported and
    previously indexed packs drop read-only ``r*`` diagnostic noise, eliminate
    false-positive packed BICO diffs (e.g. ``1`` vs ``65536``), skip zero indexed
    tails on passport arrays, decode PROFINET IP/station arrays, and collapse
    large internal OEM/CRC/buffer arrays into single summary rows.
    """
    reader = csv.DictReader(io.StringIO(csv_text.lstrip('\ufeff')))
    total_count = 0
    changed_p_total = 0
    omitted_readonly_count = 0
    passport_rows: list[dict[str, str]] = []

    do_order: list[tuple[str, str]] = []
    do_seen: set[tuple[str, str]] = set()
    do_raw: dict[tuple[str, str], dict[str, dict[int, str]]] = defaultdict(lambda: defaultdict(dict))
    do_disp: dict[tuple[str, str], dict[str, dict[int, str]]] = defaultdict(lambda: defaultdict(dict))
    do_units: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
    do_totals: dict[tuple[str, str], int] = defaultdict(int)
    do_changed_p: dict[tuple[str, str], int] = defaultdict(int)

    # Group non-passport writable changes by (device, do, base) to collapse noisy internal arrays.
    changed_group_order: list[tuple[str, str, str]] = []
    changed_groups: dict[tuple[str, str, str], list[dict[str, str]]] = {}

    for r in reader:
        total_count += 1
        device = str(r.get('Device') or '').strip()
        do_name = str(r.get('DriveObject') or '').strip()
        param = str(r.get('Parameter') or '').strip()
        idx_raw = str(r.get('Index') or '0').strip()
        idx = int(idx_raw) if idx_raw.isdigit() else 0
        raw_name = str(r.get('Name') or '').strip()
        raw_val = str(r.get('Value') or '').strip()
        def_val = str(r.get('DefaultValue') or '').strip()
        raw_changed = str(r.get('Changed') or '').strip() == '1'
        raw_unit = str(r.get('Unit') or '').strip()
        source = str(r.get('Source') or '').strip()
        raw_xml = str(r.get('RawXmlValue') or '').strip()

        do_key = (device, do_name)
        if do_key not in do_seen:
            do_seen.add(do_key)
            do_order.append(do_key)
        do_totals[do_key] += 1

        base = param_base_key(param)
        base_num = _starter_param_base_number(param)
        readonly = is_readonly_param(param)
        name, unit = enrich_param_description(param, raw_name, raw_unit)
        disp_val = format_enum_value(param, raw_val)

        if readonly:
            if raw_changed:
                omitted_readonly_count += 1
            effective_changed = False
        elif raw_changed and bico_values_equivalent(raw_val, def_val, raw_xml):
            effective_changed = False
        else:
            effective_changed = raw_changed

        if effective_changed:
            changed_p_total += 1
            do_changed_p[do_key] += 1

        is_passport = base_num in _STARTER_PASSPORT_BASE_NUMS
        if is_passport or base in _STARTER_NET_ARRAY_BASES:
            do_raw[do_key][base][idx] = raw_val
            do_disp[do_key][base][idx] = disp_val
            if unit and base not in do_units[do_key]:
                do_units[do_key][base] = unit

        # PROFINET station name / IP octets are decoded directly into the hardware passport table.
        if base in _STARTER_NET_ARRAY_BASES:
            continue

        if not (effective_changed or is_passport):
            continue

        if is_passport and idx > 0 and not effective_changed and raw_val in ('', '0', '0.0'):
            continue

        row = {
            'device': device,
            'drive_object': do_name,
            'parameter': param,
            'index': str(idx),
            'base': base,
            'name': name,
            'value': disp_val,
            'default_value': def_val,
            'unit': unit,
            'changed': '1' if effective_changed else '0',
            'source': source,
        }
        if is_passport:
            passport_rows.append(row)
        else:
            gkey = (device, do_name, base)
            if gkey not in changed_groups:
                changed_group_order.append(gkey)
                changed_groups[gkey] = []
            changed_groups[gkey].append(row)

    changed_rows: list[dict[str, str]] = []
    collapsed_array_rows = 0
    for gkey in changed_group_order:
        group = changed_groups[gkey]
        base_num = _starter_param_base_number(gkey[2])
        should_collapse = (
            (len(group) > 6 and _is_starter_internal_array(base_num))
            or len(group) > 16
        )
        if should_collapse:
            collapsed_array_rows += len(group) - 1
            first = group[0]
            last = group[-1]
            sample_vals = ', '.join(r['value'] for r in group[:3] if r['value'])
            idx_span = f'{first["index"]}..{last["index"]}'
            changed_rows.append({
                'device': first['device'],
                'drive_object': first['drive_object'],
                'parameter': f'{first["base"]}[{idx_span}]',
                'name': first['name'],
                'value': f'({len(group)} изменённых индексов; напр.: {sample_vals})' if sample_vals else f'({len(group)} изменённых индексов)',
                'default_value': first['default_value'],
                'unit': first['unit'],
                'changed': '1',
                'source': first['source'],
            })
        else:
            changed_rows.extend(group)

    passports = [
        _build_starter_do_passport(
            dev,
            do_name,
            do_raw[(dev, do_name)],
            do_disp[(dev, do_name)],
            do_units[(dev, do_name)],
            total_params=do_totals[(dev, do_name)],
            changed_p_count=do_changed_p[(dev, do_name)],
        )
        for dev, do_name in do_order
    ]

    return {
        'total_count': total_count,
        'changed_p_total': changed_p_total,
        'omitted_readonly_count': omitted_readonly_count,
        'collapsed_array_rows': collapsed_array_rows,
        'passports': passports,
        'passport_rows': passport_rows,
        'changed_rows': changed_rows,
    }


def parse_starter_bico_csv(csv_text: str) -> list[dict[str, str]]:
    """Parse ``BICO_LINKS.csv`` into active, decoded SINAMICS BICO interconnection rows.

    Excludes trivial factory constants (``= 0`` / ``= 1``) and enriches each row
    with original English SINAMICS parameter names and decoded signal labels.
    """
    reader = csv.DictReader(io.StringIO(csv_text.lstrip('\ufeff')))
    out: list[dict[str, str]] = []
    for r in reader:
        param = str(r.get('Parameter') or '').strip()
        target = str(r.get('Target') or '').strip()
        raw_xml = str(r.get('RawXmlValue') or '').strip()
        if not (param or target):
            continue
        if is_trivial_bico_target(target, raw_xml):
            continue
        name, _ = enrich_param_description(param, str(r.get('Name') or '').strip(), '')
        out.append({
            'device': str(r.get('Device') or '').strip(),
            'drive_object': str(r.get('DriveObject') or '').strip(),
            'parameter': param,
            'name': name,
            'target': target,
            'decoded': describe_bico_source(target, raw_xml),
            'raw_xml': raw_xml,
            'decoded_by_com': str(r.get('DecodedByCom') or '').strip(),
        })
    return out


def _render_starter_markdown(
    scope_label: str,
    selected_projects: list[dict[str, Any]],
    starter_summary_by_proj: dict[str, dict[str, Any]],
    starter_params_by_proj: dict[str, dict[str, Any]],
    starter_bico_by_proj: dict[str, list[dict[str, str]]],
    starter_xml_meta_by_proj: dict[str, dict[str, dict[str, Any]]] | None = None,
    *,
    mode_norm: str,
) -> tuple[str, bool]:
    """Render compact, high-signal Markdown for Siemens STARTER drives, passports, BICO, and ``p*`` settings."""
    lines: list[str] = [f'# Привода Siemens STARTER (паспорта, уставки p*, BICO-связи и DCC) — {scope_label}', '']
    has_content = False
    max_params = 400 if mode_norm == 'light' else 12000
    max_bico = 300 if mode_norm == 'light' else 5000
    xml_meta_map = starter_xml_meta_by_proj or {}

    for proj in selected_projects:
        pid = proj['project_pack_id']
        pname = proj['display_name']
        summary = starter_summary_by_proj.get(pid)
        params_pack = starter_params_by_proj.get(pid)
        bicos = starter_bico_by_proj.get(pid) or []
        xml_meta = xml_meta_map.get(pid) or {}
        if not (summary or params_pack or bicos):
            continue
        has_content = True
        lines.append(f'## Проект STARTER: {pname}')
        lines.append('')

        dev_meta_by_name: dict[str, dict[str, Any]] = {}
        if summary:
            for d in summary.get('devices') or ():
                dn = str(d.get('name') or d.get('folder') or '').strip()
                if dn:
                    dev_meta_by_name[dn] = d
            changed_p = params_pack['changed_p_total'] if params_pack else summary['parameters_changed']
            total_p = params_pack['total_count'] if params_pack else summary['parameters_total']
            lines.append(
                f'- **Устройств:** {summary["devices_total"]} · **DO:** {summary["drive_objects_total"]} · '
                f'**Изменённых уставок p\\* / всего параметров:** {changed_p} / {total_p} · '
                f'**Активных BICO-связей:** {len(bicos)} · **DCC-схем:** {summary["dcc_units_total"]}'
            )
            lines.append('')

        passports = (params_pack or {}).get('passports') or []
        if passports:
            lines.append(f'### Паспорта приводов (железо, номиналы, двигатель, связь — {len(passports)} DO)')
            lines.append('')
            lines.append('| Привод | DO | Модель / Семейство | Адрес / IP | ПЧ (код / номинал) | Двигатель (шильдик) | Энкодер / Датчик / Тормоз | Режим / Пределы / Рампы | Телеграмма / FW |')
            lines.append('|---|---|---|---|---|---|---|---|---|')
            for pp in passports:
                dname = pp['device']
                sdev = dev_meta_by_name.get(dname) or {}
                xm = xml_meta.get(dname) or {}
                model = (
                    str(sdev.get('output_type_name') or '')
                    or str(xm.get('output_type_name') or '')
                    or str(sdev.get('external_type_name') or '')
                    or str(sdev.get('type_name') or '')
                    or 'SINAMICS'
                )
                bus_addr = str(sdev.get('bus_address') or xm.get('bus_address') or pp.get('profibus_addr') or '')
                addr_parts = []
                if bus_addr:
                    addr_parts.append(f'Bus {bus_addr}')
                if pp.get('ip_address'):
                    addr_parts.append(pp['ip_address'])
                if pp.get('pn_station'):
                    addr_parts.append(pp['pn_station'])
                addr_col = ', '.join(addr_parts) or '—'
                comm_fw = ' · '.join(x for x in (pp.get('telegram') or '', pp.get('firmware') or '') if x) or '—'
                lines.append(
                    f'| `{_md_escape(dname)}` | `{_md_escape(pp["drive_object"])}` | '
                    f'{_md_escape(model)} | `{_md_escape(addr_col)}` | '
                    f'{_md_escape(pp["power_unit"] or "—")} | {_md_escape(pp["motor_nameplate"] or "—")} | '
                    f'{_md_escape(pp["aux_hw"] or "—")} | {_md_escape(pp["control_summary"] or "—")} | '
                    f'{_md_escape(comm_fw)} |'
                )
            lines.append('')

        if summary:
            dcc_units = summary.get('dcc_units') or []
            if dcc_units:
                lines.append('### DCC-схемы (Drive Control Charts)')
                lines.append('')
                lines.append('| Устройство | Имя DCC | Тип | Привязанный DO | База параметров |')
                lines.append('|---|---|---|---|---|')
                for u in dcc_units:
                    base = str(u.get('param_base')) if u.get('param_base') is not None else '—'
                    lines.append(
                        f'| `{_md_escape(u.get("device"))}` | `{_md_escape(u.get("name"))}` | '
                        f'{_md_escape(u.get("type_name") or u.get("type"))} | '
                        f'`{_md_escape(u.get("assigned_do"))}` | `{_md_escape(base)}` |'
                    )
                lines.append('')

        if bicos:
            shown_bico = bicos[:max_bico]
            lines.append(f'### Активные BICO-связи (показано {len(shown_bico)} из {len(bicos)}; константы 0/1 скрыты)')
            lines.append('')
            lines.append('| Устройство | DO | Параметр | Описание | Сигнал BICO | Расшифровка |')
            lines.append('|---|---|---|---|---|---|')
            for b in shown_bico:
                lines.append(
                    f'| `{_md_escape(b["device"])}` | `{_md_escape(b["drive_object"])}` | '
                    f'`{_md_escape(b["parameter"])}` | {_md_escape(b["name"])} | '
                    f'`{_md_escape(b["target"])}` | {_md_escape(b.get("decoded") or "")} |'
                )
            if len(bicos) > len(shown_bico):
                lines.append(f'\n*(Сокращено в режиме `{mode_norm}`: опущено {len(bicos) - len(shown_bico)} BICO-строк.)*')
            lines.append('')

        if params_pack:
            combined_rows = [*params_pack['passport_rows'], *params_pack['changed_rows']]
            shown_rows = combined_rows[:max_params]
            total_all = params_pack['total_count']
            lines.append(
                f'### Паспортные параметры и изменённые уставки p\\* '
                f'(показано {len(shown_rows)} из {len(combined_rows)} значимых; всего в CSV {total_all}; '
                f'диагностические r\\* без изменений и пустые хвосты массивов исключены)'
            )
            lines.append('')
            if shown_rows:
                lines.append('| Устройство | DO | Параметр | Описание | Значение | По умолч. | Ед. | Изм. |')
                lines.append('|---|---|---|---|---|---|---|---|')
                for r in shown_rows:
                    chg = 'Да' if r['changed'] == '1' else ''
                    lines.append(
                        f'| `{_md_escape(r["device"])}` | `{_md_escape(r["drive_object"])}` | '
                        f'`{_md_escape(r["parameter"])}` | {_md_escape(r["name"])} | '
                        f'`{_md_escape(r["value"])}` | `{_md_escape(r["default_value"])}` | '
                        f'{_md_escape(r["unit"])} | {chg} |'
                    )
                if len(combined_rows) > len(shown_rows):
                    lines.append(
                        f'\n*(Сокращено в режиме `{mode_norm}`: опущено {len(combined_rows) - len(shown_rows)} изменённых параметров.)*'
                    )
            lines.append('')

    return '\n'.join(lines), has_content


def parse_classic_symbol_line(line: str) -> dict[str, str] | None:
    """Parse a fixed-width STEP 7 ASC record."""
    if len(line) < 40 or not re.match(r'^\d{3}', line):
        return None
    symbol, address = line[4:28].strip(), line[28:40].strip()
    if not symbol or not address:
        return None
    return {'symbol': symbol, 'address': address, 'data_type': line[40:50].strip(),
            'comment': line[50:].strip()}


def parse_classic_symbols_csv(csv_text: str, source_label: str) -> list[dict[str, str]]:
    """Parse STEP 7 Classic `stored_symbols/*/SYMBOLS.csv`."""
    rows: list[dict[str, str]] = []
    reader = csv.DictReader(io.StringIO(csv_text.lstrip('\ufeff')))
    for r in reader:
        sym = (r.get('symbol') or '').strip()
        addr = (r.get('address_iec') or r.get('address_local') or '').strip()
        dtype = (r.get('data_type') or '').strip()
        comment = (r.get('comment') or '').strip()
        if sym or addr:
            rows.append({
                'program': source_label,
                'symbol': sym,
                'address': re.sub(r'\s+', ' ', addr),
                'data_type': dtype,
                'comment': comment,
            })
    return rows


def _io_addr_variants(addr: str | None) -> set[str]:
    """Return normalized IEC + German mnemonics (`I↔E`, `Q↔A`) for cross-layer matching."""
    norm = _normalize_addr(addr)
    if not norm:
        return set()
    variants = {norm}
    for src, dst in (
        ('PEW', 'PIW'), ('PIW', 'PEW'),
        ('PAW', 'PQW'), ('PQW', 'PAW'),
        ('PED', 'PID'), ('PID', 'PED'),
        ('PAD', 'PQD'), ('PQD', 'PAD'),
        ('PEB', 'PIB'), ('PIB', 'PEB'),
        ('PAB', 'PQB'), ('PQB', 'PAB'),
        ('EW', 'IW'), ('IW', 'EW'),
        ('AW', 'QW'), ('QW', 'AW'),
        ('ED', 'ID'), ('ID', 'ED'),
        ('AD', 'QD'), ('QD', 'AD'),
        ('EB', 'IB'), ('IB', 'EB'),
        ('AB', 'QB'), ('QB', 'AB'),
    ):
        if norm.startswith(src) and len(norm) > len(src) and norm[len(src):].isdigit():
            variants.add(dst + norm[len(src):])
    # Single-bit I/E and Q/A addresses like I10.2 <-> E10.2
    if re.fullmatch(r'[IQEA]\d+\.\d+', norm):
        swap = {'I': 'E', 'E': 'I', 'Q': 'A', 'A': 'Q'}[norm[0]]
        variants.add(swap + norm[1:])
    return variants


def parse_tia_objects_jsonl(jsonl_text: str) -> dict[str, dict[str, str]]:
    """Parse TIA Openness `objects.jsonl` into `object_id -> parent/table/folder metadata`.

    Allows resolving each exported `Hmi.Tag.Tag` to its logical `TagTable` name
    (machine subsystem) and screens to their parent folder without reading extra files.
    """
    by_id: dict[str, dict[str, Any]] = {}
    for line in jsonl_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        oid = rec.get('object_id')
        if isinstance(oid, str) and oid:
            by_id[oid] = rec

    resolved: dict[str, dict[str, str]] = {}
    for oid, rec in by_id.items():
        attrs = rec.get('attributes') if isinstance(rec.get('attributes'), dict) else {}
        parent = by_id.get(rec.get('parent_id') or '', {})
        p_attrs = parent.get('attributes') if isinstance(parent.get('attributes'), dict) else {}
        p_type = str(parent.get('native_type') or '')
        p_name = str(p_attrs.get('Name') or '')
        resolved[oid] = {
            'name': str(attrs.get('Name') or ''),
            'native_type': str(rec.get('native_type') or ''),
            'parent_name': p_name,
            'parent_type': p_type,
        }
    return resolved


def parse_classic_program_instances_csv(csv_text: str) -> dict[str, dict[str, str]]:
    """Parse `STEP7_PROGRAM_INSTANCES.csv` mapping internal `p4_*`/`c4_*` IDs to human names."""
    out: dict[str, dict[str, str]] = {}
    reader = csv.DictReader(io.StringIO(csv_text.lstrip('\ufeff')))
    for r in reader:
        pid = (r.get('ProgramInstanceId') or '').strip()
        cid = (r.get('ControllerId') or '').strip()
        ctrl = (r.get('ControllerDisplay') or r.get('ModuleName') or '').strip()
        prog = (r.get('ProgramName') or '').strip()
        station = (r.get('StationName') or '').strip()
        order = (r.get('OrderNumber') or '').strip()
        log_path = (r.get('ProgramLogPath') or '').strip()
        sym_file = (r.get('SymbolFile') or '').strip()
        human = f'{ctrl} / {prog}' if (ctrl and prog and ctrl.casefold() != prog.casefold()) else (ctrl or prog)
        entry = {
            'program_id': pid,
            'controller_id': cid,
            'controller': ctrl,
            'program': prog,
            'station': station,
            'order_number': order,
            'log_path': log_path,
            'human_label': human,
        }
        if pid:
            out[pid] = entry
        if cid and cid not in out:
            out[cid] = entry
        if sym_file:
            sym_parent = Path(sym_file.replace('\\', '/')).parent.name
            if sym_parent and sym_parent not in out:
                out[sym_parent] = entry
    return out


def parse_classic_protected_csv(csv_text: str) -> list[dict[str, str]]:
    """Parse `STEP7_PROTECTED.csv` for Know-How Protected / Safety F-block coverage reporting."""
    rows: list[dict[str, str]] = []
    reader = csv.DictReader(io.StringIO(csv_text.lstrip('\ufeff')))
    for r in reader:
        blk = (r.get('Block') or '').strip()
        if not blk:
            continue
        rows.append({
            'controller': (r.get('ControllerDisplay') or r.get('Program') or '').strip(),
            'program': (r.get('Program') or '').strip(),
            'block': blk,
            'language': (r.get('Language') or '').strip(),
            'know_how': (r.get('KnowHowProtection') or '').strip(),
            'status': (r.get('Status') or '').strip(),
            'message': (r.get('Message') or '').strip(),
        })
    return rows


def parse_classic_manual_required_csv(csv_text: str) -> list[dict[str, str]]:
    """Parse `STEP7_MANUAL_REQUIRED.csv` for truncated or manual-review blocks."""
    rows: list[dict[str, str]] = []
    reader = csv.DictReader(io.StringIO(csv_text.lstrip('\ufeff')))
    for r in reader:
        blk = (r.get('Block') or '').strip()
        if not blk:
            continue
        rows.append({
            'controller': (r.get('ControllerDisplay') or r.get('Program') or '').strip(),
            'block': blk,
            'language': (r.get('Language') or '').strip(),
            'status': (r.get('Status') or '').strip(),
            'message': (r.get('Message') or '').strip(),
        })
    return rows


def parse_classic_block_metadata_csv(csv_text: str) -> list[dict[str, str]]:
    """Parse `BLOCK_METADATA.csv` for block language/protection inventory."""
    rows: list[dict[str, str]] = []
    reader = csv.DictReader(io.StringIO(csv_text.lstrip('\ufeff')))
    for r in reader:
        blk = (r.get('Block') or '').strip()
        if not blk:
            continue
        rows.append({
            'controller': (r.get('ControllerDisplay') or r.get('Program') or '').strip(),
            'block': blk,
            'language': (r.get('Language') or '').strip(),
            'bytes': (r.get('Bytes') or '').strip(),
            'know_how': (r.get('KnowHowProtection') or '').strip(),
        })
    return rows


# ---------------------------------------------------------------------------
# Siemens Openness PLC Tag, DB (with S7 Standard byte offsets), and Logic parsers
# ---------------------------------------------------------------------------

def _parse_plc_tag_element(child: ET.Element) -> dict[str, str]:
    attrs = _attr_map(child)
    comment = _best_multilingual_text(_find_direct_composition(child, 'Comment'))
    return {
        'name': attrs.get('Name', ''),
        'address': attrs.get('LogicalAddress', ''),
        'data_type': attrs.get('DataTypeName', ''),
        'comment': comment,
    }


def parse_plc_tag(xml_text: str) -> dict[str, str] | None:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    for child in root:
        if _local(child.tag) == 'SW.Tags.PlcTag':
            return _parse_plc_tag_element(child)
    return None


def parse_plc_tag_table(xml_text: str) -> list[dict[str, str]]:
    """Extract all PLC tags embedded inside a `SW.Tags.PlcTagTable` Openness XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    out: list[dict[str, str]] = []
    for elem in root.iter():
        if _local(elem.tag) == 'SW.Tags.PlcTag':
            item = _parse_plc_tag_element(elem)
            if item['name']:
                out.append(item)
    return out


def _s7_elementary_size(dtype: str) -> tuple[int, int, str] | None:
    """Return `(byte_size, alignment_bytes, db_prefix)` for S7-300/400 Standard DB layout."""
    norm = dtype.strip().lower()
    if norm == 'bool':
        return (0, 0, 'DBX')
    if norm in ('byte', 'char', 'sint', 'usint'):
        return (1, 1, 'DBB')
    if norm in ('int', 'uint', 'word', 's5time', 'date', 'wchar'):
        return (2, 2, 'DBW')
    if norm in ('dint', 'udint', 'dword', 'real', 'time', 'time_of_day', 'tod'):
        return (4, 2, 'DBD')
    if norm in ('lreal', 'lint', 'ulint', 'lword', 'date_and_time', 'dt', 'ltime'):
        return (8, 2, 'DBD')
    m_str = _STRING_RE.match(dtype.strip())
    if m_str:
        max_len = int(m_str.group(1)) if m_str.group(1) else 254
        is_w = dtype.strip().lower().startswith('w')
        return (4 + max_len * 2 if is_w else 2 + max_len, 2, 'DBB')
    m_arr = _ARRAY_RE.match(dtype.strip())
    if m_arr:
        lo, hi, elem_type = int(m_arr.group(1)), int(m_arr.group(2)), m_arr.group(3).strip()
        count = max(0, hi - lo + 1)
        sub = _s7_elementary_size(elem_type)
        if sub is not None:
            if sub[0] == 0:
                total_bytes = (count + 7) // 8
                return (total_bytes, 2, 'DBX')
            elem_bytes = sub[0]
            if elem_bytes >= 2 and elem_bytes % 2 == 1:
                elem_bytes += 1
            return (count * elem_bytes, 2, 'DBB')
    return None


def _parse_interface_members(
    section_elem: ET.Element,
    prefix: str = '',
    *,
    db_number: str = '',
    cursor: list[int] | None = None,
) -> list[dict[str, str]]:
    if cursor is None:
        cursor = [0, 0, 1]

    def flush_bits(align: int = 1) -> None:
        if cursor[1] > 0:
            cursor[0] += 1
            cursor[1] = 0
        if align >= 2 and cursor[0] % 2 == 1:
            cursor[0] += 1

    members: list[dict[str, str]] = []
    for child in section_elem:
        if _local(child.tag) != 'Member':
            continue
        mname = child.attrib.get('Name', '')
        dtype = child.attrib.get('Datatype', '')
        remanence = child.attrib.get('Remanence', '')
        full_name = f'{prefix}.{mname}' if prefix else mname
        start_val = ''
        comment = ''
        has_nested = any(_local(sub.tag) == 'Member' for sub in child)
        for sub in child:
            loc = _local(sub.tag)
            if loc == 'StartValue' and sub.text:
                start_val = sub.text.strip()
            elif loc == 'Comment':
                comment = _best_multilingual_text(sub)

        offset_str = ''
        if has_nested:
            flush_bits(2)
            if cursor[2] and db_number:
                offset_str = f'DB{db_number}.DBB{cursor[0]}'
            members.append({
                'name': full_name,
                'data_type': dtype,
                'offset': offset_str,
                'start_value': start_val,
                'remanence': remanence,
                'comment': comment,
            })
            members.extend(
                _parse_interface_members(child, full_name, db_number=db_number, cursor=cursor)
            )
            flush_bits(2)
        else:
            sz = _s7_elementary_size(dtype)
            if sz is None:
                cursor[2] = 0
            elif cursor[2]:
                byte_sz, align, db_pfx = sz
                if byte_sz == 0:
                    if db_number:
                        offset_str = f'DB{db_number}.DBX{cursor[0]}.{cursor[1]}'
                    cursor[1] += 1
                    if cursor[1] >= 8:
                        cursor[0] += 1
                        cursor[1] = 0
                else:
                    flush_bits(align)
                    if db_number:
                        offset_str = f'DB{db_number}.{db_pfx}{cursor[0]}'
                    cursor[0] += byte_sz
                    if align >= 2 and dtype.strip().lower().startswith(('array', 'string', 'wstring')):
                        flush_bits(2)
            members.append({
                'name': full_name,
                'data_type': dtype,
                'offset': offset_str,
                'start_value': start_val,
                'remanence': remanence,
                'comment': comment,
            })
    return members


def _extract_block_interface(
    block_elem: ET.Element,
    *,
    db_number: str = '',
) -> dict[str, list[dict[str, str]]]:
    sections: dict[str, list[dict[str, str]]] = {}
    for child in block_elem:
        if _local(child.tag) != 'AttributeList':
            continue
        for attr in child:
            if _local(attr.tag) == 'Interface':
                for sec in attr.iter():
                    if _local(sec.tag) == 'Section':
                        sname = sec.attrib.get('Name', 'Static')
                        parsed = _parse_interface_members(
                            sec,
                            db_number=db_number if sname == 'Static' else '',
                        )
                        if parsed:
                            sections[sname] = parsed
                break
    return sections


def parse_db_block(xml_text: str) -> dict[str, Any] | None:
    """Read DB or UDT fields and compute offsets for standard-addressed DBs."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    for child in root:
        loc = _local(child.tag)
        is_db = loc in ('SW.Blocks.GlobalDB', 'SW.Blocks.InstanceDB')
        if is_db or loc in ('SW.Types.PlcStruct', 'SW.Types.PlcType', 'SW.Types.UDT'):
            attrs = _attr_map(child)
            comment = _best_multilingual_text(_find_direct_composition(child, 'Comment'))
            title = _best_multilingual_text(_find_direct_composition(child, 'Title'))
            num = attrs.get('Number', '')
            is_optimized = attrs.get('MemoryLayout', '').lower() == 'optimized'
            sections = _extract_block_interface(
                child,
                db_number=num if is_db and not is_optimized else '',
            )
            return {
                'kind': loc.split('.')[-1],
                'name': attrs.get('Name', ''),
                'number': num,
                'instance_of': attrs.get('InstanceOfName', ''),
                'memory_layout': attrs.get('MemoryLayout', 'Standard' if is_db else ''),
                'title': title,
                'comment': comment,
                'sections': sections,
            }
    return None


def _format_access(access_elem: ET.Element) -> str:
    scope = access_elem.attrib.get('Scope', '')
    direct_components: list[str] = []
    for child in access_elem:
        loc = _local(child.tag)
        if loc == 'Component':
            cname = child.attrib.get('Name', '')
            if cname:
                direct_components.append(cname)
        elif loc == 'Symbol':
            parts: list[str] = []
            for comp in child:
                cloc = _local(comp.tag)
                if cloc == 'Component':
                    cname = comp.attrib.get('Name', '')
                    idx_parts: list[str] = []
                    for sub in comp:
                        if _local(sub.tag) == 'Access':
                            idx_parts.append(_format_access(sub))
                    if idx_parts:
                        cname = f'{cname}[{",".join(idx_parts)}]'
                    if cname:
                        parts.append(cname)
                elif cloc == 'Address':
                    parts.append(_format_raw_address(comp))
            sym = '.'.join(parts)
            if scope == 'LocalVariable' and sym:
                return f'#{sym}'
            return sym or '?'
        elif loc == 'Constant':
            val = ''
            ctype = ''
            for sub in child:
                sloc = _local(sub.tag)
                if sloc == 'ConstantValue' and sub.text is not None:
                    val = sub.text.strip()
                elif sloc == 'ConstantType' and sub.text:
                    ctype = sub.text.strip()
            if ctype and val and not val.startswith(f'{ctype}#'):
                if ctype in ('Time', 'Word', 'DWord', 'Byte', 'S5Time'):
                    return f'{ctype}#{val}'
            return val or '0'
        elif loc == 'Address':
            return _format_raw_address(child)
    if direct_components:
        sym = '.'.join(direct_components)
        return f'#{sym}' if scope == 'LocalVariable' else sym
    return '?'


def _format_raw_address(addr_elem: ET.Element) -> str:
    area = addr_elem.attrib.get('Area', '')
    bit_offset = addr_elem.attrib.get('BitOffset')
    block_num = addr_elem.attrib.get('BlockNumber')
    atype = addr_elem.attrib.get('Type', '')
    area_map = {
        'Input': 'I', 'Output': 'Q', 'Memory': 'M',
        'PeripheryInput': 'PI', 'PeripheryOutput': 'PQ',
        'DB': f'DB{block_num}.DB' if block_num else 'DB',
    }
    prefix = area_map.get(area, area)
    if bit_offset is not None and bit_offset.isdigit():
        bo = int(bit_offset)
        byte_i, bit_i = divmod(bo, 8)
        if atype == 'Bool':
            return f'%{prefix}{"X" if prefix.endswith("DB") else ""}{byte_i}.{bit_i}'
        size_ch = {'Byte': 'B', 'Word': 'W', 'Int': 'W', 'DWord': 'D', 'DInt': 'D', 'Real': 'D'}.get(atype, '')
        return f'%{prefix}{size_ch}{byte_i}'
    return f'%{prefix}'


def _decompile_flgnet(flgnet: ET.Element) -> tuple[list[str], set[str], set[str], list[str]]:
    """Decompile a Siemens LAD/FBD `<FlgNet>` graph into readable statements."""
    accesses: dict[str, str] = {}
    constant_uids: set[str] = set()
    parts: dict[str, dict[str, Any]] = {}
    calls: dict[str, dict[str, Any]] = {}

    for section in flgnet:
        sloc = _local(section.tag)
        if sloc == 'Parts':
            for item in section:
                iloc = _local(item.tag)
                uid = item.attrib.get('UId', '')
                if iloc == 'Access':
                    accesses[uid] = _format_access(item)
                    if item.attrib.get('Scope', '') in (
                        'LiteralConstant', 'TypedConstant', 'GlobalConstant', 'LocalConstant',
                    ):
                        constant_uids.add(uid)
                elif iloc == 'Part':
                    negated: set[str] = set()
                    tvals: dict[str, str] = {}
                    for sub in item:
                        sub_loc = _local(sub.tag)
                        if sub_loc == 'Negated':
                            negated.add(sub.attrib.get('Name', ''))
                        elif sub_loc == 'TemplateValue' and sub.text:
                            tvals[sub.attrib.get('Name', '')] = sub.text.strip()
                    parts[uid] = {
                        'name': item.attrib.get('Name', ''),
                        'negated': negated,
                        'templates': tvals,
                        'instance': None,
                    }
                    for sub in item:
                        if _local(sub.tag) == 'Instance':
                            parts[uid]['instance'] = _format_access(sub)
                elif iloc == 'Call':
                    call_info: dict[str, Any] = {
                        'name': '', 'block_type': '', 'instance': '',
                        'params': {}, 'uid': uid,
                    }
                    for sub in item:
                        if _local(sub.tag) == 'CallInfo':
                            call_info['name'] = sub.attrib.get('Name', '')
                            call_info['block_type'] = sub.attrib.get('BlockType', '')
                            for ci_sub in sub:
                                csloc = _local(ci_sub.tag)
                                if csloc == 'Instance':
                                    call_info['instance'] = _format_access(ci_sub)
                                elif csloc == 'Parameter':
                                    call_info['params'][ci_sub.attrib.get('Name', '')] = ci_sub.attrib.get('Section', '')
                    calls[uid] = call_info

    pin_sources: dict[tuple[str, str], list[tuple[str, ...]]] = defaultdict(list)
    pin_out_idents: dict[tuple[str, str], list[str]] = defaultdict(list)

    for section in flgnet:
        if _local(section.tag) != 'Wires':
            continue
        for wire in section:
            if _local(wire.tag) != 'Wire':
                continue
            nodes = list(wire)
            if not nodes:
                continue
            first = nodes[0]
            floc = _local(first.tag)
            if floc == 'Powerrail':
                for dest in nodes[1:]:
                    if _local(dest.tag) == 'NameCon':
                        pin_sources[(dest.attrib.get('UId', ''), dest.attrib.get('Name', ''))].append(('POWERRAIL',))
            elif floc == 'IdentCon':
                auid = first.attrib.get('UId', '')
                for dest in nodes[1:]:
                    if _local(dest.tag) == 'NameCon':
                        pin_sources[(dest.attrib.get('UId', ''), dest.attrib.get('Name', ''))].append(('IDENT', auid))
            elif floc == 'NameCon':
                suid = first.attrib.get('UId', '')
                spin = first.attrib.get('Name', '')
                for dest in nodes[1:]:
                    dloc = _local(dest.tag)
                    if dloc == 'NameCon':
                        duid = dest.attrib.get('UId', '')
                        dpin = dest.attrib.get('Name', '')
                        pin_sources[(duid, dpin)].append(('PIN', suid, spin))
                    elif dloc == 'IdentCon':
                        auid = dest.attrib.get('UId', '')
                        pin_sources[(suid, spin)].append(('IDENT', auid))
                        pin_out_idents[(suid, spin)].append(auid)

    reads: set[str] = set()
    writes: set[str] = set()
    called_blocks: list[str] = []

    def pin_ident(uid: str, pin: str) -> str | None:
        for src in pin_sources.get((uid, pin), []):
            if src[0] == 'IDENT':
                return accesses.get(src[1], '?')
        return None

    def is_powerrail(uid: str, pin: str) -> bool:
        srcs = pin_sources.get((uid, pin), [])
        return not srcs or all(s[0] == 'POWERRAIL' for s in srcs)

    def resolve_expr(uid: str, pin: str, visited: frozenset[str] = frozenset()) -> str:
        srcs = pin_sources.get((uid, pin), [])
        if not srcs:
            return 'TRUE'
        terms: list[str] = []
        for src in srcs:
            if src[0] == 'POWERRAIL':
                terms.append('TRUE')
            elif src[0] == 'IDENT':
                val = accesses.get(src[1], '?')
                if src[1] not in constant_uids:
                    reads.add(val)
                terms.append(val)
            elif src[0] == 'PIN':
                suid, spin = src[1], src[2]
                if suid in visited:
                    terms.append('...')
                    continue
                terms.append(eval_part_output(suid, spin, visited | {suid}))
        uniq = list(dict.fromkeys(terms))
        if len(uniq) > 1:
            uniq = [t for t in uniq if t != 'TRUE'] or ['TRUE']
        expr = uniq[0] if len(uniq) == 1 else '(' + ' OR '.join(uniq) + ')'
        part = parts.get(uid)
        if part and pin in part['negated'] and pin != 'operand':
            expr = f'NOT({expr})'
        return expr

    def eval_part_output(uid: str, spin: str, visited: frozenset[str]) -> str:
        if uid in calls:
            c = calls[uid]
            return f'{c["name"]}.{spin}'
        p = parts.get(uid)
        if not p:
            return '?'
        pname = p['name']
        pupper = pname.upper()
        neg = p['negated']

        if pname in ('Contact', 'PContact', 'NContact'):
            op = pin_ident(uid, 'operand') or '?'
            reads.add(op)
            if pname == 'PContact':
                op_expr = f'P_TRIG({op})'
            elif pname == 'NContact':
                op_expr = f'N_TRIG({op})'
            else:
                op_expr = f'NOT {op}' if 'operand' in neg else op
            if is_powerrail(uid, 'in'):
                return op_expr
            upstream = resolve_expr(uid, 'in', visited)
            return op_expr if upstream == 'TRUE' else f'({upstream} AND {op_expr})'

        if pname == 'Not':
            return f'NOT({resolve_expr(uid, "in", visited)})'

        if pname in ('A', 'O', 'X'):
            op_word = {'A': ' AND ', 'O': ' OR ', 'X': ' XOR '}[pname]
            in_pins = sorted(
                [k[1] for k in pin_sources if k[0] == uid and k[1].startswith('in')],
                key=lambda s: int(s[2:]) if s[2:].isdigit() else 0,
            )
            args = [resolve_expr(uid, ip, visited) for ip in in_pins]
            return '(' + op_word.join(args) + ')' if args else 'TRUE'

        cmp_ops = {'Eq': '==', 'Ne': '!=', 'Gt': '>', 'Lt': '<', 'Ge': '>=', 'Le': '<='}
        if pname in cmp_ops:
            a = resolve_expr(uid, 'in1', visited)
            b = resolve_expr(uid, 'in2', visited)
            cmp_expr = f'({a} {cmp_ops[pname]} {b})'
            if not is_powerrail(uid, 'pre'):
                pre = resolve_expr(uid, 'pre', visited)
                if pre != 'TRUE':
                    return f'({pre} AND {cmp_expr})'
            return cmp_expr

        if pupper in ('TON', 'TOF', 'TP', 'TONR'):
            inst = p.get('instance') or f'{pname}#{uid}'
            in_ex = resolve_expr(uid, 'IN', visited)
            pt_ex = resolve_expr(uid, 'PT', visited)
            return f'{pname}({inst}, IN={in_ex}, PT={pt_ex}).{spin}'

        if pupper in ('SR', 'RS') or pname in ('Coil', 'SCoil', 'RCoil', 'P_Coil', 'N_Coil'):
            return pin_ident(uid, 'operand') or f'{pname}#{uid}'

        if spin == 'eno':
            en_ex = resolve_expr(uid, 'en', visited)
            return f'{en_ex} AND {pname}_OK' if en_ex != 'TRUE' else f'{pname}_OK'
        return f'{pname}({uid}).{spin}'

    statements: list[str] = []
    pure_expr_parts = {'Contact', 'PContact', 'NContact', 'Not', 'A', 'O', 'X', 'Eq', 'Ne', 'Gt', 'Lt', 'Ge', 'Le'}

    for uid, p in parts.items():
        pname = p['name']
        pupper = pname.upper()
        if pname in pure_expr_parts:
            continue

        if pname in ('Coil', 'SCoil', 'RCoil', 'P_Coil', 'N_Coil'):
            op = pin_ident(uid, 'operand') or '?'
            writes.add(op)
            cond = resolve_expr(uid, 'in')
            if pname == 'Coil':
                statements.append(f'{op} := NOT({cond})' if 'operand' in p['negated'] else f'{op} := {cond}')
            elif pname == 'SCoil':
                statements.append(f'IF {cond} THEN SET {op}')
            elif pname == 'RCoil':
                statements.append(f'IF {cond} THEN RESET {op}')
            elif pname == 'P_Coil':
                statements.append(f'P_COIL({op}) := {cond}')
            elif pname == 'N_Coil':
                statements.append(f'N_COIL({op}) := {cond}')

        elif pupper in ('SR', 'RS'):
            op = pin_ident(uid, 'operand') or '?'
            writes.add(op)
            s_pin = 's' if (uid, 's') in pin_sources else ('S' if (uid, 'S') in pin_sources else 's1')
            r_pin = 'r1' if (uid, 'r1') in pin_sources else ('R1' if (uid, 'R1') in pin_sources else 'r')
            statements.append(f'{pupper}({op}: SET={resolve_expr(uid, s_pin)} | RESET={resolve_expr(uid, r_pin)})')

        elif pupper in ('TON', 'TOF', 'TP', 'TONR'):
            inst = p.get('instance') or f'{pname}#{uid}'
            in_ex = resolve_expr(uid, 'IN')
            pt_ex = resolve_expr(uid, 'PT')
            et = pin_ident(uid, 'ET')
            q = pin_ident(uid, 'Q')
            extras = []
            if q:
                writes.add(q)
                extras.append(f'Q=>{q}')
            if et:
                writes.add(et)
                extras.append(f'ET=>{et}')
            suffix = (', ' + ', '.join(extras)) if extras else ''
            statements.append(f'{pname}({inst}, IN={in_ex}, PT={pt_ex}{suffix})')

        elif pname == 'Move':
            en_ex = resolve_expr(uid, 'en') if not is_powerrail(uid, 'en') else 'TRUE'
            src_ex = resolve_expr(uid, 'in')
            outs = sorted(
                [k[1] for k in pin_sources if k[0] == uid and k[1].startswith('out')],
                key=lambda s: int(s[3:]) if s[3:].isdigit() else 0,
            )
            out_names = []
            for opin in outs:
                oname = pin_ident(uid, opin)
                if oname:
                    writes.add(oname)
                    out_names.append(oname)
            target = ', '.join(out_names) if out_names else '?'
            statements.append(f'IF {en_ex} THEN {target} := {src_ex}' if en_ex != 'TRUE' else f'{target} := {src_ex}')

        elif pname in ('Add', 'Sub', 'Mul', 'Div', 'Mod', 'Round', 'Trunc', 'Convert', 'Scale_X', 'Norm_X', 'Calculate'):
            en_ex = resolve_expr(uid, 'en') if not is_powerrail(uid, 'en') else 'TRUE'
            out_v = pin_ident(uid, 'out') or '?'
            if out_v != '?':
                writes.add(out_v)
            in_pins = sorted(
                [k[1] for k in pin_sources if k[0] == uid and k[1].startswith('in')],
                key=lambda s: int(s[2:]) if s[2:].isdigit() else 0,
            )
            in_vals = [resolve_expr(uid, ip) for ip in in_pins]
            op_sym = {'Add': ' + ', 'Sub': ' - ', 'Mul': ' * ', 'Div': ' / ', 'Mod': ' MOD '}.get(pname)
            rhs = op_sym.join(in_vals) if (op_sym and len(in_vals) >= 2) else f'{pname}({", ".join(in_vals)})'
            statements.append(f'IF {en_ex} THEN {out_v} := {rhs}' if en_ex != 'TRUE' else f'{out_v} := {rhs}')

        else:
            en_ex = resolve_expr(uid, 'en') if (uid, 'en') in pin_sources and not is_powerrail(uid, 'en') else 'TRUE'
            part_pins = [k[1] for k in pin_sources if k[0] == uid and k[1] not in ('en', 'eno')]
            param_strs: list[str] = []
            for pin_name in part_pins:
                out_auids = pin_out_idents.get((uid, pin_name))
                if out_auids:
                    for auid in out_auids:
                        val = accesses.get(auid, '?')
                        if auid not in constant_uids:
                            writes.add(val)
                        param_strs.append(f'{pin_name} => {val}')
                else:
                    param_strs.append(f'{pin_name} := {resolve_expr(uid, pin_name)}')
            inst = p.get('instance')
            hdr = f'{pname}' + (f'[{inst}]' if inst else '')
            call_str = f'{hdr}({", ".join(param_strs)})'
            if pname:
                called_blocks.append(f'SYS {pname}')
            statements.append(f'IF {en_ex} THEN {call_str}' if en_ex != 'TRUE' else call_str)

    for uid, c in calls.items():
        bname = c['name']
        btype = c['block_type']
        inst = c['instance']
        if bname:
            called_blocks.append(f'{btype} {bname}' + (f' [{inst}]' if inst else ''))
        en_ex = resolve_expr(uid, 'en') if not is_powerrail(uid, 'en') else 'TRUE'
        param_strs = []
        for pname, section in c['params'].items():
            if (uid, pname) not in pin_sources:
                continue
            if section in ('Output', 'Return'):
                val = pin_ident(uid, pname)
                if val:
                    writes.add(val)
                    param_strs.append(f'{pname} => {val}')
            else:
                val = resolve_expr(uid, pname)
                if section == 'InOut' and val != 'TRUE':
                    writes.add(val)
                param_strs.append(f'{pname} := {val}')
        header = f'CALL {btype} "{bname}"' + (f' (DB={inst})' if inst else '')
        call_line = f'{header}({", ".join(param_strs)})'
        statements.append(f'IF {en_ex} THEN {call_line}' if en_ex != 'TRUE' else call_line)

    if not statements and (parts or accesses):
        ops = ', '.join(sorted(set(accesses.values())))
        pnames = ', '.join(sorted(set(p['name'] for p in parts.values() if p['name'])))
        statements.append(f'[{pnames}] operands: {ops}')

    return statements, reads, writes, called_blocks


def _decompile_stl(stmt_list: ET.Element) -> tuple[list[str], set[str], set[str]]:
    lines: list[str] = []
    reads: set[str] = set()
    writes: set[str] = set()
    for stmt in stmt_list:
        if _local(stmt.tag) != 'StlStatement':
            continue
        op = ''
        operand = ''
        for child in stmt:
            loc = _local(child.tag)
            if loc == 'StlToken':
                op = child.attrib.get('Text', '')
            elif loc == 'Access':
                operand = _format_access(child)
        line = f'{op} {operand}'.strip()
        if line:
            lines.append(line)
            if operand:
                if op.upper() in ('=', 'S', 'R', 'T'):
                    writes.add(operand)
                else:
                    reads.add(operand)
    return lines, reads, writes


def _decompile_scl(st_elem: ET.Element) -> tuple[list[str], set[str], set[str]]:
    chunks: list[str] = []
    reads: set[str] = set()
    for child in st_elem:
        loc = _local(child.tag)
        if loc == 'Token':
            chunks.append(child.attrib.get('Text', ''))
        elif loc == 'Blank':
            num = int(child.attrib.get('Num', '1') or '1')
            chunks.append(' ' * min(num, 16))
        elif loc == 'NewLine':
            chunks.append('\n')
        elif loc == 'Access':
            op = _format_access(child)
            chunks.append(op)
            reads.add(op)
        elif loc == 'LineComment':
            for sub in child:
                if _local(sub.tag) == 'Text' and sub.text:
                    chunks.append('// ' + sub.text.strip())
    text = ''.join(chunks).strip()
    return ([ln.rstrip() for ln in text.splitlines()] if text else []), reads, set()


def parse_logic_block(xml_text: str) -> dict[str, Any] | None:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    block_elem = None
    block_kind = ''
    for child in root:
        loc = _local(child.tag)
        if loc in ('SW.Blocks.OB', 'SW.Blocks.FB', 'SW.Blocks.FC'):
            block_elem = child
            block_kind = loc.split('.')[-1]
            break
    if block_elem is None:
        return None

    attrs = _attr_map(block_elem)
    sections = _extract_block_interface(block_elem)
    block_title = _best_multilingual_text(_find_direct_composition(block_elem, 'Title'))
    block_comment = _best_multilingual_text(_find_direct_composition(block_elem, 'Comment'))

    networks: list[dict[str, Any]] = []
    all_calls: list[str] = []
    nw_index = 0
    for cu in block_elem.iter():
        if _local(cu.tag) != 'SW.Blocks.CompileUnit':
            continue
        nw_index += 1
        cu_attrs = _attr_map(cu)
        lang = cu_attrs.get('ProgrammingLanguage', attrs.get('ProgrammingLanguage', ''))
        nw_title = _best_multilingual_text(_find_direct_composition(cu, 'Title'))
        nw_comment = _best_multilingual_text(_find_direct_composition(cu, 'Comment'))

        stmts: list[str] = []
        reads: set[str] = set()
        writes: set[str] = set()
        calls: list[str] = []

        for sub in cu.iter():
            sloc = _local(sub.tag)
            if sloc == 'FlgNet':
                s, r, w, c = _decompile_flgnet(sub)
                stmts.extend(s)
                reads.update(r)
                writes.update(w)
                calls.extend(c)
                break
            if sloc == 'StatementList':
                s, r, w = _decompile_stl(sub)
                stmts.extend(s)
                reads.update(r)
                writes.update(w)
                break
            if sloc == 'StructuredText':
                s, r, w = _decompile_scl(sub)
                stmts.extend(s)
                reads.update(r)
                writes.update(w)
                break

        all_calls.extend(calls)
        networks.append({
            'number': nw_index,
            'language': lang,
            'title': nw_title,
            'comment': nw_comment,
            'statements': stmts,
            'reads': sorted(reads),
            'writes': sorted(writes),
            'calls': calls,
        })

    return {
        'kind': block_kind,
        'name': attrs.get('Name', ''),
        'number': attrs.get('Number', ''),
        'language': attrs.get('ProgrammingLanguage', ''),
        'title': block_title,
        'comment': block_comment,
        'interface': sections,
        'networks': networks,
        'calls': list(dict.fromkeys(all_calls)),
    }


# ---------------------------------------------------------------------------
# Siemens Openness HMI parsers
# ---------------------------------------------------------------------------

def _flex_text(translations):
    """Keep distinct translations and field placeholders without embedding source XML."""
    if isinstance(translations,str):
        translations = json.loads(translations or '{}')
    parts = []
    for key, item in (translations or {}).items():
        if isinstance(item, str):
            val = item
        elif isinstance(item, dict):
            val = item.get('text') or item.get('preview') or ''
        else:
            val = ''
        if val:
            parts.append(f'{key} {val}')
    return ' / '.join(parts)


def _flex_events(events):
    result = []
    for event in events:
        actions = []
        for call in event.get('calls',()):
            fname = (call.get('functionName') or call.get('FunctionId')
                     or call.get('HmiSystemFunctionNumber') or call.get('userScriptId'))
            args = [str(a.get('name') or a.get('NativeValue',a.get('Id'))) for a in call.get('arguments',())]
            if fname is None and not args:
                continue
            actions.append(str(fname)+'('+', '.join(args)+')')
        ev_names = [str(e) for e in (event.get('events') or ()) if e]
        if not ev_names and not actions:
            continue
        result.append('/'.join(ev_names or ['?'])+' → '+', '.join(actions))
    return result


def _flex_screen(screen, panel):
    controls, all_tags = [], set()
    stack = [screen]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.get('controls',())))
        dynamics = node.get('bindings',[])+node.get('animations',[])
        tags = sorted({panel+'/'+t['name'] for d in dynamics for t in d.get('tags',()) if t.get('name')})
        all_tags.update(tags)
        labels = [k+' '+_flex_text(v) for k,v in node.get('captions',{}).items()]
        animations = []
        for d in dynamics:
            props = d['properties']
            values = {k:props[k] for k in ('ParentProperties','Startvalue','Endvalue','VisibilityState',
                      'ControlEnableState','DynamicState','AppearanceDescriptions','AppearanceBitPosition') if k in props}
            animations.append(d['type']+' '+json.dumps(values,ensure_ascii=False,separators=(',',':')))
        events = _flex_events(node.get('events',()))
        if labels or events or animations or tags:
            controls.append(dict(kind=node.get('HmiSubType') or 'Object',tags=tags,events=events,
                                 label=' '.join(filter(None,[node.get('ObjName'),*labels])),animations=animations))
    return dict(name=screen.get('ObjName') or screen['Id'],number=str(screen.get('Number')),folder=panel,
                kind=screen.get('HmiSubType') or 'Screen',controls=controls,captions=[],tags=sorted(all_tags),flex=True)


def parse_hmi_connection(xml_text: str) -> dict[str, str] | None:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    for child in root:
        if _local(child.tag) == 'Hmi.Communication.Connection':
            attrs = _attr_map(child)
            return {
                'name': attrs.get('Name', ''),
                'driver': attrs.get('Driver', ''),
                'interface': attrs.get('InterfaceType', ''),
                'protocol': attrs.get('ProtocolId', ''),
                'online': attrs.get('Online', ''),
            }
    return None


def _extract_function_list_entries(node: ET.Element) -> list[str]:
    """Extract compact `Func(arg1, arg2)` entries from any HMI Event or Item XML node."""
    events: list[str] = []
    seen: set[str] = set()
    for elem in node.iter():
        if _local(elem.tag) != 'Hmi.Event.FunctionListEntry':
            continue
        eattrs = _attr_map(elem)
        fname = eattrs.get('Name', '')
        params: list[str] = []
        for p in elem.iter():
            if _local(p.tag) == 'Hmi.Event.FunctionListEntryParameter':
                pattrs = _attr_map(p)
                plinks = _link_map(p)
                pval = pattrs.get('Value', '') or plinks.get('Value', '')
                if not pval:
                    # Fallback to any non-AttributeList link target name
                    for lval in plinks.values():
                        if lval:
                            pval = lval
                            break
                if pval:
                    params.append(pval)
        if fname:
            ev = f'{fname}({", ".join(params)})' if params else fname
            if ev not in seen:
                seen.add(ev)
                events.append(ev)
    return events


def _parse_hmi_tag_element(child: ET.Element, *, tag_table: str = '') -> dict[str, Any]:
    attrs = _attr_map(child)
    links = _link_map(child)
    comment = _best_multilingual_text(_find_direct_composition(child, 'Comment'), include_alt=True)
    scaling = ''
    if attrs.get('LinearScaling', '').lower() == 'true':
        scaling = (
            f'PLC[{attrs.get("ScalingPlcLow", "0")}..{attrs.get("ScalingPlcHigh", "10")}]'
            f'->HMI[{attrs.get("ScalingHmiLow", "0")}..{attrs.get("ScalingHmiHigh", "100")}]'
        )
    tag_events: list[str] = []
    for ev_node in child.iter():
        if _local(ev_node.tag) == 'Hmi.Event.Event':
            ev_name = _attr_map(ev_node).get('Name', 'Event')
            entries = _extract_function_list_entries(ev_node)
            if entries:
                tag_events.append(f'{ev_name}: {"; ".join(entries)}')
    multiplex_parts: list[str] = []
    if attrs.get('UseMultiplexing', '').lower() == 'true':
        idx_tag = links.get('MultiplexTag', '')
        mpx_entries: list[str] = []
        for m_node in child.iter():
            if _local(m_node.tag) == 'Hmi.Tag.MultiplexEntry':
                ma = _attr_map(m_node)
                ml = _link_map(m_node)
                idx_val = ma.get('Index', ma.get('Value', ''))
                tgt = ml.get('Tag', ml.get('TargetTag', ''))
                if tgt:
                    mpx_entries.append(f'{idx_val}->{tgt}' if idx_val else tgt)
        if idx_tag or mpx_entries:
            sample = ', '.join(mpx_entries[:8]) + (f' …(+{len(mpx_entries) - 8})' if len(mpx_entries) > 8 else '')
            multiplex_parts.append(f'Multiplex(idx={idx_tag or "?"}: {sample})')
    return {
        'name': attrs.get('Name', ''),
        'address': attrs.get('LogicalAddress', ''),
        'data_type': links.get('DataType', attrs.get('Coding', '')),
        'hmi_type': links.get('HmiDataType', ''),
        'connection': links.get('Connection', ''),
        'persistency': attrs.get('Persistency', ''),
        'scaling': scaling,
        'start_value': attrs.get('StartValue', ''),
        'events': tag_events,
        'multiplex': '; '.join(multiplex_parts),
        'tag_table': tag_table,
        'comment': comment,
    }


def parse_hmi_tag(xml_text: str) -> dict[str, Any] | None:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    for child in root:
        if _local(child.tag) == 'Hmi.Tag.Tag':
            return _parse_hmi_tag_element(child)
    return None


def parse_hmi_tag_table(xml_text: str) -> list[dict[str, Any]]:
    """Extract all HMI tags embedded inside a `Hmi.Tag.TagTable` Openness XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    table_name = ''
    for child in root:
        if _local(child.tag) == 'Hmi.Tag.TagTable':
            table_name = _attr_map(child).get('Name', '')
            break
    out: list[dict[str, Any]] = []
    for elem in root.iter():
        if _local(elem.tag) == 'Hmi.Tag.Tag':
            item = _parse_hmi_tag_element(elem, tag_table=table_name)
            if item['name']:
                out.append(item)
    return out


def _extract_first_tag_name(node: ET.Element) -> str:
    for elem in node.iter():
        if _local(elem.tag) == 'Tag':
            for sub in elem:
                if _local(sub.tag) == 'Name' and sub.text and sub.text.strip():
                    return sub.text.strip()
    return ''


def _extract_screen_animations(item: ET.Element) -> tuple[list[str], list[str]]:
    """Extract Enabling, Visibility, and RangeAppearance animations from an HMI screen item."""
    anims: list[str] = []
    anim_tags: list[str] = []
    seen_anim: set[str] = set()

    for elem in item.iter():
        loc = _local(elem.tag)
        if loc == 'Hmi.Dynamic.SingleBitObjectEnablingAnimation':
            a = _attr_map(elem)
            tname = _extract_first_tag_name(elem)
            if tname:
                anim_tags.append(tname)
                bit = a.get('BitPosition', '0')
                enabled = a.get('ObjectEnabled', '')
                desc = f'Разрешение: `{tname}` (bit {bit}, enabled={enabled})'
                if desc not in seen_anim:
                    seen_anim.add(desc)
                    anims.append(desc)
        elif loc == 'Hmi.Dynamic.SingleBitVisibilityAnimation':
            a = _attr_map(elem)
            tname = _extract_first_tag_name(elem)
            if tname:
                anim_tags.append(tname)
                bit = a.get('BitPosition', '0')
                vis = a.get('Visible', '')
                desc = f'Видимость: `{tname}` (bit {bit}, visible={vis})'
                if desc not in seen_anim:
                    seen_anim.add(desc)
                    anims.append(desc)
        elif loc == 'Hmi.Dynamic.VisibilityAnimation':
            a = _attr_map(elem)
            tname = _extract_first_tag_name(elem)
            if tname:
                anim_tags.append(tname)
                lo = a.get('RangeFrom', a.get('LowerLimit', ''))
                hi = a.get('RangeTo', a.get('UpperLimit', ''))
                vis = a.get('Visible', '')
                rng = f'{lo}..{hi}' if (lo or hi) else '*'
                desc = f'Видимость: `{tname}` [{rng}] (visible={vis})'
                if desc not in seen_anim:
                    seen_anim.add(desc)
                    anims.append(desc)
        elif loc == 'Hmi.Dynamic.RangeAppearanceAnimation':
            tname = _extract_first_tag_name(elem)
            if tname:
                anim_tags.append(tname)
                ranges: list[str] = []
                for rng_el in elem.iter():
                    if _local(rng_el.tag) == 'Hmi.Dynamic.Range':
                        ra = _attr_map(rng_el)
                        lo = ra.get('LowerLimit', '')
                        hi = ra.get('UpperLimit', '')
                        bg = ra.get('BackColor', '')
                        fg = ra.get('ForeColor', '')
                        rng_s = lo if lo == hi else f'{lo}..{hi}'
                        col = f'bg({bg})' if bg else (f'fg({fg})' if fg else '')
                        if rng_s or col:
                            ranges.append(f'{rng_s}={col}' if col else rng_s)
                summary = '; '.join(ranges[:6]) + (f' …(+{len(ranges) - 6})' if len(ranges) > 6 else '')
                desc = f'Цвет: `{tname}` [{summary}]' if summary else f'Цвет: `{tname}`'
                if desc not in seen_anim:
                    seen_anim.add(desc)
                    anims.append(desc)
    return anims, anim_tags


def _extract_screen_item_details(item: ET.Element) -> dict[str, Any]:
    attrs = _attr_map(item)
    links = _link_map(item)
    kind = _local(item.tag).split('.')[-1]
    left = int(attrs['Left']) if attrs.get('Left', '').lstrip('-').isdigit() else None
    top = int(attrs['Top']) if attrs.get('Top', '').lstrip('-').isdigit() else None
    width = int(attrs['Width']) if attrs.get('Width', '').lstrip('-').isdigit() else 0
    height = int(attrs['Height']) if attrs.get('Height', '').lstrip('-').isdigit() else 0

    captions: list[str] = []
    seen_cap: set[str] = set()
    tags: list[str] = []
    seen_tag: set[str] = set()

    for elem in item.iter():
        loc = _local(elem.tag)
        if loc == 'MultilingualText':
            comp = elem.attrib.get('CompositionName', '')
            if comp in ('Text', 'TextOff', 'TextOn', 'Label', 'Title', 'ToolTipText'):
                txt = _best_multilingual_text(elem, include_alt=True)
                if comp == 'TextOn' and txt == 'Text' and captions:
                    continue
                if txt and txt not in seen_cap and len(txt) <= 220:
                    seen_cap.add(txt)
                    captions.append(txt)
        elif loc == 'Tag':
            for sub in elem:
                if _local(sub.tag) == 'Name' and sub.text and sub.text.strip():
                    tname = sub.text.strip()
                    if tname not in seen_tag:
                        seen_tag.add(tname)
                        tags.append(tname)

    events = _extract_function_list_entries(item)
    animations, anim_tags = _extract_screen_animations(item)
    for tn in anim_tags:
        if tn not in seen_tag:
            seen_tag.add(tn)
            tags.append(tn)

    return {
        'kind': kind,
        'left': left,
        'top': top,
        'width': width,
        'height': height,
        'captions': captions,
        'tags': tags,
        'events': events,
        'animations': animations,
        'textlist': links.get('TextList', ''),
    }


def parse_hmi_screen(xml_text: str) -> dict[str, Any] | None:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    screen_elem = None
    screen_kind = ''
    for child in root:
        loc = _local(child.tag)
        if loc.startswith('Hmi.Screen.') and loc not in (
            'Hmi.Screen.ScreenGlobalElements', 'Hmi.Screen.ScreenOverview',
        ):
            screen_elem = child
            screen_kind = loc.split('.')[-1]
            break
    if screen_elem is None:
        return None

    attrs = _attr_map(screen_elem)
    raw_items: list[dict[str, Any]] = []
    for layer in screen_elem.iter():
        if _local(layer.tag) != 'Hmi.Screen.ScreenLayer':
            continue
        for sub in layer:
            if _local(sub.tag) != 'ObjectList':
                continue
            for item in sub:
                if _local(item.tag).startswith('Hmi.Screen.'):
                    raw_items.append(_extract_screen_item_details(item))

    static_labels = [
        it for it in raw_items
        if it['captions'] and not it['tags'] and not it['events'] and not it['animations']
        and it['left'] is not None and it['top'] is not None
    ]
    used_label_ids: set[int] = set()
    controls: list[dict[str, Any]] = []
    all_tags: list[str] = []
    seen_all_tags: set[str] = set()

    for it in raw_items:
        for tn in it['tags']:
            if tn not in seen_all_tags:
                seen_all_tags.add(tn)
                all_tags.append(tn)
        if not it['tags'] and not it['events'] and not it['animations']:
            continue
        label = ' / '.join(it['captions'])
        if not label and it['left'] is not None and it['top'] is not None:
            best_lbl = None
            best_score = 10**9
            for idx_l, lbl in enumerate(static_labels):
                dy = abs(lbl['top'] - it['top'])
                dx = it['left'] - (lbl['left'] + lbl['width'])
                if dy <= 28 and -40 <= dx <= 460:
                    score = dy * 4 + abs(dx)
                    if score < best_score:
                        best_score = score
                        best_lbl = (idx_l, lbl)
            if best_lbl is not None:
                used_label_ids.add(best_lbl[0])
                label = ' / '.join(best_lbl[1]['captions'])
        controls.append({
            'kind': it['kind'],
            'label': label,
            'tags': it['tags'],
            'events': it['events'],
            'animations': it['animations'],
            'textlist': it['textlist'],
        })

    remaining_captions: list[str] = []
    seen_rem: set[str] = set()
    for idx_l, lbl in enumerate(static_labels):
        if idx_l in used_label_ids:
            continue
        for c in lbl['captions']:
            if c not in seen_rem:
                seen_rem.add(c)
                remaining_captions.append(c)

    return {
        'kind': screen_kind,
        'name': attrs.get('Name', ''),
        'number': attrs.get('Number', ''),
        'folder': '',
        'controls': controls,
        'captions': remaining_captions,
        'tags': all_tags,
    }


def parse_hmi_textlist(xml_text: str) -> dict[str, Any] | None:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    for child in root:
        if _local(child.tag) == 'Hmi.TextGraphicList.TextList':
            attrs = _attr_map(child)
            entries: list[tuple[str, str]] = []
            for item in child.iter():
                if _local(item.tag) == 'Hmi.TextGraphicList.TextListEntry':
                    iattrs = _attr_map(item)
                    lo = iattrs.get('From', iattrs.get('DefaultEntry', ''))
                    hi = iattrs.get('To', '')
                    rng = lo if (not hi or hi == lo) else f'{lo}..{hi}'
                    txt = _best_multilingual_text(_find_direct_composition(item, 'Text'))
                    if txt:
                        entries.append((rng or '*', txt))
            return {
                'name': attrs.get('Name', ''),
                'range': attrs.get('ListRange', ''),
                'entries': entries,
            }
    return None


def parse_hmi_vbscript(xml_text: str) -> dict[str, str] | None:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    for child in root:
        if _local(child.tag) == 'Hmi.RuntimeScripting.VBScript':
            attrs = _attr_map(child)
            code = attrs.get('Code', '')
            if code:
                return {'name': attrs.get('Name', ''), 'code': code}
    return None


# ---------------------------------------------------------------------------
# Classic AWL deduplication & derived XREF CSV compact rendering
# ---------------------------------------------------------------------------

def _dedupe_classic_awl(
    awl_items: list[tuple[str, str]],
    *,
    prog_name_map: dict[str, dict[str, str]] | None = None,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Deduplicate STEP 7 Classic `.awl` files and split DB/UDT from OB/FB/FC logic.

    Prefers canonical `source/` blocks over `recovery_phase2/GENERATED_*` copies,
    replaces internal `p4_*`/`c4_*` directory IDs with human CPU/program labels
    when `prog_name_map` is supplied, skips redundant aggregate `ALL_BLOCKS.awl`
    and `PROBE_*.awl` files when individual blocks exist, and never truncates
    individual blocks.
    """
    individual: list[tuple[int, str, str, str]] = []  # (priority, norm_key, label, text)
    aggregates: list[tuple[str, str]] = []
    pmap = prog_name_map or {}

    for oid, text in awl_items:
        norm = oid.replace('\\', '/')
        fname = Path(norm).name
        upper_name = fname.upper()
        if upper_name == 'ALL_BLOCKS.AWL':
            aggregates.append((norm, text))
            continue
        if upper_name.startswith('PROBE_'):
            continue
        parts = norm.split('/')
        prog_ctx = ''
        ctrl_ctx = ''
        for idx_p, part in enumerate(parts):
            if part == 'programs' and idx_p + 1 < len(parts):
                prog_ctx = parts[idx_p + 1]
            elif part == 'controllers' and idx_p + 1 < len(parts):
                ctrl_ctx = parts[idx_p + 1]
            elif part.startswith('p4_'):
                prog_ctx = part
            elif part.startswith('c4_') and not ctrl_ctx:
                ctrl_ctx = part
        block_stem = Path(fname).stem
        if block_stem.upper().startswith('GENERATED_'):
            block_stem = block_stem[len('GENERATED_'):]
        priority = 0 if '/source/' in norm else (1 if '/stored_sources/' in norm else 2)
        ctx_key = prog_ctx or ctrl_ctx
        human_ctx = ''
        if ctx_key and ctx_key in pmap:
            human_ctx = pmap[ctx_key].get('human_label') or ctx_key
        elif ctrl_ctx and ctrl_ctx in pmap:
            human_ctx = pmap[ctrl_ctx].get('human_label') or ctrl_ctx
        else:
            human_ctx = ctx_key
        dedupe_key = f'{ctx_key}|{block_stem.upper()}'
        label = f'{human_ctx} / {block_stem}' if human_ctx else block_stem
        individual.append((priority, dedupe_key, label, text))

    chosen: dict[str, tuple[str, str]] = {}
    for priority, key, label, text in sorted(individual, key=lambda x: (x[0], -len(x[3]))):
        if key not in chosen:
            chosen[key] = (label, text)

    if not chosen and aggregates:
        for norm, text in aggregates:
            chosen[norm] = (Path(norm).name, text)

    db_awls: list[tuple[str, str]] = []
    logic_awls: list[tuple[str, str]] = []
    for label, text in sorted(chosen.values(), key=lambda x: x[0].casefold()):
        m = _AWL_HEADER_RE.search(text[:512])
        kind = m.group(1).upper() if m else ''
        tail = label.rsplit('/', 1)[-1].strip().upper()
        if kind in ('DATA_BLOCK', 'TYPE') or tail.startswith(('DB', 'UDT')):
            db_awls.append((label, text))
        else:
            logic_awls.append((label, text))
    return db_awls, logic_awls


def _render_classic_derived_csvs(
    csv_map: dict[str, str],
    *,
    sym_lookup: dict[str, str] | None = None,
    hmi_lookup: dict[str, set[str]] | None = None,
    pdf_lookup: dict[str, list[str]] | None = None,
    prog_tree_text: str | None = None,
) -> tuple[list[str], str]:
    """Render STEP 7 Classic derived XREF CSVs cleanly into Markdown tables.

    Enriches `ADDRESS_USAGE_SUMMARY` with pre-linked symbol names, HMI screens,
    and PDF schematic page references so Flash-tier models resolve end-to-end
    chains in 1 hop. Returns `(summary_lines, raw_crossref_csv_str)`.
    """
    lines: list[str] = []
    smap = sym_lookup or {}
    hmap = hmi_lookup or {}
    pmap = pdf_lookup or {}

    if prog_tree_text and prog_tree_text.strip():
        lines.append('### Иерархическое дерево вызовов STEP 7 Classic (`PROGRAM_STRUCTURE_TREE`)')
        lines.append('')
        lines.append('```text')
        lines.append(prog_tree_text.strip())
        lines.append('```')
        lines.append('')

    if 'PROGRAM_STRUCTURE.CSV' in csv_map:
        reader = csv.DictReader(io.StringIO(csv_map['PROGRAM_STRUCTURE.CSV'].lstrip('\ufeff')))
        by_caller: dict[str, list[str]] = defaultdict(list)
        for r in reader:
            caller = (r.get('Caller') or '').strip()
            target = (r.get('Target') or r.get('TargetRaw') or '').strip().strip('"')
            nw = (r.get('Network') or '').strip()
            inst = (r.get('InstanceDB') or r.get('InstanceRaw') or '').strip().strip('"')
            if caller and target:
                entry = f'`{target}`' + (f'[{inst}]' if inst else '') + (f'@NW{nw}' if nw else '')
                if entry not in by_caller[caller]:
                    by_caller[caller].append(entry)
        if by_caller:
            lines.append('### Таблица вызовов STEP 7 Classic (`PROGRAM_STRUCTURE`)')
            lines.append('')
            for caller in sorted(by_caller):
                lines.append(f'- **`{caller}`** → ' + ', '.join(by_caller[caller]))
            lines.append('')

    if 'ADDRESS_USAGE_SUMMARY.CSV' in csv_map:
        reader = csv.DictReader(io.StringIO(csv_map['ADDRESS_USAGE_SUMMARY.CSV'].lstrip('\ufeff')))
        rows = list(reader)
        if rows:
            lines.append(f'### Использование адресов I/O и меркеров (`ADDRESS_USAGE_SUMMARY`, {len(rows)} шт.)')
            lines.append('')
            lines.append('| Адрес | Символ | Обращений | Блоки | Экраны HMI | Стр. схемы PDF |')
            lines.append('|---|---|---:|---|---|---|')
            for r in rows:
                addr_raw = (r.get('Address') or '').strip()
                variants = _io_addr_variants(addr_raw)
                sym_val = next((smap[v] for v in variants if v in smap), '')
                hmi_hits: list[str] = []
                for v in variants:
                    hmi_hits.extend(sorted(hmap.get(v, ())))
                pdf_hits: list[str] = []
                for v in variants:
                    for ph in pmap.get(v, ()):
                        if ph not in pdf_hits:
                            pdf_hits.append(ph)
                hmi_str = '; '.join(dict.fromkeys(hmi_hits))[:160]
                pdf_str = '; '.join(pdf_hits[:4])
                lines.append(
                    f'| `{_md_escape(addr_raw)}` | `{_md_escape(sym_val or "—")}` '
                    f'| {_md_escape(r.get("Total"))} | {_md_escape(r.get("Blocks"))} '
                    f'| {_md_escape(hmi_str)} | {_md_escape(pdf_str)} |'
                )
            lines.append('')

    if 'REFERENCE_USAGE_SUMMARY.CSV' in csv_map:
        reader = csv.DictReader(io.StringIO(csv_map['REFERENCE_USAGE_SUMMARY.CSV'].lstrip('\ufeff')))
        rows = list(reader)
        if rows:
            lines.append(f'### Сводка чтений/записей ссылок (`REFERENCE_USAGE_SUMMARY`, {len(rows)} шт.)')
            lines.append('')
            lines.append('| Ссылка / Символ | Адрес | Всего | Чтение | Запись | Вызовы |')
            lines.append('|---|---|---:|---:|---:|---:|')
            for r in rows:
                lines.append(
                    f'| `{_md_escape(r.get("Reference"))}` | `{_md_escape(r.get("ResolvedAddress"))}` '
                    f'| {_md_escape(r.get("Total"))} | {_md_escape(r.get("ReadOrUse"))} '
                    f'| {_md_escape(r.get("Write"))} | {_md_escape(r.get("Call"))} |'
                )
            lines.append('')

    if 'NETWORK_INDEX.CSV' in csv_map:
        reader = csv.DictReader(io.StringIO(csv_map['NETWORK_INDEX.CSV'].lstrip('\ufeff')))
        titled = [r for r in reader if (r.get('Title') or '').strip()]
        if titled:
            lines.append(f'### Оглавление нетворков блоков (`NETWORK_INDEX`, {len(titled)} заголовков)')
            lines.append('')
            lines.append('| Блок | NW | Заголовок нетворка |')
            lines.append('|---|---:|---|')
            for r in titled:
                lines.append(
                    f'| `{_md_escape(r.get("Block"))}` | {_md_escape(r.get("Network"))} '
                    f'| {_md_escape(r.get("Title"))} |'
                )
            lines.append('')

    raw_crossref_csv = ''
    if 'CROSS_REFERENCE_DERIVED.CSV' in csv_map:
        raw_crossref_csv = csv_map['CROSS_REFERENCE_DERIVED.CSV'].lstrip('\ufeff').strip()

    return lines, raw_crossref_csv


# ---------------------------------------------------------------------------
# PDF Schematic cleaner, TOC extractor, and electrical symbol indexer
# ---------------------------------------------------------------------------

def _clean_pdf_text(text: str) -> str:
    normalized = text.replace('\r\n', '\n').replace('\r', '\n')
    lines = [re.sub(r'[ \t]+', ' ', ln).strip() for ln in normalized.split('\n')]
    out: list[str] = []
    blank = False
    for ln in lines:
        if not ln:
            if not blank and out:
                out.append('')
            blank = True
        else:
            out.append(ln)
            blank = False
    return '\n'.join(out).strip()


def _extract_page_title(cleaned_text: str) -> str:
    lines = [ln for ln in cleaned_text.splitlines() if ln.strip()]
    if not lines:
        return '(пустая страница)'
    candidates: list[str] = []
    for ln in lines[:12] + lines[-8:]:
        if len(ln) < 4 or len(ln) > 120:
            continue
        if re.fullmatch(r'[\d\s.,/+-]+', ln):
            continue
        if ln not in candidates:
            candidates.append(ln)
    if not candidates:
        return lines[0][:100]
    return ' | '.join(candidates[:2])[:140]


def _render_schematic_parts(
    doc_name: str,
    source_name: str,
    pages: list[dict[str, Any]],
    *,
    compact_heading_level: int = 1,
    target_text_file: str = '',
    target_pdf_file: str = '',
) -> tuple[str, str, dict[str, dict[str, set[int]]]]:
    """Return `(index_and_toc_md, full_pages_md, lookup_dicts)` for layered assembly."""
    h1 = '#' * compact_heading_level
    h2 = '#' * (compact_heading_level + 1)
    h3 = '#' * (compact_heading_level + 2)

    toc_rows: list[str] = []
    order_pages: dict[str, set[int]] = defaultdict(set)
    ip_pages: dict[str, set[int]] = defaultdict(set)
    io_pages: dict[str, set[int]] = defaultdict(set)
    tag_pages: dict[str, set[int]] = defaultdict(set)
    cleaned_pages: list[tuple[int, str]] = []

    for page in sorted(pages, key=lambda p: p['page_number']):
        pnum = int(page['page_number'])
        cleaned = _clean_pdf_text(page.get('text') or '')
        cleaned_pages.append((pnum, cleaned))
        toc_rows.append(f'| {pnum} | {_md_escape(_extract_page_title(cleaned))} |')
        for m in _SIEMENS_ORDER_RE.findall(cleaned):
            order_pages[re.sub(r'\s+', '', m)].add(pnum)
        for m in _IP_RE.findall(cleaned):
            ip_pages[m].add(pnum)
        for m in _SCHEM_IO_RE.findall(cleaned):
            io_pages[m].add(pnum)
        for m in _EPLAN_TAG_RE.findall(cleaned):
            if len(m) >= 3:
                tag_pages[m].add(pnum)

    def fmt_pages(nums: set[int], cap: int = 24) -> str:
        ordered = sorted(nums)
        if len(ordered) > cap:
            return ', '.join(str(n) for n in ordered[:cap]) + f' … (+{len(ordered) - cap})'
        return ', '.join(str(n) for n in ordered)

    idx_out: list[str] = [
        f'{h1} Документ / Схема: {doc_name}',
        '',
        f'- **Исходный PDF:** `{source_name}` ({len(cleaned_pages)} стр.)',
    ]
    if target_text_file:
        idx_out.append(f'- **Файл с полным текстом страниц:** `{target_text_file}`')
    if target_pdf_file:
        idx_out.append(f'- **Оригинальный PDF (для визуальной проверки):** `{target_pdf_file}`')
    idx_out.append('')

    if order_pages:
        idx_out.append(f'{h2} Заказные номера оборудования → Страницы')
        idx_out.append('')
        idx_out.append('| Заказник | Страницы |')
        idx_out.append('|---|---|')
        for code in sorted(order_pages):
            idx_out.append(f'| `{code}` | {fmt_pages(order_pages[code])} |')
        idx_out.append('')

    if ip_pages:
        idx_out.append(f'{h2} IP-адреса на схеме → Страницы')
        idx_out.append('')
        idx_out.append('| IP-адрес | Страницы |')
        idx_out.append('|---|---|')
        for ip in sorted(ip_pages):
            idx_out.append(f'| `{ip}` | {fmt_pages(ip_pages[ip])} |')
        idx_out.append('')

    if io_pages:
        idx_out.append(f'{h2} Адреса I/O ПЛК на схеме → Страницы')
        idx_out.append('')
        idx_out.append('| Адрес | Страницы |')
        idx_out.append('|---|---|')
        for io_addr in sorted(io_pages):
            idx_out.append(f'| `{io_addr}` | {fmt_pages(io_pages[io_addr])} |')
        idx_out.append('')

    if tag_pages:
        idx_out.append(f'{h2} Позиционные обозначения (Eplan / шкафы) → Страницы')
        idx_out.append('')
        idx_out.append('| Обозначение | Страницы |')
        idx_out.append('|---|---|')
        for tag in sorted(tag_pages)[:1500]:
            idx_out.append(f'| `{tag}` | {fmt_pages(tag_pages[tag], cap=14)} |')
        idx_out.append('')

    idx_out.append(f'{h2} Оглавление страниц')
    idx_out.append('')
    idx_out.append('| Стр. | Заголовок / Фрагмент листа |')
    idx_out.append('|---|---|')
    idx_out.extend(toc_rows)
    idx_out.append('')

    full_out: list[str] = [
        f'{h1} Полный текст схемы / документа: {doc_name}',
        '',
        f'- **Исходный PDF:** `{source_name}` ({len(cleaned_pages)} стр.)',
        '',
    ]
    for pnum, cleaned in cleaned_pages:
        full_out.append(f'{h3} Страница {pnum}')
        full_out.append('')
        full_out.append(cleaned if cleaned else '*(нет текстового слоя)*')
        full_out.append('')

    lookup = {
        'order_pages': dict(order_pages),
        'ip_pages': dict(ip_pages),
        'io_pages': dict(io_pages),
    }
    return '\n'.join(idx_out), '\n'.join(full_out), lookup


# ---------------------------------------------------------------------------
# Scope resolution, path validation, and budget-aware pack export
# ---------------------------------------------------------------------------

def _resolve_scope(
    catalog: Catalog,
    *,
    system: str | None = None,
    projects: list[str] | None = None,
) -> tuple[str, dict[str, Any] | None, list[dict[str, Any]]]:
    all_projects = catalog.list_projects()
    all_systems = catalog.list_systems()

    if system:
        selected_sys = None
        for s in all_systems:
            if s['system_id'] == system or s['display_name'].casefold() == system.casefold():
                selected_sys = s
                break
        if selected_sys is None:
            names = ', '.join(s['display_name'] for s in all_systems)
            raise CatalogError(f'SYSTEM_NOT_FOUND: {system!r} (available: {names})')
        member_ids = set(selected_sys.get('member_project_pack_ids') or ())
        member_projects = [p for p in all_projects if p['project_pack_id'] in member_ids]
        return selected_sys['display_name'], selected_sys, member_projects

    if projects:
        matched: list[dict[str, Any]] = []
        seen: set[str] = set()
        for q in projects:
            found = None
            for p in all_projects:
                if p['project_pack_id'] == q or p['display_name'].casefold() == q.casefold():
                    found = p
                    break
            if found is None:
                raise CatalogError(f'PROJECT_NOT_FOUND: {q!r}')
            if found['project_pack_id'] not in seen:
                seen.add(found['project_pack_id'])
                matched.append(found)
        label = matched[0]['display_name'] if len(matched) == 1 else f'{len(matched)} проектов'
        return label, None, matched

    return 'Библиотека', None, all_projects


def _snapshot_documents(
    catalog: Catalog,
    manifest: dict[str, Any],
    in_scope: Callable[[dict[str, Any]], bool],
) -> list[dict[str, Any]]:
    """Resolve the selected snapshot's exact PDF revisions and display metadata.

    Owners filter manifest sources before deduplication by revision, so two
    selected revisions of the same document can both appear. Older snapshots
    can still identify exact revisions in their selections. The catalog
    supplies labels and blob metadata only.
    """
    docs = Documents(catalog)
    names = {doc['document_id']: doc['display_name'] for doc in docs.list_documents()}
    pins = manifest.get('document_sources', manifest['selections'])
    found = {}
    for pin in pins:
        rid = pin.get('revision_id')
        if not rid or rid in found or not in_scope(pin):
            continue
        revision = docs.get_revision(rid)
        doc_id = revision['document_id']
        if 'document_sources' in manifest and (doc_id, revision['sha256']) != (pin['document_id'], pin['sha256']):
            raise CatalogError('INDEX_DOCUMENT_SOURCE_CHANGED')
        found[rid] = {**revision, 'display_name': names.get(doc_id, revision['source_name'])}
    return list(found.values())


def _snapshot_versions(
    catalog: Catalog, manifest: dict[str, Any], project_ids: set[str],
) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    """Return one requested RAW version per project and all scoped version facts.

    Snapshot selections distinguish requested versions from retained versions.
    A project with multiple requested versions is ambiguous for Chat's
    project-level tables. Legacy snapshots without RAW coverage use metadata
    from their exact, already verified catalog version IDs.
    """
    pinned_coverage = {
        (row['project_pack_id'], row['version_id']): row
        for row in manifest.get('raw_source_coverage', ())
    }
    retained = {
        (row['project_pack_id'], row['version_id'])
        for row in manifest.get('retained_source_selections', ())
    }
    versions = {}
    current = {}
    for choice in manifest['selections']:
        pid, vid = choice.get('project_pack_id'), choice.get('version_id')
        if pid not in project_ids or not vid:
            continue
        facts = pinned_coverage.get((pid, vid)) or catalog.get_version(vid)
        details = {
            'version_id': vid,
            'exported_at': facts.get('exported_at'),
            'completeness': facts.get('completeness') or 'UNKNOWN',
        }
        versions[pid, vid] = details
        if choice.get('retained_source') or (pid, vid) in retained:
            continue
        previous = current.get(pid)
        if previous is not None and previous['version_id'] != vid:
            raise CatalogError(
                f'AI_PACK_MULTIPLE_CURRENT_VERSIONS: project {pid} selects '
                f'{previous["version_id"]} and {vid}; build a snapshot with one current version per project'
            )
        current[pid] = details
    return current, versions


def _verified_chat_snapshot(catalog: Catalog, index_id: str) -> tuple[dict[str, Any], Path, tuple | None]:
    """Resolve and verify the snapshot before Chat reads its SQLite objects.

    Verify the content hash through pack_index, pair it with the file identity
    and reject a changed registry record or file identity during verification.
    Return the snapshot and path for read-only use and a publication-time check.
    """
    manifest = pack_index.get_index(catalog, index_id)
    path = within(catalog.root, manifest['relative_path'])
    signature = change_signature(path, content=False)
    try:
        pack_index.verify_index(catalog, index_id)
    except FileNotFoundError as error:
        raise CatalogError(f'INDEX_SNAPSHOT_MISSING: {index_id}') from error
    if manifest != pack_index.get_index(catalog, index_id):
        raise CatalogError(f'INDEX_MANIFEST_CHANGED: {index_id}')
    if signature != change_signature(path, content=False):
        raise CatalogError(f'INDEX_BYTES_CHANGED: {index_id}')
    return manifest, path, signature


def _validate_destination(catalog: Catalog, dest: Path) -> None:
    lib_root = catalog.root.resolve()
    allowed_chat = (lib_root / CHAT_SUBDIR).resolve()
    if dest == lib_root:
        raise CatalogError('AI_PACK_DEST_INSIDE_LIBRARY: destination cannot be the library root itself')
    if lib_root in dest.parents:
        if dest == allowed_chat or allowed_chat not in dest.parents:
            raise CatalogError(
                'AI_PACK_DEST_INSIDE_LIBRARY: inside the library, exports are only permitted '
                f'in a named subfolder under {CHAT_SUBDIR}/'
            )


def _scope_identity(
    catalog: Catalog,
    system_rec: dict[str, Any] | None,
    project_ids: set[str],
    explicit_projects: bool,
) -> tuple[str, str]:
    """Identify a resolved scope independently of display names and snapshots.

    An explicit project set uses sorted unique IDs so order and duplicate
    arguments have no effect. System and library identities survive membership
    changes. `explicit_projects` distinguishes a project selection from the
    whole library even when the library holds only one project.
    """
    if system_rec:
        return 'system', system_rec['system_id']
    if not explicit_projects:
        return 'library', catalog.library_id
    if len(project_ids) == 1:
        return 'project', next(iter(project_ids))
    return 'projects', hashlib.sha256('\n'.join(sorted(project_ids)).encode()).hexdigest()


def list_snapshot_chat_targets(catalog: Catalog, index_id: str | None = None) -> dict[str, Any]:
    """List Chat targets and their available-object counts without writing files.

    An omitted ID resolves to the current active snapshot. Verify the exact
    manifest before opening SQLite, and keep retained objects out of preview
    counts while allowing their projects to be selected for historical export.
    """
    if not index_id:
        active = pack_index.get_active_index(catalog)
        if not active:
            raise CatalogError('NO_INDEX_SNAPSHOT: select or activate an index snapshot first')
        index_id = active['index_id']
    manifest, snap_db_path, _ = _verified_chat_snapshot(catalog, index_id)

    nav = manifest.get('navigation') or {}
    nav_projects = {p['project_pack_id']: p for p in nav.get('projects', ())}
    all_projects = {p['project_pack_id']: p for p in catalog.list_projects()}
    all_systems = {s['system_id']: s for s in catalog.list_systems()}

    counts: dict[str, int] = defaultdict(int)
    retained: dict[str, int] = defaultdict(int)
    conn = sqlite3.connect(snap_db_path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=10)
    try:
        for (payload_raw,) in conn.execute("SELECT json_remove(payload, '$.text') FROM objects"):
            meta = json.loads(payload_raw)
            pid = meta.get('project_pack_id')
            if pid and meta.get('source_status') == 'AVAILABLE':
                counts[pid] += 1
            elif pid and meta.get('source_status') == 'MISSING_NOT_DELETED':
                retained[pid] += 1
    finally:
        conn.close()

    systems_out: list[dict[str, Any]] = []
    for sys_nav in nav.get('systems', ()):
        sid = sys_nav['system_id']
        srec = all_systems.get(sid)
        name = (srec or sys_nav).get('display_name') or sid
        all_members = list((srec or {}).get('member_project_pack_ids') or sys_nav.get('selected_member_project_pack_ids') or ())
        indexed_members = [pid for pid in all_members if counts.get(pid, 0) > 0]
        # A system can include projects outside the snapshot. Preview only
        # environments that have indexed objects available for this export.
        environments = {(all_projects.get(pid) or nav_projects.get(pid, {})).get('environment', '')
                        for pid in indexed_members}
        systems_out.append({
            'kind': 'system',
            'id': sid,
            'display_name': name,
            'folder_name': safe_folder_name(name),
            'environment': ' + '.join(sorted(filter(None, environments))),
            'member_count': len(all_members),
            'indexed_member_count': len(indexed_members),
            'object_count': sum(counts.get(pid, 0) for pid in all_members),
        })

    projects_out: list[dict[str, Any]] = []
    for pid in sorted(
        set(nav_projects) | set(counts) | set(retained),
        key=lambda k: (all_projects.get(k, nav_projects.get(k, {})).get('display_name', k)).casefold(),
    ):
        prec = all_projects.get(pid) or nav_projects.get(pid) or {}
        name = prec.get('display_name') or pid
        projects_out.append({
            'kind': 'project',
            'id': pid,
            'display_name': name,
            'folder_name': safe_folder_name(name),
            'environment': prec.get('environment', ''),
            'object_count': counts.get(pid, 0),
            'retained_object_count': retained.get(pid, 0),
        })

    return {
        'index_id': manifest['index_id'],
        'chat_root': str(chat_root(catalog)),
        'systems': sorted(systems_out, key=lambda x: x['display_name'].casefold()),
        'projects': projects_out,
    }


def _fmt_size_mb_kb(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f'{num_bytes / 1048576:.2f} МБ'
    return f'{max(1, round(num_bytes / 1024.0))} КБ'


def _est_tokens(num_bytes: int) -> int:
    return max(1, int(round(num_bytes / APPROX_BYTES_PER_TOKEN)))


def _fmt_tokens(tokens: int) -> str:
    if tokens >= 1_000_000:
        return f'~{tokens / 1_000_000:.2f}M'
    if tokens >= 1000:
        return f'~{round(tokens / 1000)}k'
    return f'~{tokens}'


def _merge_crossref_csvs(items: list[tuple[str, str]]) -> str:
    """Merge one or more Classic `CROSS_REFERENCE_DERIVED.csv` blobs cleanly into one CSV."""
    if not items:
        return ''
    if len(items) == 1:
        return items[0][1].lstrip('\ufeff').strip() + '\n'
    out = io.StringIO()
    writer = csv.writer(out, lineterminator='\n')
    wrote_header = False
    for pname, raw in items:
        reader = csv.reader(io.StringIO(raw.lstrip('\ufeff')))
        header = next(reader, None)
        if not header:
            continue
        if not wrote_header:
            writer.writerow(['Project', *header])
            wrote_header = True
        for row in reader:
            if row:
                writer.writerow([pname, *row])
    return out.getvalue()


def export_ai_pack(
    catalog: Catalog,
    destination: Path | str | None = None,
    *,
    system: str | None = None,
    projects: list[str] | None = None,
    index_id: str | None = None,
    mode: str = 'light',
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
    include_pdf: bool = True,
    include_pdf_fulltext: bool | None = None,
    attach_source_pdfs: bool = False,
    notes_text: str | None = None,
    overwrite: bool = False,
    write_manifest: bool = False,
) -> dict[str, Any]:
    """Build and publish a Chat pack from one verified, read-only snapshot.

    Stage the pack before publication and revalidate the same snapshot at
    the replacement boundary. Current domain tables accept AVAILABLE data
    from one requested RAW version per project. Retained objects and gaps
    are reported with provenance. The summary includes snapshot-wide counts
    and the selected current RAW versions and their completeness.

    Parameters:
        catalog: Connected library catalog. The Chat ownership registry is writable.
        destination: Target directory for output files. Defaults to
            `<library_root>/Chat/<CleanDisplayName>` with a stable suffix on conflict.
        system: Optional system display name or `system_id` UUID.
        projects: Optional list of project display names or `project_pack_id` UUIDs.
        index_id: Explicit snapshot UUID; defaults to the library's active index.
        mode: `'full'` writes the 3-layer AI workspace pack (`00_ИНСТРУКЦИЯ_И_ПРОМПТ.md`
            .. `15`, strictly obeying `<= max_files` and `<= max_bytes`);
            `'light'` (or `'single'`) writes 1 combined `<Name>.md` file.
        max_bytes: Total size budget in bytes (default 100 MiB). Core PLC/HMI/
            hardware/XREF layers and PDF indexes are always prioritized first;
            full PDF text, isolated raw Classic XREF CSV, and optional original
            PDF blobs are packed while budget remains.
        max_files: Maximum total file count in `'full'` mode (default 15).
            Excess PDFs are auto-merged into a single overflow `.md` file so
            this hard limit is never exceeded.
        include_pdf: When True, export indexed schematics/manuals from pinned PDF revisions.
        include_pdf_fulltext: Explicitly force PDF page full text on/off
            (defaults to `True` in both modes, bounded by `max_bytes`).
        attach_source_pdfs: When True in `'full'` mode, also copy verified
            read-only original `.pdf` files into the destination folder within
            `max_files` and `max_bytes`.
        notes_text: Optional user-authored notes embedded into `00_ИНСТРУКЦИЯ_И_ПРОМПТ.md`.
        overwrite: Replace unchanged managed files from a previous export of the
            same scope in `destination`. User-added and edited files are preserved.
        write_manifest: Optionally write `manifest.json` alongside exported files.
    """
    mode_norm = str(mode or 'light').strip().lower()
    if mode_norm == 'single':
        mode_norm = 'light'
    if mode_norm not in ('light', 'full'):
        raise ValueError(f'INVALID_AI_PACK_MODE: {mode!r} (expected "light" or "full")')

    if max_bytes <= 0:
        raise ValueError('INVALID_MAX_BYTES: max_bytes must be positive')
    if max_files < 1:
        raise ValueError('INVALID_MAX_FILES: max_files must be at least 1')

    if include_pdf_fulltext is None:
        include_pdf_fulltext = True

    if index_id:
        active_id = index_id
    else:
        active_meta = pack_index.get_active_index(catalog)
        active_id = active_meta['index_id'] if isinstance(active_meta, dict) else None
    if not active_id:
        raise CatalogError('NO_ACTIVE_INDEX: build and activate an index snapshot first')

    snapshot = _verified_chat_snapshot(catalog, active_id)
    manifest, snap_db_path, _ = snapshot
    coverage_status = manifest.get('coverage_status', 'UNKNOWN')
    retained_missing_count = manifest.get('retained_missing', 0)
    skipped_objects = manifest.get('skipped_objects', ())
    document_gaps = manifest.get('document_gaps', ())

    scope_label, system_rec, selected_projects = _resolve_scope(
        catalog, system=system, projects=projects,
    )
    clean_scope_name = safe_folder_name(scope_label)

    dest = (
        default_chat_destination(catalog, scope_label)
        if destination is None
        else source_path(Path(destination).expanduser())
    )
    _validate_destination(catalog, dest)

    selected_pids = {p['project_pack_id'] for p in selected_projects}
    scope = _scope_identity(catalog, system_rec, selected_pids, bool(projects))
    pid_to_name = {p['project_pack_id']: p['display_name'] for p in selected_projects}
    selected_system_id = system_rec['system_id'] if system_rec else None
    source_versions, version_facts = _snapshot_versions(catalog, manifest, selected_pids)

    def in_scope(meta: dict[str, Any]) -> bool:
        """Match a snapshot row or source pin against the requested export owners."""
        sid = meta.get('system_id')
        if sid is not None:
            return sid == selected_system_id or (system_rec is None and not projects)
        return meta.get('project_pack_id') in selected_pids

    hardware_by_proj: dict[str, list[dict[str, Any]]] = defaultdict(list)
    classic_hw_by_proj: dict[str, list[dict[str, Any]]] = defaultdict(list)
    classic_hier_by_proj: dict[str, list[dict[str, str]]] = defaultdict(list)
    classic_prog_map_by_proj: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
    classic_protected_by_proj: dict[str, list[dict[str, str]]] = defaultdict(list)
    classic_manual_by_proj: dict[str, list[dict[str, str]]] = defaultdict(list)
    classic_block_meta_by_proj: dict[str, list[dict[str, str]]] = defaultdict(list)
    classic_tree_by_proj: dict[str, str] = {}
    classic_syms_by_proj: dict[str, list[dict[str, str]]] = defaultdict(list)
    classic_awl_by_proj: dict[str, list[tuple[str, str]]] = defaultdict(list)
    classic_derived_by_proj: dict[str, dict[str, str]] = defaultdict(dict)
    classic_other_by_proj: dict[str, list[tuple[str, str, str]]] = defaultdict(list)

    tia_obj_meta_by_proj: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
    hmi_conns_by_proj: dict[str, list[dict[str, str]]] = defaultdict(list)
    plc_tags_by_proj: dict[str, list[dict[str, str]]] = defaultdict(list)
    dbs_by_proj: dict[str, list[dict[str, Any]]] = defaultdict(list)
    logic_by_proj: dict[str, list[dict[str, Any]]] = defaultdict(list)
    hmi_tags_by_proj: dict[str, list[dict[str, Any]]] = defaultdict(list)
    hmi_screens_by_proj: dict[str, list[dict[str, Any]]] = defaultdict(list)
    hmi_textlists_by_proj: dict[str, list[dict[str, Any]]] = defaultdict(list)
    hmi_scripts_by_proj: dict[str, list[dict[str, str]]] = defaultdict(list)

    from .winccflex_catalog import winccflex_index_artifact
    flex_hardware = defaultdict(list)
    flex_alarms = defaultdict(list)
    flex_events = defaultdict(list)
    flex_textlists_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    starter_summary_by_proj: dict[str, dict[str, Any]] = {}
    starter_topo_by_proj: dict[str, list[dict[str, str]]] = defaultdict(list)
    starter_params_by_proj: dict[str, dict[str, Any]] = {}
    starter_bico_by_proj: dict[str, list[dict[str, str]]] = defaultdict(list)
    starter_xml_meta_by_proj: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)

    # Duplicate pages on shared PDFs are harmless within the selected owner scope.
    indexed_pdf_pages: dict[str, dict[int, str]] = defaultdict(dict)
    indexed_obj_counts: dict[str, int] = defaultdict(int)
    historical_objects: list[dict[str, Any]] = []
    retained_counts: dict[str, int] = defaultdict(int)

    conn = sqlite3.connect(snap_db_path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=10)
    try:
        # The snapshot payload includes text itself, verified with the SQLite
        # hash. Reading it once also avoids an extra join to the search index.
        for (payload_raw,) in conn.execute('SELECT payload FROM objects'):
            meta = json.loads(payload_raw)
            if not in_scope(meta):
                continue

            pid = meta.get('project_pack_id')
            vid = meta.get('version_id')
            source_status = meta.get('source_status')
            if source_status == 'MISSING_NOT_DELETED':
                historical_objects.append({
                    'project_pack_id': pid, 'version_id': vid, 'object_id': meta['object_id'],
                })
                retained_counts[pid] += 1
                continue
            if source_status != 'AVAILABLE':
                continue
            if vid:
                if vid != source_versions.get(pid, {}).get('version_id'):
                    raise CatalogError(f'AI_PACK_UNEXPECTED_SOURCE_VERSION: project {pid}, version {vid}')
                indexed_obj_counts[pid] += 1

            owner_id = pid or f'system:{meta["system_id"]}'
            text = meta['text']
            kind = str(meta.get('kind') or '').upper()
            obj_id = str(meta.get('object_id') or '')
            norm_oid = obj_id.replace('\\', '/')
            fname_upper = Path(norm_oid).name.upper()

            flex = winccflex_index_artifact(meta)
            if flex:
                member, artifact = flex
                parts = member.split('/')
                panel = parts[parts.index('panels')+1] if 'panels' in parts else ''
                if fname_upper=='WINCCFLEX_SUMMARY.JSON':
                    summary = json.loads(text)
                    for p in summary['panels']:
                        values = (p['slug'],p.get('station'),p.get('model'),p.get('version'),p.get('device_profile'),
                                  p.get('parse_completeness'),', '.join(p.get('languages',{}).values()))
                        flex_hardware[owner_id].append(' · '.join(str(v) for v in values if v))
                        for group in p.get('other_dynamics',()):
                            owner = group.get('ownerName') or group.get('ownerId') or '(без владельца)'
                            for action in _flex_events(group.get('events',())):
                                flex_events[owner_id].append(f"- {p['slug']} · {owner} · {action}")
                elif artifact=='Screens':
                    hmi_screens_by_proj[owner_id].append(_flex_screen(json.loads(text),panel))
                elif artifact=='VBScripts':
                    hmi_scripts_by_proj[owner_id].append(dict(name=panel+'/'+Path(member).stem,code=text))
                elif kind=='CSV':
                    for r in csv.DictReader(io.StringIO(text.lstrip('\ufeff'),newline='')):
                        name = panel+'/'+(r.get('ObjName') or '')
                        if artifact=='Connections':
                            details = ('Active','Visible','IsProxy','OnlyRouting','FullS7Name','Rack','Slot',
                                       'BusAddressHigh','BusAddressLow','Subnet')
                            flex_hardware[owner_id].append(name+' · '+' · '.join(f'{k}={r[k]}' for k in details if r.get(k)))
                            hmi_conns_by_proj[owner_id].append(dict(name=name,driver=r.get('Driver') or r.get('refDriver',''),
                                interface=r.get('InterfaceId',''),protocol=r.get('ProtocolId',''),online=r.get('Active','')))
                        elif artifact=='Tags':
                            resolution = r.get('Resolution','')
                            if (resolution=='unresolved' and not r.get('ConnectionId') and not r.get('connectionName')
                                    and not (r.get('Address') or '').strip() and not (r.get('FullNsName') or '').strip()
                                    and not (r.get('NsAddr') or '').strip()):
                                resolution = 'internal'
                            hmi_tags_by_proj[owner_id].append(dict(name=name,tag_table=panel+'/'+r.get('Folder',''),
                                address=r.get('NormalizedAddress') or r.get('Address',''),data_type=r.get('dataType',''),
                                connection=r.get('connectionName',''),scaling=r.get('Scaling',''),start_value=r.get('StartValue',''),
                                multiplex=r.get('Multiplex','') if r.get('Multiplex')!='[]' else '',
                                events=_flex_events(json.loads(r.get('Events') or '[]')),comment=r.get('Comment',''),
                                flex=True,symbol=r.get('FullNsName',''),resolution=resolution,
                                resolved=r.get('NormalizedAddress','') or r.get('NsAddr','')))
                        elif artifact=='TextLists':
                            tl_key = (owner_id, panel, r.get('Id') or r.get('ObjName') or '')
                            tl_obj = flex_textlists_map.get(tl_key)
                            if tl_obj is None:
                                tl_obj = dict(name=name,range=r.get('ListRange') or r.get('RangeType',''),entries=[])
                                flex_textlists_map[tl_key] = tl_obj
                                hmi_textlists_by_proj[owner_id].append(tl_obj)
                            rf, rt = (r.get('RangeFrom') or '').strip(), (r.get('RangeTo') or '').strip()
                            rng = rf if rf and rf == rt else (f'{rf}…{rt}' if rf or rt else '')
                            tl_obj['entries'].append((rng,_flex_text(r.get('Texts'))))
                        elif artifact in ('DiscreteAlarms','AnalogAlarms'):
                            fields = ('MessageNumber','MessageClass','TriggerTag','TriggerBitNumber','AcknowledgementReadTag',
                                      'AcknowledgementWriteTag','LimitType','InternalValue','LowerLimit','HysteresisType')
                            line = ' · '.join(f'{k}={r[k]}' for k in fields if r.get(k))
                            flex_alarms[owner_id].append(f'- {panel} {artifact} · {line} · '+_flex_text(r.get('Texts')))
                continue

            if kind == 'PDF_TEXT':
                rev_id = meta.get('revision_id') or ''
                pnum = (meta.get('provenance') or {}).get('page_number')
                if pnum is None:
                    pidx = (meta.get('provenance') or {}).get('page_index', 0)
                    pnum = int(pidx) + 1
                indexed_pdf_pages[rev_id].setdefault(int(pnum), text)
                continue

            if kind == 'AML':
                parsed_hw = parse_hardware_aml(text)
                parsed_hw['object_id'] = obj_id
                hardware_by_proj[owner_id].append(parsed_hw)
                continue

            if kind == 'JSONL':
                if fname_upper == 'OBJECTS.JSONL':
                    tia_obj_meta_by_proj[owner_id].update(parse_tia_objects_jsonl(text))
                continue

            if kind == 'JSON':
                if fname_upper == 'STEP7_HARDWARE_NETWORK.JSON':
                    parsed_chw = parse_classic_hardware_json(text)
                    if parsed_chw:
                        classic_hw_by_proj[owner_id].append(parsed_chw)
                elif fname_upper == 'STEP7_HIERARCHY.JSON':
                    classic_hier_by_proj[owner_id].extend(parse_classic_hierarchy_json(text))
                elif fname_upper == 'STARTER_SUMMARY.JSON':
                    parsed_st = parse_starter_summary_json(text)
                    if parsed_st:
                        starter_summary_by_proj[owner_id] = parsed_st
                elif fname_upper == 'TOPOLOGY.JSON':
                    starter_topo_by_proj[owner_id].extend(parse_starter_topology_json(text))
                continue

            if kind == 'XML':
                if fname_upper.startswith('XML_') and len(text) <= 131072 and '<Device' in text[:512]:
                    xml_meta = parse_starter_device_xml_metadata(text.encode('utf-8', errors='ignore'))
                    if xml_meta:
                        dev_key = Path(norm_oid).stem[4:]
                        if dev_key:
                            starter_xml_meta_by_proj[owner_id][dev_key] = xml_meta
                    continue
                m = _SIEMENS_TYPE_RE.search(text[:8192])
                stype = m.group(1) if m else ''
                m_hash = _OBJ_HASH_RE.search('/' + norm_oid)
                obj_hash = m_hash.group(1) if m_hash else ''
                if stype == 'SW.Tags.PlcTag':
                    item = parse_plc_tag(text)
                    if item and item['name']:
                        plc_tags_by_proj[owner_id].append(item)
                elif stype == 'SW.Tags.PlcTagTable':
                    plc_tags_by_proj[owner_id].extend(parse_plc_tag_table(text))
                elif stype in ('SW.Blocks.GlobalDB', 'SW.Blocks.InstanceDB'):
                    item = parse_db_block(text)
                    if item:
                        dbs_by_proj[owner_id].append(item)
                elif stype in ('SW.Blocks.OB', 'SW.Blocks.FB', 'SW.Blocks.FC'):
                    item = parse_logic_block(text)
                    if item:
                        logic_by_proj[owner_id].append(item)
                elif stype == 'Hmi.Communication.Connection':
                    item = parse_hmi_connection(text)
                    if item:
                        hmi_conns_by_proj[owner_id].append(item)
                elif stype == 'Hmi.Tag.Tag':
                    item = parse_hmi_tag(text)
                    if item and item['name']:
                        item['_obj_hash'] = obj_hash
                        hmi_tags_by_proj[owner_id].append(item)
                elif stype == 'Hmi.Tag.TagTable':
                    for item in parse_hmi_tag_table(text):
                        item['_obj_hash'] = obj_hash
                        hmi_tags_by_proj[owner_id].append(item)
                elif stype.startswith('Hmi.Screen.'):
                    item = parse_hmi_screen(text)
                    if item and item['name']:
                        item['_obj_hash'] = obj_hash
                        hmi_screens_by_proj[owner_id].append(item)
                elif stype == 'Hmi.TextGraphicList.TextList':
                    item = parse_hmi_textlist(text)
                    if item and item['name']:
                        hmi_textlists_by_proj[owner_id].append(item)
                elif stype == 'Hmi.RuntimeScripting.VBScript':
                    item = parse_hmi_vbscript(text)
                    if item:
                        hmi_scripts_by_proj[owner_id].append(item)
                continue

            if kind in ('AWL', 'STL', 'SCL', 'DB', 'UDT'):
                classic_awl_by_proj[owner_id].append((obj_id, text))
                continue

            if kind == 'CSV':
                if fname_upper == 'SYMBOLS.CSV':
                    prog_lbl = Path(norm_oid).parent.name
                    classic_syms_by_proj[owner_id].extend(parse_classic_symbols_csv(text, prog_lbl))
                elif fname_upper == 'STEP7_PROGRAM_INSTANCES.CSV':
                    classic_prog_map_by_proj[owner_id].update(parse_classic_program_instances_csv(text))
                elif fname_upper == 'STEP7_PROTECTED.CSV':
                    classic_protected_by_proj[owner_id].extend(parse_classic_protected_csv(text))
                elif fname_upper == 'STEP7_MANUAL_REQUIRED.CSV':
                    classic_manual_by_proj[owner_id].extend(parse_classic_manual_required_csv(text))
                elif fname_upper == 'BLOCK_METADATA.CSV':
                    classic_block_meta_by_proj[owner_id].extend(parse_classic_block_metadata_csv(text))
                elif fname_upper in (
                    'PROGRAM_STRUCTURE.CSV',
                    'ADDRESS_USAGE_SUMMARY.CSV',
                    'REFERENCE_USAGE_SUMMARY.CSV',
                    'NETWORK_INDEX.CSV',
                    'CROSS_REFERENCE_DERIVED.CSV',
                ):
                    classic_derived_by_proj[owner_id][fname_upper] = text
                elif fname_upper == 'DRIVE_PARAMS.CSV':
                    starter_params_by_proj[owner_id] = parse_starter_drive_params_csv(text)
                elif fname_upper == 'BICO_LINKS.CSV':
                    starter_bico_by_proj[owner_id].extend(parse_starter_bico_csv(text))
                elif fname_upper not in _NOISE_CSV_NAMES:
                    classic_other_by_proj[owner_id].append((kind, Path(norm_oid).name, text))
                continue

            if kind in ('TXT', 'TEXT', 'TSV'):
                if fname_upper == 'PROGRAM_STRUCTURE_TREE.TXT':
                    classic_tree_by_proj[owner_id] = text
                elif fname_upper not in _NOISE_TXT_NAMES and not fname_upper.startswith('STEP7_'):
                    classic_other_by_proj[owner_id].append((kind, Path(norm_oid).name, text))
    finally:
        conn.close()

    def _flex_tl_sort_key(entry: tuple[str, str]) -> tuple[int, float, str]:
        head = entry[0].split('…', 1)[0]
        try:
            return (0, float(head), entry[0])
        except ValueError:
            return (1, 0.0, entry[0])

    for tl_obj in flex_textlists_map.values():
        tl_obj['entries'].sort(key=_flex_tl_sort_key)

    # Post-scan enrichment 1: attach TagTable & ScreenFolder metadata from TIA objects.jsonl
    for pid, omap in tia_obj_meta_by_proj.items():
        if not omap:
            continue
        for tag in hmi_tags_by_proj.get(pid, ()):
            if tag.get('tag_table'):
                continue
            meta_o = omap.get(tag.get('_obj_hash', ''))
            if meta_o and 'TagTable' in meta_o.get('parent_type', '') and meta_o.get('parent_name'):
                tag['tag_table'] = meta_o['parent_name']
        for sc in hmi_screens_by_proj.get(pid, ()):
            meta_o = omap.get(sc.get('_obj_hash', ''))
            if meta_o and 'Folder' in meta_o.get('parent_type', '') and meta_o.get('parent_name'):
                sc['folder'] = meta_o['parent_name']

    # Post-scan deduplication: legacy FULL TIA exports contain both TagTable and individual Tag XMLs.
    for pid, ptags in list(plc_tags_by_proj.items()):
        dedup_plc: dict[tuple[str, str, str], dict[str, str]] = {}
        for t in ptags:
            key = (t.get('name', ''), t.get('address', ''), t.get('data_type', ''))
            prev = dedup_plc.get(key)
            if prev is None or (not prev.get('comment') and t.get('comment')):
                dedup_plc[key] = t
        plc_tags_by_proj[pid] = list(dedup_plc.values())

    for pid, htags in list(hmi_tags_by_proj.items()):
        dedup_hmi: dict[tuple[str, str], dict[str, Any]] = {}
        for t in htags:
            key = (t.get('tag_table', ''), t.get('name', ''))
            prev = dedup_hmi.get(key)
            if prev is None:
                dedup_hmi[key] = t
            else:
                prev_score = bool(prev.get('connection')) + bool(prev.get('comment')) + bool(prev.get('events')) + bool(prev.get('scaling'))
                curr_score = bool(t.get('connection')) + bool(t.get('comment')) + bool(t.get('events')) + bool(t.get('scaling'))
                if curr_score > prev_score:
                    dedup_hmi[key] = t
        hmi_tags_by_proj[pid] = list(dedup_hmi.values())

    # Post-scan enrichment 2: remap Classic symbol program labels & deduplicate AWL with human CPU names
    for pid, syms in classic_syms_by_proj.items():
        pmap = classic_prog_map_by_proj.get(pid, {})
        if pmap:
            for s in syms:
                hit = pmap.get(s['program'])
                if hit and hit.get('human_label'):
                    s['program'] = hit['human_label']

    classic_dbs_by_proj: dict[str, list[tuple[str, str]]] = {}
    classic_logic_by_proj: dict[str, list[tuple[str, str]]] = {}
    for pid, awls in classic_awl_by_proj.items():
        cdb, clg = _dedupe_classic_awl(awls, prog_name_map=classic_prog_map_by_proj.get(pid))
        classic_dbs_by_proj[pid] = cdb
        classic_logic_by_proj[pid] = clg

    # The PDF pages and revisions come from the same snapshot as the RAW objects.
    pdf_entries: list[dict[str, Any]] = []
    pdf_coverage_notes: list[str] = []
    addr_to_pdf_pages: dict[str, list[str]] = defaultdict(list)

    snapshot_docs = _snapshot_documents(catalog, manifest, in_scope) if include_pdf else []
    if include_pdf:
        pdf_coverage_notes.append(
            '- PDF: использованы только ревизии и страницы, зафиксированные в снимке.'
            if snapshot_docs else '- PDF: в снимке нет зафиксированных ревизий для выбранной области.'
        )
    for doc in snapshot_docs:
        rev_id = doc['revision_id']
        page_dict = indexed_pdf_pages.get(rev_id, {})
        if not page_dict:
            pdf_coverage_notes.append(
                f'- PDF «{doc["display_name"]}», ревизия `{rev_id}`: в снимке нет индексированного текста.'
            )
            if mode_norm != 'full' or not attach_source_pdfs:
                continue
        pages = [{'page_number': pn, 'text': pt} for pn, pt in sorted(page_dict.items())]
        clean_doc = safe_folder_name(doc['display_name'], 'Схема')
        idx_md, full_md, lookup = _render_schematic_parts(
            doc['display_name'],
            doc['source_name'],
            pages,
            compact_heading_level=2,
        )
        short_doc = doc['display_name'][:32]
        for raw_io, pset in lookup['io_pages'].items():
            ordered_p = sorted(pset)
            p_str = ', '.join(str(p) for p in ordered_p[:8]) + (f'…(+{len(ordered_p) - 8})' if len(ordered_p) > 8 else '')
            ref = f'{short_doc}: стр. {p_str}'
            for variant in _io_addr_variants(raw_io):
                if ref not in addr_to_pdf_pages[variant]:
                    addr_to_pdf_pages[variant].append(ref)
        pdf_entries.append({
            'clean_name': clean_doc,
            'pages_raw': pages,
            'meta': {**doc, 'pages': len(pages)},
            'index_md': idx_md,
            'full_md': full_md,
            'lookup': lookup,
            'full_included': False,
            'text_file': '',
            'pdf_file': '',
        })

    hmi_tag_lookup: dict[str, dict[str, dict[str, Any]]] = {
        pid: {t['name']: t for t in tags} for pid, tags in hmi_tags_by_proj.items()
    }

    # --- Build 01: Hardware, Unified Drives/Motors Summary & Network ---
    drive_rows: list[tuple[str, str, str, str, str]] = []
    seen_drives: set[tuple[str, str, str]] = set()

    def _add_drive(src: str, name: str, order: str, loc: str, info: str) -> None:
        key = (src.casefold(), name.casefold(), order.casefold())
        if key not in seen_drives:
            seen_drives.add(key)
            drive_rows.append((src, name, order, loc, info))

    for proj in selected_projects:
        pid = proj['project_pack_id']
        pname = proj['display_name']
        for hw in hardware_by_proj.get(pid, ()):
            for st in hw.get('stations', ()):
                st_ips = ', '.join(st['ips'])
                for mod in st.get('modules', ()):
                    blob = f'{mod["name"]} {mod["type_id"]}'
                    if _DRIVE_MOTOR_RE.search(blob):
                        _add_drive(pname, f'{st["name"]} / {mod["name"]}', mod['type_id'], ', '.join(mod['addresses']) or st_ips, mod['io_range'])
        for chw in classic_hw_by_proj.get(pid, ()):
            for st in chw.get('stations', ()):
                for rk in st.get('racks', ()):
                    for mod in rk.get('modules', ()):
                        blob = f'{mod["name"]} {mod["order"]}'
                        if _DRIVE_MOTOR_RE.search(blob):
                            _add_drive(pname, f'{st["name"]} / {mod["name"]}', mod['order'], f'Слот {mod["slot"]}', mod['params'])
        for ch in classic_hier_by_proj.get(pid, ()):
            blob = f'{ch["controller"]} {ch["program"]} {ch["order_number"]} {ch["log_path"]}'
            if _DRIVE_MOTOR_RE.search(blob):
                _add_drive(pname, ch['controller'] or ch['program'], ch['order_number'] or ch['program'], ch['station'], ch['log_path'])
        st_sum = starter_summary_by_proj.get(pid)
        st_xml_meta = starter_xml_meta_by_proj.get(pid) or {}
        st_params = starter_params_by_proj.get(pid) or {}
        passports_by_dev: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for pp in st_params.get('passports') or ():
            passports_by_dev[pp['device']].append(pp)
        if st_sum:
            for dev in st_sum.get('devices') or ():
                dname = str(dev.get('name') or dev.get('folder') or 'Drive')
                xmeta = st_xml_meta.get(dname) or {}
                order = (
                    str(dev.get('output_type_name') or '')
                    or str(xmeta.get('output_type_name') or '')
                    or str(dev.get('external_type_name') or '')
                    or str(dev.get('type_name') or '')
                    or 'SINAMICS'
                )
                bus_addr = str(dev.get('bus_address') or xmeta.get('bus_address') or '')
                dev_passports = passports_by_dev.get(dname) or []
                loc_parts = []
                if bus_addr:
                    loc_parts.append(f'Bus {bus_addr}')
                for pp in dev_passports:
                    if pp.get('ip_address') and pp['ip_address'] not in loc_parts:
                        loc_parts.append(pp['ip_address'])
                loc = ', '.join(loc_parts) if loc_parts else 'STARTER'
                details = [f'DO: {dev.get("drive_object_count", 0)}']
                if len(dev_passports) == 1:
                    pp0 = dev_passports[0]
                    if pp0.get('rated_power'):
                        details.append(f'ПЧ {pp0["rated_power"]}')
                    if pp0.get('motor_nameplate'):
                        details.append(f'Двиг. {pp0["motor_nameplate"]}')
                    if pp0.get('telegram'):
                        details.append(f'Телегр. {pp0["telegram"]}')
                    details.append(f'Изм. p*: {pp0.get("changed_p_count", 0)}')
                else:
                    chg_sum = sum(int(pp.get('changed_p_count') or 0) for pp in dev_passports)
                    if dev_passports:
                        details.append(f'Изм. p*: {chg_sum}')
                    else:
                        details.append(f'Изм. парам.: {dev.get("parameters_changed", 0)}/{dev.get("parameters_total", 0)}')
                _add_drive(pname, dname, order, loc, ' · '.join(details))
        for comp in starter_topo_by_proj.get(pid, ()):
            _add_drive(
                pname,
                f'{comp["device"]} / {comp["name"]}' if comp['device'] else comp['name'],
                comp['order_number'] or comp['component_type'] or 'SINAMICS',
                'Топология STARTER',
                comp['component_type'],
            )
    for entry in pdf_entries:
        dname = entry['meta']['display_name']
        for code, pset in sorted(entry['lookup']['order_pages'].items()):
            if _DRIVE_MOTOR_RE.search(code):
                ordered_p = sorted(pset)
                p_str = 'стр. ' + ', '.join(str(p) for p in ordered_p[:12]) + (f'…(+{len(ordered_p) - 12})' if len(ordered_p) > 12 else '')
                _add_drive(f'PDF: {dname}', 'Упоминание на схеме', code, p_str, 'Привод / двигатель / аксессуар ПЧ')

    hw_lines: list[str] = [f'# Железо, привода и сеть — {scope_label}', '']
    if drive_rows:
        hw_lines.append(f'## Сводка приводов, ПЧ и двигателей (автосбор по HW и схемам, {len(drive_rows)} поз.)')
        hw_lines.append('')
        hw_lines.append('| Источник | Узел / Устройство | Заказник / Тип | IP / Слот / Стр. | Детали |')
        hw_lines.append('|---|---|---|---|---|')
        for src, nm, order, loc, info in drive_rows:
            hw_lines.append(
                f'| `{_md_escape(src)}` | {_md_escape(nm)} | `{_md_escape(order)}` '
                f'| `{_md_escape(loc)}` | {_md_escape(info)} |'
            )
        hw_lines.append('')

    has_hw = bool(drive_rows)
    for proj in selected_projects:
        pid = proj['project_pack_id']
        pname = proj['display_name']
        hws = hardware_by_proj.get(pid, [])
        chws = classic_hw_by_proj.get(pid, [])
        chiers = classic_hier_by_proj.get(pid, [])
        conns = hmi_conns_by_proj.get(pid, [])
        if not (hws or chws or chiers or conns or flex_hardware.get(pid)):
            continue
        has_hw = True
        hw_lines.append(f'## Проект: {pname}')
        hw_lines.append('')
        if flex_hardware.get(pid):
            hw_lines.append('### Панели и соединения WinCC flexible 2008')
            hw_lines.extend('- '+line for line in flex_hardware[pid])
            hw_lines.append('')
        for hw in hws:
            if hw.get('subnets'):
                sn = ', '.join(f'`{s["name"]}` ({s["type"]})' for s in hw['subnets'])
                hw_lines.append(f'- **Подсети:** {sn}')
                hw_lines.append('')
            for st in hw.get('stations', []):
                ips = ', '.join(f'`{ip}`' for ip in st['ips']) if st['ips'] else '—'
                hw_lines.append(f'### Узел / станция: `{st["name"]}` (IP: {ips})')
                hw_lines.append('')
                if st['modules']:
                    hw_lines.append('| Слот | Уровень | Элемент | Заказник / GSD | IP / Адрес | I/O и параметры |')
                    hw_lines.append('|---|---|---|---|---|---|')
                    for mod in st['modules']:
                        m_ips = ', '.join(mod['addresses']) if mod['addresses'] else ''
                        extra = '; '.join(x for x in [mod['io_range'], *mod.get('params', ())] if x)
                        hw_lines.append(
                            f'| `{mod["slot"]}` | {mod["depth"]} | {_md_escape(mod["name"])} '
                            f'| `{_md_escape(mod["type_id"])}` | `{m_ips}` | {_md_escape(extra)} |'
                        )
                    hw_lines.append('')

        for chw in chws:
            if chw['subnets']:
                sn = ', '.join(f'`{s["name"]}` ({s["type"]})' for s in chw['subnets'])
                hw_lines.append(f'- **Подсети NetPro (STEP 7 Classic):** {sn}')
            if chw['network_systems']:
                ns = ', '.join(f'`{n["name"]}` ({n["kind"]})' for n in chw['network_systems'])
                hw_lines.append(f'- **Сетевые системы (PROFINET/PROFIBUS):** {ns}')
            hw_lines.append('')
            for st in chw['stations']:
                hw_lines.append(f'### Станция Classic: `{st["name"]}` ({st["family"] or "S7"})')
                hw_lines.append('')
                for rk in st['racks']:
                    rk_title = f'**Рейка `{rk["name"]}`**' + (f' ({rk["hints"]})' if rk['hints'] else '')
                    hw_lines.append(rk_title)
                    hw_lines.append('')
                    if rk['modules']:
                        hw_lines.append('| Слот | Модуль | Заказник / Подсказка | Параметры |')
                        hw_lines.append('|---|---|---|---|')
                        for mod in rk['modules']:
                            hw_lines.append(
                                f'| `{mod["slot"]}` | {_md_escape(mod["name"])} '
                                f'| `{_md_escape(mod["order"])}` | {_md_escape(mod["params"])} |'
                            )
                        hw_lines.append('')

        if chiers:
            hw_lines.append('### Иерархия контроллеров, приводов и программ (`STEP7_HIERARCHY`)')
            hw_lines.append('')
            hw_lines.append('| Станция | Контроллер / Привод | Программа | Заказник | Путь |')
            hw_lines.append('|---|---|---|---|---|')
            for ch in chiers:
                hw_lines.append(
                    f'| {_md_escape(ch["station"])} | `{_md_escape(ch["controller"])}` '
                    f'| `{_md_escape(ch["program"])}` | `{_md_escape(ch["order_number"])}` '
                    f'| `{_md_escape(ch["log_path"])}` |'
                )
            hw_lines.append('')

        if conns:
            hw_lines.append('### Соединения HMI')
            hw_lines.append('')
            hw_lines.append('| Имя | Драйвер | Интерфейс | Протокол | Online |')
            hw_lines.append('|---|---|---|---|---|')
            for cn in conns:
                hw_lines.append(
                    f'| `{_md_escape(cn["name"])}` | {_md_escape(cn["driver"])} '
                    f'| `{cn["interface"]}` | `{cn["protocol"]}` | `{cn["online"]}` |'
                )
            hw_lines.append('')
    if not has_hw:
        hw_lines.append('*(Экспорт аппаратной конфигурации отсутствует в выбранной области.)*')
        hw_lines.append('')

    # --- Build 02 (Compact Tags, Symbols & DB Directory) and 04 (Full DB / UDT Definitions) ---
    tags_lines: list[str] = [f'# Теги ПЛК, таблицы символов и оглавление DB — {scope_label}', '']
    db_lines: list[str] = [
        f'# Полные структуры блоков данных (DB / UDT) — {scope_label}',
        '',
        '*(Для неоптимизированных TIA DB колонка `~Адрес` рассчитана по выравниванию S7-300/400 Standard DB.)*',
        '',
    ]
    has_tags_content = False
    has_db_content = False

    for proj in selected_projects:
        pid = proj['project_pack_id']
        pname = proj['display_name']
        ptags = plc_tags_by_proj.get(pid, [])
        csyms = classic_syms_by_proj.get(pid, [])
        dbs = dbs_by_proj.get(pid, [])
        cdbs = classic_dbs_by_proj.get(pid, [])

        if ptags or csyms or dbs or cdbs:
            has_tags_content = True
            tags_lines.append(f'## Проект: {pname}')
            tags_lines.append('')
            if ptags:
                tags_lines.append(f'### Таблица тегов ПЛК TIA ({len(ptags)} шт.)')
                tags_lines.append('')
                tags_lines.append('| Адрес | Имя тега | Тип | Комментарий |')
                tags_lines.append('|---|---|---|---|')
                for t in sorted(ptags, key=lambda x: (x['address'], x['name'])):
                    tags_lines.append(
                        f'| `{_md_escape(t["address"])}` | `{_md_escape(t["name"])}` '
                        f'| `{_md_escape(t["data_type"])}` | {_md_escape(t["comment"])} |'
                    )
                tags_lines.append('')
            if csyms:
                tags_lines.append(f'### Таблица символов STEP 7 Classic ({len(csyms)} шт.)')
                tags_lines.append('')
                tags_lines.append('| Контроллер / Программа | Адрес | Символ | Тип | Комментарий |')
                tags_lines.append('|---|---|---|---|---|')
                for s in sorted(csyms, key=lambda x: (x['program'], x['address'], x['symbol'])):
                    tags_lines.append(
                        f'| `{_md_escape(s["program"])}` | `{_md_escape(s["address"])}` '
                        f'| `{_md_escape(s["symbol"])}` | `{_md_escape(s["data_type"])}` '
                        f'| {_md_escape(s["comment"])} |'
                    )
                tags_lines.append('')
            if (dbs or cdbs) and mode_norm == 'full':
                tags_lines.append('### Оглавление блоков данных DB / UDT *(полные структуры см. в `04_БЛОКИ_ДАННЫХ_DB.md`)*')
                tags_lines.append('')
                tags_lines.append('| Блок | Тип / Экземпляр | Поля / Строки | Описание |')
                tags_lines.append('|---|---|---:|---|')
                for db in sorted(
                    dbs,
                    key=lambda x: (int(x['number']) if str(x['number']).isdigit() else 99999, x['name']),
                ):
                    mcnt = sum(len(ms) for ms in db['sections'].values())
                    kind_s = f'{db["kind"]} [{db["instance_of"]}]' if db['instance_of'] else db['kind']
                    tags_lines.append(
                        f'| `DB{db["number"]}` (`{_md_escape(db["name"])}`) | {_md_escape(kind_s)} '
                        f'| {mcnt} | {_md_escape(db["title"] or db["comment"])} |'
                    )
                for lbl, body in cdbs:
                    m_title = re.search(r'^\s*TITLE\s*=\s*(.+)$', body[:1024], re.I | re.M)
                    desc = m_title.group(1).strip() if m_title else ''
                    tags_lines.append(
                        f'| `{_md_escape(lbl)}` | Classic AWL | {len(body.splitlines())} | {_md_escape(desc[:90])} |'
                    )
                tags_lines.append('')

        if dbs or cdbs:
            has_db_content = True
            db_lines.append(f'## Проект: {pname}')
            db_lines.append('')
            if dbs:
                db_lines.append(f'### Блоки данных TIA DB ({len(dbs)} шт.)')
                db_lines.append('')
                for db in sorted(
                    dbs,
                    key=lambda x: (int(x['number']) if str(x['number']).isdigit() else 99999, x['name']),
                ):
                    header = f'#### DB{db["number"]} — `{db["name"]}` ({db["kind"]})'
                    if db['instance_of']:
                        header += f' [экземпляр `{db["instance_of"]}`]'
                    db_lines.append(header)
                    if db['title'] or db['comment']:
                        db_lines.append(f'> {_md_escape(db["title"] or db["comment"])}')
                    db_lines.append('')
                    has_members = False
                    for sec_name, members in db['sections'].items():
                        has_members = True
                        db_lines.append(f'**Секция `{sec_name}`:**')
                        db_lines.append('')
                        db_lines.append('| ~Адрес | Поле | Тип | Старт | Retain | Комментарий |')
                        db_lines.append('|---|---|---|---|---|---|')
                        for m in members:
                            db_lines.append(
                                f'| `{m.get("offset", "")}` | `{_md_escape(m["name"])}` | `{_md_escape(m["data_type"])}` '
                                f'| `{_md_escape(m["start_value"])}` | `{m["remanence"]}` '
                                f'| {_md_escape(m["comment"])} |'
                            )
                        db_lines.append('')
                    if not has_members:
                        db_lines.append('*(Экземплярный DB наследует интерфейс своего FB.)*')
                        db_lines.append('')
            if cdbs:
                db_lines.append(f'### Блоки данных STEP 7 Classic DB / UDT ({len(cdbs)} шт., без дублей)')
                db_lines.append('')
                for lbl, body in cdbs:
                    db_lines.append(f'#### `{lbl}`')
                    db_lines.append('```awl')
                    db_lines.append(body.strip())
                    db_lines.append('```')
                    db_lines.append('')

    # --- Build 03: PLC Logic (TIA OB/FB/FC + Classic deduplicated OB/FB/FC) ---
    logic_lines: list[str] = [f'# Логика ПЛК (OB / FB / FC) — {scope_label}', '']
    kind_order = {'OB': 0, 'FB': 1, 'FC': 2}
    has_logic_content = False

    # Compact TOC of logic blocks at the top of 03_ЛОГИКА_ПЛК.md for fast 1M navigation
    logic_toc: list[str] = []
    for proj in selected_projects:
        pid = proj['project_pack_id']
        pname = proj['display_name']
        for blk in sorted(
            logic_by_proj.get(pid, []),
            key=lambda b: (kind_order.get(b['kind'], 9), int(b['number']) if str(b['number']).isdigit() else 99999, b['name']),
        ):
            logic_toc.append(
                f'| `{_md_escape(pname)}` | `{blk["kind"]}{blk["number"]}` (`{_md_escape(blk["name"])}`) '
                f'| `{blk["language"]}` | {len(blk["networks"])} NW | {_md_escape(blk["title"] or blk["comment"])} |'
            )
        for lbl, body in classic_logic_by_proj.get(pid, []):
            nw_cnt = len(re.findall(r'^\s*NETWORK\b', body, re.I | re.M))
            logic_toc.append(
                f'| `{_md_escape(pname)}` | `{_md_escape(lbl)}` | `AWL` | {nw_cnt} NW | {len(body.splitlines())} строк |'
            )
    if logic_toc:
        logic_lines.append(f'## Оглавление блоков логики ({len(logic_toc)} шт.)')
        logic_lines.append('')
        logic_lines.append('| Проект | Блок | Язык | Нетворки | Описание / Объём |')
        logic_lines.append('|---|---|---|---|---|')
        logic_lines.extend(logic_toc)
        logic_lines.append('')

    for proj in selected_projects:
        pid = proj['project_pack_id']
        pname = proj['display_name']
        blocks = logic_by_proj.get(pid, [])
        clg = classic_logic_by_proj.get(pid, [])
        others = classic_other_by_proj.get(pid, [])
        if not (blocks or clg or others):
            continue
        has_logic_content = True
        logic_lines.append(f'## Проект: {pname}')
        logic_lines.append('')
        for blk in sorted(
            blocks,
            key=lambda b: (
                kind_order.get(b['kind'], 9),
                int(b['number']) if str(b['number']).isdigit() else 99999,
                b['name'],
            ),
        ):
            logic_lines.append(f'### {blk["kind"]}{blk["number"]} — `{blk["name"]}` ({blk["language"]})')
            if blk['title'] or blk['comment']:
                logic_lines.append(f'> {_md_escape(blk["title"] or blk["comment"])}')
            if blk['calls']:
                logic_lines.append(f'- **Вызывает:** {", ".join(f"`{c}`" for c in blk["calls"])}')
            if blk['interface']:
                iface_parts = []
                for sec_name, members in blk['interface'].items():
                    if sec_name == 'Return' and len(members) == 1 and members[0]['data_type'] == 'Void':
                        continue
                    summary = ', '.join(f'`{m["name"]}:{m["data_type"]}`' for m in members)
                    iface_parts.append(f'{sec_name}=[{summary}]')
                if iface_parts:
                    logic_lines.append(f'- **Интерфейс:** {"; ".join(iface_parts)}')
            logic_lines.append('')
            for nw in blk['networks']:
                nw_hdr = f'**NW{nw["number"]:02d}**'
                if nw['title']:
                    nw_hdr += f' — {nw["title"]}'
                if nw['comment'] and nw['comment'] != nw['title']:
                    nw_hdr += f' *(комм.: {nw["comment"]})*'
                logic_lines.append(nw_hdr)
                if nw['statements']:
                    logic_lines.append('```text')
                    logic_lines.extend(nw['statements'])
                    logic_lines.append('```')
                else:
                    logic_lines.append('*(пустой нетворк)*')
                logic_lines.append('')
        if clg:
            logic_lines.append(f'### Блоки логики STEP 7 Classic AWL/STL ({len(clg)} шт., без дублей)')
            logic_lines.append('')
            for lbl, body in clg:
                logic_lines.append(f'#### `{lbl}`')
                logic_lines.append('```awl')
                logic_lines.append(body.strip())
                logic_lines.append('```')
                logic_lines.append('')
        if others:
            logic_lines.append('### Дополнительные текстовые исходники')
            logic_lines.append('')
            for knd, name, body in sorted(others, key=lambda x: x[1]):
                logic_lines.append(f'#### `{name}` ({knd})')
                logic_lines.append('```text')
                logic_lines.append(body.strip())
                logic_lines.append('```')
                logic_lines.append('')

    # --- Build 07 (HMI Screens, Animations, TextLists, VBScripts) & 08 (HMI Tags grouped by TagTable) ---
    hmi_screens_lines: list[str] = [f'# Панели оператора (HMI): экраны, анимации, списки и скрипты — {scope_label}', '']
    hmi_tags_lines: list[str] = [f'# Полный каталог тегов HMI (по узлам / TagTable) — {scope_label}', '']
    has_hmi_screens = False
    has_hmi_tags = False

    for proj in selected_projects:
        pid = proj['project_pack_id']
        pname = proj['display_name']
        htags = hmi_tags_by_proj.get(pid, [])
        screens = hmi_screens_by_proj.get(pid, [])
        tlists = hmi_textlists_by_proj.get(pid, [])
        scripts = hmi_scripts_by_proj.get(pid, [])
        tmap = hmi_tag_lookup.get(pid, {})

        if flex_events.get(pid):
            has_hmi_screens = True
            hmi_screens_lines.extend([f'## События других объектов WinCC flexible · {pname}', '', *flex_events[pid], ''])
        if flex_alarms.get(pid):
            has_hmi_screens = True
            hmi_screens_lines.extend([f'## Аварии WinCC flexible · {pname}', '', *flex_alarms[pid], ''])
        if screens or tlists or scripts:
            has_hmi_screens = True
            hmi_screens_lines.append(f'## Проект HMI: {pname}')
            hmi_screens_lines.append('')

            if screens:
                hmi_screens_lines.append(f'### Экраны HMI ({len(screens)} шт.)')
                hmi_screens_lines.append('')
                for sc in sorted(
                    screens,
                    key=lambda s: (int(s['number']) if str(s['number']).isdigit() else 99999, s['name']),
                ):
                    if not sc['controls'] and not sc['captions'] and not sc.get('flex'):
                        continue
                    folder_s = f', папка `{sc["folder"]}`' if sc.get('folder') else ''
                    hmi_screens_lines.append(f'#### Экран `{sc["name"]}` (#{sc["number"] or "—"}, {sc["kind"]}{folder_s})')
                    for ctrl in sc['controls']:
                        tag_parts = []
                        for tn in ctrl['tags']:
                            info = tmap.get(tn)
                            addr = info['address'] if info and info.get('address') else ''
                            dtype = info['data_type'] if info and info.get('data_type') else ''
                            meta_s = ', '.join(x for x in (addr, dtype) if x)
                            tag_parts.append(f'`{tn}` ({meta_s})' if meta_s else f'`{tn}`')
                        ev_parts = [f'`{ev}`' for ev in ctrl['events']]
                        anim_parts = ctrl.get('animations') or []
                        lbl = f'"{ctrl["label"]}"' if ctrl['label'] else '(без подписи)'
                        rhs_items = []
                        if tag_parts:
                            rhs_items.append('теги: ' + ', '.join(tag_parts))
                        if ev_parts:
                            rhs_items.append('события: ' + '; '.join(ev_parts))
                        if anim_parts:
                            rhs_items.append('анимации: ' + '; '.join(anim_parts))
                        if ctrl.get('textlist'):
                            rhs_items.append(f'список: `{ctrl["textlist"]}`')
                        hmi_screens_lines.append(f'- [{ctrl["kind"]}] {lbl} → ' + ' | '.join(rhs_items))
                    if sc['captions']:
                        hmi_screens_lines.append('- *Статические подписи:* ' + ' | '.join(sc['captions']))
                    hmi_screens_lines.append('')

            if tlists:
                hmi_screens_lines.append(f'### Текстовые списки (`TextList`, {len(tlists)} шт.)')
                hmi_screens_lines.append('')
                for tl in sorted(tlists, key=lambda x: x['name']):
                    if not tl['entries']:
                        continue
                    pairs = '; '.join(f'`{k}`={v}' for k, v in tl['entries'])
                    hmi_screens_lines.append(f'- **`{tl["name"]}`** ({tl["range"]}): {pairs}')
                hmi_screens_lines.append('')

            if scripts:
                hmi_screens_lines.append(f'### Скрипты HMI (`VBScript`, {len(scripts)} шт.)')
                hmi_screens_lines.append('')
                for sc in sorted(scripts, key=lambda x: x['name']):
                    hmi_screens_lines.append(f'#### `{sc["name"]}`')
                    hmi_screens_lines.append('```vb')
                    hmi_screens_lines.append(sc['code'].strip())
                    hmi_screens_lines.append('```')
                    hmi_screens_lines.append('')

        if htags:
            has_hmi_tags = True
            hmi_tags_lines.append(f'## Проект HMI: {pname} ({len(htags)} тегов)')
            hmi_tags_lines.append('')
            by_table: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for t in htags:
                by_table[t.get('tag_table') or 'Общая таблица тегов'].append(t)
            if len(by_table) > 1:
                hmi_tags_lines.append(
                    '**Узлы / таблицы тегов (`TagTable`):** '
                    + ', '.join(f'`{tbl}` ({len(items)})' for tbl, items in sorted(by_table.items(), key=lambda kv: kv[0].casefold()))
                )
                hmi_tags_lines.append('')
            for tbl_name, tbl_tags in sorted(by_table.items(), key=lambda kv: kv[0].casefold()):
                hmi_tags_lines.append(f'### Таблица тегов: `{tbl_name}` ({len(tbl_tags)} шт.)')
                hmi_tags_lines.append('')
                hmi_tags_lines.append('| Имя тега | Адрес ПЛК | Тип | Соединение | Масштаб / События / Multiplex | Комментарий |')
                hmi_tags_lines.append('|---|---|---|---|---|---|')
                for t in sorted(tbl_tags, key=lambda x: (x['connection'], x['address'], x['name'])):
                    extras = [
                        x for x in (
                            t.get('scaling', ''),
                            'Retain' if t.get('persistency') == 'true' else '',
                            f'Start={t["start_value"]}' if t.get('start_value') else '',
                            t.get('multiplex', ''),
                            *(t.get('events') or ()),
                        ) if x
                    ]
                    extra_col = '; '.join(extras)
                    hmi_tags_lines.append(
                        f'| `{_md_escape(t["name"])}` | `{_md_escape(t["address"])}` '
                        f'| `{_md_escape(t["data_type"])}` | `{_md_escape(t["connection"])}` '
                        f'| {_md_escape(extra_col)} | {_md_escape(t["comment"])} |'
                    )
                hmi_tags_lines.append('')

    # --- Build 05: Cross-References (TIA + Classic Derived XREF + Pre-linked PDF Pages) ---
    xref_lines: list[str] = [f'# Сводные связи и перекрёстные ссылки (XREF) — {scope_label}', '']
    raw_crossref_items: list[tuple[str, str]] = []  # (project_name, raw_csv_str)

    plc_name_to_addr: dict[str, str] = {}
    for pid, ptags in plc_tags_by_proj.items():
        for t in ptags:
            naddr = _normalize_addr(t['address'])
            if t['name'] and naddr:
                plc_name_to_addr[t['name']] = naddr

    addr_to_hmi: dict[str, set[str]] = defaultdict(set)
    db_num_projects: dict[int, set[str]] = defaultdict(set)
    for pid, screens in hmi_screens_by_proj.items():
        tmap = hmi_tag_lookup.get(pid, {})
        pname = pid_to_name.get(pid, pid)
        for sc in screens:
            for tn in sc['tags']:
                info = tmap.get(tn)
                if info and info.get('address'):
                    for v in _io_addr_variants(info['address']):
                        addr_to_hmi[v].add(f'{pname}:{sc["name"]} [{tn}]')
    for pid, htags in hmi_tags_by_proj.items():
        pname = pid_to_name.get(pid, pid)
        for t in htags:
            m = _DB_NUM_RE.search(t['address'] or '')
            if m:
                db_num_projects[int(m.group(1))].add(pname)
    for pid, dbs in dbs_by_proj.items():
        pname = pid_to_name.get(pid, pid)
        for db in dbs:
            if str(db['number']).isdigit():
                db_num_projects[int(db['number'])].add(pname)
    for pid, cdbs in classic_dbs_by_proj.items():
        pname = pid_to_name.get(pid, pid)
        for lbl, _ in cdbs:
            m = _DB_NUM_RE.search(lbl)
            if m:
                db_num_projects[int(m.group(1))].add(pname)

    signal_writes: dict[str, set[str]] = defaultdict(set)
    signal_reads: dict[str, set[str]] = defaultdict(set)
    call_tree_lines: list[str] = []

    for pid, blocks in logic_by_proj.items():
        pname = pid_to_name.get(pid, pid)
        for blk in sorted(blocks, key=lambda b: (kind_order.get(b['kind'], 9), b['name'])):
            blk_label = f'{blk["kind"]}{blk["number"]}({blk["name"]})'
            if blk['calls']:
                call_tree_lines.append(
                    f'- `{pname}` / **`{blk_label}`** → ' + ', '.join(f'`{c}`' for c in blk['calls'])
                )
            for nw in blk['networks']:
                loc = f'{blk["kind"]}{blk["number"]} NW{nw["number"]:02d}'
                for op in nw['writes']:
                    if not op.startswith('#'):
                        signal_writes[op].add(loc)
                for op in nw['reads']:
                    if not op.startswith('#'):
                        signal_reads[op].add(loc)

    has_xref_content = False
    for pid, tags in hmi_tags_by_proj.items():
        flex_tags = [t for t in tags if t.get('flex') and t.get('resolution') != 'internal']
        if not flex_tags:
            continue
        has_xref_content = True
        xref_lines.extend([f'## WinCC flexible · {pid_to_name.get(pid,pid)}','',
                          '| Тег HMI | Операнд | Снимок символа | Статус | PDF |','|---|---|---|---|---|'])
        for t in flex_tags:
            variants = _io_addr_variants(t['resolved'])
            if t['symbol']:
                variants.add(t['symbol'])
            for v in variants:
                addr_to_hmi[v].add(t['name'])
            pages = sorted({p for v in variants for p in addr_to_pdf_pages.get(v,())})
            xref_lines.append('| '+' | '.join(_md_escape(v) for v in (
                t['name'],t['address'],t['symbol'],t['resolution'],', '.join(pages)))+' |')
        xref_lines.append('')
    if call_tree_lines:
        has_xref_content = True
        xref_lines.append('## Дерево вызовов блоков TIA ПЛК')
        xref_lines.append('')
        xref_lines.extend(call_tree_lines)
        xref_lines.append('')

    shared_dbs = {dbn: sorted(ps) for dbn, ps in db_num_projects.items() if len(ps) > 1}
    if shared_dbs:
        has_xref_content = True
        xref_lines.append('## Общие номера DB между проектами (зоны обмена / привязки HMI)')
        xref_lines.append('')
        xref_lines.append('| DB | Встречается в проектах |')
        xref_lines.append('|---|---|')
        for dbn in sorted(shared_dbs):
            xref_lines.append(f'| `DB{dbn}` | {", ".join(shared_dbs[dbn])} |')
        xref_lines.append('')

    all_ops = sorted(set(signal_writes) | set(signal_reads))
    io_rows: list[str] = []
    db_rows: list[str] = []
    for op in all_ops:
        resolved_addr = plc_name_to_addr.get(op) or (_normalize_addr(op) if _PLC_ADDR_RE.match(op) else '')
        w_str = ', '.join(sorted(signal_writes.get(op, set())))
        r_str = ', '.join(sorted(signal_reads.get(op, set())))
        variants = _io_addr_variants(resolved_addr)
        hmi_hits: list[str] = []
        pdf_hits: list[str] = []
        for v in variants:
            hmi_hits.extend(sorted(addr_to_hmi.get(v, ())))
            for ph in addr_to_pdf_pages.get(v, ()):
                if ph not in pdf_hits:
                    pdf_hits.append(ph)
        hmi_str = '; '.join(list(dict.fromkeys(hmi_hits))[:5])
        pdf_str = '; '.join(pdf_hits[:4])
        if resolved_addr and re.match(r'^(?:P?[IQM])', resolved_addr):
            io_rows.append(
                f'| `{_md_escape(resolved_addr)}` | `{_md_escape(op)}` | {_md_escape(w_str)} '
                f'| {_md_escape(r_str)} | {_md_escape(hmi_str)} | {_md_escape(pdf_str)} |'
            )
        elif '.' in op or op.upper().startswith('DB'):
            db_rows.append(
                f'| `{_md_escape(resolved_addr or "—")}` | `{_md_escape(op)}` | {_md_escape(w_str)} '
                f'| {_md_escape(r_str)} | {_md_escape(hmi_str)} |'
            )
        else:
            io_rows.append(
                f'| `{_md_escape(resolved_addr or "—")}` | `{_md_escape(op)}` | {_md_escape(w_str)} '
                f'| {_md_escape(r_str)} | {_md_escape(hmi_str)} | {_md_escape(pdf_str)} |'
            )

    if io_rows:
        has_xref_content = True
        xref_lines.append('## Сигналы I/O и меркеры TIA (`I / Q / PI / PQ / M` ↔ HMI ↔ PDF)')
        xref_lines.append('')
        xref_lines.append('| Адрес | Символ | Запись (W) | Чтение (R) | Экраны HMI | Стр. схемы PDF |')
        xref_lines.append('|---|---|---|---|---|---|')
        xref_lines.extend(io_rows)
        xref_lines.append('')

    if db_rows:
        has_xref_content = True
        xref_lines.append('## Переменные DB TIA, используемые в логике ПЛК')
        xref_lines.append('')
        xref_lines.append('| Адрес | Переменная | Запись (W) | Чтение (R) | Экраны HMI |')
        xref_lines.append('|---|---|---|---|---|')
        xref_lines.extend(db_rows)
        xref_lines.append('')

    for proj in selected_projects:
        pid = proj['project_pack_id']
        dmap = classic_derived_by_proj.get(pid)
        tree_txt = classic_tree_by_proj.get(pid)
        if not dmap and not tree_txt:
            continue
        pname = proj['display_name']
        sym_lkp: dict[str, str] = {}
        for s in classic_syms_by_proj.get(pid, ()):
            if s.get('symbol') and s.get('address'):
                for v in _io_addr_variants(s['address']):
                    sym_lkp.setdefault(v, s['symbol'])
        sum_lines, raw_csv = _render_classic_derived_csvs(
            dmap or {},
            sym_lookup=sym_lkp,
            hmi_lookup=addr_to_hmi,
            pdf_lookup=addr_to_pdf_pages,
            prog_tree_text=tree_txt,
        )
        if sum_lines:
            has_xref_content = True
            xref_lines.append(f'## Перекрёстные ссылки STEP 7 Classic — {pname}')
            xref_lines.append('')
            xref_lines.extend(sum_lines)
        if raw_csv:
            raw_crossref_items.append((pname, raw_csv))

    # --- Build Classic Protected / Truncated Coverage Inventory ---
    protected_notes: list[str] = []
    for proj in selected_projects:
        pid = proj['project_pack_id']
        pname = proj['display_name']
        prot = classic_protected_by_proj.get(pid, [])
        if prot:
            by_ctrl: dict[tuple[str, str], list[str]] = defaultdict(list)
            for row in prot:
                ctrl_lbl = row['controller'] or row['program'] or 'CPU'
                lang_lbl = row['language'] or 'PROTECTED'
                by_ctrl[(ctrl_lbl, lang_lbl)].append(row['block'])
            parts = []
            for (ctrl_lbl, lang_lbl), blks in sorted(by_ctrl.items()):
                uniq = list(dict.fromkeys(blks))
                sample = ', '.join(uniq[:10]) + (f' … (+{len(uniq) - 10})' if len(uniq) > 10 else '')
                parts.append(f'`{ctrl_lbl}` [{lang_lbl}, {len(uniq)} шт.]: {sample}')
            protected_notes.append(
                f'- **Защищённые / Safety-блоки STEP 7 Classic (`{pname}`, всего {len(prot)} шт. — внутренний код недоступен, НЕ додумывать!):** '
                + '; '.join(parts)
            )
        man = classic_manual_by_proj.get(pid, [])
        if man:
            blks = ', '.join(f'`{m["controller"]}/{m["block"]}`' if m['controller'] else f'`{m["block"]}`' for m in man[:15])
            extra = f' … (+{len(man) - 15})' if len(man) > 15 else ''
            protected_notes.append(
                f'- **Неполные / усечённые исходники STEP 7 Classic (`{pname}`, `MANUAL_REQUIRED`):** {blks}{extra} — требуется ручная проверка в STEP 7.'
            )

    # --- Assemble Layer Strings ---
    hw_md = '\n'.join(hw_lines)
    tags_md = '\n'.join(tags_lines)
    db_md = '\n'.join(db_lines)
    logic_md = '\n'.join(logic_lines)
    hmi_screens_md = '\n'.join(hmi_screens_lines)
    hmi_tags_md = '\n'.join(hmi_tags_lines)
    xref_md = '\n'.join(xref_lines)
    starter_md, has_starter_content = _render_starter_markdown(
        scope_label,
        selected_projects,
        starter_summary_by_proj,
        starter_params_by_proj,
        starter_bico_by_proj,
        starter_xml_meta_by_proj,
        mode_norm=mode_norm,
    )
    merged_xref_csv = _merge_crossref_csvs(raw_crossref_items)

    indexed_members = [p for p in selected_projects if indexed_obj_counts.get(p['project_pack_id'], 0) > 0]
    missing_members = [p for p in selected_projects if indexed_obj_counts.get(p['project_pack_id'], 0) == 0]
    budget_notes: list[str] = []

    payloads: dict[str, bytes | Path] = {}
    written_files: list[dict[str, Any]] = []
    docs_api = Documents(catalog) if (include_pdf and attach_source_pdfs) else None

    def plan_text(filename: str, content: str) -> dict[str, Any]:
        """Queue UTF-8 bytes for staging and return size and hash for the file table."""
        data = content.encode('utf-8')
        payloads[filename] = data
        return {'file': filename, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}

    def _build_prompt_header(
        *,
        is_multifile: bool,
        file_table_rows: list[tuple[str, str, int, str]] | None = None,
        total_pack_bytes: int = 0,
        text_pack_bytes: int = 0,
        core_pack_bytes: int = 0,
    ) -> str:
        """Render the common instruction, source coverage, and optional file map.

        In either layout the coverage status and counters describe the whole
        snapshot. Project details, retained rows, and concrete gaps are scoped.
        File table metrics describe the output layout supplied by the caller.
        """
        mode_label = (
            f'Пакет для ИИ (3 слоя, до {max_files} файлов, до {max_bytes / 1048576:.0f} МБ)'
            if is_multifile
            else f'Единый файл для чата (до {max_bytes / 1048576:.0f} МБ)'
        )
        lines: list[str] = [
            f'# Инструкция, промпт и карта данных — {scope_label}',
            '',
            f'- **Область:** `{scope_label}`',
            f'- **Режим выгрузки:** {mode_label}',
            f'- **Сформировано (UTC):** `{datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")}`',
            '',
            '## Инструкция для ИИ (System Prompt)',
            '',
            '```text',
            f'Ты — ведущий инженер АСУ ТП и наладчик промышленного оборудования Siemens ({scope_label}).',
            'Перед тобой данные из снимка индекса Factory Exporter. Учитывай статус и границы покрытия ниже.',
            'Используй исторические объекты только как справку о предыдущих выгрузках.',
            '',
            'ОБЯЗАТЕЛЬНЫЙ 2-ШАГОВЫЙ АЛГОРИТМ РАБОТЫ:',
            '1. ШАГ 1 (Навигация без галлюцинаций): сначала найди нужный узел, сигнал, тег, адрес или страницу схемы в файлах Ядра',
            '   (01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ, 02_ТЕГИ_И_СИМВОЛЫ, 05_СВЯЗИ_XREF_СВОДКА, 06_СХЕМЫ_ОГЛАВЛЕНИЕ_И_ИНДЕКС).',
            '2. ШАГ 2 (Подтверждение по исходнику): перейди по найденным ссылкам (блок + NW, экран HMI, Страница N схемы)',
            '   в файл-источник (03_ЛОГИКА_ПЛК, 04_БЛОКИ_ДАННЫХ_DB, 07_HMI_ЭКРАНЫ_И_СКРИПТЫ, 08_HMI_ВСЕ_ТЕГИ,',
            '   09_XREF_ПОСТРОЧНЫЙ.csv, 10+_СХЕМА_*.md) и сверь точную логику/условие/контакт перед ответом.',
            '',
            'ПРАВИЛА ИНЖЕНЕРНОГО ОТВЕТА:',
            '- Строго разделяй: (А) Подтверждённые факты (адреса, блоки, NW, теги, заказники, стр. PDF),',
            '  (Б) Инженерные гипотезы, (В) Пробелы данных (отсутствующие проекты, Know-How/Safety блоки, тексты DiscreteAlarm).',
            '- Всегда давай сквозную цепочку: Кнопка/Датчик/HMI → Тег/Адрес → Блок ПЛК (NW) → Выход/ПЧ/Реле/Механизм → Лист схемы.',
            '- Отдельно выделяй: (1) Диагностику БЕЗ ПК (светодиоды, мультиметр, экраны HMI, ПЧ, пневматика/клапаны)',
            '  и (2) Что требует онлайн-подключения (ПК / TIA Portal / STEP 7 / STARTER).',
            '- ЗАПРЕЩЕНО выдумывать адреса, уставки, заказники, тексты аварий и внутренний код защищённых/отсутствующих блоков.',
            '```',
            '',
        ]

        if is_multifile:
            lines.extend([
                '## Маршрутизатор: какой вопрос → какие файлы открывать',
                '',
                '| Вопрос инженера / электрика | Шаг 1 (Ядро) | Шаг 2 (Исходники для проверки) |',
                '|---|---|---|',
                '| Железо, модули, IP, привода, моторы, заказники | `01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md`, `06_СХЕМЫ_ОГЛАВЛЕНИЕ_И_ИНДЕКС.md` | `10+_СХЕМА_*.md` (и `.pdf`, если приложен) |',
                '| Почему не работает узел / блокировка / цепочка сигнала | `05_СВЯЗИ_XREF_СВОДКА.md`, `02_ТЕГИ_И_СИМВОЛЫ.md` | `03_ЛОГИКА_ПЛК.md`, `04_БЛОКИ_ДАННЫХ_DB.md` |',
                '| Кнопка HMI, почему серая/неактивна, уставки, масштаб, скрипты | `07_HMI_ЭКРАНЫ_И_СКРИПТЫ.md`, `08_HMI_ВСЕ_ТЕГИ.md` | `05_СВЯЗИ_XREF_СВОДКА.md`, `03_ЛОГИКА_ПЛК.md` |',
                '| Клеммы, реле, контакторы, автоматы (`-KM1`, `-Q1`), 24V/400V | `06_СХЕМЫ_ОГЛАВЛЕНИЕ_И_ИНДЕКС.md` | `10+_СХЕМА_*.md`, оригинальный `.pdf` |',
                '| Полная построчная трассировка AWL/STL | `05_СВЯЗИ_XREF_СВОДКА.md` | `09_XREF_ПОСТРОЧНЫЙ.csv`, `03_ЛОГИКА_ПЛК.md` |',
                *(
                    ('| Привода SINAMICS, уставки, параметры p/r, BICO-связи, DCC | `01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md` | `05b_ПРИВОДА_STARTER.md` |',)
                    if has_starter_content
                    else ()
                ),
                '',
            ])

        if file_table_rows:
            total_tok = _est_tokens(text_pack_bytes)
            core_tok = _est_tokens(core_pack_bytes)
            if total_tok <= CONTEXT_1M_TOKENS:
                verdict = (
                    f'**Помещается в окно 1M токенов целиком** (весь текст {_fmt_tokens(total_tok)} токенов) — '
                    'загружайте в нейросеть сразу все файлы папки.'
                )
            elif core_tok <= CONTEXT_1M_TOKENS:
                verdict = (
                    f'**Весь текстовый пакет {_fmt_tokens(total_tok)} токенов** (больше окна 1M): '
                    f'файлы **Слоя A (Ядро)** занимают {_fmt_size_mb_kb(core_pack_bytes)} ({_fmt_tokens(core_tok)} токенов) '
                    'и помещаются в 1M целиком. Загружайте все файлы в проект/чат с поиском по файлам, '
                    'либо при жёстком лимите окна загружайте Ядро + нужный файл логики/схемы.'
                )
            else:
                verdict = (
                    f'**Крупный пакет ({_fmt_tokens(total_tok)} токенов)** — используйте чат/проект '
                    'с индексацией и поиском по прикреплённым файлам.'
                )
            lines.extend([
                '## Оценка объёма и карта файлов папки',
                '',
                f'- **Файлов в папке:** `{len(file_table_rows)} / {max_files}` · **Общий размер:** `{_fmt_size_mb_kb(total_pack_bytes)} / {max_bytes / 1048576:.0f} МБ`',
                f'- **Рекомендация для окна 1M:** {verdict}',
                '',
                '| Файл | Слой | Размер | ~Токены | Назначение |',
                '|---|---|---:|---:|---|',
            ])
            for fname, layer, fbytes, purpose in file_table_rows:
                tok_col = '*(бинарный PDF)*' if fname.lower().endswith('.pdf') else _fmt_tokens(_est_tokens(fbytes))
                lines.append(f'| `{fname}` | {layer} | {_fmt_size_mb_kb(fbytes)} | {tok_col} | {purpose} |')
            lines.append('')

        lines.extend([
            '## Состав проектов и покрытие индекса',
            '',
            f'- Снимок `{active_id}` · coverage_status **`{coverage_status}`**',
            f'- По всему снимку: retained_missing **{retained_missing_count}**, '
            f'skipped_objects **{len(skipped_objects)}**, document_gaps **{len(document_gaps)}**.',
            '',
            '| Проект | Среда | Версия RAW | Дата выгрузки | Полнота версии | Статус объектов RAW | AVAILABLE |',
            '|---|---|---|---|---|---|---:|',
        ])
        for p in selected_projects:
            pid = p['project_pack_id']
            cnt = indexed_obj_counts.get(pid, 0)
            version = source_versions.get(pid, {})
            if cnt:
                status = 'ПРОИНДЕКСИРОВАНЫ ДОСТУПНЫЕ ОБЪЕКТЫ'
            elif retained_counts.get(pid):
                status = 'ТОЛЬКО ИСТОРИЧЕСКИЕ ОБЪЕКТЫ'
            elif version:
                status = 'НЕТ ДОСТУПНЫХ ОБЪЕКТОВ'
            else:
                status = 'НЕТ ВЕРСИИ RAW В СНИМКЕ'
            lines.append(
                f'| {_md_escape(p["display_name"])} | {p["environment"]} | '
                f'`{version.get("version_id", "—")}` | {version.get("exported_at") or "—"} | '
                f'`{version.get("completeness", "UNKNOWN")}` | **{status}** | {cnt} |'
            )
        lines.append('')

        lines.extend(['## Границы покрытия (НЕ галлюцинировать!)', ''])
        for p in missing_members:
            pid = p['project_pack_id']
            if retained_counts.get(pid):
                detail = 'Доступны только исторические объекты.'
            elif pid in source_versions:
                detail = 'Выбранная версия присутствует без объектов AVAILABLE.'
            else:
                detail = 'В выбранном снимке индекса отсутствует версия RAW.'
            lines.append(f'- Проект **{_md_escape(p["display_name"])}** (`{p["environment"]}`). {detail}')
        for gap in skipped_objects:
            if in_scope(gap):
                lines.append(
                    f'- Пропущен объект `{_md_escape(gap["object_id"])}` версии '
                    f'`{gap["version_id"]}`. Причина: {_md_escape(gap["reason"])}.'
                )
        for gap in document_gaps:
            if in_scope(gap):
                lines.append(
                    f'- Пробел PDF `{gap["revision_id"]}`, страница {gap["page_number"]}: `{gap["status"]}`.'
                )
        lines.extend(protected_notes)
        lines.append(
            '- Тексты дискретных аварий HMI (`Hmi.Alarm.DiscreteAlarm`) не выгружаются TIA Openness V15/V15.1: '
            'доступны триггерные теги аварий, но не буквальные строки баннеров.'
        )
        lines.extend(pdf_coverage_notes)
        lines.extend(budget_notes)
        lines.append('')

        if historical_objects:
            lines.extend([
                '## Исторические объекты из прошлых снимков (не подтверждены в последней выгрузке)',
                '',
                '| Проект | version_id | Дата выгрузки | Полнота версии | Исходный object_id | Статус и причина |',
                '|---|---|---|---|---|---|',
            ])
            for row in historical_objects:
                pid, vid = row['project_pack_id'], row['version_id']
                version = version_facts.get((pid, vid), {})
                lines.append(
                    f'| {_md_escape(pid_to_name.get(pid, pid))} | `{vid}` | '
                    f'{version.get("exported_at") or "—"} | `{version.get("completeness", "UNKNOWN")}` | '
                    f'`{_md_escape(row["object_id"])}` | `MISSING_NOT_DELETED` — '
                    'отсутствие в последней выгрузке не подтверждает удаление. |'
                )
            lines.append('')

        if pdf_entries:
            lines.append('## Привязанные электросхемы и PDF-документы')
            lines.append('')
            for entry in pdf_entries:
                dm = entry['meta']
                if not entry['pages_raw']:
                    depth_lbl = 'текст страниц отсутствует'
                else:
                    depth_lbl = 'полный текст + индексы' if entry['full_included'] else 'только оглавление и индексы'
                links_p = []
                if entry.get('text_file'):
                    links_p.append(f'текст: `{entry["text_file"]}`')
                if entry.get('pdf_file'):
                    links_p.append(f'оригинал: `{entry["pdf_file"]}`')
                tail = f' → {", ".join(links_p)}' if links_p else ''
                lines.append(
                    f'- **{dm["display_name"]}** (`{dm["source_name"]}`, ревизия `{dm["revision_id"]}`, '
                    f'{dm["pages"]} стр., {depth_lbl}){tail}'
                )
            lines.append('')

        if notes_text and notes_text.strip():
            lines.append('## Заметки инженера')
            lines.append('')
            lines.append(notes_text.strip())
            lines.append('')

        return '\n'.join(lines)

    if mode_norm == 'light':
        # Single-file mode: fit everything up to max_bytes into <CleanName>.md
        core_parts = [hw_md, tags_md, db_md, logic_md, xref_md, hmi_screens_md, hmi_tags_md]
        if has_starter_content:
            core_parts.append(starter_md)
        core_bytes = sum(len(s.encode('utf-8')) for s in core_parts)
        core_bytes += sum(len(e['index_md'].encode('utf-8')) for e in pdf_entries)
        header_bytes = len(_build_prompt_header(is_multifile=False).encode('utf-8'))
        remaining_budget = max(0, max_bytes - core_bytes - max(20480, header_bytes))

        if include_pdf_fulltext:
            for entry in sorted(pdf_entries, key=lambda e: len(e['full_md'].encode('utf-8'))):
                if not entry['pages_raw']:
                    continue
                need = len(entry['full_md'].encode('utf-8'))
                if need <= remaining_budget:
                    entry['full_included'] = True
                    remaining_budget -= need
                else:
                    budget_notes.append(
                        f'- Полный текст PDF `{entry["meta"]["display_name"]}` ({need / 1048576:.1f} МБ) '
                        f'пропущен из-за лимита {max_bytes / 1048576:.0f} МБ — оставлены оглавление и индексы.'
                    )

        if merged_xref_csv:
            xref_csv_md = (
                '## Полная построчная таблица перекрёстных ссылок (`CROSS_REFERENCE_DERIVED.csv`)\n\n'
                '```csv\n' + merged_xref_csv.strip() + '\n```\n'
            )
            need_csv = len(xref_csv_md.encode('utf-8'))
            if need_csv <= remaining_budget:
                xref_md = xref_md + '\n' + xref_csv_md
                remaining_budget -= need_csv
            else:
                budget_notes.append(
                    f'- Построчный `CROSS_REFERENCE_DERIVED.csv` ({need_csv / 1048576:.1f} МБ) '
                    f'пропущен из-за лимита {max_bytes / 1048576:.0f} МБ — оставлены сводные таблицы XREF.'
                )

        ctx_md = _build_prompt_header(is_multifile=False)
        combined_parts = [ctx_md, hw_md]
        if has_tags_content:
            combined_parts.append(tags_md)
        if has_db_content:
            combined_parts.append(db_md)
        if has_logic_content:
            combined_parts.append(logic_md)
        if has_xref_content or merged_xref_csv:
            combined_parts.append(xref_md)
        if has_starter_content:
            combined_parts.append(starter_md)
        if has_hmi_screens:
            combined_parts.append(hmi_screens_md)
        if has_hmi_tags:
            combined_parts.append(hmi_tags_md)
        if pdf_entries:
            combined_parts.append('# Электросхемы и PDF-документы\n')
            for entry in pdf_entries:
                body = entry['index_md'] + ('\n' + entry['full_md'] if entry['full_included'] else '')
                combined_parts.append(body)
        single_name = f'{clean_scope_name}.md'
        written_files.append(plan_text(single_name, '\n\n---\n\n'.join(combined_parts)))
    else:
        # Multi-file 3-layer mode: strictly obeys `<= max_files` and `<= max_bytes`
        # Step 1: Collect non-empty domain files (Layer A & Layer B)
        planned_text: list[tuple[str, str, str, str]] = [
            ('01_ЖЕЛЕЗО_ПРИВОДА_СЕТЬ.md', 'A · Ядро', hw_md, 'Рейки, модули, IP, сеть, соединения HMI и авто-сводка приводов/моторов'),
        ]
        if has_tags_content:
            planned_text.append(
                ('02_ТЕГИ_И_СИМВОЛЫ.md', 'A · Ядро', tags_md, 'Теги ПЛК TIA, символы Classic (с именами CPU) и оглавление DB')
            )
        if has_logic_content:
            planned_text.append(
                ('03_ЛОГИКА_ПЛК.md', 'B · Код', logic_md, 'Полная логика OB/FB/FC (TIA + Classic AWL без дублей) с оглавлением')
            )
        if has_db_content:
            planned_text.append(
                ('04_БЛОКИ_ДАННЫХ_DB.md', 'B · Данные', db_md, 'Полные структуры TIA DB (со смещениями S7) и Classic DATA_BLOCK/UDT')
            )
        if has_xref_content:
            planned_text.append(
                ('05_СВЯЗИ_XREF_СВОДКА.md', 'A · Ядро', xref_md, 'Дерево вызовов, общие DB, сквозной XREF (I/O ↔ HMI ↔ стр. PDF) и NETWORK_INDEX')
            )
        if has_starter_content:
            planned_text.append(
                ('05b_ПРИВОДА_STARTER.md', 'B · Привода', starter_md, 'Паспортные и изменённые параметры приводов Siemens STARTER, BICO-связи и DCC-схемы')
            )
        # Reserve slot for 06_СХЕМЫ_ОГЛАВЛЕНИЕ_И_ИНДЕКС.md when PDFs exist (rendered after Layer C filenames are set)
        has_pdf_index_file = bool(pdf_entries)
        pdf_index_est_bytes = sum(len(e['index_md'].encode('utf-8')) for e in pdf_entries) + 1024 if has_pdf_index_file else 0
        if has_hmi_screens:
            planned_text.append(
                ('07_HMI_ЭКРАНЫ_И_СКРИПТЫ.md', 'B · HMI', hmi_screens_md, 'Экраны HMI (подписи, теги+адреса, события, анимации блокировки/цвета), TextList и VBScript')
            )
        if has_hmi_tags:
            planned_text.append(
                ('08_HMI_ВСЕ_ТЕГИ.md', 'B · HMI', hmi_tags_md, 'Все теги HMI сгруппированные по узлам (TagTable), масштаб, multiplex и события')
            )

        # Account for 00_ИНСТРУКЦИЯ_И_ПРОМПТ.md (1 slot) + planned_text + optional 06_СХЕМЫ_ОГЛАВЛЕНИЕ_И_ИНДЕКС.md
        fixed_slot_count = 1 + len(planned_text) + (1 if has_pdf_index_file else 0)
        header_bytes = len(_build_prompt_header(is_multifile=True).encode('utf-8'))
        fixed_bytes = (
            sum(len(body.encode('utf-8')) for _, _, body, _ in planned_text)
            + pdf_index_est_bytes + max(24576, header_bytes)
        )
        remaining_budget = max(0, max_bytes - fixed_bytes)
        slots_left = max(0, max_files - fixed_slot_count)

        # Step 2: Fit PDF fulltext into byte budget (smallest first so schematics always fit before huge manuals)
        if include_pdf_fulltext and pdf_entries:
            for entry in sorted(pdf_entries, key=lambda e: len(e['full_md'].encode('utf-8'))):
                if not entry['pages_raw']:
                    continue
                need = len(entry['full_md'].encode('utf-8'))
                if need <= remaining_budget:
                    entry['full_included'] = True
                    remaining_budget -= need
                else:
                    budget_notes.append(
                        f'- Полный текст PDF `{entry["meta"]["display_name"]}` ({need / 1048576:.1f} МБ) '
                        f'пропущен из-за лимита {max_bytes / 1048576:.0f} МБ — оставлены оглавление и индексы.'
                    )

        # Step 3: Fit isolated 09_XREF_ПОСТРОЧНЫЙ.csv if budget and slots permit
        include_raw_xref_csv = False
        if merged_xref_csv:
            need_csv = len(merged_xref_csv.encode('utf-8'))
            min_layer_c_slots = 1 if (pdf_entries and (any(e['full_included'] for e in pdf_entries) or attach_source_pdfs)) else 0
            if need_csv <= remaining_budget and (slots_left - 1) >= min_layer_c_slots:
                include_raw_xref_csv = True
                remaining_budget -= need_csv
                slots_left -= 1
            else:
                reason = f'лимита {max_bytes / 1048576:.0f} МБ' if need_csv > remaining_budget else f'лимита {max_files} файлов'
                budget_notes.append(
                    f'- Построчный `09_XREF_ПОСТРОЧНЫЙ.csv` ({need_csv / 1048576:.1f} МБ) '
                    f'пропущен из-за {reason} — оставлены сводные таблицы XREF в `05_СВЯЗИ_XREF_СВОДКА.md`.'
                )

        # Step 4: Pack Layer C (PDF text .md files + optional verified read-only original .pdf copies) within slots_left
        full_text_pdfs = [e for e in pdf_entries if e['full_included']]
        planned_pdf_copies: list[tuple[dict[str, Any], Path, str]] = []  # (entry, src_blob_path, target_fname)
        planned_pdf_md_files: list[tuple[str, str, str]] = []  # (fname, content, purpose)
        next_num = 10

        # 4a. Optionally attach original .pdf blobs within remaining_budget & slots_left
        if attach_source_pdfs and pdf_entries and docs_api is not None:
            reserve_for_md = 1 if (full_text_pdfs and slots_left >= 2) else 0
            if full_text_pdfs and slots_left <= 1:
                budget_notes.append(
                    f'- Исходные `.pdf` файлы не приложены: свободен только {slots_left} слот до лимита {max_files} файлов (сохранён очищенный текст схем).'
                )
            else:
                # If plenty of slots, each PDF can keep its own .md AND its own .pdf
                if full_text_pdfs and slots_left >= len(full_text_pdfs) + len(pdf_entries):
                    max_pdf_binary_slots = len(pdf_entries)
                else:
                    max_pdf_binary_slots = max(0, slots_left - reserve_for_md)

                used_pdf_names: set[str] = set()
                for entry in pdf_entries:
                    if len(planned_pdf_copies) >= max_pdf_binary_slots:
                        budget_notes.append(
                            f'- Оригинальный PDF `{entry["meta"]["display_name"]}` не приложен из-за лимита {max_files} файлов.'
                        )
                        continue
                    try:
                        blob_path = docs_api.resolve_revision(entry['meta']['revision_id'])
                        blob_size = blob_path.stat().st_size
                    except Exception as exc:  # noqa: BLE001
                        budget_notes.append(
                            f'- Оригинальный PDF `{entry["meta"]["display_name"]}` недоступен для копирования ({exc}).'
                        )
                        continue
                    if blob_size > remaining_budget:
                        budget_notes.append(
                            f'- Оригинальный PDF `{entry["meta"]["display_name"]}` ({blob_size / 1048576:.1f} МБ) '
                            f'пропущен из-за лимита {max_bytes / 1048576:.0f} МБ — оставлен текстовый файл и индекс.'
                        )
                        continue
                    remaining_budget -= blob_size
                    base = entry['clean_name']
                    cand_pdf = f'{base}.pdf'
                    if cand_pdf.casefold() in used_pdf_names:
                        cand_pdf = f'{base}_{len(planned_pdf_copies) + 1}.pdf'
                    used_pdf_names.add(cand_pdf.casefold())
                    planned_pdf_copies.append((entry, blob_path, cand_pdf))

        # 4b. Allocate remaining slots for fulltext .md files (auto-merging excess so total NEVER exceeds max_files!)
        md_slots = max(0, slots_left - len(planned_pdf_copies))
        if full_text_pdfs:
            if md_slots == 0:
                for entry in full_text_pdfs:
                    entry['full_included'] = False
                budget_notes.append(
                    f'- Полные текстовые файлы схем пропущены из-за жёсткого лимита {max_files} файлов '
                    '(оглавление и индексы сохранены в `06_СХЕМЫ_ОГЛАВЛЕНИЕ_И_ИНДЕКС.md`).'
                )
            elif len(full_text_pdfs) <= md_slots:
                used_md_names: set[str] = set()
                for entry in full_text_pdfs:
                    base = f'{next_num:02d}_СХЕМА_{entry["clean_name"]}.md'
                    if base.casefold() in used_md_names:
                        base = f'{next_num:02d}_СХЕМА_{entry["clean_name"]}_{next_num}.md'
                    used_md_names.add(base.casefold())
                    entry['text_file'] = base
                    planned_pdf_md_files.append((
                        base,
                        entry['full_md'],
                        f'Полный очищенный текст PDF «{entry["meta"]["display_name"]}» ({entry["meta"]["pages"]} стр.)',
                    ))
                    next_num += 1
            elif md_slots == 1:
                merged_fname = f'{next_num:02d}_ТЕКСТ_СХЕМ_PDF.md'
                merged_body = '\n\n---\n\n'.join(e['full_md'] for e in full_text_pdfs)
                for entry in full_text_pdfs:
                    entry['text_file'] = merged_fname
                planned_pdf_md_files.append((
                    merged_fname,
                    merged_body,
                    f'Объединённый текст всех схем PDF ({len(full_text_pdfs)} док., упаковано под лимит {max_files} файлов)',
                ))
                next_num += 1
            else:
                indiv_count = md_slots - 1
                used_md_names = set()
                for entry in full_text_pdfs[:indiv_count]:
                    base = f'{next_num:02d}_СХЕМА_{entry["clean_name"]}.md'
                    if base.casefold() in used_md_names:
                        base = f'{next_num:02d}_СХЕМА_{entry["clean_name"]}_{next_num}.md'
                    used_md_names.add(base.casefold())
                    entry['text_file'] = base
                    planned_pdf_md_files.append((
                        base,
                        entry['full_md'],
                        f'Полный очищенный текст PDF «{entry["meta"]["display_name"]}» ({entry["meta"]["pages"]} стр.)',
                    ))
                    next_num += 1
                overflow_entries = full_text_pdfs[indiv_count:]
                overflow_fname = f'{next_num:02d}_ДОП_ДОКУМЕНТЫ_PDF.md'
                overflow_body = '\n\n---\n\n'.join(e['full_md'] for e in overflow_entries)
                for entry in overflow_entries:
                    entry['text_file'] = overflow_fname
                planned_pdf_md_files.append((
                    overflow_fname,
                    overflow_body,
                    f'Остальные PDF-документы ({len(overflow_entries)} шт., объединены под лимит {max_files} файлов)',
                ))
                next_num += 1

        # Assign clean sequential numbers to attached original .pdf copies
        final_pdf_copies: list[tuple[dict[str, Any], Path, str]] = []
        for entry, blob_path, raw_pdf_name in planned_pdf_copies:
            numbered_pdf = f'{next_num:02d}_PDF_{raw_pdf_name}'
            entry['pdf_file'] = numbered_pdf
            final_pdf_copies.append((entry, blob_path, numbered_pdf))
            next_num += 1

        # Step 5: Build 06_СХЕМЫ_ОГЛАВЛЕНИЕ_И_ИНДЕКС.md now that every PDF's text/pdf filename is known
        if has_pdf_index_file:
            master_idx_parts: list[str] = [
                f'# Оглавление и единый индекс электросхем и PDF — {scope_label}',
                '',
                '*(Используйте таблицы заказников, IP, I/O и позиционников Eplan ниже, чтобы сразу перейти на нужную `Страница N` в файле `10+_СХЕМА_*.md`.)*',
                '',
            ]
            for entry in pdf_entries:
                idx_part, _, _ = _render_schematic_parts(
                    entry['meta']['display_name'],
                    entry['meta']['source_name'],
                    entry['pages_raw'],
                    compact_heading_level=2,
                    target_text_file=entry.get('text_file', ''),
                    target_pdf_file=entry.get('pdf_file', ''),
                )
                master_idx_parts.append(idx_part)
            pdf_index_md = '\n---\n\n'.join(master_idx_parts)
            # Insert 06 right in numeric order before 07/08
            insert_pos = next((i for i, row in enumerate(planned_text) if row[0] > '06_'), len(planned_text))
            planned_text.insert(
                insert_pos,
                ('06_СХЕМЫ_ОГЛАВЛЕНИЕ_И_ИНДЕКС.md', 'A · Ядро', pdf_index_md, f'Оглавление и индексы всех PDF ({len(pdf_entries)} док.: заказники, IP, I/O, Eplan)'),
            )

        # Step 6: Plan files first so 00 can include their byte sizes and token estimates.
        file_table_rows: list[tuple[str, str, int, str]] = []
        non_prompt_written: list[dict[str, Any]] = []
        core_pack_bytes = 0
        text_pack_bytes = 0

        for fname, layer, body, purpose in planned_text:
            rec = plan_text(fname, body)
            non_prompt_written.append(rec)
            file_table_rows.append((fname, layer, rec['bytes'], purpose))
            text_pack_bytes += rec['bytes']
            if layer.startswith('A'):
                core_pack_bytes += rec['bytes']

        if include_raw_xref_csv:
            rec = plan_text('09_XREF_ПОСТРОЧНЫЙ.csv', merged_xref_csv)
            non_prompt_written.append(rec)
            file_table_rows.append((
                '09_XREF_ПОСТРОЧНЫЙ.csv',
                'B · XREF',
                rec['bytes'],
                'Полная построчная таблица CROSS_REFERENCE_DERIVED.csv (STEP 7 Classic)',
            ))
            text_pack_bytes += rec['bytes']

        for fname, body, purpose in planned_pdf_md_files:
            rec = plan_text(fname, body)
            non_prompt_written.append(rec)
            file_table_rows.append((fname, 'C · Схемы', rec['bytes'], purpose))
            text_pack_bytes += rec['bytes']

        for entry, blob_path, pdf_fname in final_pdf_copies:
            payloads[pdf_fname] = blob_path
            rec = {
                'file': pdf_fname,
                'bytes': blob_path.stat().st_size,
                'sha256': entry['meta'].get('sha256') or digest(blob_path),
            }
            non_prompt_written.append(rec)
            file_table_rows.append((
                pdf_fname,
                'C · PDF',
                rec['bytes'],
                f'Оригинальный PDF «{entry["meta"]["display_name"]}» ({entry["meta"]["pages"]} стр., графика/контакты)',
            ))

        # Step 7: Render 00_ИНСТРУКЦИЯ_И_ПРОМПТ.md with self-inclusive metrics.
        prompt_fname = '00_ИНСТРУКЦИЯ_И_ПРОМПТ.md'
        prompt_purpose = 'Системный промпт для ИИ, 2-шаговый алгоритм, маршрутизатор, пробелы и карта файлов'
        # Two-pass render so 00's own byte size in the table is accurate
        provisional_rows = [(prompt_fname, 'A · Ядро', 6144, prompt_purpose), *file_table_rows]
        other_total_bytes = sum(r['bytes'] for r in non_prompt_written)
        prompt_draft = _build_prompt_header(
            is_multifile=True,
            file_table_rows=provisional_rows,
            total_pack_bytes=other_total_bytes + 6144,
            text_pack_bytes=text_pack_bytes + 6144,
            core_pack_bytes=core_pack_bytes + 6144,
        )
        prompt_bytes = len(prompt_draft.encode('utf-8'))
        final_rows = [(prompt_fname, 'A · Ядро', prompt_bytes, prompt_purpose), *file_table_rows]
        prompt_final = _build_prompt_header(
            is_multifile=True,
            file_table_rows=final_rows,
            total_pack_bytes=other_total_bytes + prompt_bytes,
            text_pack_bytes=text_pack_bytes + prompt_bytes,
            core_pack_bytes=core_pack_bytes + prompt_bytes,
        )
        prompt_rec = plan_text(prompt_fname, prompt_final)
        written_files = [prompt_rec, *non_prompt_written]

    total_bytes = sum(f['bytes'] for f in written_files)
    summary = {
        'schema': PACK_SCHEMA,
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'mode': mode_norm,
        'max_bytes': max_bytes,
        'max_files': max_files,
        'attach_source_pdfs': bool(attach_source_pdfs and mode_norm == 'full'),
        'scope': scope_label,
        'system_id': system_rec['system_id'] if system_rec else None,
        'library_id': catalog.library_id,
        'index_id': active_id,
        'coverage_status': coverage_status,
        'retained_missing_count': retained_missing_count,
        'skipped_objects_count': len(skipped_objects),
        'document_gaps_count': len(document_gaps),
        'source_versions': source_versions,
        'indexed_projects': [p['project_pack_id'] for p in indexed_members],
        'missing_projects': [p['project_pack_id'] for p in missing_members],
        'total_bytes': total_bytes,
        'file_count': len(written_files),
        'files': written_files,
    }

    def _verify_snapshot_unchanged() -> None:
        """Re-verify snapshot manifest and bytes after staging, before replacing Chat files."""
        latest_manifest, latest_path, latest_sig = _verified_chat_snapshot(catalog, active_id)
        if latest_manifest != snapshot[0]:
            raise CatalogError(f'INDEX_MANIFEST_CHANGED: {active_id}')
        if (latest_path, latest_sig) != snapshot[1:]:
            raise CatalogError(f'INDEX_BYTES_CHANGED: {active_id}')

    return publish_chat_pack(
        catalog,
        dest,
        chat_root(catalog),
        scope,
        payloads,
        summary,
        use_default=destination is None,
        overwrite=overwrite,
        write_manifest=write_manifest,
        before_commit=_verify_snapshot_unchanged,
    )
