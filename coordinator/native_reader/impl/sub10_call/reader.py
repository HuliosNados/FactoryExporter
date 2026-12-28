"""Offline read-only folder/block reader for Subsystem 10 (`CALL / Operands`, SPEC C01-C10).

Uses only Python stdlib and `impl.sub02_object_model`, `impl.sub05_symbols`,
`impl.sub06_ssb`, `impl.sub07_layout`, `impl.sub08_deps`, `impl.sub09_mc7`.
Zero imports from `research/`.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from struct import unpack_from

from coordinator.native_reader.impl.sub02_object_model import MetadataCatalog, ObjectModelReader
from coordinator.native_reader.impl.sub05_symbols import read_symbols
from coordinator.native_reader.impl.sub05_symbols.binding import station_resources
from coordinator.native_reader.impl.sub06_ssb import Invalid
from coordinator.native_reader.impl.sub06_ssb.reader import (
    GROUPS,
    _slots,
    bind,
    memo,
    number,
    read_folder as read_ssb_folder,
)
from coordinator.native_reader.impl.sub07_layout import compute_layout
from coordinator.native_reader.impl.sub08_deps import read_folder as read_deps_folder, read_subblk_timestamps
from coordinator.native_reader.impl.sub09_mc7 import MC7Error, decode_block, format_operand

from .reduce import (
    CALL_KIND_BY_AREA,
    COMMENT_SUBBLK,
    CallError,
    build_bit_index,
    build_formal_specs,
    build_inout_sub_index,
    count_raw_macros,
    decode_700b_descriptor,
    extract_bld_call_envelopes,
    fold_opn_db_stateful,
    fold_opn_db_with_flags,
    format_resolved_instruction,
    index_list2,
    parse_comment_opn_flags,
    parse_decl_names,
    parse_g1_addinfo,
    parse_list1_network,
    parse_list2_blobs,
    recover_mc7_fb_call,
    recover_mc7_fc_call,
    reduce_bytecode_call,
    reduce_call_record,
    reduce_param_macros,
    render_call_stl,
    resolve_decl_tree,
    with_instance_mode,
)

EXECUTABLE_KINDS = frozenset({"OB", "FC", "SFC", "FB", "SFB"})
DATA_KINDS = frozenset({"DB", "UDT"})

_EMPTY_BINFO: dict = {
    "f_bit": {},
    "f_any": {},
    "t_bit": {},
    "t_any": {},
    "param_sub": {},
    "inout_sub": {},
    "multi_inst_names": {},
    "formal_names": [],
    "formal_specs": [],
    "fc_params": [],
    "gate_ok": False,
    "mode": 0,
    "t2": b"",
}

_SYNTH_SECTION_PREFIX = {
    "IN": "IN",
    "OUT": "OUT",
    "IN_OUT": "IO",
    "STAT": "STAT",
    "TEMP": "TEMP",
}


def _unique(items, label: str):
    vals = list(items)
    if len(vals) != 1:
        raise CallError("AMBIGUOUS_PROJECT_BINDING", f"{label}: {len(vals)}")
    return vals[0]


def load_project_symbols(
    reader: ObjectModelReader,
    project: str | Path,
) -> dict[tuple[str, str], tuple[int, dict[tuple[int, int, int, int], str], dict[str, str]]]:
    """Load `(folder_id, smap, sym_by_name)` per `(station_name, program_name)` for a `.s7p`."""
    proj = Path(project)
    model = reader.read_project(proj)
    resources = station_resources(model)
    catalog = read_symbols(proj.parent, {r.res_id for r in model.res_entries})
    out: dict[tuple[str, str], tuple[int, dict[tuple[int, int, int, int], str], dict[str, str]]] = {}
    for station in model.hw_objects:
        if station.key() not in resources:
            continue
        rid = _unique(resources[station.key()], station.name)
        res = _unique((r for r in model.res_entries if r.res_id == rid), "RES")
        fid = _unique((l.obj_id for l in res.links if l.rel_id == 30 and l.obj_type == 0x116001), "folder")
        tid = _unique((l.obj_id for l in res.links if l.rel_id == 24 and l.obj_type == 0x113001), "symbol link")
        table = _unique((t for t in catalog["tables"] if t["id"] == tid and t["res_ids"] == [rid]), "symbols")
        smap: dict[tuple[int, int, int, int], str] = {}
        sym_by_name: dict[str, str] = {}
        for row in table["rows"]:
            if row["key"] is not None:
                smap[row["key"]] = row["name"]
            if row["iec"]:
                sym_by_name[row["name"].upper()] = row["iec"]
        out[(station.name, res.name)] = (fid, smap, sym_by_name)
    return out


def load_symbols_for_folder(
    project: str | Path,
    folder_id: int | str,
    meta_root: str | Path,
    ser_file: str | Path,
) -> tuple[dict[tuple[int, int, int, int], str], dict[str, str]]:
    """Resolve `(smap, sym_by_name)` for a specific offline folder ID (`00000002` or int) in a `.s7p`."""
    target_fid = int(folder_id, 16) if isinstance(folder_id, str) else int(folder_id)
    reader = ObjectModelReader(MetadataCatalog(Path(meta_root), Path(ser_file)))
    psym = load_project_symbols(reader, project)
    matches = [(smap, sym_by_name) for (fid, smap, sym_by_name) in psym.values() if fid == target_fid]
    if len(matches) != 1:
        raise CallError("FOLDER_SYMBOL_TABLE_NOT_FOUND", f"fid=0x{target_fid:08X} in {project}")
    return matches[0]


def _ts6_key(ts: bytes) -> tuple[int, int]:
    """Convert a 6-byte STEP 7 timestamp (`u32be ms_of_day`, `u16be days`) to a comparable `(days, ms)` key."""
    if len(ts) != 6:
        return (0, 0)
    ms, days = unpack_from(">IH", ts, 0)
    return (days, ms)


def _is_call_timestamp_conflict(t1_caller: bytes, env: dict, block_idx: dict[tuple[str, int], dict]) -> bool:
    """Return True when a closed `BLD` CALL targets a local block whose `TIMESTAMP2 > caller.TIMESTAMP1`.

    Verified 29/29 (100%) across all 66 API snapshots (`21455-48 FC110`): when `list1` is
    stale/absent and `caller.TIMESTAMP1 < callee.TIMESTAMP2`, STEP 7 leaves the `BLD ... UC`
    envelope unreduced instead of synthesizing a `CALL`.
    """
    if not env.get("closed") or len(t1_caller) != 6:
        return False
    ckind = CALL_KIND_BY_AREA.get(env["uc_area"])
    cnum = env.get("uc_number")
    if ckind is None or cnum is None:
        return False
    cinfo = block_idx.get((ckind, cnum))
    if not cinfo:
        return False
    t2_callee = cinfo.get("t2", b"")
    if len(t2_callee) != 6:
        return False
    return _ts6_key(t1_caller) < _ts6_key(t2_callee)


def _is_call_callee_missing(env: dict, block_idx: dict[tuple[str, int], dict]) -> bool:
    """Return True when a closed `BLD` CALL targets a block absent from the offline folder.

    Verified on `VS44 00000018/OB40 -> FC3` (`NO_G1`): when `list1` is absent and the callee
    block does not exist in the folder, STEP 7 cannot resolve its formal interface and leaves
    the `BLD ... UC ... BLD` envelope unreduced.
    """
    if not block_idx or not env.get("closed"):
        return False
    ckind = CALL_KIND_BY_AREA.get(env["uc_area"])
    cnum = env.get("uc_number")
    if ckind is None or cnum is None:
        return False
    return (ckind, cnum) not in block_idx


def _is_verified_zero_param_call(net: list[dict], env: dict, block_idx: dict[tuple[str, int], dict]) -> bool:
    """Return True when a closed `BLD` CALL targets a live 0-param callee with zero pin transfers.

    Allows `CALL FC/SFC/FB/SFB` without formal parameters to stay `source="bytecode_fallback"`
    (preserving `VALID 10` observations such as `KM3 FC41 net 62`) while marking `pins_verified=True`
    and avoiding spurious `CALL_PINS_UNVERIFIED` diagnostics.
    """
    if not env.get("closed") or env.get("params_700b") or env.get("nested_bld11", 0) != 0:
        return False
    ckind = CALL_KIND_BY_AREA.get(env["uc_area"])
    cnum = env.get("uc_number")
    if ckind is None or cnum is None:
        return False
    cinfo = block_idx.get((ckind, cnum))
    if not cinfo or cinfo.get("formal_specs"):
        return False
    seq = net[env["start_idx"] : env["end_idx"] + 1]
    if any("auto_label" in ins for ins in seq[1:]):
        return False
    ob = env["open_bld"]
    cb = env["close_bld"]
    if seq[0]["op"] != 0x8E or seq[0]["val_lo"] != ob or seq[-1]["op"] != 0x8E or seq[-1]["val_lo"] != cb:
        return False
    uc_positions = [idx for idx, ins in enumerate(seq) if ins["op"] == 0x40]
    if len(uc_positions) != 1:
        return False
    uc_idx = uc_positions[0]
    if ob in (1, 7) and env["uc_area"] in (12, 14):
        # BLD 1/7; [= Lx.0]; [TAR2 LD<s>]; UC; [LAR2 LD<s>]; BLD 2/8
        pre_i = 1
        post_i = uc_idx + 1
        if pre_i < uc_idx and seq[pre_i]["op"] == 0x09 and seq[pre_i]["area"] == 7 and seq[pre_i]["width"] == 1 and seq[pre_i]["mode"] == 1:
            pre_i += 1
        if (
            pre_i < uc_idx
            and post_i < len(seq) - 1
            and seq[pre_i]["op"] == 0x15
            and seq[pre_i]["area"] == 7
            and seq[pre_i]["width"] == 4
            and seq[pre_i]["mode"] == 1
            and seq[post_i]["op"] == 0x13
            and seq[post_i]["area"] == 7
            and seq[post_i]["width"] == 4
            and seq[post_i]["mode"] == 1
            and seq[pre_i]["val_lo"] == seq[post_i]["val_lo"]
        ):
            pre_i += 1
            post_i += 1
        return pre_i == uc_idx and post_i == len(seq) - 1
    if ob in (3, 9) and env["uc_area"] in (13, 15) and env.get("opn_di") is not None:
        inst_db = env["opn_di"]
        if len(seq) == 10:
            # Standard: BLD 3/9; = Lx.0; CDB; OPN DI<db>; TAR2 LD<s>; LAR2 P#DBX0.0; UC; LAR2 LD<s>; CDB; BLD 4/10
            return (
                seq[1]["op"] == 0x09 and seq[1]["area"] == 7 and seq[1]["width"] == 1 and seq[1]["mode"] == 1
                and seq[2]["raw_hex"] == "fb7c"
                and seq[3]["op"] == 0x50 and seq[3]["area"] == 6 and seq[3]["mode"] == 1 and seq[3]["val_lo"] == inst_db
                and seq[4]["op"] == 0x15 and seq[4]["area"] == 7 and seq[4]["width"] == 4 and seq[4]["mode"] == 1
                and seq[5]["raw_hex"] == "fe0b84000000"
                and uc_idx == 6
                and seq[7]["op"] == 0x13 and seq[7]["area"] == 7 and seq[7]["width"] == 4 and seq[7]["mode"] == 1
                and seq[7]["val_lo"] == seq[4]["val_lo"]
                and seq[8]["raw_hex"] == "fb7c"
            )
        if len(seq) == 9:
            # CODE_VERSION1: BLD 3/9; CDB; OPN DI<db>; TAR2 LD<s>; LAR2 P#DBX0.0; UC; LAR2 LD<s>; CDB; BLD 4/10
            return (
                seq[1]["raw_hex"] == "fb7c"
                and seq[2]["op"] == 0x50 and seq[2]["area"] == 6 and seq[2]["mode"] == 1 and seq[2]["val_lo"] == inst_db
                and seq[3]["op"] == 0x15 and seq[3]["area"] == 7 and seq[3]["width"] == 4 and seq[3]["mode"] == 1
                and seq[4]["raw_hex"] == "fe0b84000000"
                and uc_idx == 5
                and seq[6]["op"] == 0x13 and seq[6]["area"] == 7 and seq[6]["width"] == 4 and seq[6]["mode"] == 1
                and seq[6]["val_lo"] == seq[3]["val_lo"]
                and seq[7]["raw_hex"] == "fb7c"
            )
    return False


def _index_ssb_nodes(nodes: list[dict] | None) -> dict[int, dict]:
    """Recursively index binary SSB nodes by their byte `start` offset."""
    out: dict[int, dict] = {}

    def walk(seq: list[dict]) -> None:
        for nd in seq:
            if "start" in nd:
                out[nd["start"]] = nd
            if nd.get("children"):
                walk(nd["children"])
            if nd.get("element") and isinstance(nd["element"], dict):
                walk([nd["element"]])

    walk(nodes or [])
    return out


def _synthesize_no_text_decls(
    fixed_fields: list[dict],
    temp_fields: list[dict],
    ssb_nodes: list[dict] | None = None,
) -> tuple[list[tuple[str, str, tuple]], list[tuple[str, str, tuple]]]:
    """Synthesize STEP 7 positional declarations when a block has no `group1` text.

    STEP 7 assigns one continuous zero-based pre-order ordinal across all binary SSB nodes
    (excluding `RET_VAL`, which keeps its literal name without incrementing the ordinal),
    using section prefixes `IN`, `OUT`, `IO`, `STAT`, `TEMP` (verified on `I0887s7 FC83`,
    `FIB2 FC127/129/FB132`, `VS14 FB1/FB20`, `KM134 FB1509/SFC36..38`, `Teci_Ru`).
    When an `IN_OUT` complex field (`inout_pointer=True`) is backed by a binary SSB
    `STRUCT`/`ARRAY` node in `ssb_nodes`, its inner children are traversed in pre-order
    so subsequent `STAT`/`TEMP` ordinals and `#IO<n>.IO<m>` member paths stay exact.
    """
    ordinal = [0]
    node_by_start = _index_ssb_nodes(ssb_nodes)

    def next_name(sec: str) -> str:
        if sec == "RET_VAL":
            return "RET_VAL"
        pfx = _SYNTH_SECTION_PREFIX.get(sec, "STAT")
        nm = f"{pfx}{ordinal[0]}"
        ordinal[0] += 1
        return nm

    def build_raw_ssb(nd: dict) -> tuple[str, str, tuple]:
        sec = nd.get("section", "STAT")
        name = next_name(sec)
        ntype = nd["type"]
        if ntype == "STRUCT" and nd.get("children"):
            children = [build_raw_ssb(ch) for ch in nd["children"]]
            tag = "INSTANCE" if nd.get("expanded") else "STRUCT"
            return (sec, name, (tag, children))
        if ntype == "ARRAY" and nd.get("element"):
            elem = nd["element"]
            if elem.get("type") == "STRUCT" and elem.get("children"):
                children = [build_raw_ssb(ch) for ch in elem["children"]]
                elem_sp: tuple = ("STRUCT", children)
            else:
                elem_sp = ("LEAF", elem["type"])
            bounds = tuple(tuple(int(x) for x in pair) for pair in nd.get("bounds", ()))
            return (sec, name, ("ARRAY", bounds, elem_sp))
        return (sec, name, ("LEAF", ntype))

    def build_node(lf: dict) -> tuple[str, str, tuple]:
        sec = lf.get("section", "STAT")
        name = next_name(sec)
        ltype = lf["type"]
        if lf.get("inout_pointer"):
            raw_nd = node_by_start.get(lf.get("ssb_start"))
            if raw_nd is not None:
                if raw_nd.get("type") == "STRUCT" and raw_nd.get("children"):
                    children = [build_raw_ssb(ch) for ch in raw_nd["children"]]
                    return (sec, name, ("STRUCT", children))
                if raw_nd.get("type") == "ARRAY" and raw_nd.get("element"):
                    elem = raw_nd["element"]
                    if elem.get("type") == "STRUCT" and elem.get("children"):
                        children = [build_raw_ssb(ch) for ch in elem["children"]]
                        elem_sp: tuple = ("STRUCT", children)
                    else:
                        elem_sp = ("LEAF", elem["type"])
                    bounds = tuple(tuple(int(x) for x in pair) for pair in raw_nd.get("bounds", ()))
                    return (sec, name, ("ARRAY", bounds, elem_sp))
            return (sec, name, ("LEAF", ltype))
        if "fields" in lf:
            children = [build_node(cf) for cf in lf["fields"]]
            tag = "INSTANCE" if lf.get("expanded") else "STRUCT"
            return (sec, name, (tag, children))
        if ltype == "ARRAY":
            elem = lf["element"]
            if "fields" in elem:
                children = [build_node(cf) for cf in elem["fields"]]
                elem_sp = ("STRUCT", children)
            else:
                elem_sp = ("LEAF", elem["type"])
            return (sec, name, ("ARRAY", tuple(lf["bounds"]), elem_sp))
        return (sec, name, ("LEAF", ltype))

    fixed_decls = [build_node(lf) for lf in fixed_fields]
    temp_decls = [build_node(lf) for lf in temp_fields]
    return fixed_decls, temp_decls


def _collect_multi_inst_names(
    layout_fields: list[dict],
    named_decls: list[tuple[str, str, tuple]],
) -> dict[tuple[int, str, int], str]:
    """Map `(abs_bit_offset, ref_type, target_num) -> field_path` for multi-instance FB/SFB fields."""
    out: dict[tuple[int, str, int], str] = {}

    def walk(lfields: list[dict], ndecls: list[tuple[str, str, tuple]], prefix: str) -> None:
        if len(lfields) != len(ndecls):
            return
        for lf, (_sec, nm, nsp) in zip(lfields, ndecls):
            path = f"{prefix}.{nm}" if (prefix and nm) else (nm or prefix)
            rt = lf.get("ref_type")
            tgt = lf.get("target")
            abo = lf.get("abs_bit_offset")
            if rt in ("FB", "SFB") and isinstance(tgt, int) and isinstance(abo, int) and path:
                out[(abo, rt, tgt)] = path
            if "fields" in lf and not lf.get("inout_pointer") and nsp[0] in ("STRUCT", "INSTANCE"):
                walk(lf["fields"], nsp[1], path)

    walk(layout_fields, named_decls, "")
    return out


def _ordinal_declarations(fields):
    """Build positional aliases for mismatched FB declarations, never DB projections.

    Only flat primitive/STRUCT layouts are verified. Each structure and member
    advances the same zero-based ordinal. Unsupported types disable this fallback.
    """
    from .reduce import TYPE_TO_WIDTH
    aliases = []
    ordinal = 0
    for field in fields:
        section = field["section"]
        if section not in ("IN", "OUT", "STAT") or field.get("expanded"):
            return []
        name = f"{section}{ordinal}"
        ordinal += 1
        if field["type"] == "STRUCT":
            members = []
            for child in field["fields"]:
                if child["type"] not in TYPE_TO_WIDTH:
                    return []
                members.append((section, f"{section}{ordinal}", (child["type"],)))
                ordinal += 1
            shape = ("STRUCT", members)
        elif field["type"] in TYPE_TO_WIDTH:
            shape = (field["type"],)
        else:
            return []
        aliases.append((section, name, shape))
    return aliases


def build_folder_index(
    folder: str | Path,
    sym_by_name: dict[str, str] | None = None,
    *,
    strict: bool = True,
    ordinal_stl: bool = False,
    sym_db_types: dict[int, tuple[str, int]] | None = None,
) -> dict[tuple[str, int], dict]:
    """Build gated bit-offset indexes. Positional aliases are verified for STL only.

    LAD consumers retain the original graph without interpreting generated
    aliases as declarations from a valid group1.
    """
    folder_path = Path(folder)
    sby = sym_by_name or {}
    ssb_blocks = {(b["kind"], b["number"]): b for b in read_ssb_folder(folder_path)}
    deps_folder = read_deps_folder(folder_path, strict=False)
    deps_by_key = {(b["kind"], b["number"]): b for b in deps_folder["blocks"]}
    raw_sub = (folder_path / "SUBBLK.DBF").read_bytes()

    block_idx: dict[tuple[str, int], dict] = {}
    for key, ssb in ssb_blocks.items():
        if key[0] == "UDT":
            continue
        lay = compute_layout(ssb)
        src_decls: list[tuple[str, str, tuple]] = []
        gate_ok = True
        try:
            if key[0] == "DB":
                drel = deps_by_key[key]["db_relation"]
                if ssb["mode"] == 5:
                    gate_ok = drel["gate_3454"] == "PASS"
                elif ssb["mode"] in (10, 11):
                    gate_ok = bool(drel["safe_for_name_projection"])
                    tkey = (drel["target_kind"], drel["target_number"])
                    if gate_ok and tkey in ssb_blocks and ssb_blocks[tkey]["text"]:
                        src_decls = parse_decl_names(ssb_blocks[tkey]["text"])
                elif ssb["mode"] == 12:
                    tkey = (drel["target_kind"], drel["target_number"])
                    if tkey in ssb_blocks and ssb_blocks[tkey]["text"]:
                        src_decls = parse_decl_names(ssb_blocks[tkey]["text"])
            if not src_decls and gate_ok and ssb["text"]:
                src_decls = parse_decl_names(ssb["text"])
            decls = resolve_decl_tree(src_decls, ssb_blocks, sby) if src_decls else []
        except CallError:
            if strict:
                raise
            decls = []
            gate_ok = False
        fixed_decls = [d for d in decls if d[0] != "TEMP"]
        temp_decls = [d for d in decls if d[0] == "TEMP"]
        no_g1_text_names = False
        if ordinal_stl and key[0] in ("OB", "FB", "FC", "SFC", "SFB") and not ssb["text"]:
            fixed_decls, temp_decls = _synthesize_no_text_decls(
                lay["fixed_fields"], lay["temp_fields"], ssb.get("nodes")
            )
            no_g1_text_names = bool(fixed_decls or temp_decls)
        ok_f, f_bit, f_any, p_sub = (
            build_bit_index(lay["fixed_fields"], fixed_decls) if (decls or no_g1_text_names) else (False, {}, {}, {})
        )
        ok_t, t_bit, t_any, _ = (
            build_bit_index(lay["temp_fields"], temp_decls, allow_prefix=True)
            if (decls or no_g1_text_names)
            else (False, {}, {}, {})
        )
        synthetic = False
        if ordinal_stl and key[0] == "FB" and fixed_decls and len(fixed_decls) != len(lay["fixed_fields"]):
            # A stale group1 must not rename current MC7 via obsolete formals.
            fixed_decls = _ordinal_declarations(lay["fixed_fields"])
            if fixed_decls:
                synthetic, f_bit, f_any, p_sub = build_bit_index(lay["fixed_fields"], fixed_decls)
        inout_sub = (
            build_inout_sub_index(lay["fixed_fields"], fixed_decls, ssb.get("nodes"))
            if (fixed_decls and len(fixed_decls) == len(lay["fixed_fields"]))
            else {}
        )
        formal_specs = (
            build_formal_specs(lay["fixed_fields"], fixed_decls)
            if (fixed_decls and len(fixed_decls) == len(lay["fixed_fields"]))
            else []
        )
        multi_inst_names = (
            _collect_multi_inst_names(lay["fixed_fields"], fixed_decls)
            if (fixed_decls and len(fixed_decls) == len(lay["fixed_fields"]))
            else {}
        )
        formal_names = [d[1] for d in fixed_decls if d[0] in ("IN", "OUT", "IN_OUT", "RET_VAL")]
        fc_params = [d[1] for d in fixed_decls] if key[0] == "FC" else []
        _t1_blk, t2_blk = read_subblk_timestamps(raw_sub, ssb["slot"])
        block_idx[key] = {
            "synthetic_names": synthetic,
            "no_g1_text_names": no_g1_text_names,
            "f_bit": f_bit,
            "f_any": f_any,
            "t_bit": t_bit,
            "t_any": t_any,
            "param_sub": p_sub,
            "inout_sub": inout_sub,
            "multi_inst_names": multi_inst_names,
            "formal_names": formal_names,
            "formal_specs": formal_specs,
            "fc_params": fc_params,
            "gate_ok": gate_ok and ok_f,
            "mode": ssb["mode"],
            "t2": t2_blk,
        }
    # Missing DBs declared in YDBs as an instance of a live local FB/SFB (e.g.
    # KM68/KM69/V1710DDH/V1710EEH DB 78 : FB 14) inherit that FB/SFB's field map.
    for db_num, tkey in (sym_db_types or {}).items():
        if ("DB", db_num) in block_idx or tkey[0] not in ("FB", "SFB"):
            continue
        tinfo = block_idx.get(tkey)
        if tinfo and tinfo["gate_ok"] and tinfo["f_bit"]:
            block_idx[("DB", db_num)] = {
                "synthetic_names": False,
                "no_g1_text_names": False,
                "f_bit": tinfo["f_bit"],
                "f_any": tinfo["f_any"],
                "t_bit": {},
                "t_any": {},
                "param_sub": {},
                "inout_sub": {},
                "multi_inst_names": {},
                "formal_names": [],
                "formal_specs": [],
                "fc_params": [],
                "gate_ok": True,
                "mode": 10 if tkey[0] == "FB" else 11,
                "t2": b"",
            }
    return block_idx


def _render_call_network_stl(
    insns: list[dict],
    closed_envs: list[dict],
    calls: list[dict],
    binfo: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    f40: set[int],
    *,
    lang: str = "EN",
    conflict_ranges: list[tuple[int, int]] | None = None,
) -> list[str]:
    """Render STL statements for a network containing one or more reduced `CALL`s.

    Threads the PE-ICCAPX latching `0x40` explicit `OPN DB` state across `CALL`
    boundaries so stale shifted `group2` flags before or inside a `CALL` still
    unfold the next `OPN DB` pair accurately. Any unreduced `conflict_ranges`
    (timestamp conflict or missing callee) are emitted verbatim without OPN folding.
    """
    if closed_envs and len(closed_envs) == len(calls):
        stmts: list[str] = []
        env_by_start = {e["start_idx"]: (e, c) for e, c in zip(closed_envs, calls)}
        conflict_by_start = {rs: re for rs, re in (conflict_ranges or [])}
        i = 0
        n = len(insns)
        pending: list[dict] = []
        stmt_counter = 0
        pending_opn40 = False

        def flush_pending() -> None:
            nonlocal stmt_counter, pending_opn40
            if not pending:
                return
            seq, stmt_counter, pending_opn40 = fold_opn_db_stateful(
                reduce_param_macros(pending),
                f40,
                statement_offset=stmt_counter,
                pending_opn40=pending_opn40,
            )
            for ins in seq:
                line, _, _ = format_resolved_instruction(ins, binfo, block_idx, smap, l2_idx, lang=lang)
                stmts.append(line)
            pending.clear()

        while i < n:
            if i in env_by_start:
                flush_pending()
                env, call_obj = env_by_start[i]
                lbl = insns[i].get("auto_label")
                stmts.append(render_call_stl(call_obj, label=lbl))
                # reduce_call_record already removed disconnected pins.
                # A CALL boundary does not latch or leak Sub12 flag 0x40.
                pending_opn40 = False
                stmt_counter += 1 + len(call_obj["params"])
                i = env["end_idx"] + 1
            elif i in conflict_by_start:
                flush_pending()
                r_end = conflict_by_start[i]
                raw_env = insns[i : r_end + 1]
                for ins in raw_env:
                    line, _, _ = format_resolved_instruction(ins, binfo, block_idx, smap, l2_idx, lang=lang)
                    stmts.append(line)
                stmt_counter += len(raw_env)
                pending_opn40 = False
                i = r_end + 1
            else:
                pending.append(insns[i])
                i += 1
        flush_pending()
        return stmts
    return [render_call_stl(c) for c in calls]


def _restore_direct_inputs(call, cached, env, smap, lang):
    """Replace stale BOOL literals only with positional direct MC7 input pointers.

    For a closed BLD1 FC call the UC descriptors are in formal order. Require
    the current signature, no disconnected pins, and a one-to-one binding.
    Keep the cached value for inspection. Never interpret V scratch as I/O.
    """
    pins = call["params"]
    pointers = env["params_700b"]
    if (env["open_bld"] != 1 or env["uc_area"] != 12 or not call["used_live_ssb_formals"]
            or not len(pointers) == len(pins) == len(cached["params"])):
        return
    for pin, formal, ptr in zip(pins, cached["params"], pointers):
        actual = formal["actual"]
        if (formal["section"] != 1 or formal["type_code"] != 1
                or actual.get("area") != 10 or actual.get("type_code") != 1
                or actual.get("width") != 1 or ptr.get("area_byte") != 0x81):
            continue
        byte, bit = ptr["byte"], ptr["bit"]
        sym = smap.get((2, 1, byte, bit))
        pin["cached_actual"] = pin["actual"]
        pin["actual"] = f'"{sym}"' if sym else f"{'E' if lang == 'DE' else 'I'}{byte}.{bit}"
        pin.update(actual_area=2, actual_source="MC7_DIRECT_INPUT", pointer=dict(ptr))
    call["stl"] = render_call_stl(call)


def _recover_io_call(net, env, caller, block_idx, smap, lang):
    """Recover the verified AR2 SFC14/15 transfer pattern from current MC7.

    Only flat SSB structures without trustworthy declaration names qualify.
    Field ordinals count STRUCT members too, as in the F160411_ AWL oracle.
    Require all V pointers, ANY construction and return copy to agree. On any
    other shape leave the raw 70 0B descriptors to the normal fallback.
    """
    call = reduce_bytecode_call(env, smap, lang=lang)
    fn = env["uc_number"]
    if (env["uc_area"] != 14 or fn not in (14, 15) or caller.get("instance_mode") != 7
            or not caller.get("synthetic_names") or env["end_idx"] - env["start_idx"] != 20):
        return call
    seq = net[env["start_idx"]:env["end_idx"] + 1]
    raw = [x["raw_hex"] for x in seq]
    if len(raw) != 21 or any("auto_label" in x for x in seq[1:]):
        return call
    # TEMP offsets are bytes. RECORD uses a 10-byte ANY with BYTE elements.
    record, ret = (9, 7) if fn == 14 else (7, 17)
    expected = [(5, 0), (7, 0), (9 if fn == 14 else 17, 0)]
    if [(x.get("byte"), x.get("bit")) for x in env["params_700b"]] != expected or any(
            x.get("area_byte") != 0x87 for x in env["params_700b"]):
        return call
    if not (raw[:3] == ["1007", "41600004", "fe6f0000"] and raw[3].startswith("be5a")
            and raw[4:7] == ["7e660005", "30001002", f"7e66{record:04x}"]
            and raw[7].startswith("3003") and raw[8:11] == [
                f"7e66{record+2:04x}", "fb4d", f"7e66{record+4:04x}"]
            and raw[11].startswith("fe0a") and raw[12:15] == [
                "fe0d", "fe6b0000", f"7e67{record+6:04x}"]
            and raw[15].startswith(f"fb74{fn:04x}700b0008")
            and raw[16:18] == ["fe6b0000", f"7e62{ret:04x}"]
            and raw[18].startswith("20") and len(raw[18]) == 4
            and raw[19].startswith("7e46") and raw[20] == "1008"):
        return call
    addr, start, size = (int(raw[i][4:], 16) for i in (3, 11, 7))
    names = {}
    for bit, entries in caller["f_any"].items():
        for path, typ, bits in entries:
            if "." not in path:
                names[(path.rstrip("0123456789"), typ, bit, bits)] = "#" + path
    db, offset = int(raw[18][2:], 16), int(raw[19][4:], 16)
    dest = block_idx.get(("DB", db), {})
    entry = dest.get("f_bit", {}).get((offset * 8, 3))
    symbol = smap.get((5, 5, db, -1))
    target = f'"{symbol}".{entry[0]}' if symbol and entry and dest.get("gate_ok") else f"DB{db}.DBW{offset}"
    pins = {"LADDR": names.get(("IN", "WORD", addr, 16)), "RET_VAL": target,
            "RECORD": names.get(("STAT", "STRUCT", start, size * 8))}
    order = ["LADDR", "RET_VAL", "RECORD"] if fn == 14 else ["LADDR", "RECORD", "RET_VAL"]
    if not all(pins.values()) or block_idx.get(("SFC", fn), {}).get("formal_names") != order:
        return call
    call.update(
        source="mc7_io_transfer",
        total_raw_params=3,
        synthetic_field_names=True,
        params=[
            {
                "formal": k,
                "list1_name": k,
                "renamed_by_live_ssb": False,
                "actual": pins[k],
                "actual_source": "MC7_IO_TRANSFER",
                "actual_kind": "mc7_io_transfer",
                "actual_area": None,
                "actual_type_code": None,
            }
            for k in order
        ],
    )
    call["stl"] = render_call_stl(call)
    return call


def _read_code_block(
    kind: str,
    bnum: int,
    slot0: int,
    r0: dict,
    g1_raw: bytes | None,
    mc_c: bytes,
    ac_c: bytes,
    raw_sub: bytes,
    s_dbt: bytes,
    *,
    binfo: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    strict: bool,
    include_details: bool,
    include_stl: bool,
    resolve_operands: bool,
    lang: str,
) -> dict:
    m0 = number(r0["MC5LEN"] or "0")
    a0 = number(r0["ADDLEN"] or "0")
    mc5 = memo(s_dbt, number(r0["MC5CODE"] or "0"), m0) if m0 else b""
    add = memo(s_dbt, number(r0["ADDINFO"] or "0"), a0) if a0 else b""
    t1_g0, _t2_g0 = read_subblk_timestamps(raw_sub, slot0)

    try:
        dec = decode_block(mc5, add)
        if g1_raw is None:
            g1 = None
            g1_state = "NO_G1"
            g1_exact_eof = True
        else:
            g1 = parse_g1_addinfo(g1_raw, strict=True)
            g1_state = g1["state"]
            g1_exact_eof = g1["exact_eof"]

        has_l1_payload = False
        l1_fresh = False
        l2_fresh = False
        l2_blobs_count = 0
        l2_entries: list[dict] = []
        if g1 and g1["state"] == "EXTENDED":
            if any(g1["list1"]):
                has_l1_payload = True
                l1_fresh = g1["list1_t1"] == t1_g0
            if any(g1["list2"]):
                l2_fresh = g1["list2_t1"] == t1_g0
                l2_entries = parse_list2_blobs(g1["list2"])
                l2_blobs_count = sum(1 for b in g1["list2"] if b)
        l2_idx = index_list2(l2_entries) if l2_entries else {}

        opn_flags = parse_comment_opn_flags(mc_c, ac_c, len(dec["networks"]), strict=False)

        p700b_counts: Counter = Counter()
        bld_counts: Counter = Counter()
        macro_totals: Counter = Counter()
        l1_mc7_counts: Counter = Counter()
        list1_nets_count = 0
        list1_calls_count = 0
        list1_params_count = 0
        nested_bld11_total = 0
        warnings = [{"code": "SYNTHETIC_FB_FIELD_NAMES"}] if binfo.get("synthetic_names") and (
            include_details or include_stl) else []
        networks_out: list[dict] = []
        stl_out: list[dict] = []

        for ni, (net, f40) in enumerate(zip(dec["networks"], opn_flags)):
            for ins in net:
                if ins["call_params"] is not None:
                    p700b_counts["calls"] += 1
                    for w in ins["call_params"]:
                        d = decode_700b_descriptor(w)
                        p700b_counts["total"] += 1
                        if d["kind"] == "area_pointer":
                            p700b_counts[f"ptr_0x{d['area_byte']:02x}_{d['area_name']}"] += 1
                        else:
                            p700b_counts["typed_number_hi16"] += 1

            envs = extract_bld_call_envelopes(net)
            closed_envs = [e for e in envs if e["closed"]]
            for env in envs:
                bld_counts[f"{env['kind']}_{'closed' if env['closed'] else 'unclosed'}"] += 1
                if env["nested_bld11"]:
                    nested_bld11_total += env["nested_bld11"]
                    bld_counts["nested_bld11_copies"] += env["nested_bld11"]

            l1_blob = g1["list1"][ni] if (g1 and ni < len(g1["list1"])) else b""
            l1_calls = parse_list1_network(l1_blob) if l1_blob else []
            if l1_calls:
                list1_nets_count += 1
                list1_calls_count += len(l1_calls)
                list1_params_count += sum(len(c["params"]) for c in l1_calls)
                if not l1_fresh:
                    l1_mc7_counts["stale_list1_nets"] += 1
                else:
                    if len(l1_calls) != len(closed_envs):
                        raise CallError(
                            "LIST1_MC7_COUNT_MISMATCH",
                            f"{kind}{bnum} net {ni + 1}: l1={len(l1_calls)} bld={len(closed_envs)}",
                        )
                    l1_mc7_counts["fresh_nets_exact"] += 1
                    for lc, env in zip(l1_calls, closed_envs):
                        cal = lc["callee"]
                        if cal["kind"] == "va":
                            if env["open_bld"] not in (14, 16):
                                raise CallError(
                                    "LIST1_MC7_MULTIINST_MISMATCH",
                                    f"{kind}{bnum} net {ni + 1}: open_bld={env['open_bld']}",
                                )
                            l1_mc7_counts["fresh_multiinst_exact"] += 1
                        else:
                            if (env["uc_area"], env["uc_number"]) != (cal["area"], cal["addr"]):
                                raise CallError(
                                    "LIST1_MC7_CALLEE_MISMATCH",
                                    f"{kind}{bnum} net {ni + 1}: l1={(cal['area'], cal['addr'])} "
                                    f"vs uc={(env['uc_area'], env['uc_number'])}",
                                )
                            l1_mc7_counts["fresh_callee_exact"] += 1
            elif closed_envs:
                l1_mc7_counts["bytecode_only_nets"] += 1
                l1_mc7_counts["bytecode_only_calls"] += len(closed_envs)

            net_macros = count_raw_macros(net)
            for k, v in net_macros.items():
                macro_totals[k] += v

            if include_details or include_stl:
                resolved_calls: list[dict] = []
                active_envs: list[dict] = []
                conflict_ranges: list[tuple[int, int]] = []
                # Old list1 can refer to a different network after an edit.
                # Preserve raw entries in details but never replace unrelated MC7.
                compatible = len(l1_calls) == len(closed_envs) and all(
                    (env["open_bld"] in (14, 16) if lc["callee"]["kind"] == "va" else
                     (env["uc_area"], env["uc_number"]) == (lc["callee"]["area"], lc["callee"]["addr"]))
                    for lc, env in zip(l1_calls, closed_envs)
                )
                if l1_calls and not compatible:
                    warnings.append({"code": "STALE_LIST1_MC7_CONFLICT", "network": ni + 1})

                if l1_fresh and l1_calls and compatible:
                    active_envs = list(closed_envs)
                    resolved_calls = [
                        reduce_call_record(lc, binfo, block_idx, smap, l2_idx, lang=lang)
                        for lc in l1_calls
                    ]
                elif closed_envs:
                    for idx_env, env in enumerate(closed_envs):
                        if _is_call_timestamp_conflict(t1_g0, env, block_idx):
                            ck = CALL_KIND_BY_AREA.get(env["uc_area"], "BLK")
                            warnings.append({
                                "code": "CALL_TIMESTAMP_CONFLICT",
                                "network": ni + 1,
                                "callee": f"{ck}{env['uc_number']}",
                            })
                            conflict_ranges.append((env["start_idx"], env["end_idx"]))
                            continue
                        if not l1_calls and _is_call_callee_missing(env, block_idx):
                            ck = CALL_KIND_BY_AREA.get(env["uc_area"], "BLK")
                            warnings.append({
                                "code": "CALL_CALLEE_MISSING",
                                "network": ni + 1,
                                "callee": f"{ck}{env['uc_number']}",
                            })
                            conflict_ranges.append((env["start_idx"], env["end_idx"]))
                            continue
                        active_envs.append(env)
                        # When list1 is stale or absent, prefer exhaustive MC7 recovery
                        # over stale cached list1 pins or empty bytecode fallback.
                        rec = recover_mc7_fc_call(net, env, binfo, block_idx, smap, l2_idx, lang=lang)
                        if rec is None:
                            rec = recover_mc7_fb_call(net, env, binfo, block_idx, smap, l2_idx, lang=lang)
                        if rec is not None:
                            if l1_calls and compatible:
                                lc = l1_calls[idx_env]
                                rec["source"] = "list1"
                                rec["insn_idx"] = lc["insn_idx"]
                                rec["callee_t2_hex"] = lc["callee_t2_hex"]
                                rec["recovered_from_mc7"] = True
                                conn_lp = [
                                    lp for lp in lc["params"]
                                    if not (lp["actual"]["kind"] == "global" and lp["actual"]["area"] == 0)
                                ]
                                if len(conn_lp) == len(rec["params"]):
                                    renamed = 0
                                    for gp, lp in zip(rec["params"], conn_lp):
                                        gp["list1_name"] = lp["name"]
                                        is_ren = gp["formal"] != lp["name"]
                                        gp["renamed_by_live_ssb"] = is_ren
                                        if is_ren:
                                            renamed += 1
                                    rec["formal_live_ssb_renamed_count"] = renamed
                            resolved_calls.append(rec)
                        elif l1_calls and compatible:
                            lc = l1_calls[idx_env]
                            cur_call = reduce_call_record(lc, binfo, block_idx, smap, l2_idx, lang=lang)
                            _restore_direct_inputs(cur_call, lc, env, smap, lang)
                            if not cur_call["params"] and _is_verified_zero_param_call(net, env, block_idx):
                                cur_call["pins_verified"] = True
                            else:
                                cur_call["pins_verified"] = False
                                warnings.append({
                                    "code": "STALE_LIST1_PINS_UNVERIFIED",
                                    "network": ni + 1,
                                    "callee": cur_call["callee"],
                                })
                            resolved_calls.append(cur_call)
                        else:
                            cur_call = _recover_io_call(net, env, binfo, block_idx, smap, lang)
                            if cur_call["source"] == "bytecode_fallback":
                                if _is_verified_zero_param_call(net, env, block_idx):
                                    cur_call["pins_verified"] = True
                                else:
                                    warnings.append({
                                        "code": "CALL_PINS_UNVERIFIED",
                                        "network": ni + 1,
                                        "callee": cur_call["callee"],
                                    })
                            resolved_calls.append(cur_call)

                for call in resolved_calls:
                    for pin in call["params"]:
                        if pin["actual"] is None:
                            warnings.append({"code": "UNRESOLVED_CALL_PIN", "network": ni + 1,
                                             "formal": pin["formal"], "raw": pin["unresolved_operand"]})
                has_call = bool(resolved_calls)
                reduced_insns: list[dict] = []
                stmts: list[str] = []

                if has_call:
                    if include_stl:
                        stmts = _render_call_network_stl(
                            net,
                            active_envs,
                            resolved_calls,
                            binfo,
                            block_idx,
                            smap,
                            l2_idx,
                            f40,
                            lang=lang,
                            conflict_ranges=conflict_ranges,
                        )
                else:
                    if conflict_ranges:
                        # Inside an unreduced BLD CALL envelope (timestamp conflict),
                        # STEP 7 keeps explicit `OPN DB; <op> DB*` unfolded.
                        folded = []
                        pos_r = 0
                        stmt_r = 0
                        pend_r = False
                        for r_start, r_end in sorted(conflict_ranges):
                            if pos_r < r_start:
                                seg = reduce_param_macros(net[pos_r:r_start])
                                seg_f, stmt_r, pend_r = fold_opn_db_stateful(
                                    seg, f40, statement_offset=stmt_r, pending_opn40=pend_r
                                )
                                folded.extend(seg_f)
                            raw_env = net[r_start : r_end + 1]
                            folded.extend(raw_env)
                            stmt_r += len(raw_env)
                            pend_r = False
                            pos_r = r_end + 1
                        if pos_r < len(net):
                            seg = reduce_param_macros(net[pos_r:])
                            seg_f, stmt_r, pend_r = fold_opn_db_stateful(
                                seg, f40, statement_offset=stmt_r, pending_opn40=pend_r
                            )
                            folded.extend(seg_f)
                    else:
                        reduced = reduce_param_macros(net)
                        folded = fold_opn_db_with_flags(reduced, f40)
                    for ins in folded:
                        if resolve_operands:
                            line, resolved_op, src = format_resolved_instruction(
                                ins, binfo, block_idx, smap, l2_idx, lang=lang
                            )
                            if include_details:
                                item_ins = dict(ins)
                                item_ins["resolved_operand"] = resolved_op
                                item_ins["operand_source"] = src
                                reduced_insns.append(item_ins)
                            if include_stl:
                                stmts.append(line)
                        else:
                            if include_details:
                                reduced_insns.append(ins)
                            if include_stl:
                                mnem = ins["mnemonic_de"] if lang == "DE" else ins["mnemonic_en"]
                                op_str = format_operand(ins, lang=lang)
                                body = f"{mnem} {op_str}" if op_str else mnem
                                if "auto_label" in ins:
                                    body = f"{ins['auto_label']}: {body}"
                                stmts.append(body)

                if include_details:
                    networks_out.append({
                        "network": ni + 1,
                        "has_call": has_call,
                        "opn40_flags": sorted(f40),
                        "bld_envelopes": envs,
                        "list1_calls": l1_calls,
                        "calls": resolved_calls,
                        "macro_counts": dict(sorted(net_macros.items())),
                        "reduced_insns": reduced_insns,
                    })
                if include_stl and not (dec["addinfo"]["empty"] and mc5 == b"\x65\x00"):
                    stl_out.append({"network": ni + 1, "statements": stmts})

    except (CallError, MC7Error, Invalid) as exc:
        if strict:
            raise
        code = getattr(exc, "code", type(exc).__name__)
        return {
            "kind": kind,
            "number": bnum,
            "mc5_len": len(mc5),
            "networks_count": 0,
            "g1_addinfo_state": "CORRUPT",
            "g1_exact_eof": False,
            "g0_t1_hex": t1_g0.hex(),
            "list1_t1_hex": "",
            "list2_t1_hex": "",
            "has_list1_payload": False,
            "list1_fresh": False,
            "list2_fresh": False,
            "list1_nets_count": 0,
            "list1_calls_count": 0,
            "list1_params_count": 0,
            "list2_blobs_count": 0,
            "list2_entries_count": 0,
            "list3_count": 0,
            "bld_envelopes_counts": {},
            "nested_bld11_count": 0,
            "params_700b_counts": {},
            "list1_vs_mc7_counts": {},
            "macro_counts": {},
            "opn40_flags_count": 0,
            "diagnostics": [{"code": code, "detail": str(exc)}],
            "raw_mc5_hex": mc5.hex(),
            "raw_addinfo_hex": add.hex(),
            "raw_g1_addinfo_hex": g1_raw.hex() if g1_raw else "",
        }

    item: dict = {
        "kind": kind,
        "number": bnum,
        "mc5_len": dec["mc5_len"],
        "networks_count": len(dec["networks"]),
        "g1_addinfo_state": g1_state,
        "g1_exact_eof": g1_exact_eof,
        "g0_t1_hex": t1_g0.hex(),
        "list1_t1_hex": g1["list1_t1"].hex() if g1 else "",
        "list2_t1_hex": g1["list2_t1"].hex() if g1 else "",
        "has_list1_payload": has_l1_payload,
        "list1_fresh": l1_fresh,
        "list2_fresh": l2_fresh,
        "list1_nets_count": list1_nets_count,
        "list1_calls_count": list1_calls_count,
        "list1_params_count": list1_params_count,
        "list2_blobs_count": l2_blobs_count,
        "list2_entries_count": len(l2_entries),
        "list3_count": g1["list3_count"] if g1 else 0,
        "bld_envelopes_counts": dict(sorted(bld_counts.items())),
        "nested_bld11_count": nested_bld11_total,
        "params_700b_counts": dict(sorted(p700b_counts.items())),
        "list1_vs_mc7_counts": dict(sorted(l1_mc7_counts.items())),
        "macro_counts": dict(sorted(macro_totals.items())),
        "opn40_flags_count": sum(len(s) for s in opn_flags),
        "diagnostics": warnings,
    }
    if include_details:
        item["networks"] = networks_out
    if include_stl:
        item["stl"] = stl_out
    return item


def read_folder(
    folder: str | Path,
    *,
    smap: dict[tuple[int, int, int, int], str] | None = None,
    sym_by_name: dict[str, str] | None = None,
    sym_db_types: dict[int, tuple[str, int]] | None = None,
    strict: bool = True,
    include_details: bool = True,
    include_stl: bool = False,
    include_data_blocks: bool = False,
    resolve_operands: bool = True,
    lang: str = "EN",
    block_filter: tuple[str, int] | None = None,
) -> dict:
    """Read and reduce `CALL`s, macros, and operands for all code blocks in an offline folder."""
    folder_path = Path(folder)
    sym_map = smap or {}
    block_idx = (
        build_folder_index(
            folder_path,
            sym_by_name,
            strict=strict,
            ordinal_stl=True,
            sym_db_types=sym_db_types,
        )
        if resolve_operands
        else {}
    )

    parents = _slots(folder_path / "BAUSTEIN.DBF", {"ID", "TYP", "SUBBLOCKS"})
    subs = _slots(
        folder_path / "SUBBLK.DBF",
        {"OBJECTID", "SUBBLKTYP", "BLKNUMBER", "MC5CODE", "MC5LEN", "ADDINFO", "ADDLEN"},
    )
    raw_sub = (folder_path / "SUBBLK.DBF").read_bytes()
    p_dbt = (folder_path / "BAUSTEIN.DBT").read_bytes()
    s_dbt = (folder_path / "SUBBLK.DBT").read_bytes()

    blocks: list[dict] = []
    data_blocks: list[dict] = []

    for p in parents:
        if p is None:
            continue
        typ = number(p["TYP"])
        ptr = number(p["SUBBLOCKS"] or "0")
        if typ not in GROUPS or not ptr:
            continue
        kind, g1_typ = GROUPS[typ]
        links = bind(memo(p_dbt, ptr), number(p["ID"]), subs)
        is_data = kind in DATA_KINDS

        g1_raw: bytes | None = None
        if g1_typ in links:
            r1 = subs[links[g1_typ]]
            a1 = number(r1["ADDLEN"] or "0")
            g1_raw = memo(s_dbt, number(r1["ADDINFO"] or "0"), a1) if a1 else b""

        if is_data:
            if include_data_blocks:
                r_ref = subs[links[typ]] if typ in links else (subs[links[g1_typ]] if g1_typ in links else None)
                bnum = number(r_ref["BLKNUMBER"]) if r_ref is not None else number(p["ID"])
                # Filter on BLKNUMBER, not the database owner ID, just as for code.
                if block_filter is not None and (kind, bnum) != block_filter:
                    continue
                if g1_raw is None:
                    data_blocks.append({
                        "kind": kind,
                        "number": bnum,
                        "g1_addinfo_state": "NO_G1",
                        "g1_exact_eof": True,
                        "list3_count": 0,
                    })
                else:
                    g1 = parse_g1_addinfo(g1_raw, strict=strict)
                    data_blocks.append({
                        "kind": kind,
                        "number": bnum,
                        "g1_addinfo_state": g1["state"],
                        "g1_exact_eof": g1["exact_eof"],
                        "list3_count": g1["list3_count"],
                    })
            continue

        slot0 = links[typ]
        r0 = subs[slot0]
        bnum = number(r0["BLKNUMBER"])
        if block_filter is not None and (kind, bnum) != block_filter:
            continue

        mc_c = ac_c = b""
        ctyp = COMMENT_SUBBLK.get(kind)
        if ctyp in links:
            rc = subs[links[ctyp]]
            mc_len = number(rc["MC5LEN"] or "0")
            ac_len = number(rc["ADDLEN"] or "0")
            mc_c = memo(s_dbt, number(rc["MC5CODE"] or "0"), mc_len) if mc_len else b""
            ac_c = memo(s_dbt, number(rc["ADDINFO"] or "0"), ac_len) if ac_len else b""

        binfo = with_instance_mode(block_idx.get((kind, bnum), _EMPTY_BINFO), kind, r0)
        blocks.append(
            _read_code_block(
                kind,
                bnum,
                slot0,
                r0,
                g1_raw,
                mc_c,
                ac_c,
                raw_sub,
                s_dbt,
                binfo=binfo,
                block_idx=block_idx,
                smap=sym_map,
                strict=strict,
                include_details=include_details,
                include_stl=include_stl,
                resolve_operands=resolve_operands,
                lang=lang,
            )
        )

    blocks.sort(key=lambda b: (b["kind"], b["number"]))
    out: dict = {"folder": folder_path.name, "blocks": blocks}
    if include_data_blocks:
        data_blocks.sort(key=lambda b: (b["kind"], b["number"]))
        out["data_blocks"] = data_blocks
    return out


def read_block(
    folder: str | Path,
    kind: str,
    blk_number: int,
    *,
    smap: dict[tuple[int, int, int, int], str] | None = None,
    sym_by_name: dict[str, str] | None = None,
    sym_db_types: dict[int, tuple[str, int]] | None = None,
    strict: bool = True,
    include_details: bool = True,
    include_stl: bool = True,
    resolve_operands: bool = True,
    lang: str = "EN",
) -> dict:
    """Read and reduce a single executable block `(kind, blk_number)` in an offline folder."""
    report = read_folder(
        folder,
        smap=smap,
        sym_by_name=sym_by_name,
        sym_db_types=sym_db_types,
        strict=strict,
        include_details=include_details,
        include_stl=include_stl,
        resolve_operands=resolve_operands,
        lang=lang,
        block_filter=(kind.upper(), blk_number),
    )
    if len(report["blocks"]) != 1:
        raise CallError("BLOCK_NOT_FOUND", f"{kind.upper()}{blk_number} in {folder}")
    return report["blocks"][0]
