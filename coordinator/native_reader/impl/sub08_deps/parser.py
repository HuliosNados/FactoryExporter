"""Binary parsers for Classic v1 timestamps, group8 lists, and group1.ADDINFO.

Contract and algorithm provenance (`SPEC.md` D02-D04):
- Raw 6-byte DBF timestamps (`SUBBLK.DBF` columns `TIMESTAMP1`/`TIMESTAMP2`,
  width 6 each): read directly from binary DBF bytes without string stripping
  (`P3f`, `D02`). Ordering (`PE-ICCAPX 0x10003DF1`) compares unsigned bytes in
  order `[4, 5, 0, 1, 2, 3]` with no assumed calendar epoch.
- `group8` relation lists `0x1019` (`MC5CODE`/`MC5LEN`/`LOCDATALEN`) and
  `0x101D` (`ADDINFO`/`ADDLEN`/`CHECKSUM`): format-2 binary stream
  `record+ + 0x00` where `record = ASCII_key + b',' + stamp2[6] + stamp1[6] + b';'`
  (`PE-IFBRLQX 0x10002730`, `0x10002EA0`, `0x10003CA0`; `PE-ICCAPX 0x10002DE6`
  confirming `TIMESTAMP2` first, `TIMESTAMP1` second). Embedded `,`, `;`, and
  `0x00` inside the 12-byte stamp span are preserved intact.
- `group1.ADDINFO` (`0x1200064`, `PE-ICCAPX 0x1006EE87 -> 0x1006F190 ->
  0x1006ECC2`, `0x1006EB3C`, `0x1006EBAA`): magic `0xFCF7FCF7`, header length
  `0x74` (116 bytes); extended containers store counts `n1`, `n2`, `n3` and
  `n3` 16-byte `list3` dependency timestamp records `(slot:u32, stamp:6B,
  kind_code:u8, pad:u8, number:u16, tail:u16)`.
"""

from __future__ import annotations

import re
from struct import unpack_from

ADDINFO_MAGIC = 0xFCF7FCF7
ADDINFO_HEADER_LEN = 0x74
LIST3_KINDS = {0x15: "FB", 0x1B: "SFB", 0x1F: "UDT"}
KIND_TO_LIST3 = {"FB": 0x15, "SFB": 0x1B, "UDT": 0x1F}
_KEY_RE = re.compile(rb"(S?FB|S?FC|DB|UDT|OB)([0-9]{1,5})")


class DepsError(ValueError):
    """Structured error carrying a SPEC-defined diagnostic code and location."""

    def __init__(self, code: str, location: object):
        self.code = code
        self.location = location
        super().__init__(f"{code} at {location}")


def time_key(stamp: bytes) -> bytes:
    """Unsigned sort key for 6-byte stamps (`PE-ICCAPX 0x10003DF1`: [4,5,0,1,2,3])."""
    if len(stamp) != 6:
        raise DepsError("INVALID_TIMESTAMP_LENGTH", len(stamp))
    return stamp[4:] + stamp[:4]


def compare_timestamps(left: bytes, right: bytes) -> str:
    """Compare two 6-byte stamps via `0x10003F08` / `0x10003DF1` without epoch guess."""
    lk = time_key(left)
    rk = time_key(right)
    if left == right:
        return "EQUAL"
    return "EARLIER" if lk < rk else "LATER"


def read_subblk_timestamps(dbf_bytes: bytes, slot: int) -> tuple[bytes, bytes]:
    """Read raw 6-byte `(TIMESTAMP1, TIMESTAMP2)` from binary `SUBBLK.DBF` bytes (D02)."""
    if len(dbf_bytes) < 32:
        raise DepsError("CORRUPT_SUBBLK_SCHEMA", len(dbf_bytes))
    total, start, width = unpack_from("<IHH", dbf_bytes, 4)
    if not (1 <= slot <= total):
        raise DepsError("INVALID_SUBBLK_SLOT", slot)
    pos = start + (slot - 1) * width
    if pos + width > len(dbf_bytes) or dbf_bytes[pos] != 0x20:
        raise DepsError("DELETED_OR_MISSING_TIMESTAMP_ROW", slot)

    out: list[bytes] = []
    offset = 1
    for desc in range(32, start - 31, 32):
        col = dbf_bytes[desc : desc + 11].split(b"\x00", 1)[0].upper()
        size = dbf_bytes[desc + 16]
        if col in (b"TIMESTAMP1", b"TIMESTAMP2"):
            expected_col = (b"TIMESTAMP1", b"TIMESTAMP2")[len(out)]
            if size != 6 or offset + size > width or col != expected_col:
                raise DepsError("CORRUPT_SUBBLK_SCHEMA", col)
            out.append(dbf_bytes[pos + offset : pos + offset + size])
            if len(out) == 2:
                return out[0], out[1]
        offset += size
    raise DepsError("CORRUPT_SUBBLK_SCHEMA", "missing TIMESTAMP1/TIMESTAMP2")


