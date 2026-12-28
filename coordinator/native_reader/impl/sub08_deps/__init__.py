"""Experimental read-only Classic v1 dependencies & version-gate reader (Subsystem 08).

Implements `research/DEPS_08_02/SPEC.md` (`D01`..`D10`, `PE-ICCAPX`, `PE-IFBRLQX`,
`PE-OMBSTQX`, `PE-OMBSTX`) using only the Python standard library and
`impl.sub06_ssb`. Zero imports from `research/`. Kept strictly separate from the
frozen `Reader M4/HW06b`.
"""

from .gates import (
    compare_ssb_shapes,
    eval_gate_1ebdb,
    eval_gate_288b3,
    eval_gate_3454,
    ssb_shape,
)
from .parser import (
    ADDINFO_HEADER_LEN,
    ADDINFO_MAGIC,
    KIND_TO_LIST3,
    LIST3_KINDS,
    DepsError,
    compare_timestamps,
    parse_addinfo,
    parse_relation_list,
    read_subblk_timestamps,
    time_key,
)
from .reader import GROUP8_SUBTYPE, GROUP8_LISTS, read_folder

__all__ = [
    "ADDINFO_HEADER_LEN",
    "ADDINFO_MAGIC",
    "DepsError",
    "GROUP8_LISTS",
    "GROUP8_SUBTYPE",
    "KIND_TO_LIST3",
    "LIST3_KINDS",
    "compare_ssb_shapes",
    "compare_timestamps",
    "eval_gate_1ebdb",
    "eval_gate_288b3",
    "eval_gate_3454",
    "parse_addinfo",
    "parse_relation_list",
    "read_folder",
    "read_subblk_timestamps",
    "ssb_shape",
    "time_key",
]
