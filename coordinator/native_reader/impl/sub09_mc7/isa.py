"""Independent, self-contained S7-300/400 MC7 / STL rule-based decoder (SPEC M01-M09).

Implements `research/MC7_09_01/SPEC.md` (`M01`..`M09`) using only the Python
standard library. Zero imports from `research/` and zero embedded proprietary
DLL binary tables: every primary/secondary decoding rule, bitfield breakdown,
`group0 ADDINFO` grammar, `70 0B` inline call-parameter parser, jump resolver,
and typed literal formatter is derived from the S7-300/400 MC7 architecture
verified statically against `PE-ICCAPX` (`alist_regenerate` `0x10069094`,
`FUN_1006831E`, `FUN_10068D8A`, `FUN_10067F30`, `FUN_1007DEF6`, `FUN_100810DA`,
`FUN_100837D4`, `FUN_1006F190`, `FUN_1007218E`, `FUN_10072A85`, `FUN_1007266F`).

Enforces strict bounds on the `0x60`, `0x68`, and `0x70` secondary prefix
subtables so the 443 out-of-bounds combinations that `PE-ICCAPX` reads past its
`.data` tables fail closed with `UNSUPPORTED_MC7_OPCODE`.
"""

from __future__ import annotations

from datetime import date, timedelta
import math
from struct import pack, unpack, unpack_from

# Canonical internal opcode -> (IEC/English mnemonic, SIMATIC/German mnemonic).
# 153 operations total; 35 differ between IEC and SIMATIC (PE-ICCAPX FUN_100837D4).
OP_MNEMONICS: dict[int, tuple[str, str]] = {
    0x01: ("A", "U"), 0x02: ("AN", "UN"), 0x03: ("O", "O"), 0x04: ("ON", "ON"),
    0x05: ("X", "X"), 0x06: ("XN", "XN"), 0x07: ("S", "S"), 0x08: ("R", "R"),
    0x09: ("=", "="), 0x0B: ("FP", "FP"), 0x0C: ("FN", "FN"),
    0x10: ("L", "L"), 0x11: ("T", "T"),
    0x12: ("LAR1", "LAR1"), 0x13: ("LAR2", "LAR2"), 0x14: ("TAR1", "TAR1"), 0x15: ("TAR2", "TAR2"),
    0x27: ("SE", "SV"), 0x29: ("FR", "FR"), 0x2A: ("LC", "LC"), 0x2B: ("SF", "SA"),
    0x2C: ("SS", "SS"), 0x2D: ("SD", "SE"), 0x2E: ("SP", "SI"),
    0x3B: ("CD", "ZR"), 0x3C: ("CU", "ZV"),
    0x40: ("UC", "UC"), 0x41: ("CC", "CC"), 0x50: ("OPN", "AUF"),
    0x67: ("I", "I"), 0x68: ("R", "R"), 0x69: ("D", "D"),
    0x70: ("JU", "SPA"), 0x71: ("JC", "SPB"), 0x72: ("JO", "SPO"), 0x73: ("JZ", "SPZ"),
    0x74: ("JP", "SPP"), 0x75: ("JM", "SPM"), 0x76: ("JN", "SPN"), 0x77: ("JCN", "SPBN"),
    0x78: ("JCB", "SPBB"), 0x79: ("JNB", "SPBNB"), 0x7A: ("JBI", "SPBI"), 0x7B: ("JNBI", "SPBIN"),
    0x7C: ("JOS", "SPS"), 0x7D: ("JUO", "SPU"), 0x7E: ("JMZ", "SPMZ"), 0x7F: ("JPZ", "SPPZ"),
    0x80: ("LOOP", "LOOP"), 0x81: ("JL", "SPL"), 0x82: ("B", "B"), 0x83: ("+", "+"),
    0x86: ("SLD", "SLD"), 0x87: ("SLW", "SLW"), 0x88: ("SRD", "SRD"), 0x89: ("SRW", "SRW"),
    0x8A: ("SSD", "SSD"), 0x8B: ("SSI", "SSI"), 0x8C: ("RLD", "RLD"), 0x8D: ("RRD", "RRD"),
    0x8E: ("BLD", "BLD"), 0x8F: ("+AR1", "+AR1"), 0x90: ("+AR2", "+AR2"),
    0x91: ("INC", "INC"), 0x92: ("DEC", "DEC"),
    0x93: ("AW", "UW"), 0x94: ("OW", "OW"), 0x95: ("XOW", "XOW"),
    0x96: ("AD", "UD"), 0x97: ("OD", "OD"), 0x98: ("XOD", "XOD"),
    0x99: ("A(", "U("), 0x9A: ("AN(", "UN("), 0x9B: ("O(", "O("),
    0xA5: ("ON(", "ON("), 0xA8: ("X(", "X("), 0xA9: ("XN(", "XN("),
    0xB0: ("INVI", "INVI"), 0xB1: ("NEGI", "NEGI"), 0xB2: ("INVD", "INVD"), 0xB3: ("NEGD", "NEGD"),
    0xB4: ("NEGR", "NEGR"), 0xB5: ("ABS", "ABS"), 0xB6: ("SQRT", "SQRT"), 0xB7: ("SQR", "SQR"),
    0xB8: ("LN", "LN"), 0xB9: ("EXP", "EXP"), 0xBA: ("SIN", "SIN"), 0xBB: ("ASIN", "ASIN"),
    0xBC: ("COS", "COS"), 0xBD: ("ACOS", "ACOS"), 0xBE: ("TAN", "TAN"), 0xBF: ("ATAN", "ATAN"),
    0xC0: ("RLDA", "RLDA"), 0xC1: ("RRDA", "RRDA"), 0xC2: ("BTI", "BTI"), 0xC3: ("ITB", "ITB"),
    0xC4: ("BTD", "BTD"), 0xC5: ("DTB", "DTB"), 0xC6: ("DTR", "DTR"), 0xC7: ("RTD", "RTD"),
    0xC8: ("RND", "RND"), 0xC9: ("RND-", "RND-"), 0xCA: ("RND+", "RND+"), 0xCB: ("TRUNC", "TRUNC"),
    0xCC: ("ITD", "ITD"), 0xCD: ("CAW", "TAW"), 0xCE: ("CAD", "TAD"),
    0xCF: ("TAR1", "TAR1"), 0xD0: ("TAR2", "TAR2"), 0xD1: ("L", "L"),
    0xD2: ("+I", "+I"), 0xD3: ("-I", "-I"), 0xD4: ("*I", "*I"), 0xD5: ("/I", "/I"),
    0xD6: ("+D", "+D"), 0xD7: ("-D", "-D"), 0xD8: ("*D", "*D"), 0xD9: ("/D", "/D"), 0xDA: ("MOD", "MOD"),
    0xDB: ("L", "L"), 0xDC: ("L", "L"), 0xDD: ("L", "L"), 0xDE: ("L", "L"),
    0xDF: ("+R", "+R"), 0xE0: ("-R", "-R"), 0xE1: ("*R", "*R"), 0xE2: ("/R", "/R"),
    0xE3: ("TAK", "TAK"), 0xE4: ("LEAVE", "LEAVE"), 0xE5: ("PUSH", "PUSH"), 0xE6: ("POP", "POP"),
    0xE7: ("SET", "SET"), 0xE8: ("NOT", "NOT"), 0xE9: ("CLR", "CLR"), 0xEA: ("BEC", "BEB"),
    0xEB: (")", ")"), 0xEC: ("T", "T"), 0xED: ("SAVE", "SAVE"), 0xEE: ("BE", "BE"),
    0xEF: ("NOP", "NOP"), 0xF0: ("NOP", "NOP"),
    0xF1: ("MCR(", "MCR("), 0xF2: (")MCR", ")MCR"), 0xF3: ("MCRA", "MCRA"), 0xF4: ("MCRD", "MCRD"),
    0xF5: ("ENT", "ENT"), 0xF6: ("LAR1", "LAR1"), 0xF7: ("LAR1", "LAR1"),
    0xF8: ("LAR2", "LAR2"), 0xF9: ("TAR1", "TAR1"), 0xFA: ("CAR", "TAR"), 0xFB: ("CDB", "TDB"),
}

