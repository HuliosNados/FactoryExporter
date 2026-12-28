"""Subsystem 10 (`CALL / Operands`) parsers, reducers, and symbolic operand binders.

Algorithm provenance (`PE-ICCAPX`, read-only RE without native execution,
`research/CALL_10_01/SPEC.md` `C01`..`C10`):
- `group1.ADDINFO` (`0xFCF7FCF7`, `FUN_1006DB99`, `FUN_1006DD2B`, `FUN_1006E630`,
  `FUN_1006E833`): 116-byte header (`0x74`) with `list1_t1 @ 0x04..0x09` and
  `list2_t1 @ 0x0A..0x0F`, followed by `n1` (`& 0xFFFF`), `u32le list1_lens[n1]`,
  `n2` (`& 0xFFFF`), `u32le list2_lens[n2]`, `n3` (`& 0xFFFF`), `list3[n3]`
  (16B records, Sub08), then `list1` payloads and `list2` payloads to exact EOF.
  High 16 bits of `n1`/`n2`/`n3` may carry stack padding (`FUN_1006ECC2`).
- `list1` per-network CALL records (`FUN_10064032 -> FUN_100671A0 ->
  FUN_10065E24 + FUN_10065784 + FUN_1006647F`): serialized `CALL` statements
  with callee (`flag=1` 18B `va_access` or `flag=0` 7B `FUN_1000E55F`),
  instance DB, and formal/actual parameter records. Live callee SSB supplies
  authoritative formal parameter names when present and parameter counts match
  (`FUN_1006647F` `vars_read_item`), falling back to cached `list1` names.
- `list2` symbolic priority cache (`FUN_1000ED3C`, `FUN_10023FC3`): framed
  `0xF3 ... 0xF4` stream of `(7B operand + u16 repeat + u16 depth + u8 tc +
  u16 extra + cstr name)`. Strictly gated fallback for missing nested UDTs
  (`V1710CCK FB 1513`) or drifted instance DBs (`VS2 DB 8`), never overriding
  a valid live DB (`gate_3454 == PASS`).
- `70 0B` call parameter descriptors (`FUN_10068D8A`, `FUN_10041D54`): bit 31 = 1
  encodes an area-crossing bit pointer (`0x80..0x87 -> P/I/Q/M/DBX/DIX/L/V`);
  bit 31 = 0 encodes a 16-bit block/timer/counter/DB number in `hi16` (`lo16 == 0`).
- `alist_reduce` (`FUN_10051F4A`, `FUN_1004227F`, `FUN_10042B03`): reduces
  `BLD 1/2, 3/4, 7/8, 9/10, 14/15, 16/17` CALL envelopes (skipping nested
  `BLD 11 ... UC SFC 20` copy blocks), `BLD 5/6/18` and bare `T LD; TAK; T LD`
  / `TAR2; +AR2; DI; LAR2` complex parameter access macros, and `OPN DB n; <op> DB*`
  folding (unfolded via `alist_expand` on Sub12 `SUBBLKTYP 17/18/19` flag `0x40`).

Zero imports from `research/` and zero embedded proprietary DLL binary tables.
"""

from __future__ import annotations

import re
from struct import unpack_from

from coordinator.native_reader.impl.sub07_layout import array_element_offset
from coordinator.native_reader.impl.sub09_mc7 import (
    format_date,
    format_literal,
    format_operand,
    format_s5time,
    format_time,
    format_tod,
)

ADDINFO_MAGIC = 0xFCF7FCF7
ADDINFO_HEADER_LEN = 0x74
COMMENT_SUBBLK = {"OB": 17, "FB": 18, "FC": 19}

DECL_HEADERS = {
    "VAR_INPUT": "IN",
    "VAR_OUTPUT": "OUT",
    "VAR_IN_OUT": "IN_OUT",
    "VAR": "STAT",
    "VAR_TEMP": "TEMP",
}

DIRECT_PARAM_TYPES = frozenset({
    "TIMER",
    "COUNTER",
    "BLOCK_DB",
    "BLOCK_FB",
    "BLOCK_FC",
    "BLOCK_SDB",
})

TYPE_TO_WIDTH = {
    "BOOL": 1,
    "BYTE": 2,
    "CHAR": 2,
    "WORD": 3,
    "INT": 3,
    "S5TIME": 3,
    "DATE": 3,
    "TIMER": 3,
    "COUNTER": 3,
    "BLOCK_DB": 3,
    "BLOCK_FB": 3,
    "BLOCK_FC": 3,
    "BLOCK_SDB": 3,
    "DWORD": 4,
    "DINT": 4,
    "REAL": 4,
    "TIME": 4,
    "TIME_OF_DAY": 4,
}

TC_TO_WIDTH = {
    1: 1,
    2: 2,
    3: 2,
    4: 3,
    5: 3,
    9: 3,
    12: 3,
    23: 3,
    24: 3,
    25: 3,
    26: 3,
    28: 3,
    29: 3,
    6: 4,
    7: 4,
    8: 4,
    10: 4,
    11: 4,
}

ANY_TYPE_NAMES = {
    1: "BOOL",
    2: "BYTE",
    3: "CHAR",
    4: "WORD",
    5: "INT",
    6: "DWORD",
    7: "DINT",
    8: "REAL",
    9: "DATE",
    10: "TIME_OF_DAY",
    11: "TIME",
    12: "S5TIME",
    14: "DATE_AND_TIME",
    19: "STRING",
    23: "BLOCK_FB",
    24: "BLOCK_FC",
    25: "BLOCK_DB",
    26: "BLOCK_SDB",
    28: "COUNTER",
    29: "TIMER",
}

ANY_TYPE_BITS = {
    1: 1,
    2: 8,
    3: 8,
    4: 16,
    5: 16,
    6: 32,
    7: 32,
    8: 32,
    9: 16,
    10: 32,
    11: 32,
    12: 16,
    14: 64,
    23: 16,
    24: 16,
    25: 16,
    26: 16,
    28: 16,
    29: 16,
}

TYPE_NAME_TO_TC = {name: tc for tc, name in ANY_TYPE_NAMES.items()}

PTR_AREA_EN = {0: "P", 1: "I", 2: "Q", 3: "M", 4: "DBX", 5: "DIX", 6: "L", 7: "V"}
PTR_AREA_DE = {0: "P", 1: "E", 2: "A", 3: "M", 4: "DBX", 5: "DIX", 6: "L", 7: "V"}
# Unreduced `UC/CC { ... }` prints caller's stack area 0x87 (`V` from callee) as `L`.
PTR_UC_AREA_EN = {0: "P", 1: "I", 2: "Q", 3: "M", 4: "DBX", 5: "DIX", 6: "L", 7: "L"}
PTR_UC_AREA_DE = {0: "P", 1: "E", 2: "A", 3: "M", 4: "DBX", 5: "DIX", 6: "L", 7: "L"}
PTR_700B_AREA = PTR_AREA_EN

CALL_KIND_BY_AREA = {12: "FC", 13: "FB", 14: "SFC", 15: "SFB"}

CALL_OPEN_BLD = {
    1: ("FC_UNCOND", 2),
    3: ("FB_UNCOND", 4),
    7: ("FC_COND", 8),
    9: ("FB_COND", 10),
    14: ("MULTIINST_UNCOND", 15),
    16: ("MULTIINST_COND", 17),
}


class CallError(ValueError):
    """Structured fail-closed diagnostic for Subsystem 10 parsers."""

    def __init__(self, code: str, location: object):
        self.code = code
        self.location = location
        super().__init__(f"{code} at {location}")


def parse_g1_addinfo(data: bytes, *, strict: bool = True) -> dict:
    """Parse full `group1.ADDINFO` (`0xFCF7FCF7`) including `list1` and `list2` payloads."""
    if not data:
        return {
            "state": "EMPTY",
            "list1_t1": b"",
            "list2_t1": b"",
            "list1": [],
            "list2": [],
            "list3_count": 0,
            "exact_eof": True,
        }
    try:
        if len(data) < ADDINFO_HEADER_LEN:
            raise CallError("CORRUPT_ADDINFO_CONTAINER", len(data))
        magic, = unpack_from("<I", data, 0)
        if magic != ADDINFO_MAGIC:
            raise CallError("CORRUPT_ADDINFO_CONTAINER", f"magic=0x{magic:08x}")
        l1_t1 = data[4:10]
        l2_t1 = data[10:16]
        if len(data) == ADDINFO_HEADER_LEN:
            return {
                "state": "HEADER_ONLY",
                "list1_t1": l1_t1,
                "list2_t1": l2_t1,
                "list1": [],
                "list2": [],
                "list3_count": 0,
                "exact_eof": True,
            }
        if len(data) < ADDINFO_HEADER_LEN + 12:
            raise CallError("CORRUPT_ADDINFO_CONTAINER", len(data))

        pos = ADDINFO_HEADER_LEN
        # High 16 bits may hold uninitialized stack padding (PE-ICCAPX FUN_1006ECC2).
        n1 = unpack_from("<I", data, pos)[0] & 0xFFFF
        pos += 4
        if pos + n1 * 4 + 4 > len(data):
            raise CallError("CORRUPT_ADDINFO_CONTAINER", pos)
        l1_lens = [unpack_from("<I", data, pos + 4 * i)[0] for i in range(n1)]
        pos += n1 * 4

        n2 = unpack_from("<I", data, pos)[0] & 0xFFFF
        pos += 4
        if pos + n2 * 4 + 4 > len(data):
            raise CallError("CORRUPT_ADDINFO_CONTAINER", pos)
        l2_lens = [unpack_from("<I", data, pos + 4 * i)[0] for i in range(n2)]
        pos += n2 * 4

        n3 = unpack_from("<I", data, pos)[0] & 0xFFFF
        pos += 4
        if pos + n3 * 16 > len(data):
            raise CallError("CORRUPT_ADDINFO_CONTAINER", pos)
        pos += n3 * 16

        list1: list[bytes] = []
        for ln in l1_lens:
            if pos + ln > len(data):
                raise CallError("CORRUPT_ADDINFO_CONTAINER", pos)
            list1.append(data[pos : pos + ln])
            pos += ln

        list2: list[bytes] = []
        for ln in l2_lens:
            if pos + ln > len(data):
                raise CallError("CORRUPT_ADDINFO_CONTAINER", pos)
            list2.append(data[pos : pos + ln])
            pos += ln

        if pos != len(data):
            raise CallError("CORRUPT_ADDINFO_CONTAINER", f"trailing={len(data) - pos}")

        return {
            "state": "EXTENDED",
            "list1_t1": l1_t1,
            "list2_t1": l2_t1,
            "list1": list1,
            "list2": list2,
            "list3_count": n3,
            "exact_eof": True,
        }
    except CallError:
        if strict:
            raise
        return {
            "state": "CORRUPT",
            "list1_t1": b"",
            "list2_t1": b"",
            "list1": [],
            "list2": [],
            "list3_count": 0,
            "exact_eof": False,
        }


def _read_op_7b(buf: bytes, pos: int, end: int) -> tuple[dict, int]:
    if pos + 7 > end:
        raise CallError("CORRUPT_LIST1_RECORD", pos)
    db_num, wa, addr = unpack_from("<HBI", buf, pos)
    return {
        "kind": "global",
        "db_num": db_num,
        "area": wa & 0x1F,
        "width": wa >> 5,
        "addr": addr,
    }, pos + 7


def _read_va_18b(buf: bytes, pos: int, end: int) -> tuple[dict, int]:
    if pos + 18 > end:
        raise CallError("CORRUPT_LIST1_RECORD", pos)
    off1, off2, tc, sub_idx, bsz, sv1, sec = unpack_from("<iiBHIHB", buf, pos)
    return {
        "kind": "va",
        "off1": off1,
        "off2": off2,
        "type_code": tc,
        "sub_idx": sub_idx,
        "bit_size": bsz,
        "sv1": sv1,
        "section": sec,
    }, pos + 18


def parse_list1_network(blob: bytes) -> list[dict]:
    """Parse one network's `list1` serialized CALL records (`FUN_10064032 -> FUN_100671A0`)."""
    calls: list[dict] = []
    pos = 0
    total = len(blob)
    while pos < total:
        if pos + 4 > total:
            raise CallError("CORRUPT_LIST1_RECORD", pos)
        rec_len, = unpack_from("<I", blob, pos)
        rec_end = pos + 4 + rec_len
        if rec_len < 13 or rec_end > total:
            raise CallError("CORRUPT_LIST1_RECORD", pos)
        p = pos + 4
        callee_t2 = blob[p : p + 6]
        p += 6
        op = blob[p]
        if op != 0x42:
            raise CallError("CORRUPT_LIST1_RECORD", f"op=0x{op:02x}")
        insn_idx, = unpack_from("<H", blob, p + 1)
        p += 3

        if p >= rec_end:
            raise CallError("CORRUPT_LIST1_RECORD", p)
        c_flag = blob[p]
        p += 1
        if c_flag == 1:
            callee, p = _read_va_18b(blob, p, rec_end)
        elif c_flag == 0:
            callee, p = _read_op_7b(blob, p, rec_end)
        else:
            raise CallError("CORRUPT_LIST1_RECORD", f"c_flag={c_flag}")

        if p >= rec_end:
            raise CallError("CORRUPT_LIST1_RECORD", p)
        i_flag = blob[p]
        p += 1
        if i_flag == 1:
            inst_db, p = _read_va_18b(blob, p, rec_end)
        elif i_flag == 0:
            inst_db, p = _read_op_7b(blob, p, rec_end)
        else:
            raise CallError("CORRUPT_LIST1_RECORD", f"i_flag={i_flag}")

        if p + 2 > rec_end:
            raise CallError("CORRUPT_LIST1_RECORD", p)
        n_params, = unpack_from("<H", blob, p)
        p += 2

        params: list[dict] = []
        while p < rec_end and blob[p] != 0:
            nul = blob.find(b"\x00", p, rec_end)
            if nul < 0:
                raise CallError("CORRUPT_LIST1_RECORD", p)
            pname = blob[p:nul].decode("cp1252")
            p = nul + 1
            if p + 11 > rec_end:
                raise CallError("CORRUPT_LIST1_RECORD", p)
            sec, ptc, pextra, ps8, phash = unpack_from("<BBHHI", blob, p)
            p += 10
            a_flag = blob[p]
            p += 1
            if a_flag == 1:
                actual, p = _read_va_18b(blob, p, rec_end)
            elif a_flag == 0:
                actual, p = _read_op_7b(blob, p, rec_end)
                if p + 5 > rec_end:
                    raise CallError("CORRUPT_LIST1_RECORD", p)
                atc, aextra, arep = unpack_from("<BHH", blob, p)
                p += 5
                actual["type_code"] = atc
                actual["type_extra"] = aextra
                actual["repeat"] = arep
            else:
                raise CallError("CORRUPT_LIST1_RECORD", f"a_flag={a_flag}")
            if p + 4 > rec_end:
                raise CallError("CORRUPT_LIST1_RECORD", p)
            in_rel, out_rel = unpack_from("<HH", blob, p)
            p += 4
            params.append({
                "name": pname,
                "section": sec,
                "type_code": ptc,
                "type_extra": pextra,
                "s8": ps8,
                "attr_hash": phash,
                "actual": actual,
                "in_rel": in_rel,
                "out_rel": out_rel,
            })

        if p >= rec_end or blob[p] != 0 or p + 1 != rec_end:
            raise CallError("CORRUPT_LIST1_RECORD", p)
        calls.append({
            "op": op,
            "insn_idx": insn_idx,
            "callee_t2_hex": callee_t2.hex(),
            "callee": callee,
            "inst_db": inst_db,
            "n_params": n_params,
            "params": params,
        })
        pos = rec_end
    return calls


def parse_list2_blobs(blobs: list[bytes]) -> list[dict]:
    """Parse `group1.ADDINFO` `list2` (`0xF3 ... 0xF4`, `FUN_1000ED3C` / `FUN_10023FC3`)."""
    entries: list[dict] = []
    for idx, blob in enumerate(blobs):
        if not blob:
            continue
        if len(blob) < 2 or blob[0] != 0xF3 or blob[-1] != 0xF4:
            raise CallError("CORRUPT_LIST2_STREAM", idx)
        p = 1
        end = len(blob) - 1
        while p < end:
            if p + 14 >= end:
                raise CallError("CORRUPT_LIST2_STREAM", p)
            db_num, wa, addr = unpack_from("<HBI", blob, p)
            p += 7
            repeat, depth, tc, extra = unpack_from("<HHBH", blob, p)
            p += 7
            nul = blob.find(b"\x00", p, end)
            if nul < 0:
                raise CallError("CORRUPT_LIST2_STREAM", p)
            name = blob[p:nul].decode("cp1252")
            p = nul + 1
            entries.append({
                "db_num": db_num,
                "area": wa & 0x1F,
                "width": wa >> 5,
                "addr": addr,
                "repeat": repeat,
                "depth": depth,
                "type_code": tc,
                "type_extra": extra,
                "name": name,
            })
    return entries


def index_list2(entries: list[dict]) -> dict[tuple[int, int, int, int], str]:
    """Index `list2` entries by `(db_num, area, width, addr)`."""
    return {(e["db_num"], e["area"], e["width"], e["addr"]): e["name"] for e in entries}


def decode_700b_descriptor(word: int) -> dict:
    """Decode one 32-bit `70 0B` call-parameter descriptor (`FUN_10068D8A` / `FUN_10041D54`)."""
    if not (0 <= word <= 0xFFFFFFFF):
        raise CallError("CORRUPT_700B_DESCRIPTOR", word)
    if word & 0x80000000:
        ac = (word >> 24) & 0x0F
        if ac not in PTR_700B_AREA:
            raise CallError("CORRUPT_700B_DESCRIPTOR", f"area=0x{0x80 | ac:02x}")
        bit_addr = word & 0x7FFFF
        return {
            "kind": "area_pointer",
            "area_byte": 0x80 | ac,
            "area_name": PTR_700B_AREA[ac],
            "byte": bit_addr >> 3,
            "bit": bit_addr & 7,
            "raw": word,
        }
    lo16 = word & 0xFFFF
    hi16 = word >> 16
    if lo16 != 0:
        raise CallError("CORRUPT_700B_DESCRIPTOR", f"non_ptr_lo16=0x{lo16:04x}")
    return {
        "kind": "typed_number",
        "number": hi16,
        "raw": word,
    }


