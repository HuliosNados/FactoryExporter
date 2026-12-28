"""Offline read-only folder/block reader for Subsystem 09 MC7 / STL (SPEC M01-M09).

Uses only Python stdlib, `impl.sub06_ssb.reader`, and `impl.sub09_mc7.isa`.
Zero imports from `research/`.
"""

from __future__ import annotations

from pathlib import Path

from coordinator.native_reader.impl.sub06_ssb.reader import GROUPS, _slots, bind, memo, number

from .isa import MC7Error, decode_block, render_stl

EXECUTABLE_KINDS = frozenset({"OB", "FC", "SFC", "FB", "SFB"})


def _decode_owner(
    kind: str,
    r0: dict,
    s_dbt: bytes,
    *,
    strict: bool = True,
    include_instructions: bool = True,
    include_stl: bool = False,
    lang: str = "EN",
    fold_opn: bool = False,
) -> dict:
    bnum = number(r0["BLKNUMBER"])
    m0 = number(r0["MC5LEN"] or "0")
    a0 = number(r0["ADDLEN"] or "0")
    mc5 = memo(s_dbt, number(r0["MC5CODE"] or "0"), m0) if m0 else b""
    add = memo(s_dbt, number(r0["ADDINFO"] or "0"), a0) if a0 else b""
    blklang = number(r0["BLKLANG"] or "0")
    password_raw = number(r0["PASSWORD"] or "0")

    try:
        dec = decode_block(mc5, add)
    except MC7Error as exc:
        if strict:
            raise
        return {
            "kind": kind,
            "number": bnum,
            "blklang": blklang,
            "password_protected": bool(password_raw),
            "password_raw": password_raw,
            "mc5_len": len(mc5),
            "body_len": 0,
            "trailing_be": False,
            "addinfo": {"empty": not bool(add), "networks": [], "jump_words": [], "tail_len": 0, "tail_hex": ""},
            "jumps": [],
            "jump_bijection_ok": False,
            "networks_count": 0,
            "insns_count": 0,
            "call_700b_count": 0,
            "call_700b_params_count": 0,
            "diagnostics": [{"code": exc.code, "detail": str(exc.detail)}],
            "raw_mc5_hex": mc5.hex(),
            "raw_addinfo_hex": add.hex(),
        }

    insns_count = sum(len(net) for net in dec["networks"]) + (1 if dec["trailing_be"] else 0)
    call_700b_count = 0
    call_700b_params_count = 0
    for net in dec["networks"]:
        for ins in net:
            if ins["call_params"] is not None:
                call_700b_count += 1
                call_700b_params_count += len(ins["call_params"])

    item: dict = {
        "kind": kind,
        "number": bnum,
        "blklang": blklang,
        "password_protected": bool(password_raw),
        "password_raw": password_raw,
        "mc5_len": dec["mc5_len"],
        "body_len": dec["body_len"],
        "trailing_be": dec["trailing_be"],
        "addinfo": dec["addinfo"],
        "jumps": dec["jumps"],
        "jump_bijection_ok": dec["jump_bijection_ok"],
        "networks_count": len(dec["networks"]),
        "insns_count": insns_count,
        "call_700b_count": call_700b_count,
        "call_700b_params_count": call_700b_params_count,
        "diagnostics": [],
    }
    if include_instructions:
        item["networks"] = dec["networks"]
    if include_stl:
        item["stl"] = render_stl(dec, lang=lang, fold_opn=fold_opn)
    return item


def read_folder(
    folder: str | Path,
    *,
    strict: bool = True,
    include_instructions: bool = True,
    include_stl: bool = False,
    lang: str = "EN",
    fold_opn: bool = False,
    block_filter: tuple[str, int] | None = None,
) -> dict:
    """Read and decode all executable blocks (`OB/FC/SFC/FB/SFB`) in an offline folder."""
    folder_path = Path(folder)
    parents = _slots(folder_path / "BAUSTEIN.DBF", {"ID", "TYP", "SUBBLOCKS"})
    subs = _slots(
        folder_path / "SUBBLK.DBF",
        {
            "OBJECTID", "SUBBLKTYP", "BLKNUMBER",
            "MC5CODE", "MC5LEN", "ADDINFO", "ADDLEN",
            "BLKLANG", "PASSWORD",
        },
    )
    p_dbt = (folder_path / "BAUSTEIN.DBT").read_bytes()
    s_dbt = (folder_path / "SUBBLK.DBT").read_bytes()

    blocks: list[dict] = []
    for p in parents:
        if p is None:
            continue
        typ = number(p["TYP"])
        ptr = number(p["SUBBLOCKS"] or "0")
        if typ not in GROUPS or not ptr:
            continue
        kind, _ = GROUPS[typ]
        if kind not in EXECUTABLE_KINDS:
            continue
        links = bind(memo(p_dbt, ptr), number(p["ID"]), subs)
        r0 = subs[links[typ]]
        bnum = number(r0["BLKNUMBER"])
        if block_filter is not None and (kind, bnum) != block_filter:
            continue
        blocks.append(
            _decode_owner(
                kind,
                r0,
                s_dbt,
                strict=strict,
                include_instructions=include_instructions,
                include_stl=include_stl,
                lang=lang,
                fold_opn=fold_opn,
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
    include_instructions: bool = True,
    include_stl: bool = True,
    lang: str = "EN",
    fold_opn: bool = False,
) -> dict:
    """Read and decode a single executable block `(kind, blk_number)` in an offline folder."""
    report = read_folder(
        folder,
        strict=strict,
        include_instructions=include_instructions,
        include_stl=include_stl,
        lang=lang,
        fold_opn=fold_opn,
        block_filter=(kind.upper(), blk_number),
    )
    if len(report["blocks"]) != 1:
        raise MC7Error("BLOCK_NOT_FOUND", f"{kind.upper()}{blk_number} in {folder}")
    return report["blocks"][0]