AREA_EN = {
    0: "", 1: "P", 2: "I", 3: "Q", 4: "M", 5: "DB", 6: "DI", 7: "L", 8: "T", 9: "C",
    10: "", 11: "", 12: "FC", 13: "FB", 14: "SFC", 15: "SFB", 16: "LABEL",
    17: "OS", 18: "OV", 19: ">", 21: "<", 22: "UO", 23: "<>", 25: "==", 27: ">=", 29: "<=", 31: "BR",
}
AREA_DE = {**AREA_EN, 2: "E", 3: "A", 9: "Z", 31: "BIE"}
WIDTH_STR = {0: "", 1: "", 2: "B", 3: "W", 4: "D", 5: "", 6: "P#", 7: "P#"}
MODE_STR = {
    4: "AR1,", 5: "AR2,", 6: "AR1,", 7: "AR2,",
    8: "MD", 9: "DBD", 10: "DID", 11: "LD",
    12: "MW", 13: "DBW", 14: "DIW", 15: "LW",
}
JUMP_OPS = frozenset(range(0x70, 0x82)) | {0xFF}

PREFIX_STATES: dict[int, int] = {
    0x00: 2, 0x01: 3, 0x05: 4, 0x09: 5, 0x21: 6, 0x31: 7, 0x39: 8, 0x41: 9,
    0x49: 10, 0x51: 11, 0x58: 12, 0x59: 13, 0x60: 14, 0x68: 15, 0x70: 16, 0x79: 17,
    0x7E: 18, 0xBA: 19, 0xBB: 20, 0xBE: 21, 0xBF: 22, 0xFB: 23, 0xFE: 24, 0xFF: 25,
}

# Primary single-byte direct instructions in 0x00..0x7F (SPEC M03).
# Value: (op, hi16_descriptor) matching PE-ICCAPX FUN_1006831E bitfield layout.
_PRIMARY_LO: dict[int, tuple[int, int]] = {
    0x02: (0x10, 0x0148), 0x04: (0x29, 0x0148), 0x0A: (0x10, 0x0154), 0x0B: (0x11, 0x0154),
    0x0C: (0x2A, 0x0148), 0x0D: (0x72, 0x014A), 0x10: (0x8E, 0x014A), 0x11: (0x91, 0x014A),
    0x12: (0x10, 0x0164), 0x13: (0x11, 0x0164), 0x14: (0x2B, 0x0148), 0x15: (0x74, 0x014A),
    0x19: (0x92, 0x014A), 0x1A: (0x10, 0x0174), 0x1B: (0x11, 0x0174), 0x1C: (0x27, 0x0148),
    0x1D: (0x41, 0x014C), 0x20: (0x50, 0xA140), 0x22: (0x10, 0x4146), 0x23: (0x11, 0x4146),
    0x24: (0x2D, 0x0148), 0x25: (0x75, 0x014A), 0x28: (0x10, 0x014A), 0x29: (0x86, 0x014A),
    0x2A: (0x10, 0x8146), 0x2B: (0x11, 0x8146), 0x2C: (0x2C, 0x0148), 0x2D: (0x70, 0x014A),
    0x30: (0x10, 0x018A), 0x32: (0x10, 0x0165), 0x33: (0x11, 0x0165), 0x34: (0x2E, 0x0148),
    0x35: (0x76, 0x014A), 0x38: (0x10, 0x01CA), 0x3A: (0x10, 0x0175), 0x3B: (0x11, 0x0175),
    0x3C: (0x08, 0x0148), 0x3D: (0x40, 0x014C), 0x42: (0x10, 0x0149), 0x44: (0x29, 0x0149),
    0x45: (0x73, 0x014A), 0x4A: (0x10, 0x0152), 0x4B: (0x11, 0x0152), 0x4C: (0x2A, 0x0149),
    0x4E: (0x82, 0x0164), 0x50: (0x83, 0x014A), 0x52: (0x10, 0x0162), 0x53: (0x11, 0x0162),
    0x54: (0x3B, 0x0149), 0x55: (0x41, 0x014D), 0x5A: (0x10, 0x0172), 0x5B: (0x11, 0x0172),
    0x5C: (0x07, 0x0149), 0x61: (0x87, 0x014A), 0x64: (0x8C, 0x014A), 0x65: (0xEE, 0x0000),
    0x69: (0x89, 0x014A), 0x6C: (0x3C, 0x0149), 0x6E: (0x82, 0x0165), 0x71: (0x8A, 0x014A),
    0x72: (0x10, 0x0151), 0x73: (0x11, 0x0151), 0x74: (0x8D, 0x014A), 0x75: (0x40, 0x014D),
    0x7A: (0x10, 0x0161), 0x7B: (0x11, 0x0161), 0x7C: (0x08, 0x0149),
}

