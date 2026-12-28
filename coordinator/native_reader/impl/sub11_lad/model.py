"""Subsystem 11 (`LAD / FBD`, SPEC G01-G10) canonical tree data model and operator specs.

Zero imports from `research/` and zero embedded proprietary DLL binary tables.

All definitions are derived from static analysis of `PE-ICCAPX` (`tree_reparse`,
`tree_parse`, `tree_create_item`, `FUN_100c2b14`, `DAT_10183448`, `PTR_DAT_100cc494`,
`DAT_100cc274`), written cleanly as pure Python specifications without embedding
any proprietary binary blobs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class LADError(ValueError):
    """Fail-closed error for malformed LAD/FBD IR or invalid tree operations."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


# ---------------------------------------------------------------------------
# 1. Node Categories (PE-ICCAPX FUN_100c2b14)
# ---------------------------------------------------------------------------

CATEGORY_NAMES: dict[int, str] = {
    1: "NETWORK_ROOT",
    2: "BRANCH",
    3: "LOGIC_WIRE",
    4: "BOX",
    5: "CONTACT",
    6: "COIL",
    7: "CMP_EDGE_BOX",
    8: "TIMER_COUNTER_COIL",
}


def node_category(op: int) -> int:
    """Return canonical PE-ICCAPX tree node category 1..8 (or 0 if invalid)."""
    if op == 0xF0:
        return 1
    if op == 0xF1:
        return 2
    if op in (0x01, 0x02, 0x03, 0x31, 0x93, 0x94, 0xA9, 0xAA):
        return 3
    if (0x04 <= op <= 0x30) or (0x32 <= op <= 0x49):
        return 4
    if op == 0x90 or (0x95 <= op <= 0x9E):
        return 5
    if (0xC0 <= op <= 0xCC) or (0xCF <= op <= 0xD0):
        return 6
    if 0x60 <= op <= 0x73:
        return 7
    if 0x80 <= op <= 0x85:
        return 8
    return 0


# ---------------------------------------------------------------------------
# 2. Pin type & direction constants (PTR_DAT_100cc494)
# ---------------------------------------------------------------------------

PIN_TYPE_NAMES: dict[int, str] = {
    1: "BOOL",
    4: "WORD",
    5: "INT",
    6: "DWORD",
    7: "DINT",
    8: "REAL",
    12: "S5TIME",
}

PIN_DIR_NAMES: dict[int, str] = {
    1: "IN",
    2: "OUT",
}


@dataclass(frozen=True)
class BoxSpec:
    """Specification of a built-in Category-4 LAD/FBD box operator."""

    op: int
    name: str
    family: str
    mc7_op: int  # DAT_100cc274[op], 0 when composite/CALL
    pins: tuple[tuple[str, int, int], ...]  # (pin_name, type_code, dir_code)
    eno_checks_ov: bool = False
    swap_in_pins: bool = False  # True for shifts/rotates 0x1C..0x23 (L N; L IN; op; T OUT)


def _bin_pins(t: int, in1: str = "IN1", in2: str = "IN2", out: str = "OUT") -> tuple[tuple[str, int, int], ...]:
    return ((in1, t, 1), (in2, t, 1), (out, t, 2))


def _shift_pins(t: int) -> tuple[tuple[str, int, int], ...]:
    return (("IN", t, 1), ("N", 4, 1), ("OUT", t, 2))


def _un_pins(t_in: int, t_out: int) -> tuple[tuple[str, int, int], ...]:
    return (("IN", t_in, 1), ("OUT", t_out, 2))


_SR_PINS = (("S", 1, 1), ("R", 1, 1), ("Q", 1, 2))
_RS_PINS = (("R", 1, 1), ("S", 1, 1), ("Q", 1, 2))
_TIMER_PINS = (("S", 1, 1), ("TV", 12, 1), ("R", 1, 1), ("BI", 4, 2), ("BCD", 4, 2), ("Q", 1, 2))
_CUD_PINS = (("CU", 1, 1), ("CD", 1, 1), ("S", 1, 1), ("PV", 4, 1), ("R", 1, 1), ("CV", 4, 2), ("CV_BCD", 4, 2), ("Q", 1, 2))
_CU_PINS = (("CU", 1, 1), ("S", 1, 1), ("PV", 4, 1), ("R", 1, 1), ("CV", 4, 2), ("CV_BCD", 4, 2), ("Q", 1, 2))
_CD_PINS = (("CD", 1, 1), ("S", 1, 1), ("PV", 4, 1), ("R", 1, 1), ("CV", 4, 2), ("CV_BCD", 4, 2), ("Q", 1, 2))

