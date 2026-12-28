"""Experimental read-only Subsystem 02 (Object Model) reader package.

Implements SPEC-SUBSYSTEM-02-V1 (Classic S7-300/S7-400, HW_DB_V3, ADRVERSION=21,
offline s7resoff/mode3). Experimental status — NOT declared primary until
independent VALID acceptance.
"""

from .hardware import parse_bgr_buffer
from .knil import filter_knil_records, parse_knil_chain
from .metadata import MetadataCatalog, S7SerCache, UmfMetadataStore
from .reader import ObjectModelReader
from .models import (
    STATUS_PRIORITY,
    UNVERIFIED_S7HKCOMX_TYPES,
    Diagnostic,
    KnilChain,
    KnilRecord,
    ProjectObjectModel,
    TagTOD,
    clamp_cpu_nr,
    highest_status,
    normalize_lbacces_flag,
)

__all__ = [
    "Diagnostic",
    "KnilChain",
    "KnilRecord",
    "MetadataCatalog",
    "ObjectModelReader",
    "ProjectObjectModel",
    "S7SerCache",
    "STATUS_PRIORITY",
    "TagTOD",
    "UNVERIFIED_S7HKCOMX_TYPES",
    "UmfMetadataStore",
    "clamp_cpu_nr",
    "filter_knil_records",
    "highest_status",
    "normalize_lbacces_flag",
    "parse_bgr_buffer",
    "parse_knil_chain",
]