# State 14 (0x60) bounded math/trig/accumulator table (strictly h < 2: 0x00..0x1F).
_PREFIX_60: dict[int, tuple[int, int]] = {
    0x00: (0xD5, 0), 0x01: (0xDA, 0), 0x02: (0xB5, 0), 0x03: (0xE2, 0),
    0x04: (0xD4, 0), 0x05: (0x83, 0x01CA), 0x06: (0xB4, 0), 0x07: (0xE1, 0),
    0x08: (0xF5, 0), 0x09: (0xD7, 0), 0x0A: (0xD8, 0), 0x0B: (0xE0, 0),
    0x0D: (0xD6, 0), 0x0E: (0xD9, 0), 0x0F: (0xDF, 0),
    0x10: (0xBA, 0), 0x11: (0xBC, 0), 0x12: (0xBE, 0), 0x13: (0xB8, 0),
    0x14: (0xB6, 0), 0x18: (0xBB, 0), 0x19: (0xBD, 0), 0x1A: (0xBF, 0),
    0x1B: (0xB9, 0), 0x1C: (0xB7, 0),
}

# State 15 (0x68) bounded accumulator/convert/shift/logic/MCR table (0x00..0x5F).
# Includes 0x37/0x47/0x57 (AD/OD/XOD without immediate) and 0x5C..0x5F (RND/RND-/RND+/TRUNC).
_PREFIX_68: dict[int, tuple[int, int]] = {
    0x02: (0xC7, 0), 0x06: (0xC6, 0), 0x07: (0xB3, 0), 0x08: (0xC3, 0),
    0x0A: (0xC5, 0), 0x0C: (0xC2, 0), 0x0D: (0xB2, 0),
    0x10: (0xC4, 0), 0x12: (0x87, 0), 0x13: (0x86, 0), 0x17: (0x8C, 0),
    0x18: (0xC0, 0), 0x1A: (0xCD, 0), 0x1B: (0xCE, 0), 0x1C: (0xE9, 0), 0x1D: (0xE7, 0),
    0x20: (0xCC, 0), 0x22: (0x89, 0), 0x23: (0x88, 0), 0x24: (0x8B, 0),
    0x25: (0x8A, 0), 0x27: (0x8D, 0), 0x28: (0xC1, 0), 0x2C: (0xED, 0), 0x2D: (0xE8, 0),
    0x30: (0xE5, 0), 0x34: (0x93, 0x018A), 0x36: (0x96, 0x01CA), 0x37: (0x96, 0),
    0x3A: (0xF3, 0), 0x3B: (0xF4, 0), 0x3C: (0xF1, 0), 0x3D: (0xF2, 0),
    0x40: (0xE6, 0), 0x44: (0x94, 0x018A), 0x46: (0x97, 0x01CA), 0x47: (0x97, 0),
    0x50: (0xE4, 0), 0x54: (0x95, 0x018A), 0x56: (0x98, 0x01CA), 0x57: (0x98, 0),
    0x5C: (0xC8, 0), 0x5D: (0xC9, 0), 0x5E: (0xCA, 0), 0x5F: (0xCB, 0),
}
# Stride-14 canonical encodings in 0x68 (0x0E=BTD, 0x1E=ITD, 0x2E=PUSH, 0x3E=POP, 0x4E=LEAVE).
_PREFIX_68_CANON_EXT: dict[int, tuple[int, int]] = {
    0x0E: (0xC4, 0), 0x1E: (0xCC, 0), 0x2E: (0xE5, 0), 0x3E: (0xE6, 0), 0x4E: (0xE4, 0),
}

# State 16 (0x70) bounded table: strictly h == 0, l in {2..9, 0xB}.
_PREFIX_70: dict[int, tuple[int, int]] = {
    0x02: (0xE3, 0), 0x03: (0xC9, 0), 0x04: (0xCA, 0), 0x05: (0xCB, 0),
    0x06: (0xD1, 0), 0x07: (0xEC, 0), 0x08: (0x80, 0x018A), 0x09: (0x81, 0x018A),
    0x0B: (0x70, 0x018A),
}

# State 24 (0xFE) base table indexed by low nibble l (0..15).
_PREFIX_FE_LO: tuple[tuple[int, int], ...] = (
    (0x00, 0), (0xF7, 0), (0x8F, 0x018A), (0x12, 0x01CA),
    (0xF6, 0), (0xCF, 0), (0x8F, 0), (0x14, 0),
    (0xFA, 0), (0xF9, 0), (0x90, 0x018A), (0x13, 0x01CA),
    (0xF8, 0), (0xD0, 0), (0x90, 0), (0x15, 0),
)

# State 25 (0xFF) conditional 16-bit jump opcodes indexed by high nibble h (0..15).
_PREFIX_FF_JMPS: tuple[int, ...] = (
    0x7C, 0x72, 0x74, 0x00, 0x75, 0x7D, 0x76, 0x7B,
    0x73, 0x79, 0x7F, 0x77, 0x7E, 0x78, 0x7A, 0x71,
)
_PREFIX_FF_PAREN = {1: 0x9A, 3: 0xA5, 4: 0xA8, 5: 0xA9}

# Memory-indirect mode offsets for states 11/12/13/19/20/22.
_IND_MODE_BASE = (0, 0, 0, 0x0700, 0x0800, 0x0900, 0x0A00, 0)

# State 22 (0xBF) indirect timer/counter rows.
_BF_BIT_OPS = (0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x10, 0x00)
_BF_TIMER_OPS = (0x29, 0x2A, 0x2B, 0x27, 0x2D, 0x2C, 0x2E, 0x08)
_BF_COUNTER_OPS = (0x29, 0x2A, 0x3B, 0x07, 0x00, 0x3C, 0x00, 0x08)

# State 23 (0xFB) structured families.
_FB_BIT_OPS = (0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x10, 0x00)
_FB_WRITE_OPS = (0x07, 0x08, 0x09, 0x00, 0x0B, 0x0C, 0x00, 0x00)
_FB_LT_OPS = (0x03, 0x10, 0x10, 0x10, 0x00, 0x11, 0x11, 0x11)
_FB_BLK_OPS = (0x40, 0x41, 0x40, 0x41, 0x40, 0x00, 0x40, 0x00)
_FB_BLK_HI_OPS = (0x50, 0x50, 0x00, 0x00, 0xDB, 0xDC, 0x00, 0x00)
_FB_BLK_HI_OPS_46 = (0x50, 0x50, 0x00, 0x00, 0xDD, 0xDE, 0x00, 0x00)