def extract_bld_call_envelopes(insns: list[dict]) -> list[dict]:
    """Extract `BLD 1/2, 3/4, 7/8, 9/10, 14/15, 16/17` CALL envelopes from MC7 instructions.

    Skips nested `BLD 11 ... UC SFC 20` (`BLKMOV` complex parameter copy-in/copy-out,
    which has no `BLD 12` closer) so the outer `UC` callee is never confused with
    an inner `UC SFC 20`.
    """
    envelopes: list[dict] = []
    i = 0
    n = len(insns)
    while i < n:
        cur = insns[i]
        if cur["op"] == 0x8E and cur["val_lo"] in CALL_OPEN_BLD:
            open_code = cur["val_lo"]
            env_kind, close_code = CALL_OPEN_BLD[open_code]
            j = i + 1
            uc_ins = None
            opn_di = None
            add_ar2 = 0
            nested_bld11 = 0
            in_bld11 = False
            while j < n:
                nxt = insns[j]
                if nxt["op"] == 0x8E and nxt["val_lo"] == close_code:
                    break
                if nxt["op"] == 0x8E and nxt["val_lo"] == 11:
                    in_bld11 = True
                    nested_bld11 += 1
                    j += 1
                    continue
                if in_bld11:
                    if nxt["op"] == 0x40:
                        in_bld11 = False
                    j += 1
                    continue
                if nxt["op"] == 0x40 and uc_ins is None:
                    uc_ins = nxt
                elif nxt["op"] == 0x50 and nxt["area"] == 6 and nxt["mode"] == 1 and opn_di is None:
                    # Only direct `OPN DI <db>` (mode == 1) names an instance DB;
                    # indirect `OPN DI [LW n]` (mode == 15) in multi-instance calls
                    # holds a local stack byte offset, never a DB number.
                    opn_di = nxt["val_lo"]
                elif nxt["op"] == 0x90 and uc_ins is None:
                    add_ar2 += nxt["val_lo"]
                j += 1
            closed = j < n
            decoded_700b = (
                [decode_700b_descriptor(w) for w in uc_ins["call_params"]]
                if (uc_ins is not None and uc_ins["call_params"] is not None)
                else []
            )
            envelopes.append({
                "start_idx": i,
                "end_idx": j if closed else i,
                "open_bld": open_code,
                "close_bld": close_code,
                "kind": env_kind,
                "closed": closed,
                "uc_area": uc_ins["area"] if uc_ins is not None else None,
                "uc_number": uc_ins["val_lo"] if uc_ins is not None else None,
                "opn_di": opn_di,
                "add_ar2_bits": add_ar2,
                "nested_bld11": nested_bld11,
                "params_700b": decoded_700b,
            })
            i = j + 1 if closed else i + 1
            continue
        i += 1
    return envelopes


def count_raw_macros(insns: list[dict]) -> dict[str, int]:
    """Count raw complex parameter macro sequences in one network's MC7 instruction list."""
    counts: dict[str, int] = {}
    i = 0
    n = len(insns)
    while i < n:
        ins = insns[i]
        if ins["op"] == 0x8E and ins["val_lo"] in (5, 6, 18):
            tag = f"BLD_{ins['val_lo']}"
            counts[tag] = counts.get(tag, 0) + 1
        elif (
            ins["op"] == 0x11
            and ins["area"] == 7
            and ins["width"] == 4
            and i + 2 < n
            and insns[i + 1]["op"] == 0xE3
            and insns[i + 2]["op"] == 0x11
            and insns[i + 2]["area"] == 7
            and insns[i + 2]["width"] == 4
        ):
            if i == 0 or not (insns[i - 1]["op"] == 0x8E and insns[i - 1]["val_lo"] in (5, 18)):
                counts["bare_T_TAK_T"] = counts.get("bare_T_TAK_T", 0) + 1
        elif ins["op"] == 0x15 and ins["area"] == 7 and i + 3 < n and insns[i + 1]["op"] == 0x90:
            counts["bare_TAR2_addAR2"] = counts.get("bare_TAR2_addAR2", 0) + 1
        i += 1
    return counts


def reduce_param_macros(insns: list[dict]) -> list[dict]:
    """Reduce `BLD 5/6/18`, bare `T LD; TAK; T LD`, and bare `TAR2; +AR2; DI; LAR2` macros.

    Matches `PE-ICCAPX` `FUN_1004227F` and `FUN_10042B03`.
    """
    out: list[dict] = []
    i = 0
    n = len(insns)
    while i < n:
        cur = insns[i]
        # 1. BLD 5 (FC complex parameter member access): 14-insn (v2) or 11-insn (v1).
        if cur["op"] == 0x8E and cur["val_lo"] == 5:
            if (
                i + 13 < n
                and insns[i + 1]["op"] == 0x11
                and insns[i + 2]["op"] == 0xE3
                and insns[i + 3]["op"] == 0x11
                and insns[i + 4]["mode"] in (2, 3)
            ):
                fin = dict(insns[i + 13])
                fin["macro"] = {
                    "kind": "BLD5_14",
                    "param_idx": insns[i + 4]["val_lo"] >> 1,
                    "member_bit_off": fin["val_lo"],
                }
                if "auto_label" in cur:
                    fin["auto_label"] = cur["auto_label"]
                out.append(fin)
                i += 14
                continue
            if i + 10 < n and insns[i + 1]["mode"] in (2, 3) and insns[i + 2]["op"] == 0x12:
                fin = dict(insns[i + 10])
                fin["macro"] = {
                    "kind": "BLD5_11",
                    "param_idx": insns[i + 1]["val_lo"] >> 1,
                    "member_bit_off": fin["val_lo"],
                }
                if "auto_label" in cur:
                    fin["auto_label"] = cur["auto_label"]
                out.append(fin)
                i += 11
                continue
        # 2. BLD 6 (4-insn parameter pointer load; STATIC_ASM_AND_SYNTHETIC_ONLY).
        if cur["op"] == 0x8E and cur["val_lo"] == 6 and i + 3 < n:
            fin = dict(insns[i + 3])
            fin["macro"] = {"kind": "BLD6_4", "raw_len": 4}
            if "auto_label" in cur:
                fin["auto_label"] = cur["auto_label"]
            out.append(fin)
            i += 4
            continue
        # 3. BLD 18 (FB IN_OUT STRUCT/UDT member access, 12-insn; verified 886/886 in corpus).
        #    BLD 18; T LD; TAK; T LD; L DIW[AR2,P#off]; T LW; OPN DB[LW];
        #    L DID[AR2,P#off+2]; LAR1; L LD; L LD; <OP> [AR1,P#member_off]
        if cur["op"] == 0x8E and cur["val_lo"] == 18:
            if (
                i + 11 < n
                and insns[i + 1]["op"] == 0x11
                and insns[i + 1]["area"] == 7
                and insns[i + 2]["op"] == 0xE3
                and insns[i + 3]["op"] == 0x11
                and insns[i + 3]["area"] == 7
                and insns[i + 4]["op"] == 0x10
                and insns[i + 4]["area"] == 6
                and insns[i + 4]["mode"] == 7
                and insns[i + 5]["op"] == 0x11
                and insns[i + 5]["area"] == 7
                and insns[i + 6]["op"] == 0x50
                and insns[i + 6]["area"] == 5
                and insns[i + 6]["mode"] == 15
                and insns[i + 7]["op"] == 0x10
                and insns[i + 7]["area"] == 6
                and insns[i + 7]["mode"] == 7
                and insns[i + 8]["op"] == 0xF6
                and insns[i + 9]["op"] == 0x10
                and insns[i + 9]["area"] == 7
                and insns[i + 10]["op"] == 0x10
                and insns[i + 10]["area"] == 7
                and insns[i + 11]["area"] == 11
                and insns[i + 11]["mode"] == 4
            ):
                fin = dict(insns[i + 11])
                fin["macro"] = {
                    "kind": "BLD18_12",
                    "di_bit_off": insns[i + 4]["val_lo"],
                    "member_bit_off": fin["val_lo"],
                }
                if "auto_label" in cur:
                    fin["auto_label"] = cur["auto_label"]
                out.append(fin)
                i += 12
                continue
        # 4. Bare 8-insn FB IN/IN_OUT TIMER/COUNTER/BLOCK_* parameter access:
        #    T LD; TAK; T LD; L DIW[AR2,P#off]; T LW; L LD; L LD; <OP> T/C/DB/FC[LW]
        if (
            cur["op"] == 0x11
            and cur["area"] == 7
            and cur["width"] == 4
            and i + 7 < n
            and insns[i + 1]["op"] == 0xE3
            and insns[i + 2]["op"] == 0x11
            and insns[i + 2]["area"] == 7
            and insns[i + 2]["width"] == 4
            and insns[i + 3]["op"] == 0x10
            and insns[i + 3]["area"] == 6
            and insns[i + 3]["mode"] == 7
            and insns[i + 4]["op"] == 0x11
            and insns[i + 4]["area"] == 7
            and insns[i + 4]["width"] == 3
            and insns[i + 5]["op"] == 0x10
            and insns[i + 5]["area"] == 7
            and insns[i + 5]["width"] == 4
            and insns[i + 6]["op"] == 0x10
            and insns[i + 6]["area"] == 7
            and insns[i + 6]["width"] == 4
            and insns[i + 7]["mode"] == 15
        ):
            fin = dict(insns[i + 7])
            fin["macro"] = {
                "kind": "TTAK_8_DI_PARAM",
                "di_bit_off": insns[i + 3]["val_lo"],
            }
            if "auto_label" in cur:
                fin["auto_label"] = cur["auto_label"]
            out.append(fin)
            i += 8
            continue
        # 5. Bare large-offset FB STAT/multi-instance (> 4095.7):
        #    TAR2 LD; [+AR2 P#...]+; <OP> DI*[AR2,P#...]; LAR2 LD
        if cur["op"] == 0x15 and cur["area"] == 7 and i + 3 < n and insns[i + 1]["op"] == 0x90:
            j = i + 1
            extra_bits = 0
            while j < n and insns[j]["op"] == 0x90:
                extra_bits += insns[j]["val_lo"]
                j += 1
            if (
                j + 1 < n
                and insns[j]["area"] == 6
                and insns[j]["mode"] == 7
                and insns[j + 1]["op"] == 0x13
                and insns[j + 1]["area"] == 7
            ):
                fin = dict(insns[j])
                fin["val_lo"] = extra_bits + fin["val_lo"]
                fin["macro"] = {"kind": "TAR2_LARGE_DI", "total_bit_off": fin["val_lo"]}
                if "auto_label" in cur:
                    fin["auto_label"] = cur["auto_label"]
                out.append(fin)
                i = j + 2
                continue
        out.append(cur)
        i += 1
    return out


def parse_comment_opn_flags(
    mc5: bytes,
    addinfo: bytes,
    n_nets: int,
    *,
    strict: bool = False,
) -> list[set[int]]:
    """Extract per-network 1-based statement indices carrying flag `0x40` (explicit `OPN DB`).

    Reads the Sub12 comment subblock (`SUBBLKTYP = 17 OB / 18 FB / 19 FC`,
    `PE-ICCAPX FUN_100967FF -> FUN_10090EBD -> alist_expand` at `0x100882B7`).
    """
    if not mc5 and not addinfo:
        return [set() for _ in range(n_nets)]
    if len(addinfo) < 2 + 2 * n_nets:
        if strict:
            raise CallError("CORRUPT_COMMENT_FLAGS", len(addinfo))
        return [set() for _ in range(n_nets)]
    cnt, = unpack_from("<H", addinfo, 0)
    if cnt != n_nets:
        if strict:
            raise CallError("CORRUPT_COMMENT_FLAGS", (cnt, n_nets))
        return [set() for _ in range(n_nets)]
    lens = [unpack_from("<H", addinfo, 2 + 2 * i)[0] for i in range(n_nets)]
    out: list[set[int]] = []
    pos = 0
    for ln in lens:
        if pos + ln > len(mc5):
            if strict:
                raise CallError("CORRUPT_COMMENT_FLAGS", pos)
            out.append(set())
            pos += ln
            continue
        chunk = mc5[pos : pos + ln]
        pos += ln
        flags40: set[int] = set()
        if len(chunk) >= 6:
            p, = unpack_from("<H", chunk, 3)
            stmt = 0
            while p + 6 <= len(chunk):
                tlen, delta, flg, _res = unpack_from("<HHBB", chunk, p)
                p += 6
                stmt += delta
                if flg & 0x40:
                    flags40.add(stmt)
                p += tlen
        out.append(flags40)
    return out


def fold_opn_db_stateful(
    insns: list[dict],
    opn_flags: set[int] | None = None,
    *,
    statement_offset: int = 0,
    pending_opn40: bool = False,
) -> tuple[list[dict], int, bool]:
    """Fold `OPN DB n; <op> DB*` using the PE-ICCAPX latching `0x40` flag state machine.

    Proven in `PE-ICCAPX` (`0x10088274..0x100882BB` and `0x1008836D..0x10088385`):
    - When a statement index `stmt_idx` carries Sub12 flag `0x40`, `pending_opn40`
      latches `True`.
    - If the current instruction is NOT an `OPN DB` or folded `DB` pair (for instance
      when stale `group2` indices shifted), `pending_opn40` remains latched until the
      next standalone or foldable `OPN DB` instruction consumes and clears it.
    - Returns `(folded_insns, next_statement_offset, next_pending_opn40)`.
    """
    flags = opn_flags or set()
    out: list[dict] = []
    i = 0
    stmt_idx = statement_offset
    pending = pending_opn40
    while i < len(insns):
        cur = insns[i]
        if (
            cur["op"] == 0x50
            and cur["area"] == 5
            and cur["mode"] == 1
            and i + 1 < len(insns)
            and "auto_label" not in insns[i + 1]
            and insns[i + 1]["area"] == 5
            and insns[i + 1]["mode"] == 1
            and insns[i + 1]["op"] != 0x50
        ):
            stmt_idx += 1
            if stmt_idx in flags:
                pending = True
            if pending:
                # PE-ICCAPX `0x100882AB`: clears [ebp-0x21] when expanding folded OPN DB.
                pending = False
                out.append(cur)
                out.append(insns[i + 1])
                stmt_idx += 1
                if stmt_idx in flags:
                    pending = True
            else:
                nxt = dict(insns[i + 1], folded_db=cur["val_lo"])
                if "auto_label" in cur:
                    nxt["auto_label"] = cur["auto_label"]
                out.append(nxt)
            i += 2
        else:
            stmt_idx += 1
            if stmt_idx in flags:
                pending = True
            # PE-ICCAPX `0x10088371..0x10088385`: explicit unfolded OPN DB clears latch.
            if pending and cur["op"] == 0x50 and cur["area"] == 5:
                pending = False
            out.append(cur)
            i += 1
    return out, stmt_idx, pending


def fold_opn_db_with_flags(
    insns: list[dict], opn_flags: set[int] | None = None, *, statement_offset: int = 0,
) -> list[dict]:
    """Keep explicit OPN at Sub12 flag 0x40 positions, counted from the network start.

    The comment stream counts a CALL and each connected parameter separately.
    A fragment after a CALL therefore starts beyond the printed line count.
    """
    out, _, _ = fold_opn_db_stateful(insns, opn_flags, statement_offset=statement_offset)
    return out


def parse_decl_names(data: bytes) -> list[tuple[str, str, tuple]]:
    """Parse `group1.MC5CODE` declaration text preserving exact original identifier case."""
    if not data:
        return []
    text = data.decode("cp1252", errors="replace").rstrip("\x00")
    text = re.split(r"(?im)^\s*BEGIN\s*(?://.*)?$", text, maxsplit=1)[0]
    text = re.sub(
        r"""'(?:\$.|[^'])*'|"[^"]*"|//[^\n]*|\{[^}]*\}""",
        lambda m: " " if m[0].startswith(("//", "{")) else m[0],
        text,
    )
    text = re.sub(r"(?i)(ARRAY\s*\[[^]]+\])\s*OF\s*", r"\1 OF ", text)
    lines = iter(s.strip() for s in text.splitlines() if s.strip())

    def parse_spec(spec: str, inline: bool = False) -> tuple:
        s_up = spec.strip().upper()
        if s_up == "STRUCT":
            children = []
            csec = None
            for ln in lines:
                if re.fullmatch(r"END_STRUCT\s*;?", ln, re.I):
                    return ("INSTANCE" if csec else "STRUCT", children)
                if inline and ln.upper() in DECL_HEADERS:
                    csec = DECL_HEADERS[ln.upper()]
                    continue
                nm, sp = parse_field(ln)
                children.append((csec or "STAT", nm, sp))
            raise CallError("CORRUPT_DECL_TEXT", "unclosed STRUCT")
        arr = re.fullmatch(r"ARRAY\s*\[([^]]+)\]\s*OF\s+(.+)", spec.strip(), re.I)
        if arr:
            bounds = tuple(tuple(map(int, p.split(".."))) for p in arr[1].split(","))
            return ("ARRAY", bounds, parse_spec(arr[2]))
        return ("LEAF", s_up)

    def parse_field(ln: str) -> tuple[str, tuple]:
        nm, sep, body = ln.partition(":")
        if not sep or not nm.strip():
            raise CallError("CORRUPT_DECL_TEXT", ln)
        spec = re.split(r":=|;", body, maxsplit=1)[0].strip()
        return nm.strip(), parse_spec(spec)

    out: list[tuple[str, str, tuple]] = []
    sec: str | None = None
    for ln in lines:
        up = ln.upper()
        if up in DECL_HEADERS:
            sec = DECL_HEADERS[up]
        elif up == "END_VAR":
            sec = None
        elif sec and up == "STRUCT":
            if not out:
                raise CallError("CORRUPT_DECL_TEXT", "orphan inline STRUCT")
            psec, pnm, psp = out[-1]
            out[-1] = (psec, pnm, ("INLINE", psp, parse_spec(ln, inline=True)))
        elif sec:
            nm, sp = parse_field(ln)
            tag = "RET_VAL" if nm.upper() == "RET_VAL" and sec == "OUT" else sec
            out.append((tag, nm, sp))
        elif up == "STRUCT":
            out.append(("STAT", "", parse_spec(ln)))
    return out