BOX_SPECS: dict[int, BoxSpec] = {
    # Flip-flops (0x04..0x05)
    0x04: BoxSpec(0x04, "SR", "FLIPFLOP", 0x07, _SR_PINS),
    0x05: BoxSpec(0x05, "RS", "FLIPFLOP", 0x08, _RS_PINS),
    # S5 Timers (0x06..0x0A)
    0x06: BoxSpec(0x06, "S_PULSE", "TIMER", 0x2E, _TIMER_PINS),
    0x07: BoxSpec(0x07, "S_PEXT", "TIMER", 0x27, _TIMER_PINS),
    0x08: BoxSpec(0x08, "S_ODT", "TIMER", 0x2D, _TIMER_PINS),
    0x09: BoxSpec(0x09, "S_ODTS", "TIMER", 0x2C, _TIMER_PINS),
    0x0A: BoxSpec(0x0A, "S_OFFDT", "TIMER", 0x2B, _TIMER_PINS),
    # S5 Counters (0x0B..0x0D)
    0x0B: BoxSpec(0x0B, "S_CUD", "COUNTER", 0x3C, _CUD_PINS),
    0x0C: BoxSpec(0x0C, "S_CU", "COUNTER", 0x3C, _CU_PINS),
    0x0D: BoxSpec(0x0D, "S_CD", "COUNTER", 0x3B, _CD_PINS),
    # MOVE (0x0E)
    0x0E: BoxSpec(0x0E, "MOVE", "MOVE", 0x00, _un_pins(4, 4), eno_checks_ov=False),
    # Integer / Real arithmetic (0x0F..0x1B) — ENO checks AN OV
    0x0F: BoxSpec(0x0F, "ADD_I", "MATH_BIN", 0xD2, _bin_pins(5), eno_checks_ov=True),
    0x10: BoxSpec(0x10, "ADD_DI", "MATH_BIN", 0xD6, _bin_pins(7), eno_checks_ov=True),
    0x11: BoxSpec(0x11, "ADD_R", "MATH_BIN", 0xDF, _bin_pins(8), eno_checks_ov=True),
    0x12: BoxSpec(0x12, "SUB_I", "MATH_BIN", 0xD3, _bin_pins(5), eno_checks_ov=True),
    0x13: BoxSpec(0x13, "SUB_DI", "MATH_BIN", 0xD7, _bin_pins(7), eno_checks_ov=True),
    0x14: BoxSpec(0x14, "SUB_R", "MATH_BIN", 0xE0, _bin_pins(8), eno_checks_ov=True),
    0x15: BoxSpec(0x15, "MUL_I", "MATH_BIN", 0xD4, _bin_pins(5), eno_checks_ov=True),
    0x16: BoxSpec(0x16, "MUL_DI", "MATH_BIN", 0xD8, _bin_pins(7), eno_checks_ov=True),
    0x17: BoxSpec(0x17, "MUL_R", "MATH_BIN", 0xE1, _bin_pins(8), eno_checks_ov=True),
    0x18: BoxSpec(0x18, "DIV_I", "MATH_BIN", 0xD5, _bin_pins(5), eno_checks_ov=True),
    0x19: BoxSpec(0x19, "DIV_DI", "MATH_BIN", 0xD9, _bin_pins(7), eno_checks_ov=True),
    0x1A: BoxSpec(0x1A, "DIV_R", "MATH_BIN", 0xE2, _bin_pins(8), eno_checks_ov=True),
    0x1B: BoxSpec(0x1B, "MOD_DI", "MATH_BIN", 0xDA, _bin_pins(7), eno_checks_ov=True),
    # Shift / Rotate (0x1C..0x23) — ENO uses SET (no OV), STL loads N then IN (swapped!)
    0x1C: BoxSpec(0x1C, "SHL_W", "SHIFT", 0x87, _shift_pins(4), eno_checks_ov=False, swap_in_pins=True),
    0x1D: BoxSpec(0x1D, "SHL_DW", "SHIFT", 0x86, _shift_pins(6), eno_checks_ov=False, swap_in_pins=True),
    0x1E: BoxSpec(0x1E, "SHR_W", "SHIFT", 0x89, _shift_pins(4), eno_checks_ov=False, swap_in_pins=True),
    0x1F: BoxSpec(0x1F, "SHR_DW", "SHIFT", 0x88, _shift_pins(6), eno_checks_ov=False, swap_in_pins=True),
    0x20: BoxSpec(0x20, "SHR_I", "SHIFT", 0x8B, _shift_pins(5), eno_checks_ov=False, swap_in_pins=True),
    0x21: BoxSpec(0x21, "SHR_DI", "SHIFT", 0x8A, _shift_pins(7), eno_checks_ov=False, swap_in_pins=True),
    0x22: BoxSpec(0x22, "ROL_DW", "SHIFT", 0x8C, _shift_pins(6), eno_checks_ov=False, swap_in_pins=True),
    0x23: BoxSpec(0x23, "ROR_DW", "SHIFT", 0x8D, _shift_pins(6), eno_checks_ov=False, swap_in_pins=True),
    # Word logic (0x24..0x29) — ENO uses SET
    0x24: BoxSpec(0x24, "WAND_W", "WORD_LOGIC", 0x93, _bin_pins(4), eno_checks_ov=False),
    0x25: BoxSpec(0x25, "WAND_DW", "WORD_LOGIC", 0x96, _bin_pins(6), eno_checks_ov=False),
    0x26: BoxSpec(0x26, "WOR_W", "WORD_LOGIC", 0x94, _bin_pins(4), eno_checks_ov=False),
    0x27: BoxSpec(0x27, "WOR_DW", "WORD_LOGIC", 0x97, _bin_pins(6), eno_checks_ov=False),
    0x28: BoxSpec(0x28, "WXOR_W", "WORD_LOGIC", 0x95, _bin_pins(4), eno_checks_ov=False),
    0x29: BoxSpec(0x29, "WXOR_DW", "WORD_LOGIC", 0x98, _bin_pins(6), eno_checks_ov=False),
    # Floating-point math (0x2A..0x30, 0x32..0x36)
    0x2A: BoxSpec(0x2A, "SIN", "MATH_UN", 0xBA, _un_pins(8, 8), eno_checks_ov=True),
    0x2B: BoxSpec(0x2B, "COS", "MATH_UN", 0xBC, _un_pins(8, 8), eno_checks_ov=True),
    0x2C: BoxSpec(0x2C, "TAN", "MATH_UN", 0xBE, _un_pins(8, 8), eno_checks_ov=True),
    0x2D: BoxSpec(0x2D, "ASIN", "MATH_UN", 0xBB, _un_pins(8, 8), eno_checks_ov=True),
    0x2E: BoxSpec(0x2E, "ACOS", "MATH_UN", 0xBD, _un_pins(8, 8), eno_checks_ov=True),
    0x2F: BoxSpec(0x2F, "ATAN", "MATH_UN", 0xBF, _un_pins(8, 8), eno_checks_ov=True),
    0x30: BoxSpec(0x30, "ABS", "MATH_UN", 0xB5, _un_pins(8, 8), eno_checks_ov=False),
    # 0x31 is XOR (Category 3)
    0x32: BoxSpec(0x32, "SQR", "MATH_UN", 0xB7, _un_pins(8, 8), eno_checks_ov=True),
    0x33: BoxSpec(0x33, "SQRT", "MATH_UN", 0xB6, _un_pins(8, 8), eno_checks_ov=True),
    0x34: BoxSpec(0x34, "LN", "MATH_UN", 0xB8, _un_pins(8, 8), eno_checks_ov=True),
    0x35: BoxSpec(0x35, "LN_ALIAS", "MATH_UN", 0xB8, _un_pins(8, 8), eno_checks_ov=True),
    0x36: BoxSpec(0x36, "EXP", "MATH_UN", 0xB9, _un_pins(8, 8), eno_checks_ov=True),
    # Inversion / Negation / Conversion (0x37..0x45)
    0x37: BoxSpec(0x37, "INV_I", "CONVERT", 0xB0, _un_pins(5, 5), eno_checks_ov=False),
    0x38: BoxSpec(0x38, "INV_DI", "CONVERT", 0xB2, _un_pins(7, 7), eno_checks_ov=False),
    0x39: BoxSpec(0x39, "NEG_I", "CONVERT", 0xB1, _un_pins(5, 5), eno_checks_ov=True),
    0x3A: BoxSpec(0x3A, "NEG_DI", "CONVERT", 0xB3, _un_pins(7, 7), eno_checks_ov=True),
    0x3B: BoxSpec(0x3B, "NEG_R", "CONVERT", 0xB4, _un_pins(8, 8), eno_checks_ov=False),
    0x3C: BoxSpec(0x3C, "BCD_I", "CONVERT", 0xC2, _un_pins(4, 5), eno_checks_ov=False),
    0x3D: BoxSpec(0x3D, "BCD_DI", "CONVERT", 0xC4, _un_pins(6, 7), eno_checks_ov=False),
    0x3E: BoxSpec(0x3E, "I_BCD", "CONVERT", 0xC3, _un_pins(5, 4), eno_checks_ov=True),
    0x3F: BoxSpec(0x3F, "DI_BCD", "CONVERT", 0xC5, _un_pins(7, 6), eno_checks_ov=True),
    0x40: BoxSpec(0x40, "DI_R", "CONVERT", 0xC6, _un_pins(7, 8), eno_checks_ov=False),
    0x41: BoxSpec(0x41, "I_DI", "CONVERT", 0xCC, _un_pins(5, 7), eno_checks_ov=False),
    0x42: BoxSpec(0x42, "ROUND", "CONVERT", 0xC8, _un_pins(8, 7), eno_checks_ov=True),
    0x43: BoxSpec(0x43, "TRUNC", "CONVERT", 0xCB, _un_pins(8, 7), eno_checks_ov=True),
    0x44: BoxSpec(0x44, "CEIL", "CONVERT", 0xCA, _un_pins(8, 7), eno_checks_ov=True),
    0x45: BoxSpec(0x45, "FLOOR", "CONVERT", 0xC9, _un_pins(8, 7), eno_checks_ov=True),
    # Block CALL boxes (0x46..0x49) — pins come dynamically from callee SSB
    0x46: BoxSpec(0x46, "CALL_FC", "CALL", 0x00, ()),
    0x47: BoxSpec(0x47, "CALL_SFC", "CALL", 0x00, ()),
    0x48: BoxSpec(0x48, "CALL_FB", "CALL", 0x00, ()),
    0x49: BoxSpec(0x49, "CALL_SFB", "CALL", 0x00, ()),
}