class MC7Error(ValueError):
    """Structured fail-closed error for Subsystem 09 MC7 / ADDINFO decoding (SPEC M09)."""

    def __init__(self, code: str, detail=None):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail is not None else code)


def decode_primary_rule(b0: int) -> tuple[bool, int, int]:
    """Decode primary MC7 byte -> `(is_prefix, op_or_state, hi16)`."""
    if b0 in PREFIX_STATES:
        return True, PREFIX_STATES[b0], 0
    if b0 < 0x80:
        entry = _PRIMARY_LO.get(b0)
        if entry is None:
            return False, 0, 0
        return False, entry[0], entry[1]
    if 0x80 <= b0 <= 0xB7:
        op = (0x01, 0x03, 0x07, 0x09, 0x02, 0x04, 0x08)[(b0 - 0x80) >> 3]
        return False, op, 0x0144
    if 0xC0 <= b0 <= 0xF7:
        op = (0x01, 0x03, 0x07, 0x09, 0x02, 0x04, 0x08)[(b0 - 0xC0) >> 3]
        return False, op, 0x0142
    special_hi = {
        0xB8: (0x01, 0x0149), 0xB9: (0x03, 0x0149), 0xBC: (0x02, 0x0149), 0xBD: (0x04, 0x0149),
        0xF8: (0x01, 0x0148), 0xF9: (0x03, 0x0148), 0xFA: (0x71, 0x014A),
        0xFC: (0x02, 0x0148), 0xFD: (0x04, 0x0148),
    }
    entry = special_hi.get(b0)
    if entry is None:
        return False, 0, 0
    return False, entry[0], entry[1]


def _decode_fb_rule(b1: int) -> tuple[int, int]:
    """Decode state 23 (0xFB) secondary byte -> `(op, hi16)`."""
    h, l = b1 >> 4, b1 & 0x0F
    lo3 = l & 7
    hi_bit = l >> 3
    if b1 == 0x00:
        return 0x03, 0x0000
    if b1 == 0x7C:
        return 0xFB, 0x0000
    if h == 0:
        op = _FB_LT_OPS[lo3]
        if not op:
            return 0, 0
        base = 0x048B if hi_bit == 0 else 0x058B
        if op in (0x10, 0x11):
            base += ((l & 3) * 0x10)
        return op, base
    if h == 1:
        op = _FB_BIT_OPS[lo3]
        return (op, 0x048B if hi_bit == 0 else 0x058B) if op else (0, 0)
    if h == 2:
        op = _FB_WRITE_OPS[lo3]
        return (op, 0x048B if hi_bit == 0 else 0x058B) if op else (0, 0)
    if h in (3, 4, 5, 6, 7, 0xD):
        mode_nibble = {3: 0x0C, 4: 0x0D, 5: 0x0E, 6: 0x0F, 7: 0x01, 0xD: 0x02}[h]
        if hi_bit == 0:
            op = _FB_BLK_OPS[lo3]
            if not op:
                return 0, 0
            area = 0x0C + (lo3 >> 1)
            return op, (mode_nibble << 8) | 0x80 | area
        op = (
            _FB_BLK_HI_OPS
            if h in (3, 0xD)
            else (_FB_BLK_HI_OPS_46 if h in (4, 5, 6) else (0x50, 0x50, 0, 0, 0xFB, 0, 0, 0))
        )[lo3]
        if not op:
            return 0, 0
        if 0xDA < op < 0xFC:
            return op, 0
        return op, ((0xA000 if (l & 1) == 0 else 0xC000) | (mode_nibble << 8) | 0x80)
    if h == 8:
        if hi_bit:
            return 0, 0
        op = _FB_BIT_OPS[lo3]
        return (op, 0x038B) if op else (0, 0)
    if h == 9:
        if hi_bit:
            return 0, 0
        op = _FB_WRITE_OPS[lo3]
        return (op, 0x038B) if op else (0, 0)
    if h in (0xA, 0xB, 0xE, 0xF):
        is_counter = h in (0xB, 0xF)
        mode_nibble = 2 if h in (0xA, 0xB) else 1
        area = 9 if is_counter else 8
        op = _FB_BIT_OPS[lo3] if hi_bit == 0 else (_BF_COUNTER_OPS if is_counter else _BF_TIMER_OPS)[lo3]
        return (op, (mode_nibble << 8) | 0x80 | area) if op else (0, 0)
    if h == 0xC:
        op = _FB_LT_OPS[lo3]
        if not op:
            return 0, 0
        if hi_bit == 0:
            t = 0x038B + (((l & 3) * 0x10) if op in (0x10, 0x11) else 0)
            return op, t
        if op == 0x10:
            return op, ((l - 10) * 0x100 + 0x028A) & 0xFFFF
        return op, 0x028A
    return 0, 0


