"""Authoritative `.s7p` -> Station -> S7 Program (`RES`) -> Offline Folder -> Symbol Table binding.

Follows accepted Subsystem 02 / 05 / 12 linkage rules without ever guessing by
table order or merging symbols across distinct programs:
- Station -> Program (`RES`): reciprocal `0x10`/`0x11` and `Unit` ancestors via
  `impl.sub05_symbols.binding.station_resources`.
- Program (`RES`) -> Offline block folder (`ombstx/offline/<hex>`): `rel_id == 30`,
  `obj_type == 0x116001`.
- Program (`RES`) -> Symbol table (`YDBs`): `rel_id == 24`, `obj_type == 0x113001`,
  cross-checked against `YLNKLIST` (`res_id in table["res_ids"]`) and `high_water`.
- Program (`RES`) -> Stored sources (`s7asrcom`): `rel_id == 98`,
  `obj_type == ASR_CONTAINER_TYPE`.

All physical offline folders on disk (`ombstx/offline/*/BAUSTEIN.DBF`) are
enumerated so standalone or unlinked folders are never silently dropped.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

from coordinator.native_reader.impl.sub02_object_model.models import ProjectObjectModel
from coordinator.native_reader.impl.sub05_symbols.binding import station_resources
from coordinator.native_reader.impl.sub12_sources.parser import ASR_CONTAINER_TYPE

OFFLINE_FOLDER_OBJ_TYPE = 0x116001
OFFLINE_FOLDER_REL_ID = 30
SYMBOL_TABLE_OBJ_TYPE = 0x113001
SYMBOL_TABLE_REL_ID = 24
ASR_SOURCE_REL_ID = 98

# Exact YDBs `_OPCODE` values for block kinds (`_OPTYPE == 5`, `_OPBITO == -1`),
# matching `impl.sub05_symbols.reader.PREFIX`.
BLOCK_KIND_TO_SYM_OP: dict[str, int] = {
    "DB": 5,
    "FC": 12,
    "FB": 13,
    "SFC": 14,
    "SFB": 15,
    "VAT": 17,
    "OB": 18,
    "UDT": 19,
}


@dataclass
class FolderBinding:
    """Resolved provenance and symbol tables for one physical `ombstx/offline/<hex>` folder."""

    folder_hex: str
    folder_id: int | None
    path: Path
    registered_in_s7b: bool
    s7b_name: str
    program_ids: list[int]
    program_names: list[str]
    station_keys: list[dict[str, Any]]
    binding_status: str
    symbol_binding_status: str
    symbol_table_id: int | None
    smap: dict[tuple[int, int, int, int], str] = field(default_factory=dict)
    sym_by_name: dict[str, str] = field(default_factory=dict)
    block_symbols: dict[tuple[str, int], dict[str, Any]] = field(default_factory=dict)
    sym_db_types: dict[int, tuple[str, int]] = field(default_factory=dict)

    def to_meta_dict(self) -> dict[str, Any]:
        return {
            "folder_hex": self.folder_hex,
            "folder_id": self.folder_id,
            "registered_in_s7b": self.registered_in_s7b,
            "s7b_name": self.s7b_name,
            "program_ids": list(self.program_ids),
            "program_names": list(self.program_names),
            "stations": list(self.station_keys),
            "binding_status": self.binding_status,
            "symbol_binding_status": self.symbol_binding_status,
            "symbol_table_id": self.symbol_table_id,
            "symbol_count": len(self.smap),
        }


def build_symbol_maps(
    table: dict[str, Any],
) -> tuple[
    dict[tuple[int, int, int, int], str],
    dict[str, str],
    dict[tuple[str, int], dict[str, Any]],
]:
    """Build `(smap, sym_by_name, block_symbols)` from one validated YDBs symbol table."""
    op_to_kind = {op: kind for kind, op in BLOCK_KIND_TO_SYM_OP.items()}
    smap: dict[tuple[int, int, int, int], str] = {}
    sym_by_name: dict[str, str] = {}
    block_symbols: dict[tuple[str, int], dict[str, Any]] = {}
    tid = table.get("id")
    for row in table.get("rows", ()):
        key = row.get("key")
        name = row.get("name", "")
        if key is not None:
            smap[key] = name
            op, kind_code, byte_off, bit_off = key
            if kind_code == 5 and bit_off == -1 and op in op_to_kind:
                bkey = (op_to_kind[op], byte_off)
                block_symbols[bkey] = {
                    "name": name,
                    "comment": row.get("comment", ""),
                    "iec": row.get("iec", ""),
                    "german": row.get("german", ""),
                    "table_id": tid,
                    "row_id": row.get("raw", {}).get("_ID"),
                }
        iec = row.get("iec", "")
        if iec and name:
            sym_by_name[name.upper()] = iec
    return smap, sym_by_name, block_symbols


def extract_db_sym_types(table: dict[str, Any]) -> dict[int, tuple[str, int]]:
    """Map `DB <n> -> ('FB'|'SFB'|'UDT', target_num)` from YDBs `_DATATYP` declarations."""
    out: dict[int, tuple[str, int]] = {}
    for row in table.get("rows", ()):
        key = row.get("key")
        if key is None or key[0] != 5 or key[1] != 5 or key[3] != -1:
            continue
        dt = (row.get("raw", {}).get("_DATATYP") or "").strip().upper()
        m = re.fullmatch(r"(S?FB|UDT)\s+(\d+)", dt)
        if m:
            out[key[2]] = (m.group(1), int(m.group(2)))
    return out


def bind_project_folders(
    model: ProjectObjectModel,
    project_dir: Path,
    symbol_catalog: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[FolderBinding]]:
    """Bind all S7 programs (`RES`) and physical `ombstx/offline/*` folders without guessing."""
    tables = list((symbol_catalog or {}).get("tables", ()))
    tables_by_id = {t["id"]: t for t in tables if t.get("id") is not None}

    obj_by_key = {obj.key(): obj for obj in model.hw_objects}
    s7b_by_id = {f.folder_id: f for f in model.s7b_folders}

    # Map res_id -> sorted list of owning station keys (obj_type, obj_id).
    res_to_stations: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for st_key, rids in station_resources(model).items():
        for rid in rids:
            res_to_stations[rid].append(st_key)
    for rlist in res_to_stations.values():
        rlist.sort()

    res_by_id = {r.res_id: r for r in model.res_entries}
    folder_to_res: dict[int, list[int]] = defaultdict(list)
    program_bindings: list[dict[str, Any]] = []
    program_sym_table: dict[int, tuple[str, dict[str, Any] | None]] = {}

    for res in sorted(model.res_entries, key=lambda x: x.res_id):
        fids = sorted({
            lnk.obj_id
            for lnk in res.links
            if lnk.rel_id == OFFLINE_FOLDER_REL_ID and lnk.obj_type == OFFLINE_FOLDER_OBJ_TYPE
        })
        for fid in fids:
            folder_to_res[fid].append(res.res_id)

        # Symbol table binding: require reciprocal YLNKLIST membership (`res_id in t["res_ids"]`)
        # and prefer tables explicitly referenced by RES rel_id 24 when present.
        rel24_tids = sorted({
            lnk.obj_id
            for lnk in res.links
            if lnk.rel_id == SYMBOL_TABLE_REL_ID and lnk.obj_type == SYMBOL_TABLE_OBJ_TYPE
        })
        linked_tables = [t for t in tables if res.res_id in t.get("res_ids", ())]
        if rel24_tids:
            narrowed = [t for t in linked_tables if t["id"] in rel24_tids]
            if narrowed:
                linked_tables = narrowed

        if not linked_tables:
            sym_status, chosen_table = "NO_TABLE", None
        elif len(linked_tables) != 1 or len(linked_tables[0].get("res_ids", ())) != 1:
            sym_status, chosen_table = "AMBIGUOUS_TABLE", None
        elif "high_water" not in linked_tables[0]:
            sym_status, chosen_table = "TABLE_ERROR", None
        else:
            sym_status, chosen_table = "BOUND", linked_tables[0]
        program_sym_table[res.res_id] = (sym_status, chosen_table)

        asr_cids = sorted({
            lnk.obj_id
            for lnk in res.links
            if lnk.rel_id == ASR_SOURCE_REL_ID and lnk.obj_type == ASR_CONTAINER_TYPE
        })
        st_entries = [
            {
                "station_type": hex(sk[0]),
                "station_id": sk[1],
                "station_name": obj_by_key[sk].name if sk in obj_by_key else "",
            }
            for sk in res_to_stations.get(res.res_id, ())
        ]
        program_bindings.append({
            "program_id": res.res_id,
            "program_name": res.name,
            "hw_type": res.hw_type,
            "stations": st_entries,
            "folder_ids": fids,
            "folder_hexes": [f"{fid:08x}" for fid in fids],
            "rel24_symbol_table_ids": rel24_tids,
            "symbol_binding_status": sym_status,
            "symbol_table_id": chosen_table["id"] if chosen_table is not None else None,
            "s7asrcom_container_ids": asr_cids,
        })

    # Enumerate all physical offline block folders on disk (`BAUSTEIN.DBF` + `SUBBLK.DBF`).
    offline_root = project_dir / "ombstx" / "offline"
    physical_dirs: list[Path] = []
    if offline_root.is_dir():
        for entry in sorted(offline_root.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_dir() and (entry / "BAUSTEIN.DBF").is_file() and (entry / "SUBBLK.DBF").is_file():
                physical_dirs.append(entry)

    folder_bindings: list[FolderBinding] = []
    for fdir in physical_dirs:
        raw_name = fdir.name
        try:
            fid: int | None = int(raw_name, 16)
            fhex = f"{fid:08x}"
        except ValueError:
            fid = None
            fhex = raw_name.lower()

        s7b = s7b_by_id.get(fid) if fid is not None else None
        pids = sorted(folder_to_res.get(fid, ())) if fid is not None else []
        pnames = [res_by_id[pid].name for pid in pids if pid in res_by_id]

        st_keys_set: set[tuple[int, int]] = set()
        for pid in pids:
            st_keys_set.update(res_to_stations.get(pid, ()))
        st_entries = [
            {
                "station_type": hex(sk[0]),
                "station_id": sk[1],
                "station_name": obj_by_key[sk].name if sk in obj_by_key else "",
            }
            for sk in sorted(st_keys_set)
        ]

        if not pids:
            binding_status = "UNLINKED_ON_DISK"
            sym_status = "NO_PROGRAM"
            chosen_table = None
        elif len(pids) > 1:
            binding_status = "AMBIGUOUS_PROGRAM"
            sym_status = "AMBIGUOUS_PROGRAM"
            chosen_table = None
        else:
            binding_status = "STATION_BOUND" if st_entries else "PROGRAM_UNATTACHED"
            sym_status, chosen_table = program_sym_table.get(pids[0], ("NO_TABLE", None))

        if sym_status == "BOUND" and chosen_table is not None:
            smap, sym_by_name, block_symbols = build_symbol_maps(chosen_table)
            sym_db_types = extract_db_sym_types(chosen_table)
            tid = chosen_table["id"]
        else:
            smap, sym_by_name, block_symbols = {}, {}, {}
            sym_db_types = {}
            tid = None

        # Keep table lookup clean if table exists only in raw catalog (no guessing).
        _ = tables_by_id
        folder_bindings.append(
            FolderBinding(
                folder_hex=fhex,
                folder_id=fid,
                path=fdir,
                registered_in_s7b=s7b is not None,
                s7b_name=s7b.name if s7b is not None else "",
                program_ids=pids,
                program_names=pnames,
                station_keys=st_entries,
                binding_status=binding_status,
                symbol_binding_status=sym_status,
                symbol_table_id=tid,
                smap=smap,
                sym_by_name=sym_by_name,
                block_symbols=block_symbols,
                sym_db_types=sym_db_types,
            )
        )

    return program_bindings, folder_bindings
