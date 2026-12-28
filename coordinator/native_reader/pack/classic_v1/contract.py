"""Contract constants, read options, and explicit scope boundaries for Classic v1 PACK.

Every JSON payload emitted by `pack.classic_v1` embeds:
- schema identity and version,
- explicit acceptance status (`ACCEPTED_CLASSIC_V1_PRIMARY`, accepted 28.12.2026) referencing
  the preserved frozen `Reader M4/HW06b` historical baseline,
- per-subsystem Classic v1 matrix provenance (`01`..`12`),
- explicit scope boundaries separating corpus-verified offline formats from
  `STATIC_ASM_AND_SYNTHETIC_ONLY`, `RAW_PRESERVED`, and `OUT_OF_SCOPE` areas.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
from typing import Any

SCHEMA_ID = "native-reader-classic-v1-pack"
SCHEMA_VERSION = "1.0.0"
PROFILE_ID = "classic_s7_v1_target_74af"
READER_STATUS = "ACCEPTED_CLASSIC_V1_PRIMARY"
FROZEN_BASELINE = "Reader M4/HW06b"

VALID_MODES = ("summary", "standard", "full")
VALID_LANGS = ("EN", "DE")


class PackError(Exception):
    """Fail-closed error raised by the Classic v1 PACK facade."""

    def __init__(self, code: str, detail: Any = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail != "" else code)


# Subsystem provenance aligned with `CONTROL_MATRIX.tsv` (72/72 Classic v1).
SUBSYSTEM_MANIFEST: dict[str, dict[str, str]] = {
    "01": {
        "name": "DBF / DBT",
        "matrix_status": "CLOSED",
        "impl_module": "impl.sub01_dbf",
        "scope_note": "Inherited canonical offline path + physical slot/memo verification across 214 folders.",
    },
    "02": {
        "name": "Объектная модель",
        "matrix_status": "CLOSED_SCOPED",
        "impl_module": "impl.sub02_object_model",
        "scope_note": "S7-300/400 HW_DB_V3 ADRVERSION=21 offline s7resoff/mode3 (v1_target_74af).",
    },
    "03": {
        "name": "Hardware / NetPro",
        "matrix_status": "CLOSED_SCOPED",
        "impl_module": "impl.sub03_netpro",
        "scope_note": "S7NONFGX.tab 0x80000003 + HW_DB_V3 PROFINET IO systems, proxies, CPnAdrEntry, IPActive.",
    },
    "04": {
        "name": "Программные подблоки",
        "matrix_status": "CLOSED",
        "impl_module": "impl.sub06_ssb.reader",
        "scope_note": "Inherited BAUSTEIN.SUBBLOCKS -> SUBBLK physical linkage + audit_offline verification.",
    },
    "05": {
        "name": "Символика и имена",
        "matrix_status": "CLOSED_SCOPED",
        "impl_module": "impl.sub05_symbols",
        "scope_note": "Classic YDBs 23 operand pairs bound strictly via active RES IDs.",
    },
    "06": {
        "name": "Интерфейсы SSB",
        "matrix_status": "CLOSED_SCOPED",
        "impl_module": "impl.sub06_ssb",
        "scope_note": "Binary group0 SSB trees (modes 5/10/11/12) + UDT stubs; binary types never inferred from text.",
    },
    "07": {
        "name": "Layout и значения",
        "matrix_status": "CLOSED_SCOPED",
        "impl_module": "impl.sub07_layout",
        "scope_note": "Bit/byte offsets, DB_IMAGE stored values vs SSB_INIT initializers, non-finite REAL JSON-safe.",
    },
    "08": {
        "name": "Зависимости и версии",
        "matrix_status": "CLOSED_SCOPED",
        "impl_module": "impl.sub08_deps",
        "scope_note": "CV3BlockObjectOff local group8/list3 timestamps + Gate 1/2/3 + structural SSB equivalence.",
    },
    "09": {
        "name": "MC7 / STL",
        "matrix_status": "CLOSED_SCOPED",
        "impl_module": "impl.sub09_mc7",
        "scope_note": "Rule-based MC7 decoder (zero embedded DLL tables), networks, jump bijection, inline 70 0B.",
    },
    "10": {
        "name": "CALL / Операнды",
        "matrix_status": "CLOSED_SCOPED",
        "impl_module": "impl.sub10_call",
        "scope_note": "list1/list2/70 0B CALL reduction, BLD macros, unified 0x40 OPN positions, AGRESERVED DI mode.",
    },
    "11": {
        "name": "LAD / FBD",
        "matrix_status": "CLOSED_SCOPED",
        "impl_module": "impl.sub11_lad",
        "scope_note": "Unified LAD+FBD canonical tree_reparse/tree_parse, strict CALL/pin round-trip, fail-closed STL fallback.",
    },
    "12": {
        "name": "Исходники и тексты",
        "matrix_status": "CLOSED_SCOPED",
        "impl_module": "impl.sub12_sources",
        "scope_note": "group2 titles/comments/user labels (g2.T1==g0.T1), headers, BAUSTEIN.UDA, s7asrcom RES 98<->99.",
    },
}

# Explicit, non-inflated boundaries preserved in every PACK payload.
SCOPE_BOUNDARIES: dict[str, Any] = {
    "profile": PROFILE_ID,
    "verified_offline_v1": [
        "S7-300 / S7-400 HW_DB_V3 (ADRVERSION=21) offline s7resoff/mode3",
        "NetPro S7NONFGX.tab 0x80000003 & PROFINET IO extensions",
        "Classic YDBs symbol tables bound strictly by RES ID",
        "Binary SSB interfaces (modes 5/10/11/12), DB layout, DB_IMAGE vs SSB_INIT",
        "Offline dependencies (group8, group1.ADDINFO list3) and structural SSB name-projection gates",
        "Rule-based MC7 decoding, CALL/macro/operand STL reduction (EN/DE) with audit-fixed DI & 0x40 OPN",
        "Canonical LAD/FBD tree_reparse/tree_parse with strict round-trip verification and fail-closed STL fallback",
        "Block headers, BAUSTEIN.UDA, group2 comments/labels, and s7asrcom stored AWL/SCL sources",
    ],
    "static_asm_and_synthetic_only": [
        "OMHW / ADRVERSION=121 / mode2 / resplc.dbf / S7-400H / RTX",
        "NetPro DPSUBSN 55..69 and extra[20]",
        "SSB wire types 0x17, 0x18, 0x1A and synthetic-only repeat init grammar",
        "MC7 16 corpus-unused ops and mod 10/11 (DATE/TOD)",
        "CALL macro BLD 6",
        "Corpus-unused LAD/FBD built-in boxes, status bits, and NEG 0x73",
        "s7asrcom source types GR7/INP/SDG/SD/FCK/FCP and UNLINKED/READ_ONLY flags",
    ],
    "raw_preserved": [
        "SSB aux byte (flags & 0x10)",
        "VAT grid SUBBLKTYP=27",
        "SCL debug SUBBLKTYP 25/26/29",
        "BAUSTEIN.ATTRIBS",
        "s7asrcom RES03 6-byte field",
    ],
    "out_of_scope": [
        "Live PLC online state, controller upload/download, and binary MC7 recompilation",
        "HMI / WinCC Flexible, SIMOTION SCOUT / STARTER, CMF / PROVIDER / SPECIAL",
        "S7kafapx 2D graphical layout / SVG rendering and STEP 7 editor visual wiring",
        "Legacy S5 Higraph (graph_*), S7-GRAPH / CFC / SFC, F-CALL / F-STL safety compiler",
        "meldeom / pdiag / TextLib",
    ],
    "known_verification_limits": [
        "Reader M4/HW06b remains frozen until explicit acceptance of this candidate",
        "Independent external AWL oracle covers 632 distinct code blocks (13 221 networks) across KM5/KM3/VS2",
        "External DB value oracle covers 447 shared DBs; per-field instance DB oracle is not yet available",
        "KM5 external HW Config .cfg reference is truncated at line 4132 (115/115 prefix verified)",
        "Subsystems 09-12 share algorithm structure with research/; external AWL/RAW snapshots are the primary independent oracle",
        "LAD/FBD round-trip and tree idempotence verify STL equivalence, not 2D STEP 7 editor layout",
    ],
}


@dataclass(frozen=True)
class ReadOptions:
    """Explicit, immutable options controlling `ClassicV1Reader` output granularity."""

    mode: str = "standard"
    lang: str = "EN"
    strict: bool = True
    include_hardware_raw: bool = False
    include_symbols: bool = True
    include_netpro: bool = True
    include_stored_sources: bool = True
    include_source_text: bool = False
    include_ssb_nodes: bool = True
    include_layout_fields: bool = False
    include_db_values: bool = False
    max_db_leaves: int = 1_000_000
    include_mc7_instructions: bool = False
    include_call_details: bool = False
    include_stl: bool = True
    resolve_operands: bool = True
    include_lad_trees: bool = False
    verify_roundtrip: bool = True
    include_group2_details: bool = False
    include_decl_comments: bool = True
    resolve_labels: bool = True
    folder_filter: str | None = None
    block_filter: tuple[str, int] | None = None

    def __post_init__(self) -> None:
        if self.mode not in VALID_MODES:
            raise PackError("INVALID_MODE", self.mode)
        if self.lang not in VALID_LANGS:
            raise PackError("INVALID_LANG", self.lang)
        if self.max_db_leaves <= 0:
            raise PackError("INVALID_MAX_DB_LEAVES", self.max_db_leaves)
        if self.folder_filter is not None:
            cleaned = self.folder_filter.strip().lower()
            if not cleaned or len(cleaned) > 8 or any(c not in "0123456789abcdef" for c in cleaned):
                raise PackError("INVALID_FOLDER_FILTER", self.folder_filter)
            object.__setattr__(self, "folder_filter", f"{int(cleaned, 16):08x}")
        if self.block_filter is not None:
            kind, num = self.block_filter
            k = str(kind).strip().upper()
            if k not in ("OB", "FB", "FC", "SFC", "SFB", "DB", "UDT", "VAT"):
                raise PackError("INVALID_BLOCK_KIND", kind)
            object.__setattr__(self, "block_filter", (k, int(num)))

    @classmethod
    def for_mode(cls, mode: str = "standard", **overrides: Any) -> ReadOptions:
        """Build preset options for `'summary'`, `'standard'`, or `'full'` with overrides."""
        if mode not in VALID_MODES:
            raise PackError("INVALID_MODE", mode)
        presets: dict[str, dict[str, Any]] = {
            "summary": {
                "mode": "summary",
                "include_hardware_raw": False,
                "include_symbols": True,
                "include_netpro": True,
                "include_stored_sources": True,
                "include_source_text": False,
                "include_ssb_nodes": False,
                "include_layout_fields": False,
                "include_db_values": False,
                "include_mc7_instructions": False,
                "include_call_details": False,
                "include_stl": False,
                "resolve_operands": True,
                "include_lad_trees": False,
                "verify_roundtrip": True,
                "include_group2_details": False,
                "include_decl_comments": False,
                "resolve_labels": False,
            },
            "standard": {
                "mode": "standard",
                "include_hardware_raw": False,
                "include_symbols": True,
                "include_netpro": True,
                "include_stored_sources": True,
                "include_source_text": False,
                "include_ssb_nodes": True,
                "include_layout_fields": False,
                "include_db_values": False,
                "include_mc7_instructions": False,
                "include_call_details": False,
                "include_stl": True,
                "resolve_operands": True,
                "include_lad_trees": False,
                "verify_roundtrip": True,
                "include_group2_details": False,
                "include_decl_comments": True,
                "resolve_labels": True,
            },
            "full": {
                "mode": "full",
                "include_hardware_raw": True,
                "include_symbols": True,
                "include_netpro": True,
                "include_stored_sources": True,
                "include_source_text": True,
                "include_ssb_nodes": True,
                "include_layout_fields": True,
                "include_db_values": True,
                "include_mc7_instructions": True,
                "include_call_details": True,
                "include_stl": True,
                "resolve_operands": True,
                "include_lad_trees": True,
                "verify_roundtrip": True,
                "include_group2_details": True,
                "include_decl_comments": True,
                "resolve_labels": True,
            },
        }
        merged = dict(presets[mode])
        merged.update(overrides)
        return cls(**merged)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if data["block_filter"] is not None:
            data["block_filter"] = f"{data['block_filter'][0]}{data['block_filter'][1]}"
        return data


def parse_block_spec(spec: str) -> tuple[str, int]:
    """Parse a block identifier such as `'FC101'`, `'DB 50'`, or `'OB1'`."""
    cleaned = spec.strip().upper().replace(" ", "")
    for prefix in ("SFC", "SFB", "UDT", "VAT", "OB", "FB", "FC", "DB"):
        if cleaned.startswith(prefix):
            rest = cleaned[len(prefix):]
            if rest.isascii() and rest.isdecimal():
                return prefix, int(rest)
    raise PackError("INVALID_BLOCK_SPEC", spec)


def dumps_strict_json(payload: Any, *, indent: int | None = 2) -> str:
    """Serialize payload to deterministic strict JSON (`allow_nan=False`)."""
    return json.dumps(payload, indent=indent, ensure_ascii=False, allow_nan=False) + "\n"


def check_safe_output_path(output: Path, forbidden_roots: list[Path]) -> Path:
    """Reject writing outputs inside source projects, metadata catalogs, or `.dat` files."""
    resolved = output.resolve()
    for root in forbidden_roots:
        r = root.resolve()
        if r.is_file():
            if resolved == r or resolved.is_relative_to(r.parent) and r.suffix.lower() == ".s7p":
                raise PackError("UNSAFE_OUTPUT_PATH", f"{resolved} overlaps source {r}")
        elif resolved == r or resolved.is_relative_to(r):
            raise PackError("UNSAFE_OUTPUT_PATH", f"{resolved} overlaps source directory {r}")
    return resolved
