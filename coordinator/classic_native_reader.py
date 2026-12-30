"""Offline STEP 7 Classic export powered by the bundled NativeReader Classic v1 runtime.

Reads `.s7p` projects strictly read-only without launching Siemens SIMATIC Manager
or COM. Emits the canonical Classic RAW folder contract (`STEP7_EXPORT_COMPLETE.json`,
`STEP7_PROGRAM_INSTANCES.csv`, `BLOCK_METADATA.csv`, `BLOCK_EXPORT_STATUS.csv`,
`SYMBOL_TABLE.asc`, `source/controllers/.../blocks/*.awl`, `derived/*.csv`,
`STEP7_STORED_SOURCES.json`, `STEP7_STORED_SYMBOLS.json`, `STEP7_HARDWARE_NETWORK.json`)
plus `NATIVE_READER_CLASSIC_V1.json` carrying LAD/FBD trees, Sub08 dependencies,
and decoded DB values (`DB_IMAGE` vs `SSB_INIT`).

Dual-mode project binding:
- When Siemens metadata files (`S7METS` + `366_S7ser.dat`) are configured or
  auto-detected, runs `ClassicV1Reader.read_project` (full Subsystems 01..12
  including HW_DB_V3 and NetPro/PROFINET).
- When `S7METS` / `366_S7ser.dat` are absent (zero-Siemens portable workstation),
  binds `s7resoff` (`RES`), `s7b`, `YDBs` symbols, and `hOmSave7/s7h*` stations
  in pure Python and reads every physical `ombstx/offline/<hex>` folder via
  `pack.classic_v1.read_folder` (Subsystems 01, 04, 05..12).
"""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import os
import re
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .classic_legacy import (
    _output_files,
    _readable_classic_asset_id,
    is_legacy_request,
    legacy_counts,
    path_key,
    require_original_integrity,
)
from .contracts import validate_request
from .files import (
    atomic_json,
    digest,
    no_links,
    publish_bytes,
    read_json,
    relative_posix,
    source_path,
    within,
)
from .native_reader import (
    FROZEN_BASELINE,
    PROFILE_ID,
    READER_STATUS,
    SCHEMA_ID,
    SCHEMA_VERSION,
    UPSTREAM_COMMIT,
    ClassicV1Reader,
    PackError,
    ReadOptions,
    read_folder,
)

from .settings import DEFAULT_CLASSIC_ENGINE
CLASSIC_NATIVE_SELECTION = [
    {'object_id': 'CLASSIC_PROJECT_NATIVE_READER', 'owner': 'PROJECT_SCOPE', 'software': 'STEP7_CLASSIC'}
]

USER_BLOCK_KINDS = frozenset({'OB', 'FB', 'FC', 'DB', 'UDT'})
_CYRILLIC_WORD_RE = re.compile(r'[\u0400-\u04ff]{3,}')
_AUTO_LABEL_DEF_RE = re.compile(r'^(M\d{3})\s*:\s*(.*)$')
_JUMP_OP_RE = re.compile(
    r'^((?:JU|JC|JCN|JCB|JNB|JBI|JNBI|JO|JOS|JZ|JN|JP|JM|JPZ|JMZ|JUO|LOOP|'
    r'SPA|SPB|SPBN|SPBB|SPBNB|SPBI|SPBIN|SPO|SPS|SPZ|SPN|SPP|SPM|SPPZ|SPMZ|SPU))\s+(M\d{3})\b(.*)$',
    re.IGNORECASE,
)
_CALL_WITH_PARAMS_RE = re.compile(r'^(?:(\w+)\s*:\s*)?CALL\s+(.+?)\s*\((.*)\)\s*$', re.IGNORECASE)
_CALL_PLAIN_RE = re.compile(r'^(?:(\w+)\s*:\s*)?CALL\s+(.+?)\s*$', re.IGNORECASE)
_BEGIN_LINE_RE = re.compile(r'(?im)^\s*BEGIN\s*(?://.*)?$')
_XREF_ABS_RE = re.compile(
    r'(?<![A-Za-z0-9_#])('
    r'DB\s*\d+\s*\.\s*DB[XWDB]\s*\d+(?:\.[0-7])?'
    r'|P?[IQEAM][BWD]\s*\d{1,5}'
    r'|[IQEAM]\s*\d{1,5}\.[0-7]'
    r'|[TCZ]\s*\d{1,5}'
    r')(?![A-Za-z0-9_])',
    re.IGNORECASE,
)
_XREF_QUOTED_RE = re.compile(r'"([^"\r\n]{1,128})"(?:\.([A-Za-z0-9_.]+))?')
_WRITE_OPS = frozenset({'=', 'S', 'R', 'T', 'SD', 'SE', 'SS', 'SF', 'SP', 'CU', 'CD'})

_PROGRAM_INSTANCE_FIELDS = (
    'Project', 'ProgramIndex', 'ProgramInstanceId', 'ProgramName', 'ProgramLogPath',
    'ProgramIdentityKey', 'ProgramGuid', 'ControllerId', 'ControllerDisplay',
    'ControllerIdentityRaw', 'CpuIdentityKey', 'ModuleName', 'ModuleLogPath',
    'ModuleGuid', 'ModulePresent', 'ModuleReadStatus', 'StationName', 'StationLogPath',
    'StationIdentityKey', 'OrderNumber', 'IdentityQuality', 'IdentityStatus',
    'SourceLayoutMode', 'IdentityVersion', 'BlockInventoryStatus', 'ExpectedBlockCount',
    'SourceDirectory', 'SymbolFile',
)
_BLOCK_METADATA_FIELDS = (
    'Project', 'Program', 'ProgramIndex', 'ProgramInstanceId', 'ProgramLogPath',
    'ControllerId', 'ControllerDisplay', 'Block', 'Language', 'Size',
    'KnowHowProtection', 'IsEncrypted', 'Comment',
)
_BLOCK_STATUS_FIELDS = (
    'Project', 'Program', 'ProgramIndex', 'ProgramInstanceId', 'ProgramLogPath',
    'ControllerId', 'ControllerDisplay', 'Block', 'Language', 'Status',
    'Bytes', 'KnowHowProtection', 'File', 'Message',
)


def is_native_reader_request(request: Any) -> bool:
    """Return True for requests routed to the bundled offline NativeReader Classic v1 adapter."""
    return (
        isinstance(request, dict)
        and request.get('selection') == CLASSIC_NATIVE_SELECTION
        and request.get('source', {}).get('format') == 'STEP7_CLASSIC'
    )


def is_classic_direct_request(request: Any) -> bool:
    """Return True for any direct-output STEP 7 Classic route (COM legacy or NativeReader)."""
    return is_legacy_request(request) or is_native_reader_request(request)


def native_reader_request(project: dict, *, destination, mode: str | None = None) -> dict:
    """Build a validated v3 request for direct offline `.s7p` export via NativeReader."""
    source = source_path(project['path'])
    if source.suffix.lower() != '.s7p' or not source.is_file():
        raise ValueError('CLASSIC_NATIVE_SOURCE_REQUIRED')
    if not (source.parent / 'ombstx').is_dir():
        raise ValueError('CLASSIC_NATIVE_CONTAINER_MISSING: ombstx')
    from .delivery import validate_destination
    target = validate_destination(destination, source.parent, source)
    meta = project.get('metadata') or {}
    physical = (
        project.get('asset_uuid')
        and meta.get('authoritative') is True
        and str(project.get('identity_status', '')).upper()
        in ('REVIEWED', 'REVIEWED_BINDING', 'VERIFIED_REVIEWED_BINDING')
    )
    if physical:
        identity = {'asset_uuid': project['asset_uuid'], 'authoritative': True, 'reviewed': True}
        identifier = project.get('descriptor_id') or project.get('id')
        if not identifier:
            raise ValueError('CLASSIC_NATIVE_DESCRIPTOR_REQUIRED')
    else:
        identifier_uuid = project.get('project_uuid') or str(
            uuid.uuid5(uuid.NAMESPACE_URL, 'factory-classic-original:' + path_key(source))
        )
        identity = {'scope': 'PROJECT_ONLY', 'project_uuid': identifier_uuid}
        identifier = 'local_' + identifier_uuid
    name = str(project.get('name') or source.stem)
    document: dict[str, Any] = {
        'schema': 'factory-job-request-v3',
        'request_id': str(uuid.uuid4()),
        'operation': 'create',
        'execution_kind': 'NATIVE',
        'profile': 'DIAGNOSTIC_CORE',
        'source': {
            'descriptor_id': identifier,
            'path': str(source),
            'expected_sha256': digest(source),
            'format': 'STEP7_CLASSIC',
            'exact_version': 'CLASSIC_INSTALLED',
            'display_name': name,
            'classic_engine': 'native_reader',
        },
        'identity': identity,
        'selection': copy.deepcopy(CLASSIC_NATIVE_SELECTION),
        'checkpoint': None,
        'delivery': {'destination': str(target)},
    }
    if mode is not None:
        document['source']['classic_mode'] = mode
    return validate_request(document)