def decode_secondary_rule(state: int, b1: int) -> tuple[int, int]:
    """Decode secondary byte for prefix states `2..25` -> `(op, hi16)`."""
    if state == 23:
        return _decode_fb_rule(b1)
    h, l = b1 >> 4, b1 & 0x0F
    quad = (h >> 3) + ((l >> 2) & 2)

    if state in (2, 3, 4, 5, 9, 10):
        rows = {
            2: (0x01, 0x02, 0xEF, 0x00), 3: (0x03, 0x04, 0xB0, 0x00),
            4: (0x05, 0x06, 0xEA, 0x00), 5: (0x07, 0x08, 0xB1, 0x00),
            9: (0x09, 0x00, 0x93, 0x00), 10: (0x0B, 0x0C, 0x94, 0x00),
        }[state]
        if h == 0:
            return rows[2], 0
        return rows[quad], (h & 7) + 0x0181

    if state in (6, 7, 8):
        if (l >> 2) & 2:
            return 0, 0
        op = {6: 0x67, 7: 0x68, 8: 0x69}[state]
        return op, ((h + 1) * 0x1000) & 0xFFFF

    if state in (11, 12, 13, 19, 20):
        if h == 0:
            op = {11: 0x95, 12: 0x83, 13: 0xD3, 19: 0x99, 20: 0x9B}[state]
            return op, (0x018A if op == 0x83 else 0)
        rows = {
            11: (0x01, 0x02, 0x03, 0x04), 12: (0x05, 0x06, 0x07, 0x08),
            13: (0x09, 0x00, 0x0B, 0x0C), 19: (0x10, 0x11, 0x00, 0x00),
            20: (0x10, 0x11, 0x10, 0x11),
        }[state]
        op = rows[quad]
        t = ((l & 7) + 0x0181 + _IND_MODE_BASE[h & 7]) & 0xFFFF
        if state == 19:
            t = (t + 0x10) & 0xFFFF
        elif state == 20:
            t = (t + 0x20 + (l >> 3) * 0x10) & 0xFFFF
        return op, t

    if state == 14:
        return _PREFIX_60.get(b1, (0, 0))

    if state == 15:
        if l == 1:
            return 0xA2, h
        if b1 in _PREFIX_68:
            return _PREFIX_68[b1]
        return _PREFIX_68_CANON_EXT.get(b1, (0, 0))

    if state == 16:
        if h != 0:
            return 0, 0
        return _PREFIX_70.get(b1, (0, 0))

    if state == 17:
        if h == 0:
            return 0xD2, 0
        op = ((0x01 if (h >> 3) == 0 else 0x07) + (l & 7)) & 0xFF
        t = ((h & 7) + 0x0681 + (l >> 3) * 0x0100) & 0xFFFF
        return op, t

    if state == 18:
        op = 0x10 if (l & 4) == 0 else 0x11
        return op, (h + 0x0181 + (l & 3) * 0x10) & 0xFFFF

    if state == 21:
        op = 0x10 if (l & 4) == 0 else 0x11
        return op, (h + (l & 3) * 0x10 + 0x0681 + (l >> 3) * 0x0100) & 0xFFFF

    if state == 22:
        if h == 0:
            return 0xEB, 0
        lo3 = l & 7
        if (l & 8) == 0:
            op = _BF_BIT_OPS[lo3]
        elif (h & 8) == 0:
            op = _BF_TIMER_OPS[lo3]
        else:
            op = _BF_COUNTER_OPS[lo3]
        t = (_IND_MODE_BASE[h & 7] + 0x0588 + (h >> 3)) & 0xFFFF
        return op, t

    if state == 24:
        op, t = _PREFIX_FE_LO[l]
        if ((h + 1) >> 2) == 1:
            t = (h + 0x01B1) & 0xFFFF
        elif h > 11:
            op = 0x9F
            t = ((h & 3) * 0x10 + l) & 0xFFFF
        return op, t

    if state == 25:
        if (l >> 3) == 0:
            if h == 15:
                return _PREFIX_FF_PAREN.get(l, 0), 0
            return l + 1, ((h + 1) * 0x1000) & 0xFFFF
        if l == 15:
            return 0xF0, 0
        return _PREFIX_FF_JMPS[h], 0x018A

    raise MC7Error("UNSUPPORTED_PREFIX_STATE", state)


def decode_instruction(code: bytes, pos: int, base: int = 0) -> tuple[dict, int]:
    """Decode one MC7 instruction at `pos` relative to network start `base` (SPEC M03-M05)."""
    n = len(code)
    if pos >= n:
        raise MC7Error("TRUNCATED_MC7_INSTRUCTION", pos)
    start = pos
    b0 = code[pos]
    pos += 1
    is_pfx, op_or_state, hi16 = decode_primary_rule(b0)
    b_last = b0
    b1 = None
    if is_pfx:
        if pos >= n:
            raise MC7Error("TRUNCATED_MC7_PREFIX", start)
        b1 = code[pos]
        b_last = b1
        pos += 1
        op, hi16 = decode_secondary_rule(op_or_state, b1)
    else:
        op = op_or_state

    if op == 0:
        raise MC7Error("UNSUPPORTED_MC7_OPCODE", code[start : min(n, start + 4)].hex())

    enc_code = (hi16 >> 6) & 3
    mode = (hi16 >> 8) & 0x0F
    hi_nib = (hi16 >> 12) & 0x0F
    area = ((hi16 & 0x0F) + hi_nib + (0x10 if hi_nib != 0 else 0)) & 0x1F

    if area == 10:
        if op in JUMP_OPS:
            area = 0x10
            width = 0
        elif mode == 2:
            width = 3
        elif mode == 3:
            width = 4
        else:
            width = enc_code + 1
    elif 0x40 <= op <= 0x50:
        width = 5
        if area == 0x1A:
            area = 5
        elif area == 0x1C:
            area = 6
    else:
        width = 0 if area in (8, 9) else (((hi16 >> 4) & 3) + 1)

    mod_byte = None
    mod_nibble = 0
    if ((pos - base) % 2 != 0) and enc_code != 1:
        if pos >= n:
            raise MC7Error("TRUNCATED_MC7_MODIFIER", start)
        mod_byte = code[pos]
        mod_nibble = mod_byte & 0x0F
        pos += 1

    val_lo = 0
    val_hi = 0
    if 0 < op < 0x0D and mode == 1:
        val_hi = (b_last & 7) if (hi16 & 0x0F) < 8 else 0xFFFF

    if enc_code == 0:
        if op in (0x9F, 0xA2) and val_hi != 0xFFFF:
            op -= 0x17
            area = 10
            mode = 1
            width = 2
            val_lo = hi16
            val_hi = 0
        else:
            width = 0
    elif enc_code == 1:
        if pos + 1 > n:
            raise MC7Error("TRUNCATED_MC7_OPERAND", start)
        bv = code[pos]
        pos += 1
        if (hi16 & 0x0F) == 2:
            if bv & 0x80:
                area = (area + 1) & 0x1F
            val_lo = bv & 0x7F
        else:
            val_lo = bv
    elif enc_code == 2:
        if pos + 2 > n:
            raise MC7Error("TRUNCATED_MC7_OPERAND", start)
        val_lo = unpack_from(">H", code, pos)[0]
        pos += 2
    elif enc_code == 3:
        if pos + 4 > n:
            raise MC7Error("TRUNCATED_MC7_OPERAND", start)
        val_hi, val_lo = unpack_from(">HH", code, pos)
        pos += 4
        width = 4

    if op not in OP_MNEMONICS:
        raise MC7Error("UNSUPPORTED_MC7_OPCODE", f"op=0x{op:02X}@{start}:{code[start:pos].hex()}")

    call_params: list[int] | None = None
    if (
        op in (0x40, 0x41)
        and area in (0x0C, 0x0E)
        and pos + 2 <= n
        and code[pos] == 0x70
        and code[pos + 1] == 0x0B
    ):
        if pos + 4 > n:
            raise MC7Error("TRUNCATED_CALL_PARAM_HEADER", pos)
        wlen = unpack_from(">H", code, pos + 2)[0]
        if wlen < 2 or (wlen - 2) % 2 != 0:
            raise MC7Error("CORRUPT_CALL_PARAM_LENGTH", f"wlen={wlen}@{pos}")
        pcnt = (wlen - 2) // 2
        end_call = pos + 4 + pcnt * 4
        if end_call > n:
            raise MC7Error("TRUNCATED_CALL_PARAMS", f"count={pcnt}@{pos}")
        call_params = [unpack_from(">I", code, pos + 4 + i * 4)[0] for i in range(pcnt)]
        pos = end_call

    en_base, de_base = OP_MNEMONICS[op]
    if op in (0x67, 0x68, 0x69):
        mnem_en = AREA_EN.get(area, "") + en_base
        mnem_de = AREA_DE.get(area, "") + de_base
    elif op == 0xEE:
        mnem_en = "BE" if mod_nibble == 0 else "BEU"
        mnem_de = "BE" if mod_nibble == 0 else "BEA"
    else:
        mnem_en = en_base
        mnem_de = de_base

    return {
        "offset": start,
        "length": pos - start,
        "raw_hex": code[start:pos].hex(),
        "b0": b0,
        "b1": b1,
        "op": op,
        "mnemonic_en": mnem_en,
        "mnemonic_de": mnem_de,
        "area": area,
        "width": width,
        "mode": mode,
        "enc_code": enc_code,
        "mod_byte": mod_byte,
        "mod_nibble": mod_nibble,
        "val_lo": val_lo,
        "val_hi": val_hi,
        "call_params": call_params,
    }, pos


