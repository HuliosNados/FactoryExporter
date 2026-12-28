"""Source-tagged scalar value decoders for DB images and SSB init (SPEC.md L09).

Contract and provenance:
- `source == "DB_IMAGE"`: stored DB image (`MC5CODE`), multi-byte numbers are
  big-endian (PE-ICCAPX 0x1002DA27, externally verified on 447 shared DBs).
- `source == "SSB_INIT"`: declaration initializer stream, multi-byte numbers
  are little-endian (L07).
- `REAL`: IEEE binary32; NaN/Inf are NEVER emitted as non-standard JSON floats.
  Raw IEEE bits and `float_class` (`QNAN`/`SNAN`/`POS_INF`/`NEG_INF`) are
  preserved with `value = None` and diagnostic `NON_FINITE_REAL`.
- `CHAR` and `STRING`: raw bytes are preserved without guessing a code page;
  `STRING` never treats bytes past `used` as active text and preserves both
  header bytes even when `header_capacity != declared_capacity`.
- `S5TIME`: 3 BCD digits + 2-bit timebase (`10/100/1000/10000 ms`); non-zero
  bits 14..15 or hex digits > 9 yield `valid = False`, `INVALID_BCD`, raw only.
- `DATE_AND_TIME`: 8 raw BCD bytes + separate weekday nibble without guessing
  a century.
- `POINTER`, `ANY`, `TIMER`, `COUNTER`, `BLOCK_*`, and 48-bit complex `IN_OUT`
  slots are preserved raw and never dereferenced.
"""

from __future__ import annotations

from datetime import date, timedelta
import math
import struct

from .layout import LayoutError

