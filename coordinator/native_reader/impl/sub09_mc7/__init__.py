"""Experimental read-only Classic v1 MC7 / STL reader (Subsystem 09).

Implements `research/MC7_09_01/SPEC.md` (`M01`..`M10`) using only the Python
standard library and `impl.sub06_ssb`. Zero imports from `research/` and zero
embedded proprietary DLL binary tables. Kept strictly separate from the frozen
`Reader M4/HW06b`.
"""

from .isa import (
    AREA_DE,
    AREA_EN,
    JUMP_OPS,
    MODE_STR,
    OP_MNEMONICS,
    PREFIX_STATES,
    WIDTH_STR,
    MC7Error,
    decode_block,
    decode_instruction,
    decode_primary_rule,
    decode_secondary_rule,
    fold_opn_db,
    format_char_bytes,
    format_date,
    format_instruction,
    format_literal,
    format_operand,
    format_s5time,
    format_time,
    format_tod,
    parse_group0_addinfo,
    render_stl,
    resolve_jumps,
)
from .reader import EXECUTABLE_KINDS, read_block, read_folder

__all__ = [
    "AREA_DE",
    "AREA_EN",
    "EXECUTABLE_KINDS",
    "JUMP_OPS",
    "MC7Error",
    "MODE_STR",
    "OP_MNEMONICS",
    "PREFIX_STATES",
    "WIDTH_STR",
    "decode_block",
    "decode_instruction",
    "decode_primary_rule",
    "decode_secondary_rule",
    "fold_opn_db",
    "format_char_bytes",
    "format_date",
    "format_instruction",
    "format_literal",
    "format_operand",
    "format_s5time",
    "format_time",
    "format_tod",
    "parse_group0_addinfo",
    "read_block",
    "read_folder",
    "render_stl",
    "resolve_jumps",
]
