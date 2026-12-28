"""Types, constants, and diagnostic priority contract for Subsystem 02 v1.

Implements SPEC-02-01, SPEC-02-16, and SPEC-02-17 (OBJ_K4_01 / OBJ_K5_01)
for the read-only Classic S7-300/S7-400, HW_DB_V3, ADRVERSION=21, offline
s7resoff/mode3 profile (target ABI v1_target_74af).

Pure Python standard library; zero imports from `research/`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


# Diagnostic status priority (1 = highest severity / hard exclusion).
STATUS_PRIORITY: dict[str, int] = {
    "OUT_OF_SCOPE_SIMOTION_STARTER": 1,
    "OUT_OF_SCOPE_HMI": 2,
    "OUT_OF_SCOPE_SPECIAL": 3,
    "CORRUPT_KNIL_CYCLE_OR_EOF": 4,
    "CORRUPT_DBF_OR_MEMO": 5,
    "MISSING_FILE_AT_PROVEN_PATH": 6,
    "REJECTED_DELETED_ROW": 7,
    "REJECTED_NULL_DESC": 8,
    "REJECTED_ZERO_ENV": 9,
    "REJECTED_ZERO_ID": 10,
    "REJECTED_VERSION_OVERFLOW": 11,
    "UNRESOLVED": 12,
    "INCOMPLETE_GRAPH": 13,
    "RAW_PRESERVED": 14,
}

# KNIL wire constants (SPEC-02-06, OBJ_K3_01, OBJ_K3_03, OBJ_K4_01).
KNIL_MAGIC = b"KNIL"
KNIL_VERSION = 1
KNIL_PAGE_SIZE = 512
KNIL_PAGE_HEADER_SIZE = 16
KNIL_RECORD_SIZE = 24
MAX_KNIL_RECORDS_PER_PAGE = 20  # 16 + 20 * 24 == 496 <= 512
# s7aaapiqx!AUTGetLinkFlag (RVA 0x4BAB0): 0x1=parent, 0x2=child, 0x4=friend.
VALID_KNIL_FLAGS = frozenset({0x1, 0x2, 0x4})

# Classic S7 object / relation identifiers (SPEC-02-01..15).
ROOT_PROJECT_TYPE = 0x112001
RES_OFFLINE_TYPE = 0x144101
RES_PLC_TYPE = 0x144105  # STATIC_ASM_AND_SYNTHETIC_ONLY
S7B_FOLDER_TYPE = 0x116001
P_ADR_BUS_TYPE = 0x14109C
V1_STATION_TYPES = frozenset({0x141099, 0x14109A})  # S7-300, S7-400
STATIC_ONLY_STATION_TYPES = frozenset({0x141342, 0x141343})  # S7-400H, RTX
RELID_PROJECT_TO_STATION = 0x02

OUT_OF_SCOPE_SPECIAL_TYPES = frozenset(
    {0x116002, 0x11610D, 0x11610E, 0x144102, 0x144103, 0x144106, 0x144107, 0x14410C}
)
# 18 s7hkcomx.dll types with export_verified: false (SPEC-02-12, OBJ_K3_05).
UNVERIFIED_S7HKCOMX_TYPES = frozenset(
    {
        0x24128B, 0x24128F, 0x241293, 0x2412BB, 0x241300, 0x24145C,
        0x2414C0, 0x2414E0, 0x241537, 0x24153A, 0x24156C, 0x241570,
        0x24157A, 0x24157E, 0x241582, 0x241586, 0x24159B, 0x241605,
    }
)

# Bounds constants (K2C3-01..06, OBJ_K3_03, K4B-35..52).
MAX_RES_INTVERSION = 9999  # 0x270F; S7hrsomqx!0x1000CBE0 returns -1 above this
HADDRES3_V21_VERSION = 21
HADDRES3_V21_RECORD_SIZE = 36
HADDRES3_V121_VERSION = 121  # STATIC_ASM_AND_SYNTHETIC_ONLY (112B legacy)
SUBSTITUTE_ADDR = 0x7FFF  # IsErsatzAdresse sentinel
BGR_RECORD_SIZE = 36
BGR_LEGACY_MIN_SIZE = 32
VALID_CPU_NR_RANGE = (1, 15)
BGR_TAG_IDS = frozenset({0x1B181, 0x1B183, 0x1B185, 0x1B187})
P0_PROFINET_TAG_IDS = frozenset({0x1B31A, 0x1B31B, 0x1B324})
S7P_V1_MAX_DISCRIMINATOR = 0x2200

EXTREF_XML_MAP: dict[int, str] = {
    0x112011: "s7proxy.xml",
    0x112012: "s7stub.xml",
    0x112013: "s7envref.xml",
    0x112014: "s7pltref.xml",
}


def highest_status(codes: list[str] | set[str] | tuple[str, ...]) -> str | None:
    """Return the highest-priority diagnostic status code, or None if empty."""
    if not codes:
        return None
    return min(codes, key=lambda c: STATUS_PRIORITY.get(c, 999))


def normalize_lbacces_flag(value: str) -> bool:
    """Normalize HW_DB_V3 LBAcces flag (case-insensitive 'J' with optional trailing '\\')."""
    cleaned = value.strip().rstrip("\\").strip()
    return cleaned.upper() == "J"


def clamp_cpu_nr(raw_cpu_nr: int) -> int:
    """Clamp BgrAddressEntry_t CpuNr into the Siemens-recovered range 1..15."""
    lo, hi = VALID_CPU_NR_RANGE
    return lo if raw_cpu_nr < lo else hi if raw_cpu_nr > hi else raw_cpu_nr


@dataclass(frozen=True)
class TagTOD:
    """Six-field STEP 7 object descriptor (<6I, 24 bytes)."""

    obj_type: int
    obj_id: int
    unit_type: int = 0
    unit_id: int = 0
    env_type: int = 0
    env_id: int = 0

    def as_tuple(self) -> tuple[int, int, int, int, int, int]:
        """Return the canonical 6-tuple representation."""
        return (
            self.obj_type,
            self.obj_id,
            self.unit_type,
            self.unit_id,
            self.env_type,
            self.env_id,
        )

    def to_dict(self) -> dict[str, int | str]:
        """Serialize to JSON-friendly dictionary preserving hex types."""
        return {
            "obj_type": hex(self.obj_type),
            "obj_id": self.obj_id,
            "unit_type": hex(self.unit_type),
            "unit_id": self.unit_id,
            "env_type": hex(self.env_type),
            "env_id": self.env_id,
        }


@dataclass(frozen=True)
class Diagnostic:
    """Structured diagnostic event preserving status code and provenance."""

    code: str
    source: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "source": self.source, "detail": self.detail}


@dataclass(frozen=True)
class KnilRecord:
    """Single 24-byte stored KNIL link record (<4IiI)."""

    unit_type: int
    unit_id: int
    obj_type: int
    obj_id: int
    rel_id: int  # Signed i32 for query sentinels -1 / -2
    flags: int
    page_offset: int
    slot_index: int

    def to_dict(self) -> dict[str, int | str]:
        return {
            "unit_type": hex(self.unit_type),
            "unit_id": self.unit_id,
            "obj_type": hex(self.obj_type),
            "obj_id": self.obj_id,
            "rel_id": hex(self.rel_id) if self.rel_id >= 0 else str(self.rel_id),
            "flags": hex(self.flags),
            "page_offset": hex(self.page_offset),
            "slot_index": self.slot_index,
        }


@dataclass
class KnilChain:
    """Parsed KNIL linked-page chain with defensive cycle/EOF/count diagnostics."""

    records: list[KnilRecord] = field(default_factory=list)
    pages_visited: int = 0
    declared_total: int = 0
    statuses: list[str] = field(default_factory=list)
    detail: str = ""
    invalid_flags: list[int] = field(default_factory=list)
    zero_oid_records: int = 0

    @property
    def ok(self) -> bool:
        return "CORRUPT_KNIL_CYCLE_OR_EOF" not in self.statuses


@dataclass(frozen=True)
class ResEntry:
    """Active offline resource row from hrs/s7resoff.dbf (0x144101)."""

    res_id: int
    name: str
    hw_type: str
    int_version: int
    rsrvd4_offset: int
    links: list[KnilRecord] = field(default_factory=list)
    statuses: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class S7bFolder:
    """Active program folder row from ombstx/offline/bstcntof.dbf (0x116001)."""

    folder_id: int
    name: str
    link_id: int
    links: list[KnilRecord] = field(default_factory=list)
    has_baustein: bool = False
    has_subblk: bool = False
    has_symlists: bool = False
    has_ylnklist: bool = False
    statuses: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class HwObject:
    """Active hardware object row from hOmSave7/<domain>/HOBJECT1.DBF."""

    obj_type: int
    obj_id: int
    unit_type: int
    unit_id: int
    name: str
    domain: str
    moduln: int
    substatn: int
    dpsubsn: int
    submodn: int
    unplugged: bool
    scope_status: str = "IN_SCOPE"
    mlfb: str = ""
    short_name: str = ""

    def key(self) -> tuple[int, int]:
        return (self.obj_type, self.obj_id)


@dataclass(frozen=True)
class HwRelation:
    """Active hardware relation row from hOmSave7/<domain>/HRELATI1.DBF."""

    src_type: int
    src_id: int
    rel_id: int
    tgt_type: int
    tgt_id: int
    tgt_unit_type: int
    tgt_unit_id: int
    domain: str
    direction: str  # 'child' | 'parent' | 'friend' | 'UNRESOLVED'
    effective_env_id: int | None = None
    env_substituted: bool = False
    source_layer: str = "unknown"


@dataclass(frozen=True)
class IoAddressEntry:
    """Single HADDRES3 v21 record (36 bytes) with raw and effective tagTOD."""

    id_bus: int
    addr_typ: int  # 0 = IN, 1 = OUT
    adr_version: int
    raw_tod: TagTOD
    effective_tod: TagTOD
    env_replaced: bool
    cpu_mask: int
    handle: int
    start_addr: int
    length: int
    is_substitute: bool
    is_diag: bool
    owner_found: bool = False
    owner_domain: str = ""
    station_key: tuple[int, int] | None = None
    unit_hops_to_station: int = -1
    unplugged_owner: bool = False


@dataclass(frozen=True)
class SharedInterfaceAddress:
    """NET-03.04 memo evidence for one interface. Never an extra bus row."""

    station_type: int
    station_id: int
    system_id: int
    io_system_number: int
    peer_io_system_number: int
    device_type: int
    device_id: int
    device_name: str
    device_number: int
    substatn: int
    peer_id: int
    peer_station: str
    subslot: int
    owner_type: int
    owner_id: int
    domain: str
    attribute: int
    block: int
    offset: int
    start_byte: int
    shared_flag: int


@dataclass(frozen=True)
class BgrAddressEntry:
    """Decoded 36-byte BgrAddressEntry_t entry from HATTRME1 Tag4."""

    log_adr: int
    sub_adr: int
    length: int
    tpa: int
    bereich: int
    adr_valid: int
    cpu_nr_raw: int
    cpu_nr: int
    h_adr: int
    b_systemvorgabe: int
    is_substitute: bool


@dataclass(frozen=True)
class CpuProcessImage:
    """CPU PAE/PAA process image boundary (K2C3-08, SPEC-02-14)."""

    station_type: int
    station_id: int
    cpu_type: int
    cpu_id: int
    pae: int
    paa: int
    source: str


@dataclass(frozen=True)
class RawPreservedBlob:
    """P1 or auxiliary payload preserved verbatim without semantic fabrication."""

    domain: str
    obj_id: int
    attr_id: int
    size_bytes: int
    kind: str


@dataclass
class ProjectObjectModel:
    """Complete read-only object model snapshot for one Classic .s7p project."""

    s7p_path: str
    format_mode: str
    discriminator: int
    project_env: TagTOD | None
    root_unit_ids: list[int] = field(default_factory=list)
    pom_links: list[KnilRecord] = field(default_factory=list)
    extref_xmls: dict[str, int] = field(default_factory=dict)
    res_entries: list[ResEntry] = field(default_factory=list)
    res_deleted_count: int = 0
    res_deleted_offset_collisions: int = 0
    s7b_folders: list[S7bFolder] = field(default_factory=list)
    s7b_deleted_count: int = 0
    hw_objects: list[HwObject] = field(default_factory=list)
    hw_relations: list[HwRelation] = field(default_factory=list)
    hw_deleted_relations: int = 0
    io_addresses: list[IoAddressEntry] = field(default_factory=list)
    io_overlaps: list[dict[str, Any]] = field(default_factory=list)
    bgr_blob_count: int = 0
    bgr_entry_count: int = 0
    bgr_malformed_count: int = 0
    bgr_by_owner: dict[tuple[int, int], list[dict[str, Any]]] = field(default_factory=dict)
    process_images: list[CpuProcessImage] = field(default_factory=list)
    raw_preserved: list[RawPreservedBlob] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    out_of_scope_domains: list[str] = field(default_factory=list)
    incomplete_graph: bool = False
    shared_interface_addresses: list[SharedInterfaceAddress] = field(default_factory=list)

    @property
    def primary_status(self) -> str | None:
        return highest_status([d.code for d in self.diagnostics])

    def to_dict(self) -> dict[str, Any]:
        """Serialize deterministically for Level A/B comparison and inspection."""
        edges = sorted(
            {
                (
                    hex(r.src_type), r.src_id, hex(r.rel_id),
                    hex(r.tgt_type), r.tgt_id, r.direction,
                )
                for r in self.hw_relations
            }
        )
        return {
            "s7p_path": self.s7p_path,
            "format_mode": self.format_mode,
            "discriminator": hex(self.discriminator),
            "project_env": self.project_env.to_dict() if self.project_env else None,
            "root_unit_ids": sorted(self.root_unit_ids),
            "incomplete_graph": self.incomplete_graph,
            "primary_status": self.primary_status,
            "out_of_scope_domains": sorted(self.out_of_scope_domains),
            "counts": {
                "pom_links": len(self.pom_links),
                "res_active": len(self.res_entries),
                "res_deleted": self.res_deleted_count,
                "res_links": sum(len(r.links) for r in self.res_entries),
                "s7b_active": len(self.s7b_folders),
                "s7b_deleted": self.s7b_deleted_count,
                "s7b_links": sum(len(f.links) for f in self.s7b_folders),
                "hw_objects": len(self.hw_objects),
                "hw_relations": len(self.hw_relations),
                "hw_relations_unresolved": sum(
                    1 for r in self.hw_relations if r.direction == "UNRESOLVED"
                ),
                "hw_relations_out_of_scope": sum(
                    1 for r in self.hw_relations if r.direction.startswith("OUT_OF_SCOPE_")
                ),
                "io_addresses": len(self.io_addresses),
                "io_overlaps": len(self.io_overlaps),
                "bgr_blobs": self.bgr_blob_count,
                "bgr_entries": self.bgr_entry_count,
                "bgr_malformed": self.bgr_malformed_count,
                "raw_preserved": len(self.raw_preserved),
                "diagnostics": len(self.diagnostics),
            },
            "extref_xmls": dict(sorted(self.extref_xmls.items())),
            "process_images": [
                {
                    "station_type": hex(pi.station_type),
                    "station_id": pi.station_id,
                    "cpu_type": hex(pi.cpu_type),
                    "cpu_id": pi.cpu_id,
                    "pae": pi.pae,
                    "paa": pi.paa,
                    "source": pi.source,
                }
                for pi in sorted(
                    self.process_images, key=lambda x: (x.station_type, x.station_id, x.cpu_id)
                )
            ],
            "shared_interface_addresses": [asdict(x) for x in self.shared_interface_addresses],
            "io_addresses": [
                {
                    "id_bus": e.id_bus,
                    "addr_typ": e.addr_typ,
                    "owner_type": hex(e.effective_tod.obj_type),
                    "owner_id": e.effective_tod.obj_id,
                    "unit_type": hex(e.effective_tod.unit_type),
                    "unit_id": e.effective_tod.unit_id,
                    "raw_env_type": hex(e.raw_tod.env_type),
                    "raw_env_id": e.raw_tod.env_id,
                    "eff_env_type": hex(e.effective_tod.env_type),
                    "eff_env_id": e.effective_tod.env_id,
                    "env_replaced": e.env_replaced,
                    "start_addr": e.start_addr,
                    "length": e.length,
                    "is_substitute": e.is_substitute,
                    "is_diag": e.is_diag,
                    "owner_found": e.owner_found,
                    "station_key": [hex(e.station_key[0]), e.station_key[1]]
                    if e.station_key
                    else None,
                }
                for e in sorted(
                    self.io_addresses,
                    key=lambda x: (
                        x.id_bus, x.addr_typ, x.start_addr, x.length,
                        x.effective_tod.obj_type, x.effective_tod.obj_id,
                    ),
                )
            ],
            "hw_edges": [list(e) for e in edges],
            "diagnostics": [d.to_dict() for d in self.diagnostics],
        }

    def to_readable_dict(self) -> dict[str, Any]:
        """Serialize an engineer-friendly JSON view grouped by station and module.

        Keeps `to_dict()` untouched for machine-level Level A/B verification.
        Computes logical I/O area (`I`/`Q` vs `PIW`/`PQW` using CPU PAE/PAA,
        `DIAG` for Length==0, `SUBSTITUTE` for StartAddr==0x7FFF) and aggregates
        diagnostics by code.
        """
        from collections import Counter, defaultdict

        obj_index: dict[tuple[int, int], HwObject] = {}
        children_by_parent: dict[tuple[int, int], list[HwObject]] = defaultdict(list)
        for o in self.hw_objects:
            if o.key() not in obj_index:
                obj_index[o.key()] = o
                if o.unit_type != 0 and o.unit_id != 0:
                    children_by_parent[(o.unit_type, o.unit_id)].append(o)

        station_labels = {0x141099: "S7-300", 0x14109A: "S7-400"}
        pi_by_station: dict[tuple[int, int], list[CpuProcessImage]] = defaultdict(list)
        for pi in self.process_images:
            pi_by_station[(pi.station_type, pi.station_id)].append(pi)

        # Group I/O addresses by (station_key, owner_key) and record active HADDRES3 owners
        io_by_station_owner: dict[tuple[int, int], dict[tuple[int, int], list[IoAddressEntry]]] = defaultdict(
            lambda: defaultdict(list)
        )
        io_by_owner: dict[tuple[int, int], list[IoAddressEntry]] = defaultdict(list)
        haddres3_owners: set[tuple[int, int]] = set()
        station_keys: set[tuple[int, int]] = set(pi_by_station.keys())
        for o in self.hw_objects:
            if o.obj_type in V1_STATION_TYPES:
                station_keys.add(o.key())
        for entry in self.io_addresses:
            okey = (entry.effective_tod.obj_type, entry.effective_tod.obj_id)
            haddres3_owners.add(okey)
            io_by_owner[okey].append(entry)
            if entry.station_key is not None:
                station_keys.add(entry.station_key)
                io_by_station_owner[entry.station_key][okey].append(entry)

        def _ancestor_chain(okey: tuple[int, int]) -> list[HwObject]:
            """Walk Unit parent pointers from immediate parent up to station root."""
            chain: list[HwObject] = []
            seen: set[tuple[int, int]] = {okey}
            cur = obj_index.get(okey)
            while cur is not None and cur.unit_type != 0 and cur.unit_id != 0:
                pkey = (cur.unit_type, cur.unit_id)
                if pkey in seen:
                    break
                seen.add(pkey)
                pobj = obj_index.get(pkey)
                if pobj is None:
                    break
                chain.append(pobj)
                if pobj.obj_type in V1_STATION_TYPES:
                    break
                cur = pobj
            chain.reverse()
            return chain

        def _format_io_item(e: IoAddressEntry, pae: int, paa: int) -> dict[str, Any]:
            direction = "IN" if e.addr_typ == 0 else "OUT"
            if e.is_substitute:
                area = "SUBSTITUTE"
                rng = f"SUBSTITUTE 0x{e.start_addr:04X}"
            elif e.is_diag:
                area = "DIAG"
                rng = f"DIAG {e.start_addr}"
            else:
                limit = pae if e.addr_typ == 0 else paa
                end_byte = e.start_addr + e.length - 1
                if e.start_addr + e.length <= limit:
                    area = "I" if e.addr_typ == 0 else "Q"
                else:
                    area = "PIW" if e.addr_typ == 0 else "PQW"
                rng = f"{area} {e.start_addr}" if e.length <= 1 else f"{area} {e.start_addr}..{end_byte}"
            return {
                "direction": direction,
                "area": area,
                "range": rng,
                "start_byte": e.start_addr,
                "length_bytes": e.length,
                "env_replaced": e.env_replaced,
            }

        def _build_tree(
            node_key: tuple[int, int],
            pae: int,
            paa: int,
            visited: set[tuple[int, int]],
        ) -> dict[str, Any]:
            obj = obj_index.get(node_key)
            node_io = sorted(io_by_owner.get(node_key, []), key=lambda x: (x.addr_typ, x.start_addr, x.length))
            kids = []
            for ch in sorted(
                children_by_parent.get(node_key, []),
                key=lambda c: (c.moduln if c.moduln >= 0 else 999999, c.submodn, c.obj_id),
            ):
                if ch.key() in visited:
                    continue
                visited.add(ch.key())
                kids.append(_build_tree(ch.key(), pae, paa, visited))
            return {
                "obj_id": node_key[1],
                "obj_type": hex(node_key[0]),
                "name": obj.name if obj else "",
                "mlfb": obj.mlfb if obj else "",
                "short_name": obj.short_name if obj else "",
                "slot": obj.moduln if obj else None,
                "subslot": obj.submodn if obj else None,
                "unplugged": obj.unplugged if obj else False,
                "domain": obj.domain if obj else "",
                "scope_status": obj.scope_status if obj else "UNRESOLVED",
                "io": [_format_io_item(e, pae, paa) for e in node_io],
                "children": kids,
            }

        def _station_of(okey: tuple[int, int]) -> tuple[int, int] | None:
            for anc in _ancestor_chain(okey):
                if anc.obj_type in V1_STATION_TYPES:
                    return anc.key()
            return None

        stations_out: list[dict[str, Any]] = []
        total_bgr_only = 0
        for sk in sorted(station_keys):
            st_obj = obj_index.get(sk)
            pis = pi_by_station.get(sk, [])
            pae = pis[0].pae if pis else 128
            paa = pis[0].paa if pis else 128
            label = station_labels.get(sk[0], "STATION")

            modules_out: list[dict[str, Any]] = []
            for okey, entries in io_by_station_owner.get(sk, {}).items():
                mod = obj_index.get(okey)
                ancestors = _ancestor_chain(okey)
                parent_obj = ancestors[-1] if ancestors else None
                parent_mlfb = ""
                for anc in reversed(ancestors):
                    if anc.mlfb:
                        parent_mlfb = anc.mlfb
                        break
                entries_sorted = sorted(entries, key=lambda x: (x.addr_typ, x.start_addr, x.length))
                modules_out.append(
                    {
                        "obj_id": okey[1],
                        "obj_type": hex(okey[0]),
                        "name": mod.name if mod else "",
                        "mlfb": mod.mlfb if mod else "",
                        "short_name": mod.short_name if mod else "",
                        "parent_name": parent_obj.name if parent_obj else "",
                        "parent_mlfb": parent_mlfb,
                        "unit_path": [a.name or a.short_name or hex(a.obj_type) for a in ancestors],
                        "slot": mod.moduln if mod else None,
                        "unplugged": mod.unplugged if mod else False,
                        "domain": mod.domain if mod else "",
                        "scope_status": mod.scope_status if mod else "UNRESOLVED",
                        "io": [_format_io_item(e, pae, paa) for e in entries_sorted],
                    }
                )
            modules_out.sort(
                key=lambda m: (
                    m["domain"],
                    999999 if m["slot"] is None else m["slot"],
                    m["obj_id"],
                )
            )

            # Unplugged (MODULN == -7) BGR-only slots with no HADDRES3 descriptor
            unplugged_bgr: list[dict[str, Any]] = []
            for okey, bgr_items in sorted(self.bgr_by_owner.items()):
                if okey in haddres3_owners:
                    continue
                mod = obj_index.get(okey)
                if mod is None or mod.moduln != -7:
                    continue
                if _station_of(okey) != sk:
                    continue
                unplugged_bgr.append(
                    {
                        "obj_id": okey[1],
                        "obj_type": hex(okey[0]),
                        "name": mod.name,
                        "mlfb": mod.mlfb,
                        "slot": mod.moduln,
                        "domain": mod.domain,
                        "bgr_entries": bgr_items,
                    }
                )
            total_bgr_only += len(unplugged_bgr)

            stations_out.append(
                {
                    "station_id": sk[1],
                    "station_type": f"{label} ({hex(sk[0])})",
                    "name": st_obj.name if st_obj else "",
                    "cpu_process_images": [
                        {
                            "cpu_id": pi.cpu_id,
                            "cpu_type": hex(pi.cpu_type),
                            "cpu_name": obj_index[(pi.cpu_type, pi.cpu_id)].name
                            if (pi.cpu_type, pi.cpu_id) in obj_index
                            else "",
                            "cpu_mlfb": obj_index[(pi.cpu_type, pi.cpu_id)].mlfb
                            if (pi.cpu_type, pi.cpu_id) in obj_index
                            else "",
                            "pae_bytes": pi.pae,
                            "paa_bytes": pi.paa,
                        }
                        for pi in sorted(pis, key=lambda x: x.cpu_id)
                    ],
                    "modules_with_io": modules_out,
                    "shared_interface_addresses": [
                        asdict(x) for x in self.shared_interface_addresses
                        if (x.station_type, x.station_id) == sk
                    ],
                    "unplugged_bgr_only_slots": unplugged_bgr,
                    "hardware_tree": _build_tree(sk, pae, paa, {sk}),
                }
            )

        diag_counts = Counter(d.code for d in self.diagnostics)
        return {
            "project": self.s7p_path.replace("\\", "/").rsplit("/", 1)[-1],
            "format_mode": self.format_mode,
            "incomplete_graph": self.incomplete_graph,
            "out_of_scope_domains": sorted(self.out_of_scope_domains),
            "summary": {
                "stations": len(stations_out),
                "hw_objects": len(self.hw_objects),
                "io_addresses": len(self.io_addresses),
                "io_overlaps": len(self.io_overlaps),
                "unplugged_bgr_only_slots": total_bgr_only,
                "s7_programs": len(self.res_entries),
                "block_folders": len(self.s7b_folders),
                "hw_relations": len(self.hw_relations),
                "in_scope_unresolved_relations": sum(
                    1 for r in self.hw_relations if r.direction == "UNRESOLVED"
                ),
                "out_of_scope_relations": sum(
                    1 for r in self.hw_relations if r.direction.startswith("OUT_OF_SCOPE_")
                ),
            },
            "stations": stations_out,
            "s7_programs": [
                {
                    "id": r.res_id,
                    "name": r.name,
                    "hw_type": r.hw_type,
                    "int_version": r.int_version,
                    "links_count": len(r.links),
                }
                for r in sorted(self.res_entries, key=lambda x: x.res_id)
            ],
            "block_folders": [
                {
                    "id": f.folder_id,
                    "folder_hex": f"{f.folder_id:08x}",
                    "name": f.name,
                    "links_count": len(f.links),
                    "has_baustein": f.has_baustein,
                    "has_subblk": f.has_subblk,
                    "has_symlists": f.has_symlists,
                }
                for f in sorted(self.s7b_folders, key=lambda x: x.folder_id)
            ],
            "diagnostics_summary": dict(sorted(diag_counts.items())),
        }