# ---------------------------------------------------------------------------
# 3. Comparators (0x60..0x71), Edge Boxes (0x72..0x73), Timer/Counter Coils (0x80..0x85)
# ---------------------------------------------------------------------------

# Comparator sub-codes (area_sub in 0x67/0x68/0x69): 0x13===, 0x15=<>, 0x17=>, 0x19=<, 0x1B=>=, 0x1D=<=
CMP_SUBCODES: tuple[tuple[int, str], ...] = (
    (0x13, "EQ"),
    (0x15, "NE"),
    (0x17, "GT"),
    (0x19, "LT"),
    (0x1B, "GE"),
    (0x1D, "LE"),
)

# (node_op -> (name, mc7_cmp_op, sub_code))
CMP_EDGE_SPECS: dict[int, tuple[str, int, int]] = {
    0x60: ("CMP_EQ_I", 0x67, 0x13),
    0x61: ("CMP_NE_I", 0x67, 0x15),
    0x62: ("CMP_GT_I", 0x67, 0x17),
    0x63: ("CMP_LT_I", 0x67, 0x19),
    0x64: ("CMP_GE_I", 0x67, 0x1B),
    0x65: ("CMP_LE_I", 0x67, 0x1D),
    0x66: ("CMP_EQ_R", 0x68, 0x13),
    0x67: ("CMP_NE_R", 0x68, 0x15),
    0x68: ("CMP_GT_R", 0x68, 0x17),
    0x69: ("CMP_LT_R", 0x68, 0x19),
    0x6A: ("CMP_GE_R", 0x68, 0x1B),
    0x6B: ("CMP_LE_R", 0x68, 0x1D),
    0x6C: ("CMP_EQ_D", 0x69, 0x13),
    0x6D: ("CMP_NE_D", 0x69, 0x15),
    0x6E: ("CMP_GT_D", 0x69, 0x17),
    0x6F: ("CMP_LT_D", 0x69, 0x19),
    0x70: ("CMP_GE_D", 0x69, 0x1B),
    0x71: ("CMP_LE_D", 0x69, 0x1D),
    0x72: ("POS", 0x0B, 0x0B),
    0x73: ("NEG", 0x0C, 0x0C),
}

