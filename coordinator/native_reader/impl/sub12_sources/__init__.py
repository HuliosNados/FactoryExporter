"""Experimental read-only Classic v1 sources, comments, labels, and metadata reader (Subsystem 12).

Implements `research/SRC_12_01/SPEC.md` (`S01`..`S10`) using only the Python
standard library and `impl.sub01_dbf`, `impl.sub02_object_model`,
`impl.sub06_ssb`, `impl.sub08_deps`, `impl.sub09_mc7`. Zero imports from
`research/` and zero embedded proprietary DLL binary tables. Kept strictly
separate from the frozen `Reader M4/HW06b`.
"""

from .parser import (
    ASR_CONTAINER_TYPE,
    ASR_RES_TYPE,
    ASR_SOURCE_TYPES,
    BLKLANG_NAMES,
    G2_KIND_BY_SUBBLK,
    G2_SUBBLK_BY_KIND,
    VALID_STMT_FLAGS,
    SrcError,
    decode_header_metadata,
    escape_awl_attr_value,
    extract_decl_comments,
    parse_g2_addinfo,
    parse_g2_mc5code,
    parse_g2_ssbpart,
    parse_s7cntid,
    parse_uda,
    read_s7asrcom,
    resolve_user_jump_labels,
)
from .reader import (
    RAW_PRESERVED_SUBBLKS,
    read_block,
    read_folder,
    read_project_sources,
)

__all__ = [
    "ASR_CONTAINER_TYPE",
    "ASR_RES_TYPE",
    "ASR_SOURCE_TYPES",
    "BLKLANG_NAMES",
    "G2_KIND_BY_SUBBLK",
    "G2_SUBBLK_BY_KIND",
    "RAW_PRESERVED_SUBBLKS",
    "VALID_STMT_FLAGS",
    "SrcError",
    "decode_header_metadata",
    "escape_awl_attr_value",
    "extract_decl_comments",
    "parse_g2_addinfo",
    "parse_g2_mc5code",
    "parse_g2_ssbpart",
    "parse_s7cntid",
    "parse_uda",
    "read_block",
    "read_folder",
    "read_project_sources",
    "read_s7asrcom",
    "resolve_user_jump_labels",
]
