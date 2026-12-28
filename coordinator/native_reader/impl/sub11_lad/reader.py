"""Offline read-only folder and block LAD/FBD tree reader for Subsystem 11 (SPEC G01-G10).

Algorithm provenance (`PE-ICCAPX`, read-only RE, `research/LAD_11_01/SPEC.md` `G01`..`G10`):
- Storage invariant (`G01`): `LAD` (`BLKLANG=2`), `FBD` (`3`), `F-LAD` (`32`), `F-FBD` (`33/39`)
  have no separate graphical `SUBBLKTYP` on disk; canonical LAD+FBD trees are built from
  `group0` (`MC5CODE` + `ADDINFO`), `group1` (`SSB` + `list1`/`list2`), and `group2`
  (comments, `0x40` explicit `OPN DB` flags, fresh `g2.T1 == g0.T1` user jump labels).
- Byte-aligned `TEMP` boundary (`G04`, `PE-ICCAPX FUN_1001240d / FUN_1007b72d`): compiler
  scratch `L_tmp` bits begin at `((max_temp_end_bit + 7) // 8) * 8` (8-bit aligned, not
  16-bit image alignment).
- `group2` explicit `OPN DB` (`0x40`) statement counter (`G03`): each `CALL` consumes
  `1 + connected_params` statement indices in `group2`.

Uses only Python stdlib and accepted `impl.sub06_ssb`, `impl.sub07_layout`,
`impl.sub08_deps`, `impl.sub09_mc7`, `impl.sub10_call`, `impl.sub12_sources`.
Zero imports from `research/` and zero embedded proprietary DLL binary tables.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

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
from coordinator.native_reader.impl.sub08_deps import read_subblk_timestamps
from coordinator.native_reader.impl.sub09_mc7 import MC7Error, decode_block, format_operand
from coordinator.native_reader.impl.sub10_call import (
    CALL_KIND_BY_AREA,
    CallError,
    build_folder_index,
    extract_bld_call_envelopes,
    fold_opn_db_stateful,
    fold_opn_db_with_flags,
    format_resolved_instruction,
    index_list2,
    parse_comment_opn_flags,
    parse_g1_addinfo,
    parse_list1_network,
    parse_list2_blobs,
    reduce_bytecode_call,
    reduce_param_macros,
    resolve_call_formal_names,
    resolve_list1_operand,
)
from coordinator.native_reader.impl.sub10_call.reduce import with_instance_mode
from coordinator.native_reader.impl.sub12_sources import (
    BLKLANG_NAMES,
    G2_SUBBLK_BY_KIND,
    SrcError,
    decode_header_metadata,
    parse_g2_addinfo,
    resolve_user_jump_labels,
)

from .engine import (
    STATUS_AREAS,
    AlistStmt,
    check_idempotence,
    check_roundtrip,
    emit_alist,
    normalization_rule,
    reparse_network,
)
from .model import LADError, TreeNode

EXECUTABLE_KINDS = ("OB", "FB", "FC")
_FORMAL_SECTIONS = frozenset({"IN", "OUT", "IN_OUT", "RET_VAL"})

_NO_OPERAND_OPS = frozenset({
    0x67, 0x68, 0x69,
    0x86, 0x87, 0x88, 0x89, 0x8A, 0x8B, 0x8C, 0x8D,
    0x93, 0x94, 0x95, 0x96, 0x97, 0x98,
    0x99, 0x9A, 0x9B, 0xA5, 0xA8, 0xA9,
    0xB0, 0xB1, 0xB2, 0xB3, 0xB4, 0xB5, 0xB6, 0xB7, 0xB8, 0xB9,
    0xBA, 0xBB, 0xBC, 0xBD, 0xBE, 0xBF,
    0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC8, 0xC9, 0xCA, 0xCB, 0xCC,
    0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0xDA,
    0xDF, 0xE0, 0xE1, 0xE2,
    0xE7, 0xE8, 0xE9, 0xEA, 0xEB, 0xEC, 0xED, 0xEE,
    0xF1, 0xF2, 0xF3, 0xF4,
})

_EMPTY_BINFO: dict[str, Any] = {
    "f_bit": {},
    "f_any": {},
    "t_bit": {},
    "t_any": {},
    "param_sub": {},
    "inout_sub": {},
    "formal_names": [],
    "fc_params": [],
    "gate_ok": False,
    "mode": 0,
    "temp_bits": 0,
    "formal_specs": [],
    "multi_inst_targets": {},
    "block_fc_params": set(),
}


def _collect_multi_inst_targets(fields: list[dict], out: dict[int, tuple[str, int]]) -> None:
    """Map abs_bit_offset -> (kind, block_num) for multi-instance FB/SFB STAT fields."""
    for lf in fields:
        rt = lf.get("ref_type")
        tgt = lf.get("target")
        abo = lf.get("abs_bit_offset")
        if rt in ("FB", "SFB") and isinstance(tgt, int) and isinstance(abo, int):
            out[abo] = (rt, tgt)
        sub = lf.get("fields")
        if sub:
            _collect_multi_inst_targets(sub, out)


def build_folder_context(
    folder: str | Path,
    smap: dict[tuple[int, int, int, int], str] | None = None,
    sym_by_name: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Load Sub06/Sub07/Sub08/Sub10 folder metadata required for LAD/FBD `reparse_network`."""
    folder_path = Path(folder)
    smap_eff = smap or {}
    sym_eff = sym_by_name or {}
    ssb_blocks = {(b["kind"], b["number"]): b for b in read_ssb_folder(folder_path)}
    block_idx = build_folder_index(folder_path, sym_eff, strict=False)

    for key, ssb in ssb_blocks.items():
        if key[0] == "UDT":
            continue
        lay = compute_layout(ssb)
        binfo = block_idx.get(key)
        if binfo is None:
            continue
        tfs = lay["temp_fields"]
        raw_temp_end = max((f["bit_offset"] + f["bit_size"] for f in tfs), default=0)
        # PE-ICCAPX FUN_1001240d / FUN_1007b72d: compiler scratch L-bits begin at 8-bit TEMP end
        binfo["temp_bits"] = ((raw_temp_end + 7) // 8) * 8

        formal_specs: list[dict[str, Any]] = []
        block_fc_params: set[int] = set()
        fc_idx = 0
        for lf in lay["fixed_fields"]:
            sec = lf.get("section", "")
            if sec in _FORMAL_SECTIONS:
                ltype = lf.get("type", "")
                is_bool_in = (sec == "IN") and (ltype == "BOOL") and not lf.get("inout_pointer")
                formal_specs.append({
                    "section": sec,
                    "type": ltype,
                    "is_bool_in": is_bool_in,
                })
            if key[0] == "FC":
                if lf.get("section") == "IN" and lf.get("type") == "BLOCK_FC":
                    block_fc_params.add(fc_idx)
                fc_idx += 1
        binfo["formal_specs"] = formal_specs
        binfo["block_fc_params"] = block_fc_params

        multi_targets: dict[int, tuple[str, int]] = {}
        _collect_multi_inst_targets(lay["fixed_fields"], multi_targets)
        binfo["multi_inst_targets"] = multi_targets

    return {
        "folder": folder_path,
        "smap": smap_eff,
        "sym_by_name": sym_eff,
        "ssb_blocks": ssb_blocks,
        "block_idx": block_idx,
    }


def _apply_resolved_labels(net: list[dict], tgt_to_lbl: dict[int, str]) -> list[dict]:
    out: list[dict] = []
    for ins in net:
        copy = dict(ins)
        if "auto_label" in copy:
            copy["auto_label"] = tgt_to_lbl.get(copy["offset"], copy["auto_label"])
        if "jump" in copy:
            j = dict(copy["jump"])
            j["resolved_label"] = tgt_to_lbl.get(j["target_byte"], j["auto_label"])
            copy["jump"] = j
        out.append(copy)
    return out


def _ins_is_indirect(ins: dict, src: str) -> bool:
    if ins["mode"] <= 3:
        return False
    if ins.get("macro") is not None:
        return False
    if src in ("direct_di", "list2_missing_udt", "direct_fb_param_ref"):
        return False
    return True


def _is_uc_cc_valid(
    ins: dict,
    src: str,
    binfo: dict[str, Any],
    block_idx: dict[tuple[str, int], dict],
) -> bool:
    """PE-ICCAPX FUN_1007af4b: parameterless FC/SFC or IN BLOCK_FC parameter."""
    mode = ins["mode"]
    area = ins["area"]
    if mode == 1 and area in (12, 14):
        ckey = (CALL_KIND_BY_AREA[area], ins["val_lo"])
        cinfo = block_idx.get(ckey)
        if cinfo is None:
            return area == 14
        return len(cinfo["formal_names"]) == 0
    if mode in (2, 3) and src == "direct_fc_param":
        pidx = (ins["val_lo"] >> 1) - 1
        return pidx in binfo.get("block_fc_params", set())
    if src == "direct_fb_param_ref":
        ent = binfo["f_bit"].get((ins["val_lo"] * 8, 3))
        return bool(ent and ent[1] == "BLOCK_FC")
    return False


def _ins_to_alist_stmt(
    ins: dict,
    binfo: dict[str, Any],
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
) -> AlistStmt:
    op = ins["op"]
    area = ins["area"]
    width = ins["width"]
    mode = ins["mode"]
    lbl = ins.get("auto_label")

    if area == 0x10 and "jump" in ins:
        jt = ins["jump"].get("resolved_label") or ins["jump"]["auto_label"]
        mnem = ins["mnemonic_de"] if lang == "DE" else ins["mnemonic_en"]
        return AlistStmt(
            op=op,
            area=area,
            has_operand=False,
            label=lbl,
            jump_target=jt,
            raw_text=f"{mnem} {jt}",
        )

    if op == 0x8E:
        arg = ins["val_lo"]
        return AlistStmt(
            op=op,
            area=area,
            has_operand=False,
            label=lbl,
            bld_arg=arg,
            raw_text=f"BLD {arg}",
        )
    if op == 0xEF:
        arg = ins["val_lo"]
        return AlistStmt(
            op=op,
            area=area,
            has_operand=False,
            label=lbl,
            nop_arg=arg,
            raw_text=f"NOP {arg}",
        )

    mnem = ins["mnemonic_de"] if lang == "DE" else ins["mnemonic_en"]
    if op in _NO_OPERAND_OPS and (area == 0 or op in (0x67, 0x68, 0x69)):
        return AlistStmt(op=op, area=area, has_operand=False, label=lbl, raw_text=mnem)

    if mode == 0 and area in STATUS_AREAS:
        return AlistStmt(
            op=op,
            area=area,
            has_operand=False,
            label=lbl,
            raw_text=f"{mnem} {format_operand(ins, lang=lang)}",
        )
    if mode == 0 and area == 0 and op in (0x03, 0x05):
        return AlistStmt(op=op, area=0, has_operand=False, label=lbl, raw_text=mnem)

    line, resolved, src = format_resolved_instruction(ins, binfo, block_idx, smap, l2_idx, lang=lang)
    op_str = resolved if resolved is not None else format_operand(ins, lang=lang)
    has_op = bool(op_str)

    is_local = src in (
        "direct_temp",
        "direct_di",
        "direct_fc_param",
        "direct_fb_param_ref",
        "list2_missing_udt",
        "macro_bld5",
        "macro_bld18",
        "macro_ttak",
        "macro_tar2",
    )
    is_indir = _ins_is_indirect(ins, src)

    l_bit_offset: int | None = None
    if area == 7 and width == 1 and mode == 1 and not is_local:
        l_bit_offset = ins["val_lo"] * 8 + ins["val_hi"]

    if l_bit_offset is not None:
        op_key: tuple[Any, ...] | None = ("L_BIT", l_bit_offset)
    elif has_op:
        op_key = ("TEXT", op_str)
    else:
        op_key = None

    uc_cc_ok = _is_uc_cc_valid(ins, src, binfo, block_idx) if op in (0x40, 0x41) else False

    return AlistStmt(
        op=op,
        operand=op_str if has_op else None,
        operand_key=op_key,
        area=area,
        has_operand=has_op,
        is_local=is_local,
        is_indirect=is_indir,
        l_bit_offset=l_bit_offset,
        label=lbl,
        uc_cc_valid=uc_cc_ok,
        raw_text=line,
    )


def _build_call_stmt(
    lc: dict | None,
    env: dict,
    env_label: str | None,
    binfo: dict[str, Any],
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
) -> AlistStmt:
    temp_bits = int(binfo.get("temp_bits", 0))

    if lc is None:
        bc = reduce_bytecode_call(env, smap, lang=lang)
        callee_kind = CALL_KIND_BY_AREA.get(env["uc_area"], "")
        if not callee_kind and env["open_bld"] in (14, 16):
            callee_kind = "FB"
        call_info: dict[str, Any] = {
            "source": "bytecode_fallback",
            "callee_kind": callee_kind,
            "callee": bc["callee"],
            "instance_db": bc["instance_db"],
            "params": [],
        }
        return AlistStmt(
            op=0x40,
            operand=bc["callee"],
            operand_key=("TEXT", bc["callee"]) if bc["callee"] else None,
            area=env["uc_area"] or 0,
            has_operand=bool(bc["callee"]),
            label=env_label,
            call_info=call_info,
            raw_text=bc["stl"],
        )

    cal = lc["callee"]
    callee_text = resolve_list1_operand(cal, binfo, block_idx, smap, l2_idx, lang=lang)
    inst_text = resolve_list1_operand(lc["inst_db"], binfo, block_idx, smap, l2_idx, lang=lang)

    callee_kind = ""
    callee_key: tuple[str, int] | None = None
    if cal["kind"] == "global" and cal["area"] in CALL_KIND_BY_AREA:
        callee_kind = CALL_KIND_BY_AREA[cal["area"]]
        callee_key = (callee_kind, cal["addr"])
    elif cal["kind"] == "va":
        boff = cal["off1"] + cal["off2"]
        tgt = binfo.get("multi_inst_targets", {}).get(boff)
        if tgt is not None:
            callee_kind, cnum = tgt
            callee_key = (callee_kind, cnum)
        else:
            callee_kind = "FB"

    formals, used_live = resolve_call_formal_names(lc, block_idx)
    cinfo = block_idx.get(callee_key) if callee_key is not None else None
    formal_specs = cinfo.get("formal_specs", []) if cinfo is not None else []
    specs_match = len(formal_specs) == len(lc["params"])

    params_out: list[dict[str, Any]] = []
    for idx, (formal_name, lp) in enumerate(zip(formals, lc["params"])):
        actual_raw = lp["actual"]
        connected = not (actual_raw["kind"] == "global" and actual_raw["area"] == 0)
        is_bool_in = bool(formal_specs[idx]["is_bool_in"]) if specs_match else False

        actual_text: str | None = None
        actual_key: tuple[Any, ...] | None = None
        is_comp_temp = False

        if connected:
            actual_text = resolve_list1_operand(actual_raw, binfo, block_idx, smap, l2_idx, lang=lang)
            if actual_raw["kind"] == "global" and actual_raw["area"] == 7 and actual_raw["width"] == 1:
                addr = actual_raw["addr"]
                l_bit = (addr & 0xFFFF) * 8 + ((addr >> 16) & 7)
                actual_key = ("L_BIT", l_bit)
                is_comp_temp = l_bit >= temp_bits
                if not specs_match:
                    is_bool_in = is_comp_temp
            elif actual_text:
                actual_key = ("TEXT", actual_text)

        params_out.append({
            "formal": formal_name,
            "actual": actual_text,
            "connected": connected,
            "is_bool_in": is_bool_in,
            "actual_key": actual_key,
            "is_compiler_temp": is_comp_temp,
        })

    call_info = {
        "source": "list1",
        "callee_kind": callee_kind,
        "callee": callee_text,
        "instance_db": inst_text,
        "used_live_ssb_formals": used_live,
        "params": params_out,
    }
    uc_valid = callee_kind in ("FC", "SFC") and len(params_out) == 0
    return AlistStmt(
        op=0x40,
        operand=callee_text,
        operand_key=("TEXT", callee_text) if callee_text else None,
        area=cal.get("area", 0) if cal["kind"] == "global" else 13,
        has_operand=bool(callee_text),
        label=env_label,
        call_info=call_info,
        uc_cc_valid=uc_valid,
        raw_text=f"CALL {callee_text}" + (f", {inst_text}" if inst_text else ""),
    )


def build_network_alist(
    net_insns: list[dict],
    *,
    tgt_to_lbl: dict[int, str],
    l1_calls: list[dict],
    f40: set[int],
    binfo: dict[str, Any],
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    lang: str = "EN",
) -> list[AlistStmt]:
    """Convert one decoded MC7 network into a reduced `list[AlistStmt]`."""
    labeled = _apply_resolved_labels(net_insns, tgt_to_lbl)
    envs = extract_bld_call_envelopes(labeled)
    closed_envs = [e for e in envs if e["closed"]]

    if closed_envs:
        use_l1 = bool(l1_calls) and len(l1_calls) == len(closed_envs)
        env_by_start: dict[int, tuple[dict, dict | None]] = {
            e["start_idx"]: (e, (l1_calls[idx] if use_l1 else None))
            for idx, e in enumerate(closed_envs)
        }
        stmts: list[AlistStmt] = []
        pending: list[dict] = []
        stmt_counter = 0
        pending_opn40 = False

        def flush_pending() -> None:
            nonlocal stmt_counter, pending_opn40
            if not pending:
                return
            reduced = reduce_param_macros(pending)
            folded, stmt_counter, pending_opn40 = fold_opn_db_stateful(
                reduced, f40, statement_offset=stmt_counter, pending_opn40=pending_opn40
            )
            for ins in folded:
                stmts.append(_ins_to_alist_stmt(ins, binfo, block_idx, smap, l2_idx, lang=lang))
            pending.clear()

        i = 0
        n = len(labeled)
        while i < n:
            if i in env_by_start:
                flush_pending()
                env, lc = env_by_start[i]
                env_lbl = labeled[i].get("auto_label")
                call_stmt = _build_call_stmt(lc, env, env_lbl, binfo, block_idx, smap, l2_idx, lang=lang)
                stmts.append(call_stmt)
                n_conn = sum(
                    1 for p in (call_stmt.call_info or {}).get("params", []) if p.get("connected", True)
                )
                pending_opn40 = False
                stmt_counter += 1 + n_conn
                i = env["end_idx"] + 1
            else:
                pending.append(labeled[i])
                i += 1
        flush_pending()
        return stmts

    reduced = reduce_param_macros(labeled)
    folded = fold_opn_db_with_flags(reduced, f40)
    return [_ins_to_alist_stmt(ins, binfo, block_idx, smap, l2_idx, lang=lang) for ins in folded]


def _walk_tree_stats(node: TreeNode, cat_hist: Counter, op_hist: Counter) -> None:
    cat_hist[node.category] += 1
    op_hist[node.op_name] += 1
    for ch in node.children:
        _walk_tree_stats(ch, cat_hist, op_hist)


def _count_net_markers(stmts: list[AlistStmt], marker_counts: Counter) -> None:
    for s in stmts:
        if s.op == 0x8E and s.bld_arg in (100, 101, 102, 103):
            marker_counts[f"BLD_{s.bld_arg}"] += 1
        elif s.op == 0xEF:
            marker_counts[f"NOP_{s.nop_arg if s.nop_arg is not None else 0}"] += 1


def read_folder(
    folder: str | Path,
    *,
    ctx: dict[str, Any] | None = None,
    smap: dict[tuple[int, int, int, int], str] | None = None,
    sym_by_name: dict[str, str] | None = None,
    lang: str = "EN",
    strict: bool = True,
    include_trees: bool = False,
    include_alist: bool = False,
    verify_roundtrip: bool = False,
    block_filter: tuple[str, int] | None = None,
) -> dict[str, Any]:
    """Read and reparse all executable user blocks (`OB`/`FB`/`FC`) in an offline folder."""
    folder_path = Path(folder)
    if ctx is None:
        ctx = build_folder_context(folder_path, smap=smap, sym_by_name=sym_by_name)
    smap_eff = ctx["smap"]
    block_idx = ctx["block_idx"]

    parents = _slots(folder_path / "BAUSTEIN.DBF", {"ID", "TYP", "SUBBLOCKS"})
    subs = _slots(
        folder_path / "SUBBLK.DBF",
        {
            "OBJECTID", "SUBBLKTYP", "BLKNUMBER", "MC5CODE", "MC5LEN", "ADDINFO", "ADDLEN",
            "USERNAME", "BLOCKFNAME", "BLOCKNAME", "VERSION", "BLKLANG", "ATTRIBUTE", "PASSWORD", "AGRESERVED",
        },
    )
    raw_sub = (folder_path / "SUBBLK.DBF").read_bytes()
    p_dbt = (folder_path / "BAUSTEIN.DBT").read_bytes()
    s_dbt = (folder_path / "SUBBLK.DBT").read_bytes()

    stubs_by_kind: Counter = Counter()
    items: list[tuple[str, int, int, int, dict[int, int]]] = []
    for p in parents:
        if p is None:
            continue
        typ = number(p["TYP"])
        ptr = number(p["SUBBLOCKS"] or "0")
        if typ not in GROUPS or not ptr:
            continue
        kind, g1_typ = GROUPS[typ]
        if kind in ("SFC", "SFB"):
            stubs_by_kind[kind] += 1
            continue
        if kind not in EXECUTABLE_KINDS:
            continue
        links = bind(memo(p_dbt, ptr), number(p["ID"]), subs)
        if typ not in links:
            continue
        bnum = number(subs[links[typ]]["BLKNUMBER"])
        if block_filter is not None and (kind, bnum) != block_filter:
            continue
        items.append((kind, bnum, typ, g1_typ, links))

    items.sort(key=lambda x: (x[0], x[1]))
    blocks_out: list[dict[str, Any]] = []

    for kind, bnum, typ, g1_typ, links in items:
        slot0 = links[typ]
        r0 = subs[slot0]
        blklang_raw = number(r0["BLKLANG"] or "0")
        blklang_name = BLKLANG_NAMES.get(blklang_raw, f"UNK_{blklang_raw}")
        header = decode_header_metadata(
            kind,
            username=r0["USERNAME"] or "",
            blockfname=r0["BLOCKFNAME"] or "",
            blockname=r0["BLOCKNAME"] or "",
            version_raw=number(r0["VERSION"] or "0"),
            blklang_raw=blklang_raw,
            attribute_raw=number(r0["ATTRIBUTE"] or "0"),
            password_raw=number(r0["PASSWORD"] or "0"),
            agreserved_raw=number(r0["AGRESERVED"] or "0"),
        )
        m0 = number(r0["MC5LEN"] or "0")
        a0 = number(r0["ADDLEN"] or "0")
        mc5 = b""
        add = b""
        try:
            mc5 = memo(s_dbt, number(r0["MC5CODE"] or "0"), m0) if m0 else b""
            add = memo(s_dbt, number(r0["ADDINFO"] or "0"), a0) if a0 else b""
            t1_g0, _ = read_subblk_timestamps(raw_sub, slot0)
            g1 = None
            l2_idx: dict[tuple[int, int, int, int], str] = {}
            if g1_typ in links:
                r1 = subs[links[g1_typ]]
                a1 = number(r1["ADDLEN"] or "0")
                g1_raw = memo(s_dbt, number(r1["ADDINFO"] or "0"), a1) if a1 else b""
                if g1_raw:
                    g1 = parse_g1_addinfo(g1_raw, strict=True)
                    if g1["state"] == "EXTENDED" and any(g1["list2"]):
                        l2_idx = index_list2(parse_list2_blobs(g1["list2"]))

            g2_typ = G2_SUBBLK_BY_KIND.get(kind)
            mc_c = ac_c = b""
            g2_labels: list[str] = []
            g2_t1_match = False
            if g2_typ in links:
                slot2 = links[g2_typ]
                r2 = subs[slot2]
                ml2 = number(r2["MC5LEN"] or "0")
                al2 = number(r2["ADDLEN"] or "0")
                mc_c = memo(s_dbt, number(r2["MC5CODE"] or "0"), ml2) if ml2 else b""
                ac_c = memo(s_dbt, number(r2["ADDINFO"] or "0"), al2) if al2 else b""
                t1_g2, _ = read_subblk_timestamps(raw_sub, slot2)
                g2_t1_match = t1_g0 == t1_g2
                if ac_c:
                    g2_labels = parse_g2_addinfo(ac_c)["labels"]

            dec = decode_block(mc5, add)
            tgt_to_lbl = resolve_user_jump_labels(dec["jumps"], g2_labels, timestamps_match=g2_t1_match)
            opn_flags = parse_comment_opn_flags(mc_c, ac_c, len(dec["networks"]), strict=False)
            binfo = with_instance_mode(block_idx.get((kind, bnum), _EMPTY_BINFO), kind, r0)
            temp_bits = int(binfo.get("temp_bits", 0))

            converted = 0
            stl_fallback = 0
            rt_exact = 0
            rt_norm = 0
            rt_errors = []
            idem_ok = 0
            idem_fail = 0
            cat_hist: Counter = Counter()
            op_hist: Counter = Counter()
            fb_codes: Counter = Counter()
            marker_counts: Counter = Counter()
            nets_out: list[dict[str, Any]] = []
            alists_out: list[list[AlistStmt]] = []

            for ni, (net, f40) in enumerate(zip(dec["networks"], opn_flags), 1):
                l1_blob = g1["list1"][ni - 1] if (g1 and g1["state"] == "EXTENDED" and ni - 1 < len(g1["list1"])) else b""
                l1_calls = parse_list1_network(l1_blob) if l1_blob else []
                stmts = build_network_alist(
                    net,
                    tgt_to_lbl=tgt_to_lbl,
                    l1_calls=l1_calls,
                    f40=f40,
                    binfo=binfo,
                    block_idx=block_idx,
                    smap=smap_eff,
                    l2_idx=l2_idx,
                    lang=lang,
                )
                _count_net_markers(stmts, marker_counts)
                if include_alist:
                    alists_out.append(stmts)

                res = reparse_network(stmts, declared_temp_bits=temp_bits)
                net_entry: dict[str, Any] | None = None
                if include_trees:
                    net_entry = res.to_dict(include_tree=True)
                    net_entry["network"] = ni

                if res.ok and res.root is not None:
                    converted += 1
                    _walk_tree_stats(res.root, cat_hist, op_hist)
                    if verify_roundtrip:
                        em = emit_alist(res.root)
                        ok_rt, msg_rt = check_roundtrip(stmts, em, declared_temp_bits=temp_bits)
                        rule = None
                        if ok_rt:
                            rt_exact += 1
                        else:
                            rule = normalization_rule(stmts, em, declared_temp_bits=temp_bits)
                            if rule:
                                rt_norm += 1
                            else:
                                detail = f"{kind}{bnum} N{ni}: {msg_rt}"
                                if strict:
                                    raise LADError("ROUNDTRIP_FAILED", detail)
                                rt_errors.append({"code": "ROUNDTRIP_FAILED", "detail": detail})
                        ok_id, msg_id = check_idempotence(res.root, declared_temp_bits=temp_bits)
                        if ok_id:
                            idem_ok += 1
                        else:
                            idem_fail += 1
                            if strict:
                                raise LADError("IDEMPOTENCE_FAILED", f"{kind}{bnum} N{ni}: {msg_id}")
                        if net_entry is not None:
                            net_entry["roundtrip_exact"] = ok_rt
                            if not ok_rt:
                                net_entry["roundtrip_note"] = msg_rt
                                net_entry["normalization_rule"] = rule
                            net_entry["idempotent"] = ok_id
                else:
                    stl_fallback += 1
                    fb_codes[res.error_code or "ERR"] += 1

                if net_entry is not None:
                    nets_out.append(net_entry)

            blk_obj: dict[str, Any] = {
                "kind": kind,
                "number": bnum,
                "blklang_raw": blklang_raw,
                "blklang": blklang_name,
                "header": header,
                "subblk_types": sorted(links.keys()),
                "temp_bits": temp_bits,
                "networks_count": len(dec["networks"]),
                "converted_count": converted,
                "stl_fallback_count": stl_fallback,
                "markers": dict(sorted(marker_counts.items())),
                "categories": {str(k): v for k, v in sorted(cat_hist.items())},
                "ops_histogram": dict(sorted(op_hist.items())),
                "fallback_codes": dict(sorted(fb_codes.items())),
                "diagnostics": [],
            }
            if verify_roundtrip:
                blk_obj["roundtrip_exact_count"] = rt_exact
                blk_obj["roundtrip_normalized_count"] = rt_norm
                blk_obj["roundtrip_failed_count"] = len(rt_errors)
                blk_obj["diagnostics"].extend(rt_errors)
                blk_obj["idempotent_ok_count"] = idem_ok
                blk_obj["idempotent_fail_count"] = idem_fail
            if include_trees:
                blk_obj["networks"] = nets_out
            if include_alist:
                blk_obj["_alists"] = alists_out
            blocks_out.append(blk_obj)
        except (LADError, CallError, MC7Error, SrcError, Invalid) as exc:
            if strict:
                raise
            code = getattr(exc, "code", type(exc).__name__)
            blocks_out.append({
                "kind": kind,
                "number": bnum,
                "blklang_raw": blklang_raw,
                "blklang": blklang_name,
                "header": header,
                "subblk_types": sorted(links.keys()),
                "temp_bits": 0,
                "networks_count": 0,
                "converted_count": 0,
                "stl_fallback_count": 0,
                "markers": {},
                "categories": {},
                "ops_histogram": {},
                "fallback_codes": {},
                "diagnostics": [{"code": code, "detail": str(exc)}],
                "raw_mc5_hex": mc5.hex(),
                "raw_addinfo_hex": add.hex(),
            })

    return {
        "folder": str(folder_path),
        "stubs_by_kind": dict(sorted(stubs_by_kind.items())),
        "blocks": blocks_out,
    }


def read_block(
    folder: str | Path,
    kind: str,
    number_val: int,
    *,
    ctx: dict[str, Any] | None = None,
    smap: dict[tuple[int, int, int, int], str] | None = None,
    sym_by_name: dict[str, str] | None = None,
    lang: str = "EN",
    strict: bool = True,
    include_trees: bool = True,
    verify_roundtrip: bool = True,
) -> dict[str, Any]:
    """Read and reparse a single executable block (`OB`/`FB`/`FC`) from an offline folder."""
    k = kind.strip().upper()
    if k not in EXECUTABLE_KINDS:
        raise LADError("UNSUPPORTED_BLOCK_KIND", k)
    rep = read_folder(
        folder,
        ctx=ctx,
        smap=smap,
        sym_by_name=sym_by_name,
        lang=lang,
        strict=strict,
        include_trees=include_trees,
        verify_roundtrip=verify_roundtrip,
        block_filter=(k, int(number_val)),
    )
    if len(rep["blocks"]) != 1:
        raise LADError("BLOCK_NOT_FOUND", f"{k}{number_val}")
    return rep["blocks"][0]
