"""Experimental read-only Classic v1 layout, init, and value reader (Subsystem 07).

Implements `research/LAYOUT_07_01/SPEC.md` (`L01`..`L10`, `PE-ICCAPX`) using
only the Python standard library and `impl.sub06_ssb`. Zero imports from
`research/`. Kept strictly separate from the frozen `Reader M4/HW06b`.
"""

from .initial import decode_init
from .layout import (
    COMPLEX_INOUT_TYPES,
    SECTION_ORDER,
    TYPE_WIDTH_BITS,
    WIDTH_TABLE,
    LayoutError,
    aligned,
    array_element_offset,
    compute_layout,
    iter_leaves,
)
from .reader import analyze_block, extract_db_values, read_folder
from .values import decode_value, read_raw_at, read_value_at

__all__ = [
    "COMPLEX_INOUT_TYPES",
    "LayoutError",
    "SECTION_ORDER",
    "TYPE_WIDTH_BITS",
    "WIDTH_TABLE",
    "aligned",
    "analyze_block",
    "array_element_offset",
    "compute_layout",
    "decode_init",
    "decode_value",
    "extract_db_values",
    "iter_leaves",
    "read_folder",
    "read_raw_at",
    "read_value_at",
]