# Category 8: Timer / Counter preset coils (0x80..0x85) -> (name, mc7_op)
TIMER_COUNTER_COIL_SPECS: dict[int, tuple[str, int]] = {
    0x80: ("SC", 0x07),   # L C#..; S C..
    0x81: ("SP", 0x2E),   # L S5T#..; SP T..
    0x82: ("SE", 0x27),   # L S5T#..; SE T..
    0x83: ("SD", 0x2D),   # L S5T#..; SD T..
    0x84: ("SS", 0x2C),   # L S5T#..; SS T..
    0x85: ("SF", 0x2B),   # L S5T#..; SF T..
}

# Status-bit contacts (Category 5, 0x95..0x9E) -> (name, status_subcode)
STATUS_BIT_SPECS: dict[int, tuple[str, int]] = {
    0x95: ("STATUS_LT0", 0x19),  # <0
    0x96: ("STATUS_GE0", 0x1B),  # >=0
    0x97: ("STATUS_LE0", 0x1D),  # <=0
    0x98: ("STATUS_EQ0", 0x13),  # ==0
    0x99: ("STATUS_NE0", 0x15),  # <>0
    0x9A: ("STATUS_GT0", 0x17),  # >0
    0x9B: ("STATUS_OV", 0x12),   # OV
    0x9C: ("STATUS_OS", 0x11),   # OS
    0x9D: ("STATUS_UO", 0x16),   # UO
    0x9E: ("STATUS_BR", 0x1F),   # BR
}
STATUS_SUBCODE_TO_OP: dict[int, int] = {sub: op for op, (_, sub) in STATUS_BIT_SPECS.items()}

