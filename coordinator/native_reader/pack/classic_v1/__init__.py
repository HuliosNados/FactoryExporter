"""Unified experimental Classic v1 NativeReader facade (`PACK` layer).

Orchestrates accepted read-only `impl/sub01..sub12` packages behind one
deterministic, strict-JSON (`allow_nan=False`) contract with explicit provenance
and scope boundaries. Zero imports from `research/` or `valid/`. Frozen
`Reader M4/HW06b` remains untouched until explicit user acceptance.
"""

from .binding import BLOCK_KIND_TO_SYM_OP, FolderBinding, bind_project_folders, build_symbol_maps
from .contract import (
    FROZEN_BASELINE,
    PROFILE_ID,
    READER_STATUS,
    SCHEMA_ID,
    SCHEMA_VERSION,
    SCOPE_BOUNDARIES,
    SUBSYSTEM_MANIFEST,
    VALID_LANGS,
    VALID_MODES,
    PackError,
    ReadOptions,
    check_safe_output_path,
    dumps_strict_json,
    parse_block_spec,
)
from .reader import ClassicV1Reader, read_block, read_folder, read_project

__all__ = [
    "BLOCK_KIND_TO_SYM_OP",
    "FROZEN_BASELINE",
    "PROFILE_ID",
    "READER_STATUS",
    "SCHEMA_ID",
    "SCHEMA_VERSION",
    "SCOPE_BOUNDARIES",
    "SUBSYSTEM_MANIFEST",
    "VALID_LANGS",
    "VALID_MODES",
    "ClassicV1Reader",
    "FolderBinding",
    "PackError",
    "ReadOptions",
    "bind_project_folders",
    "build_symbol_maps",
    "check_safe_output_path",
    "dumps_strict_json",
    "parse_block_spec",
    "read_block",
    "read_folder",
    "read_project",
]
