"""Siemens address normalization, Classic AWL references and DB layout parsing."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from . import ai_pack


# --- Address & identifier normalization ---

_BIT_IO_RE = re.compile(r'^%?\s*([IQEAiqeaMm])\s*(\d+)\s*\.\s*([0-7])$')
_WORD_IO_RE = re.compile(r'^%?\s*(P)?\s*([IQEAiqeaMm])\s*([BWDLbwdl])\s*(\d+)$')
_DB_ADDR_RE = re.compile(
    r'^%?\s*DB\s*(\d+)\s*[\.\s]+\s*DB([XWDBxwdb])\s*(\d+)(?:\s*\.\s*([0-7]))?$',
    re.IGNORECASE,
)
_DB_NUM_ONLY_RE = re.compile(r'^%?\s*DB\s*(\d+)$', re.IGNORECASE)
_DRIVE_PARAM_RE = re.compile(r'^\s*([pPrR])\s*0*(\d{1,5})(?:\s*\[\s*(\d+)\s*\]|\s*\.\s*(\d+))?\s*$')
_EPLAN_RE = re.compile(r'(?:(?<=[\s(,;:/])|^)-[A-Z0-9]{0,5}[A-Z]\d{1,4}(?:-[A-Z0-9]+)?(?=\b|[:\s),;./])')

_PDF_ADDR_SCAN_RE = re.compile(
    r'(?<![A-Za-z0-9_])(?:'
    r'%?DB\s*\d+\s*[\.\s]+DB[XWDB]\s*\d+(?:\.[0-7])?'
    r'|%?P?[IQEAiqeaMm][BWD]\s*\d{1,4}'
    r'|%?[IQEAiqeaMm]\s*\d{1,4}\.[0-7]'
    r')(?![A-Za-z0-9_])',
    re.IGNORECASE,
)
_PDF_PARAM_SCAN_RE = re.compile(
    r'(?<![A-Za-z0-9_])([pPrR]0*\d{2,5}(?:\[\d+\]|\.\d+)?)(?![A-Za-z0-9_])'
)
_SMART_TAG_RE = re.compile(
    r'SmartTags\s*\(\s*"([^"\r\n]{1,160})"\s*\)',
    re.IGNORECASE,
)
_AWL_READ_OPS = frozenset({'A', 'AN', 'O', 'ON', 'X', 'XN', 'L', 'U', 'UN', 'FP', 'FN', 'FR', 'LC'})
_AWL_WRITE_OPS = frozenset({'=', 'S', 'R', 'T', 'SD', 'SE', 'SS', 'SF', 'SP', 'CU', 'CD'})
_AWL_QUOTED_REF_RE = re.compile(r'"([^"\r\n]{1,128})"(?:\.([A-Za-z0-9_.]+))?')
_AWL_ABS_ADDR_RE = re.compile(
    r'(?<![A-Za-z0-9_#])('
    r'DB\s*\d+\s*\.\s*DB[XWDB]\s*\d+(?:\.[0-7])?'
    r'|P?[IQEAiqeaMm][BWD]\s*\d{1,4}'
    r'|[IQEAiqeaMm]\s*\d{1,4}\.[0-7]'
    r')(?![A-Za-z0-9_])',
    re.IGNORECASE,
)
_AWL_CALL_RE = re.compile(r'^\s*CALL\s+(?:"([^"\r\n]+)"|((?:S?FB|S?FC)\s*\d+))', re.IGNORECASE)
_AWL_PARAM_BIND_RE = re.compile(
    r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:=\s*(.+?)(?:,|\)\s*;?|;)?\s*$'
)
_DB_STRUCT_OPEN_RE = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*STRUCT\b', re.IGNORECASE)
_DB_FIELD_LINE_RE = re.compile(
    r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*("?[^;:=//\r\n]+?"?)\s*(?::=.*?)?;'
)
_DRIVE_WORD_HINT_RE = re.compile(
    r'\b(?:PZD\d*|STW\d*|ZSW\d*|CW_?\d{1,2}|SW_?\d{1,2}|Command\s*Word|Status\s*Word|'
    r'Control\s*Word|Word\s*comandi|WriteToCU\d*|ReadFromCU\d*|WriteToDrive|ReadFromDrive|'
    r'PZD_WRITE|PZD_READ|SFC14|SFC15|DPRD_DAT|DPWR_DAT|Sinamics)\b',
    re.IGNORECASE,
)
# Curated high-signal SINAMICS parameters kept from large DRIVE_PARAMS.csv files
# (plus every parameter referenced by BICO_LINKS.csv or PLC DB comments).
_RELEVANT_DRIVE_BASE_NUMS = frozenset({
    52, 53, 54, 55, 63, 68, 70, 72,
    304, 305, 307, 308, 310, 311,
    481, 640,
    738, 739, 740, 741, 742, 743, 744, 745, 746, 747, 748,
    840, 844, 845, 848, 849, 852, 854, 864,
    922, 1070, 1071, 1075, 1080, 1082, 1120, 1121, 1135,
    2000, 2001, 2002, 2003,
    2050, 2051, 2080, 2081, 2082, 2083, 2088, 2089, 2090, 2091, 2092, 2093, 2099,
    2103, 2104, 2131, 2132,
})
_UNCONNECTED_BICO_VALUES = frozenset({'4294967295', 'r65535:65535', '65535:65535', '0'})


def normalize_siemens_addr(raw: str | None) -> str:
    """Normalize Siemens IEC/German I/O, M, or DB addresses."""
    if not raw:
        return ''
    text = str(raw).strip()
    if not text:
        return ''

    m = _BIT_IO_RE.match(text)
    if m:
        area = {'E': 'I', 'A': 'Q'}.get(m.group(1).upper(), m.group(1).upper())
        return f'{area}{int(m.group(2))}.{m.group(3)}'

    m = _WORD_IO_RE.match(text)
    if m:
        periph = 'P' if m.group(1) else ''
        area = {'E': 'I', 'A': 'Q'}.get(m.group(2).upper(), m.group(2).upper())
        size = 'D' if m.group(3).upper() == 'L' else m.group(3).upper()
        return f'{periph}{area}{size}{int(m.group(4))}'

    m = _DB_ADDR_RE.match(text)
    if m:
        dbn = int(m.group(1))
        kind = m.group(2).upper()
        byte_off = int(m.group(3))
        bit = m.group(4)
        if kind == 'X' and bit is not None:
            return f'DB{dbn}.DBX{byte_off}.{bit}'
        return f'DB{dbn}.DB{kind}{byte_off}'

    m = _DB_NUM_ONLY_RE.match(text)
    if m:
        return f'DB{int(m.group(1))}'

    return ''


def normalize_drive_param(raw: str | None) -> str:
    """Normalize SINAMICS parameter syntax (e.g. ``p0840`` -> ``p840``, ``r2090.0`` -> ``r2090.0``)."""
    if not raw:
        return ''
    m = _DRIVE_PARAM_RE.match(str(raw).strip())
    if not m:
        return ''
    prefix = m.group(1).lower()
    num = int(m.group(2))
    idx = m.group(3)
    bit = m.group(4)
    if idx is not None:
        return f'{prefix}{num}[{int(idx)}]'
    if bit is not None:
        return f'{prefix}{num}.{int(bit)}'
    return f'{prefix}{num}'


def drive_param_base(raw: str | None) -> str:
    """Return base parameter number without index/bit (e.g. ``r2090.0`` -> ``r2090``)."""
    norm = normalize_drive_param(raw)
    if not norm:
        return ''
    return re.split(r'[\.\[]', norm, maxsplit=1)[0]


def _drive_param_num(raw: str | None) -> int | None:
    base = drive_param_base(raw)
    if len(base) >= 2 and base[1:].isdigit():
        return int(base[1:])
    return None


def addr_variants(raw: str | None) -> set[str]:
    """Return canonical IEC + German equivalents for a Siemens logical address."""
    norm = normalize_siemens_addr(raw)
    if not norm:
        return set()
    variants = {norm}
    if norm.startswith('I') and '.' in norm:
        variants.add('E' + norm[1:])
    elif norm.startswith('Q') and '.' in norm:
        variants.add('A' + norm[1:])
    elif norm.startswith('PI'):
        variants.add('PE' + norm[2:])
        variants.add('I' + norm[2:])
        variants.add('E' + norm[2:])
    elif norm.startswith('PQ'):
        variants.add('PA' + norm[2:])
        variants.add('Q' + norm[2:])
        variants.add('A' + norm[2:])
    elif norm.startswith(('IB', 'IW', 'ID')):
        variants.add('E' + norm[1:])
        variants.add('P' + norm)
    elif norm.startswith(('QB', 'QW', 'QD')):
        variants.add('A' + norm[1:])
        variants.add('P' + norm)
    return variants


def _io_area_and_byte(addr: str) -> tuple[str, int] | None:
    norm = normalize_siemens_addr(addr)
    m = re.match(r'^P?([IQ])(?:[BWD])?(\d+)(?:\.[0-7])?$', norm)
    if not m:
        return None
    return m.group(1), int(m.group(2))


def _addr_group_and_sort(addr: str, fallback_group: str = 'HMI', label: str = '') -> tuple[str, str, tuple[Any, ...]]:
    """Classify an address into a deterministic engineering tree group, subgroup, and numeric sort key."""
    norm = normalize_siemens_addr(addr)
    if norm:
        m_bit = re.match(r'^([IQM])(\d+)\.(\d+)$', norm)
        if m_bit:
            area, b, bit = m_bit.group(1), int(m_bit.group(2)), int(m_bit.group(3))
            grp = {'I': 'INPUTS', 'Q': 'OUTPUTS', 'M': 'MEMORY'}[area]
            return grp, '', (0, b, bit, label.casefold())
        m_w = re.match(r'^(P)?([IQM])([BWD])(\d+)$', norm)
        if m_w:
            periph, area, sz, b = bool(m_w.group(1)), m_w.group(2), m_w.group(3), int(m_w.group(4))
            grp = {'I': 'INPUTS', 'Q': 'OUTPUTS', 'M': 'MEMORY'}[area]
            sz_ord = {'B': 1, 'W': 2, 'D': 3}.get(sz, 9)
            return grp, '', (1 if periph else 0, b, 10 + sz_ord, label.casefold())
        m_db = re.match(r'^DB(\d+)(?:\.DB([XWDB])(\d+)(?:\.(\d+))?)?$', norm)
        if m_db:
            dbn = int(m_db.group(1))
            off = int(m_db.group(3)) if m_db.group(3) else -1
            bit = int(m_db.group(4)) if m_db.group(4) else -1
            return 'DB', f'DB{dbn}', (dbn, off, bit, label.casefold())
    p_num = _drive_param_num(addr)
    if p_num is not None:
        return 'DRIVE', '', (p_num, addr.casefold(), label.casefold())
    return fallback_group, '', (0, label.casefold())


def _natural_key(value: str) -> list[Any]:
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r'(\d+)', str(value or ''))]


def _short_snippet(text: str, needle: str = '', max_len: int = 160) -> str:
    clean = str(text or '')
    if needle:
        low_n = needle.casefold()
        for line in clean.splitlines():
            if low_n in line.casefold():
                s = re.sub(r'\s+', ' ', line).strip()
                if s:
                    return s[:max_len] + ('…' if len(s) > max_len else '')
    s = re.sub(r'\s+', ' ', clean).strip()
    return s[:max_len] + ('…' if len(s) > max_len else '')


def _is_recovery_or_monolith_awl(member: str) -> bool:
    """Exclude recovery_phase2 duplicates, GENERATED_* copies, PROBE_* and ALL_BLOCKS.awl."""
    norm = str(member or '').replace('\\', '/')
    low = norm.casefold()
    if '/recovery_phase2/' in low or low.startswith('recovery_phase2/'):
        return True
    name_up = Path(norm).name.upper()
    return name_up.startswith(('GENERATED_', 'PROBE_', 'ALL_BLOCKS'))


def _parse_classic_awl_refs(
    text: str,
    block_name: str,
    sym_to_addr: dict[str, str],
    db_field_to_addr: dict[tuple[str, str], str],
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """Parse STEP 7 Classic AWL/STL for operand reads/writes with exact line_no, calls, and SFC14/15 drive exchange."""
    refs: list[dict[str, Any]] = []
    calls: list[str] = []
    sfc_links: list[dict[str, Any]] = []
    network = 0
    in_body = False
    active_sfc: str | None = None

    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.split('//', 1)[0].strip()
        if not line:
            continue
        upper = line.upper()
        if upper == 'BEGIN':
            in_body = True
            active_sfc = None
            continue
        if upper.startswith('END_'):
            in_body = False
            active_sfc = None
            continue
        if upper == 'NETWORK':
            network += 1
            in_body = True
            active_sfc = None
            continue
        if not in_body or upper.startswith('TITLE'):
            continue

        m_call = _AWL_CALL_RE.match(line)
        if m_call:
            callee = (m_call.group(1) or m_call.group(2) or '').strip()
            if callee:
                callee_clean = re.sub(r'\s+', '', callee) if not m_call.group(1) else callee
                calls.append(callee_clean)
                c_up = callee_clean.upper()
                if c_up in ('SFC14', 'SFC15', 'DPRD_DAT', 'DPWR_DAT'):
                    active_sfc = c_up
                else:
                    active_sfc = None
            continue

        m_bind = _AWL_PARAM_BIND_RE.match(line)
        if m_bind:
            param_name = m_bind.group(1)
            rhs = m_bind.group(2).strip().rstrip(',);').strip()
            access = 'W' if re.search(r'(?:out|lamp|coil|fault|latched|done|busy|err|status|result)$', param_name, re.I) else 'R'
            if active_sfc and param_name.upper() == 'RECORD':
                access = 'W' if active_sfc in ('SFC14', 'DPRD_DAT') else 'R'
                m_ptr = re.search(r'P#DB(\d+)\.DBX(\d+)\.(\d+)', rhs, re.I)
                if m_ptr:
                    sfc_links.append(dict(
                        sfc=active_sfc,
                        db_num=int(m_ptr.group(1)),
                        record=rhs,
                        line_no=line_no,
                        network=network,
                        snippet=line[:160],
                    ))
                else:
                    for m_q in _AWL_QUOTED_REF_RE.finditer(rhs):
                        sfc_links.append(dict(
                            sfc=active_sfc,
                            db_symbol=m_q.group(1).strip(),
                            field=(m_q.group(2) or '').strip(),
                            record=rhs,
                            line_no=line_no,
                            network=network,
                            snippet=line[:160],
                        ))
            for m_q in _AWL_QUOTED_REF_RE.finditer(rhs):
                sym = m_q.group(1).strip()
                fld = (m_q.group(2) or '').strip()
                full_sym = f'{sym}.{fld}' if fld else sym
                resolved = (
                    db_field_to_addr.get((sym.casefold(), fld.casefold()), '')
                    if fld
                    else sym_to_addr.get(sym.casefold(), '')
                )
                refs.append(dict(
                    network=network, line_no=line_no, symbol=full_sym, base_symbol=sym,
                    address=resolved, access=access, snippet=line[:160],
                ))
            for m_a in _AWL_ABS_ADDR_RE.finditer(rhs):
                norm = normalize_siemens_addr(m_a.group(1))
                if norm:
                    refs.append(dict(
                        network=network, line_no=line_no, symbol='', base_symbol='',
                        address=norm, access=access, snippet=line[:160],
                    ))
            if ')' in raw_line:
                active_sfc = None
            continue

        if line == '(':
            continue
        if line in (')', ');'):
            active_sfc = None
            continue
        active_sfc = None
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        op = parts[0].upper()
        arg = parts[1].rstrip(';').strip()
        if op in _AWL_WRITE_OPS:
            access = 'W'
        elif op in _AWL_READ_OPS:
            access = 'R'
        else:
            continue

        matched_any = False
        for m_q in _AWL_QUOTED_REF_RE.finditer(arg):
            matched_any = True
            sym = m_q.group(1).strip()
            fld = (m_q.group(2) or '').strip()
            full_sym = f'{sym}.{fld}' if fld else sym
            resolved = (
                db_field_to_addr.get((sym.casefold(), fld.casefold()), '')
                if fld
                else sym_to_addr.get(sym.casefold(), '')
            )
            refs.append(dict(
                network=network, line_no=line_no, symbol=full_sym, base_symbol=sym,
                address=resolved, access=access, snippet=line[:160],
            ))
        if not matched_any:
            for m_a in _AWL_ABS_ADDR_RE.finditer(arg):
                norm = normalize_siemens_addr(m_a.group(1))
                if norm:
                    refs.append(dict(
                        network=network, line_no=line_no, symbol='', base_symbol='',
                        address=norm, access=access, snippet=line[:160],
                    ))
    return refs, list(dict.fromkeys(calls)), sfc_links


def _parse_classic_db_fields(text: str, db_number: int) -> list[dict[str, Any]]:
    """Extract Classic DB fields (including nested STRUCTs), exact line_no, and drive param hints."""
    fields: list[dict[str, Any]] = []
    struct_depth = 0
    struct_path: list[str] = []
    byte_off = 0
    bit_off = 0
    offset_known = True

    def _align_even() -> None:
        nonlocal byte_off, bit_off
        if bit_off > 0:
            byte_off += 1
            bit_off = 0
        if byte_off % 2:
            byte_off += 1

    for line_no, raw_line in enumerate(text.splitlines(), 1):
        code_part, _, comment_part = raw_line.partition('//')
        stripped = code_part.strip()
        upper = stripped.upper()
        comment = comment_part.strip()

        if upper == 'BEGIN':
            break
        if upper == 'STRUCT' and struct_depth == 0:
            struct_depth = 1
            continue
        if struct_depth == 0:
            continue
        if upper.startswith('END_STRUCT'):
            _align_even()
            struct_depth -= 1
            if struct_path:
                struct_path.pop()
            continue

        m_sub = _DB_STRUCT_OPEN_RE.match(code_part)
        if m_sub:
            _align_even()
            struct_depth += 1
            struct_path.append(m_sub.group(1).strip())
            continue

        m_fld = _DB_FIELD_LINE_RE.match(code_part)
        if not m_fld:
            continue
        fname = m_fld.group(1).strip()
        dtype = re.sub(r'\s+', ' ', m_fld.group(2)).strip()
        full_field = '.'.join([*struct_path, fname]) if struct_path else fname

        # Detect explicit SINAMICS parameters (e.g. r2090.0, p738, p2080.8, p2051.1, r481, p2103.0) in comments.
        drive_params: list[str] = []
        if comment:
            for mp in _PDF_PARAM_SCAN_RE.finditer(comment):
                np = normalize_drive_param(mp.group(1))
                pnum = _drive_param_num(np)
                if np and pnum is not None and pnum >= 10:
                    drive_params.append(np)
        drive_params = list(dict.fromkeys(drive_params))
        is_drive_word = bool(
            drive_params
            or _DRIVE_WORD_HINT_RE.search(f'{full_field} {dtype} {comment}')
        )

        # Handle named offset fields (e.g. `DBW6 : INT`, `DBX280 : BOOL`) as well as sequential offsets.
        sz = ai_pack._s7_elementary_size(dtype)
        addr = ''
        if sz is not None and offset_known:
            byte_size, align, prefix = sz
            if byte_size == 0:
                addr = f'DB{db_number}.DBX{byte_off}.{bit_off}'
                bit_off += 1
                if bit_off >= 8:
                    bit_off = 0
                    byte_off += 1
            else:
                if bit_off > 0:
                    byte_off += 1
                    bit_off = 0
                if align > 1 and byte_off % align:
                    byte_off += align - (byte_off % align)
                addr = f'DB{db_number}.{prefix}{byte_off}'
                byte_off += byte_size
        else:
            # UDT / nested FB type inside DB — size unknown; still keep field if drive/PZD word!
            offset_known = False
            m_named_off = re.fullmatch(r'DB([BWXD])(\d+)', fname, re.I)
            if m_named_off:
                addr = f'DB{db_number}.DB{m_named_off.group(1).upper()}{int(m_named_off.group(2))}'
            elif is_drive_word:
                addr = f'DB{db_number}'

        if not addr and not is_drive_word:
            continue
        fields.append(dict(
            name=full_field,
            short_name=fname,
            data_type=dtype,
            address=addr,
            comment=comment,
            line_no=line_no,
            drive_params=drive_params,
            is_drive_word=is_drive_word,
        ))
    return fields
