"""Experimental read-only Classic NetPro / PROFINET reader (Subsystem 03 v1).

Implements `research/NET_03_13/SPEC_SUBSYSTEM_03_V1.md` (`SPEC-03-01`..`SPEC-03-14`)
using only the Python standard library, `impl.sub01_dbf`, and
`impl.sub02_object_model`. Zero imports from `research/`.
"""

from .archive import NetProError, read_netpro
from .binding import with_netpro

__all__ = ["NetProError", "read_netpro", "with_netpro"]