def parse_group0_addinfo(addinfo: bytes) -> dict:
    """Parse `group0 ADDINFO` (network lengths + jump word offsets + HWM tail, SPEC M02)."""
    if not addinfo:
        return {
            "empty": True,
            "networks": [],
            "jump_words": [],
            "tail_len": 0,
            "tail_hex": "",
        }
    if len(addinfo) < 4:
        raise MC7Error("CORRUPT_GROUP0_ADDINFO", f"len={len(addinfo)}")
    n_nets = unpack_from("<H", addinfo, 0)[0]
    p_jmp = 2 + n_nets * 2
    if p_jmp + 2 > len(addinfo):
        raise MC7Error("CORRUPT_GROUP0_ADDINFO", f"truncated networks: n={n_nets}, len={len(addinfo)}")
    networks = list(unpack_from(f"<{n_nets}H", addinfo, 2))
    n_jmps = unpack_from("<H", addinfo, p_jmp)[0]
    end_pos = p_jmp + 2 + n_jmps * 2
    if end_pos > len(addinfo):
        raise MC7Error("CORRUPT_GROUP0_ADDINFO", f"truncated jumps: n={n_jmps}, len={len(addinfo)}")
    jump_words = list(unpack_from(f"<{n_jmps}H", addinfo, p_jmp + 2))
    tail = addinfo[end_pos:]
    return {
        "empty": False,
        "networks": networks,
        "jump_words": jump_words,
        "tail_len": len(tail),
        "tail_hex": tail.hex(),
    }


def resolve_jumps(mc5: bytes, net_lens: list[int], jump_words: list[int]) -> list[dict]:
    """Resolve jump word offsets with special `0x0970` `JL` formula and `M%03x` labels (SPEC M06)."""
    net_starts: list[int] = []
    cur = 0
    for nl in net_lens:
        net_starts.append(cur)
        cur += nl
    code_end = cur

    def locate_net(byte_off: int) -> tuple[int, int]:
        for idx, (st, nl) in enumerate(zip(net_starts, net_lens), 1):
            if byte_off < st + nl:
                return idx, byte_off - st
        if byte_off == code_end:
            return len(net_lens), byte_off - (net_starts[-1] if net_starts else 0)
        raise MC7Error("JUMP_TARGET_OUT_OF_RANGE", f"byte_off={byte_off} end={code_end}")

    labels_by_target: dict[int, str] = {}
    next_label = 1
    resolved: list[dict] = []
    for w in jump_words:
        joff = w * 2
        if joff + 4 > len(mc5):
            raise MC7Error("JUMP_SOURCE_OUT_OF_RANGE", f"word={w} len={len(mc5)}")
        op_word = unpack_from("<H", mc5, joff)[0]
        if op_word == 0x0970:
            raw_disp = unpack_from(">H", mc5, joff + 2)[0]
            tgt_word = w + raw_disp * 2 + 2
            is_jl = True
        else:
            raw_disp = unpack_from(">h", mc5, joff + 2)[0]
            tgt_word = w + raw_disp
            is_jl = False
        tgt_byte = tgt_word * 2
        if tgt_byte < 0 or tgt_byte > len(mc5):
            raise MC7Error("JUMP_TARGET_OUT_OF_RANGE", f"src={joff} tgt={tgt_byte} len={len(mc5)}")
        if tgt_byte not in labels_by_target:
            labels_by_target[tgt_byte] = f"M{next_label:03x}"
            next_label += 1
        src_net, src_rel = locate_net(joff) if net_lens else (1, joff)
        dst_net, dst_rel = locate_net(tgt_byte) if net_lens else (1, tgt_byte)
        resolved.append({
            "src_byte": joff,
            "src_net": src_net,
            "src_rel": src_rel,
            "is_jl": is_jl,
            "raw_disp": raw_disp,
            "target_byte": tgt_byte,
            "target_net": dst_net,
            "target_rel": dst_rel,
            "auto_label": labels_by_target[tgt_byte],
        })
    return resolved