# All canonical node operator names (0x01..0xF1)
NODE_OP_NAMES: dict[int, str] = {
    0x01: "OR",
    0x02: "AND",
    0x03: "BRANCH_SPLIT",
    0x31: "XOR",
    0x90: "CONTACT",
    0x93: "EDGE_P",
    0x94: "EDGE_N",
    0xA9: "WIRE",
    0xAA: "MIDLINE_OUT",
    0xC0: "COIL",
    0xC1: "SET_COIL",
    0xC2: "RESET_COIL",
    0xC3: "CU_COIL",
    0xC4: "CD_COIL",
    0xC5: "JMP",
    0xC6: "JMPN",
    0xC7: "CALL_COIL",
    0xC8: "RET",
    0xC9: "MCR_OPEN",
    0xCA: "MCR_CLOSE",
    0xCB: "MCRA",
    0xCC: "MCRD",
    0xCD: "SET_RLO",
    0xCE: "CLR_RLO",
    0xCF: "SAVE_RLO",
    0xD0: "OPN_DB",
    0xF0: "NETWORK",
    0xF1: "BRANCH",
}
for _op, _spec in BOX_SPECS.items():
    NODE_OP_NAMES[_op] = _spec.name
for _op, (_nm, _, _) in CMP_EDGE_SPECS.items():
    NODE_OP_NAMES[_op] = _nm
for _op, (_nm, _) in TIMER_COUNTER_COIL_SPECS.items():
    NODE_OP_NAMES[_op] = _nm
for _op, (_nm, _) in STATUS_BIT_SPECS.items():
    NODE_OP_NAMES[_op] = _nm


# ---------------------------------------------------------------------------
# 4. Lexer Token Table (0x00..0x8B -> Tree Node Op ID, verified against DAT_10183448)
# ---------------------------------------------------------------------------

