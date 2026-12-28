"""Folder-level offline Classic v1 dependency and version reader (SPEC D01-D09).

Follows `CV3BlockObjectOff` direct local `BAUSTEIN.SUBBLOCKS -> SUBBLK` binding
(`PE-OMBSTQX VT 0x1012C654`, `+0x2B0 = 0x1003C0F0`, no `group8` T2 gate).
Resolves all targets strictly within the same offline folder (D05) and separates
timestamp gate verdicts from structural SSB equivalence (D09).
Zero imports from `research/`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from coordinator.native_reader.impl.sub06_ssb.reader import (
    GROUPS,
    MISSING,
    OWNER,
    Invalid,
    _slots,
    bind,
    memo,
    number,
    read_folder as read_ssb_folder,
)
from .gates import (
    compare_ssb_shapes,
    eval_gate_1ebdb,
    eval_gate_288b3,
    eval_gate_3454,
)
from .parser import (
    KIND_TO_LIST3,
    DepsError,
    compare_timestamps,
    parse_addinfo,
    parse_relation_list,
    read_subblk_timestamps,
)

# PE-OMBSTQX 0x10164698 / PE-OMBSTX 0x10161510: parent TYP -> group8 SUBBLKTYP.
GROUP8_SUBTYPE = {14: 64, 12: 65, 10: 66, 8: 67, 0: 69, 13: 70, 15: 71}
GROUP8_LISTS = {
    "1019": ("MC5CODE", "MC5LEN", "LOCDATALEN"),
    "101D": ("ADDINFO", "ADDLEN", "CHECKSUM"),
}


def _stamp_match(expected: tuple[bytes, bytes], actual: tuple[bytes, bytes]) -> str:
    return ("T1" if expected[0] == actual[0] else "--") + ("T2" if expected[1] == actual[1] else "--")


def _nested_refs(nodes: list[dict]) -> Iterator[tuple[int, str, int]]:
    for node in nodes:
        if "target" in node:
            yield KIND_TO_LIST3[node["type"]], node["type"], node["target"]
        if "children" in node:
            yield from _nested_refs(node["children"])
        if "element" in node:
            yield from _nested_refs([node["element"]])


def _stamps_dict(pair: tuple[bytes, bytes] | None) -> dict | None:
    if pair is None:
        return None
    return {"t1_hex": pair[0].hex(), "t2_hex": pair[1].hex()}


def read_folder(folder: str | Path, *, strict: bool = True) -> dict:
    """Read all folder-local timestamps, `group8` lists, `group1.ADDINFO`, and gates.

    Raises `Invalid` / `DepsError` in strict mode on physical binding anomalies,
    orphan `group8` subblocks, unsupported list formats, or corrupt containers.
    """
    folder = Path(folder)
    try:
        parents = _slots(folder / "BAUSTEIN.DBF", {"ID", "TYP", "SUBBLOCKS"})
        subs = _slots(
            folder / "SUBBLK.DBF",
            {
                "SUBBLKTYP", "OBJECTID", "BLKNUMBER",
                "TIMESTAMP1", "TIMESTAMP2",
                "MC5LEN", "ADDLEN", "MC5CODE", "ADDINFO",
                "LOCDATALEN", "CHECKSUM",
            },
        )
        p_dbt = (folder / "BAUSTEIN.DBT").read_bytes()
        s_dbt = (folder / "SUBBLK.DBT").read_bytes()
        raw_sub = (folder / "SUBBLK.DBF").read_bytes()
    except OSError as exc:
        raise Invalid(MISSING, folder) from exc

    ssb_by_key: dict[tuple[str, int], dict] = {}
    for ssb in read_ssb_folder(folder, strict=strict):
        key = (ssb["kind"], ssb["number"])
        if key in ssb_by_key:
            raise DepsError("AMBIGUOUS_FOLDER_BLOCK", key)
        ssb_by_key[key] = ssb

    pending_g8 = {
        i
        for i, sub in enumerate(subs)
        if sub is not None and number(sub["SUBBLKTYP"]) in GROUP8_SUBTYPE.values()
    }

    raw_blocks: dict[tuple[str, int], dict] = {}
    ordered_keys: list[tuple[str, int]] = []
    for parent_slot, parent in enumerate(parents):
        if parent is None:
            continue
        typ = number(parent["TYP"])
        ptr = number(parent["SUBBLOCKS"] or "0")
        if typ not in GROUP8_SUBTYPE or not ptr:
            continue
        owner = number(parent["ID"])
        links = bind(memo(p_dbt, ptr), owner, subs)
        kind, comp = GROUPS[typ]
        slot0 = links[typ or comp]
        blk_num = number(subs[slot0]["BLKNUMBER"])
        key = (kind, blk_num)
        if key in raw_blocks or key not in ssb_by_key:
            raise DepsError("OWNER_COVERAGE_MISMATCH", key)
        if (ssb_by_key[key]["owner"], ssb_by_key[key]["slot"]) != (owner, slot0):
            raise Invalid(OWNER, slot0)

        primary = read_subblk_timestamps(raw_sub, slot0)
        slot1 = links.get(comp)
        text_stamps: tuple[bytes, bytes] | None = None
        if slot1 is not None:
            text_stamps = read_subblk_timestamps(raw_sub, slot1)
            sub1 = subs[slot1]
            add_len = number(sub1["ADDLEN"] or "0")
            add_raw = memo(s_dbt, number(sub1["ADDINFO"] or "0"), add_len) if add_len else b""
            addinfo = parse_addinfo(add_raw, strict=strict)
        else:
            addinfo = {
                "state": "NO_G1",
                "raw_len": 0,
                "count1": 0,
                "count2": 0,
                "refs": [],
                "diagnostics": [],
            }

        slot8 = links.get(GROUP8_SUBTYPE[typ])
        secondary: tuple[bytes, bytes] | None = None
        lists: dict[str, dict] = {}
        if slot8 is not None:
            if slot8 not in pending_g8 or number(subs[slot8]["BLKNUMBER"]) != blk_num:
                raise Invalid(OWNER, slot8)
            pending_g8.remove(slot8)
            secondary = read_subblk_timestamps(raw_sub, slot8)
            sub8 = subs[slot8]
            for label, (field, length_col, fmt_col) in GROUP8_LISTS.items():
                payload = memo(
                    s_dbt,
                    number(sub8[field] or "0"),
                    number(sub8[length_col] or "0"),
                )
                stored_fmt = number(sub8[fmt_col] or "0")
                lists[label] = parse_relation_list(payload, stored_fmt, strict=strict)

        raw_blocks[key] = {
            "key": key,
            "owner": owner,
            "parent_slot": parent_slot,
            "slot": slot0,
            "text_slot": slot1,
            "group8_slot": slot8,
            "primary": primary,
            "text": text_stamps,
            "secondary": secondary,
            "lists": lists,
            "addinfo": addinfo,
            "ssb": ssb_by_key[key],
        }
        ordered_keys.append(key)

    if pending_g8:
        raise DepsError("ORPHAN_GROUP8_SUBBLOCK", min(pending_g8))
    if set(raw_blocks) != set(ssb_by_key):
        raise DepsError("OWNER_COVERAGE_MISMATCH", folder.name)

    # Pass 2: strictly folder-local target resolution and independent gate/shape evaluation (D05-D09).
    blocks_out: list[dict] = []
    for key in ordered_keys:
        rec = raw_blocks[key]
        ssb = rec["ssb"]
        primary = rec["primary"]
        text_stamps = rec["text"]
        secondary = rec["secondary"]
        addinfo = rec["addinfo"]
        diagnostics: list[str] = list(addinfo.get("diagnostics", ()))

        # Resolve group8 lists locally within this folder.
        resolved_lists: dict[str, dict] = {}
        g8_1019_by_key: dict[tuple[str, int], dict] = {}
        for label, lst in rec["lists"].items():
            for d in lst.get("diagnostics", ()):
                if d not in diagnostics:
                    diagnostics.append(d)
            resolved_entries = []
            for ent in lst["entries"]:
                tkey = (ent["kind"], ent["number"])
                s1 = bytes.fromhex(ent["stamp1_hex"])
                s2 = bytes.fromhex(ent["stamp2_hex"])
                if tkey not in raw_blocks:
                    status = "TARGET_MISSING_LOCAL"
                    t2_order = None
                else:
                    tgt_primary = raw_blocks[tkey]["primary"]
                    status = _stamp_match((s1, s2), tgt_primary)
                    t2_order = compare_timestamps(s2, tgt_primary[1])
                item = dict(ent, target_status=status, t2_order=t2_order)
                resolved_entries.append(item)
                if label == "1019" and tkey not in g8_1019_by_key:
                    g8_1019_by_key[tkey] = item
            resolved_lists[label] = {
                "stored_format": lst["stored_format"],
                "effective_format": lst["effective_format"],
                "raw_len": lst["raw_len"],
                "entries": resolved_entries,
                "diagnostics": list(lst["diagnostics"]),
            }
            if "raw_hex" in lst:
                resolved_lists[label]["raw_hex"] = lst["raw_hex"]

        # Resolve group1.ADDINFO list3 refs locally within this folder.
        resolved_list3 = []
        for ref in addinfo["refs"]:
            tkey = (ref["kind"], ref["number"])
            st = bytes.fromhex(ref["stamp_hex"])
            if tkey not in raw_blocks:
                r_status = "TARGET_MISSING_LOCAL"
                r_order = None
            else:
                tgt_t2 = raw_blocks[tkey]["primary"][1]
                r_status = "T2_MATCH" if st == tgt_t2 else "T2_MISMATCH"
                r_order = compare_timestamps(st, tgt_t2)
            resolved_list3.append(dict(ref, target_status=r_status, t2_order=r_order))

        addinfo_out = {
            "state": addinfo["state"],
            "raw_len": addinfo["raw_len"],
            "count1": addinfo["count1"],
            "count2": addinfo["count2"],
            "refs": resolved_list3,
            "diagnostics": list(addinfo["diagnostics"]),
        }
        if "raw_hex" in addinfo:
            addinfo_out["raw_hex"] = addinfo["raw_hex"]

        # DB Gate 1 (0x10003454) + independent structural SSB check (D06, D09).
        db_relation = None
        if key[0] == "DB":
            mode = ssb["mode"]
            if mode == 5:
                g3454 = eval_gate_3454(primary[1], text_stamps[1] if text_stamps else None)
                db_relation = {
                    "mode": mode,
                    "mode_name": ssb["mode_name"],
                    "target": None,
                    "gate_3454": g3454,
                    "shape_status": None,
                    "safe_for_name_projection": None,
                    "g8_1019_status": None,
                }
            elif mode in (10, 11, 12):
                tgt_kind = {10: "FB", 11: "SFB", 12: "UDT"}[mode]
                tkey = (tgt_kind, ssb["context"])
                if tkey not in raw_blocks:
                    g3454 = "TARGET_MISSING_LOCAL"
                    shape_status = "TARGET_MISSING_LOCAL"
                    safe_names = False
                else:
                    tgt_rec = raw_blocks[tkey]
                    g3454 = eval_gate_3454(primary[1], tgt_rec["text"][1] if tgt_rec["text"] else None)
                    if tgt_kind == "UDT":
                        shape_status = "UDT_TEXT_ONLY"
                        safe_names = False
                    else:
                        shape_status = compare_ssb_shapes(ssb["nodes"], tgt_rec["ssb"]["nodes"])
                        # D09: name projection requires structural non-TEMP SSB match, never stamps alone!
                        safe_names = shape_status in ("SHAPE_EXACT", "SHAPE_TEMP_ONLY")
                g8_status = (
                    "NO_GROUP8"
                    if secondary is None
                    else g8_1019_by_key[tkey]["target_status"]
                    if tkey in g8_1019_by_key
                    else "NOT_LISTED"
                )
                db_relation = {
                    "mode": mode,
                    "mode_name": ssb["mode_name"],
                    "target": f"{tkey[0]}{tkey[1]}",
                    "target_kind": tkey[0],
                    "target_number": tkey[1],
                    "gate_3454": g3454,
                    "shape_status": shape_status,
                    "safe_for_name_projection": safe_names,
                    "g8_1019_status": g8_status,
                }

        # Nested multi-instance references (0x15/0x1B): Gates 2 & 3 (D07, D08).
        nested_out = []
        for kind_code, tname, tnum in sorted(set(_nested_refs(ssb.get("nodes", [])))):
            tkey = (tname, tnum)
            if tkey not in raw_blocks:
                g1eb = "TARGET_MISSING_LOCAL"
                g288 = "TARGET_MISSING_LOCAL"
            else:
                tgt_t2 = raw_blocks[tkey]["primary"][1]
                g1eb = eval_gate_1ebdb(primary[1], tgt_t2, addinfo["refs"], kind_code, tnum)
                g288 = eval_gate_288b3(key, tkey, primary[1], tgt_t2)
            nested_out.append({
                "kind_code": kind_code,
                "kind": tname,
                "number": tnum,
                "gate_1ebdb": g1eb,
                "gate_288b3": g288,
                "listed_in_1019": tkey in g8_1019_by_key,
            })

        blocks_out.append({
            "folder": folder.name,
            "kind": key[0],
            "number": key[1],
            "owner": rec["owner"],
            "parent_slot": rec["parent_slot"],
            "slot": rec["slot"],
            "text_slot": rec["text_slot"],
            "group8_slot": rec["group8_slot"],
            "has_group8": secondary is not None,
            "timestamps": {
                "group0": _stamps_dict(primary),
                "group1": _stamps_dict(text_stamps),
                "group8": _stamps_dict(secondary),
                "own_g0_vs_g1": _stamp_match(primary, text_stamps) if (text_stamps and key[0] != "UDT") else None,
                "own_g0_vs_g8": _stamp_match(primary, secondary) if secondary else None,
            },
            "group8_lists": resolved_lists,
            "group1_addinfo": addinfo_out,
            "db_relation": db_relation,
            "nested_refs": nested_out,
            "diagnostics": diagnostics,
        })

    return {
        "folder": folder.name,
        "block_count": len(blocks_out),
        "blocks": blocks_out,
    }