def resolve_decl_tree(
    decls: list[tuple[str, str, tuple]],
    blocks_ssb: dict[tuple[str, int], dict],
    sym_by_name: dict[str, str],
) -> list[tuple[str, str, tuple]]:
    """Expand folder-local `UDT`/`FB`/`SFB` references inside parsed declaration trees."""
    def exp_spec(sp: tuple, depth: int = 0) -> tuple:
        if depth > 8:
            return sp
        tag = sp[0]
        if tag in ("STRUCT", "INSTANCE"):
            return (tag, [(csec, cnm, exp_spec(csp, depth + 1)) for csec, cnm, csp in sp[1]])
        if tag == "ARRAY":
            return ("ARRAY", sp[1], exp_spec(sp[2], depth + 1))
        if tag == "INLINE":
            return exp_spec(sp[2], depth + 1)
        if tag == "LEAF":
            s = sp[1]
            if re.fullmatch(r'"[^"]+"', s):
                s = sym_by_name.get(s[1:-1].upper(), s)
            m = re.fullmatch(r"(S?FB|UDT)\s*(\d+)", s)
            if m:
                tkey = (m[1], int(m[2]))
                if tkey in blocks_ssb and blocks_ssb[tkey]["text"]:
                    sub_d = parse_decl_names(blocks_ssb[tkey]["text"])
                    if m[1] == "UDT" and len(sub_d) == 1 and sub_d[0][2][0] == "STRUCT":
                        return exp_spec(sub_d[0][2], depth + 1)
                    if m[1] in ("FB", "SFB"):
                        return (
                            "INSTANCE",
                            [(csec, cnm, exp_spec(csp, depth + 1)) for csec, cnm, csp in sub_d if csec != "TEMP"],
                        )
            return sp
        return sp

    return [(sec, nm, exp_spec(sp)) for sec, nm, sp in decls]


def _decl_matches_layout_node(lf: dict, nsp: tuple) -> bool:
    """Return True if a parsed declaration node structurally matches a layout field."""
    ltype = lf["type"]
    tag = nsp[0]
    if ltype == "ARRAY":
        if tag != "ARRAY" or tuple(lf.get("bounds", ())) != tuple(nsp[1]):
            return False
        return _decl_matches_layout_node(lf["element"], nsp[2])
    if "fields" in lf:
        if tag not in ("STRUCT", "INSTANCE"):
            return False
        if len(lf["fields"]) != len(nsp[1]):
            return False
        return all(_decl_matches_layout_node(cf, cn[2]) for cf, cn in zip(lf["fields"], nsp[1]))
    if tag != "LEAF":
        return False
    leaf_base = nsp[1].split("[", 1)[0].strip().upper()
    return leaf_base == ltype


def build_bit_index(
    layout_fields: list[dict],
    named_decls: list[tuple[str, str, tuple]],
    *,
    allow_prefix: bool = False,
) -> tuple[bool, dict, dict, dict]:
    """Walk `impl.sub07_layout` fields and named declarations in lockstep to build bit-offset maps.

    When `allow_prefix=True` (used for `VAR_TEMP` when `group0` SSB carries trailing
    unnamed compiler temporaries beyond `group1` text, e.g. `21455-48 FC23`), a shorter
    `named_decls` prefix is bound only if every prefix field matches in type and structure.
    """
    by_bit: dict[tuple[int, int], tuple[str, str]] = {}
    by_bit_any: dict[int, list[tuple[str, str, int]]] = {}
    param_sub: dict[int, tuple[str, dict, dict]] = {}

    def walk_fields(lfields, ndecls, prefix: str, base_bit: int, out_b: dict, out_a: dict) -> bool:
        if len(lfields) != len(ndecls):
            return False
        for lf, (_sec, nm, nsp) in zip(lfields, ndecls):
            path = f"{prefix}.{nm}" if (prefix and nm) else (nm or prefix)
            ltype = lf["type"]
            bit = base_bit + lf["bit_offset"]
            out_a.setdefault(bit, []).append((path, ltype, lf.get("bit_size", 0)))
            if ltype in TYPE_TO_WIDTH and not lf.get("inout_pointer"):
                out_b[(bit, TYPE_TO_WIDTH[ltype])] = (path, ltype)
            elif "fields" in lf and not lf.get("inout_pointer"):
                if nsp[0] in ("STRUCT", "INSTANCE"):
                    walk_fields(lf["fields"], nsp[1], path, bit, out_b, out_a)
            elif ltype == "ARRAY" and not lf.get("inout_pointer"):
                bounds = lf["bounds"]
                total = 1
                for lo, hi in bounds:
                    total *= hi - lo + 1
                if total <= 4096 and nsp[0] == "ARRAY":
                    elem_l = lf["element"]
                    elem_n = nsp[2]

                    def rec_arr(dim: int, cur_idx: tuple[int, ...]) -> None:
                        lo, hi = bounds[dim]
                        for v in range(lo, hi + 1):
                            nxt = cur_idx + (v,)
                            if dim + 1 < len(bounds):
                                rec_arr(dim + 1, nxt)
                            else:
                                eoff = bit + array_element_offset(lf, nxt)
                                ep = f"{path}[{','.join(str(x) for x in nxt)}]"
                                et = elem_l["type"]
                                out_a.setdefault(eoff, []).append((ep, et, elem_l.get("bit_size", 0)))
                                if et in TYPE_TO_WIDTH:
                                    out_b[(eoff, TYPE_TO_WIDTH[et])] = (ep, et)
                                elif "fields" in elem_l and elem_n[0] in ("STRUCT", "INSTANCE"):
                                    walk_fields(elem_l["fields"], elem_n[1], ep, eoff, out_b, out_a)

                    rec_arr(0, ())
        return True

    if len(named_decls) == 1 and named_decls[0][1] == "" and named_decls[0][2][0] == "STRUCT":
        if len(layout_fields) == 1 and layout_fields[0]["type"] == "STRUCT" and "fields" in layout_fields[0]:
            ok = walk_fields(
                layout_fields[0]["fields"],
                named_decls[0][2][1],
                "",
                layout_fields[0]["bit_offset"],
                by_bit,
                by_bit_any,
            )
        else:
            ok = walk_fields(layout_fields, named_decls[0][2][1], "", 0, by_bit, by_bit_any)
    else:
        effective_lfields = layout_fields
        prefix_matched = False
        if allow_prefix and 0 < len(named_decls) < len(layout_fields):
            cand = layout_fields[: len(named_decls)]
            if all(_decl_matches_layout_node(lf, nd[2]) for lf, nd in zip(cand, named_decls)):
                effective_lfields = cand
                prefix_matched = True
        ok = walk_fields(effective_lfields, named_decls, "", 0, by_bit, by_bit_any)
        if ok and not prefix_matched and len(layout_fields) == len(named_decls):
            for pi, (lf, (_sec, nm, nsp)) in enumerate(zip(layout_fields, named_decls), 1):
                sub_b: dict = {}
                sub_a: dict = {}
                if "fields" in lf and nsp[0] in ("STRUCT", "INSTANCE"):
                    walk_fields(lf["fields"], nsp[1], nm, 0, sub_b, sub_a)
                param_sub[pi] = (nm, sub_b, sub_a)
    return ok, by_bit, by_bit_any, param_sub


def build_inout_sub_index(
    layout_fields: list[dict],
    named_decls: list[tuple[str, str, tuple]],
    ssb_nodes: list[dict] | None = None,
) -> dict[int, tuple[str, dict, dict]]:
    """Map FB `IN_OUT` complex-pointer `di_bit_off -> (name, sub_by_bit, sub_by_any)`.

    Used to resolve 12-instruction `BLD 18` member accesses (`L DIW[AR2,P#off]; ...
    <OP> [AR1,P#member_off]`) to `#InOutParam.Member`. Because `impl.sub07_layout`
    represents an `IN_OUT` complex parameter as a 48-bit pointer (`inout_pointer=True`)
    without expanding its pointed-to structure into the FB's own instance offsets,
    we compute the pointed-to structure's relative layout from its binary SSB node.
    """
    from coordinator.native_reader.impl.sub07_layout import compute_layout

    if len(layout_fields) != len(named_decls):
        return {}
    node_by_start: dict[int, dict] = {}

    def _index_ssb(nodes: list[dict]) -> None:
        for nd in nodes:
            if "start" in nd:
                node_by_start[nd["start"]] = nd
            if nd.get("children"):
                _index_ssb(nd["children"])
            if nd.get("element") and isinstance(nd["element"], dict):
                _index_ssb([nd["element"]])

    _index_ssb(ssb_nodes or [])
    out: dict[int, tuple[str, dict, dict]] = {}
    for lf, (_sec, nm, nsp) in zip(layout_fields, named_decls):
        if not lf.get("inout_pointer") or nsp[0] not in ("STRUCT", "INSTANCE"):
            continue
        inner_fields = lf.get("fields")
        if not inner_fields:
            raw_node = node_by_start.get(lf.get("ssb_start"))
            if raw_node and raw_node.get("children"):
                inner_node = dict(raw_node, section="STAT")
                inner_lay = compute_layout({"kind": "DB", "mode": 5, "nodes": [inner_node]})
                if inner_lay["fixed_fields"] and "fields" in inner_lay["fixed_fields"][0]:
                    inner_fields = inner_lay["fixed_fields"][0]["fields"]
        if inner_fields:
            ok, sub_b, sub_a, _ = build_bit_index(inner_fields, nsp[1])
            if ok:
                pref_b = {k: (f"{nm}.{v[0]}", v[1]) for k, v in sub_b.items()}
                pref_a = {k: [(f"{nm}.{p}", t, sz) for p, t, sz in vs] for k, vs in sub_a.items()}
                out[lf["bit_offset"]] = (nm, pref_b, pref_a)
    return out


def build_formal_specs(
    layout_fields: list[dict],
    named_decls: list[tuple[str, str, tuple]],
) -> list[dict]:
    """Build ordered formal parameter specifications (`IN`/`OUT`/`IN_OUT`/`RET_VAL`) for a callee.

    Requires 1-to-1 lockstep alignment between binary `layout_fields` and `named_decls`
    so MC7 CALL recovery never binds offsets against a mismatched signature.
    """
    if len(layout_fields) != len(named_decls):
        return []
    specs: list[dict] = []
    for lf, (sec, nm, _nsp) in zip(layout_fields, named_decls):
        if sec not in ("IN", "OUT", "IN_OUT", "RET_VAL"):
            continue
        ltype = lf["type"]
        specs.append({
            "name": nm,
            "section": sec,
            "type": ltype,
            "width": TYPE_TO_WIDTH.get(ltype),
            "bit_offset": lf["bit_offset"],
            "bit_size": lf.get("bit_size", 0),
            "inout_pointer": bool(lf.get("inout_pointer")),
        })
    return specs


def with_instance_mode(binfo: dict, kind: str, header: dict) -> dict:
    """Bind the FB addressing convention from the group-0 header (Classic v1).

    CODE_VERSION1 (AGRESERVED 0) uses direct DI. The observed multi-instance
    format (1) uses DI relative to AR2. In FC the fixed-field index represents
    formals, never an instance DB. Unknown headers retain physical addresses.
    """
    raw = header.get("AGRESERVED")
    mode = {"0": 1, "1": 7}.get(str(raw).strip()) if kind == "FB" else None
    return dict(binfo, instance_mode=mode)


def resolve_instruction_operand(
    ins: dict,
    binfo: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
) -> tuple[str | None, str]:
    """Resolve one reduced MC7 instruction's operand to its symbolic/local/DB representation.

    Returns `(operand_text_or_None, resolution_source)`. Returns `(None, "direct")`
    when the instruction has no symbolic/local/DB projection and should use raw MC7 formatting.
    """
    # 0. Reduced complex parameter macros (BLD 5 / BLD 18 / T;TAK;T / TAR2)
    mac = ins.get("macro")
    if mac is not None:
        mk = mac["kind"]
        if mk in ("BLD5_14", "BLD5_11"):
            pidx = mac["param_idx"]
            if pidx in binfo["param_sub"]:
                _pnm, sub_b, _sub_a = binfo["param_sub"][pidx]
                ent = sub_b.get((mac["member_bit_off"], ins["width"]))
                if ent:
                    return f"#{ent[0]}", "macro_bld5"
        elif mk == "BLD18_12":
            inout_sub = binfo.get("inout_sub", {})
            di_off = mac["di_bit_off"]
            if di_off in inout_sub:
                _pnm, sub_b, _sub_a = inout_sub[di_off]
                ent = sub_b.get((mac["member_bit_off"], ins["width"]))
                if ent:
                    return f"#{ent[0]}", "macro_bld18"
        elif mk == "TTAK_8_DI_PARAM":
            ent = binfo["f_bit"].get((mac["di_bit_off"], 3))
            if ent:
                return f"#{ent[0]}", "macro_ttak"
        elif mk == "TAR2_LARGE_DI":
            ent = binfo["f_bit"].get((mac["total_bit_off"], ins["width"]))
            if ent:
                return f"#{ent[0]}", "macro_tar2"

    area = ins["area"]
    width = ins["width"]
    mode = ins["mode"]
    fdb = ins.get("folded_db")

    # 1. Folded DB access (`OPN DB n; <op> DB*` -> `"DBName".Member` / `DBn.Member`)
    if fdb is not None and area == 5 and mode == 1:
        db_sym = smap.get((5, 5, fdb, -1))
        db_head = f'"{db_sym}"' if db_sym else f"DB{fdb}"
        bit_off = ins["val_lo"] * 8 + (ins["val_hi"] if width == 1 else 0)
        # A numeric DB without a global symbol must retain its absolute address.
        if not db_sym:
            return None, "direct"
        dinfo = block_idx.get(("DB", fdb))
        if dinfo and dinfo["gate_ok"]:
            ent = dinfo["f_bit"].get((bit_off, width))
            if ent:
                return f"{db_head}.{ent[0]}", "direct_db"
        if dinfo and dinfo["mode"] in (10, 11) and not dinfo["gate_ok"]:
            l2_addr = ins["val_lo"] | ((ins["val_hi"] if width == 1 else 0) << 16)
            l2n = l2_idx.get((fdb, 5, width, l2_addr))
            if l2n:
                return l2n, "list2_drifted_db"
        return None, "direct"

    # 2. Global symbols (I/Q/M/PI/PQ/T/C/DB/FB/FC/SFB/SFC)
    if mode == 1 and (
        area in (2, 3, 4, 8, 9, 12, 13, 14, 15, 23, 24)
        or (area == 5 and width == 5)
        or (area == 1 and width in (2, 3, 4))
    ):
        sym_op = area
        if area == 1:
            sym_op = 23 if ins["op"] == 0x10 else 24
        if area in (8, 9):
            skey = (area, 0, ins["val_lo"], -1)
        elif area in (5, 12, 13, 14, 15) and width == 5:
            skey = (area, 5, ins["val_lo"], -1)
        elif width == 1:
            skey = (sym_op, 1, ins["val_lo"], ins["val_hi"])
        else:
            skey = (sym_op, width, ins["val_lo"], -1)
        nm = smap.get(skey)
        if nm:
            return f'"{nm}"', "direct_global"
        return None, "direct"

    # 3. Local TEMP (`L`, area 7, mode 1)
    if area == 7 and mode == 1:
        bit_off = ins["val_lo"] * 8 + (ins["val_hi"] if width == 1 else 0)
        ent = binfo["t_bit"].get((bit_off, width))
        if ent:
            return f"#{ent[0]}", "direct_temp"
        return None, "direct"

    # 4. FB instance interface (`DI`, area 6, mode 1 direct or mode 7 AR2-relative)
    if area == 6 and mode in (1, 7):
        if mode != binfo.get("instance_mode"):
            return None, "direct"
        bit_off = ins["val_lo"] if mode == 7 else (ins["val_lo"] * 8 + (ins["val_hi"] if width == 1 else 0))
        ent = binfo["f_bit"].get((bit_off, width))
        if ent:
            return f"#{ent[0]}", "direct_di"
        l2_addr = (bit_off >> 3) | ((bit_off & 7) << 16)
        l2n = l2_idx.get((0, 6, width, l2_addr))
        if l2n:
            return (f"#{l2n}" if not l2n.startswith("#") else l2n), "list2_missing_udt"
        return None, "direct"

    # 5. FC formal parameter (`mode 2/3`: `#Param` or `P##Param`)
    if mode in (2, 3) and binfo["fc_params"]:
        pidx = (ins["val_lo"] >> 1) - 1
        if 0 <= pidx < len(binfo["fc_params"]):
            nm = binfo["fc_params"][pidx]
            return (f"P##{nm}" if area == 10 else f"#{nm}"), "direct_fc_param"
        return None, "direct"

    # 6. Area-crossing pointer literal to local/DI variable (`L P##var`, `LAR1/LAR2 P##var`).
    #    STEP 7 `P##` syntax only binds top-level interface symbols (verified 725/725 across
    #    66 snapshots; 0 dotted/indexed `P##`), leaving nested struct offsets as `P#DIX ...`.
    if area == 10 and (ins["mod_nibble"] == 4 or ins["op"] in (0x12, 0x13)) and (ins["val_hi"] & 0x8000):
        ac = (ins["val_hi"] >> 8) & 0x0F
        boff = ins["val_lo"] + ((ins["val_hi"] & 7) << 16)
        if ac == 5 and boff in binfo["f_any"]:
            top = next((p for p, _t, _sz in binfo["f_any"][boff] if "." not in p and "[" not in p), None)
            if top is not None:
                return f"P##{top}", "direct_ptr_di"
        if ac in (6, 7) and boff in binfo["t_any"]:
            top = next((p for p, _t, _sz in binfo["t_any"][boff] if "." not in p and "[" not in p), None)
            if top is not None:
                return f"P##{top}", "direct_ptr_temp"
        return None, "direct"

    # 7. Memory-indirect addressing (`mode 8/10/11/12/14/15`) and FB `TIMER`/`BLOCK_DB` param refs
    if mode in (8, 10, 11, 12, 14, 15):
        pfx = format_operand(ins, lang=lang).split("[")[0]
        if mode in (11, 15):
            w_ptr = 4 if mode == 11 else 3
            ent = binfo["t_bit"].get((ins["val_lo"] * 8, w_ptr))
            if ent:
                return f"{pfx}[#{ent[0]}]", "direct_indir_temp"
        elif mode in (10, 14):
            w_ptr = 4 if mode == 10 else 3
            ent = binfo["f_bit"].get((ins["val_lo"] * 8, w_ptr))
            if ent:
                if mode == 14 and ent[1] in DIRECT_PARAM_TYPES:
                    return f"#{ent[0]}", "direct_fb_param_ref"
                return f"{pfx}[#{ent[0]}]", "direct_indir_di"
        elif mode in (8, 12):
            w_ptr = 4 if mode == 8 else 3
            nm = smap.get((4, w_ptr, ins["val_lo"], -1))
            if nm:
                return f'{pfx}["{nm}"]', "direct_indir_m"
    return None, "direct"