TOKEN_TO_NODE_OP: tuple[int, ...] = (
    # 0x00..0x0F
    0x30, 0x2E, 0x25, 0x10, 0x0F, 0x11, 0xC0, 0xAA,
    0xA9, 0x00, 0x2D, 0x2F, 0xD0, 0x24, 0x00, 0x00,
    # 0x10..0x1F
    0xC7, 0x44, 0xCE, 0x2B, 0x3D, 0x3C, 0x19, 0x18,
    0x1A, 0x3F, 0x3E, 0x6F, 0x63, 0x69, 0x36, 0x41,
    # 0x20..0x2F
    0x40, 0x45, 0x94, 0x93, 0x70, 0x64, 0x6A, 0x6C,
    0x60, 0x66, 0x38, 0x37, 0x00, 0x00, 0x00, 0x80,
    # 0x30..0x3F
    0x0A, 0x85, 0x08, 0x83, 0x06, 0x81, 0x09, 0x84,
    0x07, 0x82, 0x00, 0x71, 0x65, 0x6B, 0x34, 0x6D,
    # 0x40..0x4F
    0x61, 0x67, 0xCB, 0xCC, 0xCA, 0xC9, 0x1B, 0x16,
    0x15, 0x17, 0x6E, 0x3A, 0x39, 0x3B, 0x62, 0x68,
    # 0x50..0x5F
    0xA9, 0x00, 0x01, 0x27, 0x01, 0x01, 0x01, 0x26,
    0x01, 0x00, 0x05, 0xC2, 0x22, 0x42, 0x23, 0x04,
    # 0x60..0x6F
    0xC1, 0xCF, 0x00, 0xC8, 0xCD, 0x2A, 0x1D, 0x1C,
    0xC5, 0xC5, 0xC6, 0x00, 0x32, 0x33, 0x1F, 0x1E,
    # 0x70..0x7F
    0x21, 0x20, 0x13, 0x12, 0x14, 0x00, 0x2C, 0x43,
    0x90, 0x00, 0x00, 0xC7, 0x90, 0x00, 0x00, 0x31,
    # 0x80..0x8B
    0x31, 0x29, 0x28, 0x31, 0x31, 0x00, 0x0D, 0xC4,
    0x0C, 0xC3, 0x00, 0x00,
)

# Special token IDs (used directly by parser productions)
TOK_ASSIGN_COIL = 0x06
TOK_ASSIGN_MIDLINE = 0x07
TOK_ASSIGN_BLD103 = 0x08
TOK_ASSIGN_BRANCH = 0x09
TOK_OPN = 0x0C
TOK_BLD_101 = 0x0E
TOK_BLD_102 = 0x0F
TOK_CC = 0x10
TOK_CLR = 0x12
TOK_FN = 0x22
TOK_FP = 0x23
TOK_LOAD_1 = 0x2C
TOK_LOAD_2 = 0x2D
TOK_LOAD_2_CMP = 0x2E
TOK_LOAD_S_COIL = 0x2F
TOK_TIMER_SF_BOX = 0x30
TOK_TIMER_SF_COIL = 0x31
TOK_TIMER_SD_BOX = 0x32
TOK_TIMER_SD_COIL = 0x33
TOK_TIMER_SP_BOX = 0x34
TOK_TIMER_SP_COIL = 0x35
TOK_TIMER_SS_BOX = 0x36
TOK_TIMER_SS_COIL = 0x37
TOK_TIMER_SE_BOX = 0x38
TOK_TIMER_SE_COIL = 0x39
TOK_LC = 0x3A
TOK_MCRA = 0x42
TOK_MCRD = 0x43
TOK_MCR_CLOSE = 0x44
TOK_MCR_OPEN = 0x45
TOK_NOP = 0x50
TOK_NOT = 0x51
TOK_O = 0x52
TOK_ON = 0x54
TOK_ON_PAREN = 0x55
TOK_O_PAREN = 0x56
TOK_O_BARE = 0x58
TOK_CLOSE_PAREN = 0x59
TOK_R_BOX = 0x5A
TOK_R_COIL = 0x5B
TOK_S_BOX = 0x5F
TOK_S_COIL = 0x60
TOK_SAVE = 0x61
TOK_SAVE_BEC = 0x63
TOK_SET = 0x64
TOK_JU = 0x68
TOK_JC = 0x69
TOK_JCN = 0x6A
TOK_JNB = 0x6B
TOK_T = 0x75
TOK_A = 0x78
TOK_A_BLD100 = 0x79
TOK_CALL_BOX = 0x7A
TOK_UC_COIL = 0x7B
TOK_AN = 0x7C
TOK_AN_PAREN = 0x7D
TOK_A_PAREN = 0x7E
TOK_X = 0x7F
TOK_XN = 0x80
TOK_XN_PAREN = 0x83
TOK_X_PAREN = 0x84
TOK_X_BARE = 0x85
TOK_CD_BOX = 0x86
TOK_CD_COIL = 0x87
TOK_CU_BOX = 0x88
TOK_CU_COIL = 0x89
TOK_EOF = 0x8A
TOK_ERROR = 0x8B