def detect_siemens_metadata_catalog(settings=None) -> tuple[Path, Path] | None:
    """Locate optional read-only Siemens `S7METS` + `366_S7ser.dat` for full NetPro/HW_DB_V3.

    Returns `(meta_root, ser_file)` if both exist, or `None` on zero-STEP7 machines.
    Never fails or touches Siemens COM/registry writes.
    """
    candidates_meta: list[Path] = []
    candidates_ser: list[Path] = []

    env_meta = os.environ.get('FACTORY_CLASSIC_META_ROOT', '').strip()
    env_ser = os.environ.get('FACTORY_CLASSIC_SER_FILE', '').strip()
    if env_meta:
        candidates_meta.append(Path(env_meta))
    if env_ser:
        candidates_ser.append(Path(env_ser))

    if os.name == 'nt':
        for base_env in ('ProgramFiles(x86)', 'ProgramFiles'):
            base = os.environ.get(base_env, '').strip()
            if not base:
                continue
            step7 = Path(base) / 'Siemens' / 'Step7'
            candidates_meta.append(step7 / 'S7METS')
            candidates_ser.append(step7 / 'S7DATA' / '366_S7ser.dat')
            candidates_ser.append(step7 / 'S7METS' / '366_S7ser.dat')
            candidates_ser.append(step7 / 'S7BIN' / '366_S7ser.dat')

    meta_root = next((p.resolve() for p in candidates_meta if p.is_dir() and any(p.glob('s7hMetaData*.umf'))), None)
    ser_file = next((p.resolve() for p in candidates_ser if p.is_file()), None)
    if meta_root is not None and ser_file is not None:
        return meta_root, ser_file
    return None


def probe_native_reader_status(workspace: str | Path | None = None) -> dict[str, Any]:
    """Return read-only capability summary for the bundled NativeReader Classic v1 engine."""
    catalog = detect_siemens_metadata_catalog()
    engine = DEFAULT_CLASSIC_ENGINE
    if workspace is not None:
        try:
            from .settings import load_settings
            engine = load_settings(Path(workspace)).classic_engine
        except (OSError, ValueError):
            engine = DEFAULT_CLASSIC_ENGINE
    return {
        'available': True,
        'ready': True,
        'engine': engine,
        'reader_status': READER_STATUS,
        'schema': SCHEMA_ID,
        'schema_version': SCHEMA_VERSION,
        'profile': PROFILE_ID,
        'upstream_commit': UPSTREAM_COMMIT,
        'metadata_catalog_present': catalog is not None,
        'mode': 'FULL_WITH_CATALOG' if catalog is not None else 'STANDALONE_OFFLINE',
        'requires_siemens': False,
    }


def _stable_id(prefix: str, seed: str) -> str:
    return f'{prefix}_{hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]}'


def _decode_s7_text(raw: bytes) -> str:
    if not raw:
        return ''
    try:
        utf = raw.decode('utf-8')
        if '\ufffd' not in utf:
            return utf
    except UnicodeDecodeError:
        pass
    cp1251 = raw.decode('cp1251', errors='replace')
    if len(_CYRILLIC_WORD_RE.findall(cp1251)) >= 2:
        return cp1251
    return raw.decode('cp1252', errors='replace')


def _split_top_level_csv(text: str) -> list[str]:
    """Split a CALL argument list on top-level commas, respecting quotes and brackets."""
    parts: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    depth = 0
    for ch in text:
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
        elif not in_single and not in_double:
            if ch in '([{':
                depth += 1
                buf.append(ch)
            elif ch in ')]}':
                depth = max(0, depth - 1)
                buf.append(ch)
            elif ch == ',' and depth == 0:
                part = ''.join(buf).strip()
                if part:
                    parts.append(part)
                buf.clear()
            else:
                buf.append(ch)
        else:
            buf.append(ch)
    tail = ''.join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _format_stl_statement(stmt: str, label_map: dict[str, str]) -> list[str]:
    """Format one reduced STL statement into authentic STEP 7 AWL lines."""
    text = stmt.strip()
    if not text:
        return []

    # Apply optional user jump label renaming on label definition and jump targets.
    label_prefix = ''
    m_def = _AUTO_LABEL_DEF_RE.match(text)
    if m_def:
        auto_lbl, rest = m_def.group(1), m_def.group(2).strip()
        user_lbl = label_map.get(auto_lbl, auto_lbl)
        label_prefix = f'{user_lbl:<5}: '
        text = rest
    else:
        label_prefix = '      '

    m_jmp = _JUMP_OP_RE.match(text)
    if m_jmp:
        op, target, tail = m_jmp.group(1), m_jmp.group(2), m_jmp.group(3)
        mapped = label_map.get(target, target)
        text = f'{op} {mapped}{tail}'

    # Multi-line expansion for CALL with formal parameter bindings.
    m_call = _CALL_WITH_PARAMS_RE.match(text)
    if m_call:
        inline_lbl, target_expr, params_raw = m_call.group(1), m_call.group(2).strip(), m_call.group(3).strip()
        if inline_lbl and label_prefix == '      ':
            user_lbl = label_map.get(inline_lbl, inline_lbl)
            label_prefix = f'{user_lbl:<5}: '
        params = _split_top_level_csv(params_raw)
        if params:
            out = [f'{label_prefix}CALL  {target_expr} (']
            for idx, item in enumerate(params):
                suffix = ',' if idx + 1 < len(params) else ');'
                if ':=' in item:
                    lhs, rhs = item.split(':=', 1)
                    out.append(f'           {lhs.strip():<24} := {rhs.strip()}{suffix}')
                else:
                    out.append(f'           {item}{suffix}')
            return out
        return [f'{label_prefix}CALL  {target_expr};']

    m_plain_call = _CALL_PLAIN_RE.match(text)
    if m_plain_call:
        inline_lbl, target_expr = m_plain_call.group(1), m_plain_call.group(2).strip()
        if inline_lbl and label_prefix == '      ':
            user_lbl = label_map.get(inline_lbl, inline_lbl)
            label_prefix = f'{user_lbl:<5}: '
        return [f'{label_prefix}CALL  {target_expr};']

    parts = text.split(None, 1)
    if len(parts) == 2:
        op, operand = parts[0], parts[1]
        return [f'{label_prefix}{op:<5} {operand};']
    return [f'{label_prefix}{text};']


def _ssb_type_text(node: dict) -> str:
    kind = node.get('type', 'BYTE')
    if kind == 'STRING':
        return f'STRING[{node.get("capacity", 254)}]'
    if kind == 'ARRAY':
        bounds = ', '.join(f'{lo}..{hi}' for lo, hi in node.get('bounds', ()))
        elem = _ssb_type_text(node.get('element', {'type': 'BYTE'}))
        return f'ARRAY [{bounds}] OF {elem}'
    if kind in ('FB', 'SFB') and 'target' in node:
        return f'{kind} {node["target"]}'
    return kind


def _render_ssb_struct(children: list[dict], indent: int, prefix: str) -> list[str]:
    pad = ' ' * indent
    lines = [f'{pad}STRUCT']
    counter = 0
    for child in children:
        if child.get('type') == 'STRUCT' and child.get('expanded'):
            continue
        name = f'{prefix}{counter}'
        counter += 1
        ctype = child.get('type', 'BYTE')
        if ctype == 'STRUCT' and child.get('children'):
            lines.append(f'{pad}  {name} : STRUCT')
            inner = _render_ssb_struct(child['children'], indent + 4, f'{name}_')
            lines.extend(inner[1:-1])
            lines.append(f'{pad}  END_STRUCT ;')
        elif ctype == 'ARRAY' and (child.get('element') or {}).get('type') == 'STRUCT':
            bounds = ', '.join(f'{lo}..{hi}' for lo, hi in child.get('bounds', ()))
            lines.append(f'{pad}  {name} : ARRAY [{bounds}] OF STRUCT')
            inner = _render_ssb_struct(child['element'].get('children', []), indent + 4, f'{name}_')
            lines.extend(inner[1:-1])
            lines.append(f'{pad}  END_STRUCT ;')
        else:
            lines.append(f'{pad}  {name} : {_ssb_type_text(child)} ;')
    lines.append(f'{pad}END_STRUCT ;')
    return lines


def _synthesize_declarations_from_ssb(kind: str, iface: dict | None) -> list[str]:
    """Synthesize valid STEP 7 declaration blocks from binary SSB nodes when `group1` text is stripped."""
    if not iface:
        return []
    nodes = iface.get('nodes') or []
    mode_name = iface.get('mode_name') or ''
    if kind == 'DB':
        if mode_name == 'INSTANCE_DB_FB' and iface.get('owner') is not None:
            return [f'FB {iface["owner"]}']
        if mode_name == 'INSTANCE_DB_SFB' and iface.get('owner') is not None:
            return [f'SFB {iface["owner"]}']
        if mode_name == 'UDT_DB' and iface.get('owner') is not None:
            return [f'UDT {iface["owner"]}']
        if len(nodes) == 1 and nodes[0].get('type') == 'STRUCT' and nodes[0].get('children'):
            return _render_ssb_struct(nodes[0]['children'], 2, 'STAT')
        if nodes:
            return _render_ssb_struct(nodes, 2, 'STAT')
        return ['  STRUCT', '  END_STRUCT ;']
    if kind == 'UDT':
        if len(nodes) == 1 and nodes[0].get('type') == 'STRUCT' and nodes[0].get('children'):
            return _render_ssb_struct(nodes[0]['children'], 2, 'FIELD')
        return _render_ssb_struct(nodes, 2, 'FIELD') if nodes else ['  STRUCT', '  END_STRUCT ;']

    sec_map = (
        ('IN', 'VAR_INPUT', 'IN'),
        ('OUT', 'VAR_OUTPUT', 'OUT'),
        ('IN_OUT', 'VAR_IN_OUT', 'IO'),
        ('STAT', 'VAR', 'STAT'),
        ('TEMP', 'VAR_TEMP', 'TEMP'),
    )
    grouped: dict[str, list[dict]] = defaultdict(list)
    for node in nodes:
        if node.get('type') == 'STRUCT' and node.get('expanded'):
            continue
        sec = node.get('section', '')
        if sec == 'RET_VAL':
            continue
        grouped[sec].append(node)
    out: list[str] = []
    for sec_key, kw, pref in sec_map:
        items = grouped.get(sec_key)
        if not items:
            continue
        out.append(kw)
        for idx, node in enumerate(items):
            name = f'{pref}{idx}'
            ntype = node.get('type', 'BYTE')
            if ntype == 'STRUCT' and node.get('children'):
                out.append(f'  {name} : STRUCT')
                inner = _render_ssb_struct(node['children'], 4, f'{name}_')
                out.extend(inner[1:-1])
                out.append('  END_STRUCT ;')
            else:
                out.append(f'  {name} : {_ssb_type_text(node)} ;')
        out.append('END_VAR')
    return out