def resolve_list1_operand(
    op_d: dict,
    caller_info: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
) -> str | None:
    """Resolve a `list1` callee, instance DB, or actual parameter operand to canonical STL text."""
    ptr_areas = PTR_AREA_DE if lang == "DE" else PTR_AREA_EN
    if op_d["kind"] == "va":
        sec = op_d["section"]
        off1 = op_d["off1"]
        off2 = op_d["off2"]
        tc = op_d["type_code"]
        bsz = op_d["bit_size"]
        if sec == 0:  # FB DI
            if tc in TC_TO_WIDTH:
                ent = caller_info["f_bit"].get((off1 + off2, TC_TO_WIDTH[tc]))
                if ent:
                    return f"#{ent[0]}"
            cands = caller_info["f_any"].get(off1 + off2, [])
            if cands:
                if bsz:
                    for p, _t, sz in cands:
                        if sz == bsz:
                            return f"#{p}"
                return f"#{cands[0][0]}"
            boff = off1 + off2
            l2_addr = (boff >> 3) | ((boff & 7) << 16)
            for w_try in (1, 2, 3, 4, 0, 5):
                l2n = l2_idx.get((0, 6, w_try, l2_addr))
                if l2n:
                    return f"#{l2n}" if not l2n.startswith("#") else l2n
            return None
        if sec == 1:  # TEMP
            if tc in TC_TO_WIDTH:
                ent = caller_info["t_bit"].get((off1 + off2, TC_TO_WIDTH[tc]))
                if ent:
                    return f"#{ent[0]}"
            cands = caller_info["t_any"].get(off1 + off2, [])
            if cands:
                if bsz:
                    for p, _t, sz in cands:
                        if sz == bsz:
                            return f"#{p}"
                return f"#{cands[0][0]}"
            return None
        if sec == 2:  # FC formal parameter (`off1` = 1-based index, `off2` = member bit offset)
            if off1 in caller_info["param_sub"]:
                pnm, sub_b, sub_a = caller_info["param_sub"][off1]
                if off2 == 0 and (
                    not sub_a
                    or tc in (16, 17, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 31)
                ):
                    return f"#{pnm}"
                if off2 != 0 or sub_a:
                    if tc in TC_TO_WIDTH:
                        ent = sub_b.get((off2, TC_TO_WIDTH[tc]))
                        if ent:
                            return f"#{ent[0]}"
                    cands = sub_a.get(off2, [])
                    if cands:
                        return f"#{cands[0][0]}"
                return f"#{pnm}"
            return None
        return None

    db = op_d["db_num"]
    area = op_d["area"]
    w = op_d["width"]
    addr = op_d["addr"]
    tc = op_d.get("type_code", 0)
    rep = op_d.get("repeat", 0)
    if area == 0:
        return None
    if area in (5, 12, 13, 14, 15) and w == 5:
        nm = smap.get((area, 5, addr, -1))
        if nm and (tc != 0 or "type_code" not in op_d):
            return f'"{nm}"'
        pfx = {5: "DB", 12: "FC", 13: "FB", 14: "SFC", 15: "SFB"}[area]
        return f"{pfx}{addr}"
    if area == 6 and db == 0 and w in (1, 2, 3, 4):
        # A global DI pin addresses the open instance DB, not a local FB formal.
        # LIST1 stores the byte in bits 0..15 and the bit number in 16..18.
        prefix = {1: "DIX", 2: "DIB", 3: "DIW", 4: "DID"}[w]
        suffix = f".{(addr >> 16) & 7}" if w == 1 else ""
        return f"{prefix}{addr & 0xFFFF}{suffix}"
    if area == 5:
        byte_off = addr & 0xFFFF
        bit_off = (addr >> 16) & 7
        ws = {1: "DBX", 2: "DBB", 3: "DBW", 4: "DBD"}[w]
        if db == 0:
            return f"{ws}{byte_off}.{bit_off}" if w == 1 else f"{ws}{byte_off}"
        abs_str = f"DB{db}.{ws}{byte_off}.{bit_off}" if w == 1 else f"DB{db}.{ws}{byte_off}"
        if tc == 0:
            return abs_str
        dinfo = block_idx.get(("DB", db))
        if dinfo and dinfo["gate_ok"]:
            boff = byte_off * 8 + (bit_off if w == 1 else 0)
            ent = dinfo["f_bit"].get((boff, w))
            if ent:
                db_sym = smap.get((5, 5, db, -1))
                db_head = f'"{db_sym}"' if db_sym else f"DB{db}"
                return f"{db_head}.{ent[0]}"
            return abs_str
        if dinfo and dinfo["mode"] in (10, 11) and not dinfo["gate_ok"]:
            l2n = l2_idx.get((db, 5, w, addr))
            if l2n:
                return l2n
        return abs_str
    if area == 10:
        if w == 7:
            pa = (addr >> 24) & 0x0F
            boff = addr & 0x7FFFF
            aname = ptr_areas.get(pa, "P")
            tname = ANY_TYPE_NAMES.get(tc, f"T{tc}")
            if db:
                return f"P#DB{db}.{aname}{boff >> 3}.{boff & 7}{tname}{rep}"
            return f"P#{aname}{boff >> 3}.{boff & 7}{tname}{rep}"
        if db != 0 and rep != 0:
            boff = addr & 0x7FFFF
            tname = ANY_TYPE_NAMES.get(tc, f"T{tc}")
            abs_any = f"P#DB{db}.DBX{boff >> 3}.{boff & 7}{tname}{rep}"
            dinfo = block_idx.get(("DB", db))
            if dinfo and dinfo["gate_ok"]:
                db_sym = smap.get((5, 5, db, -1))
                db_head = f'"{db_sym}"' if db_sym else f"DB{db}"
                cands = dinfo["f_any"].get(boff, [])
                if cands:
                    elem_bits = ANY_TYPE_BITS.get(tc, 8)
                    tbits = elem_bits * rep
                    for p, _t, sz in cands:
                        if sz == tbits:
                            return f"{db_head}.{p}"
                # Do not bind a differently sized DB member (e.g. 16-bit INT for BYTE 4);
                # STEP 7 preserves the explicit ANY pointer `P#DBn.DBX ...`.
                return abs_any
            if dinfo and dinfo["mode"] in (10, 11) and not dinfo["gate_ok"]:
                l2_addr = (boff >> 3) | ((boff & 7) << 16)
                for area_try in (5, 10):
                    for w_try in (0, 1, 2, 3, 4, 6, 7):
                        l2n = l2_idx.get((db, area_try, w_try, l2_addr))
                        if l2n:
                            return l2n
                        l2n2 = l2_idx.get((db, area_try, w_try, addr))
                        if l2n2:
                            return l2n2
            return abs_any
        return format_typed_literal(addr, tc, w=w, db=db, lang=lang)
    if area == 7:
        byte_off = addr & 0xFFFF
        bit_off = (addr >> 16) & 7
        boff = byte_off * 8 + (bit_off if w == 1 else 0)
        ent = caller_info["t_bit"].get((boff, w))
        if ent:
            return f"#{ent[0]}"
        ws = {1: "L", 2: "LB", 3: "LW", 4: "LD"}[w]
        return f"L{byte_off}.{bit_off}" if w == 1 else f"{ws}{byte_off}"
    if area in (2, 3, 4, 8, 9, 23, 24):
        byte_off = addr & 0xFFFF
        bit_off = (addr >> 16) & 7
        if area in (8, 9):
            skey = (area, 0, byte_off, -1)
        elif w == 1:
            skey = (area, 1, byte_off, bit_off)
        else:
            skey = (area, w, byte_off, -1)
        nm = smap.get(skey)
        if nm:
            return f'"{nm}"'
        if area in (8, 9):
            return f"{'T' if area == 8 else ('Z' if lang == 'DE' else 'C')}{byte_off}"
        ap = (
            {2: "E", 3: "A", 4: "M", 23: "PE", 24: "PA"}
            if lang == "DE"
            else {2: "I", 3: "Q", 4: "M", 23: "PI", 24: "PQ"}
        )[area]
        ws = {1: "", 2: "B", 3: "W", 4: "D"}[w]
        return f"{ap}{byte_off}.{bit_off}" if w == 1 else f"{ap}{ws}{byte_off}"
    return None


def format_typed_literal(
    addr: int,
    tc: int,
    *,
    w: int = 0,
    db: int = 0,
    lang: str = "EN",
) -> str:
    """Format a 32-bit STEP 7 constant literal according to its wire type code `tc`."""
    ptr_areas = PTR_AREA_DE if lang == "DE" else PTR_AREA_EN
    if tc == 1 and w == 1:
        return "TRUE" if addr else "FALSE"
    if tc == 1:
        return f"2#{addr:b}"
    if tc == 2:
        return f"B#16#{addr & 0xFF:X}"
    if tc == 3:
        ch = addr & 0xFF
        return f"'{chr(ch)}'" if 0x20 <= ch < 0x7F else f"'${ch:02X}'"
    if tc == 4:
        return f"W#16#{addr & 0xFFFF:X}"
    if tc == 5:
        v = addr & 0xFFFF
        return str(v if v < 0x8000 else v - 0x10000)
    if tc == 6:
        return f"DW#16#{addr & 0xFFFFFFFF:X}"
    if tc == 7:
        v = addr & 0xFFFFFFFF
        return f"L#{v if v < 0x80000000 else v - 0x100000000}"
    if tc == 8:
        v = addr & 0xFFFFFFFF
        ins_fake = {
            "op": 0x10,
            "area": 10,
            "width": 4,
            "mode": 1,
            "mod_nibble": 1,
            "enc_code": 3,
            "val_lo": v & 0xFFFF,
            "val_hi": v >> 16,
        }
        return format_literal(ins_fake, lang=lang)
    if tc == 9:
        return format_date(addr & 0xFFFF)
    if tc == 10:
        return format_tod(addr & 0xFFFFFFFF)
    if tc == 11:
        return format_time(addr & 0xFFFFFFFF)
    if tc == 12:
        return format_s5time(addr & 0xFFFF)[0]
    if tc == 20:
        pa = (addr >> 24) & 0x0F
        boff = addr & 0x7FFFF
        if addr & 0x80000000:
            if db:
                return f"P#DB{db}.{ptr_areas.get(pa, 'P')}{boff >> 3}.{boff & 7}"
            return f"P#{ptr_areas.get(pa, 'P')}{boff >> 3}.{boff & 7}"
        return f"P#{boff >> 3}.{boff & 7}"
    return f"LIT(tc={tc},w={w},addr={addr})"


def resolve_call_formal_names(
    call_rec: dict,
    block_idx: dict[tuple[str, int], dict],
) -> tuple[list[str], bool]:
    """Return authoritative formal parameter names for one `list1` CALL record (`FUN_1006647F`).

    Uses live callee SSB formal names whenever the callee exists locally with matching
    formal parameter count (`vars_read_item`), else falls back to cached `list1` names.
    """
    callee = call_rec["callee"]
    callee_key = None
    if callee["kind"] == "global" and callee["area"] in CALL_KIND_BY_AREA:
        callee_key = (CALL_KIND_BY_AREA[callee["area"]], callee["addr"])
    live_formals = block_idx[callee_key]["formal_names"] if callee_key in block_idx else []
    if live_formals and len(live_formals) == len(call_rec["params"]):
        return list(live_formals), True
    return [p["name"] for p in call_rec["params"]], False


def render_call_stl(call_obj: dict, *, label: str | None = None) -> str:
    """Render one structured resolved CALL dictionary into a single STL CALL statement."""
    hdr = call_obj["callee"] or "UNKNOWN_CALLEE"
    if call_obj.get("instance_db"):
        hdr = f"{hdr}, {call_obj['instance_db']}"
    params = call_obj.get("params") or []
    if params:
        pstr = ", ".join(f"{p['formal']} := {p['actual'] if p['actual'] is not None else '<UNRESOLVED>'}" for p in params)
        stmt = f"CALL {hdr} ({pstr})"
    else:
        stmt = f"CALL {hdr}"
    return f"{label}: {stmt}" if label else stmt


def reduce_call_record(
    call_rec: dict,
    binfo: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
) -> dict:
    """Resolve one `list1` CALL record into a structured, JSON-safe CALL dictionary."""
    callee = resolve_list1_operand(call_rec["callee"], binfo, block_idx, smap, l2_idx, lang=lang)
    inst_db = resolve_list1_operand(call_rec["inst_db"], binfo, block_idx, smap, l2_idx, lang=lang)
    formals, used_live = resolve_call_formal_names(call_rec, block_idx)
    params: list[dict] = []
    renamed = 0
    for formal_name, lp in zip(formals, call_rec["params"]):
        actual_raw = lp["actual"]
        if actual_raw["kind"] == "global" and actual_raw["area"] == 0:
            continue
        if used_live and formal_name != lp["name"]:
            renamed += 1
        actual_text = resolve_list1_operand(actual_raw, binfo, block_idx, smap, l2_idx, lang=lang)
        params.append({
            "formal": formal_name,
            "list1_name": lp["name"],
            "renamed_by_live_ssb": bool(used_live and formal_name != lp["name"]),
            "actual": actual_text,
            **({"unresolved_operand": dict(actual_raw)} if actual_text is None else {}),
            "actual_kind": actual_raw["kind"],
            "actual_area": actual_raw.get("area"),
            "actual_type_code": actual_raw.get("type_code"),
        })
    obj = {
        "source": "list1",
        "insn_idx": call_rec["insn_idx"],
        "callee_t2_hex": call_rec["callee_t2_hex"],
        "callee": callee,
        "instance_db": inst_db,
        "used_live_ssb_formals": used_live,
        "formal_live_ssb_renamed_count": renamed,
        "total_raw_params": len(call_rec["params"]),
        "params": params,
    }
    obj["stl"] = render_call_stl(obj)
    return obj


def reduce_bytecode_call(
    env: dict,
    smap: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
) -> dict:
    """Resolve a bytecode-only closed `BLD` CALL envelope when `list1` is absent."""
    uc_area = env["uc_area"]
    uc_num = env["uc_number"]
    callee = None
    if uc_area in CALL_KIND_BY_AREA and uc_num is not None:
        sym = smap.get((uc_area, 5, uc_num, -1))
        callee = f'"{sym}"' if sym else f"{CALL_KIND_BY_AREA[uc_area]}{uc_num}"
    inst_db = None
    if env["opn_di"] is not None:
        dsym = smap.get((5, 5, env["opn_di"], -1))
        inst_db = f'"{dsym}"' if dsym else f"DB{env['opn_di']}"
    obj = {
        "source": "bytecode_fallback",
        "kind": env["kind"],
        "open_bld": env["open_bld"],
        "close_bld": env["close_bld"],
        "uc_area": uc_area,
        "uc_number": uc_num,
        "opn_di": env["opn_di"],
        "add_ar2_bits": env["add_ar2_bits"],
        "nested_bld11": env["nested_bld11"],
        "callee": callee,
        "instance_db": inst_db,
        "used_live_ssb_formals": False,
        "formal_live_ssb_renamed_count": 0,
        "total_raw_params": 0,
        "params": [],
        "params_700b": env["params_700b"],
    }
    obj["stl"] = render_call_stl(obj)
    return obj


def format_uc_call_params(call_params: list[int], *, lang: str = "EN") -> str:
    """Format inline `70 0B` descriptors for an unreduced `UC/CC` instruction (`{P#..., ...}`).

    STEP 7 displays area `0x87` (`V` from callee's perspective) as caller's local `L`
    when emitting an unreduced `BLD 1 ... UC "Callee" { ... }; BLD 2` envelope.
    """
    areas = PTR_UC_AREA_DE if lang == "DE" else PTR_UC_AREA_EN
    parts: list[str] = []
    for word in call_params:
        desc = decode_700b_descriptor(word)
        if desc["kind"] == "area_pointer":
            ac = desc["area_byte"] & 0x0F
            aname = areas.get(ac, desc["area_name"])
            parts.append(f"P#{aname} {desc['byte']}.{desc['bit']}")
        else:
            parts.append(str(desc["number"]))
    return "{" + ", ".join(parts) + "}"


def _resolve_mc7_scalar_value(
    ins: dict,
    expected_type: str,
    binfo: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
    cdb_swapped: bool = False,
) -> str | None:
    """Resolve one MC7 `L`/`A`/`=`/`T` operand inside a CALL envelope with formal type typing."""
    if ins["area"] == 10 and ins["op"] == 0x10:
        if expected_type in DIRECT_PARAM_TYPES:
            area_map = {"TIMER": 8, "COUNTER": 9, "BLOCK_DB": 5, "BLOCK_FC": 12, "BLOCK_FB": 13}
            sym_area = area_map.get(expected_type)
            if sym_area is None:
                return None
            num = ins["val_lo"] & 0xFFFF
            skey = (sym_area, 0 if sym_area in (8, 9) else 5, num, -1)
            nm = smap.get(skey)
            if nm:
                return f'"{nm}"'
            if sym_area == 8:
                return f"T{num}"
            if sym_area == 9:
                return f"{'Z' if lang == 'DE' else 'C'}{num}"
            return f"{ {5: 'DB', 12: 'FC', 13: 'FB'}[sym_area] }{num}"
        tc = TYPE_NAME_TO_TC.get(expected_type)
        if tc is None:
            return None
        if ins["width"] == 4:
            raw = ((ins["val_hi"] & 0xFFFF) << 16) | (ins["val_lo"] & 0xFFFF)
        else:
            raw = ins["val_lo"] & 0xFFFF
        return format_typed_literal(raw, tc, w=TYPE_TO_WIDTH.get(expected_type, 0), lang=lang)
    # Inside a CDB-swapped FB CALL envelope, caller's own instance fields
    # (AR2-relative DI*[AR2,P#off] for instance_mode==7, or direct DI* for
    # CODE_VERSION1 instance_mode==1) are accessed through DB (area 5).
    imode = binfo.get("instance_mode")
    if cdb_swapped and ins["area"] == 5 and ins.get("folded_db") is None and (
        (imode == 7 and ins["mode"] == 7) or (imode == 1 and ins["mode"] == 1)
    ):
        target_ins = dict(ins, area=6)
    else:
        target_ins = ins
    resolved, _src = resolve_instruction_operand(target_ins, binfo, block_idx, smap, l2_idx, lang=lang)
    if resolved is not None:
        return resolved
    return format_operand(ins, lang=lang) or None


def _mc7_actual_meta(ins: dict | None, expected_type: str) -> dict:
    """Return `actual_kind`/`actual_area`/`actual_type_code` metadata for an MC7-recovered pin."""
    if ins is not None and ins.get("area") == 10:
        tc = TYPE_NAME_TO_TC.get(expected_type)
        if tc is not None:
            return {"actual_kind": "global", "actual_area": 10, "actual_type_code": tc}
    return {"actual_kind": "mc7_recovered", "actual_area": None, "actual_type_code": None}


