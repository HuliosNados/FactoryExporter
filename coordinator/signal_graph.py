"""Source-scoped signal graph, indexed lookups and evidence for RAW/PDF jumps."""
from __future__ import annotations

from collections import defaultdict
import csv
import io
from ipaddress import IPv4Address
import json
from pathlib import Path
import re
from typing import Any
import xml.etree.ElementTree as ET

from . import ai_pack
from .signal_parsing import (
    _DRIVE_WORD_HINT_RE, _EPLAN_RE, _PDF_ADDR_SCAN_RE, _PDF_PARAM_SCAN_RE,
    _RELEVANT_DRIVE_BASE_NUMS, _SMART_TAG_RE, _UNCONNECTED_BICO_VALUES,
    _addr_group_and_sort, _drive_param_num, _io_area_and_byte,
    _is_recovery_or_monolith_awl, _natural_key, _parse_classic_awl_refs,
    _parse_classic_db_fields, _short_snippet, addr_variants, drive_param_base,
    normalize_drive_param, normalize_siemens_addr,
)
from .winccflex_catalog import winccflex_index_artifact


TRACE_SCHEMA = 'factory-signal-trace-v1'
TRACE_CACHE_VERSION = 9

# These are the owner IDs in the audited Classic RAW directory contract.
_CLASSIC_PROGRAM_PATH = re.compile(
    r'source/controllers/(c4_[0-9a-f]{24}|unresolved_p4_[0-9a-f]{24})/'
    r'programs/(p4_[0-9a-f]{24})/(?:blocks/[^/]+|symbol_table\.asc)', re.IGNORECASE)

STAGES: tuple[tuple[str, str], ...] = (
    ('PDF', 'Схема PDF'),
    ('HARDWARE', 'Аппаратура и I/O'),
    ('SYMBOL', 'Символы и теги ПЛК'),
    ('LOGIC', 'Логика ПЛК'),
    ('HMI', 'HMI (теги, экраны, аварии, скрипты)'),
    ('DRIVE', 'Приводы (STARTER / BICO)'),
)
STAGE_ORDER: dict[str, int] = {code: idx for idx, (code, _) in enumerate(STAGES)}
STAGE_LABELS: dict[str, str] = dict(STAGES)

SIGNAL_GROUPS: tuple[tuple[str, str], ...] = (
    ('INPUTS', 'Входы ПЛК (I / PI)'),
    ('OUTPUTS', 'Выходы ПЛК (Q / PQ)'),
    ('DB', 'Блоки данных (DB)'),
    ('MEMORY', 'Меркеры (M)'),
    ('DRIVE', 'Приводы (STW / ZSW / PZD / BICO)'),
    ('HMI', 'HMI (теги / экраны / скрипты)'),
    ('PDF', 'Схемы PDF (EPLAN)'),
)
SIGNAL_GROUP_ORDER: dict[str, int] = {code: idx for idx, (code, _) in enumerate(SIGNAL_GROUPS)}
SIGNAL_GROUP_LABELS: dict[str, str] = dict(SIGNAL_GROUPS)