def _fc_return_type(iface: dict | None, group1_text: str) -> str:
    if iface:
        for node in iface.get('nodes') or ():
            if node.get('section') == 'RET_VAL':
                return _ssb_type_text(node)
    m = re.search(r'(?im)^\s*RET_VAL\s*:\s*([^;:=//\r\n]+)', group1_text or '')
    if m:
        return m.group(1).strip()
    return 'VOID'


def _format_db_literal(dtype: str, decoded: dict | None) -> str | None:
    if not decoded or not decoded.get('valid'):
        return None
    val = decoded.get('value')
    raw_hex = str(decoded.get('raw_hex') or '').upper()
    if dtype == 'BOOL':
        return 'TRUE' if val else 'FALSE'
    if dtype == 'BYTE':
        return f'B#16#{int(val):02X}'
    if dtype == 'WORD':
        return f'W#16#{int(val):04X}'
    if dtype == 'DWORD':
        return f'DW#16#{int(val):08X}'
    if dtype in ('INT', 'DINT'):
        return str(int(val)) if dtype == 'INT' else f'L#{int(val)}'
    if dtype == 'REAL':
        if val is None:
            return None
        return f'{float(val):.6e}'
    if dtype == 'CHAR':
        code = int(val)
        if 32 <= code <= 126 and chr(code) not in ("'", '$'):
            return f"'{chr(code)}'"
        return f"'${code:02X}'"
    if dtype == 'STRING' and isinstance(val, dict):
        raw_bytes = bytes.fromhex(str(val.get('active_hex') or ''))
        text = _decode_s7_text(raw_bytes).replace('$', '$$').replace("'", "$'")
        return f"'{text}'"
    if dtype in ('S5TIME', 'TIME', 'DATE', 'TIME_OF_DAY', 'DATE_AND_TIME') and isinstance(val, str):
        return val
    if raw_hex:
        return f'16#{raw_hex}'
    return None


def _build_label_renaming(block: dict) -> dict[str, str]:
    """Build deterministic `M001 -> user_label` map when `group2` timestamps match `group0`."""
    meta = block.get('metadata') or {}
    code = block.get('code') or {}
    if not meta.get('t1_match'):
        return {}
    by_net = code.get('resolved_labels_by_net')
    stl_nets = (code.get('call_stl') or {}).get('stl') or []
    if not isinstance(by_net, list) or len(by_net) != len(stl_nets):
        return {}
    mapping: dict[str, str] = {}
    used_targets: set[str] = set()
    for net_obj, user_labels in zip(stl_nets, by_net):
        auto_labels: list[str] = []
        for stmt in net_obj.get('statements', ()):
            m = _AUTO_LABEL_DEF_RE.match(stmt.strip())
            if m:
                auto_labels.append(m.group(1))
        if len(auto_labels) != len(user_labels):
            return {}
        for auto_lbl, user_lbl in zip(auto_labels, user_labels):
            clean = str(user_lbl or '').strip()
            if not clean or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,3}', clean):
                continue
            if auto_lbl in mapping and mapping[auto_lbl] != clean:
                return {}
            if clean.upper() in used_targets and mapping.get(auto_lbl) != clean:
                return {}
            mapping[auto_lbl] = clean
            used_targets.add(clean.upper())
    return mapping


def render_block_awl(block: dict, *, block_symbol_name: str = '') -> str:
    """Render one `pack.classic_v1` block dictionary to authentic STEP 7 `.awl` source."""
    ident = block['identity']
    kind = ident['kind']
    bnum = ident['number']
    meta = block.get('metadata') or {}
    header = meta.get('header') or {}
    iface = block.get('interface') or {}
    code = block.get('code') or {}
    layout = block.get('layout') or {}

    sym_obj = ident.get('symbol') or {}
    sym_name = (block_symbol_name or sym_obj.get('name') or '').strip()
    block_ref = f'"{sym_name}"' if sym_name else f'{kind} {bnum}'

    group1_text = ''
    if iface.get('has_group1_text') and iface.get('group1_text_hex'):
        group1_text = _decode_s7_text(bytes.fromhex(iface['group1_text_hex']))

    decl_part = group1_text
    begin_part = ''
    if group1_text:
        split_parts = _BEGIN_LINE_RE.split(group1_text, maxsplit=1)
        decl_part = split_parts[0].strip('\r\n')
        if len(split_parts) > 1:
            begin_part = split_parts[1].strip('\r\n')

    lines: list[str] = []
    if kind == 'OB':
        lines.append(f'ORGANIZATION_BLOCK {block_ref}')
    elif kind == 'FB':
        lines.append(f'FUNCTION_BLOCK {block_ref}')
    elif kind == 'FC':
        ret_type = _fc_return_type(iface, decl_part)
        lines.append(f'FUNCTION {block_ref} : {ret_type}')
    elif kind == 'DB':
        lines.append(f'DATA_BLOCK {block_ref}')
    elif kind == 'UDT':
        lines.append(f'TYPE {block_ref}')
    else:
        lines.append(f'// {kind}{bnum}')

    if kind != 'UDT':
        title = str(meta.get('block_title') or '')
        lines.append(f'TITLE ={title}')
        for cline in meta.get('block_comment_lines') or ():
            lines.append(f'//{cline}')

    uda_escaped = meta.get('uda_escaped') or {}
    if uda_escaped:
        attrs = '; '.join(f"{k} := '{v}'" for k, v in uda_escaped.items())
        lines.append(f'{{ {attrs} }}')

    if header.get('know_how_protect'):
        lines.append('KNOW_HOW_PROTECT')
    if header.get('author'):
        lines.append(f'AUTHOR : {header["author"]}')
    if header.get('family'):
        lines.append(f'FAMILY : {header["family"]}')
    if header.get('name'):
        lines.append(f'NAME : {header["name"]}')
    version = header.get('version') or '0.1'
    lines.append(f'VERSION : {version}')
    lines.append('')

    if decl_part.strip():
        lines.extend(decl_part.replace('\r\n', '\n').replace('\r', '\n').split('\n'))
    else:
        lines.extend(_synthesize_declarations_from_ssb(kind, iface))

    if kind in ('OB', 'FB', 'FC'):
        lines.append('BEGIN')
        stl_nets = (code.get('call_stl') or {}).get('stl') or []
        g2_by_net = {int(n.get('network', 0)): n for n in (code.get('g2_networks') or ())}
        label_map = _build_label_renaming(block)

        if not stl_nets:
            lines.append('NETWORK')
            lines.append('TITLE =')
        else:
            for idx, net in enumerate(stl_nets, 1):
                net_num = int(net.get('network', idx))
                g2 = g2_by_net.get(net_num) or {}
                lines.append('NETWORK')
                lines.append(f'TITLE ={g2.get("title") or ""}')
                for cline in g2.get('comment_lines') or ():
                    lines.append(f'//{cline}')
                # Index statement-level standalone/inline comments from group2 by stmt index.
                pre_comments: dict[int, list[str]] = defaultdict(list)
                inline_comments: dict[int, str] = {}
                for rec in g2.get('records') or ():
                    s_idx = int(rec.get('stmt', 0))
                    rkind = rec.get('kind')
                    txt = str(rec.get('text') or '')
                    if rkind == 'standalone_comment' and txt:
                        pre_comments[s_idx].append(f'//{txt}')
                    elif rkind in ('inline_comment', 'opn_db_inline') and txt:
                        inline_comments[s_idx] = txt
                stmts = net.get('statements') or ()
                for s_idx, stmt in enumerate(stmts):
                    for cm in pre_comments.get(s_idx, ()):
                        lines.append(cm)
                    formatted = _format_stl_statement(stmt, label_map)
                    if formatted and s_idx in inline_comments:
                        formatted[-1] = f'{formatted[-1]} // {inline_comments[s_idx]}'
                    lines.extend(formatted)
                for trailing_idx in sorted(k for k in pre_comments if k >= len(stmts)):
                    lines.extend(pre_comments[trailing_idx])

        end_kw = {
            'OB': 'END_ORGANIZATION_BLOCK',
            'FB': 'END_FUNCTION_BLOCK',
            'FC': 'END_FUNCTION',
        }[kind]
        lines.append(end_kw)

    elif kind == 'DB':
        lines.append('BEGIN')
        if begin_part.strip():
            lines.extend(begin_part.replace('\r\n', '\n').replace('\r', '\n').split('\n'))
        else:
            db_values = layout.get('db_values') or []
            if db_values:
                emitted = 0
                for leaf in db_values:
                    if emitted >= 8192:
                        lines.append(f'   // ... ({len(db_values) - emitted} additional DB_IMAGE leaves in NATIVE_READER_CLASSIC_V1.json)')
                        break
                    lit = _format_db_literal(leaf.get('type', ''), leaf.get('image_value'))
                    if lit is None:
                        continue
                    boff = leaf.get('byte_offset', 0)
                    bbit = leaf.get('bit_in_byte', 0)
                    addr = f'DBX{boff}.{bbit}' if leaf.get('type') == 'BOOL' else f'DBB{boff}'
                    lines.append(f'   // {addr} ({leaf.get("type", "")}) := {lit};')
                    emitted += 1
        lines.append('END_DATA_BLOCK')

    elif kind == 'UDT':
        lines.append('END_TYPE')

    return '\r\n'.join(lines) + '\r\n'