def _resolve_di_as_db_operand(
    db_num: int,
    ins: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
) -> str | None:
    """Resolve an `OPN DI <db_num>; <op> DI*` inside a `CDB`-swapped `BLD 3` FB envelope as a `DB` access."""
    fake = dict(ins, area=5, folded_db=db_num)
    resolved, _src = resolve_instruction_operand(fake, _EMPTY_RESOLVE_INFO, block_idx, smap, l2_idx, lang=lang)
    if resolved is not None:
        return resolved
    return format_operand(fake, lang=lang) or None


_EMPTY_RESOLVE_INFO: dict = {
    "f_bit": {},
    "f_any": {},
    "t_bit": {},
    "t_any": {},
    "param_sub": {},
    "inout_sub": {},
    "multi_inst_names": {},
    "formal_names": [],
    "fc_params": [],
    "gate_ok": False,
    "mode": 0,
}


def _slot_bit_offset(ins: dict) -> int:
    """Return bit offset addressed by a direct (`mode=1`) or AR2-relative (`mode=7`) instruction."""
    if ins["mode"] == 7:
        return ins["val_lo"]
    return ins["val_lo"] * 8 + (ins["val_hi"] if ins["width"] == 1 else 0)


def _is_slot_store(ins: dict, area: int, mode: int, width: int, expected_bit: int) -> bool:
    """Return True iff `ins` is `T` (`0x11`) into `(area, mode, width)` at exact `expected_bit`."""
    return (
        ins["op"] == 0x11
        and ins["area"] == area
        and ins["mode"] == mode
        and ins["width"] == width
        and _slot_bit_offset(ins) == expected_bit
    )


def _parse_const_u16_ins(ins: dict) -> int | None:
    """Return the 16-bit unsigned constant loaded by `L <const>` (`area=10, mode=1, w in 2/3`)."""
    if ins["op"] == 0x10 and ins["area"] == 10 and ins["mode"] == 1 and ins["width"] in (2, 3):
        return ins["val_lo"] & 0xFFFF
    return None


def _parse_area_ptr_ins(ins: dict) -> tuple[int, int] | None:
    """Return `(area_code, bit_off)` for `L P#<area><byte>.<bit>` (`38 04 8x ...`)."""
    if (
        ins["op"] == 0x10
        and ins["area"] == 10
        and ins["width"] == 4
        and ins["mode"] == 1
        and ins.get("mod_nibble") == 4
        and (ins["val_hi"] & 0x8000) != 0
    ):
        ac = (ins["val_hi"] >> 8) & 0x0F
        bit_off = ins["val_lo"] + ((ins["val_hi"] & 7) << 16)
        return ac, bit_off
    return None


def _fold_call_large_ar2(seq: list[dict], save_ld: int | None) -> list[dict]:
    """Fold `[+AR2 P#<bits>]+; <OP> DB*/DI*[AR2,P#<rem>]; LAR2 LD<save_ld>` inside CALL envelopes.

    When an FB's instance exceeds 4095.7 bytes (e.g. `KM3 FB502`, `KM5 FB20`), STEP 7 reuses
    the CALL prologue's `TAR2 LD<save_ld>` slot and brackets large `DB[AR2,...]` / `DI[AR2,...]`
    operand accesses with `+AR2 P#4090.0` steps and `LAR2 LD<save_ld>`. Strictly requires exact
    `LAR2 LD<save_ld>` matching the envelope's saved AR2 slot.
    """
    if save_ld is None:
        return seq
    out: list[dict] = []
    i = 0
    n = len(seq)
    while i < n:
        if seq[i]["op"] == 0x90:
            j = i
            extra_bits = 0
            while j < n and seq[j]["op"] == 0x90:
                extra_bits += seq[j]["val_lo"]
                j += 1
            if (
                j + 1 < n
                and seq[j]["area"] in (5, 6)
                and seq[j]["mode"] == 7
                and seq[j + 1]["op"] == 0x13
                and seq[j + 1]["area"] == 7
                and seq[j + 1]["width"] == 4
                and seq[j + 1]["mode"] == 1
                and seq[j + 1]["val_lo"] == save_ld
            ):
                fin = dict(seq[j])
                fin["val_lo"] = extra_bits + fin["val_lo"]
                out.append(fin)
                i = j + 2
                continue
        out.append(seq[i])
        i += 1
    return out


def _try_parse_mc7_ptr_write(
    seq: list[dict],
    p: int,
    *,
    dst_area: int,
    dst_mode: int,
    save_ld: int | None,
    allow_dbno_ops: frozenset[int],
    expected_bits: set[int] | None,
    allow_copy: bool = True,
) -> tuple[int, int, tuple] | None:
    """Parse one 6-byte `POINTER` construction or copy into `(dst_area, dst_mode)` at `seq[p]`.

    Supported fail-closed forms:
    1. Static (`4 insns`): `L <db_u16>; T W@b; L P#<area><off>; T D@b+16`
    2. AR2-dynamic (`5+ insns`): `L DINO/DBNO; T W@b; [+AR2 P#<bits>]*; TAR2; [LAR2 LD<save>]; T D@b+16`
    3. Direct 6B copy (`4 insns`, if `allow_copy`): `L W@src; T W@b; L D@src+16; T D@b+16`
    """
    n = len(seq)
    if p + 3 >= n:
        return None
    dst0 = seq[p + 1]
    if dst0["op"] != 0x11 or dst0["area"] != dst_area or dst0["mode"] != dst_mode or dst0["width"] != 3:
        return None
    dst_bit = _slot_bit_offset(dst0)
    if dst_bit % 8 != 0 or (expected_bits is not None and dst_bit not in expected_bits):
        return None

    cur = seq[p]
    # Form 1: Static `L <db>; T W@b; L P#<area>; T D@b+16`
    db_num = _parse_const_u16_ins(cur)
    if db_num is not None:
        ap = _parse_area_ptr_ins(seq[p + 2])
        if ap is not None and _is_slot_store(seq[p + 3], dst_area, dst_mode, 4, dst_bit + 16):
            return p + 4, dst_bit, ("STATIC", db_num, ap[0], ap[1])

    # Form 2: AR2-dynamic `L DINO/DBNO; T W@b; [+AR2 P#...]*; TAR2; [LAR2 LD<save>]; T D@b+16`
    # Form 2b (CODE_VERSION1): `L DINO/DBNO; T W@b; L P#DBX<off>; T D@b+16`
    if cur["op"] in allow_dbno_ops:
        ap_v1 = _parse_area_ptr_ins(seq[p + 2])
        if (
            ap_v1 is not None
            and ap_v1[0] == 4
            and _is_slot_store(seq[p + 3], dst_area, dst_mode, 4, dst_bit + 16)
        ):
            tag = "V1_DINO" if cur["op"] == 0xDE else "V1_DBNO"
            return p + 4, dst_bit, (tag, 0, 4, ap_v1[1])
        q = p + 2
        add_bits = 0
        while q < n and seq[q]["op"] == 0x90:
            add_bits += seq[q]["val_lo"]
            q += 1
        if q < n and seq[q]["op"] == 0xD0:  # TAR2 -> ACCU1
            q += 1
            has_lar2 = (
                q < n
                and save_ld is not None
                and seq[q]["op"] == 0x13
                and seq[q]["area"] == 7
                and seq[q]["width"] == 4
                and seq[q]["mode"] == 1
                and seq[q]["val_lo"] == save_ld
            )
            if has_lar2:
                q += 1
            elif add_bits != 0:
                return None
            if q < n and _is_slot_store(seq[q], dst_area, dst_mode, 4, dst_bit + 16):
                tag = "AR2_DINO" if cur["op"] == 0xDE else "AR2_DBNO"
                return q + 1, dst_bit, (tag, 0, 5, add_bits)

    # Form 3: 6B copy from caller L or DI/DB
    if (
        allow_copy
        and cur["op"] == 0x10
        and cur["area"] in (5, 6, 7)
        and cur["width"] == 3
        and cur["mode"] in (1, 7)
    ):
        src_bit = _slot_bit_offset(cur)
        src2 = seq[p + 2]
        if (
            src2["op"] == 0x10
            and src2["area"] == cur["area"]
            and src2["mode"] == cur["mode"]
            and src2["width"] == 4
            and _slot_bit_offset(src2) == src_bit + 16
            and _is_slot_store(seq[p + 3], dst_area, dst_mode, 4, dst_bit + 16)
        ):
            return p + 4, dst_bit, ("COPY_PTR", cur["area"], cur["mode"], src_bit)

    return None


def _try_parse_mc7_any_write(
    seq: list[dict],
    p: int,
    *,
    dst_area: int,
    dst_mode: int,
    save_ld: int | None,
    allow_dbno_ops: frozenset[int],
    expected_bits: set[int] | None,
    allow_copy: bool = True,
) -> tuple[int, int, tuple] | None:
    """Parse one 10-byte `ANY` construction or copy into `(dst_area, dst_mode)` at `seq[p]`.

    Supported fail-closed forms:
    1. Constructed (`8+ insns`): `L W#16#10<tc>; T W@b; L <rep>; T W@b+16; <6B ptr>@b+32`
    2. Direct 10B copy (`6 insns`, if `allow_copy`):
       `L D@src; T D@b; L D@src+32; T D@b+32; L W@src+64; T W@b+64`
    """
    n = len(seq)
    if p + 5 >= n:
        return None
    cur = seq[p]
    dst0 = seq[p + 1]
    if dst0["op"] != 0x11 or dst0["area"] != dst_area or dst0["mode"] != dst_mode:
        return None
    dst_bit = _slot_bit_offset(dst0)
    if dst_bit % 8 != 0 or (expected_bits is not None and dst_bit not in expected_bits):
        return None

    # Form 1: Constructed 10B ANY (`L W#16#10<tc>; T W@b; L <rep>; T W@b+16; <6B ptr>@b+32`)
    syn_tc = _parse_const_u16_ins(cur)
    if syn_tc is not None and dst0["width"] == 3 and (syn_tc >> 8) == 0x10 and (syn_tc & 0xFF) in ANY_TYPE_NAMES:
        rep = _parse_const_u16_ins(seq[p + 2])
        if rep is not None and _is_slot_store(seq[p + 3], dst_area, dst_mode, 3, dst_bit + 16):
            tail = _try_parse_mc7_ptr_write(
                seq,
                p + 4,
                dst_area=dst_area,
                dst_mode=dst_mode,
                save_ld=save_ld,
                allow_dbno_ops=allow_dbno_ops,
                expected_bits={dst_bit + 32},
                allow_copy=False,
            )
            if tail is not None:
                next_p, _tail_bit, ptr_rec = tail
                return next_p, dst_bit, (ptr_rec[0], syn_tc & 0xFF, rep, ptr_rec[1], ptr_rec[2], ptr_rec[3])

    # Form 2: 10B copy from caller TEMP (L) or FB DI/DB (`LD +0, LD +4, LW +8`)
    if (
        allow_copy
        and cur["op"] == 0x10
        and cur["area"] in (5, 6, 7)
        and cur["width"] == 4
        and cur["mode"] in (1, 7)
        and dst0["width"] == 4
    ):
        src_bit = _slot_bit_offset(cur)
        s1, d1, s2, d2 = seq[p + 2], seq[p + 3], seq[p + 4], seq[p + 5]
        if (
            s1["op"] == 0x10
            and s1["area"] == cur["area"]
            and s1["mode"] == cur["mode"]
            and s1["width"] == 4
            and _slot_bit_offset(s1) == src_bit + 32
            and _is_slot_store(d1, dst_area, dst_mode, 4, dst_bit + 32)
            and s2["op"] == 0x10
            and s2["area"] == cur["area"]
            and s2["mode"] == cur["mode"]
            and s2["width"] == 3
            and _slot_bit_offset(s2) == src_bit + 64
            and _is_slot_store(d2, dst_area, dst_mode, 3, dst_bit + 64)
        ):
            return p + 6, dst_bit, ("COPY_ANY", cur["area"], cur["mode"], src_bit, 0, 0)

    return None


def _resolve_mc7_pointer(
    ptr_rec: tuple,
    expected_type: str,
    expected_bit_size: int,
    binfo: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
    cdb_swapped: bool = False,
) -> str | None:
    """Resolve one parsed 6-byte MC7 `POINTER` record to its symbolic or explicit `P#...` text."""
    pkind = ptr_rec[0]
    ptr_areas = PTR_AREA_DE if lang == "DE" else PTR_AREA_EN

    def _pick_local(cands: list[tuple[str, str, int]]) -> str | None:
        if not cands:
            return None
        if expected_type == "POINTER":
            return f"#{cands[0][0]}"
        for path, typ, sz in cands:
            if typ == expected_type and (not expected_bit_size or sz == expected_bit_size):
                return f"#{path}"
        if expected_bit_size:
            for path, _typ, sz in cands:
                if sz == expected_bit_size:
                    return f"#{path}"
        return f"#{cands[0][0]}"

    if pkind in ("AR2_DINO", "AR2_DBNO", "V1_DINO", "V1_DBNO"):
        if pkind in ("V1_DINO", "V1_DBNO") and binfo.get("instance_mode") != 1:
            return None
        if (pkind in ("AR2_DBNO", "V1_DBNO")) != cdb_swapped:
            return None
        bit_off = ptr_rec[3]
        picked = _pick_local(binfo["f_any"].get(bit_off, []))
        if picked:
            return picked
        l2_addr = (bit_off >> 3) | ((bit_off & 7) << 16)
        for w_try in (0, 1, 2, 3, 4, 5, 6):
            l2n = l2_idx.get((0, 6, w_try, l2_addr))
            if l2n:
                return f"#{l2n}" if not l2n.startswith("#") else l2n
        return None

    if pkind == "COPY_PTR":
        src_area, src_mode, src_bit = ptr_rec[1], ptr_rec[2], ptr_rec[3]
        if src_area == 7 and src_mode == 1:
            cands = binfo["t_any"].get(src_bit, [])
            for path, typ, _sz in cands:
                if typ in ("POINTER", expected_type):
                    return f"#{path}"
            return None
        imode = binfo.get("instance_mode")
        expected_area = 5 if cdb_swapped else 6
        if src_area == expected_area and src_mode == imode:
            cands = binfo["f_any"].get(src_bit, [])
            for path, typ, _sz in cands:
                if typ in ("POINTER", expected_type):
                    return f"#{path}"
        return None

    # STATIC: ("STATIC", db_num, area_code, bit_off)
    db_num, ac, bit_off = ptr_rec[1], ptr_rec[2], ptr_rec[3]
    if db_num == 0 and ac in (6, 7):
        picked = _pick_local(binfo["t_any"].get(bit_off, []))
        if picked:
            return picked
        return f"P#L{bit_off >> 3}.{bit_off & 7}"
    if db_num != 0 and ac == 4:
        abs_ptr = f"P#DB{db_num}.DBX{bit_off >> 3}.{bit_off & 7}"
        dinfo = block_idx.get(("DB", db_num))
        if dinfo and dinfo["gate_ok"]:
            cands = dinfo["f_any"].get(bit_off, [])
            if cands:
                db_sym = smap.get((5, 5, db_num, -1))
                db_head = f'"{db_sym}"' if db_sym else f"DB{db_num}"
                if expected_type == "POINTER":
                    return f"{db_head}.{cands[0][0]}"
                for path, typ, sz in cands:
                    if typ == expected_type and (not expected_bit_size or sz == expected_bit_size):
                        return f"{db_head}.{path}"
                if expected_bit_size:
                    for path, _typ, sz in cands:
                        if sz == expected_bit_size:
                            return f"{db_head}.{path}"
        if dinfo and dinfo["mode"] in (10, 11) and not dinfo["gate_ok"]:
            l2_addr = (bit_off >> 3) | ((bit_off & 7) << 16)
            for area_try in (5, 10):
                for w_try in (0, 1, 2, 3, 4, 6, 7):
                    l2n = l2_idx.get((db_num, area_try, w_try, l2_addr))
                    if l2n:
                        return l2n
        return abs_ptr
    if db_num == 0 and ac in ptr_areas:
        return f"P#{ptr_areas[ac]}{bit_off >> 3}.{bit_off & 7}"
    return None


def _resolve_mc7_any(
    any_rec: tuple,
    binfo: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
    cdb_swapped: bool = False,
) -> str | None:
    """Resolve one parsed 10-byte MC7 `ANY` record to its symbolic or explicit `P#...` text."""
    akind = any_rec[0]
    if akind == "COPY_ANY":
        src_area, src_mode, src_bit = any_rec[1], any_rec[2], any_rec[3]
        if src_area == 7 and src_mode == 1:
            for path, typ, sz in binfo["t_any"].get(src_bit, []):
                if typ == "ANY" and sz == 80:
                    return f"#{path}"
            return None
        imode = binfo.get("instance_mode")
        expected_area = 5 if cdb_swapped else 6
        if src_area == expected_area and src_mode == imode:
            for path, typ, sz in binfo["f_any"].get(src_bit, []):
                if typ == "ANY" and sz == 80:
                    return f"#{path}"
        return None

    tc, rep, db_num, ac, bit_off = any_rec[1], any_rec[2], any_rec[3], any_rec[4], any_rec[5]
    tname = ANY_TYPE_NAMES.get(tc)
    if tname is None:
        return None
    elem_bits = ANY_TYPE_BITS.get(tc, 8)
    tbits = elem_bits * rep
    ptr_areas = PTR_AREA_DE if lang == "DE" else PTR_AREA_EN

    def _any_matches_field(typ: str, sz: int) -> bool:
        # STEP 7 compiles symbolic STRUCT/ARRAY/DATE_AND_TIME/STRING/BYTE variables
        # into `W#16#1002` (`BYTE`, tc==2) with byte count `rep`, and scalar variables
        # into `rep == 1` with their exact `TYPE_NAME_TO_TC[typ]`. Multi-element
        # non-BYTE descriptors (e.g. `WORD 10` or `WORD 100`) are explicit `P#...`
        # literals and must never be collapsed onto a same-sized `STRUCT`.
        if sz != tbits:
            return False
        if tc == 2:
            return True
        return rep == 1 and TYPE_NAME_TO_TC.get(typ) == tc

    if akind in ("AR2_DINO", "AR2_DBNO", "V1_DINO", "V1_DBNO"):
        if akind in ("V1_DINO", "V1_DBNO") and binfo.get("instance_mode") != 1:
            return None
        if (akind in ("AR2_DBNO", "V1_DBNO")) != cdb_swapped:
            return None
        for path, typ, sz in binfo["f_any"].get(bit_off, []):
            if _any_matches_field(typ, sz):
                return f"#{path}"
        if rep == 1 and tc in TC_TO_WIDTH:
            ent = binfo["f_bit"].get((bit_off, TC_TO_WIDTH[tc]))
            if ent:
                return f"#{ent[0]}"
        l2_addr = (bit_off >> 3) | ((bit_off & 7) << 16)
        for w_try in (0, 1, 2, 3, 4, 5, 6, 7):
            l2n = l2_idx.get((0, 6, w_try, l2_addr))
            if l2n:
                return f"#{l2n}" if not l2n.startswith("#") else l2n
        return None

    # STATIC: ("STATIC", tc, rep, db_num, ac, bit_off)
    if db_num == 0 and ac in (6, 7):
        for path, typ, sz in binfo["t_any"].get(bit_off, []):
            if _any_matches_field(typ, sz):
                return f"#{path}"
        if rep == 1 and tc in TC_TO_WIDTH:
            ent = binfo["t_bit"].get((bit_off, TC_TO_WIDTH[tc]))
            if ent:
                return f"#{ent[0]}"
        return f"P#L{bit_off >> 3}.{bit_off & 7} {tname} {rep}"
    if db_num != 0 and ac == 4:
        abs_any = f"P#DB{db_num}.DBX{bit_off >> 3}.{bit_off & 7} {tname} {rep}"
        dinfo = block_idx.get(("DB", db_num))
        if dinfo and dinfo["gate_ok"]:
            db_sym = smap.get((5, 5, db_num, -1))
            db_head = f'"{db_sym}"' if db_sym else f"DB{db_num}"
            for path, typ, sz in dinfo["f_any"].get(bit_off, []):
                if _any_matches_field(typ, sz):
                    return f"{db_head}.{path}"
            return abs_any
        if dinfo and dinfo["mode"] in (10, 11) and not dinfo["gate_ok"]:
            l2_addr = (bit_off >> 3) | ((bit_off & 7) << 16)
            for area_try in (5, 10):
                for w_try in (0, 1, 2, 3, 4, 6, 7):
                    l2n = l2_idx.get((db_num, area_try, w_try, l2_addr))
                    if l2n:
                        return l2n
        return abs_any
    if db_num == 0 and ac in ptr_areas:
        return f"P#{ptr_areas[ac]}{bit_off >> 3}.{bit_off & 7} {tname} {rep}"
    return None


