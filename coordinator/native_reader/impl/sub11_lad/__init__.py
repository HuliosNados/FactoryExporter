"""Experimental read-only Classic v1 LAD / FBD tree reader and emitter (Subsystem 11).

Implements `research/LAD_11_01/SPEC.md` (`G01`..`G10`) using only the Python
standard library and `impl.sub02_object_model`, `impl.sub06_ssb`,
`impl.sub07_layout`, `impl.sub08_deps`, `impl.sub09_mc7`, `impl.sub10_call`,
and `impl.sub12_sources`. Zero imports from `research/` and zero embedded
proprietary DLL binary tables. Kept strictly separate from the frozen
`Reader M4/HW06b`.
"""

from .engine import (
    STATUS_AREAS,
    AlistStmt,
    EmittedStmt,
    check_idempotence,
    check_roundtrip,
    emit_alist,
    emitted_to_alist,
    reparse_network,
    trees_equal,
)
from .model import (
    BOX_SPECS,
    CATEGORY_NAMES,
    CMP_EDGE_SPECS,
    CMP_SUBCODES,
    NODE_OP_NAMES,
    PIN_DIR_NAMES,
    PIN_TYPE_NAMES,
    STATUS_BIT_SPECS,
    STATUS_SUBCODE_TO_OP,
    TIMER_COUNTER_COIL_SPECS,
    TOKEN_TO_NODE_OP,
    BoxSpec,
    LADError,
    ReparseResult,
    TreeNode,
    node_category,
)
from .reader import (
    EXECUTABLE_KINDS,
    build_folder_context,
    build_network_alist,
    read_block,
    read_folder,
)

__all__ = [
    "BOX_SPECS",
    "CATEGORY_NAMES",
    "CMP_EDGE_SPECS",
    "CMP_SUBCODES",
    "EXECUTABLE_KINDS",
    "NODE_OP_NAMES",
    "PIN_DIR_NAMES",
    "PIN_TYPE_NAMES",
    "STATUS_AREAS",
    "STATUS_BIT_SPECS",
    "STATUS_SUBCODE_TO_OP",
    "TIMER_COUNTER_COIL_SPECS",
    "TOKEN_TO_NODE_OP",
    "AlistStmt",
    "BoxSpec",
    "EmittedStmt",
    "LADError",
    "ReparseResult",
    "TreeNode",
    "build_folder_context",
    "build_network_alist",
    "check_idempotence",
    "check_roundtrip",
    "emit_alist",
    "emitted_to_alist",
    "node_category",
    "read_block",
    "read_folder",
    "reparse_network",
    "trees_equal",
]