def _format_symbol_table_asc(table: dict | None) -> str:
    """Format a validated YDBs symbol table into standard STEP 7 fixed-width `SYMBOL_TABLE.asc`."""
    if not table:
        return ''
    lines: list[str] = []
    for row in table.get('rows') or ():
        sym = str(row.get('name') or '').strip()
        addr = str(row.get('iec') or row.get('german') or '').strip()
        raw = row.get('raw') or {}
        dtype = str(raw.get('_DATATYP') or '').strip()
        comment = str(row.get('comment') or '').replace('\r', ' ').replace('\n', ' ').strip()
        if not sym or not addr:
            continue
        lines.append(f'126,{sym[:24]:<24}{addr[:12]:<12}{dtype[:10]:<10}{comment}')
    return ('\r\n'.join(lines) + '\r\n') if lines else ''


def _write_csv(path: Path, fieldnames: tuple[str, ...], rows: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO(newline='')
    writer = csv.DictWriter(buf, fieldnames=fieldnames, quoting=csv.QUOTE_ALL, extrasaction='ignore')
    writer.writeheader()
    for row in rows:
        writer.writerow({k: '' if row.get(k) is None else str(row.get(k)) for k in fieldnames})
    data = buf.getvalue().encode('utf-8-sig')
    publish_bytes(path, data, immutable=True)
    return data


def _extract_derived_for_block(block_name: str, rel_source: str, awl_text: str):
    """Extract lightweight CROSS_REFERENCE_DERIVED and PROGRAM_STRUCTURE rows in pure Python."""
    xref_rows: list[dict[str, str]] = []
    call_rows: list[dict[str, str]] = []
    net_num = 0
    net_title = ''
    in_begin = False
    for line_no, raw_line in enumerate(awl_text.splitlines(), 1):
        stripped = raw_line.strip()
        if not in_begin:
            if stripped.upper() == 'BEGIN':
                in_begin = True
            continue
        if stripped.upper() == 'NETWORK':
            net_num += 1
            net_title = ''
            continue
        if stripped.upper().startswith('TITLE =') and net_num > 0 and not net_title:
            net_title = stripped[7:].strip()
            continue
        code_part = stripped.split('//', 1)[0].strip().rstrip(';')
        if not code_part:
            continue
        m_lbl = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)$', code_part)
        if m_lbl:
            code_part = m_lbl.group(2).strip()
        if not code_part:
            continue
        parts = code_part.split(None, 1)
        opcode = parts[0].upper()
        operand = parts[1].strip() if len(parts) > 1 else ''
        if opcode in ('CALL', 'UC', 'CC') and operand:
            head = operand.split('(', 1)[0].strip()
            target_raw, inst_raw = (head.split(',', 1) + [''])[:2]
            target_raw = target_raw.strip()
            inst_raw = inst_raw.strip()
            call_rows.append({
                'Caller': block_name,
                'Network': str(net_num or 1),
                'NetworkTitle': net_title,
                'Line': str(line_no),
                'CallType': opcode,
                'TargetRaw': target_raw,
                'Target': target_raw.strip('"'),
                'InstanceRaw': inst_raw,
                'InstanceDB': inst_raw.strip('"'),
                'SourceFile': rel_source,
                'SourceLine': stripped[:256],
            })
        access = 'WRITE' if opcode in _WRITE_OPS else 'READ_OR_USE'
        for m in _XREF_ABS_RE.finditer(operand):
            ref = re.sub(r'\s+', '', m.group(1)).upper()
            xref_rows.append({
                'Block': block_name,
                'Network': str(net_num or 1),
                'NetworkTitle': net_title,
                'Line': str(line_no),
                'Opcode': opcode,
                'Access': access,
                'ReferenceType': 'ABSOLUTE',
                'Reference': ref,
                'ResolvedAddress': ref,
                'SourceFile': rel_source,
                'SourceLine': stripped[:256],
            })
        for m in _XREF_QUOTED_RE.finditer(operand):
            sym_ref = f'"{m.group(1)}"' + (f'.{m.group(2)}' if m.group(2) else '')
            xref_rows.append({
                'Block': block_name,
                'Network': str(net_num or 1),
                'NetworkTitle': net_title,
                'Line': str(line_no),
                'Opcode': opcode,
                'Access': access,
                'ReferenceType': 'SYMBOLIC',
                'Reference': sym_ref,
                'ResolvedAddress': '',
                'SourceFile': rel_source,
                'SourceLine': stripped[:256],
            })
    return xref_rows, call_rows


def _standalone_station_map(proj_dir: Path) -> tuple[dict[int, dict[str, Any]], dict[tuple[int, int], dict[str, Any]]]:
    """Read `hOmSave7/s7h*` DBF tables without `S7METS` to resolve station/CPU/order-number provenance."""
    from .classic_hardware import _objects, _relations, _stored_order_numbers, station_hardware
    from .classic_stored_sources import _read_file

    storage = proj_dir / 'hOmSave7'
    if not storage.is_dir():
        return {}, {}
    objects: list[dict] = []
    relations: list[dict] = []
    hw_folders: list[Path] = []
    for entry in sorted(storage.iterdir()):
        if entry.is_dir() and re.fullmatch(r's7h[a-z0-9]+', entry.name, re.I | re.ASCII):
            hw_folders.append(entry)
            for fname, parser, target in (('HOBJECT1.DBF', _objects, objects), ('HRELATI1.DBF', _relations, relations)):
                p = entry / fname
                if p.is_file():
                    try:
                        target.extend(parser(_read_file(p), entry.name.lower()))
                    except (OSError, ValueError):
                        pass
    by_id: dict[tuple[int, int], dict] = {}
    for obj in objects:
        by_id[(obj['type'], obj['id'])] = obj
    errors: list[dict] = []
    _stored_order_numbers(proj_dir, hw_folders, objects, errors)
    # Mark exact relations for station_hardware
    by_ident = defaultdict(list)
    for obj in objects:
        by_ident[(obj['type'], obj['id'])].append(obj['domain'])
    for rel in relations:
        left = by_ident[tuple(rel['source'])]
        right = by_ident[tuple(rel['target'])]
        rel['resolution'] = 'EXACT' if len(left) == len(right) == 1 else 'AMBIGUOUS'

    st_hw = station_hardware(objects, relations)
    station_cpu_info: dict[tuple[int, int], dict[str, Any]] = {}
    for st_entry in st_hw:
        st = st_entry['station']
        st_key = (st['type'], st['id'])
        cpu_mod = None
        for rack in st_entry.get('racks', ()):
            for mod in rack.get('modules', ()):
                mname = str(mod.get('name') or '')
                if 'CPU' in mname.upper() or re.search(r'\bIM\s*15[01]', mname, re.I):
                    cpu_mod = mod
                    break
            if cpu_mod:
                break
        if cpu_mod is None:
            for rack in st_entry.get('racks', ()):
                if rack.get('modules'):
                    cpu_mod = rack['modules'][0]
                    break
        station_cpu_info[st_key] = {
            'station_name': st.get('name') or '',
            'module_name': (cpu_mod or {}).get('name') or st.get('name') or '',
            'order_number': (cpu_mod or {}).get('catalog_order_number') or '',
        }

    # Build RES id -> owning station map from HRELATI1 links targeting RES (0x144101)
    res_to_station: dict[int, dict[str, Any]] = {}
    res_type = 0x144101
    for rel in relations:
        src = tuple(rel['source'])
        dst = tuple(rel['target'])
        if dst[0] == res_type or src[0] == res_type:
            res_id = dst[1] if dst[0] == res_type else src[1]
            other = src if dst[0] == res_type else dst
            # Walk up unit_type/unit_id chain until we hit a STATION in station_cpu_info
            cur = other
            seen: set[tuple[int, int]] = set()
            while cur not in seen:
                seen.add(cur)
                if cur in station_cpu_info:
                    res_to_station[res_id] = {
                        'station_type': hex(cur[0]),
                        'station_id': cur[1],
                        **station_cpu_info[cur],
                    }
                    break
                obj = by_id.get(cur)
                if obj is None:
                    break
                nxt = (obj['unit_type'], obj['unit_id'])
                if nxt == (0, 0):
                    break
                cur = nxt
    return res_to_station, station_cpu_info