# ---------------------------------------------------------------------------
# 5. Canonical Tree Node & Result Data Structures
# ---------------------------------------------------------------------------

@dataclass
class TreeNode:
    """One node in the canonical STEP 7 Classic LAD/FBD expression tree."""

    node_id: int
    op: int
    parent_id: int = 0
    negated: bool = False
    operand: str | None = None
    operand_raw: dict[str, Any] | None = None
    label: str | None = None
    stmt_pos: int = 0
    # 1-based parameter slots (index 1..N for boxes/comparators/timer-coils; index 0 = instance DB for CALL FB)
    params: dict[int, str | None] = field(default_factory=dict)
    param_names: dict[int, str] = field(default_factory=dict)
    param_is_bool_in: set[int] = field(default_factory=set)
    # CALL-specific metadata (for 0x46..0x49)
    call_meta: dict[str, Any] | None = None
    # Ordered children (node_ids owned by Tree)
    children: list["TreeNode"] = field(default_factory=list)
    # Internal counter used during branch validation (tree_reparse offset +0x18 on 0xF1 nodes)
    branch_ref_count: int = 0
    # Special marker for WIRE (-1 = branch input stub, 0 = empty/open pin wire)
    wire_sentinel: int = 0

    @property
    def category(self) -> int:
        return node_category(self.op)

    @property
    def op_name(self) -> str:
        return NODE_OP_NAMES.get(self.op, f"OP_0x{self.op:02X}")

    def to_dict(self) -> dict[str, Any]:
        """Serialize deterministically for JSON output (strict allow_nan=False)."""
        d: dict[str, Any] = {
            "id": self.node_id,
            "op": self.op,
            "name": self.op_name,
            "category": self.category,
        }
        if self.negated:
            d["negated"] = True
        if self.operand is not None:
            d["operand"] = self.operand
        if self.label:
            d["label"] = self.label
        if self.op == 0xA9 and self.wire_sentinel:
            d["wire_sentinel"] = self.wire_sentinel
        if self.params:
            d["params"] = {
                str(k): {
                    "name": self.param_names.get(k, f"P{k}"),
                    "value": v,
                    **({"bool_in": True} if k in self.param_is_bool_in else {}),
                }
                for k, v in sorted(self.params.items())
            }
        if self.call_meta is not None:
            d["call"] = self.call_meta
        if self.children:
            d["children"] = [c.to_dict() for c in self.children]
        return d


@dataclass
class ReparseResult:
    """Outcome of `tree_reparse` on a single network."""

    ok: bool
    root: TreeNode | None
    network_label: str | None = None
    error_code: str | None = None
    error_detail: str = ""
    failed_stmt_index: int | None = None
    failed_token: int | None = None
    stmts_total: int = 0
    stmts_consumed: int = 0

    def to_dict(self, *, include_tree: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": self.ok,
            "status": "CONVERTED" if self.ok else "STL_FALLBACK",
            "stmts_total": self.stmts_total,
        }
        if self.network_label:
            out["network_label"] = self.network_label
        if self.ok and include_tree and self.root is not None:
            out["tree"] = self.root.to_dict()
        if not self.ok:
            out["error_code"] = self.error_code
            if self.error_detail:
                out["error_detail"] = self.error_detail
            if self.failed_stmt_index is not None:
                out["failed_stmt_index"] = self.failed_stmt_index
            if self.failed_token is not None:
                out["failed_token"] = self.failed_token
        return out