def decode_block(mc5: bytes, addinfo: bytes) -> dict:
    """Decode complete executable block `MC5CODE` + `group0 ADDINFO` with strict invariants."""
    ai = parse_group0_addinfo(addinfo)
    if ai["empty"]:
        nets = [len(mc5)] if mc5 else []
        trailing_be = False
        body_end = len(mc5)
    else:
        nets = ai["networks"]
        net_sum = sum(nets)
        if net_sum > len(mc5):
            raise MC7Error("NETWORK_SUM_EXCEEDS_MC5", f"sum={net_sum} mc5={len(mc5)}")
        rem = len(mc5) - net_sum
        if rem == 0:
            trailing_be = False
            body_end = net_sum
        elif rem >= 2 and mc5[net_sum : net_sum + 2] == b"\x65\x00":
            trailing_be = True
            body_end = net_sum
        else:
            raise MC7Error("UNEXPECTED_MC5_TAIL", f"rem={rem} tail={mc5[net_sum:net_sum+4].hex()}")

    jumps = resolve_jumps(mc5, nets, ai["jump_words"])
    jmp_by_src = {j["src_byte"]: j for j in jumps}
    lbl_by_tgt = {j["target_byte"]: j["auto_label"] for j in jumps}

    decoded_nets: list[list[dict]] = []
    all_offsets: set[int] = set()
    code_jump_words: set[int] = set()
    cur = 0
    for nl in nets:
        end = cur + nl
        arr: list[dict] = []
        p = cur
        while p < end:
            ins, p = decode_instruction(mc5, p, cur)
            all_offsets.add(ins["offset"])
            if ins["op"] in JUMP_OPS:
                code_jump_words.add(ins["offset"] // 2)
                if ins["offset"] in jmp_by_src:
                    ins["jump"] = jmp_by_src[ins["offset"]]
            if ins["offset"] in lbl_by_tgt:
                ins["auto_label"] = lbl_by_tgt[ins["offset"]]
            arr.append(ins)
        if p != end:
            raise MC7Error("NETWORK_BOUNDARY_MISALIGNED", f"expected={end} actual={p}")
        decoded_nets.append(arr)
        cur = end

    if trailing_be:
        ins_be, _p_end = decode_instruction(mc5, body_end, body_end)
        all_offsets.add(ins_be["offset"])
        if ins_be["op"] != 0xEE:
            raise MC7Error("UNEXPECTED_MC5_TAIL", ins_be["raw_hex"])

    valid_targets = all_offsets | {body_end, len(mc5)}
    for j in jumps:
        if j["src_byte"] not in all_offsets:
            raise MC7Error("JUMP_SOURCE_MISALIGNED", j["src_byte"])
        if j["target_byte"] not in valid_targets:
            raise MC7Error("JUMP_TARGET_MISALIGNED", j["target_byte"])

    return {
        "mc5_len": len(mc5),
        "body_len": body_end,
        "trailing_be": trailing_be,
        "addinfo": ai,
        "networks": decoded_nets,
        "jumps": jumps,
        "jump_bijection_ok": code_jump_words == set(ai["jump_words"]),
    }


def format_date(days: int) -> str:
    """Format `DATE` (`1990-01-01 + u16 days`, incl. 2100 non-leap rule, SPEC M08)."""
    if not 0 <= days <= 0xFFFF:
        raise MC7Error("INVALID_DATE_VALUE", days)
    d = date(1990, 1, 1) + timedelta(days=days)
    return f"D#{d.year}-{d.month}-{d.day}"


def format_s5time(word: int) -> tuple[str, bool]:
    """Format strict BCD `S5TIME`; return `(raw_hex_word, False)` on invalid BCD (SPEC M08)."""
    tb = (word >> 12) & 0xF
    n2, n1, n0 = (word >> 8) & 0xF, (word >> 4) & 0xF, word & 0xF
    if tb > 3 or n2 > 9 or n1 > 9 or n0 > 9:
        return f"W#16#{word:04X}", False
    av = (n2 * 100 + n1 * 10 + n0) * (10 ** (1 + tb))
    ms = av % 1000
    s = (av // 1000) % 60
    m = (av // 60000) % 60
    h = (av // 3600000) % 24
    parts = []
    if h:
        parts.append(f"{h}H")
    if m:
        parts.append(f"{m}M")
    if s:
        parts.append(f"{s}S")
    if ms or not parts:
        parts.append(f"{ms}MS")
    return "S5T#" + "".join(parts), True


def format_time(val32: int) -> str:
    """Format signed 32-bit millisecond `TIME` literal (SPEC M08)."""
    s32 = unpack(">i", pack(">I", val32 & 0xFFFFFFFF))[0]
    neg = s32 < 0
    av = -s32 if neg else s32
    ms = av % 1000
    s = (av // 1000) % 60
    m = (av // 60000) % 60
    h = (av // 3600000) % 24
    days = av // 86400000
    parts = []
    if days:
        parts.append(f"{days}D")
    if h:
        parts.append(f"{h}H")
    if m:
        parts.append(f"{m}M")
    if s:
        parts.append(f"{s}S")
    if ms or not parts:
        parts.append(f"{ms}MS")
    return ("T#-" if neg else "T#") + "".join(parts)


def format_tod(val32: int) -> str:
    """Format unsigned 32-bit millisecond `TIME_OF_DAY` literal (SPEC M08)."""
    av = val32 & 0xFFFFFFFF
    ms = av % 1000
    s = (av // 1000) % 60
    m = (av // 60000) % 60
    h = (av // 3600000) % 24
    return f"TOD#{h}:{m}:{s}.{ms:03d}"


def format_char_bytes(raw: bytes) -> str:
    """Format `CHAR` literal with STEP 7 `$`-escaping inside single quotes (SPEC M08)."""
    esc = []
    for b in raw:
        if b == 9:
            esc.append("$T")
        elif b == 10:
            esc.append("$L")
        elif b == 12:
            esc.append("$P")
        elif b == 13:
            esc.append("$R")
        elif b == 0x24:
            esc.append("$$")
        elif b == 0x27:
            esc.append("$'")
        elif b < 0x20 or b == 0xFF:
            esc.append(f"${b:02X}")
        else:
            esc.append(chr(b))
    return "'" + "".join(esc) + "'"


def format_literal(ins: dict, *, lang: str = "EN") -> str:
    """Format immediate/constant operand per odd-offset modifier `0..12` (SPEC M08)."""
    op, width, mode, mod = ins["op"], ins["width"], ins["mode"], ins["mod_nibble"]
    lo, hi = ins["val_lo"], ins["val_hi"]
    val32 = (hi << 16) | lo
    areas = AREA_DE if lang == "DE" else AREA_EN

    if mod == 1:
        tc = 8
    elif mod == 2:
        tc = 1
    elif mod == 3:
        tc = 5 if width == 3 else 7
    elif mod == 4:
        tc = 0x14
    elif mod == 5:
        tc = 3
    elif mod == 6:
        tc = 6 if width == 3 else 2
    elif mod == 7:
        tc = 4 if width == 3 else 6
    elif mod == 8:
        tc = 0x1C
    elif mod == 9:
        tc = 0x0B
    elif mod == 10:
        tc = 9
    elif mod == 11:
        tc = 10
    elif mod == 12:
        tc = 0x0C
    else:
        if op in (0x12, 0x13, 0x8F, 0x90) or mode in (4, 5, 6, 7):
            tc = 0x14
        elif op == 0x10:
            tc = {2: 2, 3: 4, 4: 6}.get(width, 0xFF) if mode == 1 else 0xFF
        elif op == 0x83:
            tc = {3: 5, 4: 7}.get(width, 2)
        elif op in (0x86, 0x87, 0x88, 0x89, 0x8A, 0x8B, 0x8C, 0x8D, 0x8E, 0x91, 0x92):
            tc = 5
        elif op in (0x96, 0x97, 0x98):
            tc = 6
        else:
            tc = 4

    if tc == 1:
        return ("TRUE" if (lo & 1) else "FALSE") if width == 1 else f"2#{val32:b}"
    if tc == 2:
        if width == 4:
            return f"B#({(val32>>24)&255},{(val32>>16)&255},{(val32>>8)&255},{val32&255})"
        return f"B#16#{lo:X}"
    if tc == 3:
        if width == 2:
            return format_char_bytes(bytes([lo & 0xFF]))
        bs = bytes(((val32 >> 24) & 255, (val32 >> 16) & 255, (val32 >> 8) & 255, val32 & 255))
        i0 = 0
        while i0 < 4 and bs[i0] == 0:
            i0 += 1
        return format_char_bytes(bs[i0:])
    if tc == 4:
        return f"W#16#{lo:X}"
    if tc == 5:
        s16 = unpack(">h", pack(">H", lo))[0] if width >= 3 else lo
        return str(s16)
    if tc == 6:
        if width == 3:
            return f"B#({(lo>>8)&255},{lo&255})"
        return f"DW#16#{val32:X}"
    if tc == 7:
        s32 = unpack(">i", pack(">I", val32))[0]
        return f"L#{s32}"
    if tc == 8:
        f = unpack(">f", pack(">I", val32))[0]
        if not math.isfinite(f):
            return f"REAL_NON_FINITE#0x{val32:08X}"
        return f"{f:e}"
    if tc == 9:
        return format_date(lo)
    if tc == 10:
        return format_tod(val32)
    if tc == 0x0B:
        return format_time(val32)
    if tc == 0x0C:
        s5, _ = format_s5time(lo)
        return s5
    if tc == 0x14:
        bit_off = val32 & 7
        byte_off = (val32 >> 3) & 0xFFFF
        if val32 & 0x80000000:
            pa = ((val32 >> 24) & 7) + 1
            if pa == 5:
                aname = "DBX"
            elif pa == 6:
                aname = "DIX"
            elif pa == 8:
                aname = "L"
            else:
                aname = areas.get(pa, "P")
            return f"P#{aname}{byte_off}.{bit_off}"
        return f"P#{byte_off}.{bit_off}"
    if tc == 0x1C:
        return f"C#{lo:X}"
    return f"RAW#0x{val32:X}"


def format_operand(ins: dict, *, lang: str = "EN") -> str:
    """Format symbol-agnostic operand for EN or DE mnemonics (SPEC M04/M07/M08)."""
    op, area, width, mode = ins["op"], ins["area"], ins["width"], ins["mode"]
    lo, hi = ins["val_lo"], ins["val_hi"]
    areas = AREA_DE if lang == "DE" else AREA_EN

    if area == 0 or area > 0x0F:
        if op in (0xF7, 0xF9):
            return "AR2"
        if op in (0xD1, 0xEC):
            return "STW"
        if op == 0xDB:
            return "DBLG"
        if op == 0xDC:
            return "DILG"
        if op == 0xDD:
            return "DBNO"
        if op == 0xDE:
            return "DINO"
        if op == 0xEF:
            return "0"
        if op == 0xF0:
            return "1"
        if 0x11 <= area <= 0x1F:
            if op in (0x67, 0x68, 0x69):
                return ""
            s = areas.get(area, "")
            return f"{s}0" if (area % 2 == 1 and 0x12 <= area <= 0x1E) else s
        if area == 0x10:
            return ins["jump"]["auto_label"] if "jump" in ins else "LABEL"
        return ""

    def area_prefix() -> str:
        if area == 1:
            if op == 0x10:
                return "PE" if lang == "DE" else "PI"
            if op == 0x11:
                return "PA" if lang == "DE" else "PQ"
            return "P"
        return areas.get(area, "")

    if mode in (4, 5, 6, 7):
        w = "X" if (width == 1 and area in (5, 6)) else WIDTH_STR[width]
        return f"{area_prefix()}{w}[{MODE_STR[mode]}P#{lo>>3}.{lo&7}]"
    if mode >= 8:
        w = "X" if (width == 1 and area in (5, 6)) else WIDTH_STR[width]
        return f"{area_prefix()}{w}[{MODE_STR[mode]}{lo}]"
    if area == 10 and mode not in (2, 3):
        return format_literal(ins, lang=lang)
    if mode in (2, 3):
        return f"PARAM#{lo >> 1}"

    if width == 5:
        pref = {0x0B: "SDB", 0x12: "OB", 0x13: "GDT"}.get(area, area_prefix())
        return f"{pref}{lo}"
    w = "X" if (width == 1 and area in (5, 6)) else WIDTH_STR[width]
    out = f"{area_prefix()}{w}{lo}.{hi}" if width == 1 else f"{area_prefix()}{w}{lo}"
    if "folded_db" in ins:
        out = f"DB{ins['folded_db']}.{out}"
    return out


def fold_opn_db(insns: list[dict]) -> list[dict]:
    """Presentation helper: fold `OPN DB n; <op> DB...` into `DBn.DB...` (SPEC M09)."""
    out: list[dict] = []
    i = 0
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
            nxt = dict(insns[i + 1], folded_db=cur["val_lo"])
            if "auto_label" in cur:
                nxt["auto_label"] = cur["auto_label"]
            out.append(nxt)
            i += 2
        else:
            out.append(cur)
            i += 1
    return out


def format_instruction(ins: dict, *, lang: str = "EN") -> str:
    """Format one decoded instruction as a single STL line (without trailing semicolon)."""
    mnem = ins["mnemonic_de"] if lang == "DE" else ins["mnemonic_en"]
    op_str = format_operand(ins, lang=lang)
    body = f"{mnem} {op_str}" if op_str else mnem
    if "auto_label" in ins:
        return f"{ins['auto_label']}: {body}"
    return body


def render_stl(decoded_block: dict, *, lang: str = "EN", fold_opn: bool = False) -> list[dict]:
    """Render decoded block networks to structured STL statements."""
    rendered: list[dict] = []
    for idx, net in enumerate(decoded_block["networks"], 1):
        seq = fold_opn_db(net) if fold_opn else net
        rendered.append({
            "network": idx,
            "statements": [format_instruction(ins, lang=lang) for ins in seq],
        })
    return rendered
