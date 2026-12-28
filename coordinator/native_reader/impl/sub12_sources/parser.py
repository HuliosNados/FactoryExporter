"""Subsystem 12 (`Sources, Comments, Labels, and Block Metadata`) binary parsers.

Algorithm provenance (`PE-ICCAPX`, `PE-ASROMX`, `PE-OMBSTQX`, read-only RE,
`research/SRC_12_01/SPEC.md` `S01`..`S10`):
- `group2` subblock types (`PE-OMBSTQX 0x10164698` col 2):
  `OB=17, FB=18, FC=19, DB=20, SFB=21, SFC=22, SDB=23, VAT=38, UDT=39`.
- `group2.SSBPART` (`PE-ICCAPX FUN_10096580 -> FUN_10096525`):
  `u8 title_off (== 3) + u16le comment_off + title_cp1252 + \\x00 + comment_cp1252 + \\x00`.
  Block comments split without trailing-LF bump (`splitlines()`).
- `group2.ADDINFO` (`PE-ICCAPX FUN_10095F24`, `0x10095FE4: push 5`):
  `u16le n_nets + u16le net_lens[n_nets]` followed optionally by
  `u16le n_labels + char[5][n_labels]` + optional stale HWM heap tail.
  User jump labels are gated on `g2.TIMESTAMP1 == g0.TIMESTAMP1` and
  `len(labels) == len(jumps)` (`FUN_1006C1FE`).
- `group2.MC5CODE` (`PE-ICCAPX FUN_100966F6 / FUN_10096994 / FUN_100967FF / FUN_10090EBD`):
  Per-network chunk (`sum(net_lens) == len(mc5)`): 6B header
  `(u8 title_off=6, u16le comment_off, u16le stmts_off, u8 kind_marker)`
  (`kind_marker=6` for OB/FB/FC/DB; `kind_marker=5` for VAT `TYP=38`).
  Network comments split WITH trailing-LF bump (`0x1009687D: if buf[len-2]=='\\n' len++`
  -> `split("\\n")` when non-empty). Statement records from `stmts_off`:
  `(u16le tlen, u16le delta, u8 flags, u8 col_res) + bytes[tlen]` with flags
  `0x00` (standalone `//`), `0x20` (blank line), `0x80` (inline `//`, emitted even
  when `tlen==0`), `0xC0` (`0x80|0x40`: explicit `OPN DB` + optional inline `//`).
- Block header metadata (`PE-ICCAPX 0x10082FC0..0x10083320`, `FUN_1006D1E5`,
  `FUN_1006B5A0`, `FUN_1006D141`, `FUN_1006C8C0`, `FUN_1006D09D`):
  `AUTHOR`/`FAMILY`/`NAME`/`VERSION`/`BLKLANG`/`PASSWORD`/`ATTRIBUTE`/`AGRESERVED`.
- `BAUSTEIN.UDA` (`PE-ICCAPX 0x100834D4..0x100835C0`):
  `u16le count + (u8 klen, key, u8 vlen, val)*` to exact EOF; values escape
  `\\r`/`\\n` as `$R`/`$L` in AWL.
- `s7asrcom/` (`PE-ASROMX` `S7asromx.dll`): `S7CNTREF.DBF`, `s7cntID.src` (8B),
  `<CID:08X>/S7CONTAI.DBF`, `<CID:08X>/S7LINKS.DBF`, and 8 source types
  `0x112005..0x11200B, 0x1201031` (`AWL`, `SCL`, `GR7`, `INP`, `SDG`, `SD`, `FCK`, `FCP`).

Zero imports from `research/` and zero embedded proprietary DLL binary tables.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
from struct import unpack_from

from coordinator.native_reader.impl.sub01_dbf import read_dbf_file

G2_SUBBLK_BY_KIND = {
    "OB": 17,
    "FB": 18,
    "FC": 19,
    "DB": 20,
    "SFB": 21,
    "SFC": 22,
    "SDB": 23,
    "VAT": 38,
    "UDT": 39,
}

G2_KIND_BY_SUBBLK = {v: k for k, v in G2_SUBBLK_BY_KIND.items()}

BLKLANG_NAMES = {
    1: "STL",
    2: "LAD",
    3: "FBD",
    4: "SCL",
    5: "DB",
    6: "GRAPH",
    7: "SDB",
    8: "CPU_DB",
    9: "CFC",
    10: "SFC",
    15: "VAT",
    31: "F-STL",
    32: "F-LAD",
    33: "F-FBD",
    34: "F-DB",
    35: "F-CALL",
    39: "F-FBD",
}

# Exact PE-ASROMX source object type table (0x10009C43..0x10009CC4)
ASR_CONTAINER_TYPE = 0x112004
ASR_RES_TYPE = 0x144101
ASR_SOURCE_TYPES = {
    0x112005: "AWL",
    0x112006: "SCL",
    0x112007: "GR7",
    0x112008: "INP",
    0x112009: "SDG",
    0x11200A: "SD",
    0x11200B: "FCK",
    0x1201031: "FCP",
}

VALID_STMT_FLAGS = frozenset({0x00, 0x20, 0x80, 0xC0})


class SrcError(ValueError):
    """Structured fail-closed diagnostic for Subsystem 12 parsers."""

    def __init__(self, code: str, location: object):
        self.code = code
        self.location = location
        super().__init__(f"{code} at {location}")


def parse_g2_ssbpart(data: bytes) -> dict:
    """Parse `group2.SSBPART` (block title & block comment, `PE-ICCAPX FUN_10096580`)."""
    if not data:
        return {
            "empty": True,
            "title": "",
            "block_comment": "",
            "block_comment_lines": [],
        }
    if len(data) < 5 or data[0] != 3:
        raise SrcError("CORRUPT_G2_SSBPART", f"len={len(data)} b0={data[0] if data else -1}")
    coff, = unpack_from("<H", data, 1)
    if coff < 4 or coff >= len(data) or data[coff - 1] != 0 or data[-1] != 0:
        raise SrcError("CORRUPT_G2_SSBPART", f"coff={coff} len={len(data)}")
    title = data[3:coff].rstrip(b"\x00").decode("cp1252", errors="replace")
    bcomm = data[coff:].rstrip(b"\x00").decode("cp1252", errors="replace")
    # FUN_10096525 does NOT bump length on trailing LF for block comment -> splitlines().
    lines = bcomm.replace("\r\n", "\n").splitlines()
    return {
        "empty": False,
        "title": title,
        "block_comment": bcomm,
        "block_comment_lines": lines,
    }


def parse_g2_addinfo(data: bytes) -> dict:
    """Parse `group2.ADDINFO` (`u16 n_nets + u16 lens[n_nets] + [u16 n_lbl + char[5][n_lbl] + hwm_tail]`)."""
    if not data:
        return {
            "empty": True,
            "net_lens": [],
            "labels": [],
            "has_label_section": False,
            "hwm_tail_len": 0,
            "hwm_tail_hex": "",
        }
    if len(data) < 2:
        raise SrcError("CORRUPT_G2_ADDINFO", len(data))
    n_nets, = unpack_from("<H", data, 0)
    hdr_end = 2 + 2 * n_nets
    if hdr_end > len(data):
        raise SrcError("CORRUPT_G2_ADDINFO", (n_nets, len(data)))
    net_lens = [unpack_from("<H", data, 2 + 2 * i)[0] for i in range(n_nets)]
    tail = data[hdr_end:]
    if not tail:
        return {
            "empty": False,
            "net_lens": net_lens,
            "labels": [],
            "has_label_section": False,
            "hwm_tail_len": 0,
            "hwm_tail_hex": "",
        }
    if len(tail) < 2:
        raise SrcError("CORRUPT_G2_ADDINFO", f"short_label_hdr={len(tail)}")
    n_lbl, = unpack_from("<H", tail, 0)
    need = 2 + 5 * n_lbl
    if len(tail) < need:
        raise SrcError("CORRUPT_G2_ADDINFO", f"short_labels need={need} got={len(tail)}")
    labels: list[str] = []
    for i in range(n_lbl):
        slot = tail[2 + 5 * i : 2 + 5 * (i + 1)]
        labels.append(slot.split(b"\x00", 1)[0].decode("cp1252", errors="replace"))
    hwm = tail[need:]
    return {
        "empty": False,
        "net_lens": net_lens,
        "labels": labels,
        "has_label_section": True,
        "hwm_tail_len": len(hwm),
        "hwm_tail_hex": hwm.hex(),
    }


def parse_g2_mc5code(mc5: bytes, net_lens: list[int], *, is_vat: bool = False) -> list[dict]:
    """Parse `group2.MC5CODE` per-network titles, comments, and 6B statement records."""
    expected_total = sum(net_lens)
    if expected_total != len(mc5):
        raise SrcError("CORRUPT_G2_MC5CODE", f"sum_lens={expected_total} != mc5={len(mc5)}")
    nets: list[dict] = []
    pos = 0
    for idx, ln in enumerate(net_lens, 1):
        chunk = mc5[pos : pos + ln]
        pos += ln
        if ln == 0:
            nets.append({
                "network": idx,
                "kind_marker": None,
                "title": "",
                "comment": "",
                "comment_lines": [],
                "records": [],
            })
            continue
        if ln < 6 or chunk[0] != 6:
            raise SrcError("CORRUPT_G2_MC5CODE", f"net={idx} ln={ln} b0={chunk[0] if chunk else -1}")
        c_off, s_off = unpack_from("<HH", chunk, 1)
        b5 = chunk[5]
        # VAT TYP=38 empty chunks use canonical 6-byte stubs: (6, 3, 0, 5) or (6, 3, 6, 5)
        if is_vat and b5 == 5 and ln == 6 and c_off == 3 and s_off in (0, 6):
            nets.append({
                "network": idx,
                "kind_marker": b5,
                "title": "",
                "comment": "",
                "comment_lines": [],
                "records": [],
            })
            continue
        if c_off < 6 or s_off < c_off or s_off > ln:
            raise SrcError("CORRUPT_G2_MC5CODE", f"net={idx} offsets=({c_off},{s_off}) ln={ln}")
        ntitle = chunk[6:c_off].rstrip(b"\x00").decode("cp1252", errors="replace")
        ncomm = chunk[c_off:s_off].rstrip(b"\x00").decode("cp1252", errors="replace")
        # PE-ICCAPX FUN_100967FF @ 0x1009687D increments length on trailing LF -> split('\n').
        ncomm_lines = ncomm.replace("\r\n", "\n").split("\n") if ncomm != "" else []

        records: list[dict] = []
        p = s_off
        stmt = 0
        while p < ln:
            if p + 6 > ln:
                raise SrcError("CORRUPT_G2_MC5CODE", f"net={idx} trunc_rec_hdr@{p}/{ln}")
            tlen, delta, flg, col_res = unpack_from("<HHBB", chunk, p)
            p += 6
            if flg not in VALID_STMT_FLAGS:
                raise SrcError("UNKNOWN_G2_STMT_FLAG", f"net={idx} flg=0x{flg:02X}")
            if p + tlen > ln:
                raise SrcError("CORRUPT_G2_MC5CODE", f"net={idx} trunc_rec_txt@{p}+{tlen}/{ln}")
            txt = chunk[p : p + tlen].decode("cp1252", errors="replace")
            p += tlen
            stmt += delta
            if flg == 0x00:
                rec_kind = "standalone_comment"
            elif flg == 0x20:
                rec_kind = "blank_line"
            elif flg == 0x80:
                rec_kind = "inline_comment"
            else:
                rec_kind = "opn_db_explicit_and_comment" if tlen > 0 else "opn_db_explicit"
            records.append({
                "stmt": stmt,
                "delta": delta,
                "flags": flg,
                "col_res": col_res,
                "kind": rec_kind,
                "text": txt,
            })
        nets.append({
            "network": idx,
            "kind_marker": b5,
            "title": ntitle,
            "comment": ncomm,
            "comment_lines": ncomm_lines,
            "records": records,
        })
    return nets


def parse_uda(data: bytes) -> dict[str, str]:
    """Parse `BAUSTEIN.UDA` key-value system attribute blob (`u16 count + (u8 kl, k, u8 vl, v)*`)."""
    if not data:
        return {}
    if len(data) < 2:
        raise SrcError("CORRUPT_UDA_BLOB", len(data))
    cnt, = unpack_from("<H", data, 0)
    pos = 2
    out: dict[str, str] = {}
    for idx in range(cnt):
        if pos >= len(data):
            raise SrcError("CORRUPT_UDA_BLOB", f"entry={idx} pos={pos}")
        kl = data[pos]
        pos += 1
        if pos + kl >= len(data):
            raise SrcError("CORRUPT_UDA_BLOB", f"entry={idx} kl={kl}")
        key = data[pos : pos + kl].decode("cp1252", errors="replace")
        pos += kl
        vl = data[pos]
        pos += 1
        if pos + vl > len(data):
            raise SrcError("CORRUPT_UDA_BLOB", f"entry={idx} vl={vl}")
        val = data[pos : pos + vl].decode("cp1252", errors="replace")
        pos += vl
        out[key] = val
    if pos != len(data):
        raise SrcError("CORRUPT_UDA_BLOB", f"trailing={len(data) - pos}")
    return out


def escape_awl_attr_value(val: str) -> str:
    """Format a `BAUSTEIN.UDA` value using STEP 7 AWL single-quoted string escapes."""
    return (
        val.replace("$", "$$")
        .replace("'", "$'")
        .replace("\r", "$R")
        .replace("\n", "$L")
        .replace("\t", "$T")
    )


def decode_header_metadata(
    kind: str,
    *,
    username: str,
    blockfname: str,
    blockname: str,
    version_raw: int,
    blklang_raw: int,
    attribute_raw: int,
    password_raw: int,
    agreserved_raw: int,
) -> dict:
    """Decode `SUBBLK.DBF` block header metadata and flags (`PE-ICCAPX 0x10082FC0..0x10083320`)."""
    flags: list[str] = []
    know_how_protect = (password_raw & 0x03) == 3
    read_only = password_raw == 1
    if know_how_protect:
        flags.append("KNOW_HOW_PROTECT")
    if attribute_raw & 0x02:
        flags.append("STANDARD")
    if (attribute_raw & 0x01) == 0 and kind in ("OB", "FB", "FC", "DB"):
        flags.append("UNLINKED")
    if read_only:
        flags.append("READ_ONLY")
    if attribute_raw & 0x20:
        flags.append("NON_RETAIN")
    if (attribute_raw & 0x04) and kind in ("FB", "SFB"):
        flags.append("COMM_BLOCK")
    if kind == "FB" and agreserved_raw == 0:
        flags.append("CODE_VERSION1")

    return {
        "author": username.rstrip("\x00 ").strip(),
        "family": blockfname.rstrip("\x00 ").strip(),
        "name": blockname.rstrip("\x00 ").strip(),
        "version_raw": version_raw,
        "version": f"{version_raw >> 4}.{version_raw & 0x0F}",
        "blklang_raw": blklang_raw,
        "language": BLKLANG_NAMES.get(blklang_raw, f"LANG_{blklang_raw}"),
        "attribute_raw": attribute_raw,
        "password_raw": password_raw,
        "agreserved_raw": agreserved_raw,
        "know_how_protect": know_how_protect,
        "read_only": read_only,
        "flags": flags,
    }


def extract_decl_comments(text: str) -> list[str]:
    """Extract inline `//` comments from the declaration section (`VAR_*`/`STRUCT` before `BEGIN`)."""
    head = re.split(r"(?im)^\s*BEGIN\s*(?://.*)?$", text, maxsplit=1)[0]
    m = re.search(r"(?im)^\s*(?:VAR(?:_INPUT|_OUTPUT|_IN_OUT|_TEMP)?|STRUCT)\b", head)
    if not m:
        return []
    comms: list[str] = []
    for ln in head[m.start() :].splitlines():
        in_q = None
        cut = len(ln)
        for ci, ch in enumerate(ln):
            if in_q:
                if ch == in_q:
                    in_q = None
            else:
                if ch in ('"', "'"):
                    in_q = ch
                elif ch == "/" and ci + 1 < len(ln) and ln[ci + 1] == "/":
                    cut = ci
                    break
        if cut < len(ln):
            comms.append(ln[cut + 2 :])
    return comms


def resolve_user_jump_labels(
    jumps: list[dict],
    g2_labels: list[str],
    *,
    timestamps_match: bool,
) -> dict[int, str]:
    """Map `target_byte -> label` applying `PE-ICCAPX FUN_10095F24` `g2.T1 == g0.T1` gate."""
    out: dict[int, str] = {}
    if timestamps_match and len(g2_labels) == len(jumps):
        for j, u_lbl in zip(jumps, g2_labels):
            if u_lbl and j["target_byte"] not in out:
                out[j["target_byte"]] = u_lbl
    for j in jumps:
        if j["target_byte"] not in out:
            out[j["target_byte"]] = j["auto_label"]
    return out


def parse_s7cntid(data: bytes) -> dict:
    """Parse `s7asrcom/s7cntID.src` (8-byte little-endian container ID counter)."""
    if len(data) != 8:
        raise SrcError("CORRUPT_S7CNTID", len(data))
    last_id, reserved = unpack_from("<II", data, 0)
    return {"last_container_id": last_id, "reserved": reserved}


def read_s7asrcom(project_dir: str | Path, *, include_content: bool = False) -> dict:
    """Read `s7asrcom/` stored source containers, catalog rows, link symmetry, and files."""
    pdir = Path(project_dir)
    asr = pdir / "s7asrcom"
    if not asr.is_dir():
        return {"present": False, "s7cntid": None, "containers": []}

    cntid_p = asr / "s7cntID.src"
    cntid = parse_s7cntid(cntid_p.read_bytes()) if cntid_p.is_file() else None

    ref_p = asr / "S7CNTREF.DBF"
    if not ref_p.is_file():
        raise SrcError("MISSING_S7CNTREF", str(asr))
    ref_tbl = read_dbf_file(ref_p)

    containers: list[dict] = []
    max_cid = 0
    for r in ref_tbl.active_rows:
        cid = int(r["ID"].strip())
        max_cid = max(max_cid, cid)
        cdir = asr / f"{cid:08X}"
        cf = cdir / "S7CONTAI.DBF"
        lf = cdir / "S7LINKS.DBF"
        if not cf.is_file() or not lf.is_file():
            raise SrcError("MISSING_ASR_CONTAINER_DBF", str(cdir))

        lt = read_dbf_file(lf)
        res_links = [
            int(lr["TOI"].strip())
            for lr in lt.active_rows
            if int(lr["SOT"]) == ASR_CONTAINER_TYPE
            and int(lr["SOI"]) == cid
            and int(lr["TOT"]) == ASR_RES_TYPE
            and int(lr["RID"]) == 99
        ]
        fwd_links = {
            (int(lr["TOT"]), int(lr["TOI"]))
            for lr in lt.active_rows
            if int(lr["SOT"]) == ASR_CONTAINER_TYPE and int(lr["SOI"]) == cid and int(lr["RID"]) == 80
        }
        rev_links = {
            (int(lr["SOT"]), int(lr["SOI"]))
            for lr in lt.active_rows
            if int(lr["TOT"]) == ASR_CONTAINER_TYPE and int(lr["TOI"]) == cid and int(lr["RID"]) == 81
        }
        if fwd_links != rev_links:
            raise SrcError("ASYMMETRIC_ASR_LINKS", f"cid={cid} fwd={len(fwd_links)} rev={len(rev_links)}")

        ct = read_dbf_file(cf)
        disk_files = {
            p.name.upper()
            for p in cdir.iterdir()
            if p.is_file() and p.suffix.upper() not in (".DBF", ".MDX", ".LCK")
        }
        seen_files: set[str] = set()
        sources: list[dict] = []
        for sr in ct.active_rows:
            sid = int(sr["ID"].strip())
            stype = int(sr["TYPE"].strip())
            if stype not in ASR_SOURCE_TYPES:
                raise SrcError("UNKNOWN_ASR_SOURCE_TYPE", f"cid={cid} sid={sid} type=0x{stype:X}")
            if (stype, sid) not in fwd_links:
                raise SrcError("MISSING_ASR_SOURCE_LINK", f"cid={cid} sid={sid} type=0x{stype:X}")
            fname = sr["FILENAME"].strip()
            seen_files.add(fname.upper())
            fpath = cdir / fname
            if not fpath.is_file():
                raise SrcError("MISSING_ASR_SOURCE_FILE", str(fpath))
            raw_bytes = fpath.read_bytes()
            res03_raw = sr.get("RES03", "").encode("latin1", errors="replace").rstrip(b" \x00")
            entry: dict = {
                "id": sid,
                "type_id": stype,
                "type_hex": f"0x{stype:06X}",
                "kind": ASR_SOURCE_TYPES[stype],
                "name": sr["NAME"].strip(),
                "creator": sr["CREATOR"].strip(),
                "crdate1": int((sr["CRDATE1"] or "0").strip() or "0"),
                "crdate2": int((sr["CRDATE2"] or "0").strip() or "0"),
                "comment": sr["COMMENT"].strip(),
                "filename": fname,
                "rel_path": f"s7asrcom/{cid:08X}/{fname}",
                "version": int((sr["VERSION"] or "0").strip() or "0"),
                "size_bytes": len(raw_bytes),
                "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                "res03_raw_hex": res03_raw.hex(),
            }
            if include_content:
                entry["text"] = raw_bytes.decode("cp1252", errors="replace")
            sources.append(entry)

        orphans = sorted(disk_files - seen_files)
        if orphans:
            raise SrcError("ORPHAN_ASR_SOURCE_FILE", f"cid={cid} orphans={orphans}")
        if len(fwd_links) != len(sources):
            raise SrcError("DANGLING_ASR_LINK", f"cid={cid} links={len(fwd_links)} rows={len(sources)}")

        sources.sort(key=lambda x: x["id"])
        containers.append({
            "id": cid,
            "folder": f"{cid:08X}",
            "last_id": int((r["LASTID"] or "0").strip() or "0"),
            "name": r["NAME"].strip(),
            "creator": r["CREATOR"].strip(),
            "comment": r["COMMENT"].strip(),
            "version": int((r["VERSION"] or "0").strip() or "0"),
            "res_ids": sorted(res_links),
            "sources": sources,
        })

    if cntid is not None and cntid["last_container_id"] < max_cid:
        raise SrcError("S7CNTID_BEHIND_MAX_ID", (cntid["last_container_id"], max_cid))
    containers.sort(key=lambda c: c["id"])
    return {"present": True, "s7cntid": cntid, "containers": containers}
