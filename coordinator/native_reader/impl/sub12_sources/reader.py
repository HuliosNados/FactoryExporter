"""Offline read-only folder, block, and project-source reader for Subsystem 12 (SPEC S01-S10).

Uses only Python stdlib and `impl.sub02_object_model`, `impl.sub06_ssb`,
`impl.sub08_deps`, `impl.sub09_mc7`. Zero imports from `research/`.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from coordinator.native_reader.impl.sub02_object_model import MetadataCatalog, ObjectModelReader
from coordinator.native_reader.impl.sub06_ssb import Invalid
from coordinator.native_reader.impl.sub06_ssb.reader import (
    GROUPS,
    _slots,
    bind,
    memo,
    number,
    read_folder as read_ssb_folder,
)
from coordinator.native_reader.impl.sub08_deps import read_folder as read_deps_folder, read_subblk_timestamps
from coordinator.native_reader.impl.sub09_mc7 import MC7Error, decode_block, parse_group0_addinfo

from .parser import (
    ASR_CONTAINER_TYPE,
    G2_SUBBLK_BY_KIND,
    SrcError,
    decode_header_metadata,
    escape_awl_attr_value,
    extract_decl_comments,
    parse_g2_addinfo,
    parse_g2_mc5code,
    parse_g2_ssbpart,
    parse_uda,
    read_s7asrcom,
    resolve_user_jump_labels,
)

RAW_PRESERVED_SUBBLKS = (25, 26, 27, 29)


def _read_owner_block(
    kind: str,
    bnum: int,
    typ: int,
    g1_typ: int,
    links: dict[int, int],
    subs: list[dict | None],
    raw_sub: bytes,
    s_dbt: bytes,
    uda_raw: bytes,
    uda_non_zero_ptr: bool,
    *,
    ssb_entry: dict | None,
    deps_entry: dict | None,
    strict: bool,
    include_details: bool,
    include_decl_comments: bool,
    resolve_labels: bool,
) -> dict:
    raw_preserved = [rt for rt in RAW_PRESERVED_SUBBLKS if rt in links]
    slot_hdr = links[typ] if typ in links else (links[g1_typ] if g1_typ in links else None)
    header = None
    if slot_hdr is not None:
        rh = subs[slot_hdr]
        header = decode_header_metadata(
            kind,
            username=rh["USERNAME"] or "",
            blockfname=rh["BLOCKFNAME"] or "",
            blockname=rh["BLOCKNAME"] or "",
            version_raw=number(rh["VERSION"] or "0"),
            blklang_raw=number(rh["BLKLANG"] or "0"),
            attribute_raw=number(rh["ATTRIBUTE"] or "0"),
            password_raw=number(rh["PASSWORD"] or "0"),
            agreserved_raw=number(rh["AGRESERVED"] or "0"),
        )

    g2_typ = G2_SUBBLK_BY_KIND.get(kind)
    has_g2 = g2_typ in links
    sb2 = mc2 = ad2 = b""
    slot2 = links.get(g2_typ) if has_g2 else None
    if slot2 is not None:
        r2 = subs[slot2]
        sl = number(r2["SSBLEN"] or "0")
        ml = number(r2["MC5LEN"] or "0")
        al = number(r2["ADDLEN"] or "0")
        sb2 = memo(s_dbt, number(r2["SSBPART"] or "0"), sl) if sl else b""
        mc2 = memo(s_dbt, number(r2["MC5CODE"] or "0"), ml) if ml else b""
        ad2 = memo(s_dbt, number(r2["ADDINFO"] or "0"), al) if al else b""

    try:
        uda = parse_uda(uda_raw) if uda_non_zero_ptr else {}
        uda_escaped = {k: escape_awl_attr_value(v) for k, v in uda.items()}

        ssb_p = parse_g2_ssbpart(sb2) if has_g2 else {
            "empty": True,
            "title": "",
            "block_comment": "",
            "block_comment_lines": [],
        }
        add_p = parse_g2_addinfo(ad2) if has_g2 else {
            "empty": True,
            "net_lens": [],
            "labels": [],
            "has_label_section": False,
            "hwm_tail_len": 0,
            "hwm_tail_hex": "",
        }
        nets_p = (
            parse_g2_mc5code(mc2, add_p["net_lens"], is_vat=(kind == "VAT"))
            if (has_g2 and add_p["net_lens"])
            else []
        )

        stmt_counts: Counter = Counter()
        stmt_flag_counts: Counter = Counter()
        nonempty_net_titles = 0
        nonempty_net_comments = 0
        for nw in nets_p:
            if nw["title"]:
                nonempty_net_titles += 1
            if nw["comment"]:
                nonempty_net_comments += 1
            for rec in nw["records"]:
                stmt_counts[rec["kind"]] += 1
                stmt_flag_counts[f"0x{rec['flags']:02X}_{rec['kind']}"] += 1

        t1_match: bool | None = None
        g0_networks: int | None = None
        g0_jumps: int | None = None
        resolved_labels_by_net: list[list[str]] | None = None
        resolved_labels_map: dict[str, str] | None = None

        if kind in ("OB", "FB", "FC") and typ in links:
            slot0 = links[typ]
            r0 = subs[slot0]
            a0 = number(r0["ADDLEN"] or "0")
            g0_add = memo(s_dbt, number(r0["ADDINFO"] or "0"), a0) if a0 else b""
            if slot2 is not None:
                t1_0, _ = read_subblk_timestamps(raw_sub, slot0)
                t1_2, _ = read_subblk_timestamps(raw_sub, slot2)
                t1_match = t1_0 == t1_2
            if resolve_labels:
                m0 = number(r0["MC5LEN"] or "0")
                g0_mc = memo(s_dbt, number(r0["MC5CODE"] or "0"), m0) if m0 else b""
                dec = decode_block(g0_mc, g0_add)
                g0_networks = len(dec["networks"])
                g0_jumps = len(dec["jumps"])
                tgt_to_lbl = resolve_user_jump_labels(
                    dec["jumps"],
                    add_p["labels"],
                    timestamps_match=bool(t1_match),
                )
                resolved_labels_map = {str(k): v for k, v in sorted(tgt_to_lbl.items())}
                resolved_labels_by_net = [
                    [tgt_to_lbl[ins["offset"]] for ins in mnet if "auto_label" in ins]
                    for mnet in dec["networks"]
                ]
            else:
                g0_p = parse_group0_addinfo(g0_add)
                g0_networks = len(g0_p["networks"])
                g0_jumps = len(g0_p["jump_words"])

            # Fail-closed invariant on fresh non-SCL blocks with non-empty g2.ADDINFO
            if (
                has_g2
                and t1_match
                and not add_p["empty"]
                and g0_jumps is not None
                and len(add_p["labels"]) != g0_jumps
                and (header is None or header["blklang_raw"] != 4)
            ):
                raise SrcError(
                    "FRESH_G2_LABEL_COUNT_MISMATCH",
                    f"{kind}{bnum}: g2_labels={len(add_p['labels'])} g0_jumps={g0_jumps}",
                )

        decl_comments: list[str] | None = None
        decl_comments_gated: bool | None = None
        if include_decl_comments:
            use_g1 = True
            if kind == "DB":
                if ssb_entry is None or ssb_entry["mode"] != 5:
                    use_g1 = False
                elif deps_entry is None:
                    use_g1 = False
                else:
                    use_g1 = deps_entry["db_relation"]["gate_3454"] == "PASS"
            decl_comments_gated = not use_g1
            if use_g1 and ssb_entry is not None and ssb_entry["text"]:
                decl_comments = extract_decl_comments(
                    ssb_entry["text"].decode("cp1252", errors="replace").rstrip("\x00")
                )
            else:
                decl_comments = []

    except (SrcError, MC7Error, Invalid) as exc:
        if strict:
            raise
        code = getattr(exc, "code", type(exc).__name__)
        return {
            "kind": kind,
            "number": bnum,
            "has_g2": has_g2,
            "g2_subblktyp": g2_typ if has_g2 else None,
            "header": header,
            "uda_non_zero_ptr": uda_non_zero_ptr,
            "uda": {},
            "uda_escaped": {},
            "raw_preserved_subblks": raw_preserved,
            "diagnostics": [{"code": code, "detail": str(exc)}],
            "raw_g2_ssbpart_hex": sb2.hex(),
            "raw_g2_mc5code_hex": mc2.hex(),
            "raw_g2_addinfo_hex": ad2.hex(),
            "raw_uda_hex": uda_raw.hex(),
        }

    item: dict = {
        "kind": kind,
        "number": bnum,
        "has_g2": has_g2,
        "g2_subblktyp": g2_typ if has_g2 else None,
        "header": header,
        "uda_non_zero_ptr": uda_non_zero_ptr,
        "uda": uda,
        "uda_escaped": uda_escaped,
        "title": ssb_p["title"],
        "block_comment_lines": ssb_p["block_comment_lines"],
        "g2_ssbpart_empty": ssb_p["empty"],
        "g2_addinfo_empty": add_p["empty"],
        "g2_networks_count": len(nets_p),
        "g2_nonempty_net_titles": nonempty_net_titles,
        "g2_nonempty_net_comments": nonempty_net_comments,
        "g2_has_label_section": add_p["has_label_section"],
        "g2_labels_count": len(add_p["labels"]),
        "g2_hwm_tail_len": add_p["hwm_tail_len"],
        "t1_match": t1_match,
        "g0_networks": g0_networks,
        "g0_jumps": g0_jumps,
        "stmt_record_kinds": dict(sorted(stmt_counts.items())),
        "stmt_record_flags": dict(sorted(stmt_flag_counts.items())),
        "raw_preserved_subblks": raw_preserved,
        "diagnostics": [],
    }
    if include_details:
        item["block_comment"] = ssb_p["block_comment"]
        item["g2_labels"] = add_p["labels"]
        item["g2_hwm_tail_hex"] = add_p["hwm_tail_hex"]
        item["g2_networks"] = nets_p
    if include_decl_comments:
        item["decl_comments"] = decl_comments
        item["decl_comments_gated"] = decl_comments_gated
    if resolve_labels and kind in ("OB", "FB", "FC"):
        item["resolved_labels_by_net"] = resolved_labels_by_net
        item["resolved_labels_map"] = resolved_labels_map
    return item


def read_folder(
    folder: str | Path,
    *,
    strict: bool = True,
    include_details: bool = True,
    include_decl_comments: bool = False,
    resolve_labels: bool = False,
    block_filter: tuple[str, int] | None = None,
) -> dict:
    """Read `group2` titles/comments/labels, header metadata, and `BAUSTEIN.UDA` in an offline folder."""
    folder_path = Path(folder)
    ssb_map = (
        {(b["kind"], b["number"]): b for b in read_ssb_folder(folder_path)}
        if include_decl_comments
        else {}
    )
    deps_map = (
        {(b["kind"], b["number"]): b for b in read_deps_folder(folder_path, strict=False)["blocks"]}
        if include_decl_comments
        else {}
    )

    parents = _slots(folder_path / "BAUSTEIN.DBF", {"ID", "TYP", "SUBBLOCKS", "UDA"})
    subs = _slots(
        folder_path / "SUBBLK.DBF",
        {
            "OBJECTID", "SUBBLKTYP", "BLKNUMBER",
            "MC5CODE", "MC5LEN", "ADDINFO", "ADDLEN", "SSBPART", "SSBLEN",
            "USERNAME", "BLOCKFNAME", "BLOCKNAME", "VERSION",
            "BLKLANG", "ATTRIBUTE", "PASSWORD", "AGRESERVED",
        },
    )
    raw_sub = (folder_path / "SUBBLK.DBF").read_bytes()
    p_dbt = (folder_path / "BAUSTEIN.DBT").read_bytes()
    s_dbt = (folder_path / "SUBBLK.DBT").read_bytes()

    blocks: list[dict] = []
    for p in parents:
        if p is None:
            continue
        typ = number(p["TYP"])
        ptr = number(p["SUBBLOCKS"] or "0")
        if not ptr:
            continue
        if typ == 27:
            kind, g1_typ = "VAT", 0
        elif typ in GROUPS:
            kind, g1_typ = GROUPS[typ]
        else:
            continue
        links = bind(memo(p_dbt, ptr), number(p["ID"]), subs)
        slot_hdr = links[typ] if typ in links else (links[g1_typ] if g1_typ in links else None)
        bnum = number(subs[slot_hdr]["BLKNUMBER"]) if slot_hdr is not None else number(p["ID"])
        if block_filter is not None and (kind, bnum) != block_filter:
            continue

        uda_ptr = number(p["UDA"] or "0")
        uda_raw = memo(p_dbt, uda_ptr) if uda_ptr else b""
        blocks.append(
            _read_owner_block(
                kind,
                bnum,
                typ,
                g1_typ,
                links,
                subs,
                raw_sub,
                s_dbt,
                uda_raw,
                bool(uda_ptr),
                ssb_entry=ssb_map.get((kind, bnum)),
                deps_entry=deps_map.get((kind, bnum)),
                strict=strict,
                include_details=include_details,
                include_decl_comments=include_decl_comments,
                resolve_labels=resolve_labels,
            )
        )

    blocks.sort(key=lambda b: (b["kind"], b["number"]))
    return {"folder": folder_path.name, "blocks": blocks}


def read_block(
    folder: str | Path,
    kind: str,
    blk_number: int,
    *,
    strict: bool = True,
    include_details: bool = True,
    include_decl_comments: bool = True,
    resolve_labels: bool = True,
) -> dict:
    """Read a single block `(kind, blk_number)` from an offline folder."""
    report = read_folder(
        folder,
        strict=strict,
        include_details=include_details,
        include_decl_comments=include_decl_comments,
        resolve_labels=resolve_labels,
        block_filter=(kind.upper(), blk_number),
    )
    if len(report["blocks"]) != 1:
        raise SrcError("BLOCK_NOT_FOUND", f"{kind.upper()}{blk_number} in {folder}")
    return report["blocks"][0]


def read_project_sources(
    project: str | Path,
    *,
    meta_root: str | Path | None = None,
    ser_file: str | Path | None = None,
    reader: ObjectModelReader | None = None,
    include_content: bool = False,
    strict: bool = True,
) -> dict:
    """Read `s7asrcom/` stored sources for a `.s7p` project and optionally verify RES symmetry."""
    proj = Path(project)
    pdir = proj.parent if proj.is_file() else proj
    try:
        asr = read_s7asrcom(pdir, include_content=include_content)
        res_verified = False
        if asr["present"] and (reader is not None or (meta_root is not None and ser_file is not None)):
            if reader is None:
                reader = ObjectModelReader(MetadataCatalog(Path(meta_root), Path(ser_file)))
            model = reader.read_project(proj)
            res_to_cid = {
                res.res_id: lnk.obj_id
                for res in model.res_entries
                for lnk in res.links
                if lnk.obj_type == ASR_CONTAINER_TYPE and lnk.rel_id == 98
            }
            for cont in asr["containers"]:
                sym = len(cont["res_ids"]) == 1 and res_to_cid.get(cont["res_ids"][0]) == cont["id"]
                cont["res_symmetric"] = sym
                if not sym:
                    raise SrcError("ASYMMETRIC_ASR_RES_LINK", f"{proj.name} cid={cont['id']}")
            res_verified = True
        return {
            "project": proj.name,
            "present": asr["present"],
            "res_verified": res_verified,
            "s7cntid": asr["s7cntid"],
            "containers": asr["containers"],
            "diagnostics": [],
        }
    except (SrcError, Invalid) as exc:
        if strict:
            raise
        code = getattr(exc, "code", type(exc).__name__)
        return {
            "project": proj.name,
            "present": (pdir / "s7asrcom").is_dir(),
            "res_verified": False,
            "s7cntid": None,
            "containers": [],
            "diagnostics": [{"code": code, "detail": str(exc)}],
        }