def parse_relation_list(
    data: bytes,
    stored_format: int,
    *,
    requested_format: int = 2,
    strict: bool = True,
) -> dict:
    """Parse one `group8` relation list (`0x1019` or `0x101D`, SPEC D03).

    In non-strict mode, unsupported formats or malformed payloads preserve
    `raw_hex` with the error diagnostic rather than discarding the raw stream.
    """
    base = {
        "stored_format": stored_format,
        "effective_format": requested_format if stored_format in (0, requested_format) else None,
        "raw_len": len(data),
        "entries": [],
        "diagnostics": [],
    }
    if requested_format != 2 or stored_format not in (0, 2):
        if strict:
            raise DepsError("UNSUPPORTED_LIST_FORMAT", (stored_format, requested_format))
        base["diagnostics"].append("UNSUPPORTED_LIST_FORMAT")
        base["raw_hex"] = data.hex()
        return base

    if not data:
        return base

    try:
        if len(data) == 1 or data[-1] != 0:
            raise DepsError("CORRUPT_RELATION_LIST", len(data) - 1)
        pos = 0
        end = len(data) - 1
        entries: list[dict] = []
        seen: set[tuple[str, int]] = set()
        while pos < end:
            comma = data.find(b",", pos, pos + 25)
            if comma < 0 or comma + 14 > end or data[comma + 13] != 0x3B:
                raise DepsError("CORRUPT_RELATION_LIST", pos)
            match = _KEY_RE.fullmatch(data[pos:comma])
            if not match:
                raise DepsError("CORRUPT_RELATION_LIST", pos)
            num = int(match[2])
            if num > 65535:
                raise DepsError("CORRUPT_RELATION_LIST", pos)
            kind = match[1].decode("ascii")
            stamp2 = data[comma + 1 : comma + 7]
            stamp1 = data[comma + 7 : comma + 13]
            key = (kind, num)
            if key in seen:
                if strict:
                    raise DepsError("DUPLICATE_RELATION_KEY", key)
                if "DUPLICATE_RELATION_KEY" not in base["diagnostics"]:
                    base["diagnostics"].append("DUPLICATE_RELATION_KEY")
            seen.add(key)
            entries.append({
                "kind": kind,
                "number": num,
                "stamp2_hex": stamp2.hex(),
                "stamp1_hex": stamp1.hex(),
                "offset": pos,
            })
            pos = comma + 14
        base["entries"] = entries
        return base
    except DepsError as exc:
        if strict:
            raise
        base["entries"] = []
        base["diagnostics"].append(exc.code)
        base["raw_hex"] = data.hex()
        return base


def parse_addinfo(data: bytes, *, strict: bool = True) -> dict:
    """Parse `group1.ADDINFO` (`0xFCF7FCF7`, list 3 dependency stamps, SPEC D04)."""
    if not data:
        return {
            "state": "EMPTY",
            "raw_len": 0,
            "count1": 0,
            "count2": 0,
            "refs": [],
            "diagnostics": [],
        }

    try:
        if len(data) < ADDINFO_HEADER_LEN:
            raise DepsError("CORRUPT_ADDINFO_CONTAINER", len(data))
        magic, = unpack_from("<I", data, 0)
        if magic != ADDINFO_MAGIC:
            raise DepsError("CORRUPT_ADDINFO_CONTAINER", f"magic=0x{magic:08x}")
        if len(data) == ADDINFO_HEADER_LEN:
            return {
                "state": "HEADER_ONLY",
                "raw_len": len(data),
                "count1": 0,
                "count2": 0,
                "refs": [],
                "diagnostics": [],
            }
        if len(data) < ADDINFO_HEADER_LEN + 12:
            raise DepsError("CORRUPT_ADDINFO_CONTAINER", len(data))

        pos = ADDINFO_HEADER_LEN
        n1 = unpack_from("<I", data, pos)[0] & 0xFFFF
        pos += 4 + n1 * 4
        if pos + 4 > len(data):
            raise DepsError("CORRUPT_ADDINFO_CONTAINER", pos)
        n2 = unpack_from("<I", data, pos)[0] & 0xFFFF
        pos += 4 + n2 * 4
        if pos + 4 > len(data):
            raise DepsError("CORRUPT_ADDINFO_CONTAINER", pos)
        n3 = unpack_from("<I", data, pos)[0] & 0xFFFF
        pos += 4
        if pos + n3 * 16 > len(data):
            raise DepsError("CORRUPT_ADDINFO_CONTAINER", pos)

        refs: list[dict] = []
        seen: set[tuple[int, int]] = set()
        for i in range(n3):
            base = pos + i * 16
            slot, = unpack_from("<I", data, base)
            stamp = data[base + 4 : base + 10]
            kind_code = data[base + 10]
            pad = data[base + 11]
            num, tail = unpack_from("<HH", data, base + 12)
            if kind_code not in LIST3_KINDS:
                raise DepsError("CORRUPT_ADDINFO_CONTAINER", f"kind=0x{kind_code:02x}")
            pair = (kind_code, num)
            if pair in seen:
                raise DepsError("CORRUPT_ADDINFO_CONTAINER", f"dup={pair}")
            seen.add(pair)
            refs.append({
                "kind_code": kind_code,
                "kind": LIST3_KINDS[kind_code],
                "number": num,
                "stamp_hex": stamp.hex(),
                "slot": slot,
                "pad": pad,
                "tail": tail,
            })

        return {
            "state": "EXTENDED",
            "raw_len": len(data),
            "count1": n1,
            "count2": n2,
            "refs": refs,
            "diagnostics": [],
        }
    except DepsError as exc:
        if strict:
            raise
        return {
            "state": "CORRUPT",
            "raw_len": len(data),
            "count1": 0,
            "count2": 0,
            "refs": [],
            "diagnostics": [exc.code],
            "raw_hex": data.hex(),
        }