class SignalGraph:
    """In-memory, read-only cross-system signal index for one System Pack, Project Pack, or snapshot."""

    def __init__(self, *, scope_label: str = '', source_mode: str = 'catalog', index_id: str | None = None):
        self.scope_label = scope_label
        self.source_mode = source_mode
        self.index_id = index_id

        self.projects: dict[str, dict[str, Any]] = {}
        self.coverage_notes: list[str] = []
        self.pdf_coverage = []

        self.pdf_pages: list[dict[str, Any]] = []
        self.hw_modules: list[dict[str, Any]] = []
        self.plc_symbols: list[dict[str, Any]] = []
        self.plc_blocks: list[dict[str, Any]] = []
        self.hmi_tags: list[dict[str, Any]] = []
        self.hmi_screens: list[dict[str, Any]] = []
        self.hmi_alarms: list[dict[str, Any]] = []
        self.hmi_scripts: list[dict[str, Any]] = []
        self.drives: list[dict[str, Any]] = []
        self.sfc_drive_links: list[dict[str, Any]] = []

        self._pending_classic_awl: list[dict[str, Any]] = []
        self._pending_classic_xref: list[dict[str, Any]] = []
        self._db_name_to_num: dict[str, int] = {}
        self._db_num_to_name: dict[int, str] = {}
        self._db_field_to_addr: dict[tuple[str, str], str] = {}
        self._finalized = False
        self._parts: dict[str, SignalGraph] = {}
        self._connections = defaultdict(set)
        self._cpu_addresses = defaultdict(set)
        self._classic_names = {}
        self._db_sources = []
        self._split_done = False
        self._library_wide = False

        # Lookup indexes built by finalize().
        self._addr_to_symbols: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._name_to_symbols: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._param_to_plc_symbols: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._param_base_to_plc_symbols: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._addr_to_hmi_tags: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._name_to_hmi_tags: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._hmi_tag_to_screens: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._hmi_tag_to_alarms: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._hmi_tag_to_scripts: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._screen_by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._script_by_name: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._addr_to_blocks: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._sym_to_blocks: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._block_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._sfc_by_db_num: dict[int, list[dict[str, Any]]] = defaultdict(list)
        self._sfc_by_sym: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._addr_to_pdf: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._param_to_pdf: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._eplan_to_pdf: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._param_to_drives: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._param_base_to_drives: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._drive_do_tokens: list[tuple[str, str, dict[str, Any]]] = []
        self._cached_catalog: list[dict[str, Any]] | None = None
        self._search_text = None

    def register_project(self, pid: str, display_name: str, environment: str, version_id: str = '') -> None:
        self.projects[pid] = dict(
            project_pack_id=pid,
            display_name=display_name,
            environment=environment,
            version_id=version_id,
        )

    def add_pdf_page(
        self,
        *,
        document_id: str,
        revision_id: str,
        display_name: str,
        page_index: int,
        text: str,
        raw_sha256: str,
        project_pack_id: str | None = None,
        system_id: str | None = None,
    ) -> None:
        cleaned = ai_pack._clean_pdf_text(text)
        addrs: set[str] = set()
        address_text: dict[str, str] = {}
        for match in _PDF_ADDR_SCAN_RE.finditer(text):
            literal = match.group(0)
            norm = normalize_siemens_addr(literal)
            if norm:
                addrs.add(norm)
                for variant in addr_variants(norm):
                    address_text.setdefault(variant, literal)
        params: set[str] = set()
        for m in _PDF_PARAM_SCAN_RE.finditer(cleaned):
            np = normalize_drive_param(m.group(1))
            if np:
                params.add(np)
                base = drive_param_base(np)
                if base:
                    params.add(base)
        eplans = {m.group(0).upper() for m in _EPLAN_RE.finditer(cleaned)}
        self.pdf_pages.append(dict(
            document_id=document_id,
            revision_id=revision_id,
            display_name=display_name,
            page_index=int(page_index),
            page_number=int(page_index) + 1,
            text=cleaned,
            raw_sha256=raw_sha256,
            project_pack_id=project_pack_id,
            system_id=system_id,
            addresses=sorted(addrs),
            address_text=address_text,
            params=sorted(params),
            eplans=sorted(eplans),
        ))

    def ingest_member(
        self,
        *,
        project_pack_id: str,
        version_id: str,
        environment: str,
        member: str,
        text: str,
        raw_sha256: str,
        object_id: str = '',
        controller: str = '',
        relative_member: str = '',
    ) -> None:
        """Ingest one verified RAW text member (CSV/JSON/XML/AML/AWL/VBS) into the graph."""
        norm_member = str(member or '').replace('\\', '/')
        fname = Path(norm_member).name
        fname_upper = fname.upper()
        suffix = Path(norm_member).suffix.lower()
        proj_name = (self.projects.get(project_pack_id) or {}).get('display_name') or project_pack_id
        unassigned_program = ''
        owner_path = relative_member.replace('\\', '/') if relative_member else norm_member
        if environment == 'STEP7_CLASSIC' and (program_path := _CLASSIC_PROGRAM_PATH.fullmatch(owner_path)):
            owner, program = (part.lower() for part in program_path.groups())
            if owner == 'unresolved_' + program:
                unassigned_program = owner
            elif owner.startswith('c4_'):
                controller = owner

        base_meta = dict(
            project_pack_id=project_pack_id,
            version_id=version_id,
            project_name=proj_name,
            environment=environment,
            member=member,
            raw_sha256=raw_sha256,
            object_id=object_id or norm_member,
            controller=controller,
            unassigned_program=unassigned_program,
        )

        # --- WinCC flexible 2008 ---
        flex_match = winccflex_index_artifact({'provenance': {'member': norm_member}, 'object_id': norm_member})
        flex_art = flex_match[1] if flex_match else None
        if environment == 'WINCC_FLEXIBLE' or flex_art is not None:
            parts = norm_member.split('/')
            panel = parts[parts.index('panels') + 1] if 'panels' in parts and parts.index('panels') + 1 < len(parts) else ''
            if flex_art == 'Tags' and suffix == '.csv':
                for row_idx, r in enumerate(csv.DictReader(io.StringIO(text.lstrip('\ufeff'), newline='')), 2):
                    short_name = (r.get('ObjName') or '').strip()
                    if not short_name:
                        continue
                    full_name = f'{panel}/{short_name}' if panel else short_name
                    raw_addr = (r.get('NormalizedAddress') or r.get('Address') or '').strip()
                    resolved = (r.get('NormalizedAddress') or r.get('NsAddr') or raw_addr).strip()
                    norm_addr = normalize_siemens_addr(resolved) or normalize_siemens_addr(raw_addr)
                    resolution = (r.get('Resolution') or '').strip()
                    if (
                        resolution == 'unresolved'
                        and not r.get('ConnectionId')
                        and not r.get('connectionName')
                        and not raw_addr
                        and not (r.get('FullNsName') or '').strip()
                    ):
                        resolution = 'internal'
                    try:
                        events = ai_pack._flex_events(json.loads(r.get('Events') or '[]'))
                    except (ValueError, TypeError):
                        events = []
                    self.hmi_tags.append(dict(
                        **base_meta,
                        name=full_name,
                        short_name=short_name,
                        address=raw_addr,
                        normalized_addr=norm_addr,
                        data_type=(r.get('dataType') or '').strip(),
                        connection=(r.get('connectionName') or '').strip(),
                        symbol=(r.get('FullNsName') or '').strip(),
                        resolution=resolution,
                        events=events,
                        tag_table=(r.get('Folder') or panel or '').strip(),
                        line_no=row_idx,
                    ))
                return
            if flex_art == 'Screens' and suffix == '.json':
                try:
                    scr = ai_pack._flex_screen(json.loads(text), panel)
                except (ValueError, TypeError, KeyError):
                    return
                items_refs = []
                for item in (scr.get('controls') or scr.get('items') or ()):
                    tags_used = list(item.get('tags') or ())
                    evs = list(item.get('events') or ())
                    for ev in evs:
                        for m_arg in re.finditer(r'\(([^()]+)\)', str(ev)):
                            for tok in re.split(r'[,;\s]+', m_arg.group(1)):
                                tok_c = tok.strip('"\' ')
                                if tok_c and not tok_c.isdigit():
                                    tags_used.append(tok_c)
                    items_refs.append(dict(
                        name=item.get('name') or item.get('label') or item.get('kind') or item.get('type') or '',
                        item_type=item.get('kind') or item.get('type') or '',
                        tags=list(dict.fromkeys(tags_used)),
                        events=evs,
                        text=item.get('text') or item.get('label') or '',
                    ))
                self.hmi_screens.append(dict(
                    **base_meta,
                    name=scr.get('name') or fname,
                    items=items_refs,
                    all_tags=list(dict.fromkeys(
                        list(scr.get('tags') or ()) + [t for it in items_refs for t in it['tags']]
                    )),
                ))
                return
            if flex_art in ('DiscreteAlarms', 'AnalogAlarms') and suffix == '.csv':
                for row_idx, r in enumerate(csv.DictReader(io.StringIO(text.lstrip('\ufeff'), newline='')), 2):
                    trig = (r.get('TriggerTag') or '').strip()
                    num = (r.get('MessageNumber') or '').strip()
                    msg = ai_pack._flex_text(r.get('Texts'))
                    name = (r.get('ObjName') or (f'Alarm {num}' if num else 'Alarm')).strip()
                    self.hmi_alarms.append(dict(
                        **base_meta,
                        name=name,
                        number=num,
                        trigger_tag=trig,
                        trigger_bit=(r.get('TriggerBitNumber') or '').strip(),
                        ack_read=(r.get('AcknowledgementReadTag') or '').strip(),
                        ack_write=(r.get('AcknowledgementWriteTag') or '').strip(),
                        text=msg,
                        line_no=row_idx,
                    ))
                return
            if flex_art == 'VBScripts' and suffix == '.vbs':
                smart_tags = list(dict.fromkeys(m.group(1).strip() for m in _SMART_TAG_RE.finditer(text)))
                clean_stem = re.sub(r'_[0-9a-f]{32}$', '', Path(norm_member).stem, flags=re.I)
                self.hmi_scripts.append(dict(
                    **base_meta,
                    name=f'{panel}/{clean_stem}' if panel else clean_stem,
                    code=text,
                    smart_tags=smart_tags,
                ))
                return
            return

        # --- Siemens STARTER (SINAMICS) ---
        if environment == 'STARTER' or fname_upper in ('STARTER_SUMMARY.JSON', 'BICO_LINKS.CSV', 'DRIVE_PARAMS.CSV', 'TOPOLOGY.JSON'):
            if fname_upper == 'STARTER_SUMMARY.JSON':
                parsed = ai_pack.parse_starter_summary_json(text)
                if parsed:
                    bucket = self._ensure_drive_bucket(base_meta)
                    bucket['summary'] = parsed
                    bucket['summary_member'] = dict(base_meta)
                return
            if fname_upper == 'BICO_LINKS.CSV':
                links = [
                    b for b in ai_pack.parse_starter_bico_csv(text)
                    if str(b.get('target') or '').strip() not in _UNCONNECTED_BICO_VALUES
                    and str(b.get('decoded') or '').strip() not in _UNCONNECTED_BICO_VALUES
                    and str(b.get('raw_xml') or '').strip() not in _UNCONNECTED_BICO_VALUES
                ]
                bucket = self._ensure_drive_bucket(base_meta)
                bucket['bico_links'].extend(links)
                bucket['bico_member'] = dict(base_meta)
                return
            if fname_upper == 'DRIVE_PARAMS.CSV':
                # Fast pre-filter: only keep high-signal control/status/PZD/motor params (cuts 101k rows -> ~1k!).
                bucket = self._ensure_drive_bucket(base_meta)
                rows_list: list[dict[str, Any]] = []
                for row_idx, r in enumerate(csv.DictReader(io.StringIO(text.lstrip('\ufeff'), newline='')), 2):
                    param = (r.get('Parameter') or r.get('Param') or '').strip()
                    pnum = _drive_param_num(param)
                    if pnum is None or pnum not in _RELEVANT_DRIVE_BASE_NUMS:
                        continue
                    name_d, unit_d = ai_pack.enrich_param_description(
                        param, (r.get('Name') or r.get('Description') or '').strip(), (r.get('Unit') or '').strip(),
                    )
                    rows_list.append(dict(
                        device=(r.get('Device') or '').strip(),
                        do=(r.get('DriveObject') or r.get('DO') or '').strip(),
                        param=param,
                        value=(r.get('DisplayValue') or r.get('Value') or r.get('RawXmlValue') or '').strip(),
                        unit=unit_d,
                        description=name_d,
                        line_no=row_idx,
                    ))
                bucket['param_rows'].extend(rows_list)
                bucket['params_member'] = dict(base_meta)
                return
            if fname_upper == 'TOPOLOGY.JSON':
                topo = ai_pack.parse_starter_topology_json(text)
                bucket = self._ensure_drive_bucket(base_meta)
                bucket['topology'].extend(topo)
                bucket['topology_member'] = dict(base_meta)
                return
            return

        # --- STEP 7 Classic ---
        if environment == 'STEP7_CLASSIC' and fname_upper == 'STEP7_PROGRAM_INSTANCES.CSV':
            for key, info in ai_pack.parse_classic_program_instances_csv(text).items():
                if key == info['controller_id']:
                    self._classic_names[project_pack_id, version_id, key] = info['controller']
            return
        program_symbols = fname_upper == 'SYMBOL_TABLE.ASC' and bool(controller or unassigned_program)
        if fname_upper == 'SYMBOLS.CSV' or program_symbols:
            table = Path(norm_member).parent.name
            if program_symbols:
                rows = ((index, ai_pack.parse_classic_symbol_line(line))
                        for index, line in enumerate(text.splitlines(), 1))
            else:
                rows = enumerate(ai_pack.parse_classic_symbols_csv(text, table), 2)
            for row_idx, row in rows:
                if row is None:
                    continue
                norm_addr = normalize_siemens_addr(row.get('address'))
                sym = (row.get('symbol') or '').strip()
                if not sym:
                    continue
                if norm_addr.startswith('DB') and '.' not in norm_addr:
                    num = int(norm_addr[2:])
                    self._db_sources.append((project_pack_id, version_id, controller, num, sym))
                    self._db_name_to_num[sym.casefold()] = num
                    self._db_num_to_name[num] = sym
                self.plc_symbols.append(dict(
                    **base_meta,
                    name=sym,
                    address=row.get('address') or '',
                    normalized_addr=norm_addr,
                    data_type=row.get('type') or '',
                    comment=row.get('comment') or '',
                    table=table,
                    line_no=row_idx,
                    drive_params=[],
                    is_drive_word=bool(_DRIVE_WORD_HINT_RE.search(f"{sym} {row.get('comment', '')}")),
                ))
            return

        if fname_upper == 'CROSS_REFERENCE_DERIVED.CSV' and suffix == '.csv':
            self._pending_classic_xref.append(dict(**base_meta, text=text))
            return

        if fname_upper == 'STEP7_HARDWARE_NETWORK.JSON' and suffix == '.json':
            hw = ai_pack.parse_classic_hardware_json(text)
            if hw:
                for st in hw.get('stations') or ():
                    st_name = st.get('name') or ''
                    for rack in st.get('racks') or ():
                        rack_name = rack.get('name') or ''
                        for mod in rack.get('modules') or ():
                            self.hw_modules.append(dict(
                                **base_meta,
                                station=st_name,
                                rack=rack_name,
                                slot=str(mod.get('slot') or ''),
                                name=mod.get('name') or '',
                                order_number=mod.get('order_number') or '',
                                io_ranges=[],
                                kind='HW_MODULE',
                            ))
                for net in hw.get('networks') or ():
                    for dev in net.get('devices') or ():
                        self.hw_modules.append(dict(
                            **base_meta,
                            station=net.get('name') or '',
                            rack='',
                            slot='',
                            name=dev.get('name') or '',
                            order_number=dev.get('order_number') or '',
                            io_ranges=[],
                            kind='NET_DEVICE',
                        ))
            return

        if suffix in ('.awl', '.stl', '.scl', '.db', '.udt'):
            if _is_recovery_or_monolith_awl(norm_member):
                return
            self._pending_classic_awl.append(dict(**base_meta, text=text, block_name=Path(norm_member).stem))
            return

        # --- TIA Portal AML Hardware ---
        if suffix == '.aml' or (suffix == '.xml' and '<CAEXFile' in text[:512]):
            hw = ai_pack.parse_hardware_aml(text)
            for dev in hw.get('devices') or ():
                dname = dev.get('name') or ''
                for mod in dev.get('modules') or ():
                    ranges = []
                    for rng in mod.get('io_ranges') or ():
                        area = str(rng.get('area') or '').upper()
                        start = rng.get('start')
                        end = rng.get('end')
                        if area in ('I', 'Q') and isinstance(start, int) and isinstance(end, int):
                            ranges.append([area, start, end])
                    self.hw_modules.append(dict(
                        **base_meta,
                        station=dname,
                        rack='',
                        slot=str(mod.get('slot') or ''),
                        name=mod.get('name') or dname,
                        order_number=mod.get('order_number') or '',
                        io_ranges=ranges,
                        kind='HW_MODULE',
                    ))
            return

        # --- TIA Portal Openness XML ---
        if environment == 'TIA_PORTAL' and fname_upper == 'OBJECTS.JSONL':
            self._read_cpu_addresses(project_pack_id, version_id, text)
            return
        if suffix == '.xml':
            m = ai_pack._SIEMENS_TYPE_RE.search(text[:8192])
            stype = m.group(1) if m else ''
            if stype == 'Hmi.Communication.Connection':
                self._read_connection(project_pack_id, version_id, controller, text)
            elif stype == 'SW.Tags.PlcTag':
                item = ai_pack.parse_plc_tag(text)
                if item and item.get('name'):
                    self.plc_symbols.append(dict(
                        **base_meta,
                        name=item['name'],
                        address=item.get('address') or '',
                        normalized_addr=normalize_siemens_addr(item.get('address')),
                        data_type=item.get('type') or '',
                        comment=item.get('comment') or '',
                        table='',
                        drive_params=[],
                        is_drive_word=bool(_DRIVE_WORD_HINT_RE.search(f"{item['name']} {item.get('comment', '')}")),
                    ))
            elif stype == 'SW.Tags.PlcTagTable':
                for item in ai_pack.parse_plc_tag_table(text):
                    if item.get('name'):
                        self.plc_symbols.append(dict(
                            **base_meta,
                            name=item['name'],
                            address=item.get('address') or '',
                            normalized_addr=normalize_siemens_addr(item.get('address')),
                            data_type=item.get('type') or '',
                            comment=item.get('comment') or '',
                            table=item.get('tag_table') or '',
                            drive_params=[],
                            is_drive_word=bool(_DRIVE_WORD_HINT_RE.search(f"{item['name']} {item.get('comment', '')}")),
                        ))
            elif stype in ('SW.Blocks.GlobalDB', 'SW.Blocks.InstanceDB'):
                db_item = ai_pack.parse_db_block(text)
                if db_item:
                    db_num = db_item.get('number')
                    db_name = db_item.get('name') or f'DB{db_num}'
                    if isinstance(db_num, int) or str(db_num).isdigit():
                        num_i = int(db_num)
                        self._db_sources.append((project_pack_id, version_id, controller, num_i, db_name))
                        self._db_name_to_num[db_name.casefold()] = num_i
                        self._db_num_to_name[num_i] = db_name
                        for fld in db_item.get('members') or ():
                            fname_f = fld.get('name') or ''
                            faddr = normalize_siemens_addr(fld.get('address'))
                            if fname_f and faddr:
                                self._db_field_to_addr[(db_name.casefold(), fname_f.casefold())] = faddr
                                self.plc_symbols.append(dict(
                                    **base_meta,
                                    name=f'{db_name}.{fname_f}',
                                    address=faddr,
                                    normalized_addr=faddr,
                                    data_type=fld.get('type') or '',
                                    comment=fld.get('comment') or '',
                                    table=f'DB{num_i} ({db_name})',
                                    drive_params=[],
                                    is_drive_word=bool(_DRIVE_WORD_HINT_RE.search(f"{db_name}.{fname_f} {fld.get('comment', '')}")),
                                ))
            elif stype in ('SW.Blocks.OB', 'SW.Blocks.FB', 'SW.Blocks.FC'):
                blk = ai_pack.parse_logic_block(text)
                if blk:
                    block_id = f"{blk.get('kind', '')}{blk.get('number', '')}"
                    refs = []
                    for nw in blk.get('networks') or ():
                        nw_no = nw.get('number') or 0
                        title = nw.get('title') or ''
                        for op in nw.get('writes') or ():
                            if op and not str(op).startswith('#'):
                                refs.append(dict(
                                    network=nw_no, line_no=0, symbol=str(op), base_symbol=str(op).split('.', 1)[0],
                                    address=normalize_siemens_addr(str(op)), access='W',
                                    snippet=title or f'NW{nw_no}: W {op}',
                                ))
                        for op in nw.get('reads') or ():
                            if op and not str(op).startswith('#'):
                                refs.append(dict(
                                    network=nw_no, line_no=0, symbol=str(op), base_symbol=str(op).split('.', 1)[0],
                                    address=normalize_siemens_addr(str(op)), access='R',
                                    snippet=title or f'NW{nw_no}: R {op}',
                                ))
                    self.plc_blocks.append(dict(
                        **base_meta,
                        block_id=block_id,
                        block_name=blk.get('name') or block_id,
                        kind=blk.get('kind') or 'BLOCK',
                        calls=list(blk.get('calls') or ()),
                        refs=refs,
                    ))
            elif stype == 'Hmi.Tag.Tag':
                item = ai_pack.parse_hmi_tag(text)
                if item and item.get('name'):
                    self._add_tia_hmi_tag(base_meta, item)
            elif stype == 'Hmi.Tag.TagTable':
                for item in ai_pack.parse_hmi_tag_table(text):
                    if item.get('name'):
                        self._add_tia_hmi_tag(base_meta, item)
            elif stype.startswith('Hmi.Screen.'):
                scr = ai_pack.parse_hmi_screen(text)
                if scr and scr.get('name'):
                    items_refs = []
                    all_tags = list(scr.get('tags') or ())
                    for it in scr.get('items') or ():
                        tags = list(it.get('tags') or ())
                        all_tags.extend(tags)
                        items_refs.append(dict(
                            name=it.get('name') or it.get('type') or '',
                            item_type=it.get('type') or '',
                            tags=tags,
                            events=list(it.get('events') or ()),
                            text=it.get('text') or '',
                        ))
                    self.hmi_screens.append(dict(
                        **base_meta,
                        name=scr['name'],
                        items=items_refs,
                        all_tags=list(dict.fromkeys(all_tags)),
                    ))
            elif stype == 'Hmi.RuntimeScripting.VBScript':
                sc = ai_pack.parse_hmi_vbscript(text)
                if sc and sc.get('name'):
                    code = sc.get('code') or ''
                    smart_tags = list(dict.fromkeys(m.group(1).strip() for m in _SMART_TAG_RE.finditer(code)))
                    self.hmi_scripts.append(dict(
                        **base_meta,
                        name=sc['name'],
                        code=code,
                        smart_tags=smart_tags,
                    ))
            elif stype.startswith('Hmi.Alarm.'):
                self._ingest_tia_alarm_xml(base_meta, text)

    def _read_connection(self, pid, version, panel, text):
        try:
            node = ET.fromstring(text).find('Hmi.Communication.Connection')
            if node is None or node.findtext('AttributeList/InterfaceType') != 'ETHERNET':
                return
            name = node.findtext('AttributeList/Name')
            values = {}
            for pair in node.iter('Hmi.Communication.NameValuePair'):
                key = pair.findtext('AttributeList/Name')
                if key in ('RemStAddress', 'Rack', 'Slot'):
                    if key in values:
                        return
                    values[key] = pair.findtext('AttributeList/Value')
            ip = str(IPv4Address(values['RemStAddress']))
            if name and panel and ip != '0.0.0.0':
                self._connections[pid, version, panel, name].add((ip, values.get('Rack'), values.get('Slot')))
        except (ET.ParseError, KeyError, ValueError):
            return

    def _read_cpu_addresses(self, pid, version, text):
        # A station may contain other network nodes. Only take interfaces
        # under the same CPU item as the exported PLC software.
        try:
            cpus = {}
            nodes = []
            software = defaultdict(set)
            for line in text.splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                path = row.get('native_path') or ''
                attrs = row.get('attributes') or {}
                if attrs.get('Classification') == 'CPU':
                    cpus[path] = str(attrs.get('PositionNumber', ''))
                native_type = row.get('native_type') or ''
                if native_type == 'Siemens.Engineering.HW.Node':
                    interface = path.partition('/Service:NetworkInterface/')[0]
                    nodes.append((interface.rpartition('/DeviceItems[')[0], attrs.get('Address')))
                elif native_type.startswith('Siemens.Engineering.SW.'):
                    parent, marker, _ = path.partition('/SoftwareContainerOwner/ProgramInstance/')
                    owner = row.get('controller_or_hmi_id') or row.get('program_instance_id')
                    if marker and owner:
                        software[parent].add(' / '.join(filter(None, (row.get('station_id'), owner))))
            for parent, ip in nodes:
                if parent in cpus and isinstance(ip, str) and '.' in ip:
                    for key in software[parent]:
                        self._cpu_addresses[pid, version, key].add((ip, cpus[parent]))
        except (ValueError, AttributeError):
            return

    def _add_tia_hmi_tag(self, base_meta: dict[str, Any], item: dict[str, Any]) -> None:
        raw_addr = (item.get('address') or '').strip()
        plc_tag = (item.get('plc_tag') or item.get('symbol') or '').strip()
        norm_addr = normalize_siemens_addr(raw_addr)
        self.hmi_tags.append(dict(
            **base_meta,
            name=item['name'],
            short_name=item['name'],
            address=raw_addr,
            normalized_addr=norm_addr,
            data_type=(item.get('data_type') or '').strip(),
            connection=(item.get('connection') or '').strip(),
            symbol=plc_tag,
            resolution='symbolic' if plc_tag else ('absolute' if norm_addr else 'internal'),
            events=list(item.get('events') or ()),
            tag_table=(item.get('tag_table') or '').strip(),
        ))

    def _ingest_tia_alarm_xml(self, base_meta: dict[str, Any], text: str) -> None:
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return
        for elem in root.iter():
            tag = ai_pack._local(elem.tag)
            if tag not in ('Hmi.Alarm.DiscreteAlarm', 'Hmi.Alarm.AnalogAlarm'):
                continue
            attrs = ai_pack._attr_map(elem)
            links = ai_pack._link_map(elem)
            name = attrs.get('Name') or f"Alarm {attrs.get('ID') or attrs.get('AlarmNumber') or ''}".strip()
            trig = links.get('TriggerTag') or attrs.get('TriggerTag') or ''
            msg = ai_pack._best_multilingual_text(elem)
            self.hmi_alarms.append(dict(
                **base_meta,
                name=name,
                number=attrs.get('AlarmNumber') or attrs.get('ID') or '',
                trigger_tag=trig,
                trigger_bit=attrs.get('TriggerBit') or '',
                ack_read=links.get('HmiAckTag') or '',
                ack_write=links.get('PlcAckTag') or '',
                text=msg,
            ))

    def _ensure_drive_bucket(self, base_meta: dict[str, Any]) -> dict[str, Any]:
        pid = base_meta['project_pack_id']
        for d in self.drives:
            if d['project_pack_id'] == pid:
                return d
        bucket = dict(
            project_pack_id=pid,
            version_id=base_meta['version_id'],
            project_name=base_meta['project_name'],
            environment=base_meta['environment'],
            summary=None,
            summary_member=dict(base_meta),
            param_rows=[],
            params_member=dict(base_meta),
            bico_links=[],
            bico_member=dict(base_meta),
            topology=[],
            topology_member=dict(base_meta),
        )
        self.drives.append(bucket)
        return bucket

    def _partition_sources(self) -> None:
        """Resolve local symbols before any cross-project join.

        When several PLC namespaces coexist, an unbound panel, drive or system
        PDF is a separate search result. Never guess its CPU from an address.
        """
        fields = ('plc_symbols', 'plc_blocks', 'hw_modules', '_pending_classic_awl',
                  '_pending_classic_xref', 'sfc_drive_links', 'hmi_tags', 'hmi_screens',
                  'hmi_alarms', 'hmi_scripts', 'drives')
        def source(row):
            return row.get('project_pack_id') or '', row.get('version_id') or ''

        sources = {source(row) for field in fields for row in getattr(self, field)}
        plcs = {source(row) for field in fields[:6] for row in getattr(self, field)}
        tables = defaultdict(set)
        tia_owners = {}
        owners = defaultdict(set)
        for field in fields[:6]:
            for row in getattr(self, field):
                owner = row.get('controller') or row.get('unassigned_program')
                if owner:
                    owners[source(row)].add(owner)
        multi = {pair for pair, ids in owners.items() if len(ids) > 1}
        for pair, ids in owners.items():
            if len(ids) == 1 and pair[0] in self.projects:
                owner = next(iter(ids))
                if not owner.startswith('unresolved_'):
                    self.projects[pair[0]]['controller'] = owner
        for pid, vid in sources:
            if self.projects.get(pid, {}).get('environment') == 'TIA_PORTAL' and not owners[pid, vid]:
                self.coverage_notes.append(f"{self.projects[pid]['display_name']} · CPU ID — ?")
        for row in self.plc_symbols:
            if row.get('environment') == 'STEP7_CLASSIC' and row.get('table'):
                tables[source(row)].add(row['table'])
        # Distinct Classic program tables can belong to different CPUs within
        # one project. Unqualified logic cannot be attributed to either table.
            if row.get('environment') == 'TIA_PORTAL' and not row.get('controller'):
                # Table names alone do not identify a CPU. Separate conflicting
                # tables rather than joining unrelated tags via a reused address.
                for token in (row.get('normalized_addr'), row['name'].casefold()):
                    if token and tia_owners.setdefault((source(row), token), row['member']) != row['member']:
                        multi.add(source(row))
        multi.update(k for k, v in tables.items() if len(v) > 1)
        # A panel can talk to a different PLC even within its own TIA project.
        connected = {key[:2] for key in self._connections}
        panels = defaultdict(set)
        for pid, vid, panel, _ in self._connections:
            panels[pid, vid].add(panel)
        # A missing or unreadable connection XML must not cause a fallback
        # to an address-only join for an identified panel.
        for tag in self.hmi_tags:
            if tag.get('environment') == 'TIA_PORTAL' and tag.get('controller'):
                connected.add(source(tag))
                panels[source(tag)].add(tag['controller'])
        multi.update(connected & plcs)
        multi.update(pair for pair, ids in panels.items() if len(ids) > 1)
        # A library-wide MCP request must not connect unrelated systems.
        if (len(plcs) <= 1 and len({p for p, _ in sources}) == len(sources) and not multi
                and not ((self._library_wide or connected) and len(sources) > 1)):
            return

        def part(pid, vid, table=''):
            key = json.dumps([pid, vid, table], ensure_ascii=False, separators=(',', ':'))
            if key not in self._parts:
                label = self.projects.get(pid, {}).get('display_name') or self.scope_label or 'PDF'
                if table:
                    label += ' / ' + (self._classic_names.get((pid, vid, table)) or table)
                if sum(p.get('display_name') == label for p in self.projects.values()) > 1:
                    label += ' / ' + pid
                if sum(p == pid for p, _ in sources) > 1:
                    label += ' / ' + vid
                g = SignalGraph(scope_label=label, source_mode=self.source_mode, index_id=self.index_id)
                g._split_done = True
                if pid in self.projects:
                    g.projects[pid] = dict(self.projects[pid], version_id=vid)
                    if (pid, vid) in multi:
                        g.projects[pid].pop('controller', None)
                self._parts[key] = g
            return self._parts[key]

        for field in fields:
            for row in getattr(self, field):
                pair = source(row)
                table = row.get('table', '') if pair in multi and field == 'plc_symbols' else ''
                if pair in multi and row.get('environment') == 'TIA_PORTAL' and field == 'plc_symbols':
                    table = f"{table} / {row['member']}"
                owner = row.get('controller') or row.get('unassigned_program')
                if pair in multi and owner:
                    table = owner
                g = part(*pair, table)
                if pair in multi and field in fields[:6] and row.get('controller') and pair[0] in g.projects:
                    g.projects[pair[0]]['controller'] = row['controller']
                getattr(g, field).append(row)
                if field == 'plc_symbols' and '.' in row['name'] and row.get('normalized_addr'):
                    db, member = row['name'].casefold().split('.', 1)
                    g._db_field_to_addr[db, member] = row['normalized_addr']
            getattr(self, field).clear()
        for pid, vid, owner, num, name in self._db_sources:
            if (pid, vid) not in multi or owner:
                g = part(pid, vid, owner if (pid, vid) in multi else '')
                g._db_name_to_num[name.casefold()] = num
                g._db_num_to_name[num] = name
        for page in self.pdf_pages:
            pid = page.get('project_pack_id') or ''
            versions = [v for p, v in sources if p == pid]
            part(pid, versions[0] if len(versions) == 1 else '').pdf_pages.append(page)
        self.pdf_pages.clear()
        for g in self._parts.values():
            g.finalize()
        if not self._library_wide:
            self._bind_panels()

    def _bind_panels(self):
        """Only a unique exported endpoint can join projects automatically."""
        endpoints = defaultdict(set)
        classic = []
        for scope, part in self._parts.items():
            pid, version, _ = json.loads(scope)
            cpu = part.projects.get(pid, {}).get('controller')
            if not cpu:
                continue
            key = pid, version, cpu
            for ip, slot in self._cpu_addresses.get(key, ()):
                endpoints[ip].add((scope, slot))
            if self._classic_names.get(key) and (part.plc_blocks or part.plc_symbols):
                classic.append((scope, self._classic_names[key]))

        for part in self._parts.values():
            for tag in part.hmi_tags:
                address = tag.get('normalized_addr')
                connection = tag.get('connection')
                key = tag['project_pack_id'], tag['version_id'], tag.get('controller'), connection
                targets = self._connections.get(key)
                if not address or not targets or len(targets) != 1:
                    continue
                ip, rack, slot = next(iter(targets))
                matches = endpoints.get(ip, set())
                if len(matches) == 1:
                    scope, position = next(iter(matches))
                    if rack == '0' and slot and slot == position:
                        tag['plc_link'] = dict(scope_key=scope, evidence='ENDPOINT')
                elif not matches:
                    # Older Classic snapshots omit network addresses. A CPU model
                    # and an address are only navigation hints, never identity.
                    model = re.search(r'(?i)(CPU|IM)[ _-]*(\d{3})(?!\d)', connection)
                    if not model:
                        continue
                    for scope, name in classic:
                        target = self._parts[scope]
                        if (re.search(model[1] + r'[ _-]*' + model[2] + r'(?!\d)', name, re.I)
                                and (address in target._addr_to_blocks or address in target._addr_to_symbols)):
                            tag.setdefault('plc_candidates', []).append(scope)

    def finalize(self) -> 'SignalGraph':
        """Resolve deferred Classic AWL/DB/XREF records and build fast lookup indexes."""
        if self._finalized:
            return self
        self._finalized = True
        if not self._split_done:
            self._partition_sources()
        if self._parts:
            return self

        sym_to_addr: dict[str, str] = {}
        conflicts = set()
        for s in self.plc_symbols:
            if s.get('normalized_addr'):
                key = s['name'].casefold()
                if key in sym_to_addr and sym_to_addr[key] != s['normalized_addr']:
                    conflicts.add(key)
                sym_to_addr[key] = s['normalized_addr']
        for key in conflicts:
            sym_to_addr.pop(key, None)

        # 1. Resolve Classic DB fields (nested STRUCTs + exact line_no + SINAMICS comment links).
        projects_with_awl: set[str] = set()
        for rec in self._pending_classic_awl:
            projects_with_awl.add(rec['project_pack_id'])
            bname = rec['block_name']
            m_db = re.match(r'^DB(\d+)$', bname, re.I)
            if m_db or 'DATA_BLOCK' in rec['text'][:200].upper():
                m_hdr = re.search(r'DATA_BLOCK\s+(?:"([^"]+)"|DB\s*(\d+))', rec['text'][:300], re.I)
                db_num = int(m_db.group(1)) if m_db else (int(m_hdr.group(2)) if m_hdr and m_hdr.group(2) else None)
                db_sym = m_hdr.group(1).strip() if m_hdr and m_hdr.group(1) else ''
                if db_num is None and db_sym:
                    db_num = self._db_name_to_num.get(db_sym.casefold())
                if db_num is not None:
                    if db_sym:
                        self._db_name_to_num[db_sym.casefold()] = db_num
                        self._db_num_to_name[db_num] = db_sym
                    for fld in _parse_classic_db_fields(rec['text'], db_num):
                        key_name = db_sym or f'DB{db_num}'
                        full_name = f"{key_name}.{fld['name']}"
                        self._db_field_to_addr[(key_name.casefold(), fld['name'].casefold())] = fld['address']
                        self._db_field_to_addr[(key_name.casefold(), fld['short_name'].casefold())] = fld['address']
                        self._db_field_to_addr[(f'db{db_num}', fld['name'].casefold())] = fld['address']
                        self._db_field_to_addr[(f'db{db_num}', fld['short_name'].casefold())] = fld['address']
                        self.plc_symbols.append(dict(
                            project_pack_id=rec['project_pack_id'],
                            version_id=rec['version_id'],
                            project_name=rec['project_name'],
                            environment=rec['environment'],
                            member=rec['member'],
                            raw_sha256=rec['raw_sha256'],
                            object_id=rec['object_id'],
                            name=full_name,
                            address=fld['address'],
                            normalized_addr=fld['address'],
                            data_type=fld['data_type'],
                            comment=fld['comment'],
                            table=f'DB{db_num} ({key_name})' if db_sym else f'DB{db_num}',
                            line_no=fld['line_no'],
                            drive_params=fld['drive_params'],
                            is_drive_word=fld['is_drive_word'],
                        ))
                        if fld['address']:
                            sym_to_addr[full_name.casefold()] = fld['address']
                            sym_to_addr[fld['short_name'].casefold()] = fld['address']

        # 2. Index Classic AWL blocks (skipping DATA_BLOCKs as logic blocks unless they contain instructions).
        blocks_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for rec in self._pending_classic_awl:
            bname = rec['block_name']
            if re.match(r'^DB\d+$', bname, re.I):
                continue
            refs, calls, sfc_links = _parse_classic_awl_refs(rec['text'], bname, sym_to_addr, self._db_field_to_addr)
            blk = dict(
                project_pack_id=rec['project_pack_id'],
                version_id=rec['version_id'],
                project_name=rec['project_name'],
                environment=rec['environment'],
                member=rec['member'],
                raw_sha256=rec['raw_sha256'],
                object_id=rec['object_id'],
                block_id=bname,
                block_name=bname,
                kind=re.sub(r'\d+$', '', bname).upper() or 'BLOCK',
                calls=calls,
                refs=refs,
            )
            self.plc_blocks.append(blk)
            blocks_by_key[(rec['project_pack_id'], bname.upper())] = blk
            for sl in sfc_links:
                db_num = sl.get('db_num')
                if db_num is None and sl.get('db_symbol'):
                    db_num = self._db_name_to_num.get(sl['db_symbol'].casefold())
                self.sfc_drive_links.append(dict(
                    project_pack_id=rec['project_pack_id'],
                    version_id=rec['version_id'],
                    project_name=rec['project_name'],
                    environment=rec['environment'],
                    member=rec['member'],
                    raw_sha256=rec['raw_sha256'],
                    object_id=rec['object_id'],
                    block_id=bname,
                    sfc=sl['sfc'],
                    db_num=db_num,
                    db_symbol=sl.get('db_symbol') or (self._db_num_to_name.get(db_num, '') if db_num else ''),
                    field=sl.get('field') or '',
                    record=sl['record'],
                    line_no=sl['line_no'],
                    network=sl['network'],
                    snippet=sl['snippet'],
                ))

        # Only parse 14MB CROSS_REFERENCE_DERIVED.csv as fallback when a Classic project has NO individual AWL blocks.
        for xref in self._pending_classic_xref:
            pid = xref['project_pack_id']
            if pid in projects_with_awl:
                continue
            for row in csv.DictReader(io.StringIO(xref['text'].lstrip('\ufeff'), newline='')):
                bname = (row.get('Block') or '').strip()
                if not bname or bname.upper().startswith(('ALL_BLOCKS', 'GENERATED_', 'PROBE_')):
                    continue
                ref_name = (row.get('Reference') or '').strip()
                res_addr = normalize_siemens_addr(row.get('ResolvedAddress') or ref_name)
                access = (row.get('Access') or row.get('Direction') or '').strip().upper()
                if access not in ('R', 'W', 'RW'):
                    access = ''
                key = (pid, bname.upper())
                blk = blocks_by_key.get(key)
                if blk is None:
                    blk = dict(
                        project_pack_id=pid,
                        version_id=xref['version_id'],
                        project_name=xref['project_name'],
                        environment=xref['environment'],
                        member=xref['member'],
                        raw_sha256=xref['raw_sha256'],
                        object_id=xref['object_id'],
                        block_id=bname,
                        block_name=bname,
                        kind=re.sub(r'\d+$', '', bname).upper() or 'BLOCK',
                        calls=[],
                        refs=[],
                    )
                    self.plc_blocks.append(blk)
                    blocks_by_key[key] = blk
                blk['refs'].append(dict(
                    network=0, line_no=0,
                    symbol=ref_name,
                    base_symbol=ref_name.split('.', 1)[0],
                    address=res_addr,
                    access=access,
                    snippet=f'{bname}: {ref_name}' + (f' ({res_addr})' if res_addr and res_addr != ref_name else ''),
                ))

        # Drop deferred text buffers immediately to minimize memory footprint.
        self._pending_classic_awl.clear()
        self._pending_classic_xref.clear()

        # 3. Resolve TIA PLC block symbolic refs & HMI symbolic tags.
        for blk in self.plc_blocks:
            for ref in blk.get('refs') or ():
                if not ref.get('address') and ref.get('symbol'):
                    resolved = sym_to_addr.get(ref['symbol'].casefold())
                    if not resolved and '.' in ref['symbol']:
                        db_p, fld_p = ref['symbol'].split('.', 1)
                        resolved = self._db_field_to_addr.get((db_p.casefold(), fld_p.casefold()), '')
                    if resolved:
                        ref['address'] = resolved

        for tag in self.hmi_tags:
            if not tag.get('normalized_addr') and tag.get('symbol'):
                resolved = sym_to_addr.get(tag['symbol'].casefold())
                if not resolved and '.' in tag['symbol']:
                    db_p, fld_p = tag['symbol'].split('.', 1)
                    resolved = self._db_field_to_addr.get((db_p.casefold(), fld_p.casefold()), '')
                if resolved:
                    tag['normalized_addr'] = resolved

        self._rebuild_indexes()
        return self

    def _rebuild_indexes(self) -> None:
        self._addr_to_symbols.clear()
        self._name_to_symbols.clear()
        self._param_to_plc_symbols.clear()
        self._param_base_to_plc_symbols.clear()
        self._addr_to_hmi_tags.clear()
        self._name_to_hmi_tags.clear()
        self._hmi_tag_to_screens.clear()
        self._hmi_tag_to_alarms.clear()
        self._hmi_tag_to_scripts.clear()
        self._screen_by_name.clear()
        self._script_by_name.clear()
        self._addr_to_blocks.clear()
        self._sym_to_blocks.clear()
        self._block_by_id.clear()
        self._sfc_by_db_num.clear()
        self._sfc_by_sym.clear()
        self._addr_to_pdf.clear()
        self._param_to_pdf.clear()
        self._eplan_to_pdf.clear()
        self._param_to_drives.clear()
        self._param_base_to_drives.clear()
        self._drive_do_tokens.clear()
        self._cached_catalog = None
        self._search_text = None

        for s in self.plc_symbols:
            if s.get('normalized_addr'):
                for v in addr_variants(s['normalized_addr']):
                    self._addr_to_symbols[v].append(s)
            self._name_to_symbols[s['name'].casefold()].append(s)
            for dp in s.get('drive_params') or ():
                self._param_to_plc_symbols[dp].append(s)
                base = drive_param_base(dp)
                if base:
                    self._param_base_to_plc_symbols[base].append(s)

        for tag in self.hmi_tags:
            if tag.get('normalized_addr'):
                for v in addr_variants(tag['normalized_addr']):
                    self._addr_to_hmi_tags[v].append(tag)
            self._name_to_hmi_tags[tag['name'].casefold()].append(tag)
            if tag.get('short_name'):
                self._name_to_hmi_tags[tag['short_name'].casefold()].append(tag)

        for scr in self.hmi_screens:
            self._screen_by_name[scr['name'].casefold()].append(scr)
            for tname in scr.get('all_tags') or ():
                self._hmi_tag_to_screens[tname.casefold()].append(scr)
                if '/' in tname:
                    self._hmi_tag_to_screens[tname.rsplit('/', 1)[-1].casefold()].append(scr)

        for alm in self.hmi_alarms:
            for field in ('trigger_tag', 'ack_read', 'ack_write'):
                tname = (alm.get(field) or '').strip()
                if tname:
                    self._hmi_tag_to_alarms[tname.casefold()].append(alm)
                    if '/' in tname:
                        self._hmi_tag_to_alarms[tname.rsplit('/', 1)[-1].casefold()].append(alm)

        for sc in self.hmi_scripts:
            self._script_by_name[sc['name'].casefold()].append(sc)
            for tname in sc.get('smart_tags') or ():
                self._hmi_tag_to_scripts[tname.casefold()].append(sc)
                if '/' in tname:
                    self._hmi_tag_to_scripts[tname.rsplit('/', 1)[-1].casefold()].append(sc)

        for blk in self.plc_blocks:
            self._block_by_id[blk['block_id'].casefold()].append(blk)
            if blk['block_name'].casefold() != blk['block_id'].casefold():
                self._block_by_id[blk['block_name'].casefold()].append(blk)
            seen_addr: set[str] = set()
            seen_sym: set[str] = set()
            for ref in blk.get('refs') or ():
                if ref.get('address'):
                    for v in addr_variants(ref['address']):
                        if v not in seen_addr:
                            self._addr_to_blocks[v].append(blk)
                            seen_addr.add(v)
                if ref.get('symbol'):
                    key = ref['symbol'].casefold()
                    if key not in seen_sym:
                        self._sym_to_blocks[key].append(blk)
                        seen_sym.add(key)

        for sl in self.sfc_drive_links:
            if sl.get('db_num'):
                self._sfc_by_db_num[int(sl['db_num'])].append(sl)
            if sl.get('db_symbol'):
                self._sfc_by_sym[sl['db_symbol'].casefold()].append(sl)

        for page in self.pdf_pages:
            for addr in page.get('addresses') or ():
                for v in addr_variants(addr):
                    self._addr_to_pdf[v].append(page)
            for p in page.get('params') or ():
                self._param_to_pdf[p].append(page)
            for ep in page.get('eplans') or ():
                self._eplan_to_pdf[ep].append(page)

        for drv in self.drives:
            seen_do: set[tuple[str, str]] = set()
            for row in drv.get('param_rows') or ():
                p_norm = normalize_drive_param(row.get('param'))
                do_name = row.get('do') or row.get('device') or ''
                if do_name and (drv['project_pack_id'], do_name) not in seen_do:
                    seen_do.add((drv['project_pack_id'], do_name))
                    self._drive_do_tokens.append((row.get('device') or drv['project_name'], do_name, drv))
                if p_norm:
                    entry = dict(drive=drv, do_key=do_name, row=row, kind='PARAM')
                    self._param_to_drives[p_norm].append(entry)
                    base = drive_param_base(p_norm)
                    if base:
                        self._param_base_to_drives[base].append(entry)
            for bico in drv.get('bico_links') or ():
                param_str = bico.get('parameter') or bico.get('param') or ''
                target_str = bico.get('target') or ''
                do_name = bico.get('drive_object') or bico.get('do') or ''
                if do_name and (drv['project_pack_id'], do_name) not in seen_do:
                    seen_do.add((drv['project_pack_id'], do_name))
                    self._drive_do_tokens.append((bico.get('device') or drv['project_name'], do_name, drv))
                found_params = set()
                p_norm = normalize_drive_param(param_str)
                if p_norm:
                    found_params.add(p_norm)
                for m_p in _PDF_PARAM_SCAN_RE.finditer(f'{param_str} {target_str} {bico.get("decoded", "")}'):
                    np = normalize_drive_param(m_p.group(1))
                    if np:
                        found_params.add(np)
                # Also decode STARTER BICO numeric target "2090:0:." -> r2090.0 / "2050:3:." -> r2050[3]!
                m_bt = re.match(r'^(\d{2,5}):(\d+):', target_str.strip())
                if m_bt:
                    tnum, tsub = int(m_bt.group(1)), int(m_bt.group(2))
                    if tnum in (2090, 2091, 2092, 2093, 2089, 52, 53):
                        found_params.add(f'r{tnum}.{tsub}')
                    else:
                        found_params.add(f'r{tnum}[{tsub}]')
                    found_params.add(f'r{tnum}')
                entry = dict(drive=drv, do_key=do_name, row=bico, kind='BICO')
                for fp in found_params:
                    self._param_to_drives[fp].append(entry)
                    base = drive_param_base(fp)
                    if base:
                        self._param_base_to_drives[base].append(entry)

    def to_cache_dict(self) -> dict[str, Any]:
        self.finalize()
        return dict(
            version=TRACE_CACHE_VERSION,
            parts={key: graph.to_cache_dict() for key, graph in self._parts.items()},
            scope_label=self.scope_label,
            source_mode=self.source_mode,
            index_id=self.index_id,
            projects=self.projects,
            coverage_notes=self.coverage_notes,
            pdf_coverage=self.pdf_coverage,
            pdf_pages=self.pdf_pages,
            hw_modules=self.hw_modules,
            plc_symbols=self.plc_symbols,
            plc_blocks=self.plc_blocks,
            hmi_tags=self.hmi_tags,
            hmi_screens=self.hmi_screens,
            hmi_alarms=self.hmi_alarms,
            hmi_scripts=self.hmi_scripts,
            drives=self.drives,
            sfc_drive_links=self.sfc_drive_links,
            db_num_to_name={str(k): v for k, v in self._db_num_to_name.items()},
        )

    @classmethod
    def from_cache_dict(cls, data: dict[str, Any]) -> 'SignalGraph':
        if data.get('version') != TRACE_CACHE_VERSION:
            raise ValueError('SIGNAL_TRACE_CACHE_VERSION_MISMATCH')
        g = cls(
            scope_label=data.get('scope_label', ''),
            source_mode=data.get('source_mode', 'catalog'),
            index_id=data.get('index_id'),
        )
        g._parts = {key: cls.from_cache_dict(part) for key, part in data.get('parts', {}).items()}
        g.projects = data.get('projects') or {}
        g.pdf_coverage = data.get('pdf_coverage', [])
        g.coverage_notes = list(data.get('coverage_notes') or ())
        g.pdf_pages = data.get('pdf_pages') or []
        g.hw_modules = data.get('hw_modules') or []
        g.plc_symbols = data.get('plc_symbols') or []
        g.plc_blocks = data.get('plc_blocks') or []
        g.hmi_tags = data.get('hmi_tags') or []
        g.hmi_screens = data.get('hmi_screens') or []
        g.hmi_alarms = data.get('hmi_alarms') or []
        g.hmi_scripts = data.get('hmi_scripts') or []
        g.drives = data.get('drives') or []
        g.sfc_drive_links = data.get('sfc_drive_links') or []
        g._db_num_to_name = {int(k): v for k, v in (data.get('db_num_to_name') or {}).items() if str(k).isdigit()}
        g._finalized = True
        g._rebuild_indexes()
        return g

    def _hw_matches_for_addr(self, addr: str) -> list[dict[str, Any]]:
        parsed = _io_area_and_byte(addr)
        if not parsed:
            return []
        area, byte_off = parsed
        matched = []
        for mod in self.hw_modules:
            for rng in mod.get('io_ranges') or ():
                if len(rng) == 3 and rng[0] == area and rng[1] <= byte_off <= rng[2]:
                    matched.append(mod)
                    break
        return matched

    @staticmethod
    def _raw_jump(
        rec: dict[str, Any],
        *,
        object_name: str = '',
        highlight: str = '',
        line_no: int = 0,
        drive_device: str = '',
        drive_do: str = '',
        drive_tab: str = '',
    ) -> dict[str, Any]:
        payload = dict(
            kind='raw',
            project_pack_id=rec['project_pack_id'],
            version_id=rec['version_id'],
            member=rec['member'],
            raw_sha256=rec['raw_sha256'],
            object_id=rec.get('object_id') or rec['member'],
            object_name=object_name,
            highlight=highlight,
            line_no=int(line_no or 0),
        )
        if drive_device or drive_do or drive_tab:
            payload['drive_device'] = drive_device
            payload['drive_do'] = drive_do
            payload['drive_tab'] = drive_tab
        return payload

    @staticmethod
    def _do_matches_text(do_name: str, text_low: str) -> bool:
        """Check whether a STARTER Drive Object name corresponds to a PLC DB/symbol name."""
        if not do_name or not text_low:
            return False
        dn = do_name.casefold()
        if dn in text_low or dn.replace('_', ' ') in text_low:
            return True
        if dn == 'control_unit' and any(tok in text_low for tok in ('cu320', 'cu240', 'cu250', 'sinamicscu', 'control unit')):
            return True
        parts = [p for p in re.split(r'[_\s-]+', dn) if len(p) >= 4]
        return bool(parts) and all(p[:4] in text_low for p in parts)

    def _lookup_drive_entries(self, p_norm: str) -> list[dict[str, Any]]:
        exact = self._param_to_drives.get(p_norm)
        if exact:
            return exact
        if '.' not in p_norm and '[' not in p_norm:
            return self._param_base_to_drives.get(p_norm, [])
        base = drive_param_base(p_norm)
        if base and base != p_norm and not p_norm.startswith(('r2090.', 'r2091.', 'r2092.', 'r2093.')):
            return self._param_base_to_drives.get(base, [])
        return []

    def _lookup_plc_syms_for_param(self, p_norm: str) -> list[dict[str, Any]]:
        exact = self._param_to_plc_symbols.get(p_norm)
        if exact:
            return exact
        if '.' not in p_norm and '[' not in p_norm:
            return self._param_base_to_plc_symbols.get(p_norm, [])
        return []

    @staticmethod
    def _pdf_jump(page: dict[str, Any], *, highlight: str = '') -> dict[str, Any]:
        return dict(
            kind='pdf',
            project_pack_id=page.get('project_pack_id'),
            system_id=page.get('system_id'),
            document_id=page['document_id'],
            revision_id=page['revision_id'],
            page_index=page['page_index'],
            page_number=page['page_number'],
            raw_sha256=page['raw_sha256'],
            highlight=highlight,
        )

    def _attach_plc_links(self, result):
        routes = {}
        for hop in result['confirmed']:
            if hop['kind'] != 'HMI_TAG':
                continue
            link = hop.get('plc_link')
            scopes = [link['scope_key']] if link else hop.get('plc_candidates', ())
            for scope in scopes:
                target = self._parts[scope]
                address = hop['address']
                routes[scope, address] = dict(
                    scope_key=scope, query=address, label=target.scope_label,
                    connection=hop['connection'], evidence='ENDPOINT' if link else 'MODEL_AND_ADDRESS')
        if not routes:
            return
        result['plc_routes'] = list(routes.values())
        if len(routes) != 1 or any(not h.get('plc_link') for h in result['confirmed'] if h['kind'] == 'HMI_TAG'):
            return
        scope, address = next(iter(routes))
        target = self._parts[scope].trace(address)
        additions = [h for h in target['confirmed'] if h['stage'] in ('LOGIC', 'SYMBOL')]
        if not additions:
            return
        hops = result['confirmed']
        for hop in additions:
            hops.append(dict(hop, hop_id=f"{hop['stage']}:{len(hops) + 1}", evidence='ENDPOINT'))
        hops.sort(key=lambda h: STAGE_ORDER[h['stage']])
        result['controllers'] = target['controllers']
        result['summary'].update(confirmed_count=len(hops),
                                 projects_count=len({h['project_pack_id'] for h in hops if h.get('project_pack_id')}),
                                 stages_present=sorted({h['stage'] for h in hops}, key=STAGE_ORDER.get))

    def trace(self, query: str, *, scope_key: str = '') -> dict[str, Any]:
        """Resolve a query in one namespace or return explicit alternatives."""
        self.finalize()
        raw_q = str(query or '').strip()
        if not raw_q:
            return dict(
                schema=TRACE_SCHEMA,
                query='',
                canonical_address='',
                anchor_addresses=[],
                anchor_symbols=[],
                anchor_hmi_tags=[],
                summary=dict(confirmed_count=0, name_match_count=0, stages_present=[], projects_count=0, pdf_pages_count=0),
                confirmed=[],
                name_matches=[],
                coverage_notes=list(self.coverage_notes),
            )

        if scope_key and not self._parts:
            raise ValueError('UNKNOWN_SIGNAL_SCOPE')
        if self._parts:
            if scope_key and scope_key not in self._parts:
                raise ValueError('UNKNOWN_SIGNAL_SCOPE')
            hits = []
            for key, graph in self._parts.items():
                if scope_key and scope_key != key:
                    continue
                res = graph.trace(raw_q)
                if res.get('candidates'):
                    for candidate in res['candidates']:
                        candidate.update(scope_key=key, label=graph.scope_label)
                if res['confirmed'] or res['name_matches'] or res.get('candidates') or scope_key:
                    res.update(scope_key=key, source_label=graph.scope_label,
                               coverage_notes=list(self.coverage_notes))
                    hits.append(res)
            if len(hits) == 1:
                result = hits[0]
                self._attach_plc_links(result)
                return result
            empty = self.trace('')
            empty['resolution'] = 'AMBIGUOUS' if hits else 'NO_DATA'
            empty.update(query=raw_q, candidates=[
                c for h in hits for c in (h.get('candidates') or [
                    dict(scope_key=h['scope_key'], label=h['source_label'],
                         address=h['canonical_address'], symbols=h['anchor_symbols'][:3])])])
            return empty

        q_low = raw_q.casefold()
        q_addr = normalize_siemens_addr(raw_q)
        q_param = normalize_drive_param(raw_q)
        q_eplan = raw_q.upper() if _EPLAN_RE.fullmatch(raw_q.upper()) else ''
        is_param_query = bool(q_param and not q_addr)

        anchor_addresses: set[str] = set()
        anchor_symbols: set[str] = set()
        anchor_hmi_tags: set[str] = set()
        anchor_params: set[str] = set()
        matched_plc_syms: list[dict[str, Any]] = []
        seen_plc_sym_ids: set[int] = set()

        def _collect_plc_sym(s: dict[str, Any]) -> None:
            sid = id(s)
            if sid in seen_plc_sym_ids:
                return
            seen_plc_sym_ids.add(sid)
            matched_plc_syms.append(s)

        if q_addr:
            anchor_addresses.add(q_addr)
        if q_param:
            anchor_params.add(q_param)

        # A name may be reused by an HMI and a PLC or in several tag tables.
        # An explicit address always wins over a conflicting textual name.
        if not q_addr and not q_param:
            named = [*self._name_to_symbols.get(q_low, ()), *self._name_to_hmi_tags.get(q_low, ())]
            options = {r['normalized_addr'] for r in named if r.get('normalized_addr')}
            if len(options) > 1:
                result = self.trace('')
                result.update(query=raw_q, resolution='AMBIGUOUS', candidates=[
                    dict(scope_key='', label=self.scope_label, address=a, query=a, symbols=[raw_q])
                    for a in sorted(options, key=_natural_key)])
                return result

        # Resolve exact symbol -> address & drive_params; exact HMI tag -> address / symbol.
        for s in self._name_to_symbols.get(q_low, ()):
            if q_addr and s.get('normalized_addr') not in addr_variants(q_addr):
                continue
            _collect_plc_sym(s)
            anchor_symbols.add(s['name'])
            if s.get('normalized_addr'):
                anchor_addresses.add(s['normalized_addr'])
            for dp in s.get('drive_params') or ():
                anchor_params.add(dp)

        for tag in self._name_to_hmi_tags.get(q_low, ()):
            if q_addr and tag.get('normalized_addr') not in addr_variants(q_addr):
                continue
            anchor_hmi_tags.add(tag['name'])
            if tag.get('short_name'):
                anchor_hmi_tags.add(tag['short_name'])
            if tag.get('normalized_addr'):
                anchor_addresses.add(tag['normalized_addr'])
            if tag.get('symbol'):
                anchor_symbols.add(tag['symbol'])

        # If the user explicitly queried a drive parameter (e.g. p738 or r2090.0), bridge to PLC DB fields mentioning that EXACT param.
        if is_param_query:
            for p_norm in list(anchor_params):
                for s in self._lookup_plc_syms_for_param(p_norm):
                    _collect_plc_sym(s)
                    anchor_symbols.add(s['name'])
                    if s.get('normalized_addr'):
                        anchor_addresses.add(s['normalized_addr'])

        # Expand confirmed addresses -> symbols, drive params & HMI tags (strictly 1-hop exact address match).
        for addr in list(anchor_addresses):
            for v in addr_variants(addr):
                for s in self._addr_to_symbols.get(v, ()):
                    _collect_plc_sym(s)
                    anchor_symbols.add(s['name'])
                    for dp in s.get('drive_params') or ():
                        anchor_params.add(dp)
                for tag in self._addr_to_hmi_tags.get(v, ()):
                    anchor_hmi_tags.add(tag['name'])
                    if tag.get('short_name'):
                        anchor_hmi_tags.add(tag['short_name'])
                    if tag.get('symbol'):
                        anchor_symbols.add(tag['symbol'])

        allowed = {v for addr in anchor_addresses for v in addr_variants(addr)}
        for sym in list(anchor_symbols):
            candidates = self._name_to_symbols.get(sym.casefold(), ())
            if len({s.get('normalized_addr') for s in candidates}) > 1:
                continue
            for s in candidates:
                if allowed and s.get('normalized_addr') not in allowed:
                    continue
                _collect_plc_sym(s)
                if s.get('normalized_addr'):
                    anchor_addresses.add(s['normalized_addr'])

        all_addr_variants: set[str] = set()
        for addr in anchor_addresses:
            all_addr_variants.update(addr_variants(addr))
        anchor_sym_lows = {s.casefold() for s in anchor_symbols}
        anchor_hmi_lows = {t.casefold() for t in anchor_hmi_tags}
        anchor_hmi_lows.update(t.rsplit('/', 1)[-1].casefold() for t in anchor_hmi_tags if '/' in t)

        confirmed: list[dict[str, Any]] = []
        name_matches: list[dict[str, Any]] = []
        seen_confirmed: set[tuple[Any, ...]] = set()
        seen_name: set[tuple[Any, ...]] = set()

        def add_hop(target_list: list[dict[str, Any]], seen: set[tuple[Any, ...]], dedup_key: tuple[Any, ...], hop: dict[str, Any]) -> None:
            if dedup_key in seen:
                return
            seen.add(dedup_key)
            # Preserve confidence for existing MCP clients, expose finer evidence separately.
            hop['evidence'] = ('NAME_MATCH' if hop['confidence'] == 'NAME_MATCH' else
                               'ADDRESS' if hop.get('address') and hop['stage'] in ('HARDWARE','PDF','SYMBOL','HMI') else 'STRUCTURAL')
            hop['hop_id'] = f"{hop['stage']}:{len(seen)}"
            target_list.append(hop)

        # --- 1. PDF Schematics (O(1) via inverted indexes) ---
        confirmed_pdf_keys: set[tuple[str, int]] = set()
        ordered_variants = sorted(anchor_addresses, key=_natural_key) + sorted(all_addr_variants - anchor_addresses, key=_natural_key)
        for v in ordered_variants:
            for page in self._addr_to_pdf.get(v, ()):
                pkey = (page['revision_id'], page['page_index'])
                confirmed_pdf_keys.add(pkey)
                literal = page['address_text'].get(v, v)
                add_hop(confirmed, seen_confirmed, ('PDF', pkey), dict(
                    stage='PDF',
                    kind='PDF_PAGE',
                    title=f"{page['display_name']} · стр. {page['page_number']}",
                    subtitle=f'Подтверждённый адрес {v}',
                    project_pack_id=page.get('project_pack_id'),
                    system_id=page.get('system_id'),
                    project_name=page['display_name'],
                    environment='PDF',
                    address=v,
                    access='',
                    confidence='CONFIRMED',
                    match_reason=f'Адрес {v} найден на стр. {page["page_number"]} PDF',
                    snippet=_short_snippet(page['text'], literal),
                    jump=self._pdf_jump(page, highlight=literal),
                ))

        for p_norm in sorted(anchor_params):
            for page in self._param_to_pdf.get(p_norm, ()):
                pkey = (page['revision_id'], page['page_index'])
                confirmed_pdf_keys.add(pkey)
                add_hop(confirmed, seen_confirmed, ('PDF', pkey), dict(
                    stage='PDF',
                    kind='PDF_PAGE',
                    title=f"{page['display_name']} · стр. {page['page_number']}",
                    subtitle=f'Параметр привода {p_norm}',
                    project_pack_id=page.get('project_pack_id'),
                    system_id=page.get('system_id'),
                    project_name=page['display_name'],
                    environment='PDF',
                    address=p_norm,
                    access='',
                    confidence='CONFIRMED',
                    match_reason=f'Параметр {p_norm} найден на стр. {page["page_number"]} PDF',
                    snippet=_short_snippet(page['text'], p_norm),
                    jump=self._pdf_jump(page, highlight=p_norm),
                ))

        if q_eplan:
            for page in self._eplan_to_pdf.get(q_eplan, ()):
                pkey = (page['revision_id'], page['page_index'])
                confirmed_pdf_keys.add(pkey)
                add_hop(confirmed, seen_confirmed, ('PDF', pkey), dict(
                    stage='PDF',
                    kind='PDF_PAGE',
                    title=f"{page['display_name']} · стр. {page['page_number']}",
                    subtitle=f'Обозначение схемы {q_eplan}',
                    project_pack_id=page.get('project_pack_id'),
                    system_id=page.get('system_id'),
                    project_name=page['display_name'],
                    environment='PDF',
                    address=q_eplan,
                    access='',
                    confidence='CONFIRMED',
                    match_reason=f'Обозначение {q_eplan} найдено на стр. {page["page_number"]} PDF',
                    snippet=_short_snippet(page['text'], q_eplan),
                    jump=self._pdf_jump(page, highlight=q_eplan),
                ))

        # --- 2. Hardware & I/O ---
        confirmed_hw_keys: set[tuple[str, str, str]] = set()
        for addr in sorted(anchor_addresses):
            for mod in self._hw_matches_for_addr(addr):
                hkey = (mod['project_pack_id'], mod['station'], mod['name'])
                confirmed_hw_keys.add(hkey)
                slot_str = f" · слот {mod['slot']}" if mod.get('slot') else ''
                order_str = f" ({mod['order_number']})" if mod.get('order_number') else ''
                add_hop(confirmed, seen_confirmed, ('HW', hkey), dict(
                    stage='HARDWARE',
                    kind=mod['kind'],
                    title=f"{mod['name']}{order_str}",
                    subtitle=f"{mod['station']}{slot_str}".strip(' ·'),
                    project_pack_id=mod['project_pack_id'],
                    system_id=None,
                    project_name=mod['project_name'],
                    environment=mod['environment'],
                    address=addr,
                    access='',
                    confidence='CONFIRMED',
                    match_reason=f'Адрес {addr} входит в диапазон модуля аппаратуры',
                    snippet=f"{mod['station']}{slot_str} · {mod['name']}{order_str}".strip(' ·'),
                    jump=self._raw_jump(mod, object_name=mod['name'], highlight=mod['name']),
                ))

        # --- 3. PLC Symbols & DB Fields (O(1) via pre-collected symbols!) ---
        confirmed_sym_keys: set[tuple[str, str, str]] = set()
        for s in matched_plc_syms:
            s_addr = s.get('normalized_addr') or ''
            is_addr_match = bool(s_addr and (addr_variants(s_addr) & all_addr_variants))
            is_param_match = bool(is_param_query and anchor_params and (set(s.get('drive_params') or ()) & anchor_params))
            skey = (s['project_pack_id'], s['name'], s_addr)
            confirmed_sym_keys.add(skey)
            if is_param_match and not q_addr:
                dp_hit = sorted(set(s.get('drive_params') or ()) & anchor_params)[0]
                reason = f"Поле DB ПЛК ссылается на параметр привода {dp_hit}"
            elif is_addr_match:
                reason = f"Адрес {s_addr} в таблице символов / DB ПЛК"
            else:
                reason = f"Точное имя символа / поля ПЛК ({s['name']})"
            sub = ' · '.join(p for p in (s_addr or s.get('address'), s.get('data_type'), s.get('comment')) if p)
            hl = s['name'].rsplit('.', 1)[-1] if '.' in s['name'] else s['name']
            add_hop(confirmed, seen_confirmed, ('SYM', skey), dict(
                stage='SYMBOL',
                kind='PLC_SYMBOL',
                title=s['name'],
                subtitle=sub,
                project_pack_id=s['project_pack_id'],
                system_id=None,
                project_name=s['project_name'],
                environment=s['environment'],
                address=s_addr,
                access='',
                confidence='CONFIRMED',
                match_reason=reason,
                snippet=f"{s['name']} : {s_addr or s.get('address', '')} ({s.get('data_type', '')}) {s.get('comment', '')}".strip(),
                jump=self._raw_jump(s, object_name=s['name'], highlight=hl, line_no=s.get('line_no', 0)),
            ))

        # --- 4. PLC Logic Blocks (O(1) candidate lookup via _addr_to_blocks / _sym_to_blocks / _block_by_id!) ---
        candidate_blocks: list[dict[str, Any]] = []
        seen_blk_obj: set[int] = set()
        for v in all_addr_variants:
            for blk in self._addr_to_blocks.get(v, ()):
                if id(blk) not in seen_blk_obj:
                    seen_blk_obj.add(id(blk))
                    candidate_blocks.append(blk)
        for slw in anchor_sym_lows:
            for blk in self._sym_to_blocks.get(slw, ()):
                if id(blk) not in seen_blk_obj:
                    seen_blk_obj.add(id(blk))
                    candidate_blocks.append(blk)
        for blk in self._block_by_id.get(q_low, ()):
            if id(blk) not in seen_blk_obj:
                seen_blk_obj.add(id(blk))
                candidate_blocks.append(blk)

        for blk in candidate_blocks:
            matched_refs = []
            for ref in blk.get('refs') or ():
                r_addr = ref.get('address') or ''
                r_sym = (ref.get('symbol') or '').casefold()
                if (r_addr and (addr_variants(r_addr) & all_addr_variants)) or (
                        not r_addr and r_sym and r_sym in anchor_sym_lows and
                        len({s.get('normalized_addr') for s in self._name_to_symbols.get(r_sym, ())}) <= 1):
                    matched_refs.append(ref)
            exact_blk_query = q_low in (blk['block_id'].casefold(), blk['block_name'].casefold())
            if not matched_refs and not exact_blk_query:
                continue
            # Keep reads and writes independently navigable even inside one block.
            by_access = defaultdict(list)
            for ref in matched_refs:
                by_access[ref.get('access') or ''].append(ref)
            for access, refs in (by_access or {'': []}).items():
                matched_refs = refs
                bkey = (blk['project_pack_id'], blk['block_id'], access)
                nws = sorted({r['network'] for r in matched_refs if r.get('network')})
                nw_str = (', '.join(f'NW{n:02d}' for n in nws[:6])) if nws else ''
                first_ref = matched_refs[0] if matched_refs else None
                first_snip = first_ref['snippet'] if first_ref else (', '.join(blk.get('calls') or ()) or blk['block_name'])
                first_line = int(first_ref.get('line_no') or 0) if first_ref else 0
                first_hl = (first_ref.get('symbol') or first_ref.get('address') or raw_q) if first_ref else raw_q
                first_addr = next((r['address'] for r in matched_refs if r.get('address')), '')
                title = f"{blk['block_id']} · {blk['block_name']}" if blk['block_name'] != blk['block_id'] else blk['block_id']
                line_hint = f' (строка {first_line})' if first_line else ''
                reason = (
                    f"Блок {blk['block_id']} использует сигнал" + (f' ({access})' if access else '') + (f' в {nw_str}' if nw_str else '') + line_hint
                    if matched_refs
                    else f"Прямой выбор блока ПЛК {blk['block_id']}"
                )
                sub_parts = [blk['project_name']]
                if nw_str:
                    sub_parts.append(nw_str)
                if first_line:
                    sub_parts.append(f'строка {first_line}')
                add_hop(confirmed, seen_confirmed, ('BLK', bkey), dict(
                    stage='LOGIC',
                    kind='PLC_BLOCK',
                    title=title,
                    subtitle=' · '.join(sub_parts),
                    project_pack_id=blk['project_pack_id'],
                    system_id=None,
                    project_name=blk['project_name'],
                    environment=blk['environment'],
                    address=first_addr,
                    access=access,
                    confidence='CONFIRMED',
                    match_reason=reason,
                    snippet=first_snip,
                    jump=self._raw_jump(blk, object_name=blk['block_id'], highlight=first_hl, line_no=first_line),
                ))

        # SFC14 / SFC15 (DPRD_DAT / DPWR_DAT) drive exchange callers via O(1) index!
        anchor_db_nums = {int(a[2:].split('.', 1)[0]) for a in anchor_addresses if a.startswith('DB') and a[2:].split('.', 1)[0].isdigit()}
        sfc_candidates: list[dict[str, Any]] = []
        seen_sfc: set[int] = set()
        for dbn in anchor_db_nums:
            for sl in self._sfc_by_db_num.get(dbn, ()):
                if id(sl) not in seen_sfc:
                    seen_sfc.add(id(sl))
                    sfc_candidates.append(sl)
        for slw in anchor_sym_lows:
            for sl in self._sfc_by_sym.get(slw, ()):
                if id(sl) not in seen_sfc:
                    seen_sfc.add(id(sl))
                    sfc_candidates.append(sl)
        for sl in sfc_candidates:
            skey = ('SFC', sl['project_pack_id'], sl['block_id'], sl['line_no'])
            direction = 'W' if sl['sfc'] in ('SFC14', 'DPRD_DAT') else 'R'
            add_hop(confirmed, seen_confirmed, skey, dict(
                stage='LOGIC',
                kind='PLC_BLOCK',
                title=f"{sl['block_id']} · {sl['sfc']} (обмен PZD с приводом)",
                subtitle=f"{sl['project_name']} · NW{sl['network']:02d} · строка {sl['line_no']}",
                project_pack_id=sl['project_pack_id'],
                system_id=None,
                project_name=sl['project_name'],
                environment=sl['environment'],
                address=f"DB{sl['db_num']}" if sl.get('db_num') else '',
                access=direction,
                confidence='CONFIRMED',
                match_reason=f"Циклический обмен с приводом ({sl['sfc']} → {sl['record']})",
                snippet=sl['snippet'],
                jump=self._raw_jump(sl, object_name=sl['block_id'], highlight=sl['sfc'], line_no=sl['line_no']),
            ))

        # --- 5. HMI (O(1) via inverted indexes!) ---
        candidate_hmi_tags: list[dict[str, Any]] = []
        seen_tag_obj: set[int] = set()
        for v in all_addr_variants:
            for tag in self._addr_to_hmi_tags.get(v, ()):
                if id(tag) not in seen_tag_obj:
                    seen_tag_obj.add(id(tag))
                    candidate_hmi_tags.append(tag)
        for hlw in list(anchor_hmi_lows):
            for tag in self._name_to_hmi_tags.get(hlw, ()):
                if id(tag) not in seen_tag_obj:
                    seen_tag_obj.add(id(tag))
                    candidate_hmi_tags.append(tag)

        for tag in candidate_hmi_tags:
            t_addr = tag.get('normalized_addr') or ''
            is_addr_match = bool(t_addr and (addr_variants(t_addr) & all_addr_variants))
            if t_addr and all_addr_variants and not is_addr_match:
                continue
            is_sym_exact = bool(tag.get('symbol') and tag['symbol'].casefold() in anchor_sym_lows)
            tkey = (tag['project_pack_id'], tag['name'], tag.get('connection'), tag.get('controller'))
            anchor_hmi_lows.add(tag['name'].casefold())
            if tag.get('short_name'):
                anchor_hmi_lows.add(tag['short_name'].casefold())
            reason = (
                f"Тег HMI привязан к адресу ПЛК {t_addr}"
                if is_addr_match
                else (f"Тег HMI привязан к символу {tag['symbol']}" if is_sym_exact else f"Точное имя тега HMI ({tag['short_name'] or tag['name']})")
            )
            sub = ' · '.join(p for p in (t_addr or tag.get('address'), tag.get('data_type'), tag.get('connection')) if p)
            add_hop(confirmed, seen_confirmed, ('HMI_TAG', tkey), dict(
                stage='HMI',
                kind='HMI_TAG',
                connection=tag.get('connection', ''),
                plc_link=tag.get('plc_link'),
                plc_candidates=tag.get('plc_candidates', []),
                title=f"Тег HMI · {tag['short_name'] or tag['name']}",
                subtitle=sub or tag['project_name'],
                project_pack_id=tag['project_pack_id'],
                system_id=None,
                project_name=tag['project_name'],
                environment=tag['environment'],
                address=t_addr,
                access='',
                confidence='CONFIRMED',
                match_reason=reason,
                snippet=f"{tag['name']} -> {t_addr or tag.get('address') or tag.get('symbol') or 'internal'} ({tag.get('data_type', '')})".strip(),
                jump=self._raw_jump(tag, object_name=tag['short_name'] or tag['name'], highlight=tag['short_name'] or tag['name'], line_no=tag.get('line_no', 0)),
            ))

        candidate_screens: list[dict[str, Any]] = []
        seen_scr_obj: set[int] = set()
        for hlw in anchor_hmi_lows:
            for scr in self._hmi_tag_to_screens.get(hlw, ()):
                if id(scr) not in seen_scr_obj:
                    seen_scr_obj.add(id(scr))
                    candidate_screens.append(scr)
        for scr in self._screen_by_name.get(q_low, ()):
            if id(scr) not in seen_scr_obj:
                seen_scr_obj.add(id(scr))
                candidate_screens.append(scr)

        for scr in candidate_screens:
            hit_items = []
            for it in scr.get('items') or ():
                matched_tags = [t for t in (it.get('tags') or ()) if t.casefold() in anchor_hmi_lows or t.rsplit('/', 1)[-1].casefold() in anchor_hmi_lows]
                if matched_tags:
                    hit_items.append((it, matched_tags))
            skey = (scr['project_pack_id'], scr['name'])
            if hit_items:
                it0, tags0 = hit_items[0]
                ev_str = '; '.join(it0.get('events') or ())
                snip = f"{it0['name']} ({it0['item_type']}): {', '.join(tags0)}" + (f' · {ev_str}' if ev_str else '')
                reason = f"Экран ссылается на тег HMI {', '.join(dict.fromkeys(t for _, ts in hit_items for t in ts))}"
            else:
                snip = scr['name']
                reason = f"Экран HMI {scr['name']} связан с тегом" if q_low != scr['name'].casefold() else f"Экран HMI {scr['name']}"
            # Only an explicit write targeting the matched tag establishes direction.
            writes = any(
                re.search(r'(?i)\b(?:SetBit|ResetBit|InvertBit)\s*\(\s*["\x27]?' +
                          re.escape(tag.rsplit('/', 1)[-1]) + r'["\x27]?\s*\)', event)
                for item, tags in hit_items for event in item.get('events') or () for tag in tags)
            add_hop(confirmed, seen_confirmed, ('HMI_SCR', skey), dict(
                stage='HMI',
                kind='HMI_SCREEN',
                title=f"Экран · {scr['name']}",
                subtitle=f"{scr['project_name']} · элементов: {len(hit_items) or len(scr.get('items') or ())}",
                project_pack_id=scr['project_pack_id'],
                system_id=None,
                project_name=scr['project_name'],
                environment=scr['environment'],
                address='',
                access='W' if writes else '',
                confidence='CONFIRMED',
                match_reason=reason,
                snippet=snip[:160],
                jump=self._raw_jump(scr, object_name=scr['name'], highlight=(hit_items[0][1][0] if hit_items else raw_q)),
            ))

        seen_alm_obj: set[int] = set()
        for hlw in anchor_hmi_lows:
            for alm in self._hmi_tag_to_alarms.get(hlw, ()):
                if id(alm) in seen_alm_obj:
                    continue
                seen_alm_obj.add(id(alm))
                trig = (alm.get('trigger_tag') or '').strip()
                akey = (alm['project_pack_id'], alm['name'], alm['number'])
                bit_s = f".bit{alm['trigger_bit']}" if alm.get('trigger_bit') else ''
                add_hop(confirmed, seen_confirmed, ('HMI_ALM', akey), dict(
                    stage='HMI',
                    kind='HMI_ALARM',
                    title=f"Авария #{alm['number']} · {alm['name']}" if alm.get('number') else f"Авария · {alm['name']}",
                    subtitle=f"Триггер: {trig}{bit_s}",
                    project_pack_id=alm['project_pack_id'],
                    system_id=None,
                    project_name=alm['project_name'],
                    environment=alm['environment'],
                    address='',
                    access='R',
                    confidence='CONFIRMED',
                    match_reason=f"Авария срабатывает по тегу HMI {trig}{bit_s}",
                    snippet=alm.get('text') or alm['name'],
                    jump=self._raw_jump(alm, object_name=alm['name'], highlight=trig, line_no=alm.get('line_no', 0)),
                ))

        candidate_scripts: list[dict[str, Any]] = []
        seen_sc_obj: set[int] = set()
        for hlw in anchor_hmi_lows:
            for sc in self._hmi_tag_to_scripts.get(hlw, ()):
                if id(sc) not in seen_sc_obj:
                    seen_sc_obj.add(id(sc))
                    candidate_scripts.append(sc)
        for sc in self._script_by_name.get(q_low, ()):
            if id(sc) not in seen_sc_obj:
                seen_sc_obj.add(id(sc))
                candidate_scripts.append(sc)
        for sc in candidate_scripts:
            matched_st = [t for t in (sc.get('smart_tags') or ()) if t.casefold() in anchor_hmi_lows or t.rsplit('/', 1)[-1].casefold() in anchor_hmi_lows]
            skey = (sc['project_pack_id'], sc['name'])
            tag0 = matched_st[0] if matched_st else raw_q
            line_no = next((idx for idx, ln in enumerate(sc['code'].splitlines(), 1) if tag0.casefold() in ln.casefold()), 0)
            add_hop(confirmed, seen_confirmed, ('HMI_VBS', skey), dict(
                stage='HMI',
                kind='HMI_SCRIPT',
                title=f"VBScript · {sc['name']}",
                subtitle=f"SmartTags: {', '.join(matched_st)}" + (f' · строка {line_no}' if line_no else ''),
                project_pack_id=sc['project_pack_id'],
                system_id=None,
                project_name=sc['project_name'],
                environment=sc['environment'],
                address='',
                access='',
                confidence='CONFIRMED',
                match_reason=f"Скрипт обращается к SmartTags(\"{tag0}\")" if matched_st else f"Скрипт HMI {sc['name']}",
                snippet=_short_snippet(sc['code'], tag0),
                jump=self._raw_jump(sc, object_name=sc['name'], highlight=tag0, line_no=line_no),
            ))

        # --- 6. Siemens STARTER Drives (Control/Status Words, PZD, BICO, Parameters) ---
        # When querying a specific PLC DB/symbol (e.g. "ITF Capstan..." or "SinamicsCU1..."), narrow drive hits to matching DOs if any match!
        plc_context_blob = ' '.join(f"{s['name']} {s.get('table', '')} {s.get('comment', '')}" for s in matched_plc_syms).casefold()
        matching_dos: set[str] = set()
        if plc_context_blob and not is_param_query:
            for _, do_n, _ in self._drive_do_tokens:
                if self._do_matches_text(do_n, plc_context_blob):
                    matching_dos.add(do_n.casefold())

        confirmed_drv_keys: set[tuple[Any, ...]] = set()
        for p_norm in sorted(anchor_params):
            entries = self._lookup_drive_entries(p_norm)
            if matching_dos:
                narrowed = [e for e in entries if (e.get('do_key') or '').casefold() in matching_dos]
                if narrowed:
                    entries = narrowed
            for entry in entries:
                drv = entry['drive']
                row = entry['row']
                if entry['kind'] == 'BICO':
                    b_dev = row.get('device') or ''
                    b_param = row.get('parameter') or row.get('param') or ''
                    b_do = row.get('drive_object') or row.get('do') or ''
                    b_desc = row.get('name') or row.get('description') or ''
                    dkey = ('BICO', drv['project_pack_id'], b_do, b_param, row.get('target'))
                    confirmed_drv_keys.add(dkey)
                    dec = row.get('decoded') or ''
                    add_hop(confirmed, seen_confirmed, dkey, dict(
                        stage='DRIVE',
                        kind='DRIVE_BICO',
                        title=f"{b_dev or drv['project_name']} / {b_do} · {b_param} ← {row.get('target')}".strip(' /'),
                        subtitle=b_desc or dec,
                        project_pack_id=drv['project_pack_id'],
                        system_id=None,
                        project_name=drv['project_name'],
                        environment=drv['environment'],
                        address=normalize_drive_param(b_param),
                        access='',
                        confidence='CONFIRMED',
                        match_reason=f"BICO-связь привода ({b_param} = {row.get('target')})",
                        snippet=f"{b_param} = {row.get('target')} ({dec or b_desc})".strip(),
                        jump=self._raw_jump(
                            drv['bico_member'],
                            object_name=f"{b_do} · BICO" if b_do else 'BICO_LINKS.csv',
                            highlight=str(b_param or p_norm),
                            drive_device=b_dev,
                            drive_do=b_do,
                            drive_tab='bico',
                        ),
                    ))
                else:
                    r_dev = row.get('device') or ''
                    dkey = ('PARAM', drv['project_pack_id'], entry['do_key'], row.get('param'))
                    confirmed_drv_keys.add(dkey)
                    val = f"{row.get('value', '')} {row.get('unit', '')}".strip()
                    add_hop(confirmed, seen_confirmed, dkey, dict(
                        stage='DRIVE',
                        kind='DRIVE_PARAM',
                        title=f"{r_dev or drv['project_name']} / {entry['do_key']} · {row.get('param')} = {val}".strip(' /'),
                        subtitle=row.get('description') or '',
                        project_pack_id=drv['project_pack_id'],
                        system_id=None,
                        project_name=drv['project_name'],
                        environment=drv['environment'],
                        address=normalize_drive_param(row.get('param')),
                        access='',
                        confidence='CONFIRMED',
                        match_reason=f"Параметр привода {row.get('param')} ({entry['do_key']})",
                        snippet=f"{row.get('param')} = {val} ({row.get('description', '')})".strip(),
                        jump=self._raw_jump(
                            drv['params_member'],
                            object_name=f"{entry['do_key']} · {row.get('param')}" if entry['do_key'] else 'DRIVE_PARAMS.csv',
                            highlight=str(row.get('param') or p_norm),
                            line_no=row.get('line_no', 0),
                            drive_device=r_dev,
                            drive_do=entry['do_key'],
                            drive_tab='expert',
                        ),
                    ))

        # Explicit drive-word / PZD / SFC14-15 signals (or PQW/PIW without analog sensor name) -> honest NAME_MATCH to drive PZD/STW BICO.
        matched_drive_syms = [s for s in matched_plc_syms if s.get('is_drive_word')]
        has_drive_periph = any(a.startswith(('PQ', 'PI')) for a in anchor_addresses) and not any(
            re.search(r'load.?cell|valve|temp|press|level|analog|sensor|tc_|pt100', (s['name'] + ' ' + s.get('comment', '')), re.I)
            for s in matched_plc_syms
        )
        if (matched_drive_syms or has_drive_periph or sfc_candidates) and self.drives and not any(h['stage'] == 'DRIVE' for h in confirmed):
            for drv in self.drives:
                bico_added = 0
                for bico in drv.get('bico_links') or ():
                    if bico_added >= 10:
                        break
                    b_dev = bico.get('device') or ''
                    b_param = bico.get('parameter') or bico.get('param') or ''
                    b_do = bico.get('drive_object') or bico.get('do') or ''
                    b_desc = bico.get('name') or bico.get('description') or ''
                    tgt = str(bico.get('target') or '')
                    if not re.search(r'\br20(?:50|89|90|91)\b|\bp20(?:51|80)\b|^20(?:50|89|90|91):', f'{b_param} {tgt} {bico.get("decoded", "")}', re.I):
                        continue
                    if matching_dos and b_do.casefold() not in matching_dos:
                        continue
                    dkey = ('BICO', drv['project_pack_id'], b_do, b_param, tgt)
                    if dkey in confirmed_drv_keys:
                        continue
                    dec = bico.get('decoded') or ''
                    bico_added += 1
                    add_hop(name_matches, seen_name, dkey, dict(
                        stage='DRIVE',
                        kind='DRIVE_BICO',
                        title=f"{b_dev or drv['project_name']} / {b_do} · {b_param} ← {tgt}".strip(' /'),
                        subtitle=f"Слово управления/PZD · {b_desc or dec}".strip(' ·'),
                        project_pack_id=drv['project_pack_id'],
                        system_id=None,
                        project_name=drv['project_name'],
                        environment=drv['environment'],
                        address=normalize_drive_param(b_param),
                        access='',
                        confidence='NAME_MATCH',
                        match_reason='Слово обмена PZD/STW/ZSW с приводом SINAMICS — проверьте соответствие телеграммы',
                        snippet=f"{b_param} = {tgt} ({dec or b_desc})".strip(),
                        jump=self._raw_jump(
                            drv['bico_member'],
                            object_name=f"{b_do} · BICO" if b_do else 'BICO_LINKS.csv',
                            highlight=str(b_param),
                            drive_device=b_dev,
                            drive_do=b_do,
                            drive_tab='bico',
                        ),
                    ))

        # --- 7. Bounded NAME_MATCH fallback (ONLY when free-text query or zero confirmed hits — keeps clicks < 3 ms!) ---
        if len(raw_q) >= 3 and (not confirmed or (not q_addr and not q_param and not q_eplan)):
            for mod in self.hw_modules:
                hkey = (mod['project_pack_id'], mod['station'], mod['name'])
                if hkey in confirmed_hw_keys:
                    continue
                if q_low in f"{mod['station']} {mod['name']} {mod['order_number']}".casefold():
                    order_str = f" ({mod['order_number']})" if mod.get('order_number') else ''
                    add_hop(name_matches, seen_name, ('HW', hkey), dict(
                        stage='HARDWARE',
                        kind=mod['kind'],
                        title=f"{mod['name']}{order_str}",
                        subtitle=mod['station'],
                        project_pack_id=mod['project_pack_id'],
                        system_id=None,
                        project_name=mod['project_name'],
                        environment=mod['environment'],
                        address='',
                        access='',
                        confidence='NAME_MATCH',
                        match_reason=f'Совпадение по имени с узлом аппаратуры ({raw_q})',
                        snippet=f"{mod['station']} · {mod['name']}{order_str}".strip(' ·'),
                        jump=self._raw_jump(mod, object_name=mod['name'], highlight=mod['name']),
                    ))
            sym_nm = 0
            for s in self.plc_symbols:
                if sym_nm >= 25:
                    break
                s_addr = s.get('normalized_addr') or ''
                skey = (s['project_pack_id'], s['name'], s_addr)
                if skey in confirmed_sym_keys:
                    continue
                if q_low in s['name'].casefold() or q_low in (s.get('comment') or '').casefold():
                    sym_nm += 1
                    sub = ' · '.join(p for p in (s_addr or s.get('address'), s.get('data_type'), s.get('comment')) if p)
                    hl = s['name'].rsplit('.', 1)[-1] if '.' in s['name'] else s['name']
                    add_hop(name_matches, seen_name, ('SYM', skey), dict(
                        stage='SYMBOL',
                        kind='PLC_SYMBOL',
                        title=s['name'],
                        subtitle=sub,
                        project_pack_id=s['project_pack_id'],
                        system_id=None,
                        project_name=s['project_name'],
                        environment=s['environment'],
                        address=s_addr,
                        access='',
                        confidence='NAME_MATCH',
                        match_reason=f'Частичное совпадение по имени/комментарию ({raw_q})',
                        snippet=f"{s['name']} : {s_addr or s.get('address', '')} {s.get('comment', '')}".strip(),
                        jump=self._raw_jump(s, object_name=s['name'], highlight=hl, line_no=s.get('line_no', 0)),
                    ))
            pdf_nm = 0
            for page in self.pdf_pages:
                if pdf_nm >= 12:
                    break
                pkey = (page['revision_id'], page['page_index'])
                if pkey in confirmed_pdf_keys:
                    continue
                if q_low in page['text'].casefold():
                    pdf_nm += 1
                    add_hop(name_matches, seen_name, ('PDF', pkey), dict(
                        stage='PDF',
                        kind='PDF_PAGE',
                        title=f"{page['display_name']} · стр. {page['page_number']}",
                        subtitle=f'Упоминание «{raw_q}»',
                        project_pack_id=page.get('project_pack_id'),
                        system_id=page.get('system_id'),
                        project_name=page['display_name'],
                        environment='PDF',
                        address='',
                        access='',
                        confidence='NAME_MATCH',
                        match_reason=f'Совпадение по имени «{raw_q}» в тексте PDF (требует проверки)',
                        snippet=_short_snippet(page['text'], raw_q),
                        jump=self._pdf_jump(page, highlight=raw_q),
                    ))

        confirmed.sort(key=lambda h: (STAGE_ORDER.get(h['stage'], 99), _natural_key(h['title'])))
        name_matches.sort(key=lambda h: (STAGE_ORDER.get(h['stage'], 99), _natural_key(h['title'])))

        stages_present = sorted({h['stage'] for h in confirmed}, key=lambda s: STAGE_ORDER.get(s, 99))
        projects_touched = {h['project_pack_id'] for h in confirmed if h.get('project_pack_id')}
        pdf_touched = {(h['jump']['revision_id'], h['jump']['page_index']) for h in confirmed if h['stage'] == 'PDF'}

        return dict(
            schema=TRACE_SCHEMA,
            query=raw_q,
            controllers=sorted({self.projects[pid]['controller'] for pid in projects_touched
                                if self.projects.get(pid, {}).get('controller')}),
            resolution='RESOLVED' if confirmed else ('NAME_MATCH' if name_matches else 'NO_DATA'),
            canonical_address=sorted(anchor_addresses, key=_natural_key)[0] if anchor_addresses else (q_param or q_eplan),
            anchor_addresses=sorted(anchor_addresses, key=_natural_key),
            anchor_symbols=sorted(anchor_symbols, key=_natural_key),
            anchor_hmi_tags=sorted(anchor_hmi_tags, key=_natural_key),
            summary=dict(
                confirmed_count=len(confirmed),
                name_match_count=len(name_matches),
                stages_present=stages_present,
                projects_count=len(projects_touched),
                pdf_pages_count=len(pdf_touched),
            ),
            confirmed=confirmed,
            name_matches=name_matches,
            coverage_notes=list(self.coverage_notes),
        )

    def prepare_directory(self):
        """Build the search text once, normally in the catalog worker."""
        rows = self.catalog_signals()
        if self._search_text is None:
            self._search_text = [
                f"{r['address']} {r['label']} {r.get('subgroup', '')} {r['detail']} {' '.join(r['domains'])}".casefold()
                for r in rows
            ]
        return rows, self._search_text

    def catalog_signals(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        """Return ALL discoverable signals grouped and ordered by logical Siemens engineering areas."""
        self.finalize()
        if self._cached_catalog is not None:
            return self._cached_catalog[:limit] if limit else list(self._cached_catalog)

        if self._parts:
            rows = []
            for key, graph in self._parts.items():
                for row in graph.catalog_signals():
                    sub = ' · '.join(filter(None, (graph.scope_label, row['subgroup'])))
                    rows.append(dict(row, scope_key=key, project_pack_id=next(iter(graph.projects), ''),
                                     subgroup=sub))
            rows.sort(key=lambda r: (SIGNAL_GROUP_ORDER.get(r['group'], 99), _natural_key(r['subgroup'])))
            self._cached_catalog = rows
            return rows[:limit]

        entries: dict[str, dict[str, Any]] = {}

        def upsert(
            key: str,
            *,
            query: str,
            label: str,
            address: str,
            group: str,
            subgroup: str,
            domain: str,
            detail: str = '',
            sort_key: tuple[Any, ...] = (),
        ) -> dict[str, Any]:
            rec = entries.get(key)
            if rec is None:
                rec = dict(
                    key=key,
                    query=query,
                    label=label,
                    address=address,
                    group=group,
                    subgroup=subgroup,
                    domains=set(),
                    detail=detail,
                    sort_key=sort_key,
                )
                entries[key] = rec
            rec['domains'].add(domain)
            if detail and not rec['detail']:
                rec['detail'] = detail
            return rec

        # 1. PLC Symbols & DB fields (with real DB number subgroups & real drive parameter links!)
        for s in self.plc_symbols:
            addr = s.get('normalized_addr') or ''
            if not addr and not s.get('is_drive_word'):
                continue
            key = f'addr:{addr}' if (addr and not addr.startswith('DB') or (addr and '.' in addr)) else f"sym:{s['name'].casefold()}"
            grp, subgrp, skey = _addr_group_and_sort(addr, 'DB', s['name'])
            if grp == 'DB' and subgrp.startswith('DB'):
                db_n = int(subgrp[2:])
                db_title = self._db_num_to_name.get(db_n) or ''
                subgrp = f'DB{db_n} · {db_title}' if db_title else f'DB{db_n}'
            rec = upsert(
                key,
                query=addr if (addr and ('.' in addr or not addr.startswith('DB'))) else s['name'],
                label=s['name'],
                address=addr,
                group=grp,
                subgroup=subgrp,
                domain='SYMBOL',
                detail=s.get('comment') or s.get('data_type') or '',
                sort_key=skey,
            )
            if addr:
                for v in addr_variants(addr):
                    if self._addr_to_pdf.get(v):
                        rec['domains'].add('PDF')
                    if self._addr_to_blocks.get(v):
                        rec['domains'].add('LOGIC')
                    if self._addr_to_hmi_tags.get(v):
                        rec['domains'].add('HMI')
                if self._hw_matches_for_addr(addr):
                    rec['domains'].add('HARDWARE')
            if self._sym_to_blocks.get(s['name'].casefold()):
                rec['domains'].add('LOGIC')
            # Real confirmed PLC DB <-> Drive control/status word links!
            linked_dparams = [dp for dp in (s.get('drive_params') or ()) if self._lookup_drive_entries(dp)]
            if linked_dparams:
                rec['domains'].add('DRIVE')
                # Also surface under Drive Control/Status Words group for instant discovery!
                d_key = f"drv_cw:{s['name'].casefold()}"
                d_rec = upsert(
                    d_key,
                    query=addr or s['name'],
                    label=f"{s['name']} ({', '.join(linked_dparams[:2])})",
                    address=addr,
                    group='DRIVE',
                    subgroup=f'ПЛК ↔ Привод · {subgrp or "DB"}',
                    domain='SYMBOL',
                    detail=s.get('comment') or '',
                    sort_key=(0, skey),
                )
                d_rec['domains'].update(rec['domains'])
                d_rec['domains'].add('DRIVE')

        # 2. Direct absolute addresses in PLC logic (e.g. PQW256 not in symbol table)
        direct_blk_addrs: dict[str, set[str]] = defaultdict(set)
        for blk in self.plc_blocks:
            for ref in blk.get('refs') or ():
                norm = normalize_siemens_addr(ref.get('address'))
                if norm:
                    direct_blk_addrs[norm].add(blk['block_id'])
        for norm, blk_ids in direct_blk_addrs.items():
            key = f'addr:{norm}'
            grp, subgrp, skey = _addr_group_and_sort(norm, 'INPUTS', norm)
            if grp == 'DB' and subgrp.startswith('DB'):
                db_n = int(subgrp[2:])
                db_title = self._db_num_to_name.get(db_n) or ''
                subgrp = f'DB{db_n} · {db_title}' if db_title else f'DB{db_n}'
            rec = upsert(
                key,
                query=norm,
                label=norm,
                address=norm,
                group=grp,
                subgroup=subgrp,
                domain='LOGIC',
                detail=', '.join(sorted(blk_ids)[:4]),
                sort_key=skey,
            )
            for v in addr_variants(norm):
                if self._addr_to_pdf.get(v):
                    rec['domains'].add('PDF')
                if self._addr_to_hmi_tags.get(v):
                    rec['domains'].add('HMI')
            if self._hw_matches_for_addr(norm):
                rec['domains'].add('HARDWARE')

        # 3. SFC14/SFC15 PLC <-> Drive exchange DBs
        for sl in self.sfc_drive_links:
            if not sl.get('db_num'):
                continue
            db_n = sl['db_num']
            db_lbl = sl.get('db_symbol') or f'DB{db_n}'
            key = f'drv_sfc:DB{db_n}'
            rec = upsert(
                key,
                query=f'DB{db_n}',
                label=f"DB{db_n} · {db_lbl} ({sl['sfc']} в {sl['block_id']})",
                address=f'DB{db_n}',
                group='DRIVE',
                subgroup='ПЛК ↔ Привод · SFC14 / SFC15',
                domain='LOGIC',
                detail=sl['snippet'],
                sort_key=(1, db_n, sl['block_id']),
            )
            if self.drives:
                rec['domains'].add('DRIVE')

        # 4. HMI Tags (linked to PLC + internal tags used on screens/alarms/scripts)
        for tag in self.hmi_tags:
            addr = tag.get('normalized_addr') or ''
            short = tag.get('short_name') or tag['name']
            if addr:
                key = f'addr:{addr}'
                grp, subgrp, skey = _addr_group_and_sort(addr, 'HMI', short)
                if grp == 'DB' and subgrp.startswith('DB'):
                    db_n = int(subgrp[2:])
                    db_title = self._db_num_to_name.get(db_n) or ''
                    subgrp = f'DB{db_n} · {db_title}' if db_title else f'DB{db_n}'
            else:
                key = f'hmi:{short.casefold()}'
                grp, subgrp, skey = 'HMI', tag.get('tag_table') or 'Теги HMI', (0, short.casefold())
            rec = upsert(
                key,
                query=addr or short,
                label=short,
                address=addr,
                group=grp,
                subgroup=subgrp,
                domain='HMI',
                detail=tag.get('connection') or tag.get('data_type') or '',
                sort_key=skey,
            )
            if addr:
                for v in addr_variants(addr):
                    if self._addr_to_pdf.get(v):
                        rec['domains'].add('PDF')
                    if self._addr_to_blocks.get(v):
                        rec['domains'].add('LOGIC')

        # 5. STARTER Drives: Control/Status Words (STW1/r2090, ZSW1/r52/r2089, PZD r2050/p2051), BICO & key params
        for drv in self.drives:
            for bico in drv.get('bico_links') or ():
                b_param = bico.get('parameter') or bico.get('param') or ''
                p_norm = normalize_drive_param(b_param)
                if not p_norm:
                    continue
                do_lbl = f"{bico.get('device') or drv['project_name']} / {bico.get('drive_object') or 'Drive'}"
                key = f'drv:{do_lbl.casefold()}:{p_norm}'
                rec = upsert(
                    key,
                    query=p_norm,
                    label=f"{p_norm} ← {bico.get('target', '')}",
                    address=p_norm,
                    group='DRIVE',
                    subgroup=do_lbl,
                    domain='DRIVE',
                    detail=bico.get('name') or bico.get('decoded') or '',
                    sort_key=(2, _drive_param_num(p_norm) or 99999, p_norm),
                )
                if self._param_to_pdf.get(p_norm) or self._param_to_pdf.get(drive_param_base(p_norm)):
                    rec['domains'].add('PDF')
                if self._lookup_plc_syms_for_param(p_norm):
                    rec['domains'].add('SYMBOL')
                # Check if target parameter (e.g. r2090.0 or 2090:0:.) links directly to a PLC DB control word!
                t_str = str(bico.get('target') or '').strip()
                m_bt = re.match(r'^(\d{2,5}):(\d+):', t_str)
                if m_bt:
                    tnum, tsub = int(m_bt.group(1)), int(m_bt.group(2))
                    tp_c = f'r{tnum}.{tsub}' if tnum in (2090, 2091, 2092, 2093, 2089, 52, 53) else f'r{tnum}[{tsub}]'
                    if self._lookup_plc_syms_for_param(tp_c):
                        rec['domains'].add('SYMBOL')
                for mp in _PDF_PARAM_SCAN_RE.finditer(f"{t_str} {bico.get('decoded', '')}"):
                    tp = normalize_drive_param(mp.group(1))
                    if tp and self._lookup_plc_syms_for_param(tp):
                        rec['domains'].add('SYMBOL')
                        break
            for row in drv.get('param_rows') or ():
                p_norm = normalize_drive_param(row.get('param'))
                pnum = _drive_param_num(p_norm)
                if pnum not in (52, 53, 840, 844, 922, 1070, 1082, 1120, 1121, 2050, 2051, 2080, 2089, 2090, 2091, 2103):
                    continue
                do_lbl = f"{row.get('device') or drv['project_name']} / {row.get('do') or 'Drive'}"
                key = f'drv:{do_lbl.casefold()}:{p_norm}'
                val = f"{row.get('value', '')} {row.get('unit', '')}".strip()
                rec = upsert(
                    key,
                    query=p_norm,
                    label=f"{p_norm} = {val}" if val else p_norm,
                    address=p_norm,
                    group='DRIVE',
                    subgroup=do_lbl,
                    domain='DRIVE',
                    detail=row.get('description') or '',
                    sort_key=(2, pnum or 99999, p_norm),
                )
                if self._param_to_pdf.get(p_norm) or self._param_to_pdf.get(drive_param_base(p_norm)):
                    rec['domains'].add('PDF')
                if self._param_to_plc_symbols.get(p_norm) or self._param_to_plc_symbols.get(drive_param_base(p_norm)):
                    rec['domains'].add('SYMBOL')

        # 6. EPLAN electrical device tags discovered in PDF schematics
        for ep, pages in self._eplan_to_pdf.items():
            key = f'pdf_eplan:{ep}'
            upsert(
                key,
                query=ep,
                label=ep,
                address=ep,
                group='PDF',
                subgroup='Обозначения EPLAN',
                domain='PDF',
                detail=f"{pages[0]['display_name']} · стр. {pages[0]['page_number']}",
                sort_key=(0, ep),
            )

        ranked: list[dict[str, Any]] = []
        for rec in entries.values():
            ordered_domains = sorted(rec['domains'], key=lambda d: STAGE_ORDER.get(d, 99))
            ranked.append(dict(
                query=rec['query'],
                label=rec['label'],
                address=rec['address'],
                group=rec['group'],
                subgroup=rec['subgroup'],
                category='IO_DB' if rec['group'] in ('INPUTS', 'OUTPUTS', 'DB', 'MEMORY') else rec['group'],
                domains=ordered_domains,
                domain_count=len(ordered_domains),
                detail=rec['detail'],
                _sort_key=(
                    SIGNAL_GROUP_ORDER.get(rec['group'], 99),
                    _natural_key(rec['subgroup']),
                    rec['sort_key'],
                ),
            ))

        ranked.sort(key=lambda r: r['_sort_key'])
        for r in ranked:
            r.pop('_sort_key', None)
        self._cached_catalog = ranked
        return ranked[:limit] if limit else list(ranked)