def _try_parse_unwrapped_inout_pre(seq: list[dict], p: int, binfo: dict) -> tuple[int, tuple[int, int, int], str] | None:
    """Parse 7-insn unwrapped FB `IN_OUT STRUCT` member read into scratch `L` inside `BLD 1/7`."""
    if p + 6 >= len(seq):
        return None
    i0, i1, i2, i3, i4, i5, i6 = seq[p : p + 7]
    if not (
        i0["op"] == 0x10 and i0["area"] == 6 and i0["width"] == 3 and i0["mode"] == 7
        and i1["op"] == 0x11 and i1["area"] == 7 and i1["width"] == 3 and i1["mode"] == 1
        and i2["op"] == 0x50 and i2["area"] == 5 and i2["width"] == 5 and i2["mode"] == 15 and i2["val_lo"] == i1["val_lo"]
        and i3["op"] == 0x10 and i3["area"] == 6 and i3["width"] == 4 and i3["mode"] == 7 and i3["val_lo"] == i0["val_lo"] + 16
        and i4["op"] == 0xF6
        and i5["area"] == 11 and i5["mode"] == 4
        and i6["area"] == 7 and i6["mode"] == 1 and i6["width"] == i5["width"]
        and ((i5["op"] == 0x01 and i6["op"] == 0x09 and i5["width"] == 1)
             or (i5["op"] == 0x10 and i6["op"] == 0x11 and i5["width"] in (2, 3, 4)))
    ):
        return None
    io_entry = binfo.get("inout_sub", {}).get(i0["val_lo"])
    if io_entry is None:
        return None
    _nm, sub_b, _sub_a = io_entry
    ent = sub_b.get((i5["val_lo"], i5["width"]))
    if ent is None:
        return None
    dst_key = (i6["val_lo"], i6["val_hi"] if i6["width"] == 1 else 0, i6["width"])
    return p + 7, dst_key, f"#{ent[0]}"


def _try_parse_unwrapped_inout_post(seq: list[dict], p: int, binfo: dict) -> tuple[int, tuple[int, int, int], str] | None:
    """Parse 7-insn unwrapped FB `IN_OUT STRUCT` member write from scratch `L` inside `BLD 1/7`."""
    if p + 6 >= len(seq):
        return None
    i0, i1, i2, i3, i4, i5, i6 = seq[p : p + 7]
    if not (
        i0["op"] == 0x10 and i0["area"] == 6 and i0["width"] == 3 and i0["mode"] == 7
        and i1["op"] == 0x11 and i1["area"] == 7 and i1["width"] == 3 and i1["mode"] == 1
        and i2["op"] == 0x50 and i2["area"] == 5 and i2["width"] == 5 and i2["mode"] == 15 and i2["val_lo"] == i1["val_lo"]
        and i3["op"] == 0x10 and i3["area"] == 6 and i3["width"] == 4 and i3["mode"] == 7 and i3["val_lo"] == i0["val_lo"] + 16
        and i4["op"] == 0xF6
        and i5["area"] == 7 and i5["mode"] == 1
        and i6["area"] == 11 and i6["mode"] == 4 and i6["width"] == i5["width"]
        and ((i5["op"] == 0x01 and i6["op"] == 0x09 and i5["width"] == 1)
             or (i5["op"] == 0x10 and i6["op"] == 0x11 and i5["width"] in (2, 3, 4)))
    ):
        return None
    io_entry = binfo.get("inout_sub", {}).get(i0["val_lo"])
    if io_entry is None:
        return None
    _nm, sub_b, _sub_a = io_entry
    ent = sub_b.get((i6["val_lo"], i6["width"]))
    if ent is None:
        return None
    src_key = (i5["val_lo"], i5["val_hi"] if i5["width"] == 1 else 0, i5["width"])
    return p + 7, src_key, f"#{ent[0]}"


def _try_parse_unwrapped_fc_param_pre(seq: list[dict], p: int, binfo: dict) -> tuple[int, tuple[int, int, int], str] | None:
    """Parse 11-insn unwrapped FC complex parameter member read into scratch `L` (no `BLD 5`)."""
    if p + 10 >= len(seq):
        return None
    i0, i1, i2, i3, i4, i5, i6, i7, i8, i9, i10 = seq[p : p + 11]
    if not (
        i0["op"] == 0x11 and i0["area"] == 7 and i0["width"] == 4 and i0["mode"] == 1
        and i1["op"] == 0x10 and i1["area"] == 10 and i1["width"] == 4 and i1["mode"] in (2, 3)
        and i2["op"] == 0xF6
        and i3["op"] == 0x10 and i3["area"] == 11 and i3["width"] == 3 and i3["mode"] == 4 and i3["val_lo"] == 0
        and i4["op"] == 0x11 and i4["area"] == 7 and i4["width"] == 3 and i4["mode"] == 1
        and i5["op"] == 0x50 and i5["area"] == 5 and i5["width"] == 5 and i5["mode"] == 15 and i5["val_lo"] == i4["val_lo"]
        and i6["op"] == 0x10 and i6["area"] == 11 and i6["width"] == 4 and i6["mode"] == 4 and i6["val_lo"] == 16
        and i7["op"] == 0xF6
        and i8["op"] == 0x10 and i8["area"] == 7 and i8["width"] == 4 and i8["mode"] == 1 and i8["val_lo"] == i0["val_lo"]
        and i9["area"] == 11 and i9["mode"] == 4
        and i10["area"] == 7 and i10["mode"] == 1 and i10["width"] == i9["width"]
        and ((i9["op"] == 0x01 and i10["op"] == 0x09 and i9["width"] == 1)
             or (i9["op"] == 0x10 and i10["op"] == 0x11 and i9["width"] in (2, 3, 4)))
    ):
        return None
    pidx = i1["val_lo"] >> 1
    ps_entry = binfo.get("param_sub", {}).get(pidx)
    if ps_entry is None:
        return None
    _pnm, sub_b, _sub_a = ps_entry
    ent = sub_b.get((i9["val_lo"], i9["width"]))
    if ent is None:
        return None
    dst_key = (i10["val_lo"], i10["val_hi"] if i10["width"] == 1 else 0, i10["width"])
    return p + 11, dst_key, f"#{ent[0]}"


def _try_parse_unwrapped_fc_param_post(seq: list[dict], p: int, binfo: dict) -> tuple[int, tuple[int, int, int], str] | None:
    """Parse 11-insn unwrapped FC complex parameter member write from scratch `L` (no `BLD 5`)."""
    if p + 10 >= len(seq):
        return None
    i0, i1, i2, i3, i4, i5, i6, i7, i8, i9, i10 = seq[p : p + 11]
    if not (
        i0["area"] == 7 and i0["mode"] == 1
        and i1["op"] == 0x11 and i1["area"] == 7 and i1["width"] == 4 and i1["mode"] == 1
        and i2["op"] == 0x10 and i2["area"] == 10 and i2["width"] == 4 and i2["mode"] in (2, 3)
        and i3["op"] == 0xF6
        and i4["op"] == 0x10 and i4["area"] == 11 and i4["width"] == 3 and i4["mode"] == 4 and i4["val_lo"] == 0
        and i5["op"] == 0x11 and i5["area"] == 7 and i5["width"] == 3 and i5["mode"] == 1
        and i6["op"] == 0x50 and i6["area"] == 5 and i6["width"] == 5 and i6["mode"] == 15 and i6["val_lo"] == i5["val_lo"]
        and i7["op"] == 0x10 and i7["area"] == 11 and i7["width"] == 4 and i7["mode"] == 4 and i7["val_lo"] == 16
        and i8["op"] == 0xF6
        and i9["op"] == 0x10 and i9["area"] == 7 and i9["width"] == 4 and i9["mode"] == 1 and i9["val_lo"] == i1["val_lo"]
        and i10["area"] == 11 and i10["mode"] == 4 and i10["width"] == i0["width"]
        and ((i0["op"] == 0x01 and i10["op"] == 0x09 and i0["width"] == 1)
             or (i0["op"] == 0x10 and i10["op"] == 0x11 and i0["width"] in (2, 3, 4)))
    ):
        return None
    pidx = i2["val_lo"] >> 1
    ps_entry = binfo.get("param_sub", {}).get(pidx)
    if ps_entry is None:
        return None
    _pnm, sub_b, _sub_a = ps_entry
    ent = sub_b.get((i10["val_lo"], i10["width"]))
    if ent is None:
        return None
    src_key = (i0["val_lo"], i0["val_hi"] if i0["width"] == 1 else 0, i0["width"])
    return p + 11, src_key, f"#{ent[0]}"