def _read_s7p_standalone(
    s7p_path: Path,
    opts: ReadOptions,
    *,
    stop_requested=None,
    emit=None,
) -> dict[str, Any]:
    """Read `.s7p` completely offline without `S7METS` or `366_S7ser.dat`."""
    from .native_reader.impl.sub02_object_model.res_s7b import read_res_offline, read_s7b_folders
    from .native_reader.impl.sub05_symbols import read_symbols
    from .native_reader.pack.classic_v1.binding import (
        OFFLINE_FOLDER_OBJ_TYPE,
        OFFLINE_FOLDER_REL_ID,
        SYMBOL_TABLE_OBJ_TYPE,
        SYMBOL_TABLE_REL_ID,
        build_symbol_maps,
        extract_db_sym_types,
    )

    proj_dir = s7p_path.parent
    res_entries, _, _, res_diags = read_res_offline(proj_dir, filter_deleted=True)
    s7b_folders, _, _ = read_s7b_folders(proj_dir, filter_deleted=True)
    s7b_by_id = {f.folder_id: f for f in s7b_folders}
    sym_catalog = read_symbols(proj_dir, {r.res_id for r in res_entries})
    tables = list(sym_catalog.get('tables', ()))

    res_to_station, station_cpu_info = _standalone_station_map(proj_dir)

    res_by_id = {r.res_id: r for r in res_entries}
    folder_to_res: dict[int, list[int]] = defaultdict(list)
    program_sym_table: dict[int, tuple[str, dict | None]] = {}
    program_bindings: list[dict[str, Any]] = []

    for res in sorted(res_entries, key=lambda x: x.res_id):
        fids = sorted({
            lnk.obj_id
            for lnk in res.links
            if lnk.rel_id == OFFLINE_FOLDER_REL_ID and lnk.obj_type == OFFLINE_FOLDER_OBJ_TYPE
        })
        for fid in fids:
            folder_to_res[fid].append(res.res_id)

        rel24_tids = sorted({
            lnk.obj_id
            for lnk in res.links
            if lnk.rel_id == SYMBOL_TABLE_REL_ID and lnk.obj_type == SYMBOL_TABLE_OBJ_TYPE
        })
        linked_tables = [t for t in tables if res.res_id in t.get('res_ids', ())]
        if rel24_tids:
            narrowed = [t for t in linked_tables if t['id'] in rel24_tids]
            if narrowed:
                linked_tables = narrowed
        if not linked_tables:
            sym_status, chosen_table = 'NO_TABLE', None
        elif len(linked_tables) != 1 or len(linked_tables[0].get('res_ids', ())) != 1:
            sym_status, chosen_table = 'AMBIGUOUS_TABLE', None
        elif 'high_water' not in linked_tables[0]:
            sym_status, chosen_table = 'TABLE_ERROR', None
        else:
            sym_status, chosen_table = 'BOUND', linked_tables[0]
        program_sym_table[res.res_id] = (sym_status, chosen_table)

        st_info = res_to_station.get(res.res_id)
        if st_info is None:
            # Also check RES own reverse links (`0x10`/`0x11` or station link) against known stations.
            for lnk in res.links:
                sk = (lnk.obj_type, lnk.obj_id)
                if sk in station_cpu_info:
                    st_info = {'station_type': hex(sk[0]), 'station_id': sk[1], **station_cpu_info[sk]}
                    res_to_station[res.res_id] = st_info
                    break
        st_entries = [st_info] if st_info else []
        program_bindings.append({
            'program_id': res.res_id,
            'program_name': res.name,
            'hw_type': res.hw_type,
            'stations': st_entries,
            'folder_ids': fids,
            'folder_hexes': [f'{fid:08x}' for fid in fids],
            'symbol_binding_status': sym_status,
            'symbol_table_id': chosen_table['id'] if chosen_table is not None else None,
        })

    offline_root = proj_dir / 'ombstx' / 'offline'
    physical_dirs: list[Path] = []
    if offline_root.is_dir():
        for entry in sorted(offline_root.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_dir() and (entry / 'BAUSTEIN.DBF').is_file() and (entry / 'SUBBLK.DBF').is_file():
                physical_dirs.append(entry)

    folders_out: list[dict[str, Any]] = []
    tables_by_folder_hex: dict[str, dict | None] = {}
    from .adapters.base import StopRequested

    for idx, fdir in enumerate(physical_dirs, 1):
        if stop_requested and stop_requested():
            raise StopRequested('STOP_DURING_NATIVE_READER')
        raw_name = fdir.name
        try:
            fid: int | None = int(raw_name, 16)
            fhex = f'{fid:08x}'
        except ValueError:
            fid = None
            fhex = raw_name.lower()

        s7b = s7b_by_id.get(fid) if fid is not None else None
        pids = sorted(folder_to_res.get(fid, ())) if fid is not None else []
        pnames = [res_by_id[pid].name for pid in pids if pid in res_by_id]
        st_entries = [res_to_station[pid] for pid in pids if pid in res_to_station]

        if not pids:
            binding_status = 'UNLINKED_ON_DISK'
            sym_status, chosen_table = 'NO_PROGRAM', None
        elif len(pids) > 1:
            binding_status = 'AMBIGUOUS_PROGRAM'
            sym_status, chosen_table = 'AMBIGUOUS_PROGRAM', None
        else:
            binding_status = 'STATION_BOUND' if st_entries else 'PROGRAM_UNATTACHED'
            sym_status, chosen_table = program_sym_table.get(pids[0], ('NO_TABLE', None))

        if sym_status == 'BOUND' and chosen_table is not None:
            smap, sym_by_name, block_symbols = build_symbol_maps(chosen_table)
            sym_db_types = extract_db_sym_types(chosen_table)
            tid = chosen_table['id']
        else:
            smap, sym_by_name, block_symbols = {}, {}, {}
            sym_db_types = {}
            tid = None

        tables_by_folder_hex[fhex] = chosen_table if sym_status == 'BOUND' else None
        binding_meta = {
            'folder_hex': fhex,
            'folder_id': fid,
            'registered_in_s7b': s7b is not None,
            's7b_name': s7b.name if s7b is not None else '',
            'program_ids': pids,
            'program_names': pnames,
            'stations': st_entries,
            'binding_status': binding_status,
            'symbol_binding_status': sym_status,
            'symbol_table_id': tid,
            'symbol_count': len(smap),
        }
        if emit:
            prog_label = pnames[0] if pnames else fhex
            emit(
                phase='NATIVE_READER_READING',
                current_program=prog_label,
                current_object=f'Папка {fhex}',
                processed=idx - 1,
                total=len(physical_dirs),
                remaining=len(physical_dirs) - (idx - 1),
                progress_unit='программ',
            )
        f_payload = read_folder(
            fdir,
            options=opts,
            smap=smap,
            sym_by_name=sym_by_name,
            sym_db_types=sym_db_types,
            block_symbols=block_symbols,
            binding_meta=binding_meta,
        )
        folders_out.append(f_payload)

    return {
        'mode': 'STANDALONE_OFFLINE',
        'metadata_catalog_used': False,
        'netpro_summary': None,
        'program_bindings': program_bindings,
        'folders': folders_out,
        'tables_by_folder_hex': tables_by_folder_hex,
        'station_cpu_info': {f'{k[0]:#x}:{k[1]}': v for k, v in station_cpu_info.items()},
        'diagnostics': [str(d) for d in res_diags],
    }


def _read_s7p_with_catalog(
    s7p_path: Path,
    meta_root: Path,
    ser_file: Path,
    opts: ReadOptions,
    *,
    emit=None,
) -> dict[str, Any]:
    """Read `.s7p` using full `ClassicV1Reader` (Subsystems 01..12 including HW_DB_V3 + NetPro)."""
    if emit:
        emit(
            phase='NATIVE_READER_READING',
            current_program=s7p_path.stem,
            current_object='Объектная модель проекта',
            processed=0,
            total=None,
            progress_unit='программ',
        )
    reader = ClassicV1Reader(meta_root, ser_file)

    def _on_folder(index: int, total_folders: int, fb: Any) -> None:
        if emit:
            prog_name = fb.program_names[0] if getattr(fb, 'program_names', None) else fb.folder_hex
            emit(
                phase='NATIVE_READER_READING',
                current_program=prog_name,
                current_object=f'Папка {fb.folder_hex}',
                processed=index - 1,
                total=total_folders,
                remaining=max(0, total_folders - (index - 1)),
                progress_unit='программ',
            )

    payload = reader.read_project(s7p_path, options=opts, on_folder=_on_folder)
    readable = (payload.get('object_model') or {}).get('readable') or {}
    sym_cat = readable.get('symbol_catalog') or {}
    tables_by_id = {t['id']: t for t in sym_cat.get('tables', ()) if t.get('id') is not None}

    # Build station -> CPU/order_number enrichment from readable stations + standalone DBF hints.
    _, station_cpu_info = _standalone_station_map(s7p_path.parent)
    tables_by_folder_hex: dict[str, dict | None] = {}
    for folder in payload.get('folders', ()):
        binding = folder.get('binding') or {}
        tid = binding.get('symbol_table_id')
        tables_by_folder_hex[folder['folder_hex']] = tables_by_id.get(tid) if tid is not None else None
        for st in binding.get('stations') or ():
            try:
                sk = (int(str(st.get('station_type', '0')), 16), int(st.get('station_id', 0)))
                extra = station_cpu_info.get(sk) or {}
                if extra.get('module_name') and not st.get('module_name'):
                    st['module_name'] = extra['module_name']
                if extra.get('order_number') and not st.get('order_number'):
                    st['order_number'] = extra['order_number']
            except (ValueError, TypeError):
                pass

    return {
        'mode': 'FULL_WITH_CATALOG',
        'metadata_catalog_used': True,
        'netpro_summary': (payload.get('summary') or {}).get('netpro_summary'),
        'program_bindings': payload.get('program_bindings', ()),
        'folders': payload.get('folders', ()),
        'tables_by_folder_hex': tables_by_folder_hex,
        'station_cpu_info': {f'{k[0]:#x}:{k[1]}': v for k, v in station_cpu_info.items()},
        'diagnostics': payload.get('diagnostics', ()),
    }


def _compact_folder_for_json(folder: dict[str, Any]) -> dict[str, Any]:
    """Keep rich LAD/FBD trees, Sub08 dependencies, and DB values while dropping raw hex bloat."""
    blocks_compact: list[dict[str, Any]] = []
    for blk in folder.get('blocks', ()):
        iface = blk.get('interface')
        iface_clean = (
            {k: v for k, v in iface.items() if k not in ('group1_text_hex', 'nodes')}
            if isinstance(iface, dict)
            else None
        )
        layout = blk.get('layout')
        layout_clean = None
        if isinstance(layout, dict):
            layout_clean = {k: v for k, v in layout.items() if k not in ('fixed_fields', 'temp_fields')}
            if isinstance(layout_clean.get('db_values'), list) and len(layout_clean['db_values']) > 4096:
                layout_clean['db_values_truncated'] = len(layout_clean['db_values'])
                layout_clean['db_values'] = layout_clean['db_values'][:4096]
        code = blk.get('code')
        code_clean = None
        if isinstance(code, dict):
            code_clean = {}
            if 'mc7' in code:
                code_clean['mc7'] = {k: v for k, v in code['mc7'].items() if k not in ('networks', 'jumps')}
            if 'call_stl' in code:
                code_clean['call_stl'] = {k: v for k, v in code['call_stl'].items() if k not in ('stl', 'networks')}
            if 'lad_fbd' in code:
                code_clean['lad_fbd'] = code['lad_fbd']
        blocks_compact.append({
            'identity': blk.get('identity'),
            'metadata': blk.get('metadata'),
            'interface': iface_clean,
            'layout': layout_clean,
            'dependencies': blk.get('dependencies'),
            'code': code_clean,
            'diagnostics': blk.get('diagnostics', []),
        })
    return {
        'folder_hex': folder.get('folder_hex'),
        'binding': folder.get('binding'),
        'summary': folder.get('summary'),
        'blocks': blocks_compact,
        'diagnostics': folder.get('diagnostics', []),
    }


def execute_native_reader(workspace, request, emit, stop_requested) -> dict[str, Any]:
    """Execute one strictly read-only NativeReader Classic v1 export into the delivery folder."""
    from .adapters.base import StopRequested
    from .classic_hardware import export_classic_hardware
    from .classic_project_kind import inspect_classic_project
    from .classic_stored_sources import export_stored_sources, export_stored_symbols
    from .delivery import validate_destination
    from .files import validate_source_workspace
    from .native_execution import helpers
    from .settings import effective_settings_for_source

    request = validate_request(request)
    if not is_native_reader_request(request):
        raise ValueError('CLASSIC_NATIVE_ROUTE_REQUIRED')
    if stop_requested():
        raise StopRequested('STOP_BEFORE_NATIVE_READER')

    source = source_path(request['source']['path'])
    if source.suffix.lower() != '.s7p' or not source.is_file():
        raise ValueError('CLASSIC_NATIVE_SOURCE_REQUIRED')
    eff = effective_settings_for_source(workspace, str(source))
    check_freshness = eff.verification_policy.get('source_freshness_check', 'strict') != 'skip'
    if check_freshness and digest(source) != request['source']['expected_sha256']:
        raise ValueError('CLASSIC_SOURCE_CHANGED')
    validate_source_workspace(workspace, source)
    destination = validate_destination(request['delivery']['destination'], workspace, source)

    try:
        composition = inspect_classic_project(source)
    except (OSError, ValueError):
        composition = {}
    if composition.get('kind') == 'STARTER_ONLY':
        raise ValueError('CLASSIC_STARTER_ADAPTER_REQUIRED: Для автономного проекта требуется адаптер STARTER.')

    job = within(workspace, 'work/classic/native_r' + uuid.uuid4().hex[:12])
    job.mkdir(parents=True)
    atomic_json(job / 'REQUEST.json', request, immutable=True)

    before = helpers()[0].tree_manifest(source.parent, do_hash=True)
    if not before.get('complete') or (check_freshness and digest(source) != request['source']['expected_sha256']):
        raise ValueError('CLASSIC_ORIGINAL_MANIFEST_REQUIRED')
    atomic_json(job / 'SOURCE_BEFORE.json', before, immutable=True)

    run_id = uuid.uuid4().hex
    started_utc = datetime.now(timezone.utc).isoformat()
    key = hashlib.sha256(('classic-original:' + path_key(source)).encode('utf-8')).hexdigest()[:16]
    asset_id = _readable_classic_asset_id(request, source, key)
    output = within(destination, f'assets/{asset_id}/projects/{key}_STEP7_CLASSIC/native_{run_id[:12]}')
    output.mkdir(parents=True, exist_ok=False)

    project_name = str(request['source'].get('display_name') or source.stem)
    emit(
        phase='NATIVE_READER_STARTING',
        classic_native_job_path=relative_posix(job, workspace),
        source_mode='ORIGINAL',
        processed=0,
        total=None,
    )

    opts = ReadOptions.for_mode(
        'full',
        strict=False,
        include_hardware_raw=False,
        include_source_text=False,
        include_mc7_instructions=False,
        include_call_details=False,
        include_layout_fields=False,
        include_db_values=True,
        include_lad_trees=True,
        include_group2_details=True,
        include_decl_comments=True,
        verify_roundtrip=True,
    )

    catalog = detect_siemens_metadata_catalog()
    read_result: dict[str, Any] | None = None
    fallback_note = ''
    if catalog is not None:
        try:
            read_result = _read_s7p_with_catalog(source, catalog[0], catalog[1], opts, emit=emit)
        except (OSError, ValueError, KeyError, PackError) as exc:
            fallback_note = f'CATALOG_FALLBACK: {type(exc).__name__}: {exc}'
    if read_result is None:
        read_result = _read_s7p_standalone(source, opts, stop_requested=stop_requested, emit=emit)
        if fallback_note:
            read_result['diagnostics'] = [*read_result.get('diagnostics', ()), fallback_note]

    if stop_requested():
        raise StopRequested('STOP_AFTER_NATIVE_READER_SCAN')
    if not read_result['folders']:
        raise ValueError('CLASSIC_NATIVE_NO_OFFLINE_FOLDERS')
    for folder in read_result['folders']:
        # Pack-level failures can leave a folder or AWL body empty. Refuse to
        # publish successful block inventory for a failed core read.
        for diagnostic in folder.get('diagnostics', ()):
            if diagnostic.get('subsystem') in ('PACK', '06/07', '09', '10'):
                raise ValueError(
                    f"CLASSIC_NATIVE_FOLDER_READ_FAILED: {folder['folder_hex']} "
                    f"{diagnostic['subsystem']} {diagnostic['code']}"
                )

    # Emit Classic RAW contract files
    program_rows: list[dict[str, Any]] = []
    metadata_rows: list[dict[str, Any]] = []
    status_rows: list[dict[str, Any]] = []
    symbols_parsed_rows: list[dict[str, str]] = []
    xref_all_rows: list[dict[str, str]] = []
    calls_all_rows: list[dict[str, str]] = []

    exported_count = 0
    protected_count = 0
    programs_with_blocks = 0
    total_folders = len(read_result['folders'])
    total_user_blocks = sum(
        1
        for folder in read_result['folders']
        for blk in folder.get('blocks', ())
        if (blk.get('identity') or {}).get('kind') in USER_BLOCK_KINDS
    )
    blocks_done = 0
    last_emit_mono = 0.0
    if total_user_blocks:
        emit(
            phase='NATIVE_READER_WRITING',
            current_program=project_name,
            current_object='Подготовка блоков',
            processed=0,
            total=total_user_blocks,
            remaining=total_user_blocks,
            exported=0,
            protected=0,
            progress_unit='блоков',
        )

    for prog_index, folder in enumerate(read_result['folders'], 1):
        if stop_requested():
            raise StopRequested('STOP_DURING_NATIVE_READER_WRITE')
        fhex = folder['folder_hex']
        binding = folder.get('binding') or {}
        pnames = binding.get('program_names') or []
        pids = binding.get('program_ids') or []
        stations = binding.get('stations') or []

        prog_name = pnames[0] if pnames else (binding.get('s7b_name') or f'Offline_{fhex}')
        prog_seed = f'{project_name}|{fhex}|{pids[0] if pids else ""}'
        prog_id = _stable_id('p4', prog_seed)

        if len(pids) == 1 and len(stations) == 1:
            st = stations[0]
            station_name = str(st.get('station_name') or '')
            module_name = str(st.get('module_name') or station_name or f'CPU_{fhex}')
            order_number = str(st.get('order_number') or '')
            ctrl_seed = f'{project_name}|{st.get("station_type", "")}|{st.get("station_id", "")}|{module_name}'
            ctrl_id = _stable_id('c4', ctrl_seed)
            ctrl_display = module_name
            identity_status = 'PROVEN'
            module_present = 'True'
            module_read_status = 'READ'
            station_log_path = f'{project_name}\\{station_name}' if station_name else project_name
            module_log_path = f'{station_log_path}\\{module_name}'
            prog_log_path = f'{module_log_path}\\{prog_name}'
            controller_folder = ctrl_id
        else:
            station_name = ''
            module_name = ''
            order_number = ''
            ctrl_id = ''
            ctrl_display = ''
            identity_status = 'CONTROLLER_UNRESOLVED'
            module_present = 'False'
            module_read_status = 'NULL_OR_UNASSIGNED'
            station_log_path = ''
            module_log_path = ''
            prog_log_path = f'{project_name}\\{prog_name}'
            controller_folder = f'unresolved_{prog_id}'

        prog_rel = f'source/controllers/{controller_folder}/programs/{prog_id}'
        prog_dir = within(output, prog_rel)
        blocks_dir = prog_dir / 'blocks'
        blocks_dir.mkdir(parents=True, exist_ok=True)

        # Write SYMBOL_TABLE.asc when a validated YDBs symbol table is bound to this program.
        sym_table = read_result['tables_by_folder_hex'].get(fhex)
        sym_file_str = ''
        if sym_table and sym_table.get('rows'):
            asc_text = _format_symbol_table_asc(sym_table)
            if asc_text:
                sym_rel = f'{prog_rel}/SYMBOL_TABLE.asc'
                sym_path = within(output, sym_rel)
                publish_bytes(sym_path, asc_text.encode('utf-8-sig'), immutable=True)
                sym_file_str = str(sym_path)
                rel_sym_derived = f'controllers/{controller_folder}/programs/{prog_id}/SYMBOL_TABLE.asc'
                for srow in sym_table.get('rows') or ():
                    sname = str(srow.get('name') or '').strip()
                    saddr = str(srow.get('iec') or srow.get('german') or '').strip()
                    if sname and saddr:
                        symbols_parsed_rows.append({
                            'Symbol': sname,
                            'Address': saddr,
                            'DataType': str((srow.get('raw') or {}).get('_DATATYP') or '').strip(),
                            'Comment': str(srow.get('comment') or '').replace('\r', ' ').replace('\n', ' ').strip(),
                            'SourceFile': rel_sym_derived,
                        })

        user_blocks = [
            blk for blk in folder.get('blocks', ())
            if (blk.get('identity') or {}).get('kind') in USER_BLOCK_KINDS
        ]
        if user_blocks:
            programs_with_blocks += 1

        program_rows.append({
            'Project': project_name,
            'ProgramIndex': str(prog_index),
            'ProgramInstanceId': prog_id,
            'ProgramName': prog_name,
            'ProgramLogPath': prog_log_path,
            'ProgramIdentityKey': f'native:{fhex}',
            'ProgramGuid': '',
            'ControllerId': ctrl_id,
            'ControllerDisplay': ctrl_display,
            'ControllerIdentityRaw': f'native:{module_log_path or prog_log_path}',
            'CpuIdentityKey': f'native:{ctrl_id}' if ctrl_id else '',
            'ModuleName': module_name,
            'ModuleLogPath': module_log_path,
            'ModuleGuid': '',
            'ModulePresent': module_present,
            'ModuleReadStatus': module_read_status,
            'StationName': station_name,
            'StationLogPath': station_log_path,
            'StationIdentityKey': f'native:{station_log_path}' if station_log_path else '',
            'OrderNumber': order_number,
            'IdentityQuality': 'PROVEN' if ctrl_id else 'UNASSIGNED',
            'IdentityStatus': identity_status,
            'SourceLayoutMode': 'NATIVE_READER_CLASSIC_V1',
            'IdentityVersion': '4',
            'BlockInventoryStatus': 'READ',
            'ExpectedBlockCount': str(len(user_blocks)),
            'SourceDirectory': str(prog_dir),
            'SymbolFile': sym_file_str,
        })

        for blk in user_blocks:
            ident = blk['identity']
            block_name = ident['name']
            meta = blk.get('metadata') or {}
            header = meta.get('header') or {}
            language = str(header.get('language') or ident['kind'])
            khp = bool(header.get('know_how_protect'))
            is_safety = language.upper().startswith('F-')
            code_mc7 = (blk.get('code') or {}).get('mc7') or {}
            layout_obj = blk.get('layout') or {}
            raw_size = int(code_mc7.get('mc5_len') or layout_obj.get('image_len') or 0)
            block_comment = str(meta.get('block_title') or '').replace('\r', ' ').replace('\n', ' ').strip()

            awl_path = blocks_dir / f'{block_name}.awl'
            metadata_rows.append({
                'Project': project_name,
                'Program': prog_name,
                'ProgramIndex': str(prog_index),
                'ProgramInstanceId': prog_id,
                'ProgramLogPath': prog_log_path,
                'ControllerId': ctrl_id,
                'ControllerDisplay': ctrl_display,
                'Block': block_name,
                'Language': language,
                'Size': str(raw_size),
                'KnowHowProtection': 'True' if (khp or is_safety) else 'False',
                'IsEncrypted': 'False',
                'Comment': block_comment,
            })

            if is_safety:
                protected_count += 1
                status_rows.append({
                    'Project': project_name,
                    'Program': prog_name,
                    'ProgramIndex': str(prog_index),
                    'ProgramInstanceId': prog_id,
                    'ProgramLogPath': prog_log_path,
                    'ControllerId': ctrl_id,
                    'ControllerDisplay': ctrl_display,
                    'Block': block_name,
                    'Language': language,
                    'Status': 'PROTECTED',
                    'Bytes': '0',
                    'KnowHowProtection': 'True',
                    'File': str(awl_path),
                    'Message': 'Safety-language block. Source export is intentionally skipped; metadata remains available.',
                })
                blocks_done += 1
                continue

            awl_text = render_block_awl(blk)
            awl_bytes = awl_text.encode('utf-8')
            publish_bytes(awl_path, awl_bytes, immutable=True)
            exported_count += 1
            msg = 'Exported by NativeReader Classic v1 (KHP decoded).' if khp else 'Exported by NativeReader Classic v1.'
            status_rows.append({
                'Project': project_name,
                'Program': prog_name,
                'ProgramIndex': str(prog_index),
                'ProgramInstanceId': prog_id,
                'ProgramLogPath': prog_log_path,
                'ControllerId': ctrl_id,
                'ControllerDisplay': ctrl_display,
                'Block': block_name,
                'Language': language,
                'Status': 'OK_NATIVE_READER',
                'Bytes': str(len(awl_bytes)),
                'KnowHowProtection': 'True' if khp else 'False',
                'File': str(awl_path),
                'Message': msg,
            })

            if ident['kind'] in ('OB', 'FB', 'FC'):
                rel_src = f'controllers/{controller_folder}/programs/{prog_id}/blocks/{block_name}.awl'
                bx, bc = _extract_derived_for_block(block_name, rel_src, awl_text)
                xref_all_rows.extend(bx)
                calls_all_rows.extend(bc)

            blocks_done += 1
            now_mono = time.monotonic()
            if (blocks_done == 1 or blocks_done == total_user_blocks
                    or blocks_done % 10 == 0 or now_mono - last_emit_mono >= 0.12):
                last_emit_mono = now_mono
                emit(
                    phase='NATIVE_READER_WRITING',
                    current_program=prog_name,
                    current_object=block_name,
                    processed=blocks_done,
                    total=total_user_blocks or total_folders,
                    remaining=max(0, (total_user_blocks - blocks_done) if total_user_blocks else (total_folders - prog_index)),
                    exported=exported_count,
                    protected=protected_count,
                    progress_unit='блоков' if total_user_blocks else 'программ',
                )

        if not user_blocks:
            emit(
                phase='NATIVE_READER_WRITING',
                current_program=prog_name,
                current_object=f'Программа {prog_index}/{total_folders}',
                processed=blocks_done if total_user_blocks else prog_index,
                total=total_user_blocks or total_folders,
                remaining=max(0, (total_user_blocks - blocks_done) if total_user_blocks else (total_folders - prog_index)),
                exported=exported_count,
                protected=protected_count,
                progress_unit='блоков' if total_user_blocks else 'программ',
            )

    # Write derived tables for RAW Browser (Symbols / Calls / Cross-References)
    derived_dir = within(output, 'derived')
    derived_dir.mkdir(parents=True, exist_ok=True)
    if symbols_parsed_rows:
        _write_csv(
            derived_dir / 'SYMBOLS_PARSED.csv',
            ('Symbol', 'Address', 'DataType', 'Comment', 'SourceFile'),
            symbols_parsed_rows,
        )
    if calls_all_rows:
        _write_csv(
            derived_dir / 'PROGRAM_STRUCTURE.csv',
            ('Caller', 'Network', 'NetworkTitle', 'Line', 'CallType', 'TargetRaw', 'Target',
             'InstanceRaw', 'InstanceDB', 'SourceFile', 'SourceLine'),
            calls_all_rows,
        )
    if xref_all_rows:
        _write_csv(
            derived_dir / 'CROSS_REFERENCE_DERIVED.csv',
            ('Block', 'Network', 'NetworkTitle', 'Line', 'Opcode', 'Access',
             'ReferenceType', 'Reference', 'ResolvedAddress', 'SourceFile', 'SourceLine'),
            xref_all_rows,
        )

    # Write the 3 authoritative Classic RAW CSVs and capture SHA-256 InputHashes
    prog_csv_bytes = _write_csv(within(output, 'STEP7_PROGRAM_INSTANCES.csv'), _PROGRAM_INSTANCE_FIELDS, program_rows)
    meta_csv_bytes = _write_csv(within(output, 'BLOCK_METADATA.csv'), _BLOCK_METADATA_FIELDS, metadata_rows)
    stat_csv_bytes = _write_csv(within(output, 'BLOCK_EXPORT_STATUS.csv'), _BLOCK_STATUS_FIELDS, status_rows)

    # Emit standard offline stored sources, stored symbols, and hardware/network reports
    export_stored_sources(source, output)
    export_stored_symbols(source, output)
    export_classic_hardware(source, output)

    # Emit rich NativeReader Classic v1 structured JSON artifact (LAD/FBD, Sub08, DB values, NetPro)
    native_doc = {
        'schema': 'factory-classic-native-reader-v1',
        'native_reader_schema': SCHEMA_ID,
        'native_reader_schema_version': SCHEMA_VERSION,
        'profile': PROFILE_ID,
        'reader_status': READER_STATUS,
        'frozen_baseline': FROZEN_BASELINE,
        'upstream_commit': UPSTREAM_COMMIT,
        'binding_mode': read_result['mode'],
        'metadata_catalog_used': read_result['metadata_catalog_used'],
        'project_name': project_name,
        'run_id': run_id,
        'run_started_utc': started_utc,
        'netpro_summary': read_result.get('netpro_summary'),
        'program_bindings': read_result.get('program_bindings', []),
        'folders': [_compact_folder_for_json(f) for f in read_result['folders']],
        'diagnostics': read_result.get('diagnostics', []),
    }
    publish_bytes(
        within(output, 'NATIVE_READER_CLASSIC_V1.json'),
        (json.dumps(native_doc, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8'),
        immutable=True,
    )

    # Emit STEP7_COM_TARGET.json & STEP7_EXPORT_COMPLETE.json (Step7RunSafety schema v4)
    completed_utc = datetime.now(timezone.utc).isoformat()
    expected_user = len(status_rows)
    coverage_pct = round(100.0 * exported_count / expected_user, 2) if expected_user else 100.0
    target_doc = {
        'SchemaVersion': 1,
        'CapturedAt': completed_utc,
        'Source': 'NATIVE_READER_CLASSIC_V1',
        'ProjectName': project_name,
        'ProjectLogPath': str(source.parent),
        'ProjectPath': str(source),
        'InventoryFile': '',
    }
    atomic_json(within(output, 'STEP7_COM_TARGET.json'), target_doc, immutable=True)

    complete_doc = {
        'ExporterVersion': f'NativeReader-{SCHEMA_VERSION}',
        'NativeReaderEngine': 'classic_v1',
        'NativeReaderStatus': READER_STATUS,
        'NativeReaderCommit': UPSTREAM_COMMIT,
        'NativeReaderBindingMode': read_result['mode'],
        'ExitCode': 0,
        'Status': 'DONE_STEP7_CLASSIFIED',
        'ExpectedUserBlocks': expected_user,
        'BlocksOk': exported_count,
        'BlocksFailed': 0,
        'CoveragePercent': coverage_pct,
        'ProgramsWithBlocks': programs_with_blocks,
        'ReuseExisting': False,
        'RecoveryPhase': 'FINAL_NO_RECOVERY',
        'RecoveredBlocks': 0,
        'RecoveryStatus': 'NOT_REQUIRED_NATIVE_READER',
        'RecoveryQueueCount': 0,
        'BlocksManualRequired': 0,
        'BlocksProtected': protected_count,
        'BlocksUnresolved': 0,
        'ClassifiedBlocks': expected_user,
        'ClassifiedCoveragePercent': 100.0,
        'QuarantinedBlocks': 0,
        'RunStartedUtc': started_utc,
        'CompletedAt': completed_utc,
        'ProjectPath': str(source),
        'InputHashes': {
            'STEP7_PROGRAM_INSTANCES.csv': hashlib.sha256(prog_csv_bytes).hexdigest(),
            'BLOCK_METADATA.csv': hashlib.sha256(meta_csv_bytes).hexdigest(),
            'BLOCK_EXPORT_STATUS.csv': hashlib.sha256(stat_csv_bytes).hexdigest(),
        },
        'SourceRunId': '',
        'RunId': run_id,
        'Completed': True,
        'RecoveryQueueSha256': '',
        'SchemaVersion': 4,
    }
    # Publish the completion marker only after proving the original source.
    require_original_integrity(before, job)
    atomic_json(within(output, 'STEP7_EXPORT_COMPLETE.json'), complete_doc, immutable=True)

    # Verify RAW contract using the authoritative Step7RunSafety / verify_export gate
    counts = legacy_counts(output, request, complete_doc)
    final: dict[str, Any] = {
        'schema': 'factory-classic-legacy-result-v1',
        'execution_kind': 'NATIVE',
        'classic_engine': 'native_reader',
        'native_reader_status': READER_STATUS,
        'native_reader_commit': UPSTREAM_COMMIT,
        'binding_mode': read_result['mode'],
        'source_mode': 'ORIGINAL',
        'source_path': request['source']['path'],
        'cleanup_proven': True,
        'source_unchanged': True,
        'qualification_id': f'native-reader-classic-v1:{UPSTREAM_COMMIT}',
        'source_descriptor_id': request['source']['descriptor_id'],
        'native_calls': 0,
        'outcome': 'EXPORTED',
        'legacy_status': 'DONE_STEP7_CLASSIFIED',
        'previous_status': '',
        'output_path': str(output),
        'direct_output': True,
        'job_path': relative_posix(job, workspace),
        'run_id': run_id,
        'run_started_utc': started_utc,
        'phase': 'PHASE1',
        'source_run_id': '',
        'raw_files': _output_files(output),
        'whole_project_complete': False,
        **{k: v for k, v in counts.items() if k != 'gate'},
    }
    atomic_json(job / 'EXECUTION_PROOF.json', final, immutable=True)
    final['files'] = [
        {'path': relative_posix(p, workspace), 'bytes': p.stat().st_size, 'sha256': digest(p)}
        for p in sorted(job.rglob('*'))
        if p.is_file()
    ]
    emit(
        outcome='EXPORTED',
        exported=counts['exported'],
        remaining=counts['remaining'],
        protected=counts['protected'],
        processed=counts['processed'],
        total=total_folders,
        source_mode='ORIGINAL',
    )
    return final


def audit_native_reader(workspace, result: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    """Fail-closed audit verifying every file digest, marker, and source integrity proof."""
    if not is_native_reader_request(validate_request(request)) or result.get('schema') != 'factory-classic-legacy-result-v1':
        raise ValueError('CLASSIC_NATIVE_RESULT_REQUIRED')
    if (
        result.get('classic_engine') != 'native_reader'
        or result.get('cleanup_proven') is not True
        or result.get('source_unchanged') is not True
        or result.get('source_mode') != 'ORIGINAL'
        or path_key(result.get('source_path', '')) != path_key(request['source']['path'])
    ):
        raise ValueError('CLASSIC_NATIVE_PROOF_CHANGED')
    for item in result['files']:
        p = within(workspace, item['path'])
        if p.stat().st_size != item['bytes'] or digest(p) != item['sha256']:
            raise ValueError('CLASSIC_NATIVE_RESULT_CHANGED')
    from .delivery import validate_destination
    target = validate_destination(request['delivery']['destination'], workspace, request['source']['path'])
    output = no_links(result['output_path'])
    if not output.resolve().is_relative_to(target.resolve()):
        raise ValueError('CLASSIC_NATIVE_OUTPUT_BOUNDARY')
    for item in result['raw_files']:
        p = no_links(item['path'])
        if not p.resolve().is_relative_to(output.resolve()) or p.stat().st_size != item['bytes'] or digest(p) != item['sha256']:
            raise ValueError('CLASSIC_NATIVE_RAW_CHANGED')
    if _output_files(output) != result['raw_files']:
        raise ValueError('CLASSIC_NATIVE_RAW_MEMBER_SET')
    marker = read_json(output / 'STEP7_EXPORT_COMPLETE.json')
    if marker.get('RunId') != result['run_id'] or marker.get('RunStartedUtc') != result['run_started_utc']:
        raise ValueError('CLASSIC_NATIVE_RUN_CHANGED')
    counts = legacy_counts(output, request, marker)
    if any(result.get(k) != counts[k] for k in ('exported', 'protected', 'missing', 'remaining', 'classified')):
        raise ValueError('CLASSIC_NATIVE_COUNTS_CHANGED')
    return {
        'verified': True,
        'kind': 'NATIVE',
        'native_verified': True,
        'cleanup_proven': True,
        'classic_engine': 'native_reader',
        'native_reader_status': READER_STATUS,
        'source_mode': 'ORIGINAL',
        'direct_output': True,
        'output_path': str(output),
        'outcome': result['outcome'],
        'exported': counts['exported'],
        'protected': counts['protected'],
        'remaining': counts['remaining'],
        'classified': counts['classified'],
    }