VALID_SOURCES = frozenset({"DB_IMAGE", "SSB_INIT"})
DATE_EPOCH = date(1990, 1, 1)
MAX_S7_DATE_DAYS = (date(2168, 12, 31) - DATE_EPOCH).days  # 65378
MAX_TOD_MS = 86_400_000  # 24 * 60 * 60 * 1000 (exclusive)
UNINTERPRETED_PARAM_TYPES = frozenset({
    "POINTER", "ANY", "TIMER", "COUNTER",
    "BLOCK_FB", "BLOCK_FC", "BLOCK_DB", "BLOCK_SDB",
})
DAYS_IN_MONTH = (0, 31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def _check_len(raw: bytes, expected: int, label: object) -> None:
    if len(raw) != expected:
        raise LayoutError("INVALID_VALUE_LENGTH", (label, len(raw), expected))


def decode_value(field: dict, raw: bytes, *, source: str) -> dict:
    """Decode raw bytes for one leaf field, preserving source and diagnostics."""
    if source not in VALID_SOURCES:
        raise LayoutError("INVALID_VALUE_SOURCE", source)

    kind = field["type"]
    endian = "big" if source == "DB_IMAGE" else "little"
    base = {
        "source": source,
        "type": kind,
        "raw_hex": raw.hex(),
        "valid": True,
        "value": None,
        "diagnostics": [],
    }

    if field.get("inout_pointer"):
        _check_len(raw, 6, "IN_OUT_POINTER")
        base["diagnostics"].append("RAW_INOUT_POINTER_SLOT")
        return base

    if kind in UNINTERPRETED_PARAM_TYPES:
        expected = 6 if kind == "POINTER" else 10 if kind == "ANY" else 2
        _check_len(raw, expected, kind)
        base["diagnostics"].append("RAW_UNINTERPRETED_PARAM")
        return base

    if kind == "BOOL":
        _check_len(raw, 1, kind)
        if raw[0] in (0, 1):
            base["value"] = bool(raw[0])
        else:
            base["valid"] = False
            base["diagnostics"].append("INVALID_VALUE")
        return base

    if kind == "BYTE":
        _check_len(raw, 1, kind)
        base["value"] = raw[0]
        return base

    if kind == "CHAR":
        _check_len(raw, 1, kind)
        base["value"] = raw[0]
        return base

    if kind in ("WORD", "DWORD"):
        _check_len(raw, 2 if kind == "WORD" else 4, kind)
        base["value"] = int.from_bytes(raw, endian, signed=False)
        return base

    if kind in ("INT", "DINT"):
        _check_len(raw, 2 if kind == "INT" else 4, kind)
        base["value"] = int.from_bytes(raw, endian, signed=True)
        return base

    if kind == "REAL":
        _check_len(raw, 4, kind)
        bits = int.from_bytes(raw, endian, signed=False)
        flt, = struct.unpack(">f" if source == "DB_IMAGE" else "<f", raw)
        base["ieee754_bits_hex"] = f"{bits:08x}"
        if math.isnan(flt):
            base["float_class"] = "QNAN" if (bits & 0x00400000) else "SNAN"
            base["value"] = None
            base["diagnostics"].append("NON_FINITE_REAL")
        elif math.isinf(flt):
            base["float_class"] = "NEG_INF" if (bits & 0x80000000) else "POS_INF"
            base["value"] = None
            base["diagnostics"].append("NON_FINITE_REAL")
        else:
            base["float_class"] = "FINITE"
            base["value"] = flt
        return base

    if kind == "STRING":
        declared = field["capacity"]
        if len(raw) < 2:
            raise LayoutError("INVALID_VALUE_LENGTH", (kind, len(raw), 2))
        hdr_cap, used = raw[0], raw[1]
        if hdr_cap != declared:
            base["diagnostics"].append("STRING_HEADER_CAPACITY_DIFF")
        if source == "DB_IMAGE":
            _check_len(raw, declared + 2, kind)
            if used > declared:
                base["valid"] = False
                base["diagnostics"].append("INVALID_VALUE")
                used_hex = None
            else:
                used_hex = raw[2 : 2 + used].hex()
        else:
            if used > declared or len(raw) != 2 + used:
                base["valid"] = False
                base["diagnostics"].append("INVALID_VALUE")
                used_hex = None
            else:
                used_hex = raw[2 : 2 + used].hex()
        base["value"] = {
            "header_capacity": hdr_cap,
            "declared_capacity": declared,
            "used": used,
            "used_hex": used_hex,
        }
        return base

    if kind == "DATE":
        _check_len(raw, 2, kind)
        days = int.from_bytes(raw, endian, signed=False)
        if days > MAX_S7_DATE_DAYS:
            base["valid"] = False
            base["diagnostics"].append("INVALID_VALUE")
            base["value"] = {"days": days, "iso": None}
        else:
            base["value"] = {"days": days, "iso": (DATE_EPOCH + timedelta(days=days)).isoformat()}
        return base

    if kind == "TIME":
        _check_len(raw, 4, kind)
        ms = int.from_bytes(raw, endian, signed=True)
        base["value"] = {"ms": ms}
        return base

    if kind == "TIME_OF_DAY":
        _check_len(raw, 4, kind)
        ms = int.from_bytes(raw, endian, signed=False)
        if ms >= MAX_TOD_MS:
            base["valid"] = False
            base["diagnostics"].append("INVALID_VALUE")
            base["value"] = {"ms": ms, "formatted": None}
        else:
            hh, rem = divmod(ms, 3_600_000)
            mm, rem = divmod(rem, 60_000)
            ss, milli = divmod(rem, 1000)
            base["value"] = {"ms": ms, "formatted": f"{hh:02d}:{mm:02d}:{ss:02d}.{milli:03d}"}
        return base

    if kind == "S5TIME":
        _check_len(raw, 2, kind)
        word = int.from_bytes(raw, endian, signed=False)
        d2, d1, d0 = (word >> 8) & 0xF, (word >> 4) & 0xF, word & 0xF
        if word >= 0x4000 or max(d2, d1, d0) > 9:
            base["valid"] = False
            base["diagnostics"].append("INVALID_BCD")
            base["value"] = None
        else:
            tb = (word >> 12) & 0x3
            bcd = d2 * 100 + d1 * 10 + d0
            base_ms = 10 ** (1 + tb)
            base["value"] = {"ms": bcd * base_ms, "bcd": bcd, "base_ms": base_ms}
        return base

    if kind == "DATE_AND_TIME":
        _check_len(raw, 8, kind)
        hx = raw.hex()
        weekday = raw[7] & 0xF
        if not hx[:15].isdecimal():
            base["valid"] = False
            base["diagnostics"].append("INVALID_BCD")
            base["value"] = {"weekday": weekday}
            return base
        yy = int(hx[0:2])
        mo = int(hx[2:4])
        dd = int(hx[4:6])
        hh = int(hx[6:8])
        mi = int(hx[8:10])
        ss = int(hx[10:12])
        ms = int(hx[12:15])
        max_day = DAYS_IN_MONTH[mo] if 1 <= mo <= 12 else 0
        if mo == 2 and (yy % 4 != 0):
            max_day = 28
        calendar_ok = (
            1 <= mo <= 12
            and 1 <= dd <= max_day
            and hh <= 23
            and mi <= 59
            and ss <= 59
            and 1 <= weekday <= 7
        )
        if not calendar_ok:
            base["valid"] = False
            base["diagnostics"].append("INVALID_VALUE")
        base["value"] = {
            "year_2digit": yy,
            "month": mo,
            "day": dd,
            "hour": hh,
            "minute": mi,
            "second": ss,
            "ms": ms,
            "weekday": weekday,
        }
        return base

    raise LayoutError("UNSUPPORTED_TEMPLATE", kind)


def read_raw_at(field: dict, image: bytes, bit_offset: int) -> bytes:
    """Slice raw bytes (or one bit byte for BOOL) from a DB image at `bit_offset`."""
    if bit_offset < 0:
        raise LayoutError("ADDRESS_OUT_OF_BOUNDS", bit_offset)
    byte_pos, shift = divmod(bit_offset, 8)
    if byte_pos >= len(image):
        raise LayoutError("ADDRESS_OUT_OF_BOUNDS", bit_offset)
    if not field.get("inout_pointer") and field["type"] == "BOOL":
        return bytes([(image[byte_pos] >> shift) & 1])
    bit_size = field["bit_size"]
    if shift != 0 or bit_size % 8 != 0:
        raise LayoutError("MISALIGNED_ADDRESS", bit_offset)
    byte_end = byte_pos + bit_size // 8
    if byte_end > len(image):
        raise LayoutError("ADDRESS_OUT_OF_BOUNDS", bit_offset)
    return image[byte_pos:byte_end]


def read_value_at(field: dict, image: bytes, bit_offset: int) -> dict:
    """Read and decode one DB image field with `source="DB_IMAGE"` provenance."""
    raw = read_raw_at(field, image, bit_offset)
    return decode_value(field, raw, source="DB_IMAGE")