def recover_mc7_fc_call(
    net: list[dict],
    env: dict,
    binfo: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
) -> dict | None:
    """Recover all formal/actual pins of a closed `BLD 1` (`FC`) or `BLD 7` (`SFC`) CALL from MC7.

    Strict fail-closed contract:
    - Requires `(open_bld == 1, close_bld == 2, uc_area == 12)` or `(open_bld == 7, close_bld == 8,
      uc_area == 14)`, `nested_bld11 == 0`, no internal jump labels, a live local callee SSB with
      exact 1-to-1 `formal_specs` count equal to `len(env["params_700b"])`, and at least one pin.
    - Exhaustively parses every pre-UC scratch write into `L` (scalar, 6B `POINTER`/complex,
      10B `ANY` static or AR2-dynamic, unwrapped `IN_OUT`/FC complex struct member accesses) and
      every post-UC copy out of `L`. Any unrecognized instruction, unused scratch slot, conflicting
      `IN_OUT` target, or unbound pin aborts and returns `None`.
    """
    ob = env.get("open_bld")
    cb = env.get("close_bld")
    ua = env.get("uc_area")
    if not (
        env.get("closed")
        and ((ob == 1 and cb == 2 and ua == 12) or (ob == 7 and cb == 8 and ua == 14))
        and env["uc_number"] is not None
        and env.get("nested_bld11", 0) == 0
    ):
        return None
    pointers = env.get("params_700b") or []
    if not pointers:
        return None
    ckind = CALL_KIND_BY_AREA[ua]
    callee_key = (ckind, env["uc_number"])
    cinfo = block_idx.get(callee_key)
    formal_specs = cinfo.get("formal_specs", []) if cinfo else []
    if not formal_specs or len(formal_specs) != len(pointers):
        return None

    seq = net[env["start_idx"] : env["end_idx"] + 1]
    if len(seq) < 3 or any("auto_label" in ins for ins in seq[1:]):
        return None
    # seq[0] = BLD 1/7, optional seq[1] = '= Lx.0' (RLO save; omitted in CODE_VERSION1), seq[-1] = BLD 2/8
    if seq[0]["op"] != 0x8E or seq[0]["val_lo"] != ob or seq[-1]["op"] != 0x8E or seq[-1]["val_lo"] != cb:
        return None

    uc_positions = [idx for idx, ins in enumerate(seq) if ins["op"] == 0x40]
    if len(uc_positions) != 1:
        return None
    uc_idx = uc_positions[0]

    pre_start = 1
    if (
        pre_start < uc_idx
        and seq[pre_start]["op"] == 0x09
        and seq[pre_start]["area"] == 7
        and seq[pre_start]["width"] == 1
        and seq[pre_start]["mode"] == 1
    ):
        pre_start = 2

    # When an FB calls an FC/SFC via BLD 1/7, STEP 7 wraps the call with balanced
    # `TAR2 LD<save>` right after `= Lx.0` and `LAR2 LD<save>` right after `UC`.
    post_start = uc_idx + 1
    save_ld: int | None = None
    if (
        pre_start < uc_idx
        and post_start < len(seq) - 1
        and seq[pre_start]["op"] == 0x15
        and seq[pre_start]["area"] == 7
        and seq[pre_start]["width"] == 4
        and seq[pre_start]["mode"] == 1
        and seq[post_start]["op"] == 0x13
        and seq[post_start]["area"] == 7
        and seq[post_start]["width"] == 4
        and seq[post_start]["mode"] == 1
        and seq[pre_start]["val_lo"] == seq[post_start]["val_lo"]
    ):
        save_ld = seq[pre_start]["val_lo"]
        pre_start += 1
        post_start += 1

    # Expected scratch L bit offsets for 10B ANY and 6B POINTER/complex formals.
    expected_any_bits: set[int] = set()
    expected_ptr_bits: set[int] = set()
    for spec, desc in zip(formal_specs, pointers):
        if desc["kind"] == "area_pointer" and desc["area_byte"] == 0x87 and desc["bit"] == 0:
            if spec["type"] == "ANY":
                expected_any_bits.add(desc["byte"] * 8)
            elif spec["width"] is None or spec["inout_pointer"]:
                expected_ptr_bits.add(desc["byte"] * 8)

    # Parse pre-UC assignments into scratch L slots:
    # - pre_writes[(byte, bit, width)] = ("BOOL_LIT", bool) | ("INS", ins) | ("TEXT", str)
    # - pre_anys[bit_off] = any_rec
    # - pre_ptrs[bit_off] = ptr_rec
    pre_writes: dict[tuple[int, int, int], tuple[str, object]] = {}
    pre_anys: dict[int, tuple] = {}
    pre_ptrs: dict[int, tuple] = {}
    pre_seq = fold_opn_db_with_flags(_fold_call_large_ar2(reduce_param_macros(seq[pre_start:uc_idx]), save_ld))
    p = 0
    while p < len(pre_seq):
        if expected_any_bits:
            parsed_any = _try_parse_mc7_any_write(
                pre_seq,
                p,
                dst_area=7,
                dst_mode=1,
                save_ld=save_ld,
                allow_dbno_ops=frozenset({0xDE}),
                expected_bits=expected_any_bits,
            )
            if parsed_any is not None:
                next_p, abit, arec = parsed_any
                if abit in pre_anys:
                    return None
                pre_anys[abit] = arec
                p = next_p
                continue

        if expected_ptr_bits:
            parsed_ptr = _try_parse_mc7_ptr_write(
                pre_seq,
                p,
                dst_area=7,
                dst_mode=1,
                save_ld=save_ld,
                allow_dbno_ops=frozenset({0xDE}),
                expected_bits=expected_ptr_bits,
            )
            if parsed_ptr is not None:
                next_p, pbit, prec = parsed_ptr
                if pbit in pre_ptrs:
                    return None
                pre_ptrs[pbit] = prec
                p = next_p
                continue

        parsed_io = _try_parse_unwrapped_inout_pre(pre_seq, p, binfo)
        if parsed_io is not None:
            next_p, key, txt = parsed_io
            if key in pre_writes:
                return None
            pre_writes[key] = ("TEXT", txt)
            p = next_p
            continue

        parsed_fp = _try_parse_unwrapped_fc_param_pre(pre_seq, p, binfo)
        if parsed_fp is not None:
            next_p, key, txt = parsed_fp
            if key in pre_writes:
                return None
            pre_writes[key] = ("TEXT", txt)
            p = next_p
            continue

        cur = pre_seq[p]
        if p + 1 >= len(pre_seq):
            return None
        nxt = pre_seq[p + 1]
        # BOOL literal: SET (0xE7) / CLR (0xE9); = Lx.b
        if cur["op"] in (0xE7, 0xE9) and nxt["op"] == 0x09 and nxt["area"] == 7 and nxt["width"] == 1 and nxt["mode"] == 1:
            key = (nxt["val_lo"], nxt["val_hi"], 1)
            if key in pre_writes:
                return None
            pre_writes[key] = ("BOOL_LIT", cur["op"] == 0xE7)
            p += 2
            continue
        # BOOL copy: A <src>; = Lx.b
        if cur["op"] == 0x01 and nxt["op"] == 0x09 and nxt["area"] == 7 and nxt["width"] == 1 and nxt["mode"] == 1:
            key = (nxt["val_lo"], nxt["val_hi"], 1)
            if key in pre_writes:
                return None
            pre_writes[key] = ("INS", cur)
            p += 2
            continue
        # Scalar copy/literal: L <src/lit>; T LB/LW/LD x
        if cur["op"] == 0x10 and nxt["op"] == 0x11 and nxt["area"] == 7 and nxt["width"] in (2, 3, 4) and nxt["mode"] == 1:
            key = (nxt["val_lo"], 0, nxt["width"])
            if key in pre_writes:
                return None
            pre_writes[key] = ("INS", cur)
            p += 2
            continue
        return None

    # Parse post-UC copies out of scratch L slots: (byte, bit, width) -> ("INS", ins) | ("TEXT", str)
    post_reads: dict[tuple[int, int, int], tuple[str, object]] = {}
    post_seq = fold_opn_db_with_flags(_fold_call_large_ar2(reduce_param_macros(seq[post_start:-1]), save_ld))
    p = 0
    while p < len(post_seq):
        parsed_io = _try_parse_unwrapped_inout_post(post_seq, p, binfo)
        if parsed_io is not None:
            next_p, key, txt = parsed_io
            if key in post_reads:
                return None
            post_reads[key] = ("TEXT", txt)
            p = next_p
            continue

        parsed_fp = _try_parse_unwrapped_fc_param_post(post_seq, p, binfo)
        if parsed_fp is not None:
            next_p, key, txt = parsed_fp
            if key in post_reads:
                return None
            post_reads[key] = ("TEXT", txt)
            p = next_p
            continue

        cur = post_seq[p]
        if p + 1 >= len(post_seq):
            return None
        nxt = post_seq[p + 1]
        # BOOL copy-out: A Lx.b; = <dest>
        if cur["op"] == 0x01 and cur["area"] == 7 and cur["width"] == 1 and cur["mode"] == 1 and nxt["op"] == 0x09:
            key = (cur["val_lo"], cur["val_hi"], 1)
            if key in post_reads:
                return None
            post_reads[key] = ("INS", nxt)
            p += 2
            continue
        # Scalar copy-out: L LB/LW/LD x; T <dest>
        if cur["op"] == 0x10 and cur["area"] == 7 and cur["width"] in (2, 3, 4) and cur["mode"] == 1 and nxt["op"] == 0x11:
            key = (cur["val_lo"], 0, cur["width"])
            if key in post_reads:
                return None
            post_reads[key] = ("INS", nxt)
            p += 2
            continue
        return None

    used_pre: set[tuple[int, int, int]] = set()
    used_post: set[tuple[int, int, int]] = set()
    used_anys: set[int] = set()
    used_ptrs: set[int] = set()
    params_out: list[dict] = []

    def _resolve_post_entry(ent: tuple[str, object], expected_type: str) -> str | None:
        if ent[0] == "TEXT":
            return ent[1]
        return _resolve_mc7_scalar_value(ent[1], expected_type, binfo, block_idx, smap, l2_idx, lang=lang)

    for spec, desc in zip(formal_specs, pointers):
        sec = spec["section"]
        ftype = spec["type"]
        fw = spec["width"]
        actual_text: str | None = None
        actual_ins: dict | None = None

        # Complex / ANY / POINTER formal parameters (passed by 10B ANY or 6B POINTER in L, or direct TEMP)
        if fw is None or spec["inout_pointer"]:
            if desc["kind"] != "area_pointer" or desc["area_byte"] != 0x87 or desc["bit"] != 0:
                return None
            lbit = desc["byte"] * 8
            if ftype == "ANY":
                if lbit in pre_anys:
                    actual_text = _resolve_mc7_any(
                        pre_anys[lbit], binfo, block_idx, smap, l2_idx, lang=lang
                    )
                    used_anys.add(lbit)
                else:
                    # Direct TEMP ANY variable in caller's L stack (e.g. VS14 FC125 DR := #TEMP23)
                    for path, typ, sz in binfo["t_any"].get(lbit, []):
                        if typ == "ANY" and sz == 80:
                            actual_text = f"#{path}"
                            break
            else:
                if lbit in pre_ptrs:
                    actual_text = _resolve_mc7_pointer(
                        pre_ptrs[lbit],
                        ftype,
                        spec["bit_size"],
                        binfo,
                        block_idx,
                        smap,
                        l2_idx,
                        lang=lang,
                    )
                    used_ptrs.add(lbit)
                else:
                    # Direct TEMP POINTER/complex variable in caller's L stack
                    for path, typ, sz in binfo["t_any"].get(lbit, []):
                        if typ == ftype and (not spec["bit_size"] or sz == spec["bit_size"]):
                            actual_text = f"#{path}"
                            break
            if not actual_text:
                return None
            params_out.append({
                "formal": spec["name"],
                "list1_name": spec["name"],
                "renamed_by_live_ssb": False,
                "actual": actual_text,
                "actual_source": "MC7_RECOVERED",
                "actual_kind": "mc7_recovered",
                "actual_area": None,
                "actual_type_code": None,
            })
            continue

        if desc["kind"] == "typed_number":
            num = desc["number"]
            area_map = {"TIMER": 8, "COUNTER": 9, "BLOCK_DB": 5, "BLOCK_FC": 12, "BLOCK_FB": 13}
            sym_area = area_map.get(ftype)
            if sym_area is None:
                return None
            skey = (sym_area, 0 if sym_area in (8, 9) else 5, num, -1)
            nm = smap.get(skey)
            if nm:
                actual_text = f'"{nm}"'
            elif sym_area == 8:
                actual_text = f"T{num}"
            elif sym_area == 9:
                actual_text = f"{'Z' if lang == 'DE' else 'C'}{num}"
            else:
                actual_text = f"{ {5: 'DB', 12: 'FC', 13: 'FB'}[sym_area] }{num}"
        else:
            ab = desc["area_byte"]
            byte_off, bit_off = desc["byte"], desc["bit"]
            if fw != 1 and bit_off != 0:
                return None
            if ab == 0x87:  # Caller local stack L (either scratch copy or direct TEMP)
                skey_l = (byte_off, bit_off if fw == 1 else 0, fw)
                has_pre = skey_l in pre_writes
                has_post = skey_l in post_reads
                if has_pre and has_post:
                    if sec != "IN_OUT":
                        return None
                    kind_p, val_p = pre_writes[skey_l]
                    if kind_p == "TEXT":
                        src_txt = val_p
                    elif kind_p == "INS":
                        src_txt = _resolve_mc7_scalar_value(val_p, ftype, binfo, block_idx, smap, l2_idx, lang=lang)
                    else:
                        return None
                    dst_txt = _resolve_post_entry(post_reads[skey_l], ftype)
                    if not src_txt or src_txt != dst_txt:
                        return None
                    actual_text = src_txt
                    used_pre.add(skey_l)
                    used_post.add(skey_l)
                elif has_pre:
                    if sec not in ("IN", "IN_OUT"):
                        return None
                    kind_p, val_p = pre_writes[skey_l]
                    if kind_p == "BOOL_LIT":
                        if ftype != "BOOL":
                            return None
                        actual_text = "TRUE" if val_p else "FALSE"
                    elif kind_p == "TEXT":
                        actual_text = val_p
                    else:
                        actual_ins = val_p
                        actual_text = _resolve_mc7_scalar_value(val_p, ftype, binfo, block_idx, smap, l2_idx, lang=lang)
                    used_pre.add(skey_l)
                elif has_post:
                    if sec not in ("OUT", "RET_VAL", "IN_OUT"):
                        return None
                    actual_text = _resolve_post_entry(post_reads[skey_l], ftype)
                    used_post.add(skey_l)
                else:
                    # Direct TEMP variable in caller's L stack (never touched by envelope scratch).
                    boff = byte_off * 8 + (bit_off if fw == 1 else 0)
                    ent = binfo["t_bit"].get((boff, fw))
                    if ent:
                        actual_text = f"#{ent[0]}"
                    else:
                        ws = {1: "L", 2: "LB", 3: "LW", 4: "LD"}[fw]
                        actual_text = f"L{byte_off}.{bit_off}" if fw == 1 else f"{ws}{byte_off}"
            elif ab in (0x80, 0x81, 0x82, 0x83):
                if ab == 0x80:
                    if fw == 1:
                        return None
                    sym_area = 23 if sec == "IN" else 24
                else:
                    sym_area = {0x81: 2, 0x82: 3, 0x83: 4}[ab]
                skey_g = (sym_area, 1, byte_off, bit_off) if fw == 1 else (sym_area, fw, byte_off, -1)
                nm = smap.get(skey_g)
                if nm:
                    actual_text = f'"{nm}"'
                else:
                    ap = (
                        {2: "E", 3: "A", 4: "M", 23: "PE", 24: "PA"}
                        if lang == "DE"
                        else {2: "I", 3: "Q", 4: "M", 23: "PI", 24: "PQ"}
                    )[sym_area]
                    ws = {1: "", 2: "B", 3: "W", 4: "D"}[fw]
                    actual_text = f"{ap}{byte_off}.{bit_off}" if fw == 1 else f"{ap}{ws}{byte_off}"
            elif ab in (0x84, 0x85):
                pfx = ("DBX", "DBB", "DBW", "DBD")[fw - 1] if ab == 0x84 else ("DIX", "DIB", "DIW", "DID")[fw - 1]
                actual_text = f"{pfx}{byte_off}.{bit_off}" if fw == 1 else f"{pfx}{byte_off}"
            else:
                return None

        if not actual_text:
            return None
        params_out.append({
            "formal": spec["name"],
            "list1_name": spec["name"],
            "renamed_by_live_ssb": False,
            "actual": actual_text,
            "actual_source": "MC7_RECOVERED",
            **_mc7_actual_meta(actual_ins, ftype),
        })

    if (
        used_pre != set(pre_writes)
        or used_post != set(post_reads)
        or used_anys != set(pre_anys)
        or used_ptrs != set(pre_ptrs)
    ):
        return None

    sym = smap.get((ua, 5, env["uc_number"], -1))
    callee = f'"{sym}"' if sym else f"{ckind}{env['uc_number']}"
    obj = {
        "source": "mc7_recovered",
        "callee": callee,
        "instance_db": None,
        "used_live_ssb_formals": True,
        "formal_live_ssb_renamed_count": 0,
        "total_raw_params": len(params_out),
        "params": params_out,
        "pins_verified": True,
        "params_700b": pointers,
    }
    obj["stl"] = render_call_stl(obj)
    return obj


def _try_parse_nested_bld11(
    seq: list[dict],
    p: int,
    *,
    is_post: bool,
    is_multi: bool,
    inst_db: int | None,
    base_bit: int,
    save_ld: int,
    complex_spec_by_rel_bit: dict[int, dict],
    binfo: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    lang: str,
) -> tuple[int, int, str] | None:
    """Parse one nested `BLD 11 ... UC SFC 20` complex IN/OUT copy inside an FB/SFB CALL envelope."""
    n = len(seq)
    if p >= n or seq[p]["op"] != 0x8E or seq[p]["val_lo"] != 11:
        return None
    q = p + 1
    stw_lw: int | None = None
    if (
        q + 1 < n
        and seq[q]["op"] == 0xD1  # L STW
        and seq[q + 1]["op"] == 0x11
        and seq[q + 1]["area"] == 7
        and seq[q + 1]["width"] == 3
        and seq[q + 1]["mode"] == 1
    ):
        stw_lw = seq[q + 1]["val_lo"]
        q += 2

    a1 = _try_parse_mc7_any_write(
        seq,
        q,
        dst_area=7,
        dst_mode=1,
        save_ld=save_ld,
        allow_dbno_ops=frozenset({0xDD, 0xDE}),
        expected_bits=None,
        allow_copy=False,
    )
    if a1 is None:
        return None
    q, a1_bit, a1_rec = a1

    a2 = _try_parse_mc7_any_write(
        seq,
        q,
        dst_area=7,
        dst_mode=1,
        save_ld=save_ld,
        allow_dbno_ops=frozenset({0xDD, 0xDE}),
        expected_bits=None,
        allow_copy=False,
    )
    if a2 is None:
        return None
    q, a2_bit, a2_rec = a2

    if q >= n:
        return None
    uc_ins = seq[q]
    if not (
        uc_ins["op"] == 0x40
        and uc_ins["area"] == 14
        and uc_ins["val_lo"] == 20
        and uc_ins.get("call_params") is not None
        and len(uc_ins["call_params"]) == 3
    ):
        return None
    d_src, d_ret, d_dst = (decode_700b_descriptor(w) for w in uc_ins["call_params"])
    if any(d["kind"] != "area_pointer" or d["area_byte"] != 0x87 or d["bit"] != 0 for d in (d_src, d_ret, d_dst)):
        return None
    any_by_bit = {a1_bit: a1_rec, a2_bit: a2_rec}
    src_lbit = d_src["byte"] * 8
    dst_lbit = d_dst["byte"] * 8
    if src_lbit not in any_by_bit or dst_lbit not in any_by_bit or src_lbit == dst_lbit:
        return None
    src_any = any_by_bit[src_lbit]
    dst_any = any_by_bit[dst_lbit]
    q += 1

    if stw_lw is not None:
        if not (
            q + 1 < n
            and seq[q]["op"] == 0x10
            and seq[q]["area"] == 7
            and seq[q]["width"] == 3
            and seq[q]["mode"] == 1
            and seq[q]["val_lo"] == stw_lw
            and seq[q + 1]["op"] == 0xEC  # T STW
        ):
            return None
        q += 2

    callee_any, caller_any = (src_any, dst_any) if is_post else (dst_any, src_any)
    ckind_a, tc_c, rep_c, db_c, ac_c, bit_c = callee_any
    if is_multi:
        if ckind_a != "AR2_DINO" or bit_c < base_bit:
            return None
        rel_bit = bit_c - base_bit
    else:
        if ckind_a == "AR2_DINO":
            rel_bit = bit_c
        elif ckind_a == "STATIC" and db_c == inst_db and ac_c == 4:
            rel_bit = bit_c
        else:
            return None

    spec = complex_spec_by_rel_bit.get(rel_bit)
    expected_sec = "OUT" if is_post else "IN"
    if (
        spec is None
        or spec["section"] != expected_sec
        or ANY_TYPE_BITS.get(tc_c, 0) * rep_c != spec["bit_size"]
    ):
        return None

    # Caller side ANY inside CDB-swapped FB call: AR2_DBNO addresses caller's FB instance;
    # AR2_DINO addresses callee's DI and must never be resolved as caller's field.
    if caller_any[0] == "AR2_DINO":
        return None
    val_txt = _resolve_mc7_any(
        caller_any, binfo, block_idx, smap, l2_idx, lang=lang, cdb_swapped=True
    )
    if not val_txt:
        return None
    return q, rel_bit, val_txt


def recover_mc7_fb_call(
    net: list[dict],
    env: dict,
    binfo: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
) -> dict | None:
    """Recover connected formal/actual pins of a closed FB/SFB/multi-instance CALL from MC7.

    Strict fail-closed contract:
    - Supports direct instance `BLD 3..4` (`FB`) and `BLD 9..10` (`SFB`) (standard and
      `CODE_VERSION1` prologues), plus multi-instance `BLD 14..15` (`FB`) and `BLD 16..17` (`SFB`).
    - Verifies the exact envelope prologue/epilogue, AR2 save/restore slot `save_ld`, and
      (for multi-instance) exact `(base_bit, kind, number)` resolution in `binfo["multi_inst_names"]`.
    - Exhaustively parses every pre-UC DI write (`IN`/`IN_OUT` scalar, 6B `POINTER`/`IN_OUT`,
      10B `ANY` literal or copy, nested `BLD 11 ... UC SFC 20` complex copy-in) and post-UC DI read
      (`OUT`/`IN_OUT` scalar, nested `BLD 11 ... UC SFC 20` complex copy-out).
    - Emits connected pins in callee SSB declaration order. Any unrecognized instruction,
      conflicting `IN_OUT` pre/post operand, or unresolved multi-instance name returns `None`.
    """
    ob = env.get("open_bld")
    cb = env.get("close_bld")
    ua = env.get("uc_area")
    if not env.get("closed") or env["uc_number"] is None:
        return None

    is_direct = (ob == 3 and cb == 4 and ua == 13) or (ob == 9 and cb == 10 and ua == 15)
    is_multi = (ob == 14 and cb == 15 and ua == 13) or (ob == 16 and cb == 17 and ua == 15)
    if not (is_direct or is_multi):
        return None
    if is_direct and env.get("opn_di") is None:
        return None

    ckind = CALL_KIND_BY_AREA[ua]
    callee_key = (ckind, env["uc_number"])
    cinfo = block_idx.get(callee_key)
    if not cinfo:
        return None
    formal_specs = cinfo.get("formal_specs", [])
    # Direct 0-param FB/SFB envelopes are handled by `_is_verified_zero_param_call`
    # (preserving `bytecode_fallback` source), whereas multi-instance 0-param calls
    # require `#inst_name` recovery here.
    if is_direct and not formal_specs:
        return None

    seq = net[env["start_idx"] : env["end_idx"] + 1]
    if len(seq) < 9 or any("auto_label" in ins for ins in seq[1:]):
        return None
    if seq[0]["op"] != 0x8E or seq[0]["val_lo"] != ob or seq[-1]["op"] != 0x8E or seq[-1]["val_lo"] != cb:
        return None
    if seq[-2]["raw_hex"] != "fb7c":  # CDB
        return None

    # Locate the unique outer UC instruction (skipping nested `BLD 11 ... UC SFC 20`).
    outer_uc_positions: list[int] = []
    in_b11 = False
    for idx, ins in enumerate(seq):
        if ins["op"] == 0x8E and ins["val_lo"] == 11:
            in_b11 = True
            continue
        if in_b11:
            if ins["op"] == 0x40:
                in_b11 = False
            continue
        if ins["op"] == 0x40:
            outer_uc_positions.append(idx)
    if len(outer_uc_positions) != 1 or in_b11:
        return None
    uc_idx = outer_uc_positions[0]

    inst_db: int | None = None
    dino_lw: int | None = None
    save_ld: int = 0
    base_bit: int = 0
    target_di_mode: int = 1

    if is_direct:
        inst_db = env["opn_di"]
        target_di_mode = 1
        # Standard prologue: BLD 3/9; = Lx.0; CDB; OPN DI<db>; TAR2 LD<s>; <pre>; LAR2 P#DBX0.0; UC; LAR2 LD<s>
        if (
            len(seq) >= 10
            and seq[1]["op"] == 0x09 and seq[1]["area"] == 7 and seq[1]["width"] == 1 and seq[1]["mode"] == 1
            and seq[2]["raw_hex"] == "fb7c"
            and seq[3]["op"] == 0x50 and seq[3]["area"] == 6 and seq[3]["mode"] == 1 and seq[3]["val_lo"] == inst_db
            and seq[4]["op"] == 0x15 and seq[4]["area"] == 7 and seq[4]["width"] == 4 and seq[4]["mode"] == 1
            and uc_idx >= 6
            and seq[uc_idx - 1]["raw_hex"] == "fe0b84000000"  # LAR2 P#DBX0.0
            and uc_idx + 1 < len(seq) - 2
            and seq[uc_idx + 1]["op"] == 0x13 and seq[uc_idx + 1]["area"] == 7 and seq[uc_idx + 1]["width"] == 4
            and seq[uc_idx + 1]["mode"] == 1 and seq[uc_idx + 1]["val_lo"] == seq[4]["val_lo"]
        ):
            save_ld = seq[4]["val_lo"]
            pre_slice = seq[5 : uc_idx - 1]
            post_slice = seq[uc_idx + 2 : -2]
        # CODE_VERSION1 prologue: BLD 3/9; CDB; OPN DI<db>; <pre>; TAR2 LD<s>; LAR2 P#DBX0.0; UC; LAR2 LD<s>
        elif (
            seq[1]["raw_hex"] == "fb7c"
            and seq[2]["op"] == 0x50 and seq[2]["area"] == 6 and seq[2]["mode"] == 1 and seq[2]["val_lo"] == inst_db
            and uc_idx >= 5
            and seq[uc_idx - 2]["op"] == 0x15 and seq[uc_idx - 2]["area"] == 7 and seq[uc_idx - 2]["width"] == 4
            and seq[uc_idx - 2]["mode"] == 1
            and seq[uc_idx - 1]["raw_hex"] == "fe0b84000000"  # LAR2 P#DBX0.0
            and uc_idx + 1 < len(seq) - 2
            and seq[uc_idx + 1]["op"] == 0x13 and seq[uc_idx + 1]["area"] == 7 and seq[uc_idx + 1]["width"] == 4
            and seq[uc_idx + 1]["mode"] == 1 and seq[uc_idx + 1]["val_lo"] == seq[uc_idx - 2]["val_lo"]
        ):
            save_ld = seq[uc_idx - 2]["val_lo"]
            pre_slice = seq[3 : uc_idx - 2]
            post_slice = seq[uc_idx + 2 : -2]
        else:
            return None
    else:
        # Multi-instance BLD 14/16:
        # BLD 14/16; = Lx.0; L DINO; T LW<dino>; CDB; OPN DI[LW<dino>]; TAR2 LD<s>;
        # <pre>; [+AR2 P#...]+; UC; LAR2 LD<s>; <post>; CDB; BLD 15/17
        target_di_mode = 7
        if not (
            len(seq) >= 12
            and seq[1]["op"] == 0x09 and seq[1]["area"] == 7 and seq[1]["width"] == 1 and seq[1]["mode"] == 1
            and seq[2]["op"] == 0xDE  # L DINO
            and seq[3]["op"] == 0x11 and seq[3]["area"] == 7 and seq[3]["width"] == 3 and seq[3]["mode"] == 1
            and seq[4]["raw_hex"] == "fb7c"  # CDB
            and seq[5]["op"] == 0x50 and seq[5]["area"] == 6 and seq[5]["mode"] == 15 and seq[5]["val_lo"] == seq[3]["val_lo"]
            and seq[6]["op"] == 0x15 and seq[6]["area"] == 7 and seq[6]["width"] == 4 and seq[6]["mode"] == 1
            and uc_idx >= 8
            and uc_idx + 1 < len(seq) - 2
            and seq[uc_idx + 1]["op"] == 0x13 and seq[uc_idx + 1]["area"] == 7 and seq[uc_idx + 1]["width"] == 4
            and seq[uc_idx + 1]["mode"] == 1 and seq[uc_idx + 1]["val_lo"] == seq[6]["val_lo"]
        ):
            return None
        dino_lw = seq[3]["val_lo"]
        save_ld = seq[6]["val_lo"]
        # Collect one or more trailing `+AR2 P#...` instructions immediately preceding outer UC.
        ar2_start = uc_idx
        base_bit = 0
        while ar2_start > 7 and seq[ar2_start - 1]["op"] == 0x90:
            ar2_start -= 1
            base_bit += seq[ar2_start]["val_lo"]
        if ar2_start == uc_idx:
            return None
        mi_name = binfo.get("multi_inst_names", {}).get((base_bit, ckind, env["uc_number"]))
        if not mi_name:
            return None
        pre_slice = seq[7:ar2_start]
        post_slice = seq[uc_idx + 2 : -2]

    def _is_restore_di(ins: dict) -> bool:
        if is_direct:
            return ins["op"] == 0x50 and ins["area"] == 6 and ins["mode"] == 1 and ins["val_lo"] == inst_db
        return ins["op"] == 0x50 and ins["area"] == 6 and ins["mode"] == 15 and ins["val_lo"] == dino_lw

    spec_by_di: dict[tuple[int, int], dict] = {}
    any_spec_by_abs_bit: dict[int, dict] = {}
    ptr_spec_by_abs_bit: dict[int, dict] = {}
    complex_spec_by_rel_bit: dict[int, dict] = {}
    for spec in formal_specs:
        abs_bit = base_bit + spec["bit_offset"]
        if spec["type"] == "ANY":
            any_spec_by_abs_bit[abs_bit] = spec
        elif spec["inout_pointer"] or spec["type"] == "POINTER":
            ptr_spec_by_abs_bit[abs_bit] = spec
        elif spec["width"] is None:
            complex_spec_by_rel_bit[spec["bit_offset"]] = spec
        else:
            spec_by_di[(abs_bit, spec["width"])] = spec

    any_expected_bits = set(any_spec_by_abs_bit)
    ptr_expected_bits = set(ptr_spec_by_abs_bit)

    # Fold large-offset `[+AR2 P#...]+; <OP> DB*/DI*[AR2,...]; LAR2 LD<save_ld>`
    # sequences in pre/post slices (outside nested `BLD 11`).
    pre_slice = _fold_call_large_ar2(pre_slice, save_ld)
    post_slice = _fold_call_large_ar2(post_slice, save_ld)

    # Parse pre-UC assignments into instance DI
    pre_vals: dict[tuple[int, int], tuple[str, dict | None]] = {}
    pre_complex: dict[int, str] = {}  # spec["bit_offset"] -> actual_text
    p = 0
    while p < len(pre_slice):
        cur = pre_slice[p]
        # Pattern 0a: Nested `BLD 11 ... UC SFC 20` complex IN copy
        if cur["op"] == 0x8E and cur["val_lo"] == 11:
            parsed_b11 = _try_parse_nested_bld11(
                pre_slice,
                p,
                is_post=False,
                is_multi=is_multi,
                inst_db=inst_db,
                base_bit=base_bit,
                save_ld=save_ld,
                complex_spec_by_rel_bit=complex_spec_by_rel_bit,
                binfo=binfo,
                block_idx=block_idx,
                smap=smap,
                l2_idx=l2_idx,
                lang=lang,
            )
            if parsed_b11 is None:
                return None
            next_p, rel_bit, val_txt = parsed_b11
            if rel_bit in pre_complex:
                return None
            pre_complex[rel_bit] = val_txt
            p = next_p
            continue

        # Pattern 0b: 10B ANY formal parameter (`IN`/`IN_OUT`/`OUT` written in `<pre>`)
        if any_expected_bits:
            parsed_any = _try_parse_mc7_any_write(
                pre_slice,
                p,
                dst_area=6,
                dst_mode=target_di_mode,
                save_ld=save_ld,
                allow_dbno_ops=frozenset({0xDD}),
                expected_bits=any_expected_bits,
            )
            if parsed_any is not None:
                next_p, abs_bit, arec = parsed_any
                spec = any_spec_by_abs_bit[abs_bit]
                if spec["bit_offset"] in pre_complex:
                    return None
                val_txt = _resolve_mc7_any(
                    arec, binfo, block_idx, smap, l2_idx, lang=lang, cdb_swapped=True
                )
                if not val_txt:
                    return None
                pre_complex[spec["bit_offset"]] = val_txt
                p = next_p
                continue

        # Pattern 0c: 6B POINTER / `IN_OUT` complex pointer (`IN`/`IN_OUT` written in `<pre>`)
        if ptr_expected_bits:
            parsed_ptr = _try_parse_mc7_ptr_write(
                pre_slice,
                p,
                dst_area=6,
                dst_mode=target_di_mode,
                save_ld=save_ld,
                allow_dbno_ops=frozenset({0xDD}),
                expected_bits=ptr_expected_bits,
            )
            if parsed_ptr is not None:
                next_p, abs_bit, prec = parsed_ptr
                spec = ptr_spec_by_abs_bit[abs_bit]
                if spec["bit_offset"] in pre_complex:
                    return None
                val_txt = _resolve_mc7_pointer(
                    prec,
                    spec["type"],
                    spec["bit_size"],
                    binfo,
                    block_idx,
                    smap,
                    l2_idx,
                    lang=lang,
                    cdb_swapped=True,
                )
                if not val_txt:
                    return None
                pre_complex[spec["bit_offset"]] = val_txt
                p = next_p
                continue

        # Pattern 1: OPN DI<other_db>; A/L DI*; <restore_di>; =/T DI*
        if (
            cur["op"] == 0x50
            and cur["area"] == 6
            and cur["mode"] == 1
            and p + 3 < len(pre_slice)
            and pre_slice[p + 1]["area"] == 6
            and pre_slice[p + 1]["mode"] == 1
            and _is_restore_di(pre_slice[p + 2])
            and pre_slice[p + 3]["area"] == 6
            and pre_slice[p + 3]["mode"] == target_di_mode
        ):
            src_ins = pre_slice[p + 1]
            dst_ins = pre_slice[p + 3]
            if not (
                (src_ins["op"] == 0x01 and dst_ins["op"] == 0x09 and src_ins["width"] == dst_ins["width"] == 1)
                or (src_ins["op"] == 0x10 and dst_ins["op"] == 0x11 and src_ins["width"] == dst_ins["width"] in (2, 3, 4))
            ):
                return None
            dw = dst_ins["width"]
            dbit = _slot_bit_offset(dst_ins)
            spec = spec_by_di.get((dbit, dw))
            if spec is None or spec["section"] not in ("IN", "IN_OUT") or (dbit, dw) in pre_vals:
                return None
            val_txt = _resolve_di_as_db_operand(cur["val_lo"], src_ins, block_idx, smap, l2_idx, lang=lang)
            if not val_txt:
                return None
            pre_vals[(dbit, dw)] = (val_txt, None)
            p += 4
            continue

        if p + 1 >= len(pre_slice):
            return None
        nxt = pre_slice[p + 1]
        if nxt["area"] != 6 or nxt["mode"] != target_di_mode:
            return None
        dw = nxt["width"]
        dbit = _slot_bit_offset(nxt)
        spec = spec_by_di.get((dbit, dw))
        if spec is None or spec["section"] not in ("IN", "IN_OUT") or (dbit, dw) in pre_vals:
            return None
        # Pattern 2: SET (0xE7) / CLR (0xE9); = DIX...
        if cur["op"] in (0xE7, 0xE9) and nxt["op"] == 0x09 and dw == 1 and spec["type"] == "BOOL":
            pre_vals[(dbit, dw)] = ("TRUE" if cur["op"] == 0xE7 else "FALSE", None)
            p += 2
            continue
        # Pattern 3: A <src>; = DIX...
        if cur["op"] == 0x01 and nxt["op"] == 0x09 and dw == 1:
            val_txt = _resolve_mc7_scalar_value(cur, spec["type"], binfo, block_idx, smap, l2_idx, lang=lang, cdb_swapped=True)
            if not val_txt:
                return None
            pre_vals[(dbit, dw)] = (val_txt, cur)
            p += 2
            continue
        # Pattern 4: L <src/lit>; T DIB/DIW/DID...
        if cur["op"] == 0x10 and nxt["op"] == 0x11 and dw in (2, 3, 4):
            val_txt = _resolve_mc7_scalar_value(cur, spec["type"], binfo, block_idx, smap, l2_idx, lang=lang, cdb_swapped=True)
            if not val_txt:
                return None
            pre_vals[(dbit, dw)] = (val_txt, cur)
            p += 2
            continue
        return None

    # Parse post-UC reads from instance DI
    post_vals: dict[tuple[int, int], str] = {}
    post_complex: dict[int, str] = {}  # spec["bit_offset"] -> actual_text
    p = 0
    while p < len(post_slice):
        cur = post_slice[p]
        # Pattern 0: Nested `BLD 11 ... UC SFC 20` complex OUT copy
        if cur["op"] == 0x8E and cur["val_lo"] == 11:
            parsed_b11 = _try_parse_nested_bld11(
                post_slice,
                p,
                is_post=True,
                is_multi=is_multi,
                inst_db=inst_db,
                base_bit=base_bit,
                save_ld=save_ld,
                complex_spec_by_rel_bit=complex_spec_by_rel_bit,
                binfo=binfo,
                block_idx=block_idx,
                smap=smap,
                l2_idx=l2_idx,
                lang=lang,
            )
            if parsed_b11 is None:
                return None
            next_p, rel_bit, val_txt = parsed_b11
            if rel_bit in post_complex:
                return None
            post_complex[rel_bit] = val_txt
            p = next_p
            continue

        if cur["area"] != 6 or cur["mode"] != target_di_mode:
            return None
        sw = cur["width"]
        sbit = _slot_bit_offset(cur)
        spec = spec_by_di.get((sbit, sw))
        if spec is None or spec["section"] not in ("OUT", "IN_OUT") or (sbit, sw) in post_vals:
            return None
        # Pattern 1: A/L DI*; OPN DI<other_db>; =/T DI*; <restore_di>
        if (
            p + 3 < len(post_slice)
            and post_slice[p + 1]["op"] == 0x50
            and post_slice[p + 1]["area"] == 6
            and post_slice[p + 1]["mode"] == 1
            and post_slice[p + 2]["area"] == 6
            and post_slice[p + 2]["mode"] == 1
            and _is_restore_di(post_slice[p + 3])
        ):
            dst_ins = post_slice[p + 2]
            if not (
                (cur["op"] == 0x01 and dst_ins["op"] == 0x09 and sw == dst_ins["width"] == 1)
                or (cur["op"] == 0x10 and dst_ins["op"] == 0x11 and sw == dst_ins["width"] in (2, 3, 4))
            ):
                return None
            val_txt = _resolve_di_as_db_operand(post_slice[p + 1]["val_lo"], dst_ins, block_idx, smap, l2_idx, lang=lang)
            if not val_txt:
                return None
            post_vals[(sbit, sw)] = val_txt
            p += 4
            continue
        if p + 1 >= len(post_slice):
            return None
        nxt = post_slice[p + 1]
        if (cur["op"] == 0x01 and nxt["op"] == 0x09 and sw == 1) or (
            cur["op"] == 0x10 and nxt["op"] == 0x11 and sw in (2, 3, 4)
        ):
            val_txt = _resolve_mc7_scalar_value(nxt, spec["type"], binfo, block_idx, smap, l2_idx, lang=lang, cdb_swapped=True)
            if not val_txt:
                return None
            post_vals[(sbit, sw)] = val_txt
            p += 2
            continue
        return None

    # Combine connected pins in callee SSB declaration order; verify IN_OUT agreement.
    params_out: list[dict] = []
    for spec in formal_specs:
        sec = spec["section"]
        if spec["type"] == "ANY" or spec["inout_pointer"] or spec["type"] == "POINTER" or spec["width"] is None:
            rel_b = spec["bit_offset"]
            c_in = pre_complex.get(rel_b)
            c_out = post_complex.get(rel_b)
            if c_in is not None and c_out is not None:
                return None
            c_val = c_in if c_in is not None else c_out
            if c_val is not None:
                params_out.append({
                    "formal": spec["name"],
                    "list1_name": spec["name"],
                    "renamed_by_live_ssb": False,
                    "actual": c_val,
                    "actual_source": "MC7_RECOVERED",
                    "actual_kind": "mc7_recovered",
                    "actual_area": None,
                    "actual_type_code": None,
                })
            continue

        key = (base_bit + spec["bit_offset"], spec["width"])
        in_ent = pre_vals.get(key)
        in_v = in_ent[0] if in_ent is not None else None
        in_ins = in_ent[1] if in_ent is not None else None
        out_v = post_vals.get(key)
        if sec == "IN":
            if out_v is not None:
                return None
            if in_v is not None:
                params_out.append({
                    "formal": spec["name"],
                    "list1_name": spec["name"],
                    "renamed_by_live_ssb": False,
                    "actual": in_v,
                    "actual_source": "MC7_RECOVERED",
                    **_mc7_actual_meta(in_ins, spec["type"]),
                })
        elif sec == "OUT":
            if in_v is not None:
                return None
            if out_v is not None:
                params_out.append({
                    "formal": spec["name"],
                    "list1_name": spec["name"],
                    "renamed_by_live_ssb": False,
                    "actual": out_v,
                    "actual_source": "MC7_RECOVERED",
                    "actual_kind": "mc7_recovered",
                    "actual_area": None,
                    "actual_type_code": None,
                })
        elif sec == "IN_OUT":
            if (in_v is None) != (out_v is None):
                return None
            if in_v is not None:
                if in_v != out_v:
                    return None
                params_out.append({
                    "formal": spec["name"],
                    "list1_name": spec["name"],
                    "renamed_by_live_ssb": False,
                    "actual": in_v,
                    "actual_source": "MC7_RECOVERED",
                    **_mc7_actual_meta(in_ins, spec["type"]),
                })

    if is_multi:
        callee = f"#{mi_name}"
        inst_text = None
    else:
        csym = smap.get((ua, 5, env["uc_number"], -1))
        callee = f'"{csym}"' if csym else f"{ckind}{env['uc_number']}"
        dsym = smap.get((5, 5, inst_db, -1))
        inst_text = f'"{dsym}"' if dsym else f"DB{inst_db}"
    obj = {
        "source": "mc7_recovered",
        "callee": callee,
        "instance_db": inst_text,
        "used_live_ssb_formals": True,
        "formal_live_ssb_renamed_count": 0,
        "total_raw_params": len(formal_specs),
        "params": params_out,
        "pins_verified": True,
    }
    obj["stl"] = render_call_stl(obj)
    return obj


def format_resolved_instruction(
    ins: dict,
    binfo: dict,
    block_idx: dict[tuple[str, int], dict],
    smap: dict[tuple[int, int, int, int], str],
    l2_idx: dict[tuple[int, int, int, int], str],
    *,
    lang: str = "EN",
) -> tuple[str, str | None, str]:
    """Render one reduced instruction with symbolic/local/DB operand resolution."""
    mnem = ins["mnemonic_de"] if lang == "DE" else ins["mnemonic_en"]
    if ins["area"] == 0x10:
        op_str = format_operand(ins, lang=lang)
        resolved = None
        src = "jump"
    else:
        resolved, src = resolve_instruction_operand(ins, binfo, block_idx, smap, l2_idx, lang=lang)
        op_str = resolved if resolved is not None else format_operand(ins, lang=lang)
        if ins["op"] in (0x40, 0x41) and ins.get("call_params"):
            pstr = format_uc_call_params(ins["call_params"], lang=lang)
            op_str = f"{op_str} {pstr}" if op_str else pstr
            if resolved is not None:
                resolved = op_str
    body = f"{mnem} {op_str}" if op_str else mnem
    if "auto_label" in ins:
        body = f"{ins['auto_label']}: {body}"
    return body, resolved, src
